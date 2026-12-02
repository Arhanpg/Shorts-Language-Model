"""Timestamped multilingual ASR with zero-segment retry and decoding diagnostics."""
from __future__ import annotations

import atexit
import contextlib
import logging
import multiprocessing
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any

from shorts_intelligence.schemas import TranscriptSegment

logger = logging.getLogger(__name__)


class ASRError(RuntimeError):
    """Raised when an installed ASR engine fails."""


def _script_for_text(text: str) -> str:
    """Unicode script label only; this is not a language classifier."""
    ranges = {
        "Latn": ((0x0041, 0x024F), (0x1E00, 0x1EFF)),
        "Deva": ((0x0900, 0x097F),), "Beng": ((0x0980, 0x09FF),),
        "Guru": ((0x0A00, 0x0A7F),), "Gujr": ((0x0A80, 0x0AFF),),
        "Orya": ((0x0B00, 0x0B7F),), "Taml": ((0x0B80, 0x0BFF),),
        "Telu": ((0x0C00, 0x0C7F),), "Knda": ((0x0C80, 0x0CFF),),
        "Mlym": ((0x0D00, 0x0D7F),), "Thai": ((0x0E00, 0x0E7F),),
        "Arab": ((0x0600, 0x06FF), (0x0750, 0x077F)),
        "Hebr": ((0x0590, 0x05FF),), "Cyrl": ((0x0400, 0x052F),),
        "Grek": ((0x0370, 0x03FF),),
        "Mtei": ((0xABC0, 0xABFF),), "Olck": ((0x1C50, 0x1C7F),),
        "Hang": ((0xAC00, 0xD7AF), (0x1100, 0x11FF)),
        "Hani": ((0x4E00, 0x9FFF),),
    }
    counts: dict[str, int] = {}
    for char in text:
        codepoint = ord(char)
        for label, blocks in ranges.items():
            if any(start <= codepoint <= end for start, end in blocks):
                counts[label] = counts.get(label, 0) + 1
                break
    if not counts:
        return "Zyyy"
    return "Mixed" if len(counts) > 1 else max(counts, key=counts.get)


def _normalize_text(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())


def _convert_segments(
    segments: list[Any],
    language: str | None,
    language_probability: float | None = None,
    vad_retry_used: bool = False,
) -> list[TranscriptSegment]:
    converted: list[TranscriptSegment] = []
    for segment in segments:
        text = str(getattr(segment, "text", "")).strip()
        if not text:
            continue
        normalized = _normalize_text(text)
        words: list[dict[str, object]] = []
        for word in (getattr(segment, "words", None) or []):
            word_text = str(getattr(word, "word", ""))
            words.append({
                "start": float(word.start) if getattr(word, "start", None) is not None else None,
                "end": float(word.end) if getattr(word, "end", None) is not None else None,
                "word": word_text,
                "script": _script_for_text(word_text),
                "probability": float(word.probability) if getattr(word, "probability", None) is not None else None,
            })
        quality = getattr(segment, "quality", None)
        quality = quality if isinstance(quality, dict) else {}
        no_speech = getattr(segment, "no_speech_prob", None)
        if no_speech is None:
            no_speech = quality.get("no_speech_prob")
        avg_logprob = getattr(segment, "avg_logprob", None)
        if avg_logprob is None:
            avg_logprob = quality.get("avg_logprob")
        compression = getattr(segment, "compression_ratio", None)
        if compression is None:
            compression = quality.get("compression_ratio")
        temperature = getattr(segment, "temperature", None)
        if temperature is None:
            temperature = quality.get("temperature")
        flags: list[str] = []
        # Review heuristics only; thresholds are not calibrated correctness scores.
        if no_speech is not None and float(no_speech) >= 0.6:
            flags.append("high_no_speech_probability")
        if avg_logprob is not None and float(avg_logprob) < -1.0:
            flags.append("low_average_log_probability")
        if compression is not None and float(compression) > 2.4:
            flags.append("high_compression_ratio")
        converted.append(TranscriptSegment(
            start_seconds=max(0.0, float(segment.start)),
            end_seconds=max(0.0, float(segment.end)),
            text=text,
            text_normalized=normalized,
            script=_script_for_text(normalized),
            language=language,
            language_probability=language_probability,
            no_speech_probability=float(no_speech) if no_speech is not None else None,
            average_log_probability=float(avg_logprob) if avg_logprob is not None else None,
            compression_ratio=float(compression) if compression is not None else None,
            temperature=float(temperature) if temperature is not None else None,
            vad_retry_used=vad_retry_used,
            quality_status="needs_review" if flags else "unreviewed",
            quality_flags=flags,
            confidence=None,
            words=words,
        ))
    return converted


