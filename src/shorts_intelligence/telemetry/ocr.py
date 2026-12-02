"""Cached, batched PaddleOCR adapter for ShortsLM frame evidence."""

from __future__ import annotations

import logging
import os
import threading
import time
from collections import OrderedDict
from difflib import SequenceMatcher
from typing import Any

import numpy as np

from shorts_intelligence.schemas import FrameEvidence, OCRSpan

logger = logging.getLogger(__name__)


class OCRError(RuntimeError):
    """Raised when an OCR engine fails to initialize or execute."""


# A process-wide cache avoids loading one OCR network per feature-worker thread.
# PaddleOCR predictor calls are protected separately: frame sampling, decoding, ASR
# and audio analysis remain concurrent, while one CPU OCR predictor is reused safely.
_ENGINE_CACHE: OrderedDict[tuple[Any, ...], tuple[Any, str]] = OrderedDict()
_ENGINE_CACHE_LOCK = threading.RLock()
_ENGINE_INFERENCE_LOCK = threading.RLock()
_MAX_CACHED_ENGINES = 8
_OCR_DETECTION_MODEL = "PP-OCRv6_small_det"
_OCR_DEFAULT_RECOGNITION_MODEL = "PP-OCRv5_mobile_rec"
_OCR_RECOGNIZERS = {
    "en": ("en_PP-OCRv5_mobile_rec", "pp-ocrv5-english"),
    "ch": ("PP-OCRv5_mobile_rec", "pp-ocrv5-multilingual"),
    "chinese_cht": ("PP-OCRv5_mobile_rec", "pp-ocrv5-multilingual"),
    "japan": ("PP-OCRv5_mobile_rec", "pp-ocrv5-multilingual"),
    "af": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "az": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "bs": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "ca": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "cs": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "cy": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "da": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "de": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "es": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "et": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "eu": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "fi": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "fr": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "ga": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "gl": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "hr": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "hu": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "id": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "is": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "it": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "ku": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "la": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "lb": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "lt": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "lv": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "mi": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "ms": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "mt": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "nl": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "no": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "oc": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "pl": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "pt": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "qu": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "rm": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "ro": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "rs_latin": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "sk": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "sl": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "sq": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "sv": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "sw": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "tl": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "tr": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "uz": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "vi": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "french": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "german": ("latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
    "hi": ("devanagari_PP-OCRv5_mobile_rec", "pp-ocrv5-devanagari"),
    "mr": ("devanagari_PP-OCRv5_mobile_rec", "pp-ocrv5-devanagari"),
    "ne": ("devanagari_PP-OCRv5_mobile_rec", "pp-ocrv5-devanagari"),
    "sa": ("devanagari_PP-OCRv5_mobile_rec", "pp-ocrv5-devanagari"),
    "bh": ("devanagari_PP-OCRv5_mobile_rec", "pp-ocrv5-devanagari"),
    "bho": ("devanagari_PP-OCRv5_mobile_rec", "pp-ocrv5-devanagari"),
    "mai": ("devanagari_PP-OCRv5_mobile_rec", "pp-ocrv5-devanagari"),
    "mah": ("devanagari_PP-OCRv5_mobile_rec", "pp-ocrv5-devanagari"),
    "new": ("devanagari_PP-OCRv5_mobile_rec", "pp-ocrv5-devanagari"),
    "gom": ("devanagari_PP-OCRv5_mobile_rec", "pp-ocrv5-devanagari"),
    "ang": ("devanagari_PP-OCRv5_mobile_rec", "pp-ocrv5-devanagari"),
    "bgc": ("devanagari_PP-OCRv5_mobile_rec", "pp-ocrv5-devanagari"),
    "sck": ("devanagari_PP-OCRv5_mobile_rec", "pp-ocrv5-devanagari"),
    "ta": ("ta_PP-OCRv5_mobile_rec", "pp-ocrv5-tamil"),
    "te": ("te_PP-OCRv5_mobile_rec", "pp-ocrv5-telugu"),
    "kn": ("ka_PP-OCRv3_mobile_rec", "pp-ocrv3-kannada-review-required"),
    "ur": ("arabic_PP-OCRv5_mobile_rec", "pp-ocrv5-arabic"),
    "sd": ("arabic_PP-OCRv5_mobile_rec", "pp-ocrv5-arabic"),
    "ar": ("arabic_PP-OCRv5_mobile_rec", "pp-ocrv5-arabic"),
    "th": ("th_PP-OCRv5_mobile_rec", "pp-ocrv5-thai"),
    "el": ("el_PP-OCRv5_mobile_rec", "pp-ocrv5-greek"),
    "ru": ("cyrillic_PP-OCRv5_mobile_rec", "pp-ocrv5-cyrillic"),
    "be": ("eslav_PP-OCRv5_mobile_rec", "pp-ocrv5-east-slavic"),
    "ko": ("korean_PP-OCRv5_mobile_rec", "pp-ocrv5-korean"),
}
_OCR_CPU_THREADS = max(4, min(6, (os.cpu_count() or 8) // 2))
_OCR_RECOGNITION_BATCH_SIZE = 8


def _freeze_cache_value(value: Any) -> Any:
    """Convert nested model constructor options into deterministic hashable keys."""
    if isinstance(value, dict):
        return tuple(
            (str(key), _freeze_cache_value(item))
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        )
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_cache_value(item) for item in value)
    if isinstance(value, set):
        return tuple(sorted(_freeze_cache_value(item) for item in value))
    return value


def _cached_paddle_engine(
    factory: Any,
    options: dict[str, Any],
) -> tuple[Any, str, bool]:
    key = tuple(
        (name, _freeze_cache_value(value))
        for name, value in sorted(options.items())
    )
    with _ENGINE_CACHE_LOCK:
        cached = _ENGINE_CACHE.get(key)
        if cached is not None:
            _ENGINE_CACHE.move_to_end(key)
            engine, version = cached
            return engine, version, True

        try:
            engine = factory(**options)
            version = "paddleocr-3"
        except TypeError:
            # Compatibility path for legacy PaddleOCR 2.x constructor signatures.
            legacy_options: dict[str, Any] = {
                "use_angle_cls": True,
                "show_log": False,
                "use_gpu": options.get("device") == "gpu:0",
            }
            # Do not force English when the source language has no verified model
            # route. Omitting lang allows the installed PaddleOCR package default;
            # the caller marks that fallback for human review.
            if options.get("lang"):
                legacy_options["lang"] = options["lang"]
            engine = factory(**legacy_options)
            version = "paddleocr-2"

        _ENGINE_CACHE[key] = (engine, version)
        # Drop only the cache reference. An in-flight worker may already hold
        # the evicted engine while waiting for the inference lock; closing it here
        # could race with that pending prediction. Python releases it after use.
        while len(_ENGINE_CACHE) > _MAX_CACHED_ENGINES:
            _ENGINE_CACHE.popitem(last=False)
        return engine, version, False


def _paddle_predict_batch(
    engine: Any,
    images: list[np.ndarray],
    expected_count: int,
) -> list[Any]:
    if not images:
        return []
    batch_size = min(4, len(images))
    with _ENGINE_INFERENCE_LOCK:
        try:
            results = list(engine.predict(images, batch_size=batch_size))
            if len(results) != expected_count:
                raise OCRError(
                    f"PaddleOCR batch returned {len(results)} results for {expected_count} frames."
                )
            return results
        except TypeError:
            try:
                results = list(engine.predict(images))
                if len(results) != expected_count:
                    raise OCRError("PaddleOCR returned an unexpected batch result count.")
                return results
            except Exception:
                return [engine.predict(image) for image in images]
        except Exception as batch_error:
            logger.warning(
                "PaddleOCR batch inference failed; retrying frames individually: %s",
                batch_error,
            )
            return [engine.predict(image) for image in images]


def _paddle_predict_legacy(engine: Any, image: np.ndarray) -> Any:
    with _ENGINE_INFERENCE_LOCK:
        return engine.ocr(image, cls=True) or []


def _result_payload(result: Any) -> dict[str, Any]:
    data = getattr(result, "json", {})
    if callable(data):
        data = data()
    if not isinstance(data, dict):
        return {}
    nested = data.get("res")
    return nested if isinstance(nested, dict) else data


def _ocr_script(text: str) -> str:
    ranges = {
        "Latn": ((0x0041, 0x024F), (0x1E00, 0x1EFF)),
        "Arab": ((0x0600, 0x06FF), (0x0750, 0x077F)),
        "Hebr": ((0x0590, 0x05FF),),
        "Deva": ((0x0900, 0x097F),),
        "Guru": ((0x0A00, 0x0A7F),),
        "Gujr": ((0x0A80, 0x0AFF),),
        "Beng": ((0x0980, 0x09FF),),
        "Orya": ((0x0B00, 0x0B7F),),
        "Taml": ((0x0B80, 0x0BFF),),
        "Telu": ((0x0C00, 0x0C7F),),
        "Knda": ((0x0C80, 0x0CFF),),
        "Mlym": ((0x0D00, 0x0D7F),),
        "Thai": ((0x0E00, 0x0E7F),),
        "Cyrl": ((0x0400, 0x052F),),
        "Grek": ((0x0370, 0x03FF),),
        "Mtei": ((0xABC0, 0xABFF),),
        "Olck": ((0x1C50, 0x1C7F),),
        "Hang": ((0xAC00, 0xD7AF), (0x1100, 0x11FF)),
        "Hani": ((0x4E00, 0x9FFF),),
    }
    found = set()
    for char in text:
        for label, blocks in ranges.items():
            if any(start <= ord(char) <= end for start, end in blocks):
                found.add(label)
                break
    return "Zyyy" if not found else "Mixed" if len(found) > 1 else next(iter(found))


def _bbox_iou(left: list[float] | None, right: list[float] | None) -> float:
    if not left or not right:
        return 1.0
    x1, y1 = max(left[0], right[0]), max(left[1], right[1])
    x2, y2 = min(left[2], right[2]), min(left[3], right[3])
    intersection = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    area_left = max(0.0, left[2] - left[0]) * max(0.0, left[3] - left[1])
    area_right = max(0.0, right[2] - right[0]) * max(0.0, right[3] - right[1])
    union = area_left + area_right - intersection
    return intersection / union if union > 0 else 0.0


def _enrich_ocr_spans(spans, selected_frames, confidence_threshold: float):
    """Preserve raw detections while adding duplicate QA and meaningful text tracks."""
    import unicodedata

    dimensions = {
        evidence.frame_index: (image.shape[1], image.shape[0])
        for evidence, image in selected_frames
    }
    sample_times = sorted({float(evidence.timestamp_seconds) for evidence, _ in selected_frames})
    gaps = [
        right - left
        for left, right in zip(sample_times, sample_times[1:], strict=False)
        if right > left
    ]
    median_gap = float(np.median(gaps)) if gaps else 1.0
    max_track_gap = max(2.0, min(8.0, median_gap * 2.25))

    prepared = []
    by_frame: dict[int, list[Any]] = {}
    for span in spans:
        normalized_text = " ".join(unicodedata.normalize("NFC", span.text).split())
        width, height = dimensions.get(span.frame_index, (0, 0))
        box = span.bbox_xyxy
        normalized_box = None
        if box and width > 0 and height > 0 and len(box) >= 4:
            normalized_box = [
                min(1.0, max(0.0, float(box[0]) / width)),
                min(1.0, max(0.0, float(box[1]) / height)),
                min(1.0, max(0.0, float(box[2]) / width)),
                min(1.0, max(0.0, float(box[3]) / height)),
            ]

        script = _ocr_script(normalized_text)
        flags = []
        if span.confidence < confidence_threshold:
            flags.append("below_provisional_confidence_threshold")
        short_ambiguous = len(normalized_text) == 1 and script in {"Latn", "Zyyy"}
        if short_ambiguous:
            flags.append("short_text_candidate")
        if 1 < len(normalized_text) <= 2:
            flags.append("very_short_text_candidate")
        if normalized_box is None:
            flags.append("missing_or_invalid_bbox")
        if normalized_box and (
            normalized_box[0] <= 0.005
            or normalized_box[1] <= 0.005
            or normalized_box[2] >= 0.995
            or normalized_box[3] >= 0.995
        ):
            flags.append("bbox_touches_frame_edge")

        duplicate = False
        if normalized_box:
            for previous in by_frame.get(span.frame_index, []):
                previous_box = previous.bbox_normalized_xyxy
                if not previous_box or _bbox_iou(normalized_box, previous_box) < 0.70:
                    continue
                previous_text = previous.text_normalized.casefold()
                current_text = normalized_text.casefold()
                similarity = SequenceMatcher(None, current_text, previous_text).ratio()
                if similarity >= 0.60 or current_text in previous_text or previous_text in current_text:
                    duplicate = True
                    break
        if duplicate:
            flags.append("overlapping_same_frame_duplicate")

        accepted = (
            span.confidence >= confidence_threshold
            and not short_ambiguous
            and not any(flag in flags for flag in (
                "very_short_text_candidate",
                "bbox_touches_frame_edge",
                "missing_or_invalid_bbox",
            ))
            and not duplicate
        )
        enriched = span.model_copy(update={
            "text_normalized": normalized_text,
            "script": script,
            "bbox_normalized_xyxy": normalized_box,
            "quality_status": "accepted_candidate" if accepted else "needs_review",
            "quality_flags": flags,
            "accepted_candidate": accepted,
        })
        prepared.append(enriched)
        by_frame.setdefault(span.frame_index, []).append(enriched)

    # Track repeated strings between sampled frames. The sampling interval in
    # the pilot was often about 1.36s, so the former 1.25s limit prevented
    # persistent on-screen text from ever becoming a temporal track.
    tracks = []
    output = []
    for span in sorted(prepared, key=lambda item: (item.timestamp_seconds, item.frame_index)):
        key = span.text_normalized.casefold() if span.text_normalized else span.text.casefold()
        best_track = None
        best_score = 0.0
        for track in tracks:
            gap = span.timestamp_seconds - track["last_time"]
            if gap < 0 or gap > max_track_gap:
                continue
            similarity = SequenceMatcher(None, key, track["key"]).ratio()
            if similarity < 0.88:
                continue
            overlap = _bbox_iou(span.bbox_normalized_xyxy, track["last_box"])
            score = similarity * (0.5 + 0.5 * overlap)
            if (overlap >= 0.15 or similarity >= 0.97) and score > best_score:
                best_track, best_score = track, score
        if best_track is None:
            best_track = {
                "key": key,
                "track_id": f"ocr_{len(tracks):05d}",
                "first_time": span.timestamp_seconds,
                "last_time": span.timestamp_seconds,
                "last_box": span.bbox_normalized_xyxy,
            }
            tracks.append(best_track)
        best_track["last_time"] = span.timestamp_seconds
        best_track["last_box"] = span.bbox_normalized_xyxy
        output.append(span.model_copy(update={
            "track_id": best_track["track_id"],
            "track_start_seconds": best_track["first_time"],
            "track_end_seconds": best_track["last_time"],
        }))
    return output


def _normalized_box_union_area(boxes: list[list[float]]) -> float:
    """Exact union area for normalized rectangles, avoiding duplicate-box inflation."""
    valid = [
        [max(0.0, min(1.0, float(v))) for v in box[:4]]
        for box in boxes if box and len(box) >= 4
    ]
    valid = [box for box in valid if box[2] > box[0] and box[3] > box[1]]
    if not valid:
        return 0.0
    x_edges = sorted({value for box in valid for value in (box[0], box[2])})
    total = 0.0
    for left, right in zip(x_edges, x_edges[1:], strict=False):
        if right <= left:
            continue
        middle = (left + right) / 2
        intervals = sorted(
            (box[1], box[3])
            for box in valid
            if box[0] < middle < box[2]
        )
        covered_y = 0.0
        if intervals:
            low, high = intervals[0]
            for next_low, next_high in intervals[1:]:
                if next_low <= high:
                    high = max(high, next_high)
                else:
                    covered_y += high - low
                    low, high = next_low, next_high
            covered_y += high - low
        total += (right - left) * covered_y
    return min(1.0, max(0.0, total))


def run_ocr(
    frames: list[tuple[FrameEvidence, np.ndarray]],
    max_frames: int = 12,
    prefer_gpu: bool = True,
    confidence_threshold: float = 0.50,
    language: str | None = None,
    ocr_version: str | None = None,
) -> tuple[list[OCRSpan], str]:
    """OCR selected frames, preferring CUDA when PaddlePaddle has GPU support."""
    if not frames:
        return [], "not-run-no-frames"

    paddle_cuda_available = False
    try:
        import paddle
        paddle_cuda_available = bool(paddle.is_compiled_with_cuda())
    except Exception as exc:
        logger.warning("Could not inspect PaddlePaddle CUDA support: %s", exc)
    if prefer_gpu and not paddle_cuda_available:
        logger.warning(
            "CUDA was requested for PaddleOCR, but the installed PaddlePaddle build "
            "does not have CUDA support. OCR will run on CPU. Install the Windows "
            "paddlepaddle-gpu wheel and re-check paddle.is_compiled_with_cuda()."
        )

    # Spread OCR across the full video while reserving coverage for the hook
    # and scenes where the visual telemetry detected a candidate cut.
    hook_frames = [
        item for item in frames if "hook_window" in item[0].reason
    ]
    cut_frames = [
        item for item in frames if "cut_candidate" in item[0].reason
    ]
    chosen_map: dict[int, tuple[FrameEvidence, np.ndarray]] = {}
    hook_budget = min(max(2, max_frames // 3), max_frames)
    if hook_frames:
        hook_indices = np.linspace(
            0, len(hook_frames) - 1,
            num=min(hook_budget, len(hook_frames)), dtype=int,
        )
        for index in hook_indices:
            evidence, image = hook_frames[int(index)]
            chosen_map[evidence.frame_index] = (evidence, image)
    cut_budget = max(0, max_frames // 3)
    for evidence, image in cut_frames:
        if len(chosen_map) >= hook_budget + cut_budget:
            break
        chosen_map[evidence.frame_index] = (evidence, image)
    remaining = [
        item for item in frames if item[0].frame_index not in chosen_map
    ]
    slots = max(0, max_frames - len(chosen_map))
    if remaining and slots:
        indices = np.linspace(
            0, len(remaining) - 1,
            num=min(slots, len(remaining)), dtype=int,
        )
        for index in indices:
            evidence, image = remaining[int(index)]
            chosen_map[evidence.frame_index] = (evidence, image)
    chosen = sorted(
        chosen_map.values(), key=lambda item: item[0].timestamp_seconds
    )[:max_frames]

    # Always use the direct PaddleOCR API below. The previous VidTrace wrapper
    # instantiated a fresh model for each video and inferred each frame one by
    # one, defeating model reuse and batching on the long-running Colab workers.

    try:
        from paddleocr import PaddleOCR
    except ImportError as exc:
        raise OCRError(
            "PaddleOCR is not installed. Install the ShortsLM OCR extra "
            "or install your existing VidTrace checkout with its OCR extra."
        ) from exc

    actual_device = "gpu-0" if prefer_gpu and paddle_cuda_available else "cpu"
    recognition_model, profile = _OCR_RECOGNIZERS.get(
        language or "", (_OCR_DEFAULT_RECOGNITION_MODEL, "pp-ocrv5-multilingual")
    )
    init_started = time.perf_counter()
    try:
        use_onnxruntime = actual_device == "cpu"
        constructor_options: dict[str, Any] = {
            "use_doc_orientation_classify": False,
            "use_doc_unwarping": False,
            "use_textline_orientation": False,
            "device": "gpu:0" if actual_device == "gpu-0" else "cpu",
            "engine": "onnxruntime" if use_onnxruntime else "paddle_static",
            "text_detection_model_name": _OCR_DETECTION_MODEL,
            "text_recognition_model_name": recognition_model,
            "text_recognition_batch_size": _OCR_RECOGNITION_BATCH_SIZE,
        }
        if use_onnxruntime:
            constructor_options["engine_config"] = {
                "device_type": "cpu",
                "providers": ["CPUExecutionProvider"],
                "intra_op_num_threads": _OCR_CPU_THREADS,
                "inter_op_num_threads": 1,
                "execution_mode": "sequential",
                "graph_optimization_level": 99,  # ONNX Runtime GraphOptimizationLevel.ORT_ENABLE_ALL
            }
        engine, version, cache_hit = _cached_paddle_engine(
            PaddleOCR, constructor_options
        )
    except Exception as exc:
        raise OCRError(
            f"PaddleOCR initialization failed: {type(exc).__name__}: {exc}"
        ) from exc
    init_elapsed_ms = (time.perf_counter() - init_started) * 1000.0

    # One compact detector is shared; the recognition checkpoint changes only
    # when the ASR hint identifies a documented script-specific model. CPU uses
    # ONNX Runtime while GPU mode uses Paddle Static.
    runtime = "onnxruntime" if actual_device == "cpu" else "paddle-static"
    spans = []
    inference_started = time.perf_counter()
    if version == "paddleocr-3":
        images = [image for _evidence, image in chosen]
        results = _paddle_predict_batch(engine, images, len(chosen))
        for (evidence, _image), result in zip(chosen, results, strict=False):
            payload = _result_payload(result)
            texts = payload.get("rec_texts", [])
            scores = payload.get("rec_scores", [])
            boxes = payload.get("rec_boxes", [])
            for index, text in enumerate(texts):
                if not str(text).strip():
                    continue
                box = boxes[index] if index < len(boxes) else None
                spans.append(OCRSpan(
                    timestamp_seconds=evidence.timestamp_seconds,
                    text=str(text).strip(),
                    confidence=float(scores[index]) if index < len(scores) else 0.5,
                    bbox_xyxy=[int(value) for value in box] if box is not None else None,
                    engine=version,
                    frame_index=evidence.frame_index,
                ))
    else:
        for evidence, image in chosen:
            results = _paddle_predict_legacy(engine, image)
            for line in (results[0] if results else []):
                box, content = line
                text, confidence = content
                if str(text).strip():
                    points = np.asarray(box)
                    bbox = [
                        int(points[:, 0].min()), int(points[:, 1].min()),
                        int(points[:, 0].max()), int(points[:, 1].max()),
                    ]
                    spans.append(OCRSpan(
                        timestamp_seconds=evidence.timestamp_seconds,
                        text=str(text).strip(),
                        confidence=float(confidence),
                        bbox_xyxy=bbox,
                        engine=version,
                        frame_index=evidence.frame_index,
                    ))

    inference_elapsed_ms = (time.perf_counter() - inference_started) * 1000.0
    logger.info(
        "OCR complete | profile=%s | runtime=%s | device=%s | frames=%d | detections=%d "
        "| cache_hit=%s | init_ms=%.1f | inference_ms=%.1f | cpu_threads=%d",
        profile,
        runtime,
        actual_device,
        len(chosen),
        len(spans),
        cache_hit,
        init_elapsed_ms,
        inference_elapsed_ms,
        _OCR_CPU_THREADS,
    )
    return (
        _enrich_ocr_spans(spans, chosen, confidence_threshold),
        f"{version}-{profile}-{actual_device}-{runtime}",
    )

