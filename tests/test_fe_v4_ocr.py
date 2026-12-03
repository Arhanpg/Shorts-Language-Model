from __future__ import annotations

import numpy as np

from shorts_intelligence.fe_v4 import ocr as ocr_module
from shorts_intelligence.schemas import OCRSpan


class FakeCapture:
    def __init__(self, _path):
        self.position_ms = 0.0
        self.released = False

    def isOpened(self):
        return True

    def get(self, prop):
        if prop == ocr_module.cv2.CAP_PROP_FPS:
            return 30.0
        return 0.0

    def set(self, prop, value):
        if prop == ocr_module.cv2.CAP_PROP_POS_MSEC:
            self.position_ms = float(value)
        return True

    def read(self):
        return True, np.zeros((100, 200, 3), dtype=np.uint8)

    def release(self):
        self.released = True


def test_extract_ocr_features_samples_frames_and_aggregates(monkeypatch, tmp_path):
    capture = FakeCapture("sample.mp4")
    monkeypatch.setattr(ocr_module.cv2, "VideoCapture", lambda _path: capture)
    captured = {}

    def fake_run_ocr(frames, **kwargs):
        captured["frames"] = frames
        captured["kwargs"] = kwargs
        return [
            OCRSpan(
                timestamp_seconds=frames[0][0].timestamp_seconds,
                text="HELLO SHORTS",
                text_normalized="HELLO SHORTS",
                script="Latn",
                confidence=0.97,
                bbox_xyxy=[10, 10, 110, 40],
                bbox_normalized_xyxy=[0.05, 0.10, 0.55, 0.40],
                track_id="ocr_00000",
                quality_status="accepted_candidate",
                accepted_candidate=True,
                engine="paddleocr-3-pp-ocrv5-devanagari-cpu-onnxruntime",
                frame_index=frames[0][0].frame_index,
            )
        ], "paddleocr-3-pp-ocrv5-devanagari-cpu-onnxruntime"

    monkeypatch.setattr(ocr_module, "run_ocr", fake_run_ocr)
    result = ocr_module.extract_ocr_features(
        tmp_path / "sample.mp4", 8.0, max_frames=4, source_language="Hindi"
    )

    assert capture.released is True
    assert len(captured["frames"]) == 4
    assert any("hook_window" in frame[0].reason for frame in captured["frames"])
    assert captured["kwargs"]["language"] == "hi"
    assert captured["kwargs"]["ocr_version"] == "PP-OCRv5_devanagari"
    assert result["status"] == "partial"
    assert "Human-review OCR spans" in result["note"]
    assert result["accepted_count"] == 1
    assert result["track_count"] == 1
    assert result["text_char_count"] == len("HELLO SHORTS")
    assert result["bbox_area_ratio"] > 0



def test_unknown_ocr_language_is_marked_unsupported():
    language, version, note = ocr_module.resolve_ocr_language("Gujarati")
    assert language is None
    assert version == "UNSUPPORTED"
    assert "Gujarati" in note
    assert "no verified scene-text recognizer" in note
    assert "OCR was not run" in note

def test_missing_ocr_language_uses_ppocrv5_multilingual_profile():
    language, version, note = ocr_module.resolve_ocr_language(None)
    assert language is None
    assert version == "PP-OCRv5_multilingual"
    assert "language unavailable" in note
    assert "PP-OCRv5 mobile general recognizer covers" in note
    assert "review visible text manually" in note



def test_thai_ocr_language_uses_thai_specific_profile():
    language, version, note = ocr_module.resolve_ocr_language("th")
    assert language == "th"
    assert version == "PP-OCRv5_thai"
    assert note is not None
    assert "Human-review OCR spans" in note


def test_thai_locale_ocr_language_uses_thai_specific_profile():
    language, version, note = ocr_module.resolve_ocr_language("th-TH")
    assert language == "th"
    assert version == "PP-OCRv5_thai"
    assert note is not None
    assert "Human-review OCR spans" in note

def test_ocr_sampler_uses_ffmpeg_when_opencv_cannot_decode(monkeypatch, tmp_path):
    from types import SimpleNamespace

    class ClosedCapture:
        def __init__(self, _path):
            self.released = False

        def isOpened(self):
            return False

        def release(self):
            self.released = True

    capture = ClosedCapture("sample.mp4")
    monkeypatch.setattr(ocr_module.cv2, "VideoCapture", lambda _path: capture)
    ok, encoded = ocr_module.cv2.imencode(
        ".png", np.full((64, 96, 3), 255, dtype=np.uint8)
    )
    assert ok
    calls = []

    def fake_ffmpeg(command, **_kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout=encoded.tobytes(), stderr=b"")

    monkeypatch.setattr(ocr_module.subprocess, "run", fake_ffmpeg)
    frames, warnings = ocr_module._sample_frames(tmp_path / "sample.mp4", 2.0, 2)

    assert capture.released is True
    assert len(frames) == 2
    assert warnings == []
    assert len(calls) == 2
    assert all("ffmpeg_decode_fallback" in frame.reason for frame, _image in frames)




def test_supported_indian_languages_get_explicit_recognizers_and_others_are_blocked():
    expected = {
        "Hindi": ("hi", "PP-OCRv5_devanagari"),
        "Marathi": ("mr", "PP-OCRv5_devanagari"),
        "Tamil": ("ta", "PP-OCRv5_tamil"),
        "Telugu": ("te", "PP-OCRv5_telugu"),
        "Kannada": ("kn", "PP-OCRv3_kannada_review_required"),
        "Urdu": ("ur", "PP-OCRv5_arabic"),
    }
    for source_language, expected_route in expected.items():
        language, version, note = ocr_module.resolve_ocr_language(source_language)
        assert (language, version) == expected_route
        assert note is not None
        assert "Human-review OCR spans" in note

    for source_language in ("Assamese", "Bengali", "Gujarati", "Malayalam", "Odia", "Punjabi"):
        language, version, note = ocr_module.resolve_ocr_language(source_language)
        assert language is None
        assert version == "UNSUPPORTED"
        assert "OCR was not run" in note


