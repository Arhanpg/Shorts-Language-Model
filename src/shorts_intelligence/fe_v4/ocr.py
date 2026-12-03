"""Frame sampling and script-aware OCR feature extraction for ShortsLM-FE v4.2.4."""
from __future__ import annotations

import math
import subprocess
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from shorts_intelligence.schemas import FrameEvidence
from shorts_intelligence.telemetry.ocr import _normalized_box_union_area, run_ocr

# Recognizer routes are selected by visible script where available, never by
# assuming spoken language and on-screen text are identical.
_LANGUAGE_ALIASES: dict[str, str] = {
    "english": "en", "portuguese": "pt", "indonesian": "id",
    "spanish": "es", "french": "fr", "german": "de", "thai": "th",
    "tamil": "ta", "telugu": "te", "kannada": "kn", "hindi": "hi",
    "marathi": "mr", "sanskrit": "sa", "nepali": "ne", "maithili": "mai",
    "bihari": "bh", "bhojpuri": "bho", "magahi": "mah", "angika": "ang",
    "haryanvi": "bgc", "newari": "new", "konkani": "gom", "urdu": "ur",
    "sindhi": "sd", "arabic": "ar", "russian": "ru", "greek": "el",
    "chinese": "ch", "zh": "ch", "zh-cn": "ch", "zh-hans": "ch",
    "traditional chinese": "chinese_cht", "zh-tw": "chinese_cht",
    "zh-hant": "chinese_cht", "zh-hk": "chinese_cht",
    "japanese": "japan", "ja": "japan", "korean": "ko", "ko": "ko",
}
_PP_OCRV5_LATIN_LANGUAGES = {
    "af", "az", "bs", "ca", "cs", "cy", "da", "de", "es", "et", "eu",
    "fi", "fr", "ga", "gl", "hr", "hu", "id", "is", "it", "ku", "la",
    "lb", "lt", "mi", "ms", "mt", "nl", "no", "oc", "pl", "qu", "rm",
    "ro", "rs_latin", "sk", "sl", "sq", "sv", "sw", "tl", "tr", "uz",
    "vi", "french", "german",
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
_SCRIPT_PROFILES = {
    "Latin": "PP-OCRv5_latin",
    "Devanagari": "PP-OCRv5_devanagari",
    "Tamil": "PP-OCRv5_tamil",
    "Telugu": "PP-OCRv5_telugu",
    "Kannada": "PP-OCRv3_kannada_review_required",
    "Arabic": "PP-OCRv5_arabic",
    "Thai": "PP-OCRv5_thai",
    "Cyrillic": "PP-OCRv5_cyrillic",
    "Greek": "PP-OCRv5_greek",
    "Hangul": "PP-OCRv5_korean",
    "Han": "PP-OCRv5_multilingual",
    "Hiragana": "PP-OCRv5_multilingual",
    "Katakana": "PP-OCRv5_multilingual",
}
_SCRIPT_TO_LANGUAGE = {
    "Latin": "en", "Devanagari": "hi", "Tamil": "ta", "Telugu": "te",
    "Kannada": "kn", "Arabic": "ur", "Thai": "th", "Cyrillic": "ru",
    "Greek": "el", "Hangul": "ko", "Han": "ch", "Hiragana": "japan",
    "Katakana": "japan",
}


def resolve_ocr_language(source_language: str | None) -> tuple[str | None, str | None, str | None]:
    """Resolve a spoken-language hint; this does not identify visible text script."""
    if not source_language:
        return None, "UNSUPPORTED", "ASR language unavailable; configured OCR language hints only."
    key = source_language.strip().casefold().replace("_", "-")
    short_key = key.split("-", 1)[0]
    language = _LANGUAGE_ALIASES.get(key, _LANGUAGE_ALIASES.get(short_key, short_key))
    if language in _LANGUAGE_RECOGNIZERS:
        _model, profile = _LANGUAGE_RECOGNIZERS[language]
        return language, profile, "Language hint route; on-screen language may differ."
    if language in _PP_OCRV5_LATIN_LANGUAGES:
        return language, "PP-OCRv5_latin", "Latin-script language hint route; on-screen language may differ."
    return None, "UNSUPPORTED", (
        f"No verified scene-text recognizer route for language hint {source_language!r}; "
        "configured fallback routes may still extract supported text."
    )


def _decode_frame_with_ffmpeg(video_path: Path, timestamp_seconds: float) -> np.ndarray | None:
    try:
        result = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
                "-ss", f"{timestamp_seconds:.3f}", "-i", str(video_path),
                "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "pipe:1",
            ],
            check=False, capture_output=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0 or not result.stdout:
        return None
    encoded = np.frombuffer(result.stdout, dtype=np.uint8)
    frame = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
    return frame if frame is not None and frame.size else None


