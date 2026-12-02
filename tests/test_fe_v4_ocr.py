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
                engine="paddleocr-3-pp-ocrv6-small-cpu-mkldnn",
                frame_index=frames[0][0].frame_index,
            )
        ], "paddleocr-3-pp-ocrv6-small-cpu-mkldnn"

    monkeypatch.setattr(ocr_module, "run_ocr", fake_run_ocr)
    result = ocr_module.extract_ocr_features(
        tmp_path / "sample.mp4", 8.0, max_frames=4, source_language="Hindi"
    )

    assert capture.released is True
    assert len(captured["frames"]) == 4
    assert any("hook_window" in frame[0].reason for frame in captured["frames"])
    assert captured["kwargs"]["language"] == "hi"
    assert captured["kwargs"]["ocr_version"] == "PP-OCRv6_small"
    assert result["status"] == "complete"
    assert result["accepted_count"] == 1
    assert result["track_count"] == 1
    assert result["text_char_count"] == len("HELLO SHORTS")
    assert result["bbox_area_ratio"] > 0


def test_unknown_ocr_language_uses_shared_small_multilingual_profile():
    language, version, note = ocr_module.resolve_ocr_language("Gujarati")
    assert language is None
    assert version == "PP-OCRv6_small"
    assert "Gujarati" in note
    assert "no language-specific OCR route" in note
    assert "shared PP-OCRv6 small multilingual recognizer" in note
    assert "Visible-text script coverage is not guaranteed" in note
    assert "English fallback" not in note


def test_missing_ocr_language_uses_shared_small_multilingual_profile():
    language, version, note = ocr_module.resolve_ocr_language(None)
    assert language is None
    assert version == "PP-OCRv6_small"
    assert "language unavailable" in note
    assert "shared PP-OCRv6 small multilingual recognizer" in note
    assert "Review visible text" in note


def test_thai_ocr_language_uses_shared_small_profile():
    language, version, note = ocr_module.resolve_ocr_language("th")
    assert language == "th"
    assert version == "PP-OCRv6_small"
    assert note is None


def test_thai_locale_ocr_language_uses_shared_small_profile():
    language, version, note = ocr_module.resolve_ocr_language("th-TH")
    assert language == "th"
    assert version == "PP-OCRv6_small"
    assert note is None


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



def test_portuguese_ocr_uses_shared_small_profile():
    language, version, note = ocr_module.resolve_ocr_language("pt-BR")
    assert language == "pt"
    assert version == "PP-OCRv6_small"
    assert note is None
