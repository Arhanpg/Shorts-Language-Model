"""Frame sampling and OCR feature extraction for ShortsLM-FE v4.1.3."""
from __future__ import annotations

import math
import subprocess
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from shorts_intelligence.schemas import FrameEvidence
from shorts_intelligence.telemetry.ocr import _normalized_box_union_area, run_ocr

# PaddleOCR language/model routes explicitly supported by the installed
# PP-OCRv5 model family. Multiple languages may share a script recognizer.
# Do not map Kannada (kn) to "ka": PaddleOCR's "ka" is Georgian, not Kannada.
# Languages without a verified route deliberately use the package fallback
# and are marked for review; they are never silently forced through English.
_LANGUAGE_MODELS: dict[str, tuple[str, str | None]] = {
    "en": ("en", "PP-OCRv5"), "english": ("en", "PP-OCRv5"),
    "pt": ("pt", "PP-OCRv5"), "portuguese": ("pt", "PP-OCRv5"),
    "id": ("id", "PP-OCRv5"), "indonesian": ("id", "PP-OCRv5"),
    "es": ("es", "PP-OCRv5"), "spanish": ("es", "PP-OCRv5"),
    "th": ("th", "PP-OCRv5"), "thai": ("th", "PP-OCRv5"),
    "ta": ("ta", "PP-OCRv5"), "tamil": ("ta", "PP-OCRv5"),
    "te": ("te", "PP-OCRv5"), "telugu": ("te", "PP-OCRv5"),
    "ur": ("arabic", "PP-OCRv5"), "urdu": ("arabic", "PP-OCRv5"),
    "sd": ("arabic", "PP-OCRv5"), "sindhi": ("arabic", "PP-OCRv5"),
    # PP-OCRv5's Devanagari recognizer is shared by the documented language
    # family below. It is an OCR model route, not a language reclassification.
    "hi": ("hi", "PP-OCRv5"), "hindi": ("hi", "PP-OCRv5"),
    "mr": ("hi", "PP-OCRv5"), "marathi": ("hi", "PP-OCRv5"),
    "sa": ("hi", "PP-OCRv5"), "sanskrit": ("hi", "PP-OCRv5"),
    "ne": ("hi", "PP-OCRv5"), "nepali": ("hi", "PP-OCRv5"),
    "mai": ("hi", "PP-OCRv5"), "maithili": ("hi", "PP-OCRv5"),
    "bh": ("hi", "PP-OCRv5"), "bihari": ("hi", "PP-OCRv5"),
    "bho": ("hi", "PP-OCRv5"), "bhojpuri": ("hi", "PP-OCRv5"),
    "mag": ("hi", "PP-OCRv5"), "magahi": ("hi", "PP-OCRv5"),
    "ang": ("hi", "PP-OCRv5"), "angika": ("hi", "PP-OCRv5"),
    "bgc": ("hi", "PP-OCRv5"), "haryanvi": ("hi", "PP-OCRv5"),
    "new": ("hi", "PP-OCRv5"), "newari": ("hi", "PP-OCRv5"),
    "gom": ("hi", "PP-OCRv5"), "konkani": ("hi", "PP-OCRv5"),
}


def resolve_ocr_language(
    source_language: str | None,
) -> tuple[str | None, str | None, str | None]:
    """Resolve an ASR language hint to a documented OCR model route.

    Spoken language and on-screen text can differ. Only use a language mapping
    when a recognizer route is documented. Otherwise let PaddleOCR choose its
    package default and mark the OCR result partial for human review; never
    relabel the content as English or pretend the fallback covers that script.
    """
    if not source_language:
        return (
            None,
            "PP-OCRv6_small",
            "ASR language unavailable; the shared PP-OCRv6 small multilingual "
            "recognizer is used. Review visible text for script-specific misses.",
        )
    key = source_language.strip().casefold().replace("_", "-")
    if key in _LANGUAGE_MODELS:
        language, _legacy_version = _LANGUAGE_MODELS[key]
        return language, "PP-OCRv6_small", None
    short_key = key.split("-", 1)[0]
    if short_key in _LANGUAGE_MODELS:
        language, _legacy_version = _LANGUAGE_MODELS[short_key]
        return language, "PP-OCRv6_small", None
    return None, "PP-OCRv6_small", (
        f"ASR language {source_language!r} has no language-specific OCR route; "
        "the shared PP-OCRv6 small multilingual recognizer is used. "
        "Visible-text script coverage is not guaranteed; human review is recommended."
    )


