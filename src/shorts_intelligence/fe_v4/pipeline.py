"""ShortsLM-FE v4 deterministic and ASR/audio baseline pipeline."""
from __future__ import annotations

import hashlib
import json
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from threading import Lock
from typing import Any

from shorts_intelligence.media.extract import extract_audio_wav
from shorts_intelligence.telemetry.asr import transcribe_audio
from shorts_intelligence.telemetry.audio import analyze_audio

from .contracts import ClipFeaturesV4, Event, FeatureValue, ModalityStatus
from .ledger import StageLedger
from .ocr import extract_ocr_features
from .physics import compile_events, cut_beat_sync, hook_physics
from .router import route_archetype
from .serialization import write_parquet, write_tier_b
from .triage import ffprobe, probe_visual


def sha256_file(path: Path | str) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)


def _extract_audio_features(
    path: Path,
    audio_present: bool,
    audio_wav_path: Path | None = None,
) -> dict[str, Any]:
    if not audio_present:
        return {
            "status": "skipped",
            "features": {},
            "note": "No audio stream was present.",
        }

    if audio_wav_path is not None:
        features = analyze_audio(audio_wav_path).model_dump(mode="json")
        status = "complete" if features.get("analyzed") else "partial"
        return {
            "status": status,
            "features": features,
            "note": features.get("warning"),
        }

    with tempfile.TemporaryDirectory(prefix="shortslm-fe-v4-audio-") as temp_dir:
        wav_path = Path(temp_dir) / "audio_16k_mono.wav"
        extracted = extract_audio_wav(path, wav_path)
        if extracted is None:
            return {
                "status": "skipped",
                "features": {},
                "note": "No usable audio stream was extracted.",
            }
        features = analyze_audio(extracted).model_dump(mode="json")

    status = "complete" if features.get("analyzed") else "partial"
    return {
        "status": status,
        "features": features,
        "note": features.get("warning"),
    }

def _extract_asr(
    path: Path,
    audio_present: bool,
    model_name: str,
    device: str,
    compute_type: str,
    timeout_seconds: float,
    audio_wav_path: Path | None = None,
    cpu_threads: int | None = None,
    persistent_worker: bool = False,
) -> dict[str, Any]:
    if not audio_present:
        return {
            "status": "skipped",
            "segments": [],
            "engine": None,
            "detected_language": None,
            "note": "No audio stream was present.",
        }

    if audio_wav_path is not None:
        segments, engine_name, language = transcribe_audio(
            audio_wav_path,
            model_name=model_name,
            device=device,
            compute_type=compute_type,
            timeout_seconds=timeout_seconds,
            cpu_threads=cpu_threads,
            persistent_worker=persistent_worker,
        )
    else:
        with tempfile.TemporaryDirectory(prefix="shortslm-fe-v4-asr-") as temp_dir:
            wav_path = Path(temp_dir) / "audio_16k_mono.wav"
            extracted = extract_audio_wav(path, wav_path)
            if extracted is None:
                return {
                    "status": "skipped",
                    "segments": [],
                    "engine": None,
                    "detected_language": None,
                    "note": "No usable audio stream was extracted.",
                }
            segments, engine_name, language = transcribe_audio(
                extracted,
                model_name=model_name,
                device=device,
                compute_type=compute_type,
                timeout_seconds=timeout_seconds,
                cpu_threads=cpu_threads,
                persistent_worker=persistent_worker,
            )

    dumped_segments = [segment.model_dump(mode="json") for segment in segments]
    flagged = sum(bool(segment.get("quality_flags")) for segment in dumped_segments)
    used_vad_retry = any(segment.get("vad_retry_used") for segment in dumped_segments)
    partial = not dumped_segments or flagged > 0 or used_vad_retry
    return {
        "status": "partial" if partial else "complete",
        "segments": dumped_segments,
        "engine": engine_name,
        "detected_language": language,
        "note": (
            f"{len(dumped_segments)} segments; {flagged} flagged; "
            f"VAD-disabled retry used: {used_vad_retry}."
            if dumped_segments
            else "ASR returned zero segments; absence of speech is not established."
        ),
    }

