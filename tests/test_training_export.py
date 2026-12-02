from __future__ import annotations

import json

from shorts_intelligence.fe_v4.training_export import build_training_views


def _record() -> dict:
    return {
        "schema_version": "4.1.3",
        "media": {
            "platform": "youtube",
            "media_id": "abcdefghijk",
            "sha256": "a" * 64,
            "duration_ms": 5000,
            "source_metadata": {"canonical_url": "https://youtube.com/shorts/abcdefghijk"},
        },
        "rights": {"status": "NOT_ASSESSED", "model_training_permitted": False},
        "provenance": {"pipeline": "test"},
        "modalities": {"asr": {"status": "partial"}, "ocr": {"status": "complete"}},
        "events": [
            {
                "event_id": "speech_00000",
                "event_type": "speech_segment",
                "modality": "audio",
                "start_ms": 100,
                "end_ms": 900,
                "payload": {
                    "text": "Hello world",
                    "language": "en",
                    "quality_status": "UNVERIFIED",
                    "quality_flags": ["low_confidence"],
                },
            },
            {
                "event_id": "ocr_00000",
                "event_type": "ocr_text_span",
                "modality": "visual",
                "start_ms": 200,
                "end_ms": 200,
                "payload": {"text": "Subscribe"},
            },
        ],
    }


def test_training_views_are_task_specific_and_never_auto_eligible(tmp_path):
    outputs = build_training_views(_record(), tmp_path)

    asr = [json.loads(line) for line in (tmp_path / "training_asr.jsonl").read_text().splitlines()]
    vlm = [json.loads(line) for line in (tmp_path / "training_vlm.jsonl").read_text().splitlines()]
    general = [json.loads(line) for line in (tmp_path / "training_general_lm.jsonl").read_text().splitlines()]

    assert len(asr) == 1
    assert asr[0]["transcript"] == "Hello world"
    assert asr[0]["start_ms"] == 100
    assert "human_transcript_verification_missing" in asr[0]["blocking_reasons"]
    assert asr[0]["training_eligible"] is False

    assert len(vlm) == 1
    assert vlm[0]["frame_assets"] == []
    assert "video_or_frame_assets_not_exported" in vlm[0]["blocking_reasons"]
    assert vlm[0]["training_eligible"] is False

    assert len(general) == 1
    assert "Subscribe" in " ".join(general[0]["evidence"])
    assert general[0]["label_status"] == "UNLABELED"
    assert general[0]["training_eligible"] is False

    manifest = json.loads((tmp_path / "training_manifest.json").read_text())
    assert manifest["rights"]["model_training_permitted"] is False
    assert set(outputs) == {"general_lm", "asr", "vlm", "manifest"}


def test_training_views_handle_no_machine_transcript(tmp_path):
    record = _record()
    record["events"] = []
    outputs = build_training_views(record, tmp_path)

    assert outputs["general_lm"]["rows"] == 0
    assert outputs["asr"]["rows"] == 0
    vlm = json.loads((tmp_path / "training_vlm.jsonl").read_text().splitlines()[0])
    assert vlm["transcript"] is None
    assert vlm["training_eligible"] is False