def _decode_frame_with_ffmpeg(
    video_path: Path,
    timestamp_seconds: float,
) -> np.ndarray | None:
    """Fallback decoder for MP4s OpenCV cannot seek/decode reliably."""
    try:
        result = subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                f"{timestamp_seconds:.3f}",
                "-i",
                str(video_path),
                "-frames:v",
                "1",
                "-f",
                "image2pipe",
                "-vcodec",
                "png",
                "pipe:1",
            ],
            check=False,
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0 or not result.stdout:
        return None
    encoded = np.frombuffer(result.stdout, dtype=np.uint8)
    frame = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
    return frame if frame is not None and frame.size else None


def _sample_frames(
    video_path: Path | str, duration_seconds: float, max_frames: int
) -> tuple[list[tuple[FrameEvidence, np.ndarray]], list[str]]:
    """Sample representative timestamps using OpenCV, with FFmpeg decode fallback."""
    if max_frames < 1:
        raise ValueError("max_frames must be at least 1")
    if duration_seconds <= 0:
        raise ValueError("duration_seconds must be positive")

    path = Path(video_path)
    count = min(max_frames, max(1, int(math.ceil(duration_seconds))))
    timestamps = (
        [0.0]
        if count == 1
        else np.linspace(
            0.0, max(0.0, duration_seconds - 0.05), num=count
        ).tolist()
    )

    capture = cv2.VideoCapture(str(path))
    fps = 0.0
    sampled: list[tuple[FrameEvidence, np.ndarray]] = []
    warnings: list[str] = []
    decoded_times: set[float] = set()
    try:
        if capture.isOpened():
            fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
            for sample_index, timestamp in enumerate(timestamps):
                capture.set(
                    cv2.CAP_PROP_POS_MSEC,
                    float(timestamp) * 1000.0,
                )
                ok, frame = capture.read()
                if not ok or frame is None or frame.size == 0:
                    continue
                decoded_times.add(round(float(timestamp), 3))
                frame_index = (
                    int(round(timestamp * fps))
                    if fps > 0
                    else sample_index
                )
                reasons = ["uniform_sample"]
                if timestamp <= 3.0:
                    reasons.append("hook_window")
                sampled.append((
                    FrameEvidence(
                        timestamp_seconds=float(timestamp),
                        frame_index=max(0, frame_index),
                        reason=reasons,
                        motion_score=0.0,
                    ),
                    frame,
                ))
    finally:
        capture.release()

    # Some downloadable MP4s expose a valid video stream to FFmpeg/ffprobe
    # while OpenCV's random-access seek returns no frames. Retry only missing
    # timestamps through FFmpeg; do not decode the whole video.
    for index, timestamp in enumerate(timestamps):
        if round(float(timestamp), 3) in decoded_times:
            continue
        frame = _decode_frame_with_ffmpeg(path, float(timestamp))
        if frame is None:
            warnings.append(
                f"Could not decode OCR sample at {timestamp:.3f}s with OpenCV or FFmpeg."
            )
            continue
        reasons = ["uniform_sample", "ffmpeg_decode_fallback"]
        if timestamp <= 3.0:
            reasons.append("hook_window")
        frame_index = (
            int(round(timestamp * fps))
            if fps > 0
            else index
        )
        sampled.append((
            FrameEvidence(
                timestamp_seconds=float(timestamp),
                frame_index=max(0, frame_index),
                reason=reasons,
                motion_score=0.0,
            ),
            frame,
        ))

    sampled.sort(key=lambda item: item[0].timestamp_seconds)
    if not sampled:
        raise RuntimeError(
            "OCR sampler could not decode any frames with OpenCV or FFmpeg."
        )
    return sampled, warnings

