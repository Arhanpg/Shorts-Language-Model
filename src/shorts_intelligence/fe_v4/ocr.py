"""Frame sampling and script-aware OCR feature extraction for ShortsLM-FE v4.2.3."""
from __future__ import annotations

import math
import subprocess
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from shorts_intelligence.schemas import FrameEvidence
from shorts_intelligence.telemetry.ocr import _normalized_box_union_area, run_ocr

# OCR model routing uses the *visual-script recognizer*, not just a language hint.
# PaddleOCR 3.7's PP-OCRv6 recognizer covers English, Chinese/Japanese and 46
# Latin-script languages. The following documented PP-OCRv5/v3 recognizers are
# selected explicitly for supported Indian and other non-Latin scripts.
_LANGUAGE_ALIASES: dict[str, str] = {
    "english": "en",
    "portuguese": "pt",
    "indonesian": "id",
    "spanish": "es",
    "french": "fr",
    "german": "de",
    "thai": "th",
    "tamil": "ta",
    "telugu": "te",
    "kannada": "kn",
    "hindi": "hi",
    "marathi": "mr",
    "sanskrit": "sa",
    "nepali": "ne",
    "maithili": "mai",
    "bihari": "bh",
    "bhojpuri": "bho",
    "magahi": "mah",
    "angika": "ang",
    "haryanvi": "bgc",
    "newari": "new",
    "konkani": "gom",
    "urdu": "ur",
    "sindhi": "sd",
    "arabic": "ar",
    "russian": "ru",
    "greek": "el",
    "chinese": "ch",
    "zh": "ch",
    "zh-cn": "ch",
    "zh-hans": "ch",
    "traditional chinese": "chinese_cht",
    "zh-tw": "chinese_cht",
    "zh-hant": "chinese_cht",
    "zh-hk": "chinese_cht",
    "japanese": "japan",
    "ja": "japan",
    "korean": "ko",
    "ko": "ko",
}
_PP_OCRV5_LATIN_LANGUAGES = {
    "af", "az", "bs", "ca", "cs", "cy", "da", "de", "es", "et", "eu",
    "fi", "fr", "ga", "gl", "hr", "hu", "id", "is", "it", "ku", "la",
    "lb", "lt", "lv", "mi", "ms", "mt", "nl", "no", "oc", "pl", "pt",
    "qu", "rm", "ro", "rs_latin", "sk", "sl", "sq", "sv", "sw", "tl",
    "tr", "uz", "vi", "french", "german",
}
_LANGUAGE_RECOGNIZERS = {
    "en": ("en_PP-OCRv5_mobile_rec", "PP-OCRv5_english"),
    "ch": ("PP-OCRv5_mobile_rec", "PP-OCRv5_multilingual"),
    "chinese_cht": ("PP-OCRv5_mobile_rec", "PP-OCRv5_multilingual"),
    "japan": ("PP-OCRv5_mobile_rec", "PP-OCRv5_multilingual"),
    "hi": ("devanagari_PP-OCRv5_mobile_rec", "PP-OCRv5_devanagari"),
    "mr": ("devanagari_PP-OCRv5_mobile_rec", "PP-OCRv5_devanagari"),
    "ne": ("devanagari_PP-OCRv5_mobile_rec", "PP-OCRv5_devanagari"),
    "sa": ("devanagari_PP-OCRv5_mobile_rec", "PP-OCRv5_devanagari"),
    "bh": ("devanagari_PP-OCRv5_mobile_rec", "PP-OCRv5_devanagari"),
    "bho": ("devanagari_PP-OCRv5_mobile_rec", "PP-OCRv5_devanagari"),
    "mai": ("devanagari_PP-OCRv5_mobile_rec", "PP-OCRv5_devanagari"),
    "mah": ("devanagari_PP-OCRv5_mobile_rec", "PP-OCRv5_devanagari"),
    "new": ("devanagari_PP-OCRv5_mobile_rec", "PP-OCRv5_devanagari"),
    "gom": ("devanagari_PP-OCRv5_mobile_rec", "PP-OCRv5_devanagari"),
    "ang": ("devanagari_PP-OCRv5_mobile_rec", "PP-OCRv5_devanagari"),
    "bgc": ("devanagari_PP-OCRv5_mobile_rec", "PP-OCRv5_devanagari"),
    "sck": ("devanagari_PP-OCRv5_mobile_rec", "PP-OCRv5_devanagari"),
    "ta": ("ta_PP-OCRv5_mobile_rec", "PP-OCRv5_tamil"),
    "te": ("te_PP-OCRv5_mobile_rec", "PP-OCRv5_telugu"),
    # PaddleOCR's docs conflict on the 'ka' code (Georgian in one table, but
    # its ka_* checkpoint is described as Kannada). Use the explicit checkpoint.
    "kn": ("ka_PP-OCRv3_mobile_rec", "PP-OCRv3_kannada_review_required"),
    "ur": ("arabic_PP-OCRv5_mobile_rec", "PP-OCRv5_arabic"),
    "sd": ("arabic_PP-OCRv5_mobile_rec", "PP-OCRv5_arabic"),
    "ar": ("arabic_PP-OCRv5_mobile_rec", "PP-OCRv5_arabic"),
    "th": ("th_PP-OCRv5_mobile_rec", "PP-OCRv5_thai"),
    "el": ("el_PP-OCRv5_mobile_rec", "PP-OCRv5_greek"),
    "ru": ("cyrillic_PP-OCRv5_mobile_rec", "PP-OCRv5_cyrillic"),
    "be": ("eslav_PP-OCRv5_mobile_rec", "PP-OCRv5_east_slavic"),
    "ko": ("korean_PP-OCRv5_mobile_rec", "PP-OCRv5_korean"),
}
_UNSUPPORTED_INDIAN_LANGUAGES = {
    "as", "asm", "assamese", "bn", "ben", "bengali", "gu", "guj", "gujarati",
    "ml", "mal", "malayalam", "or", "ori", "odia", "oriya", "pa", "pan",
    "punjabi", "pnb", "mni", "manipuri", "brx", "bodo", "doi", "dogri",
    "ks", "kashmiri", "sat", "santali", "mni-meitei",
}