def _transcribe_audio_inline(
    audio_path: Path,
    model_name: str = "small",
    language: str | None = None,
    device: str = "cpu",
    compute_type: str = "int8",
    cpu_threads: int | None = None,
) -> tuple[list[TranscriptSegment], str, str | None]:
    """Use VidTrace if it yields segments; otherwise use direct faster-whisper."""
    try:
        from vidtrace.audio.transcription import WhisperTranscriber
        from vidtrace.models.config import VidTraceConfig
        config = VidTraceConfig(whisper_model=model_name, language=language)
        adapter = WhisperTranscriber(
            config, prefer_gpu=device in {"cuda", "auto"}, compute_type=compute_type
        )
        try:
            raw, meta = adapter.transcribe(audio_path)
        finally:
            close = getattr(adapter, "close", None)
            if callable(close):
                close()
        detected = meta.get("language") or language
        converted = _convert_segments(raw, detected, meta.get("language_probability"))
        if converted:
            return converted, (
                f"vidtrace-faster-whisper-{meta.get('device', 'unknown')}-"
                f"{meta.get('compute_type', 'unknown')}"
            ), detected
        logger.warning("VidTrace returned zero segments; trying direct faster-whisper.")
    except ImportError:
        pass
    except Exception as exc:
        logger.warning("VidTrace ASR fallback: %s: %s", type(exc).__name__, exc)

    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise ASRError("faster-whisper is not installed. Install the ShortsLM audio extra.") from exc

    actual_device = "cuda" if device in {"cuda", "auto"} else "cpu"
    actual_compute = compute_type if actual_device == "cuda" else "int8"
    model_options: dict[str, Any] = {"device": actual_device, "compute_type": actual_compute}
    if cpu_threads is not None and actual_device != "cuda":
        model_options["cpu_threads"] = max(1, int(cpu_threads))
        model_options["num_workers"] = 1
    try:
        engine = WhisperModel(model_name, **model_options)
    except Exception as exc:
        if actual_device != "cuda":
            raise ASRError(f"ASR initialization failed: {type(exc).__name__}: {exc}") from exc
        logger.warning("CUDA model initialization failed; falling back to CPU: %s", exc)
        actual_device, actual_compute = "cpu-fallback", "int8"
        try:
            fallback_options: dict[str, Any] = {"device": "cpu", "compute_type": "int8"}
            if cpu_threads is not None:
                fallback_options["cpu_threads"] = max(1, int(cpu_threads))
                fallback_options["num_workers"] = 1
            engine = WhisperModel(model_name, **fallback_options)
        except Exception as fallback_exc:
            raise ASRError(f"ASR initialization failed on CUDA and CPU: {fallback_exc}") from fallback_exc

    def run_pass(vad_filter: bool):
        iterator, info = engine.transcribe(
            str(audio_path), language=language, task="transcribe", beam_size=3,
            vad_filter=vad_filter, word_timestamps=True,
            condition_on_previous_text=False, temperature=0.0,
        )
        return list(iterator), info

    try:
        raw, info = run_pass(True)
    except Exception as exc:
        if actual_device != "cuda":
            raise ASRError(f"ASR failed: {type(exc).__name__}: {exc}") from exc
        logger.warning("CUDA inference failed; retrying with CPU: %s", exc)
        try:
            fallback_options = {"device": "cpu", "compute_type": "int8"}
            if cpu_threads is not None:
                fallback_options.update({
                    "cpu_threads": max(1, int(cpu_threads)),
                    "num_workers": 1,
                })
            engine = WhisperModel(model_name, **fallback_options)
            actual_device, actual_compute = "cpu-fallback", "int8"
            raw, info = run_pass(True)
        except Exception as fallback_exc:
            raise ASRError(f"ASR failed on CUDA and CPU fallback: {fallback_exc}") from fallback_exc

    retry_used = False
    if not raw:
        retry_used = True
        logger.warning("Zero ASR segments with VAD; retrying once with vad_filter=False.")
        try:
            raw, info = run_pass(False)
        except Exception as exc:
            raise ASRError(f"ASR VAD-disabled retry failed: {type(exc).__name__}: {exc}") from exc

    detected = getattr(info, "language", None) or language
    language_probability = getattr(info, "language_probability", None)
    converted = _convert_segments(raw, detected, language_probability, retry_used)
    suffix = "-vad-disabled-retry" if retry_used else ""
    if retry_used and not converted:
        suffix += "-empty"
    return converted, f"faster-whisper-{actual_device}{suffix}", detected