def extract_ocr_features(
    video_path: Path | str,
    duration_seconds: float,
    *,
    max_frames: int = 12,
    confidence_threshold: float = 0.50,
    prefer_gpu: bool = False,
    source_language: str | None = None,
) -> dict[str, Any]:
    """Run PaddleOCR on representative frames and return timestamped text evidence."""
    frames, sample_warnings = _sample_frames(video_path, duration_seconds, max_frames)
    language, ocr_version, language_note = resolve_ocr_language(source_language)
    spans, engine_name = run_ocr(
        frames, max_frames=max_frames, prefer_gpu=prefer_gpu,
        confidence_threshold=confidence_threshold,
        language=language, ocr_version=ocr_version,
    )
    dumped = [span.model_dump(mode="json") for span in spans]
    accepted = [span for span in dumped if span.get("accepted_candidate")]
    review_count = len(dumped) - len(accepted)
    duplicate_count = sum(
        "overlapping_same_frame_duplicate" in (span.get("quality_flags") or [])
        for span in dumped
    )
    tracks = {
        span.get("track_id")
        for span in dumped
        if span.get("track_id")
    }
    accepted_tracks = {
        span.get("track_id")
        for span in accepted
        if span.get("track_id")
    }

    sampled_frame_ids = {evidence.frame_index for evidence, _ in frames}
    frame_boxes: dict[int, list[list[float]]] = {
        frame_id: [] for frame_id in sampled_frame_ids
    }
    for span in accepted:
        box = span.get("bbox_normalized_xyxy")
        if box and len(box) >= 4:
            frame_boxes.setdefault(int(span["frame_index"]), []).append(
                [float(value) for value in box[:4]]
            )
    frame_areas = {
        frame_id: _normalized_box_union_area(boxes)
        for frame_id, boxes in frame_boxes.items()
    }
    area_ratio = (
        round(sum(frame_areas.values()) / len(frame_areas), 6)
        if frame_areas else None
    )
    frames_with_text = sum(bool(boxes) for boxes in frame_boxes.values())
    frame_text_coverage = (
        round(frames_with_text / len(sampled_frame_ids), 6)
        if sampled_frame_ids else None
    )
    confidence_values = [
        float(span["confidence"])
        for span in accepted
        if span.get("confidence") is not None
    ]
    mean_confidence = (
        round(sum(confidence_values) / len(confidence_values), 6)
        if confidence_values else None
    )
    unique_texts = {
        str(span.get("text_normalized") or span.get("text") or "").casefold()
        for span in accepted
        if str(span.get("text_normalized") or span.get("text") or "").strip()
    }

    notes = list(sample_warnings)
    if language_note:
        notes.append(language_note)
    if dumped and review_count:
        notes.append(
            f"{review_count} raw OCR spans were retained for review; "
            f"{duplicate_count} were overlapping same-frame duplicates."
        )
    if not dumped:
        notes.append("OCR inference completed; no text candidates were detected in sampled frames.")
    status = (
        "partial"
        if sample_warnings or language_note or review_count
        else "complete"
    )
    return {
        "status": status,
        "engine": engine_name,
        "spans": dumped,
        "sampled_frame_count": len(frames),
        "source_language": source_language,
        "selected_language": language,
        "ocr_version": ocr_version,
        "bbox_area_ratio": area_ratio,
        "accepted_count": len(accepted),
        "review_count": review_count,
        "duplicate_count": duplicate_count,
        "accepted_ratio": round(len(accepted) / len(dumped), 6) if dumped else 0.0,
        "track_count": len(tracks),
        "accepted_track_count": len(accepted_tracks),
        "unique_accepted_text_count": len(unique_texts),
        "mean_accepted_confidence": mean_confidence,
        "frame_text_coverage": frame_text_coverage,
        "text_char_count": sum(len(str(item.get("text_normalized") or item.get("text") or "")) for item in accepted),
        "note": " ".join(notes) if notes else (
            f"OCR inference completed on {len(frames)} sampled frames; {len(dumped)} raw text spans."
        ),
    }
