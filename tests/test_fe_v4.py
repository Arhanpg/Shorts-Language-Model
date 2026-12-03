from __future__ import annotations

import pytest

from shorts_intelligence.fe_v4.ledger import StageLedger
from shorts_intelligence.fe_v4.ocr_tracks import (
    classify_safe_zone,
    collapse_ocr_tracks,
)
from shorts_intelligence.fe_v4.physics import (
    compile_events,
    cut_beat_sync,
    semantic_overlap,
)
from shorts_intelligence.fe_v4.pipeline import (
    _build_extraction_quality,
    _sanitize_transcript_segments,
    _segment_coverage_ratio,
)
from shorts_intelligence.fe_v4.router import route_archetype
from shorts_intelligence.fe_v4.serialization import compile_sfdl


def test_router_probabilities_sum_to_one():
    result = route_archetype(
        speech_ratio=0.4,
        music_ratio=0.8,
        speech_music_overlap=0.6,
        cut_rate_per_min=24,
        text_area_ratio=0.05,
        person_ratio=0.7,
        motion_variance=0.6,
    )
    assert abs(sum(result.probabilities.values()) - 1) < 1e-6
    assert result.primary in result.probabilities


def test_router_does_not_claim_archetype_without_semantic_probes():
    result = route_archetype(
        speech_ratio=None,
        music_ratio=None,
        speech_music_overlap=None,
        cut_rate_per_min=0,
        text_area_ratio=None,
        person_ratio=None,
        motion_variance=None,
    )
    assert result.primary == "unknown"
    assert "vlm" in result.gated_lanes


def test_cut_beat_sync_and_unavailable():
    assert cut_beat_sync([1, 2], [1.02, 2.01])["f1"] == 1.0
    assert cut_beat_sync([], [])["status"] == "unavailable"


def test_semantic_overlap_requires_both_modalities():
    assert semantic_overlap("", "hello")["status"] == "unavailable"
    assert semantic_overlap("save this video", "save this reel")["jaccard"] > 0


def test_event_bounds_and_duplicate_ids_are_strict():
    with pytest.raises(ValueError):
        compile_events(
            [{"event_id": "x", "start_ms": 0, "end_ms": 1100, "confidence": 1}],
            1000,
        )
    with pytest.raises(ValueError):
        compile_events(
            [
                {"event_id": "x", "start_ms": 0, "end_ms": 1, "confidence": 0.5},
                {"event_id": "x", "start_ms": 2, "end_ms": 3, "confidence": 0.5},
            ],
            100,
        )


def test_ocr_temporal_track_collapse():
    observations = [
        {
            "timestamp_ms": 0,
            "text": "SAVE THIS",
            "confidence": 0.9,
            "bbox_norm": (0.1, 0.2, 0.7, 0.3),
        },
        {
            "timestamp_ms": 300,
            "text": "SAVE TH1S",
            "confidence": 0.8,
            "bbox_norm": (0.1, 0.2, 0.7, 0.3),
        },
    ]
    tracks = collapse_ocr_tracks(observations, "instagram")
    assert len(tracks) == 1
    assert tracks[0].observation_count == 2
    assert classify_safe_zone((0.1, 0.2, 0.7, 0.3), "instagram")[0] == "hook_top_safe"


def test_asr_timestamps_are_clipped_and_out_of_range_segments_dropped():
    segments, warnings = _sanitize_transcript_segments(
        [
            {
                "start_seconds": 9.8,
                "end_seconds": 10.4,
                "text": "ending phrase",
                "quality_flags": [],
                "words": [
                    {"start": 9.9, "end": 10.2, "word": "ending"},
                    {"start": 10.2, "end": 10.4, "word": "phrase"},
                ],
            },
            {
                "start_seconds": 10.1,
                "end_seconds": 10.5,
                "text": "outside",
                "quality_flags": [],
                "words": [],
            },
        ],
        10.0,
    )
    assert len(segments) == 1
    assert segments[0]["start_seconds"] == 9.8
    assert segments[0]["end_seconds"] == 10.0
    assert segments[0]["quality_flags"] == ["timestamp_clipped_to_video_duration"]
    assert segments[0]["words"] == [
        {"start": 9.9, "end": 10.0, "word": "ending"}
    ]
    assert warnings


