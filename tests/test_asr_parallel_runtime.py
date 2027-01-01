from __future__ import annotations

import sys
from types import ModuleType, SimpleNamespace

from shorts_intelligence.telemetry.asr import (
    ASRError,
    _transcribe_audio_inline,
)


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
            captured["transcribe_options"] = kwargs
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
    assert captured["transcribe_options"]["word_timestamps"] is False
    assert len(segments) == 1
    assert engine == "faster-whisper-cpu"
    assert language == "en"


def test_required_cuda_does_not_fall_back_to_cpu_on_initialization(monkeypatch, tmp_path):
    from shorts_intelligence.telemetry import asr as asr_module

    # This test exercises the mocked model-init path, not Windows CUDA DLL deployment.
    monkeypatch.setattr(asr_module, "_load_nvidia_cuda_library", lambda _library: None)
    construction_devices = []

    class FakeWhisperModel:
        def __init__(self, _model_name, **kwargs):
            construction_devices.append(kwargs["device"])
            raise RuntimeError("CUDA runtime unavailable")

    fake_fw = ModuleType("faster_whisper")
    fake_fw.WhisperModel = FakeWhisperModel
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_fw)
    monkeypatch.setitem(sys.modules, "vidtrace", None)
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"test")

    try:
        _transcribe_audio_inline(audio, device="cuda")
    except ASRError as exc:
        assert "CUDA ASR initialization failed" in str(exc)
    else:
        raise AssertionError("A required CUDA run must not fall back to CPU.")

    assert construction_devices == ["cuda"]



def test_v4_asr_stage_forwards_persistent_worker_flag(monkeypatch, tmp_path):
    from pathlib import Path

    from shorts_intelligence.fe_v4 import pipeline as pipeline_module

    captured = {}

    def fake_transcribe(audio_path, **kwargs):
        captured["audio_path"] = Path(audio_path)
        captured.update(kwargs)
        return [], "fake-persistent-asr", "en"

    monkeypatch.setattr(pipeline_module, "transcribe_audio", fake_transcribe)
    result = pipeline_module._extract_asr(
        path=tmp_path / "unused.mp4",
        audio_present=True,
        model_name="large-v3-turbo",
        device="cuda",
        compute_type="int8_float16",
        timeout_seconds=300,
        audio_wav_path=tmp_path / "decoded.wav",
        cpu_threads=2,
        persistent_worker=True,
    )

    assert captured["persistent_worker"] is True
    assert captured["model_name"] == "large-v3-turbo"
    assert captured["device"] == "cuda"
    assert result["engine"] == "fake-persistent-asr"
    assert result["detected_language"] == "en"



def test_persistent_asr_worker_reuses_one_model_without_importing_paddle_or_vidtrace(monkeypatch):
    import builtins

    from shorts_intelligence.telemetry import asr as asr_module
    from shorts_intelligence.telemetry.asr import _persistent_transcription_worker

    # Keep this fake-engine test independent of CUDA DLLs on the host runner.
    monkeypatch.setattr(asr_module, "_load_nvidia_cuda_library", lambda _library: None)

    forbidden_imports = []
    dll_registration_calls = []
    monkeypatch.setattr(
        asr_module,
        "register_nvidia_cuda_dll_directories",
        lambda: dll_registration_calls.append(True),
    )
    original_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name == "paddle" or name.startswith("paddle.") or name == "vidtrace" or name.startswith("vidtrace."):
            forbidden_imports.append(name)
            raise AssertionError(f"Persistent ASR worker must not import {name}.")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    construction_calls = []
    transcription_calls = []

    class FakeSegment:
        start = 0.1
        end = 0.9
        text = "reused model transcript"
        words = []
        no_speech_prob = 0.01
        avg_logprob = -0.15
        compression_ratio = 1.0
        temperature = 0.0

    class FakeWhisperModel:
        def __init__(self, model_name, **kwargs):
            construction_calls.append((model_name, kwargs))

        def transcribe(self, path, **kwargs):
            transcription_calls.append((path, kwargs))
            return iter([FakeSegment()]), SimpleNamespace(
                language="en",
                language_probability=0.99,
            )

    class FakeConnection:
        def __init__(self):
            self.requests = [
                {
                    "audio_path": "clip-one.wav",
                    "model_name": "large-v3-turbo",
                    "language": None,
                    "device": "cpu",
                    "compute_type": "int8",
                    "cpu_threads": 1,
                },
                {
                    "audio_path": "clip-two.wav",
                    "model_name": "large-v3-turbo",
                    "language": None,
                    "device": "cpu",
                    "compute_type": "int8",
                    "cpu_threads": 1,
                },
                {"command": "close"},
            ]
            self.responses = []
            self.closed = False

        def recv(self):
            if not self.requests:
                raise EOFError
            return self.requests.pop(0)

        def send(self, response):
            self.responses.append(response)

        def close(self):
            self.closed = True

    fake_fw = ModuleType("faster_whisper")
    fake_fw.WhisperModel = FakeWhisperModel
    monkeypatch.setitem(sys.modules, "vidtrace", None)
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_fw)
    connection = FakeConnection()

    _persistent_transcription_worker(connection)

    assert len(construction_calls) == 1
    assert len(transcription_calls) == 2
    assert len(connection.responses) == 2
    assert all(call[1]["word_timestamps"] is False for call in transcription_calls)
    assert all(response["ok"] for response in connection.responses)
    assert all(response["engine"] == "faster-whisper-cpu" for response in connection.responses)
    assert all(response["language"] == "en" for response in connection.responses)
    assert connection.closed is True
    assert forbidden_imports == []
    assert dll_registration_calls == [True]


def test_persistent_asr_does_not_fall_back_to_cpu_when_cuda_is_required(monkeypatch):
    from shorts_intelligence.telemetry import asr as asr_module
    from shorts_intelligence.telemetry.asr import _persistent_transcription_worker

    # Exercise the persistent worker's mocked CUDA path without host CUDA DLLs.
    monkeypatch.setattr(asr_module, "_load_nvidia_cuda_library", lambda _library: None)

    construction_devices = []

    class FakeWhisperModel:
        def __init__(self, _model_name, **kwargs):
            construction_devices.append(kwargs["device"])

        def transcribe(self, *_args, **_kwargs):
            raise RuntimeError("CUDA inference unavailable")

    class FakeConnection:
        def __init__(self):
            self.requests = [
                {
                    "audio_path": "clip.wav",
                    "model_name": "large-v3-turbo",
                    "language": None,
                    "device": "cuda",
                    "compute_type": "int8_float16",
                },
                {"command": "close"},
            ]
            self.responses = []

        def recv(self):
            if not self.requests:
                raise EOFError
            return self.requests.pop(0)

        def send(self, response):
            self.responses.append(response)

        def close(self):
            pass

    monkeypatch.setattr(asr_module, "register_nvidia_cuda_dll_directories", lambda: None)
    fake_fw = ModuleType("faster_whisper")
    fake_fw.WhisperModel = FakeWhisperModel
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_fw)
    connection = FakeConnection()

    _persistent_transcription_worker(connection)

    assert construction_devices == ["cuda"]
    assert len(connection.responses) == 1
    assert connection.responses[0]["ok"] is False
    assert "CUDA inference failed" in connection.responses[0]["error"]
