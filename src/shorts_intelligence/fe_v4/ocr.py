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


def _unicode_script(char: str) -> str | None:
    """Return a coarse Unicode script bucket for a single character."""
    code = ord(char)
    if not char.isalpha():
        return None
    if 0x0041 <= code <= 0x024F or 0x1E00 <= code <= 0x1EFF:
        return "Latin"
    ranges = (
        ("Devanagari", 0x0900, 0x097F),
        ("Tamil", 0x0B80, 0x0BFF),
        ("Telugu", 0x0C00, 0x0C7F),
        ("Kannada", 0x0C80, 0x0CFF),
        ("Arabic", 0x0600, 0x06FF),
        ("Thai", 0x0E00, 0x0E7F),
        ("Greek", 0x0370, 0x03FF),
        ("Cyrillic", 0x0400, 0x052F),
        ("Hangul", 0xAC00, 0xD7AF),
        ("Han", 0x4E00, 0x9FFF),
        ("Hiragana", 0x3040, 0x309F),
        ("Katakana", 0x30A0, 0x30FF),
    )
    for name, start, end in ranges:
        if start <= code <= end:
            return name
    return None


def detect_visual_scripts(
    frames: list[tuple[FrameEvidence, np.ndarray]],
    *,
    min_glyphs: int = 2,
    min_share: float = 0.08,
) -> dict[str, Any]:
    """Detect likely scripts in frame pixels using conservative visual heuristics.

    This is a script-routing hint only; it does not transcribe text or infer a
    language. Evidence is deliberately weakly labelled and must be reviewed.
    """
    evidence: Counter[str] = Counter()
    frame_hits: Counter[str] = Counter()
    for _meta, frame in frames:
        if frame is None or frame.size == 0:
            continue
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        height, width = gray.shape[:2]
        # Adaptive threshold isolates dark/light text-like components while
        # avoiding OCR/model inference just to guess the spoken language.
        binary = cv2.adaptiveThreshold(
            gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY_INV, 31, 11,
        )
        count, _, stats, _ = cv2.connectedComponentsWithStats(binary, 8)
        frame_scripts: Counter[str] = Counter()
        for index in range(1, count):
            x, y, w, h, area = stats[index]
            if area < 4 or area > (width * height * 0.02):
                continue
            if w < 2 or h < 4 or h > height * 0.22:
                continue
            if w / max(h, 1) > 12:
                continue
            crop = gray[y:y+h, x:x+w]
            if crop.size == 0:
                continue
            # These aspect/shape heuristics cannot reliably distinguish every
            # script. Keep only coarse candidate groups and report uncertainty.
            ratio = w / max(h, 1)
            if h >= 8 and ratio < 1.35:
                candidates = ("Devanagari", "Tamil", "Telugu", "Kannada", "Arabic", "Thai", "Cyrillic", "Greek")
            else:
                candidates = ("Latin", "Han", "Hangul", "Hiragana", "Katakana")
            for script in candidates:
                frame_scripts[script] += 1
        for script, count_value in frame_scripts.items():
            evidence[script] += count_value
            frame_hits[script] += 1
    total = sum(evidence.values())
    ranked = sorted(evidence.items(), key=lambda item: (-item[1], item[0]))
    candidates = [
        {"script": script, "component_count": count, "share": round(count / total, 4)}
        for script, count in ranked
        if count >= min_glyphs and count / max(total, 1) >= min_share
    ]
    return {
        "status": "heuristic_candidates" if candidates else "no_confident_script",
        "method": "opencv_connected_component_script_hint_v1",
        "scripts": candidates,
        "frames_with_script_candidates": dict(frame_hits),
        "note": "Visual-script candidates are heuristic routing hints, not OCR text, language IDs, or verified labels.",
    }