def _transcription_worker(
    connection: Any,
    audio_path: str,
    model_name: str,
    language: str | None,
    device: str,
    compute_type: str,
    cpu_threads: int | None,
) -> None:
    """Run ASR outside the parent process so a stuck native call can be stopped."""
    try:
        segments, engine_name, detected_language = _transcribe_audio_inline(
            Path(audio_path), model_name=model_name, language=language,
            device=device, compute_type=compute_type, cpu_threads=cpu_threads,
        )
        connection.send({
            "ok": True, "segments": [segment.model_dump(mode="json") for segment in segments],
            "engine": engine_name, "language": detected_language,
        })
    except BaseException as exc:
        with contextlib.suppress(BrokenPipeError, EOFError, OSError):
            connection.send({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
    finally:
        connection.close()


def _stop_transcription_worker(process: Any) -> None:
    try:
        if process.is_alive():
            process.terminate()
            process.join(timeout=3)
        if process.is_alive():
            process.kill()
            process.join(timeout=3)
    except (AssertionError, OSError, ValueError):
        pass


def _persistent_transcription_worker(connection: Any) -> None:
    """Own one warm ASR model and serve one serialized request at a time."""
    adapter = None
    adapter_key: tuple[Any, ...] | None = None
    direct_engine = None
    direct_key: tuple[Any, ...] | None = None
    direct_engine_device: str | None = None

    def close_adapter() -> None:
        nonlocal adapter, adapter_key
        if adapter is not None:
            close = getattr(adapter, "close", None)
            if callable(close):
                with contextlib.suppress(Exception):
                    close()
        adapter = None
        adapter_key = None

    def close_direct() -> None:
        nonlocal direct_engine, direct_key, direct_engine_device
        direct_engine = None
        direct_key = None
        direct_engine_device = None

    try:
        while True:
            try:
                request = connection.recv()
            except (EOFError, OSError):
                break
            if not isinstance(request, dict):
                continue
            if request.get("command") == "close":
                break
            try:
                audio_path = Path(request["audio_path"])
                model_name = str(request.get("model_name") or "small")
                language = request.get("language")
                device = str(request.get("device") or "cpu")
                compute_type = str(request.get("compute_type") or "int8")
                cpu_threads = request.get("cpu_threads")
                key = (model_name, language, device, compute_type)
                if adapter is None or adapter_key != key:
                    close_adapter()
                    try:
                        from vidtrace.audio.transcription import WhisperTranscriber
                        from vidtrace.models.config import VidTraceConfig

                        adapter = WhisperTranscriber(
                            VidTraceConfig(whisper_model=model_name, language=language),
                            prefer_gpu=device in {"cuda", "auto"},
                            compute_type=compute_type,
                        )
                        adapter_key = key
                    except Exception as exc:
                        logger.warning(
                            "VidTrace persistent ASR initialization failed; "
                            "falling back to direct faster-whisper: %s: %s",
                            type(exc).__name__, exc,
                        )
                        adapter = None
                        adapter_key = None

                if adapter is not None:
                    try:
                        raw, metadata = adapter.transcribe(audio_path)
                    except Exception as exc:
                        logger.warning(
                            "VidTrace persistent ASR inference failed; "
                            "falling back to direct faster-whisper: %s: %s",
                            type(exc).__name__, exc,
                        )
                        close_adapter()
                        adapter = None

                if adapter is not None:
                    detected = metadata.get("language") or language
                    probability = metadata.get("language_probability")
                    converted = _convert_segments(raw, detected, probability)
                    retry_used = False
                    if not converted and getattr(adapter, "model", None) is not None:
                        iterator, info = adapter.model.transcribe(
                            str(audio_path),
                            language=language,
                            task="transcribe",
                            beam_size=3,
                            vad_filter=False,
                            word_timestamps=True,
                            condition_on_previous_text=False,
                            temperature=0.0,
                        )
                        raw_retry = list(iterator)
                        detected = getattr(info, "language", None) or detected
                        probability = getattr(info, "language_probability", None)
                        converted = _convert_segments(
                            raw_retry, detected, probability, vad_retry_used=True
                        )
                        retry_used = True
                    engine_name = (
                        f"vidtrace-faster-whisper-{metadata.get('device', 'unknown')}-"
                        f"{metadata.get('compute_type', 'unknown')}"
                    )
                    if retry_used:
                        engine_name += "-vad-disabled-retry"
                    if retry_used and not converted:
                        engine_name += "-empty"
                else:
                    # Standalone faster-whisper fallback is also kept warm.
                    try:
                        from faster_whisper import WhisperModel
                    except ImportError as exc:
                        raise ASRError(
                            "Neither VidTrace nor faster-whisper is installed."
                        ) from exc
                    direct_key_candidate = (model_name, device, compute_type, cpu_threads)
                    if direct_engine is None or direct_key != direct_key_candidate:
                        close_direct()
                        actual_device = "cuda" if device in {"cuda", "auto"} else "cpu"
                        actual_compute = compute_type if actual_device == "cuda" else "int8"
                        options: dict[str, Any] = {
                            "device": actual_device,
                            "compute_type": actual_compute,
                        }
                        if cpu_threads is not None and actual_device == "cpu":
                            options.update({
                                "cpu_threads": max(1, int(cpu_threads)),
                                "num_workers": 1,
                            })
                        try:
                            direct_engine = WhisperModel(model_name, **options)
                            direct_engine_device = actual_device
                        except Exception:
                            if actual_device != "cuda":
                                raise
                            options = {"device": "cpu", "compute_type": "int8"}
                            if cpu_threads is not None:
                                options.update({
                                    "cpu_threads": max(1, int(cpu_threads)),
                                    "num_workers": 1,
                                })
                            direct_engine = WhisperModel(model_name, **options)
                            direct_engine_device = "cpu-fallback"
                        direct_key = direct_key_candidate
                    def run_direct(
                        vad_filter: bool,
                        engine: Any,
                        source_path: Path,
                        selected_language: str | None,
                    ):
                        iterator, info = engine.transcribe(
                            str(source_path),
                            language=selected_language,
                            task="transcribe",
                            beam_size=3,
                            vad_filter=vad_filter,
                            word_timestamps=True,
                            condition_on_previous_text=False,
                            temperature=0.0,
                        )
                        return list(iterator), info
                    try:
                        raw, info = run_direct(True, direct_engine, audio_path, language)
                    except Exception as exc:
                        if direct_engine_device != "cuda":
                            raise
                        logger.warning(
                            "Persistent CUDA ASR inference failed; rebuilding on CPU: %s",
                            exc,
                        )
                        close_direct()
                        fallback_options: dict[str, Any] = {
                            "device": "cpu",
                            "compute_type": "int8",
                        }
                        if cpu_threads is not None:
                            fallback_options.update({
                                "cpu_threads": max(1, int(cpu_threads)),
                                "num_workers": 1,
                            })
                        direct_engine = WhisperModel(model_name, **fallback_options)
                        direct_engine_device = "cpu-fallback"
                        direct_key = direct_key_candidate
                        raw, info = run_direct(True, direct_engine, audio_path, language)
                    retry_used = False
                    if not raw:
                        raw, info = run_direct(False, direct_engine, audio_path, language)
                        retry_used = True
                    detected = getattr(info, "language", None) or language
                    probability = getattr(info, "language_probability", None)
                    converted = _convert_segments(
                        raw, detected, probability, vad_retry_used=retry_used
                    )
                    engine_name = f"faster-whisper-{direct_engine_device or device}"
                    if retry_used:
                        engine_name += "-vad-disabled-retry"
                    if retry_used and not converted:
                        engine_name += "-empty"

                connection.send({
                    "ok": True,
                    "segments": [segment.model_dump(mode="json") for segment in converted],
                    "engine": engine_name,
                    "language": detected,
                })
            except BaseException as exc:
                with contextlib.suppress(BrokenPipeError, EOFError, OSError):
                    connection.send({
                        "ok": False,
                        "error": f"{type(exc).__name__}: {exc}",
                    })
    finally:
        close_adapter()
        close_direct()
        with contextlib.suppress(OSError):
            connection.close()


class _PersistentASRClient:
    """Single warm child process; timeout kills it and the next clip restarts it."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._process: Any | None = None
        self._connection: Any | None = None

    def _start(self) -> None:
        context = multiprocessing.get_context("spawn")
        parent, child = context.Pipe(duplex=True)
        process = context.Process(
            target=_persistent_transcription_worker,
            args=(child,),
            name="shortslm-asr-persistent-worker",
            daemon=True,
        )
        try:
            process.start()
        except Exception:
            parent.close()
            child.close()
            raise
        child.close()
        self._process = process
        self._connection = parent

    def _stop(self, graceful: bool = False) -> None:
        process, connection = self._process, self._connection
        self._process = None
        self._connection = None
        if connection is not None:
            if graceful and process is not None and process.is_alive():
                with contextlib.suppress(BrokenPipeError, EOFError, OSError):
                    connection.send({"command": "close"})
                with contextlib.suppress(Exception):
                    if connection.poll(2.0):
                        connection.recv()
                if process.is_alive():
                    process.join(timeout=2)
            with contextlib.suppress(OSError):
                connection.close()
        if process is not None:
            _stop_transcription_worker(process)
            with contextlib.suppress(Exception):
                process.close()

    def transcribe(
        self,
        audio_path: Path,
        *,
        model_name: str,
        language: str | None,
        device: str,
        compute_type: str,
        timeout_seconds: float,
        heartbeat_seconds: float,
        cpu_threads: int | None,
    ) -> tuple[list[TranscriptSegment], str, str | None]:
        path = Path(audio_path).expanduser().resolve(strict=True)
        started = time.monotonic()
        deadline = started + float(timeout_seconds)
        with self._lock:
            if self._process is None or not self._process.is_alive():
                self._stop()
                try:
                    self._start()
                except Exception as exc:
                    raise ASRError(
                        f"Could not start persistent ASR worker: {type(exc).__name__}: {exc}"
                    ) from exc
            assert self._connection is not None
            try:
                self._connection.send({
                    "audio_path": str(path),
                    "model_name": model_name,
                    "language": language,
                    "device": device,
                    "compute_type": compute_type,
                    "cpu_threads": cpu_threads,
                })
                next_heartbeat = started + max(1.0, heartbeat_seconds)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        elapsed = time.monotonic() - started
                        self._stop()
                        raise ASRError(
                            f"Persistent ASR timed out after {elapsed:.1f}s; "
                            "the worker was terminated and will be rebuilt for the next clip."
                        )
                    if self._connection.poll(min(0.5, remaining)):
                        result = self._connection.recv()
                        break
                    if self._process is None or not self._process.is_alive():
                        raise ASRError(
                            f"Persistent ASR worker exited without a result "
                            f"(exit code {self._process.exitcode if self._process else 'unknown'})."
                        )
                    now = time.monotonic()
                    if heartbeat_seconds > 0 and now >= next_heartbeat:
                        logger.info(
                            "Persistent ASR still running | file=%s | elapsed=%.0fs",
                            path.name, now - started,
                        )
                        next_heartbeat = now + heartbeat_seconds
                if not isinstance(result, dict) or not result.get("ok"):
                    detail = result.get("error", "unknown worker error") if isinstance(result, dict) else "invalid worker response"
                    raise ASRError(f"Persistent ASR worker failed: {detail}")
                segments = [
                    TranscriptSegment.model_validate(item)
                    for item in result.get("segments", [])
                ]
                return segments, str(result.get("engine") or "unknown"), result.get("language")
            except (BrokenPipeError, EOFError, OSError) as exc:
                self._stop()
                raise ASRError(f"Persistent ASR worker communication failed: {exc}") from exc

    def close(self) -> None:
        with self._lock:
            self._stop(graceful=True)


_PERSISTENT_ASR_CLIENT: _PersistentASRClient | None = None
_PERSISTENT_ASR_CLIENT_LOCK = threading.Lock()


def shutdown_persistent_asr_worker() -> None:
    """Gracefully release the warm ASR child and its GPU allocations."""
    global _PERSISTENT_ASR_CLIENT
    with _PERSISTENT_ASR_CLIENT_LOCK:
        client = _PERSISTENT_ASR_CLIENT
        _PERSISTENT_ASR_CLIENT = None
    if client is not None:
        client.close()


def _persistent_transcribe_audio(
    audio_path: Path,
    model_name: str,
    language: str | None,
    device: str,
    compute_type: str,
    timeout_seconds: float,
    heartbeat_seconds: float,
    cpu_threads: int | None,
) -> tuple[list[TranscriptSegment], str, str | None]:
    global _PERSISTENT_ASR_CLIENT
    with _PERSISTENT_ASR_CLIENT_LOCK:
        if _PERSISTENT_ASR_CLIENT is None:
            _PERSISTENT_ASR_CLIENT = _PersistentASRClient()
        client = _PERSISTENT_ASR_CLIENT
    return client.transcribe(
        audio_path,
        model_name=model_name,
        language=language,
        device=device,
        compute_type=compute_type,
        timeout_seconds=timeout_seconds,
        heartbeat_seconds=heartbeat_seconds,
        cpu_threads=cpu_threads,
    )


atexit.register(shutdown_persistent_asr_worker)


def transcribe_audio(
    audio_path: Path, model_name: str = "small", language: str | None = None,
    device: str = "cpu", compute_type: str = "int8",
    timeout_seconds: float = 300.0, heartbeat_seconds: float = 15.0,
    cpu_threads: int | None = None,
    persistent_worker: bool = False,
) -> tuple[list[TranscriptSegment], str, str | None]:
    """Run bounded ASR; timeout=0 keeps an in-process path for tests/embedded callers."""
    if persistent_worker and timeout_seconds > 0:
        return _persistent_transcribe_audio(
            audio_path,
            model_name=model_name,
            language=language,
            device=device,
            compute_type=compute_type,
            timeout_seconds=timeout_seconds,
            heartbeat_seconds=heartbeat_seconds,
            cpu_threads=cpu_threads,
        )
    if timeout_seconds <= 0:
        return _transcribe_audio_inline(
            audio_path, model_name=model_name, language=language,
            device=device, compute_type=compute_type, cpu_threads=cpu_threads,
        )
    audio_path = Path(audio_path).expanduser().resolve(strict=True)
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(
        target=_transcription_worker,
        args=(
            sender, str(audio_path), model_name, language,
            device, compute_type, cpu_threads,
        ),
        name=f"shortslm-asr-{audio_path.stem[:32]}",
    )
    started = time.monotonic()
    deadline = started + float(timeout_seconds)
    next_heartbeat = started + max(1.0, float(heartbeat_seconds))
    result: dict[str, Any] | None = None
    logger.info("ASR worker starting | file=%s | model=%s | requested_device=%s | timeout=%.0fs",
                audio_path.name, model_name, device, timeout_seconds)
    try:
        try:
            process.start()
        except Exception as exc:
            raise ASRError(f"Could not start isolated ASR worker: {type(exc).__name__}: {exc}") from exc
        sender.close()
        while result is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                elapsed = time.monotonic() - started
                _stop_transcription_worker(process)
                raise ASRError(
                    f"ASR timed out after {elapsed:.1f}s; worker terminated. "
                    "Retry with --device cpu or a smaller Whisper model."
                )
            if receiver.poll(min(0.5, remaining)):
                try:
                    result = receiver.recv()
                except (EOFError, OSError) as exc:
                    raise ASRError(f"ASR worker exited without result: {exc}") from exc
                break
            if not process.is_alive():
                if receiver.poll(0.1):
                    result = receiver.recv()
                    break
                raise ASRError(f"ASR worker exited without a result (exit code {process.exitcode}).")
            now = time.monotonic()
            if heartbeat_seconds > 0 and now >= next_heartbeat:
                logger.info("ASR still running | file=%s | elapsed=%.0fs | requested_device=%s",
                            audio_path.name, now - started, device)
                next_heartbeat = now + heartbeat_seconds
        process.join(timeout=3)
        if process.is_alive():
            _stop_transcription_worker(process)
        if not isinstance(result, dict) or not result.get("ok"):
            detail = result.get("error", "unknown worker error") if isinstance(result, dict) else "invalid worker response"
            raise ASRError(f"ASR worker failed: {detail}")
        segments = [TranscriptSegment.model_validate(item) for item in result.get("segments", [])]
        elapsed = time.monotonic() - started
        engine_name = str(result.get("engine") or "unknown")
        detected_language = result.get("language")
        logger.info("ASR worker completed | file=%s | segments=%d | engine=%s | elapsed=%.1fs",
                    audio_path.name, len(segments), engine_name, elapsed)
        return segments, engine_name, detected_language
    except BaseException:
        _stop_transcription_worker(process)
        raise
    finally:
        receiver.close()
        with contextlib.suppress(OSError):
            sender.close()
        try:
            if not process.is_alive():
                process.close()
        except (AssertionError, OSError, ValueError):
            pass
