"""Task-specific, provenance-preserving training views for extracted clips.

These are schema-ready examples, not a claim that source media is licensed or
that pseudo-labels have been human verified. Each row carries explicit gates.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def _jsonl(path: Path, rows: list[dict[str, Any]]) -> dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    return {"path": str(path), "rows": len(rows), "bytes": path.stat().st_size}


def build_training_views(record: dict[str, Any], output_dir: Path | str) -> dict[str, Any]:
    """Write JSONL views for general-LM, ASR and VLM dataset construction."""
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    media = record.get("media", {})
    rights = record.get("rights", {})
    modalities = record.get("modalities", {})
    feature_quality = record.get("quality", {})
    media_id = str(media.get("media_id") or "unknown")
    platform = str(media.get("platform") or "unknown")
    digest = media.get("sha256")
    duration_ms = int(media.get("duration_ms") or 0)
    events = record.get("events", [])
    transcript_events = [
        event for event in events
        if event.get("event_type") == "speech_segment"
        and isinstance(event.get("payload", {}).get("text"), str)
        and event["payload"]["text"].strip()
    ]
    ocr_events = [
        event for event in events
        if event.get("event_type") == "ocr_text_span"
        and isinstance(event.get("payload", {}).get("text"), str)
        and event["payload"]["text"].strip()
    ]
    transcript = " ".join(event["payload"]["text"].strip() for event in transcript_events)
    ocr_text = " ".join(event["payload"]["text"].strip() for event in ocr_events)
    training_permitted = rights.get("model_training_permitted") is True
    base = {
        "example_id": f"{platform}:{media_id}",
        "media_sha256": digest,
        "platform": platform,
        "duration_ms": duration_ms,
        "source_url": media.get("source_metadata", {}).get("canonical_url"),
        "rights": {
            "status": rights.get("status", "NOT_ASSESSED"),
            "model_training_permitted": training_permitted,
        },
        "provenance": record.get("provenance", {}),
        "schema_version": record.get("schema_version"),
    }

    # A causal, evidence-grounded text view. It is useful for corpus curation
    # and downstream instruction construction, but not presented as verified labels.
    text_rows = []
    if transcript or ocr_text:
        context = []
        if transcript:
            context.append(f"Transcript (machine-generated, unverified): {transcript}")
        if ocr_text:
            context.append(f"On-screen text (OCR, unverified): {ocr_text}")
        text_rows.append({
            **base,
            "task": "grounded_clip_description_context",
            "input": (
                f"Describe the content of this {platform} short using only the "
                "following timestamped machine-extracted evidence."
            ),
            "evidence": context,
            "target": None,
            "label_status": "UNLABELED",
            "quality_flags": ["machine_transcript_unverified", "ocr_unverified"],
            "training_eligible": False,
            "blocking_reasons": [
                reason for reason, blocked in [
                    ("model_training_permission_not_confirmed", not training_permitted),
                    ("human_target_label_missing", True),
                ] if blocked
            ],
        })

    asr_rows = []
    for index, event in enumerate(transcript_events):
        payload = event.get("payload", {})
        asr_rows.append({
            **base,
            "segment_id": f"{base['example_id']}:asr:{index:05d}",
            "start_ms": event.get("start_ms"),
            "end_ms": event.get("end_ms"),
            "audio_uri": None,
            "transcript": payload.get("text"),
            "language": payload.get("language"),
            "script": payload.get("script"),
            "asr_quality_flags": payload.get("quality_flags", []),
            "transcript_status": payload.get("quality_status", "UNVERIFIED"),
            "training_eligible": False,
            "blocking_reasons": [
                reason for reason, blocked in [
                    ("audio_segment_asset_not_exported", True),
                    ("human_transcript_verification_missing", True),
                    ("model_training_permission_not_confirmed", not training_permitted),
                ] if blocked
            ],
        })

    vlm_rows = [{
        **base,
        "task": "timestamped_video_understanding",
        "video_uri": None,
        "frame_assets": [],
        "evidence_event_ids": [event.get("event_id") for event in events],
        "transcript": transcript or None,
        "ocr_text": ocr_text or None,
        "target": None,
        "label_status": "UNLABELED",
        "training_eligible": False,
        "blocking_reasons": [
            reason for reason, blocked in [
                ("video_or_frame_assets_not_exported", True),
                ("human_multimodal_annotation_missing", True),
                ("model_training_permission_not_confirmed", not training_permitted),
            ] if blocked
        ],
    }]

    files = {
        "general_lm": _jsonl(output / "training_general_lm.jsonl", text_rows),
        "asr": _jsonl(output / "training_asr.jsonl", asr_rows),
        "vlm": _jsonl(output / "training_vlm.jsonl", vlm_rows),
    }
    manifest = {
        "schema_version": "shortslm.training-bundle.v1",
        "example_id": base["example_id"],
        "media_sha256": digest,
        "created_from_feature_schema": record.get("schema_version"),
        "views": {
            name: {
                "file": Path(details["path"]).name,
                "rows": details["rows"],
                "status": (
                    "SCHEMA_READY_BUT_NOT_TRAINING_ELIGIBLE"
                    if name in {"asr", "vlm"} or text_rows
                    else "EMPTY_NO_USABLE_EVIDENCE"
                ),
            }
            for name, details in files.items()
        },
        "quality_summary": {
            "transcript_segments": len(transcript_events),
            "ocr_spans": len(ocr_events),
            "failed_modalities": [
                name for name, status in modalities.items()
                if isinstance(status, dict) and status.get("status") == "failed"
            ],
            "non_complete_modalities": {
                name: status.get("status")
                for name, status in modalities.items()
                if isinstance(status, dict) and status.get("status") != "complete"
            },
            "quality_gate": feature_quality.get("quality_gate", "NOT_REPORTED"),
            "speech_presence_status": feature_quality.get("speech_presence_status", "NOT_REPORTED"),
            "asr_quality_flags": feature_quality.get("asr_quality_flags", []),
            "ocr_quality_flags": feature_quality.get("ocr_quality_flags", []),
        },
        "rights": base["rights"],
        "training_policy": (
            "No row is marked training-eligible by automatic extraction. Confirm "
            "model-training permission, human-review labels, and required media assets "
            "before training. Never treat views/likes as causal labels."
        ),
    }
    manifest_path = output / "training_manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    files["manifest"] = {
        "path": str(manifest_path),
        "rows": 1,
        "bytes": manifest_path.stat().st_size,
    }
    return files