def _run_guarded(semaphore: Any | None, function: Callable[[], Any]) -> Any:
    """Run heavyweight inference while holding the shared process-local GPU slot."""
    if semaphore is None:
        return function()
    with semaphore:
        return function()


def _build_extraction_quality(
    asr: dict[str, Any],
    ocr: dict[str, Any],
    *,
    audio_present: bool,
    transcript_segments: list[dict[str, Any]],
    timestamp_warnings: list[str],
) -> dict[str, Any]:
    """Separate modality execution status from evidence presence and training QA."""
    asr_status = str(asr.get("status") or "failed")
    ocr_status = str(ocr.get("status") or "failed")

    if not audio_present:
        speech_presence_status = "ABSENT_IN_MEDIA"
    elif transcript_segments:
        speech_presence_status = "PRESENT"
    else:
        speech_presence_status = "UNVERIFIED_ZERO_SEGMENTS"

    asr_flags: list[str] = []
    if speech_presence_status == "UNVERIFIED_ZERO_SEGMENTS":
        asr_flags.append("zero_segments_speech_absence_unverified")
    if timestamp_warnings:
        asr_flags.append("transcript_timestamps_clipped_or_dropped")
    if any(segment.get("quality_flags") for segment in transcript_segments):
        asr_flags.append("asr_segment_quality_flags_present")
    if asr_status == "failed":
        asr_flags.append("asr_stage_failed")
    elif asr_status in {"skipped", "unavailable"} and audio_present:
        asr_flags.append("asr_not_run_with_audio_present")
    elif asr_status == "partial":
        asr_flags.append("asr_stage_partial")

    ocr_flags: list[str] = []
    if ocr_status == "unavailable":
        ocr_flags.append("ocr_unavailable_not_no_text")
    elif ocr_status == "failed":
        ocr_flags.append("ocr_stage_failed")
    elif ocr_status == "skipped":
        ocr_flags.append("ocr_not_run")
    elif ocr_status == "partial":
        ocr_flags.append("ocr_stage_partial_requires_review")
    ocr_spans = ocr.get("spans", [])
    if not ocr_spans and ocr_status in {"complete", "partial"}:
        ocr_flags.append("ocr_no_detections_on_sampled_frames_not_no_text")

    review_required = bool(asr_flags or ocr_flags)
    return {
        "speech_presence_status": speech_presence_status,
        "asr_status": asr_status,
        "asr_quality_flags": asr_flags,
        "ocr_status": ocr_status,
        "ocr_quality_flags": ocr_flags,
        "ocr_recognized_scripts": ocr.get("recognized_scripts", {}),
        "ocr_recognizer_routes": ocr.get("recognizer_routes", []),
        "ocr_sampled_timestamps_seconds": ocr.get("sampled_timestamps_seconds", []),
        "quality_gate": (
            "REVIEW_REQUIRED"
            if review_required
            else "AUTOMATED_CHECKS_PASSED_NOT_ACCURACY_CERTIFIED"
        ),
    }


def _segment_coverage_ratio(
    segments: list[dict[str, Any]],
    duration_s: float,
) -> float | None:
    """Estimate transcript timestamp coverage; this is not a VAD speech probability."""
    if duration_s <= 0 or not segments:
        return None
    intervals = sorted(
        (
            max(0.0, float(segment["start_seconds"])),
            min(duration_s, float(segment["end_seconds"])),
        )
        for segment in segments
        if float(segment["end_seconds"]) > float(segment["start_seconds"])
    )
    if not intervals:
        return None
    covered = 0.0
    current_start, current_end = intervals[0]
    for start, end in intervals[1:]:
        if start <= current_end:
            current_end = max(current_end, end)
        else:
            covered += max(0.0, current_end - current_start)
            current_start, current_end = start, end
    covered += max(0.0, current_end - current_start)
    return round(min(1.0, covered / duration_s), 6)