def resolve_ocr_language(
    source_language: str | None,
) -> tuple[str | None, str | None, str | None]:
    """Resolve the spoken-language hint to a verified local OCR recognizer.

    ASR language is only a hint: visible text can use a different script or be
    multilingual. Unknown/unsupported languages must not silently use an
    unrelated recognizer.
    """
    if not source_language:
        return (
            None,
            "PP-OCRv5_multilingual",
            "ASR language unavailable; PP-OCRv5 mobile general recognizer covers "
            "Simplified/Traditional Chinese, English and Japanese. Other scripts may be missed; "
            "review visible text manually.",
        )

    key = source_language.strip().casefold().replace("_", "-")
    short_key = key.split("-", 1)[0]
    language = _LANGUAGE_ALIASES.get(key, _LANGUAGE_ALIASES.get(short_key, short_key))

    if language in _LANGUAGE_RECOGNIZERS:
        _model, profile = _LANGUAGE_RECOGNIZERS[language]
        note = (
            "Recognizer selected from the ASR spoken-language hint only; "
            "on-screen text may use another or multiple scripts. Human-review "
            "OCR spans before using them as labels."
        )
        if language == "kn":
            note += (
                " Kannada uses the explicit PP-OCRv3 ka checkpoint because "
                "PaddleOCR documentation is inconsistent about the ka language code."
            )
        return language, profile, note

    if language in _PP_OCRV5_LATIN_LANGUAGES:
        return language, "PP-OCRv5_latin", (
            "PP-OCRv5 Latin recognizer selected from the ASR spoken-language hint; "
            "on-screen text may use another or multiple scripts. Human-review "
            "OCR spans before using them as labels."
        )

    if key in _UNSUPPORTED_INDIAN_LANGUAGES or short_key in _UNSUPPORTED_INDIAN_LANGUAGES:
        return None, "UNSUPPORTED", (
            f"Local PaddleOCR has no verified scene-text recognizer for "
            f"{source_language!r}. OCR was not run rather than substituting an "
            "unrelated script model. Keep this clip out of OCR-dependent training "
            "until a validated local model is added."
        )

    return None, "UNSUPPORTED", (
        f"Language {source_language!r} has no verified local recognizer route. "
        "OCR was not run to avoid silently returning text from an unrelated script."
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
    language, ocr_version, language_note = resolve_ocr_language(source_language)
    if ocr_version == "UNSUPPORTED":
        return {
            "status": "unavailable",
            "engine": "not-run-unsupported-language",
            "spans": [],
            "sampled_frame_count": 0,
            "source_language": source_language,
            "selected_language": None,
            "ocr_version": ocr_version,
            "bbox_area_ratio": None,
            "accepted_count": 0,
            "review_count": 0,
            "duplicate_count": 0,
            "accepted_ratio": 0.0,
            "track_count": 0,
            "accepted_track_count": 0,
            "unique_accepted_text_count": 0,
            "mean_accepted_confidence": None,
            "frame_text_coverage": None,
            "text_char_count": 0,
            "note": language_note or "OCR route unsupported.",
        }
    frames, sample_warnings = _sample_frames(video_path, duration_seconds, max_frames)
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