def test_asr_segment_coverage_merges_overlapping_timestamps():
    coverage = _segment_coverage_ratio(
        [
            {"start_seconds": 0.0, "end_seconds": 2.0},
            {"start_seconds": 1.0, "end_seconds": 3.0},
            {"start_seconds": 5.0, "end_seconds": 6.0},
        ],
        10.0,
    )
    assert coverage == 0.4
    assert _segment_coverage_ratio([], 10.0) is None


def test_sfdl_compiler_is_compact_and_does_not_embed_full_record():
    record = {
        "media": {"platform": "youtube", "media_id": "abc", "duration_ms": 1000},
        "route": {"primary": "unknown", "probabilities": {"talking_head": 0.2}},
        "features": {"hook_cuts_0_3s": {"value": 2, "confidence": 0.5, "unit": "count"}},
        "events": [
            {
                "event_id": "speech_0",
                "start_ms": 0,
                "end_ms": 500,
                "modality": "audio",
                "event_type": "speech_segment",
                "confidence": 0.7,
                "payload": {"text": "hello world"},
            }
        ],
        "training_readiness": "NOT_READY",
        "private_blob": "do not leak this unrelated field",
    }
    prompt = compile_sfdl(record)
    assert "hello world" in prompt
    assert "private_blob" not in prompt


def test_sqlite_ledger_reuses_only_successful_existing_artifact(tmp_path):
    artifact = tmp_path / "out.json"
    artifact.write_text("{}")
    ledger = StageLedger(tmp_path / "state.sqlite3")
    key = ledger.start("a" * 64, "test", "1", {"x": 1})
    assert ledger.reusable("a" * 64, "test", "1", {"x": 1}) is None
    ledger.finish(key, "complete", str(artifact))
    assert ledger.reusable("a" * 64, "test", "1", {"x": 1}) == str(artifact)
    assert ledger.reusable("a" * 64, "test", "1", {"x": 2}) is None


def test_github_token_prompt_ignores_stale_environment(monkeypatch):
    from shorts_intelligence.fe_v4 import local_runner

    monkeypatch.setenv("GH_TOKEN", "stale-environment-token")
    monkeypatch.setattr(
        local_runner.getpass,
        "getpass",
        lambda _prompt: "  freshly-entered-token  ",
    )

    token = local_runner._resolve_github_token(None, "GH_TOKEN", prompt=True)

    assert token == "freshly-entered-token"


def test_github_token_cli_value_takes_precedence_over_environment(monkeypatch):
    from shorts_intelligence.fe_v4.local_runner import _resolve_github_token

    monkeypatch.setenv("GH_TOKEN", "environment-token")

    assert _resolve_github_token("cli-token", "GH_TOKEN") == "cli-token"


def test_github_token_environment_is_used_without_prompt(monkeypatch):
    from shorts_intelligence.fe_v4.local_runner import _resolve_github_token

    monkeypatch.setenv("GH_TOKEN", "  environment-token  ")

    assert _resolve_github_token(None, "GH_TOKEN") == "environment-token"


def test_github_token_prompt_rejects_cli_token(monkeypatch):
    from shorts_intelligence.fe_v4.local_runner import _resolve_github_token

    monkeypatch.setenv("GH_TOKEN", "environment-token")

    with pytest.raises(ValueError, match="Choose exactly one token source"):
        _resolve_github_token("cli-token", "GH_TOKEN", prompt=True)


def test_github_cli_token_source_uses_hidden_cli_output(monkeypatch):
    from types import SimpleNamespace

    from shorts_intelligence.fe_v4 import local_runner

    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout=" gh-token-value\n", stderr="")

    monkeypatch.setattr(local_runner.subprocess, "run", fake_run)

    token = local_runner._resolve_github_token(
        None, "GH_TOKEN", use_github_cli=True
    )

    assert token == "gh-token-value"
    assert calls[0][0] == ["gh", "auth", "token", "--hostname", "github.com"]
    assert calls[0][1]["capture_output"] is True
    assert calls[0][1]["timeout"] == 15


