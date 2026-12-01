"""Frame sampling and OCR feature extraction for ShortsLM-FE v4.1."""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from shorts_intelligence.schemas import FrameEvidence
from shorts_intelligence.telemetry.ocr import run_ocr

_LANGUAGE_MODELS: dict[str, tuple[str, str | None]] = {
    "en": ("en", None), "english": ("en", None),
    "hi": ("hi", "PP-OCRv5"), "hindi": ("hi", "PP-OCRv5"),
    "mr": ("mr", "PP-OCRv5"), "marathi": ("mr", "PP-OCRv5"),
    "sa": ("sa", "PP-OCRv5"), "sanskrit": ("sa", "PP-OCRv5"),
    "ta": ("ta", "PP-OCRv5"), "tamil": ("ta", "PP-OCRv5"),
    "te": ("te", "PP-OCRv5"), "telugu": ("te", "PP-OCRv5"),
    "th": ("th", "PP-OCRv5"), "thai": ("th", "PP-OCRv5"),
    "kn": ("ka", "PP-OCRv3"), "kannada": ("ka", "PP-OCRv3"),
}


def resolve_ocr_language(
    source_language: str | None,
) -> tuple[str | None, str | None, str | None]:
    """Resolve ASR language to an OCR model hint without mislabeling unknown text as English.

    ASR language is only a hint: spoken language and on-screen text can differ.
    Unsupported or unknown languages use PaddleOCR's default multilingual model
    rather than forcing the English recognizer, and are explicitly marked partial.
    """
    if not source_language:
        return (
            None,
            None,
            "ASR language unavailable; PaddleOCR default multilingual model used. "
            "Visible-text language coverage is not guaranteed.",
        )
    key = source_language.strip().casefold().replace("_", "-")
    if key in _LANGUAGE_MODELS:
        language, version = _LANGUAGE_MODELS[key]
        return language, version, None
    short_key = key.split("-", 1)[0]
    if short_key in _LANGUAGE_MODELS:
        language, version = _LANGUAGE_MODELS[short_key]
        return language, version, None
    return None, None, (
        f"ASR language {source_language!r} has no configured PaddleOCR model mapping; "
        "PaddleOCR default multilingual model used instead of forcing English. "
        "Visible-text language coverage is not guaranteed."
    )


def _sample_frames(
    video_path: Path | str, duration_seconds: float, max_frames: int
) -> tuple[list[tuple[FrameEvidence, np.ndarray]], list[str]]:
    """Seek to evenly distributed timestamps without decoding every source frame."""
    if max_frames < 1:
        raise ValueError("max_frames must be at least 1")
    if duration_seconds <= 0:
        raise ValueError("duration_seconds must be positive")
    count = min(max_frames, max(1, int(math.ceil(duration_seconds))))
    timestamps = (
        [0.0] if count == 1 else
        np.linspace(0.0, max(0.0, duration_seconds - 0.05), num=count).tolist()
    )
    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        raise RuntimeError(f"OpenCV could not open video for OCR: {video_path}")
    fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
    sampled, warnings = [], []
    try:
        for timestamp in timestamps:
            capture.set(cv2.CAP_PROP_POS_MSEC, float(timestamp) * 1000.0)
            ok, frame = capture.read()
            if not ok or frame is None or frame.size == 0:
                warnings.append(f"Could not decode OCR sample at {timestamp:.3f}s.")
                continue
            frame_index = int(round(timestamp * fps)) if fps > 0 else len(sampled)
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
    if not sampled:
        raise RuntimeError("OCR sampler could not decode any frames from this video.")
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
    tracks = {span.get("track_id") for span in dumped if span.get("track_id")}
    frame_areas = {evidence.frame_index: 0.0 for evidence, _ in frames}
    for span in dumped:
        box = span.get("bbox_normalized_xyxy")
        if not box or len(box) < 4:
            continue
        x1, y1, x2, y2 = (float(v) for v in box[:4])
        area = max(0.0, x2 - x1) * max(0.0, y2 - y1)
        idx = int(span["frame_index"])
        frame_areas[idx] = min(1.0, frame_areas.get(idx, 0.0) + area)
    area_ratio = round(sum(frame_areas.values()) / len(frame_areas), 6) if frame_areas else None

    notes = list(sample_warnings)
    if language_note:
        notes.append(language_note)
    if dumped and not accepted:
        notes.append("OCR ran, but no detections passed the provisional confidence/ambiguity filter.")
    elif not dumped:
        notes.append("OCR inference completed; no text candidates were detected in sampled frames.")
    status = "partial" if sample_warnings or language_note or (dumped and not accepted) else "complete"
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
        "track_count": len(tracks),
        "text_char_count": sum(len(str(s.get("text_normalized") or s.get("text") or "")) for s in dumped),
        "note": " ".join(notes) if notes else (
            f"OCR inference completed on {len(frames)} sampled frames; {len(dumped)} raw text spans."
        ),
    }