def _sanitize_transcript_segments(
    segments: list[dict[str, Any]],
    duration_s: float,
) -> tuple[list[dict[str, Any]], list[str]]:
    sanitized = []
    warnings = []
    for source in segments:
        item = dict(source)
        start_s = float(item.get("start_seconds", 0.0))
        end_s = float(item.get("end_seconds", start_s))
        if start_s >= duration_s:
            warnings.append("Dropped ASR segment starting beyond video duration.")
            continue
        clipped_start = max(0.0, start_s)
        clipped_end = min(duration_s, max(clipped_start, end_s))
        if clipped_start != start_s or clipped_end != end_s:
            item["quality_flags"] = list(item.get("quality_flags") or [])
            item["quality_flags"].append("timestamp_clipped_to_video_duration")
            warnings.append("Clipped an ASR segment to the video timeline.")
        item["start_seconds"] = clipped_start
        item["end_seconds"] = clipped_end

        safe_words = []
        for raw_word in item.get("words", []):
            word = dict(raw_word)
            if word.get("start") is None or word.get("end") is None:
                safe_words.append(word)
                continue
            word_start = float(word["start"])
            word_end = float(word["end"])
            if word_start >= duration_s:
                continue
            word["start"] = max(0.0, word_start)
            word["end"] = min(duration_s, max(word["start"], word_end))
            safe_words.append(word)
        item["words"] = safe_words
        sanitized.append(item)
    return sanitized, warnings