def test_github_cli_token_source_preserves_active_environment(monkeypatch):
    from types import SimpleNamespace

    from shorts_intelligence.fe_v4 import local_runner

    monkeypatch.setenv("GH_TOKEN", "active-gh-token")
    monkeypatch.setenv("GITHUB_TOKEN", "other-token")
    captured = {}

    def fake_run(_command, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(returncode=0, stdout="active-gh-token", stderr="")

    monkeypatch.setattr(local_runner.subprocess, "run", fake_run)

    token = local_runner._github_cli_token()

    assert token == "active-gh-token"
    assert "env" not in captured


def test_github_cli_token_source_reports_missing_cli(monkeypatch):
    from shorts_intelligence.fe_v4 import local_runner

    def missing_cli(*_args, **_kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(local_runner.subprocess, "run", missing_cli)

    with pytest.raises(RuntimeError, match="GitHub CLI"):
        local_runner._resolve_github_token(
            None, "GH_TOKEN", use_github_cli=True
        )


def test_token_sources_are_mutually_exclusive():
    from shorts_intelligence.fe_v4.local_runner import _resolve_github_token

    with pytest.raises(ValueError, match="Choose exactly one token source"):
        _resolve_github_token(
            "cli-token", "GH_TOKEN", use_github_cli=True
        )


def test_uploaded_feature_directory_cleanup_removes_tree(tmp_path):
    from shorts_intelligence.fe_v4.local_runner import _remove_local_tree

    output = tmp_path / "features" / "youtube" / "video123"
    output.mkdir(parents=True)
    (output / "feature.json").write_text("{}", encoding="utf-8")
    (output / "nested").mkdir()
    (output / "nested" / "stage.json").write_text("{}", encoding="utf-8")

    assert _remove_local_tree(output)
    assert not output.exists()


def test_uploaded_feature_directory_cleanup_is_idempotent(tmp_path):
    from shorts_intelligence.fe_v4.local_runner import _remove_local_tree

    output = tmp_path / "already-removed"
    assert _remove_local_tree(output)
    assert not output.exists()



def test_quality_gate_does_not_treat_missing_audio_as_asr_failure():
    result = _build_extraction_quality(
        {"status": "skipped"},
        {"status": "complete", "spans": [{"text": "caption"}]},
        audio_present=False,
        transcript_segments=[],
        timestamp_warnings=[],
    )
    assert result["speech_presence_status"] == "ABSENT_IN_MEDIA"
    assert result["asr_quality_flags"] == []
    assert result["quality_gate"] == "AUTOMATED_CHECKS_PASSED_NOT_ACCURACY_CERTIFIED"


def test_quality_gate_flags_zero_asr_segments_and_skipped_ocr():
    result = _build_extraction_quality(
        {"status": "partial"},
        {"status": "skipped", "spans": []},
        audio_present=True,
        transcript_segments=[],
        timestamp_warnings=[],
    )
    assert result["speech_presence_status"] == "UNVERIFIED_ZERO_SEGMENTS"
    assert "zero_segments_speech_absence_unverified" in result["asr_quality_flags"]
    assert "asr_stage_partial" in result["asr_quality_flags"]
    assert result["ocr_quality_flags"] == ["ocr_not_run"]
    assert result["quality_gate"] == "REVIEW_REQUIRED"


def test_quality_gate_flags_failed_asr_without_inventing_speech_absence():
    result = _build_extraction_quality(
        {"status": "failed"},
        {"status": "complete", "spans": [{"text": "caption"}]},
        audio_present=True,
        transcript_segments=[],
        timestamp_warnings=[],
    )
    assert result["speech_presence_status"] == "UNVERIFIED_ZERO_SEGMENTS"
    assert "asr_stage_failed" in result["asr_quality_flags"]
    assert result["quality_gate"] == "REVIEW_REQUIRED"
