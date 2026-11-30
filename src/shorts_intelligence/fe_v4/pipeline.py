"""Runnable v4 deterministic baseline with Tier A/B artifacts."""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable

from .contracts import ClipFeaturesV4, Event, FeatureValue, ModalityStatus
from .ledger import StageLedger
from .physics import compile_events, hook_physics
from .router import route_archetype
from .serialization import write_parquet, write_tier_b
from .triage import ffprobe, probe_audio, probe_visual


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


def extract_v4(
    path: Path | str,
    output_dir: Path | str,
    platform: str = "unknown",
    media_id: str | None = None,
    rights: dict[str, Any] | None = None,
    ledger: StageLedger | None = None,
) -> dict[str, Any]:
    path = Path(path).resolve(strict=True)
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    digest = sha256_file(path)
    meta = ffprobe(path)
    ledger = ledger or StageLedger(output / "stages.sqlite3")
    started = time.perf_counter()
    modalities: dict[str, ModalityStatus] = {}
    stage_keys: dict[str, str] = {}

    def run_stage(
        name: str,
        config: dict,
        function: Callable[[], dict[str, Any]],
    ) -> dict[str, Any]:
        key, _ = ledger.key(digest, name, "4.0.0", config)
        cached = ledger.reusable(digest, name, "4.0.0", config)
        if cached:
            stage_keys[name] = key
            value = json.loads(Path(cached).read_text(encoding="utf-8"))
            status = value.get("status", "complete")
            modalities[name] = ModalityStatus(
                status=status,
                engine=name,
                detail=value.get("note"),
                elapsed_ms=0.0,
                warnings=["Reused content-addressed stage artifact."],
            )
            return value

        key = ledger.start(digest, name, "4.0.0", config)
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
                engine=name,
                detail=value.get("note"),
                elapsed_ms=round((time.perf_counter() - stage_start) * 1000, 2),
            )
            return value
        except Exception as exc:
            ledger.finish(key, "failed", error=f"{type(exc).__name__}: {exc}")
            modalities[name] = ModalityStatus("failed", name, detail=str(exc))
            raise

    visual = run_stage(
        "visual_probe",
        {"sample_fps": 1.0, "max_frames": 48},
        lambda: probe_visual(path, meta["duration_s"]),
    )
    audio = run_stage(
        "audio_probe",
        {"extractor": "pyav_frame_rms", "revision": "4.0.0"},
        lambda: probe_audio(path),
    )
    route = route_archetype(
        speech_ratio=audio.get("speech_ratio"),
        music_ratio=audio.get("music_ratio"),
        speech_music_overlap=audio.get("overlap_ratio"),
        cut_rate_per_min=visual.get("cut_rate_per_min"),
        text_area_ratio=None,
        person_ratio=visual.get("person_ratio"),
        motion_variance=visual.get("motion_variance"),
    )
    optional_lanes = {
        "asr": "No speech classifier or ASR model configured.",
        "ocr": "No OCR provider configured. Edge density is not OCR.",
        "pose": "No pose model configured.",
        "music": "No beat or music-structure model configured.",
        "vlm": "No vision-language model configured.",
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
        audio_rms=audio.get("rms_samples", []),
    )
    events = []
    for index, cut in enumerate(visual["cut_times_s"]):
        stamp = min(meta["duration_ms"], max(0, int(round(cut * 1000))))
        events.append(asdict(Event(
            f"cut_{index:05d}",
            "visual",
            "cut_candidate",
            stamp,
            stamp,
            0.35,
            {"detector": "histogram_proxy"},
        )))
    events = compile_events(events, meta["duration_ms"])
    features = {
        "cut_rate_per_min": FeatureValue(
            visual.get("cut_rate_per_min"),
            0.35,
            "cuts/min",
            note="Histogram proxy; not a neural shot detector.",
        ),
        "edge_density_proxy": FeatureValue(
            visual.get("text_area_proxy"),
            0.25,
            "ratio",
            note="Image edge density is not text area or OCR.",
        ),
        "hook_first_cut_s": FeatureValue(hook.get("first_cut_s"), 0.35, "s"),
        "hook_cuts_0_3s": FeatureValue(hook.get("cuts_0_3s"), 0.35, "count"),
        "audio_rms_mean": FeatureValue(
            sum(value for _, value in audio.get("rms_samples", []))
            / len(audio["rms_samples"])
            if audio.get("rms_samples") else None,
            0.5,
            "amplitude",
        ),
    }
    rights = rights or {
        "status": "NOT_ASSESSED",
        "media_analysis_permitted": None,
        "temporary_processing_permitted": None,
        "derived_artifact_retention_permitted": None,
        "model_training_permitted": False,
    }
    record = ClipFeaturesV4(
        "4.0.0",
        {
            **meta,
            "platform": platform,
            "media_id": media_id or path.stem,
            "sha256": digest,
        },
        {
            "pipeline": "ShortsLM-FE",
            "version": "4.0.0",
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
            "stage_keys": stage_keys,
        },
        rights,
        route,
        modalities,
        features,
        events,
        {
            "warnings": [visual.get("note", ""), audio.get("note", "")],
            "training_readiness": "NOT_READY",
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
            "confidence": 0.25,
            "extractor_id": "opencv-edge-proxy",
            "extractor_revision": "4.0.0",
        })
    for timestamp, value in audio.get("rms_samples", []):
        rows.append({
            "media_sha256": digest,
            "stage_key": stage_keys["audio_probe"],
            "timestamp_ms": int(round(timestamp * 1000)),
            "feature_name": "audio_rms",
            "value": float(value),
            "confidence": 0.5,
            "extractor_id": "pyav-rms",
            "extractor_revision": "4.0.0",
        })
    for event in events:
        rows.append({
            "media_sha256": digest,
            "stage_key": stage_keys["visual_probe"],
            "timestamp_ms": event["start_ms"],
            "feature_name": "cut_candidate",
            "value": 1.0,
            "confidence": event["confidence"],
            "extractor_id": "opencv-histogram",
            "extractor_revision": "4.0.0",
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
