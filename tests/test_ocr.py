from __future__ import annotations

import sys
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest

from shorts_intelligence.schemas import FrameEvidence, OCRSpan
from shorts_intelligence.telemetry.ocr import _freeze_cache_value, run_ocr


def test_paddleocr_v3_uses_ppocrv6_detector_and_ppocrv5_general_recognizer_for_cpu(monkeypatch):
    constructor_options: dict[str, object] = {}

    class FakePaddleOCR:
        def __init__(self, **kwargs):
            constructor_options.update(kwargs)

        def predict(self, image):
            return [
                SimpleNamespace(
                    json={
                        "res": {
                            "rec_texts": ["sample text"],
                            "rec_scores": [0.98],
                            "rec_boxes": [[1, 2, 30, 20]],
                        }
                    }
                )
            ]

    fake_paddle = ModuleType("paddle")
    fake_paddle.is_compiled_with_cuda = lambda: False
    fake_paddleocr = ModuleType("paddleocr")
    fake_paddleocr.PaddleOCR = FakePaddleOCR

    monkeypatch.setitem(sys.modules, "paddle", fake_paddle)
    monkeypatch.setitem(sys.modules, "paddleocr", fake_paddleocr)

    evidence = FrameEvidence(
        timestamp_seconds=0.0,
        frame_index=0,
        reason=["preflight"],
        motion_score=0.0,
    )
    image = np.zeros((64, 128, 3), dtype=np.uint8)

    spans, engine_name = run_ocr(
        [(evidence, image)],
        max_frames=1,
        prefer_gpu=False,
    )

    assert constructor_options["device"] == "cpu"
    assert constructor_options["engine"] == "onnxruntime"
    assert constructor_options["text_detection_model_name"] == "PP-OCRv6_small_det"
    assert constructor_options["text_recognition_model_name"] == "PP-OCRv5_mobile_rec"
    assert constructor_options["text_recognition_batch_size"] == 8
    engine_config = constructor_options["engine_config"]
    assert engine_config["device_type"] == "cpu"
    assert engine_config["providers"] == ["CPUExecutionProvider"]
    assert engine_config["intra_op_num_threads"] in range(4, 7)
    assert engine_config["inter_op_num_threads"] == 1
    assert engine_config["execution_mode"] == "sequential"
    assert engine_config["graph_optimization_level"] == 99
    assert engine_name == "paddleocr-3-pp-ocrv5-multilingual-cpu-onnxruntime"
    assert len(spans) == 1
    assert spans[0].text == "sample text"
    assert spans[0].text_normalized == "sample text"
    assert spans[0].script == "Latn"
    assert spans[0].accepted_candidate is True
    assert spans[0].bbox_normalized_xyxy == [1 / 128, 2 / 64, 30 / 128, 20 / 64]
    assert spans[0].track_id == "ocr_00000"


def test_paddleocr_v3_batches_frames_and_reuses_script_recognizer(monkeypatch):
    from shorts_intelligence.telemetry import ocr as ocr_module

    constructor_calls = []
    prediction_batches = []

    class FakePaddleOCR:
        def __init__(self, **kwargs):
            constructor_calls.append(kwargs)

        def predict(self, images, batch_size=1):
            prediction_batches.append((len(images), batch_size))
            return [
                SimpleNamespace(json={
                    "res": {
                        "rec_texts": [f"FRAME {index}"],
                        "rec_scores": [0.99],
                        "rec_boxes": [[10, 10, 70, 35]],
                    }
                })
                for index, _image in enumerate(images)
            ]

    fake_paddle = ModuleType("paddle")
    fake_paddle.is_compiled_with_cuda = lambda: False
    fake_paddleocr = ModuleType("paddleocr")
    fake_paddleocr.PaddleOCR = FakePaddleOCR
    monkeypatch.setitem(sys.modules, "paddle", fake_paddle)
    monkeypatch.setitem(sys.modules, "paddleocr", fake_paddleocr)
    ocr_module._ENGINE_CACHE.clear()

    frames = [
        (
            FrameEvidence(
                timestamp_seconds=float(index),
                frame_index=index,
                reason=["uniform_sample"],
                motion_score=0.0,
            ),
            np.zeros((64, 128, 3), dtype=np.uint8),
        )
        for index in range(2)
    ]

    for _ in range(2):
        spans, engine = run_ocr(
            frames,
            max_frames=2,
            prefer_gpu=False,
            language="en",
        )
        assert len(spans) == 2
        assert engine == "paddleocr-3-pp-ocrv5-multilingual-cpu-onnxruntime"

    assert len(constructor_calls) == 1
    assert prediction_batches == [(2, 2), (2, 2)]