def _sample_frames(
    video_path: Path | str,
    duration_seconds: float,
    max_frames: int,
    *,
    extra_timestamps: list[float] | None = None,
) -> tuple[list[tuple[FrameEvidence, np.ndarray]], list[str]]:
    """Sample opening, hook, tail, uniform coverage, and selected cut candidates."""
    if max_frames < 1:
        raise ValueError("max_frames must be at least 1")
    if duration_seconds <= 0:
        raise ValueError("duration_seconds must be positive")
    budget = min(max_frames, max(1, int(math.ceil(duration_seconds))))
    end_s = max(0.0, duration_seconds - 0.05)
    if budget == 1:
        timestamps = [0.0]
    else:
        opening_count = min(3, max(1, budget // 4))
        tail_count = min(2, max(1, budget // 8))
        cuts = sorted({
            round(float(value), 3) for value in (extra_timestamps or [])
            if 0.0 <= float(value) <= end_s
        })
        cut_budget = min(len(cuts), max(0, budget - opening_count - tail_count - 1))
        selected_cuts = []
        if cut_budget:
            indices = np.linspace(0, len(cuts) - 1, num=cut_budget, dtype=int)
            selected_cuts = [cuts[int(index)] for index in indices]
        uniform_count = max(1, budget - opening_count - tail_count - len(selected_cuts))
        uniform = np.linspace(0.0, end_s, num=uniform_count).tolist()
        opening = np.linspace(0.0, min(3.0, end_s), num=opening_count).tolist()
        tail_start = max(0.0, duration_seconds - min(2.0, duration_seconds))
        tail = np.linspace(tail_start, end_s, num=tail_count).tolist()
        timestamps = sorted({
            round(float(value), 3)
            for value in [*uniform, *opening, *tail, *selected_cuts]
        })
        candidates = np.linspace(0.0, end_s, num=max(budget * 4, budget)).tolist()
        while len(timestamps) < budget:
            remaining = [round(float(value), 3) for value in candidates if round(float(value), 3) not in timestamps]
            if not remaining:
                break
            pick = max(remaining, key=lambda value: min(abs(value - current) for current in timestamps))
            timestamps.append(pick)
            timestamps.sort()
        if len(timestamps) > budget:
            anchors = sorted(set([0.0, round(end_s, 3)] + [value for value in timestamps if value <= 3.0]))
            anchors = anchors[:budget]
            for value in timestamps:
                if len(anchors) >= budget:
                    break
                if value not in anchors:
                    anchors.append(value)
            timestamps = sorted(anchors[:budget])

    path = Path(video_path)
    capture = cv2.VideoCapture(str(path))
    fps = 0.0
    sampled: list[tuple[FrameEvidence, np.ndarray]] = []
    warnings: list[str] = []
    decoded_times: set[float] = set()
    try:
        if capture.isOpened():
            fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
            for sample_index, timestamp in enumerate(timestamps):
                capture.set(cv2.CAP_PROP_POS_MSEC, float(timestamp) * 1000.0)
                ok, frame = capture.read()
                if not ok or frame is None or frame.size == 0:
                    continue
                decoded_times.add(round(float(timestamp), 3))
                frame_index = int(round(timestamp * fps)) if fps > 0 else sample_index
                reasons = ["adaptive_sample"]
                if timestamp <= 3.0:
                    reasons.append("hook_window")
                if extra_timestamps and any(abs(timestamp - float(cut)) <= 0.02 for cut in extra_timestamps):
                    reasons.append("visual_cut_candidate")
                sampled.append((FrameEvidence(
                    timestamp_seconds=float(timestamp),
                    frame_index=max(0, frame_index),
                    reason=reasons,
                    motion_score=0.0,
                ), frame))
    finally:
        capture.release()
    for index, timestamp in enumerate(timestamps):
        if round(float(timestamp), 3) in decoded_times:
            continue
        frame = _decode_frame_with_ffmpeg(path, float(timestamp))
        if frame is None:
            warnings.append(f"Could not decode OCR sample at {timestamp:.3f}s with OpenCV or FFmpeg.")
            continue
        frame_index = int(round(timestamp * fps)) if fps > 0 else index
        reasons = ["adaptive_sample", "ffmpeg_decode_fallback"]
        if timestamp <= 3.0:
            reasons.append("hook_window")
        if extra_timestamps and any(abs(timestamp - float(cut)) <= 0.02 for cut in extra_timestamps):
            reasons.append("visual_cut_candidate")
        sampled.append((FrameEvidence(
            timestamp_seconds=float(timestamp),
            frame_index=max(0, frame_index),
            reason=reasons,
            motion_score=0.0,
        ), frame))
    sampled.sort(key=lambda item: item[0].timestamp_seconds)
    if not sampled:
        raise RuntimeError("OCR sampler could not decode any frames with OpenCV or FFmpeg.")
    return sampled, warnings


def _build_recognizer_routes(
    source_language: str | None,
    additional_languages: tuple[str, ...] = ("en",),
) -> tuple[list[dict[str, str]], list[str]]:
    """Use the spoken-language hint plus explicit caption-language fallbacks."""
    routes: list[dict[str, str]] = []
    warnings: list[str] = []
    hints: list[tuple[str, str]] = []
    if source_language:
        hints.append((source_language, "asr_language"))
    else:
        warnings.append("ASR language unavailable; only configured caption-language hints will be used.")
    hints.extend((language, "configured_caption_hint") for language in additional_languages)
    seen_profiles: set[str] = set()
    for hint, source in hints:
        language, profile, note = resolve_ocr_language(hint)
        if profile == "UNSUPPORTED" or not language:
            if note:
                warnings.append(note)
            continue
        if profile in seen_profiles:
            continue
        seen_profiles.add(profile)
        routes.append({
            "language": language,
            "profile": profile,
            "hint": hint,
            "hint_source": source,
        })
    return routes[:3], warnings


def _unicode_script(char: str) -> str | None:
    """Coarse script bucket for Unicode characters actually returned by OCR."""
    code = ord(char)
    if not char.isalpha():
        return None
    if 0x0041 <= code <= 0x024F or 0x1E00 <= code <= 0x1EFF:
        return "Latin"
    ranges = (
        ("Devanagari", 0x0900, 0x097F), ("Tamil", 0x0B80, 0x0BFF),
        ("Telugu", 0x0C00, 0x0C7F), ("Kannada", 0x0C80, 0x0CFF),
        ("Arabic", 0x0600, 0x06FF), ("Thai", 0x0E00, 0x0E7F),
        ("Greek", 0x0370, 0x03FF), ("Cyrillic", 0x0400, 0x052F),
        ("Hangul", 0xAC00, 0xD7AF), ("Han", 0x4E00, 0x9FFF),
        ("Hiragana", 0x3040, 0x309F), ("Katakana", 0x30A0, 0x30FF),
    )
    for name, lower, upper in ranges:
        if lower <= code <= upper:
            return name
    return None


def extract_ocr_features(
    video_path: Path | str,
    duration_seconds: float,
    *,
    max_frames: int = 12,
    confidence_threshold: float = 0.50,
    prefer_gpu: bool = False,
    source_language: str | None = None,
    visual_probe: dict[str, Any] | None = None,
    additional_languages: tuple[str, ...] = ("en",),
) -> dict[str, Any]:
    """Run bounded OCR routes and record the actual recognized-text script mix."""
    visual_probe = visual_probe or {}
    cut_timestamps = [
        float(frame["timestamp_s"])
        for frame in visual_probe.get("sampled_frames", [])
        if frame.get("is_cut_candidate") and frame.get("timestamp_s") is not None
    ]
    frames, sample_warnings = _sample_frames(
        video_path, duration_seconds, max_frames, extra_timestamps=cut_timestamps
    )
    routes, route_warnings = _build_recognizer_routes(source_language, additional_languages)
    if not routes:
        return {
            "status": "unavailable",
            "engine": "not-run-no-supported-language-route",
            "spans": [],
            "sampled_frame_count": len(frames),
            "sampled_timestamps_seconds": [meta.timestamp_seconds for meta, _ in frames],
            "source_language": source_language,
            "recognizer_routes": [],
            "recognized_scripts": {},
            "ocr_version": "UNSUPPORTED",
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
            "note": "No configured OCR recognizer route is available; OCR is unavailable, not empty.",
        }
    spans_by_key: dict[tuple[Any, ...], dict[str, Any]] = {}
    engines: list[str] = []
    failed_routes: list[str] = []
    for route in routes:
        try:
            spans, engine = run_ocr(
                frames, max_frames=max_frames, prefer_gpu=prefer_gpu,
                confidence_threshold=confidence_threshold,
                language=route["language"], ocr_version=route["profile"],
            )
        except Exception as exc:
            failed_routes.append(f"{route['profile']}: {type(exc).__name__}: {exc}")
            continue
        engines.append(engine)
        for span in spans:
            item = span.model_dump(mode="json")
            normalized = unicodedata.normalize(
                "NFC", str(item.get("text_normalized") or item.get("text") or "")
            )
            item["text_normalized"] = normalized
            key = (
                round(float(item.get("timestamp_seconds", 0.0)), 3),
                normalized.casefold(),
                tuple(round(float(value), 3) for value in item.get("bbox_normalized_xyxy", [])[:4]),
            )
            item["recognizer_route"] = route
            previous = spans_by_key.get(key)
            if previous is None or float(item.get("confidence") or 0) > float(previous.get("confidence") or 0):
                spans_by_key[key] = item
    dumped = sorted(
        spans_by_key.values(),
        key=lambda item: (item.get("timestamp_seconds", 0), item.get("frame_index", 0)),
    )
    accepted = [item for item in dumped if item.get("accepted_candidate")]
    review_count = len(dumped) - len(accepted)
    duplicate_count = sum(
        "overlapping_same_frame_duplicate" in (item.get("quality_flags") or [])
        for item in dumped
    )
    tracks = {item.get("track_id") for item in dumped if item.get("track_id")}
    accepted_tracks = {item.get("track_id") for item in accepted if item.get("track_id")}
    frame_ids = {meta.frame_index for meta, _ in frames}
    frame_boxes = {frame_id: [] for frame_id in frame_ids}
    for item in accepted:
        box = item.get("bbox_normalized_xyxy")
        if box and len(box) >= 4:
            frame_boxes.setdefault(int(item["frame_index"]), []).append(
                [float(value) for value in box[:4]]
            )
    frame_areas = {
        frame_id: _normalized_box_union_area(boxes)
        for frame_id, boxes in frame_boxes.items()
    }
    area_ratio = round(sum(frame_areas.values()) / len(frame_areas), 6) if frame_areas else None
    frames_with_text = sum(bool(boxes) for boxes in frame_boxes.values())
    frame_coverage = round(frames_with_text / len(frame_ids), 6) if frame_ids else None
    confidence_values = [
        float(item["confidence"]) for item in accepted if item.get("confidence") is not None
    ]
    recognized_scripts: Counter[str] = Counter()
    for item in dumped:
        recognized_text = str(item.get("text_normalized") or item.get("text") or "")
        for char in recognized_text:
            script = _unicode_script(char)
            if script:
                recognized_scripts[script] += 1
    unique_texts = {
        unicodedata.normalize(
            "NFC", str(item.get("text_normalized") or item.get("text") or "")
        ).casefold()
        for item in accepted
        if str(item.get("text_normalized") or item.get("text") or "").strip()
    }
    notes = [*sample_warnings, *route_warnings, *failed_routes]
    if not dumped:
        notes.append(
            "OCR returned no text on sampled frames with configured recognizers; "
            "this does not prove that no visible text exists."
        )
    if failed_routes and engines:
        status = "partial"
    elif failed_routes:
        status = "failed"
    elif sample_warnings or route_warnings or review_count or not dumped:
        status = "partial"
    else:
        status = "complete"
    return {
        "status": status,
        "engine": ";".join(sorted(set(engines))) or "paddleocr-no-route-succeeded",
        "spans": dumped,
        "sampled_frame_count": len(frames),
        "sampled_timestamps_seconds": [meta.timestamp_seconds for meta, _ in frames],
        "source_language": source_language,
        "recognizer_routes": routes,
        "recognized_scripts": dict(recognized_scripts),
        "ocr_version": "+".join(route["profile"] for route in routes),
        "bbox_area_ratio": area_ratio,
        "accepted_count": len(accepted),
        "review_count": review_count,
        "duplicate_count": duplicate_count,
        "accepted_ratio": round(len(accepted) / len(dumped), 6) if dumped else 0.0,
        "track_count": len(tracks),
        "accepted_track_count": len(accepted_tracks),
        "unique_accepted_text_count": len(unique_texts),
        "mean_accepted_confidence": (
            round(sum(confidence_values) / len(confidence_values), 6)
            if confidence_values else None
        ),
        "frame_text_coverage": frame_coverage,
        "text_char_count": sum(
            len(str(item.get("text_normalized") or item.get("text") or ""))
            for item in accepted
        ),
        "note": " ".join(note for note in notes if note) or (
            f"OCR completed on {len(frames)} sampled frames using {len(routes)} recognizer route(s)."
        ),
    }
