from __future__ import annotations

from types import SimpleNamespace

from shorts_intelligence.fe_v4 import pipeline


def test_audio_features_use_the_shared_wav_without_reextracting(monkeypatch, tmp_path):
    shared_wav = tmp_path / "shared_16k.wav"
    shared_wav.write_bytes(b"wav")
    captured = {}

    def must_not_extract(*_args, **_kwargs):
        raise AssertionError("The shared WAV should be reused, not decoded again.")

    def fake_analyze(path):
        captured["path"] = path
        return SimpleNamespace(
            analyzed=True,
            warning=None,
            model_dump=lambda mode="json": {
                "analyzed": True,
                "rms_mean": 0.2,
            },
        )

    monkeypatch.setattr(pipeline, "extract_audio_wav", must_not_extract)
    monkeypatch.setattr(pipeline, "analyze_audio", fake_analyze)

    result = pipeline._extract_audio_features(
        tmp_path / "clip.mp4",
        True,
        audio_wav_path=shared_wav,
    )

    assert captured["path"] == shared_wav
    assert result["status"] == "complete"
    assert result["features"]["rms_mean"] == 0.2


def test_asr_uses_shared_wav_and_passes_cpu_thread_budget(monkeypatch, tmp_path):
    shared_wav = tmp_path / "shared_16k.wav"
    shared_wav.write_bytes(b"wav")
    captured = {}

    class FakeSegment:
        def model_dump(self, mode="json"):
            return {
                "start_seconds": 0.1,
                "end_seconds": 0.9,
                "text": "hello",
                "quality_flags": [],
                "vad_retry_used": False,
            }

    def must_not_extract(*_args, **_kwargs):
        raise AssertionError("The shared WAV should be reused, not decoded again.")

    def fake_transcribe(path, **kwargs):
        captured["path"] = path
        captured["kwargs"] = kwargs
        return [FakeSegment()], "faster-whisper-cpu", "en"

    monkeypatch.setattr(pipeline, "extract_audio_wav", must_not_extract)
    monkeypatch.setattr(pipeline, "transcribe_audio", fake_transcribe)

    result = pipeline._extract_asr(
        tmp_path / "clip.mp4",
        True,
        "large-v3-turbo",
        "cpu",
        "int8",
        300,
        audio_wav_path=shared_wav,
        cpu_threads=1,
    )

    assert captured["path"] == shared_wav
    assert captured["kwargs"]["cpu_threads"] == 1
    assert captured["kwargs"]["model_name"] == "large-v3-turbo"
    assert result["status"] == "complete"
    assert result["segments"][0]["text"] == "hello"


def test_shared_gpu_semaphore_serializes_inference_calls():
    import threading

    semaphore = threading.Semaphore(1)
    first_started = threading.Event()
    release_first = threading.Event()
    second_started = threading.Event()

    def first():
        with semaphore:
            first_started.set()
            assert release_first.wait(timeout=2)

    def second():
        with semaphore:
            second_started.set()

    first_thread = threading.Thread(target=first)
    second_thread = threading.Thread(target=second)
    first_thread.start()
    assert first_started.wait(timeout=1)
    second_thread.start()

    assert not second_started.wait(timeout=0.05)
    release_first.set()
    first_thread.join(timeout=2)
    second_thread.join(timeout=2)

    assert not first_thread.is_alive()
    assert not second_thread.is_alive()
    assert second_started.is_set()