@pytest.mark.parametrize(
    ("language", "ocr_version", "expected_model", "expected_profile"),
    [
        ("hi", "PP-OCRv5_devanagari", "devanagari_PP-OCRv5_mobile_rec", "pp-ocrv5-devanagari"),
        ("ta", "PP-OCRv5_tamil", "ta_PP-OCRv5_mobile_rec", "pp-ocrv5-tamil"),
        ("te", "PP-OCRv5_telugu", "te_PP-OCRv5_mobile_rec", "pp-ocrv5-telugu"),
        ("kn", "PP-OCRv3_kannada_review_required", "ka_PP-OCRv3_mobile_rec", "pp-ocrv3-kannada-review-required"),
        ("ur", "PP-OCRv5_arabic", "arabic_PP-OCRv5_mobile_rec", "pp-ocrv5-arabic"),
        ("ko", "PP-OCRv5_korean", "korean_PP-OCRv5_mobile_rec", "pp-ocrv5-korean"),
        ("en", "PP-OCRv5_english", "en_PP-OCRv5_mobile_rec", "pp-ocrv5-english"),
        ("pt", "PP-OCRv5_latin", "latin_PP-OCRv5_mobile_rec", "pp-ocrv5-latin"),
        ("ch", "PP-OCRv5_multilingual", "PP-OCRv5_mobile_rec", "pp-ocrv5-multilingual"),
        ("japan", "PP-OCRv5_multilingual", "PP-OCRv5_mobile_rec", "pp-ocrv5-multilingual"),
    ],
)
def test_paddleocr_v3_selects_the_requested_script_recognizer(
    monkeypatch, language, ocr_version, expected_model, expected_profile
):
    constructor_options = {}

    class FakePaddleOCR:
        def __init__(self, **kwargs):
            constructor_options.update(kwargs)

        def predict(self, _images, batch_size=1):
            return [
                SimpleNamespace(json={"res": {
                    "rec_texts": ["script text"],
                    "rec_scores": [0.98],
                    "rec_boxes": [[1, 2, 30, 20]],
                }})
            ]

    fake_paddle = ModuleType("paddle")
    fake_paddle.is_compiled_with_cuda = lambda: False
    fake_paddleocr = ModuleType("paddleocr")
    fake_paddleocr.PaddleOCR = FakePaddleOCR
    monkeypatch.setitem(sys.modules, "paddle", fake_paddle)
    monkeypatch.setitem(sys.modules, "paddleocr", fake_paddleocr)

    evidence = FrameEvidence(
        timestamp_seconds=0.0, frame_index=0, reason=["preflight"], motion_score=0.0
    )
    spans, engine_name = run_ocr(
        [(evidence, np.zeros((64, 128, 3), dtype=np.uint8))],
        max_frames=1,
        prefer_gpu=False,
        language=language,
        ocr_version=ocr_version,
    )

    assert constructor_options["text_detection_model_name"] == "PP-OCRv6_small_det"
    assert constructor_options["text_recognition_model_name"] == expected_model
    assert engine_name == f"paddleocr-3-{expected_profile}-cpu-onnxruntime"
    assert len(spans) == 1
    assert spans[0].text == "script text"


def test_ocr_duplicate_quality_flags_and_temporal_tracking():
    from shorts_intelligence.telemetry.ocr import _enrich_ocr_spans

    frames = [
        (
            FrameEvidence(
                timestamp_seconds=0.0,
                frame_index=0,
                reason=["uniform_sample"],
                motion_score=0.0,
            ),
            np.zeros((100, 200, 3), dtype=np.uint8),
        ),
        (
            FrameEvidence(
                timestamp_seconds=1.5,
                frame_index=1,
                reason=["uniform_sample"],
                motion_score=0.0,
            ),
            np.zeros((100, 200, 3), dtype=np.uint8),
        ),
    ]
    base = OCRSpan(
        timestamp_seconds=0.0,
        text="SHORTSLM",
        confidence=0.99,
        bbox_xyxy=[20, 20, 120, 50],
        engine="paddleocr-3-cpu",
        frame_index=0,
    )
    duplicate = base.model_copy(update={"text": "SHORTSLM"})
    repeated = base.model_copy(update={
        "timestamp_seconds": 1.5,
        "frame_index": 1,
    })
    enriched = _enrich_ocr_spans(
        [base, duplicate, repeated], frames, confidence_threshold=0.5
    )

    assert len(enriched) == 3  # Raw evidence is preserved.
    assert enriched[0].accepted_candidate is True
    assert enriched[1].accepted_candidate is False
    assert "overlapping_same_frame_duplicate" in enriched[1].quality_flags
    assert enriched[0].track_id == enriched[2].track_id
    assert enriched[2].track_start_seconds == 0.0
    assert enriched[2].track_end_seconds == 1.5


def test_normalized_box_union_area_does_not_double_count_overlaps():
    from shorts_intelligence.telemetry.ocr import _normalized_box_union_area

    area = _normalized_box_union_area([
        [0.0, 0.0, 0.5, 0.5],
        [0.25, 0.0, 0.75, 0.5],
    ])

    assert abs(area - 0.375) < 1e-9



@pytest.fixture(autouse=True)
def _reset_process_ocr_cache():
    from shorts_intelligence.telemetry import ocr as ocr_module

    with ocr_module._ENGINE_CACHE_LOCK:
        ocr_module._ENGINE_CACHE.clear()
    yield



def test_process_wide_ocr_cache_is_shared_between_threads():
    from concurrent.futures import ThreadPoolExecutor

    from shorts_intelligence.telemetry import ocr as ocr_module

    constructor_calls = []

    class FakeEngine:
        pass

    def factory(**_options):
        constructor_calls.append(1)
        return FakeEngine()

    def load_engine(_):
        return ocr_module._cached_paddle_engine(factory, {"device": "cpu", "lang": "en"})

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(load_engine, range(8)))

    assert len(constructor_calls) == 1
    assert len({id(engine) for engine, _version, _hit in results}) == 1
    assert sum(cache_hit for _engine, _version, cache_hit in results) == 7



def test_ocr_onnxruntime_engine_config_has_deterministic_cache_key():
    first = {
        "engine": "onnxruntime",
        "engine_config": {
            "device_type": "cpu",
            "providers": ["CPUExecutionProvider"],
            "intra_op_num_threads": 6,
            "inter_op_num_threads": 1,
        },
    }
    second = {
        "engine_config": {
            "inter_op_num_threads": 1,
            "intra_op_num_threads": 6,
            "providers": ["CPUExecutionProvider"],
            "device_type": "cpu",
        },
        "engine": "onnxruntime",
    }

    first_key = _freeze_cache_value(first)
    second_key = _freeze_cache_value(second)

    assert first_key == second_key
    assert hash(first_key) == hash(second_key)
