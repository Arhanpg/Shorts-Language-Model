from __future__ import annotations

import sys
from types import ModuleType, SimpleNamespace

from shorts_intelligence.telemetry.asr import _transcribe_audio_inline


def test_cpu_thread_budget_is_applied_to_faster_whisper(monkeypatch, tmp_path):
    captured = {}

    class FakeSegment:
        start = 0.1
        end = 0.9
        text = "clear transcript"
        words = []
        no_speech_prob = 0.01
        avg_logprob = -0.15
        compression_ratio = 1.0
        temperature = 0.0

    class FakeWhisperModel:
        def __init__(self, model_name, **kwargs):
            captured["model_name"] = model_name
            captured["options"] = kwargs

        def transcribe(self, _path, **kwargs):
            assert kwargs["vad_filter"] is True
            return iter([FakeSegment()]), SimpleNamespace(
                language="en", language_probability=0.99
            )

    fake_fw = ModuleType("faster_whisper")
    fake_fw.WhisperModel = FakeWhisperModel
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_fw)
    monkeypatch.setitem(sys.modules, "vidtrace", None)
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"test")

    segments, engine, language = _transcribe_audio_inline(
        audio,
        model_name="large-v3-turbo",
        device="cpu",
        cpu_threads=1,
    )

    assert captured["model_name"] == "large-v3-turbo"
    assert captured["options"]["device"] == "cpu"
    assert captured["options"]["compute_type"] == "int8"
    assert captured["options"]["cpu_threads"] == 1
    assert captured["options"]["num_workers"] == 1
    assert len(segments) == 1
    assert engine == "faster-whisper-cpu"
    assert language == "en"