def extract_v4(
    path: Path | str,
    output_dir: Path | str,
    platform: str = "unknown",
    media_id: str | None = None,
    rights: dict[str, Any] | None = None,
    ledger: StageLedger | None = None,
    max_duration_seconds: float = 180.0,
    max_file_size_mb: int = 1000,
    asr_model: str = "large-v3-turbo",
    asr_device: str = "auto",
    asr_compute_type: str = "int8_float16",
    asr_timeout_seconds: float = 300.0,
    asr_cpu_threads: int | None = 2,
    persistent_asr_worker: bool = False,
    enable_asr: bool = True,
    enable_audio_analysis: bool = True,
    enable_ocr: bool = True,
    ocr_max_frames: int = 12,
    ocr_confidence_threshold: float = 0.50,
    ocr_prefer_gpu: bool = False,
    gpu_semaphore: Any | None = None,
) -> dict[str, Any]:
    path = Path(path).resolve(strict=True)
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    if path.stat().st_size > max_file_size_mb * 1024 * 1024:
        raise ValueError(f"Media file exceeds the {max_file_size_mb} MB limit.")

    digest = sha256_file(path)
    meta = ffprobe(path)
    if meta["width"] <= 0 or meta["height"] <= 0:
        raise ValueError("Input has no usable video stream.")
    if meta["duration_s"] <= 0:
        raise ValueError("Video duration could not be determined.")
    if meta["duration_s"] > max_duration_seconds:
        raise ValueError(
            f"Video duration {meta['duration_s']:.2f}s exceeds "
            f"the {max_duration_seconds:.2f}s limit."
        )

    ledger = ledger or StageLedger(output / "stages.sqlite3")
    started = time.perf_counter()
    modalities: dict[str, ModalityStatus] = {}
    stage_keys: dict[str, str] = {}

    def run_stage(
        name: str,
        config: dict,
        function: Callable[[], dict[str, Any]],
    ) -> dict[str, Any]:
        stage_revision = {
            "visual_probe": "4.1.5",
            "asr": "4.1.7",
            "ocr": "4.2.4",
        }.get(name, "4.1.3")
        key, _ = ledger.key(digest, name, stage_revision, config)
        cached = ledger.reusable(digest, name, stage_revision, config)
        if cached:
            stage_keys[name] = key
            value = json.loads(Path(cached).read_text(encoding="utf-8"))
            status = value.get("status", "complete")
            modalities[name] = ModalityStatus(
                status=status,
                engine=value.get("engine") or name,
                detail=value.get("note"),
                elapsed_ms=0.0,
                warnings=["Reused content-addressed stage artifact."],
            )
            return value

        key = ledger.start(digest, name, stage_revision, config)
        stage_keys[name] = key
        stage_start = time.perf_counter()
        try:
            value = function()
            status = value.get("status", "complete")
            if status not in {"complete", "partial", "skipped", "failed", "unavailable"}:
                status = "partial"
            artifact = output / f"{digest}.{name}.stage.json"
            _atomic_json(artifact, value)
            ledger.finish(key, status, str(artifact))
            modalities[name] = ModalityStatus(
                status=status,
                engine=value.get("engine") or name,
                detail=value.get("note"),
                elapsed_ms=round((time.perf_counter() - stage_start) * 1000, 2),
            )
            return value
        except Exception as exc:
            ledger.finish(key, "failed", error=f"{type(exc).__name__}: {exc}")
            modalities[name] = ModalityStatus("failed", name, detail=str(exc))
            raise

    def run_optional_stage(
        name: str,
        config: dict,
        function: Callable[[], dict[str, Any]],
    ) -> dict[str, Any]:
        try:
            return run_stage(name, config, function)
        except Exception as exc:
            return {
                "status": "failed",
                "note": f"{type(exc).__name__}: {exc}",
            }

    visual_config = {
        "sample_fps": 2.0,
        "max_frames": 180,
        "motion_method": "farneback-96x54",
        "coverage_policy": "adaptive-full-duration",
        "revision": "4.1.5",
    }
    audio_config = {
        "audio_analysis": enable_audio_analysis,
        "extractor": "shared-ffmpeg-16k-plus-librosa",
        "revision": "4.1.3",
    }
    asr_config = {
        "enabled": enable_asr,
        "persistent_worker": persistent_asr_worker,
        "model": asr_model,
        "device": asr_device,
        "compute_type": asr_compute_type,
        "timeout_seconds": asr_timeout_seconds,
        "cpu_threads": asr_cpu_threads,
        "audio_decode": "shared-16k-mono-wav",
    }

    # Share one decoded WAV between librosa and Faster-Whisper. It is created
    # lazily only when an uncached audio/ASR stage actually needs it, and kept
    # alive until both concurrent stages finish.
    with tempfile.TemporaryDirectory(prefix="shortslm-fe-v4-shared-audio-") as audio_temp_dir:
        shared_audio_path: Path | None = None
        audio_decode_lock = Lock()

        def get_shared_audio_path() -> Path | None:
            nonlocal shared_audio_path
            if not meta["audio_present"]:
                return None
            with audio_decode_lock:
                if shared_audio_path is None:
                    target = Path(audio_temp_dir) / "audio_16k_mono.wav"
                    shared_audio_path = extract_audio_wav(path, target)
            return shared_audio_path

        with ThreadPoolExecutor(
            max_workers=3,
            thread_name_prefix="shortslm-feature-stage",
        ) as stage_pool:
            visual_future = stage_pool.submit(
                run_stage,
                "visual_probe",
                visual_config,
                lambda: probe_visual(
                    path, meta["duration_s"], sample_fps=2.0, max_frames=180
                ),
            )
            audio_future = stage_pool.submit(
                run_optional_stage,
                "audio_features",
                audio_config,
                lambda: (
                    _extract_audio_features(
                        path, meta["audio_present"], get_shared_audio_path()
                    )
                    if enable_audio_analysis
                    else {
                        "status": "skipped",
                        "features": {},
                        "note": "Disabled by configuration.",
                    }
                ),
            )
            asr_future = stage_pool.submit(
                run_optional_stage,
                "asr",
                asr_config,
                lambda: (
                    _run_guarded(
                        gpu_semaphore if asr_device != "cpu" else None,
                        lambda: _extract_asr(
                            path,
                            meta["audio_present"],
                            asr_model,
                            asr_device,
                            asr_compute_type,
                            asr_timeout_seconds,
                            get_shared_audio_path(),
                            asr_cpu_threads,
                            persistent_asr_worker,
                        ),
                    )
                    if enable_asr
                    else {
                        "status": "skipped",
                        "segments": [],
                        "engine": None,
                        "detected_language": None,
                        "note": "Disabled by configuration.",
                    }
                ),
            )
            visual = visual_future.result()
            audio = audio_future.result()
            asr = asr_future.result()


    ocr_config = {
        "enabled": enable_ocr,
        "max_frames": ocr_max_frames,
        "confidence_threshold": ocr_confidence_threshold,
        "prefer_gpu": ocr_prefer_gpu,
        "provider": "paddleocr-3-process-cache",
        "model_selection": "spoken-language-plus-english-caption-fallback",
        "source_language": asr.get("detected_language"),
        "additional_languages": ["en"],
        "visual_probe_revision": visual_config["revision"],
        "engine": "paddle-static-gpu" if ocr_prefer_gpu else "onnxruntime-cpu",
        "engine_config": (
            "paddle-static-gpu"
            if ocr_prefer_gpu
            else "sequential-cpu-execution-graph-optimization-99"
        ),
        "graph_optimization_level": 99,
        "cpu_threads": "adaptive-4-to-6",
        "recognition_batch_size": 8,
        "revision": "4.2.4",
    }
    ocr = run_optional_stage(
        "ocr",
        ocr_config,
        lambda: (
            _run_guarded(
                gpu_semaphore if ocr_prefer_gpu else None,
                lambda: extract_ocr_features(
                    path, meta["duration_s"],
                    max_frames=ocr_max_frames,
                    confidence_threshold=ocr_confidence_threshold,
                    prefer_gpu=ocr_prefer_gpu,
                    source_language=asr.get("detected_language"),
                    visual_probe=visual,
                ),
            )
            if enable_ocr
            else {"status": "skipped", "engine": None, "spans": [], "note": "Disabled by configuration."}
        ),
    )
    ocr_spans = ocr.get("spans", [])

    transcript_segments, timestamp_warnings = _sanitize_transcript_segments(
        asr.get("segments", []),
        meta["duration_s"],
    )
    quality_summary = _build_extraction_quality(
        asr,
        ocr,
        audio_present=meta["audio_present"],
        transcript_segments=transcript_segments,
        timestamp_warnings=timestamp_warnings,
    )
    speech_presence_status = quality_summary["speech_presence_status"]
    asr_quality_flags = quality_summary["asr_quality_flags"]
    ocr_quality_flags = quality_summary["ocr_quality_flags"]
    asr_status = quality_summary["asr_status"]
    ocr_status = quality_summary["ocr_status"]
    audio_features = audio.get("features", {})
    speech_events = [
        {"start_s": item["start_seconds"]}
        for item in transcript_segments
    ]
    asr_segment_coverage = _segment_coverage_ratio(
        transcript_segments,
        meta["duration_s"],
    )
    speech_route_signal = (
        asr_segment_coverage
        if asr_segment_coverage is not None
        else audio_features.get("speech_ratio")
    )

    route = route_archetype(
        speech_ratio=speech_route_signal,
        music_ratio=audio_features.get("music_ratio"),
        speech_music_overlap=None,
        cut_rate_per_min=visual.get("cut_rate_per_min"),
        text_area_ratio=ocr.get("bbox_area_ratio"),
        person_ratio=visual.get("person_ratio"),
        motion_variance=visual.get("motion_variance"),
    )
    optional_lanes = {
        "pose": "No pose model configured.",
        "vlm": "No vision-language model configured.",
        "music_mood": "No music mood or text-audio embedding model configured.",
        "vocal_separation": "No source-separation model configured.",
    }
    for lane, detail in optional_lanes.items():
        modalities[lane] = ModalityStatus(
            "unavailable",
            "not-configured",
            detail=detail,
        )

    hook = hook_physics(
        meta["duration_s"],
        visual["cut_times_s"],
        speech_events=speech_events,
        audio_rms=[
            (float(point["timestamp_seconds"]), float(point["rms"]))
            for point in audio_features.get("rms_curve", [])
        ],
    )
    beat_times = [
        float(timestamp)
        for timestamp in audio_features.get("beat_times_seconds", [])
        if 0 <= float(timestamp) <= meta["duration_s"]
    ]
    onset_times = [
        float(timestamp)
        for timestamp in audio_features.get("onset_times_seconds", [])
        if 0 <= float(timestamp) <= meta["duration_s"]
    ]
    beat_sync = cut_beat_sync(visual["cut_times_s"], beat_times)

    events = []
    for index, cut in enumerate(visual["cut_times_s"]):
        stamp = min(meta["duration_ms"], max(0, int(round(cut * 1000))))
        events.append(asdict(Event(
            f"cut_{index:05d}",
            "visual",
            "cut_candidate",
            stamp,
            stamp,
            0.0,
            {"detector": "histogram_proxy", "confidence_available": False},
        )))
    for index, beat in enumerate(beat_times):
        stamp = int(round(beat * 1000))
        events.append(asdict(Event(
            f"beat_{index:05d}",
            "audio",
            "beat_candidate",
            stamp,
            stamp,
            0.0,
            {"detector": audio_features.get("method") or "librosa_baseline", "confidence_available": False},
        )))
    for index, onset in enumerate(onset_times):
        stamp = int(round(onset * 1000))
        events.append(asdict(Event(
            f"onset_{index:05d}",
            "audio",
            "onset_candidate",
            stamp,
            stamp,
            0.0,
            {"detector": audio_features.get("method") or "librosa_baseline", "confidence_available": False},
        )))
    for index, span in enumerate(ocr_spans):
        stamp = min(
            meta["duration_ms"],
            max(0, int(round(float(span["timestamp_seconds"]) * 1000))),
        )
        events.append(asdict(Event(
            f"ocr_{index:05d}", "visual", "ocr_text_span", stamp, stamp,
            float(span.get("confidence") or 0.0),
            {
                "text": span.get("text"),
                "text_normalized": span.get("text_normalized"),
                "script": span.get("script"),
                "bbox_xyxy": span.get("bbox_xyxy"),
                "bbox_normalized_xyxy": span.get("bbox_normalized_xyxy"),
                "track_id": span.get("track_id"),
                "quality_status": span.get("quality_status"),
                "quality_flags": span.get("quality_flags", []),
                "accepted_candidate": span.get("accepted_candidate", False),
                "frame_index": span.get("frame_index"),
            },
            extractor="shortslm-fe-v4-paddleocr",
            extractor_revision="4.1.3",
        )))
    for index, segment in enumerate(transcript_segments):
        start_ms = int(round(segment["start_seconds"] * 1000))
        end_ms = int(round(segment["end_seconds"] * 1000))
        confidence = segment.get("confidence")
        events.append(asdict(Event(
            f"speech_{index:05d}",
            "audio",
            "speech_segment",
            start_ms,
            end_ms,
            float(confidence) if confidence is not None else 0.0,
            {
                "text": segment["text"],
                "language": segment.get("language"),
                "script": segment.get("script"),
                "quality_status": segment.get("quality_status"),
                "quality_flags": segment.get("quality_flags", []),
                "confidence_available": confidence is not None,
            },
        )))
    events = compile_events(events, meta["duration_ms"])

    features = {
        "cut_rate_per_min": FeatureValue(
            visual.get("cut_rate_per_min"),
            None,
            "cuts/min",
            note="Histogram proxy; not a neural shot detector.",
        ),
        "edge_density_proxy": FeatureValue(
            visual.get("text_area_proxy"),
            None,
            "ratio",
            note="Image edge density is not text area or OCR.",
        ),
        "visual_sampling_fps_effective": FeatureValue(
            visual.get("sample_fps_effective"),
            None,
            "frames/second",
            note="Actual temporal sampling rate after adapting to clip duration and the frame-count budget.",
        ),
        "motion_mean_proxy": FeatureValue(
            visual.get("motion_mean"),
            None,
            "pixels/sample",
            note="Mean dense optical-flow magnitude between sampled frames; not an action label.",
        ),
        "motion_variance_proxy": FeatureValue(
            visual.get("motion_variance"),
            None,
            "pixels_squared/sample",
            note="Variance of optical-flow magnitude; not calibrated physical movement.",
        ),
        "motion_p95_proxy": FeatureValue(
            visual.get("motion_p95"),
            None,
            "pixels/sample",
            note="95th percentile optical-flow magnitude; not an action label.",
        ),
        "frame_sharpness_mean": FeatureValue(
            visual.get("mean_sharpness_laplacian_variance"),
            None,
            "laplacian_variance",
            note="Frame-level focus/edge-sharpness proxy; content and resolution dependent.",
        ),
        "frame_luminance_mean": FeatureValue(
            visual.get("mean_luminance"),
            None,
            "ratio",
            note="Mean normalized grayscale luminance across sampled frames.",
        ),
        "frame_contrast_mean": FeatureValue(
            visual.get("mean_contrast_std"),
            None,
            "ratio",
            note="Mean normalized grayscale standard deviation across sampled frames.",
        ),
        "hook_first_cut_s": FeatureValue(hook.get("first_cut_s"), None, "s"),
        "hook_cuts_0_3s": FeatureValue(hook.get("cuts_0_3s"), None, "count"),
        "hook_first_speech_s": FeatureValue(hook.get("first_speech_s"), None, "s"),
        "ocr_span_count": FeatureValue(
            len(ocr_spans), None, "spans",
            note="Raw PaddleOCR detections before human review; zero is scoped to sampled frames and recognizer coverage.",
        ),
        "ocr_accepted_count": FeatureValue(
            int(ocr.get("accepted_count", 0)), None, "spans",
            note="Provisional candidates passing the confidence/ambiguity filter.",
        ),
        "ocr_track_count": FeatureValue(
            int(ocr.get("track_count", 0)), None, "tracks",
            note="Temporal OCR text tracks across sampled frames.",
        ),
        "ocr_text_char_count": FeatureValue(
            int(ocr.get("text_char_count", 0)), None, "characters",
            note="Character count across raw OCR spans; frame duplicates may remain.",
        ),
        "ocr_bbox_area_ratio": FeatureValue(
            ocr.get("bbox_area_ratio"), None, "ratio",
            note="Mean per-frame union area of accepted OCR boxes; not semantic text density.",
        ),
        "ocr_review_count": FeatureValue(
            int(ocr.get("review_count", 0)), None, "spans",
            note="Raw OCR spans retained but not promoted to accepted candidates.",
        ),
        "ocr_duplicate_count": FeatureValue(
            int(ocr.get("duplicate_count", 0)), None, "spans",
            note="Overlapping same-frame OCR duplicates retained with a QA flag.",
        ),
        "ocr_accepted_ratio": FeatureValue(
            ocr.get("accepted_ratio"), None, "ratio",
            note="Accepted OCR candidate count divided by raw OCR span count.",
        ),
        "ocr_unique_text_count": FeatureValue(
            int(ocr.get("unique_accepted_text_count", 0)), None, "strings",
            note="Distinct normalized accepted strings across sampled frames.",
        ),
        "ocr_accepted_track_count": FeatureValue(
            int(ocr.get("accepted_track_count", 0)), None, "tracks",
            note="Distinct temporal tracks containing at least one accepted OCR span.",
        ),
        "ocr_mean_accepted_confidence": FeatureValue(
            ocr.get("mean_accepted_confidence"), None, "probability",
            note="Mean recognizer confidence for accepted OCR candidates; not calibrated accuracy.",
        ),
        "ocr_frame_text_coverage": FeatureValue(
            ocr.get("frame_text_coverage"), None, "ratio",
            note="Fraction of sampled frames with at least one accepted OCR box.",
        ),
        "speech_segment_count": FeatureValue(
            len(transcript_segments),
            None,
            "segments",
            note="ASR output count before human review.",
        ),
        "speech_duration_ratio": FeatureValue(
            asr_segment_coverage,
            None,
            "ratio",
            note="Union coverage of ASR timestamps; transcript coverage proxy, not a trained VAD speech ratio.",
        ),
        "detected_language": FeatureValue(
            asr.get("detected_language"),
            None,
            note="ASR language detection; not human-verified.",
        ),
        "audio_rms_mean": FeatureValue(audio_features.get("rms_mean"), None, "amplitude"),
        "audio_silence_ratio": FeatureValue(audio_features.get("silence_ratio"), None, "ratio"),
        "estimated_tempo_bpm": FeatureValue(
            audio_features.get("estimated_tempo_bpm"),
            None,
            "bpm",
            note="Librosa baseline; validate against Beat This! on the pilot.",
        ),
        "beat_count": FeatureValue(len(beat_times), None, "beats"),
        "cut_beat_sync_f1": FeatureValue(
            beat_sync.get("f1"),
            None,
            note="Unavailable when no beat/cut evidence is present.",
        ),
        "cut_beat_median_error_ms": FeatureValue(
            beat_sync.get("median_error_ms"),
            None,
            "ms",
        ),
    }

    rights = rights or {
        "status": "NOT_ASSESSED",
        "media_analysis_permitted": None,
        "temporary_processing_permitted": None,
        "derived_artifact_retention_permitted": None,
        "model_training_permitted": False,
    }
    warnings = [
        visual.get("note", ""),
        audio.get("note", ""),
        asr.get("note", ""),
        ocr.get("note", ""),
        *timestamp_warnings,
        *asr_quality_flags,
        *ocr_quality_flags,
    ]
    record = ClipFeaturesV4(
        "4.2.4",
        {
            **meta,
            "platform": platform,
            "media_id": media_id or path.stem,
            "sha256": digest,
        },
        {
            "pipeline": "ShortsLM-FE",
            "version": "4.2.4",
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
            "stage_keys": stage_keys,
        },
        rights,
        route,
        modalities,
        features,
        events,
        {
            "warnings": [warning for warning in warnings if warning],
            "training_readiness": "NOT_READY",
            **quality_summary,
        },
    ).to_dict()

    rows = []
    for frame in visual.get("sampled_frames", []):
        rows.append({
            "media_sha256": digest,
            "stage_key": stage_keys["visual_probe"],
            "timestamp_ms": frame["timestamp_ms"],
            "feature_name": "edge_density_proxy",
            "value": float(frame["edge_density_proxy"]),
            "confidence": None,
            "extractor_id": "opencv-visual-proxies",
            "extractor_revision": "4.1.5",
        })
    for point in audio_features.get("rms_curve", []):
        point_time = float(point["timestamp_seconds"])
        if not 0 <= point_time <= meta["duration_s"]:
            continue
        rows.append({
            "media_sha256": digest,
            "stage_key": stage_keys.get("audio_features", "audio_features"),
            "timestamp_ms": int(round(point_time * 1000)),
            "feature_name": "audio_rms",
            "value": float(point["rms"]),
            "confidence": None,
            "extractor_id": "librosa-rms",
            "extractor_revision": "4.1.3",
        })
    for span in ocr_spans:
        if span.get("confidence") is None:
            continue
        rows.append({
            "media_sha256": digest,
            "stage_key": stage_keys.get("ocr", "ocr"),
            "timestamp_ms": int(round(float(span["timestamp_seconds"]) * 1000)),
            "feature_name": "ocr_text_confidence",
            "value": float(span["confidence"]),
            "confidence": float(span["confidence"]),
            "extractor_id": span.get("engine") or "paddleocr",
            "extractor_revision": "4.1.3",
        })
    for beat in beat_times:
        rows.append({
            "media_sha256": digest,
            "stage_key": stage_keys.get("audio_features", "audio_features"),
            "timestamp_ms": int(round(beat * 1000)),
            "feature_name": "beat_candidate",
            "value": 1.0,
            "confidence": None,
            "extractor_id": "librosa-beat-baseline",
            "extractor_revision": "4.1.3",
        })
    for event in events:
        if event["event_type"] != "cut_candidate":
            continue
        rows.append({
            "media_sha256": digest,
            "stage_key": stage_keys["visual_probe"],
            "timestamp_ms": event["start_ms"],
            "feature_name": "cut_candidate",
            "value": 1.0,
            "confidence": event["confidence"],
            "extractor_id": "opencv-histogram",
            "extractor_revision": "4.1.3",
        })

    tier_a_path = output / f"{digest}.tier-a.parquet"
    try:
        tier_a = write_parquet(rows, tier_a_path)
        tier_a.update({"status": "complete", "path": str(tier_a_path)})
    except RuntimeError as exc:
        tier_a = {
            "status": "unavailable",
            "detail": str(exc),
            "rows_expected": len(rows),
        }

    record["artifacts"] = {"tier_a": tier_a}
    tier_b_path = output / f"{digest}.sfdl.json"
    tier_b = write_tier_b(record, tier_b_path)
    record["artifacts"]["tier_b"] = {
        **tier_b,
        "path": str(tier_b_path),
    }
    record["artifacts"]["feature_json_path"] = str(
        output / f"{digest}.fe-v4.json"
    )
    _atomic_json(output / f"{digest}.fe-v4.json", record)
    return record