def resolve_ocr_language(
    source_language: str | None,
) -> tuple[str | None, str | None, str | None]:
    """Resolve a spoken-language hint to a local OCR recognizer.

    Retained for compatibility. New extraction uses visual script candidates
    first and only uses this spoken-language route when no visual script signal
    is detected.
    """
    if not source_language:
        return (
            None, "PP-OCRv5_multilingual",
            "ASR language unavailable; generic recognizer coverage is limited. Review OCR.",
        )
    key = source_language.strip().casefold().replace("_", "-")
    short_key = key.split("-", 1)[0]
    language = _LANGUAGE_ALIASES.get(key, _LANGUAGE_ALIASES.get(short_key, short_key))
    if language in _LANGUAGE_RECOGNIZERS:
        _model, profile = _LANGUAGE_RECOGNIZERS[language]
        return language, profile, "Recognizer selected from spoken-language hint only; visible text may differ."
    if language in _PP_OCRV5_LATIN_LANGUAGES:
        return language, "PP-OCRv5_latin", "Latin OCR recognizer selected from spoken-language hint only."
    if key in _UNSUPPORTED_INDIAN_LANGUAGES or short_key in _UNSUPPORTED_INDIAN_LANGUAGES:
        return None, "UNSUPPORTED", f"No verified local OCR recognizer for spoken language {source_language!r}; visual-script detection is still attempted."
    return None, "PP-OCRv5_multilingual", f"No language-specific OCR route for {source_language!r}; generic recognizer fallback requires review."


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
    """Sample start/hook/end and evenly spaced timestamps, with optional extras."""
    if max_frames < 1:
        raise ValueError("max_frames must be at least 1")
    if duration_seconds <= 0:
        raise ValueError("duration_seconds must be positive")
    count = min(max_frames, max(1, int(math.ceil(duration_seconds))))
    if count == 1:
        base = [0.0]
    else:
        # Reserve denser coverage for the opening and closing context.
        opening = min(3, max(1, count // 4))
        closing = min(2, max(1, count // 8))
        uniform_count = max(1, count - opening - closing)
        base = np.linspace(0.0, max(0.0, duration_seconds - 0.05), num=uniform_count).tolist()
        hook = np.linspace(0.0, min(3.0, max(0.0, duration_seconds - 0.05)), num=opening).tolist()
        tail_start = max(0.0, duration_seconds - min(2.0, duration_seconds))
        tail = np.linspace(tail_start, max(0.0, duration_seconds - 0.05), num=closing).tolist()
        base = sorted({round(float(t), 3) for t in base + hook + tail})
    if extra_timestamps:
        base = sorted({round(float(t), 3) for t in base + extra_timestamps if 0 <= t < duration_seconds})
    # Preserve the user-configured hard cap.
    timestamps = base[:max_frames]
    if len(timestamps) < max_frames and count > 1:
        for candidate in np.linspace(0.0, max(0.0, duration_seconds - 0.05), num=max_frames):
            rounded = round(float(candidate), 3)
            if rounded not in timestamps:
                timestamps.append(rounded)
            if len(timestamps) >= max_frames:
                break
        timestamps.sort()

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


def _visual_script_routes(
    visual_scripts: dict[str, Any],
    spoken_language: str | None,
) -> list[dict[str, str]]:
    scripts = [item["script"] for item in visual_scripts.get("scripts", [])]
    routes = []
    for script in scripts:
        profile = _SCRIPT_PROFILES.get(script)
        language = _SCRIPT_TO_LANGUAGE.get(script)
        if profile and language:
            routes.append({"script": script, "language": language, "profile": profile})
    if not routes:
        language, profile, _ = resolve_ocr_language(spoken_language)
        if profile and profile != "UNSUPPORTED":
            routes.append({
                "script": "spoken_language_fallback",
                "language": language or "",
                "profile": profile,
            })
    # If a video visually suggests multiple scripts, run every supported route;
    # cap at three to bound local CPU/VRAM work on a 4 GB laptop.
    return routes[:3]


def extract_ocr_features(
    video_path: Path | str,
    duration_seconds: float,
    *,
    max_frames: int = 12,
    confidence_threshold: float = 0.50,
    prefer_gpu: bool = False,
    source_language: str | None = None,
    visual_probe: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run OCR on adaptive frames with visual-script routing and QA metadata."""
    visual_probe = visual_probe or {}
    visual_frames = []
    extra_timestamps = []
    for frame in visual_probe.get("sampled_frames", []):
        timestamp = float(frame.get("timestamp_s", 0.0))
        if frame.get("is_cut_candidate"):
            extra_timestamps.append(timestamp)
    frames, sample_warnings = _sample_frames(
        video_path, duration_seconds, max_frames, extra_timestamps=extra_timestamps
    )
    visual_scripts = detect_visual_scripts(frames)
    routes = _visual_script_routes(visual_scripts, source_language)
    if not routes:
        return {
            "status": "unavailable", "engine": "not-run-no-supported-script-route",
            "spans": [], "sampled_frame_count": len(frames),
            "source_language": source_language, "visual_scripts": visual_scripts,
            "recognizer_routes": [], "ocr_version": "UNSUPPORTED",
            "bbox_area_ratio": None, "accepted_count": 0, "review_count": 0,
            "duplicate_count": 0, "accepted_ratio": 0.0, "track_count": 0,
            "accepted_track_count": 0, "unique_accepted_text_count": 0,
            "mean_accepted_confidence": None, "frame_text_coverage": 0.0,
            "text_char_count": 0,
            "note": "No supported visual-script route was detected; OCR is unavailable, not empty.",
        }

    spans_by_key = {}
    route_warnings = []
    engines = []
    for route in routes:
        try:
            spans, engine = run_ocr(
                frames, max_frames=max_frames, prefer_gpu=prefer_gpu,
                confidence_threshold=confidence_threshold,
                language=route["language"], ocr_version=route["profile"],
            )
        except Exception as exc:
            route_warnings.append(f"OCR route {route['script']} failed: {type(exc).__name__}: {exc}")
            continue
        engines.append(engine)
        for span in spans:
            item = span.model_dump(mode="json")
            key = (
                round(float(item.get("timestamp_seconds", 0.0)), 3),
                unicodedata.normalize("NFC", str(item.get("text_normalized") or item.get("text") or "")).casefold(),
                tuple(round(float(v), 3) for v in item.get("bbox_normalized_xyxy", [])[:4]),
            )
            existing = spans_by_key.get(key)
            if existing is None or float(item.get("confidence") or 0) > float(existing.get("confidence") or 0):
                item["visual_script_route"] = route["script"]
                spans_by_key[key] = item
    dumped = sorted(spans_by_key.values(), key=lambda item: (item.get("timestamp_seconds", 0), item.get("frame_index", 0)))
    accepted = [item for item in dumped if item.get("accepted_candidate")]
    review_count = len(dumped) - len(accepted)
    duplicate_count = sum(
        "overlapping_same_frame_duplicate" in (item.get("quality_flags") or [])
        for item in dumped
    )
    tracks = {item.get("track_id") for item in dumped if item.get("track_id")}
    accepted_tracks = {item.get("track_id") for item in accepted if item.get("track_id")}
    frame_ids = {evidence.frame_index for evidence, _ in frames}
    frame_boxes = {frame_id: [] for frame_id in frame_ids}
    for item in accepted:
        box = item.get("bbox_normalized_xyxy")
        if box and len(box) >= 4:
            frame_boxes.setdefault(int(item["frame_index"]), []).append([float(v) for v in box[:4]])
    frame_areas = {frame_id: _normalized_box_union_area(boxes) for frame_id, boxes in frame_boxes.items()}
    area_ratio = round(sum(frame_areas.values()) / len(frame_areas), 6) if frame_areas else None
    frames_with_text = sum(bool(boxes) for boxes in frame_boxes.values())
    coverage = round(frames_with_text / len(frame_ids), 6) if frame_ids else None
    confidences = [float(item["confidence"]) for item in accepted if item.get("confidence") is not None]
    unique_texts = {
        unicodedata.normalize("NFC", str(item.get("text_normalized") or item.get("text") or "")).casefold()
        for item in accepted if str(item.get("text_normalized") or item.get("text") or "").strip()
    }
    status = "partial" if sample_warnings or route_warnings or visual_scripts.get("status") != "heuristic_candidates" or review_count else "complete"
    notes = [*sample_warnings, *route_warnings, visual_scripts.get("note", "")]
    if not dumped:
        notes.append("OCR inference returned no detections on sampled frames; this is not proof of no visible text.")
    return {
        "status": status,
        "engine": ";".join(sorted(set(engines))) or "paddleocr-no-route-succeeded",
        "spans": dumped,
        "sampled_frame_count": len(frames),
        "source_language": source_language,
        "visual_scripts": visual_scripts,
        "recognizer_routes": routes,
        "ocr_version": "+".join(route["profile"] for route in routes),
        "bbox_area_ratio": area_ratio,
        "accepted_count": len(accepted),
        "review_count": review_count,
        "duplicate_count": duplicate_count,
        "accepted_ratio": round(len(accepted) / len(dumped), 6) if dumped else 0.0,
        "track_count": len(tracks),
        "accepted_track_count": len(accepted_tracks),
        "unique_accepted_text_count": len(unique_texts),
        "mean_accepted_confidence": round(sum(confidences) / len(confidences), 6) if confidences else None,
        "frame_text_coverage": coverage,
        "text_char_count": sum(len(str(item.get("text_normalized") or item.get("text") or "")) for item in accepted),
        "note": " ".join(note for note in notes if note),
    }