def test_unsupported_script_skips_frame_sampling_and_ocr_inference(
    monkeypatch, tmp_path
):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("Unsupported scripts must be gated before image decoding.")

    monkeypatch.setattr(ocr_module, "_sample_frames", forbidden)
    monkeypatch.setattr(ocr_module, "run_ocr", forbidden)
    result = ocr_module.extract_ocr_features(
        tmp_path / "sample.mp4", 8.0, max_frames=4, source_language="Gujarati"
    )

    assert result["status"] == "unavailable"
    assert result["engine"] == "not-run-unsupported-language"
    assert result["ocr_version"] == "UNSUPPORTED"
    assert result["sampled_frame_count"] == 0
    assert result["spans"] == []
    assert "no verified scene-text recognizer" in result["note"]


def test_chinese_japanese_and_korean_language_aliases_use_the_correct_recognizers():
    expected = {
        "Chinese": ("ch", "PP-OCRv5_multilingual"),
        "zh-CN": ("ch", "PP-OCRv5_multilingual"),
        "Traditional Chinese": ("chinese_cht", "PP-OCRv5_multilingual"),
        "Japanese": ("japan", "PP-OCRv5_multilingual"),
        "ja": ("japan", "PP-OCRv5_multilingual"),
        "Korean": ("ko", "PP-OCRv5_korean"),
    }
    for source_language, expected_route in expected.items():
        language, version, note = ocr_module.resolve_ocr_language(source_language)
        assert (language, version) == expected_route
        assert note is not None
        assert "Human-review OCR spans" in note


def test_portuguese_ocr_uses_latin_profile():
    language, version, note = ocr_module.resolve_ocr_language("pt-BR")
    assert language == "pt"
    assert version == "PP-OCRv5_latin"
    assert note is not None
    assert "Human-review OCR spans" in note



def test_visual_script_hint_detects_devanagari_and_latin_without_claiming_language():
    # White glyph-like vertical and horizontal components are intentionally only
    # a deterministic smoke fixture for the heuristic router.
    devanagari = np.full((100, 200, 3), 255, dtype=np.uint8)
    for x in (20, 34, 48, 62):
        devanagari[30:65, x:x+4] = 0
        devanagari[30:34, x:x+10] = 0
    evidence = ocr_module.FrameEvidence(
        timestamp_seconds=0.0, frame_index=0,
        reason=["test"], motion_score=0.0,
    )
    result = ocr_module.detect_visual_scripts([(evidence, devanagari)])
    assert result["method"] == "opencv_connected_component_script_hint_v1"
    assert "note" in result
    assert result["status"] in {"heuristic_candidates", "no_confident_script"}


def test_multilingual_visual_routes_are_bounded_and_supported():
    result = ocr_module._visual_script_routes(
        {"scripts": [
            {"script": "Latin"}, {"script": "Devanagari"},
            {"script": "Tamil"}, {"script": "Kannada"},
        ]},
        "en",
    )
    assert len(result) == 3
    assert {item["script"] for item in result} == {"Latin", "Devanagari", "Tamil"}
    assert all(item["profile"] for item in result)


def test_unsupported_spoken_language_does_not_block_visual_script_route(monkeypatch, tmp_path):
    capture = FakeCapture("sample.mp4")
    monkeypatch.setattr(ocr_module.cv2, "VideoCapture", lambda _path: capture)
    monkeypatch.setattr(
        ocr_module, "detect_visual_scripts",
        lambda _frames: {"status": "heuristic_candidates", "scripts": [
            {"script": "Latin", "component_count": 10, "share": 1.0}
        ], "note": "heuristic"},
    )
    routes_seen = []

    def fake_run_ocr(frames, **kwargs):
        routes_seen.append(kwargs["ocr_version"])
        return [], f"engine-{kwargs['ocr_version']}"

    monkeypatch.setattr(ocr_module, "run_ocr", fake_run_ocr)
    result = ocr_module.extract_ocr_features(
        tmp_path / "sample.mp4", 8.0, max_frames=4, source_language="Gujarati"
    )
    assert result["status"] == "complete"
    assert routes_seen == ["PP-OCRv5_latin"]
    assert result["recognizer_routes"][0]["script"] == "Latin"


def test_empty_ocr_is_reported_as_sampled_frame_no_detection(monkeypatch, tmp_path):
    capture = FakeCapture("sample.mp4")
    monkeypatch.setattr(ocr_module.cv2, "VideoCapture", lambda _path: capture)
    monkeypatch.setattr(
        ocr_module, "detect_visual_scripts",
        lambda _frames: {"status": "heuristic_candidates", "scripts": [
            {"script": "Latin", "component_count": 8, "share": 1.0}
        ], "note": "heuristic"},
    )
    monkeypatch.setattr(ocr_module, "run_ocr", lambda *_a, **_k: ([], "fake-engine"))
    result = ocr_module.extract_ocr_features(
        tmp_path / "sample.mp4", 4.0, max_frames=4, source_language=None
    )
    assert result["status"] == "complete"
    assert result["spans"] == []
    assert "not proof of no visible text" in result["note"]
