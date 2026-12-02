from __future__ import annotations

import json
import sys
from pathlib import Path
from threading import Semaphore
from types import ModuleType, SimpleNamespace

from typer.main import get_command

from shorts_intelligence.cli import app
from shorts_intelligence.fe_v4 import local_runner
from shorts_intelligence.fe_v4.local_runner import (
    GitHubFeaturePublisher,
    LocalFeatureStore,
    URLItem,
    _backup_local_output,
    _copy_local_artifacts,
    _discard_local_backup,
    _find_project_root,
    _recover_local_output_backups,
    _resolve_github_token,
    _restore_local_output,
    _should_process_item,
    build_upload_files,
    build_vlm_annotation_template,
    canonicalize_url,
    detect_local_devices,
    load_url_inventory,
)


def test_completed_items_are_permanently_excluded_even_with_legacy_flag():
    assert not _should_process_item(
        "completed",
        retry_failed=False,
        reprocess_completed=False,
        pending_publish=False,
    )
    assert not _should_process_item(
        "completed",
        retry_failed=False,
        reprocess_completed=True,
        pending_publish=False,
    )
    assert _should_process_item(
        "completed",
        retry_failed=False,
        reprocess_completed=False,
        pending_publish=False,
        rebuild_completed=True,
    )
    assert not _should_process_item(
        "pending_publish",
        retry_failed=True,
        reprocess_completed=True,
        pending_publish=False,
    )
    assert not _should_process_item(
        "failed",
        retry_failed=False,
        reprocess_completed=True,
        pending_publish=False,
    )
    assert _should_process_item(
        "failed",
        retry_failed=True,
        reprocess_completed=False,
        pending_publish=False,
    )


def test_canonicalize_youtube_and_instagram_links():
    yt = canonicalize_url(
        "youtube",
        "https://www.youtube.com/watch?v=AbCdEf12345&t=8",
    )
    short = canonicalize_url("youtube", "https://youtu.be/AbCdEf12345?si=abc")
    ig = canonicalize_url("instagram", "https://www.instagram.com/reel/ABCd_12345/?igsh=abc")

    assert yt == URLItem("youtube", "AbCdEf12345", "https://www.youtube.com/shorts/AbCdEf12345")
    assert short == yt
    assert ig == URLItem("instagram", "ABCd_12345", "https://www.instagram.com/reel/ABCd_12345/")
    assert canonicalize_url("instagram", "https://example.com/reel/ABCd_12345/") is None


def test_load_inventory_accepts_windows_hidden_txt_extensions_and_round_robin(tmp_path):
    # Windows Explorer may hide .txt, but the physical filenames still include it.
    (tmp_path / "instagram_reels.txt").write_text(
        "https://www.instagram.com/reel/IG000001/\n"
        "https://www.instagram.com/reel/IG000001/?igsh=duplicate\n"
        "https://www.instagram.com/reel/IG000002/\n",
        encoding="utf-8",
    )
    (tmp_path / "youtube_shorts.txt").write_text(
        "https://www.youtube.com/shorts/AbCdEf12345\n"
        "https://youtu.be/ZyXwVu98765\n"
        "not a video URL\n",
        encoding="utf-8",
    )

    items, stats = load_url_inventory(tmp_path)

    assert [item.platform for item in items] == [
        "instagram", "youtube", "instagram", "youtube"
    ]
    assert stats["valid_unique"] == 4
    assert stats["duplicate_ids"] == 1
    assert stats["invalid_lines"] == 1


def test_local_store_only_skips_after_explicit_completion(tmp_path):
    store = LocalFeatureStore(tmp_path / "state.sqlite3")
    item = URLItem("youtube", "AbCdEf12345", "https://www.youtube.com/shorts/AbCdEf12345")
    try:
        store.queue(item)
        assert store.states()[item.key] == "downloading"
        store.set_pending_publish(item, "a" * 64, tmp_path, {"feature.json": tmp_path / "feature.json"})
        assert store.states()[item.key] == "pending_publish"
        store.mark_completed(item, "commit-sha")
        assert store.states()[item.key] == "completed"
        assert store.counts()["completed"] == 1
    finally:
        store.close()


def test_build_upload_files_removes_local_absolute_paths(tmp_path):
    item = URLItem("instagram", "IG000001", "https://www.instagram.com/reel/IG000001/")
    output = tmp_path / "features"
    output.mkdir()
    (output / "feature.fe-v4.json").write_text(json.dumps({
        "media": {"sha256": "a" * 64},
        "artifacts": {
            "tier_a": {"status": "complete", "path": str(output / "tier-a.parquet")},
            "tier_b": {"status": "complete", "path": str(output / "tier-b.sfdl.json")},
            "feature_json_path": str(output / "feature.fe-v4.json"),
        },
    }), encoding="utf-8")
    (output / "tier-b.sfdl.json").write_text("{}", encoding="utf-8")
    (output / "tier-a.parquet").write_bytes(b"parquet")
    record = {
        "artifacts": {
            "feature_json_path": str(output / "feature.fe-v4.json"),
            "tier_b": {"path": str(output / "tier-b.sfdl.json")},
            "tier_a": {"status": "complete", "path": str(output / "tier-a.parquet")},
        }
    }

    files = build_upload_files(
        item, record, output, "personal_pilot/features_v4_1_3"
    )
    feature_remote = (
        "personal_pilot/features_v4_1_3/instagram/IG000001.fe-v4.json"
    )
    payload = json.loads(files[feature_remote].read_text(encoding="utf-8"))

    assert set(files) == {
        feature_remote,
        "personal_pilot/features_v4_1_3/instagram/IG000001.sfdl.json",
        "personal_pilot/features_v4_1_3/instagram/IG000001.tier-a.parquet",
        "personal_pilot/features_v4_1_3/instagram/IG000001.training-manifest.json",
        "personal_pilot/features_v4_1_3/instagram/IG000001.training-vlm.jsonl",
    }
    assert "path" not in payload["artifacts"]["tier_a"]
    assert "path" not in payload["artifacts"]["tier_b"]
    assert str(tmp_path) not in json.dumps(payload)


class FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None, text: str = ""):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text
        self.headers = {}

    def json(self):
        return self._payload


class FakeGitHubSession:
    def __init__(self):
        self.headers = {}
        self.calls = []
        self.blob_count = 0

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if method == "GET" and url.endswith("/repos/Arhanpg/ShortsLM-Personal-Features/"):
            return FakeResponse(200, {"private": True})
        if method == "GET" and url.endswith("/git/ref/heads/main"):
            return FakeResponse(200, {"object": {"sha": "parent-sha"}})
        if method == "GET" and url.endswith("/git/commits/parent-sha"):
            return FakeResponse(200, {"tree": {"sha": "base-tree"}})
        if method == "POST" and url.endswith("/git/blobs"):
            self.blob_count += 1
            return FakeResponse(201, {"sha": f"blob-{self.blob_count}"})
        if method == "POST" and url.endswith("/git/trees"):
            return FakeResponse(201, {"sha": "new-tree"})
        if method == "POST" and url.endswith("/git/commits"):
            return FakeResponse(201, {"sha": "new-commit"})
        if method == "PATCH" and url.endswith("/git/refs/heads/main"):
            return FakeResponse(200, {"object": {"sha": "new-commit"}})
        raise AssertionError(f"Unexpected GitHub request: {method} {url}")


def test_publisher_creates_one_atomic_commit_for_video_artifacts(tmp_path):
    session = FakeGitHubSession()
    publisher = GitHubFeaturePublisher(
        "Arhanpg/ShortsLM-Personal-Features",
        "main",
        "personal_pilot/features_v4_1_3",
        "test-token",
        session=session,
    )
    a = tmp_path / "a.json"
    b = tmp_path / "b.json"
    c = tmp_path / "c.parquet"
    a.write_text("{}", encoding="utf-8")
    b.write_text("{}", encoding="utf-8")
    c.write_bytes(b"parquet")

    commit = publisher.publish({
        "feature.fe-v4.json": a,
        "feature.sfdl.json": b,
        "feature.tier-a.parquet": c,
    }, message_prefix="test clip")

    assert commit == "new-commit"
    assert session.blob_count == 3
    assert sum(
        method == "POST" and url.endswith("/git/commits")
        for method, url, _kwargs in session.calls
    ) == 1
    assert sum(
        method == "PATCH" and url.endswith("/git/refs/heads/main")
        for method, url, _kwargs in session.calls
    ) == 1


def test_publisher_write_errors_explain_missing_contents_scope():
    response = FakeResponse(
        403,
        {"message": "Resource not accessible by personal access token"},
        text="Resource not accessible by personal access token",
    )
    error = GitHubFeaturePublisher._write_error(
        "create the feature artifact", response
    )
    assert "HTTP 403" in str(error)
    assert "Contents: Read and write" in str(error)


def test_publisher_refuses_public_destination():
    class PublicSession(FakeGitHubSession):
        def request(self, method, url, **kwargs):
            self.calls.append((method, url, kwargs))
            if method == "GET" and url.endswith("/repos/Arhanpg/ShortsLM-Personal-Features/"):
                return FakeResponse(200, {"private": False})
            raise AssertionError("Public repo validation must stop before branch access.")

    try:
        GitHubFeaturePublisher(
            "Arhanpg/ShortsLM-Personal-Features", "main",
            "personal_pilot/features_v4_1_3", "token",
            session=PublicSession(),
        )
    except RuntimeError as exc:
        assert "not private" in str(exc)
    else:
        raise AssertionError("Publisher must refuse a public feature repository.")


def test_gpu_detection_uses_asr_cuda_and_cpu_ocr_for_four_gb_card(monkeypatch):
    monkeypatch.setattr(
        local_runner, "_probe_asr_cuda_runtime", lambda: (True, [])
    )
    fake_ct2 = ModuleType("ctranslate2")
    fake_ct2.get_cuda_device_count = lambda: 1
    fake_paddle = ModuleType("paddle")
    fake_paddle.is_compiled_with_cuda = lambda: True
    fake_paddle.device = SimpleNamespace(
        cuda=SimpleNamespace(device_count=lambda: 1)
    )
    monkeypatch.setitem(sys.modules, "ctranslate2", fake_ct2)
    monkeypatch.setitem(sys.modules, "paddle", fake_paddle)
    monkeypatch.setattr("shutil.which", lambda name: "nvidia-smi" if name == "nvidia-smi" else None)
    monkeypatch.setattr(
        "subprocess.run",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=0, stdout="NVIDIA GeForce RTX 3050, 4096 MiB\n"
        ),
    )

    devices = detect_local_devices("auto", "auto")

    assert devices["asr_device"] == "cuda"
    assert devices["ocr_device"] == "cpu"
    assert devices["ocr_cuda_count"] == 1


def test_gpu_device_roles_can_be_explicitly_swapped(monkeypatch):
    monkeypatch.setattr(
        local_runner, "_probe_asr_cuda_runtime", lambda: (True, [])
    )
    fake_ct2 = ModuleType("ctranslate2")
    fake_ct2.get_cuda_device_count = lambda: 1
    fake_paddle = ModuleType("paddle")
    fake_paddle.is_compiled_with_cuda = lambda: True
    fake_paddle.device = SimpleNamespace(
        cuda=SimpleNamespace(device_count=lambda: 1)
    )
    monkeypatch.setitem(sys.modules, "ctranslate2", fake_ct2)
    monkeypatch.setitem(sys.modules, "paddle", fake_paddle)
    monkeypatch.setattr("shutil.which", lambda _name: None)

    devices = detect_local_devices("cpu", "cuda")

    assert devices["asr_device"] == "cpu"
    assert devices["ocr_device"] == "cuda"


def test_local_cli_feature_commands_are_registered():
    root_command = get_command(app)
    features_command = root_command.commands["features"]
    assert set(features_command.commands) >= {"run", "status", "check-destination"}

    run_command = features_command.commands["run"]
    option_names = {
        option
        for parameter in run_command.params
        for option in getattr(parameter, "opts", [])
    }
    assert "--destination-repo" in option_names
    assert "--input-dir" in option_names
    assert "--limit" in option_names
    assert "--github-token" in option_names
    assert "--github-token-prompt" in option_names
    assert "--reprocess-completed" in option_names
    assert "--rebuild-completed" in option_names
    state_db_option = next(
        parameter for parameter in run_command.params
        if "--state-db" in getattr(parameter, "opts", [])
    )
    assert state_db_option.default == Path(".shortslm/local_features.sqlite3")

    status_command = features_command.commands["status"]
    status_db_option = next(
        parameter for parameter in status_command.params
        if "--state-db" in getattr(parameter, "opts", [])
    )
    assert status_db_option.default == Path(".shortslm/local_features.sqlite3")

    destination_command = features_command.commands["check-destination"]
    destination_options = {
        option
        for parameter in destination_command.params
        for option in getattr(parameter, "opts", [])
    }
    assert "--github-token" in destination_options
    assert "--github-token-prompt" in destination_options


def test_explicit_github_token_overrides_environment(monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "old-or-invalid-token")
    assert _resolve_github_token("new-token", "GH_TOKEN") == "new-token"
    assert _resolve_github_token(None, "GH_TOKEN") == "old-or-invalid-token"


def test_github_token_resolution_trims_whitespace(monkeypatch):
    monkeypatch.delenv("GH_TOKEN", raising=False)
    assert _resolve_github_token("  pasted-token  ", "GH_TOKEN") == "pasted-token"


def test_publisher_explains_private_repository_404_without_downloads():
    class NotFoundSession(FakeGitHubSession):
        def request(self, method, url, **kwargs):
            self.calls.append((method, url, kwargs))
            if method == "GET" and url.endswith("/repos/Arhanpg/ShortsLM-Personal-Features/"):
                return FakeResponse(404, {"message": "Not Found"})
            if method == "GET" and url.endswith("/user"):
                return FakeResponse(200, {"login": "Arhanpg"})
            raise AssertionError("Validation must stop before branch access.")

    try:
        GitHubFeaturePublisher(
            "Arhanpg/ShortsLM-Personal-Features",
            "main",
            "personal_pilot/features_v4_1_3",
            "token-without-repo-access",
            session=NotFoundSession(),
        )
    except RuntimeError as exc:
        message = str(exc)
        assert "HTTP 404" in message
        assert "Contents: Read and write" in message
        assert "No videos were downloaded" in message
    else:
        raise AssertionError("Publisher must reject inaccessible private destinations.")


def test_vlm_annotation_template_is_unlabeled_and_evidence_linked():
    record = {
        "schema_version": "4.1.3",
        "media": {
            "platform": "youtube",
            "media_id": "AbCdEf12345",
            "sha256": "a" * 64,
            "duration_ms": 12000,
            "source_metadata": {
                "canonical_url": "https://www.youtube.com/shorts/AbCdEf12345",
                "title": "Test short",
                "description": "Wait for the reveal",
                "creator": "ExampleCreator",
                "hashtags": ["shorts"],
                "platform_native_metrics": {"views": 12345, "plays": None},
                "observed_at": "2026-12-01T12:00:00Z",
            },
        },
        "rights": {"status": "NOT_ASSESSED", "model_training_permitted": False},
        "features": {"hook_first_speech_s": {"value": 0.4, "unit": "s"}},
        "modalities": {"asr": {"status": "complete"}, "ocr": {"status": "partial"}},
        "events": [
            {"event_id": "speech_00000", "event_type": "speech_segment", "modality": "audio"},
            {"event_id": "ocr_00000", "event_type": "ocr_text_span", "modality": "visual"},
            {"event_id": "cut_00000", "event_type": "cut_candidate", "modality": "visual"},
        ],
    }

    template = build_vlm_annotation_template(record)

    assert template["annotation"]["status"] == "UNLABELED"
    assert template["annotation"]["labels"] is None
    assert template["evidence"]["event_references"]["transcript"] == ["speech_00000"]
    assert template["evidence"]["event_references"]["ocr"] == ["ocr_00000"]
    assert template["visual_assets"]["status"] == "NOT_EXPORTED_BY_BASELINE"
    assert template["training_eligibility"]["eligible_for_finetuning"] is False
    assert "model_training_permission_not_confirmed" in (
        template["training_eligibility"]["blocking_reasons"]
    )
    assert template["target_fields"]["attention_and_engagement_hypotheses"][
        "causal_status"
    ] == "HYPOTHESIS_NOT_ESTABLISHED"


def test_build_upload_files_includes_vlm_annotation_and_sanitizes_path(tmp_path):
    item = URLItem("youtube", "AbCdEf12345", "https://www.youtube.com/shorts/AbCdEf12345")
    output = tmp_path / "features"
    output.mkdir()
    (output / "feature.fe-v4.json").write_text(json.dumps({
        "media": {"sha256": "a" * 64},
        "artifacts": {
            "tier_a": {"status": "unavailable"},
            "tier_b": {"status": "complete", "path": str(output / "tier-b.sfdl.json")},
            "feature_json_path": str(output / "feature.fe-v4.json"),
            "vlm_annotation_template": {
                "status": "UNLABELED_TEMPLATE",
                "path": str(output / "vlm-annotation.json"),
            },
        },
    }), encoding="utf-8")
    (output / "tier-b.sfdl.json").write_text("{}", encoding="utf-8")
    (output / "vlm-annotation.json").write_text("{}", encoding="utf-8")
    record = {
        "artifacts": {
            "feature_json_path": str(output / "feature.fe-v4.json"),
            "tier_b": {"path": str(output / "tier-b.sfdl.json")},
            "tier_a": {"status": "unavailable"},
            "vlm_annotation_template": {
                "status": "UNLABELED_TEMPLATE",
                "path": str(output / "vlm-annotation.json"),
            },
        }
    }

    files = build_upload_files(item, record, output, "personal_pilot/features_v4_1_4")
    remote = "personal_pilot/features_v4_1_4/youtube/AbCdEf12345.vlm-annotation.json"
    feature_remote = "personal_pilot/features_v4_1_4/youtube/AbCdEf12345.fe-v4.json"
    feature_payload = json.loads(files[feature_remote].read_text(encoding="utf-8"))

    assert remote in files
    assert "path" not in feature_payload["artifacts"]["vlm_annotation_template"]
    assert feature_payload["artifacts"]["vlm_annotation_template"]["remote_path"] == remote
    assert str(tmp_path) not in json.dumps(feature_payload)


def test_extract_one_preserves_download_metadata_and_writes_annotation_template(
    monkeypatch, tmp_path
):
    item = URLItem(
        "youtube",
        "AbCdEf12345",
        "https://www.youtube.com/shorts/AbCdEf12345",
    )
    media_path = tmp_path / "downloads" / "clip.mp4"
    media_path.parent.mkdir()
    media_path.write_bytes(b"mp4")
    sidecar_path = media_path.with_suffix(".metadata.json")
    sidecar_path.write_text(json.dumps({
        "downloaded_at": "2026-12-01T12:00:00+00:00",
        "candidate": {
            "platform": "youtube",
            "source_id": item.media_id,
            "canonical_url": item.url,
            "title": "Example title",
            "description": "A short with #hook",
            "creator": "ExampleCreator",
            "hashtags": ["hook"],
            "upload_date": "20261130",
            "view_count": 100000,
            "play_count": None,
            "metric_source": "yt-dlp:view_count",
            "metadata": {
                "rights_status": "not_assessed",
                "model_training_permitted": False,
                "acquisition": {
                    "extractor": "yt-dlp",
                    "observed_at": "2026-12-01T12:00:00+00:00",
                },
                "platform_metadata": {
                    "metric_name": "view_count",
                    "metric_kind": "views",
                    "metric_value_exact_as_reported": 100000,
                    "view_count_exact_as_reported": 100000,
                    "play_count_exact_as_reported": None,
                    "like_count": 1200,
                    "comment_count": 75,
                },
            },
        },
    }), encoding="utf-8")

    runner = local_runner.LocalFeatureRunner.__new__(
        local_runner.LocalFeatureRunner
    )
    runner.work_dir = tmp_path / "feature_work"
    runner.ledger = object()
    runner.max_duration_seconds = 180.0
    runner.max_file_size_mb = 1000
    runner.asr_model = "large-v3-turbo"
    runner.devices = {"asr_device": "cuda", "ocr_prefer_gpu": False}
    runner.asr_timeout_seconds = 300
    runner.cpu_threads = 2
    runner.ocr_max_frames = 12
    runner.gpu_semaphore = Semaphore(1)

    def fake_extract(*_args, **_kwargs):
        output_dir = runner.work_dir / "features" / item.platform / item.media_id
        output_dir.mkdir(parents=True, exist_ok=True)
        feature_path = output_dir / "clip.fe-v4.json"
        record = {
            "schema_version": "4.1.3",
            "media": {
                "platform": item.platform,
                "media_id": item.media_id,
                "sha256": "a" * 64,
                "duration_ms": 12000,
            },
            "provenance": {},
            "rights": {
                "status": "NOT_ASSESSED",
                "model_training_permitted": False,
            },
            "features": {"hook_first_speech_s": {"value": 0.4}},
            "modalities": {"asr": {"status": "complete"}, "ocr": {"status": "complete"}},
            "events": [
                {
                    "event_id": "speech_00000",
                    "event_type": "speech_segment",
                    "modality": "audio",
                }
            ],
            "artifacts": {
                "feature_json_path": str(feature_path),
                "tier_a": {"status": "unavailable"},
                "tier_b": {"path": str(output_dir / "clip.sfdl.json")},
            },
        }
        feature_path.write_text(json.dumps(record), encoding="utf-8")
        return record

    monkeypatch.setattr(local_runner, "extract_v4", fake_extract)
    record, output_dir = runner._extract_one(item, media_path)

    source = record["media"]["source_metadata"]
    assert source["title"] == "Example title"
    assert source["creator"] == "ExampleCreator"
    assert source["published_at"] == "2026-11-30"
    assert source["platform_native_metrics"]["metric_kind"] == "views"
    assert source["platform_native_metrics"]["metric_value"] == 100000
    assert record["rights"]["model_training_permitted"] is False
    template_path = Path(record["artifacts"]["vlm_annotation_template"]["path"])
    assert template_path.is_file()
    template = json.loads(template_path.read_text(encoding="utf-8"))
    assert template["annotation"]["status"] == "UNLABELED"
    assert template["clip"]["metrics"]["metric_kind"] == "views"
    assert template["training_eligibility"]["eligible_for_finetuning"] is False
    updated_feature = json.loads(
        Path(record["artifacts"]["feature_json_path"]).read_text(encoding="utf-8")
    )
    assert updated_feature["media"]["source_metadata"]["view_count"] == 100000
    assert output_dir.is_dir()



def test_local_completion_retains_output_path_and_skips_on_resume(tmp_path):
    store = LocalFeatureStore(tmp_path / "state.sqlite3")
    item = URLItem("youtube", "AbCdEf12345", "https://www.youtube.com/shorts/AbCdEf12345")
    output = tmp_path / "outputs" / "youtube" / item.media_id
    output.mkdir(parents=True)
    try:
        store.queue(item)
        store.mark_local_completed(item, output)
        assert store.states()[item.key] == "completed"
        completed = store.completed_outputs()
        assert len(completed) == 1
        assert Path(completed[0]["local_output_dir"]) == output.resolve()
        assert store.counts()["completed"] == 1
    finally:
        store.close()


def test_local_only_cli_exposes_output_and_does_not_require_github_options():
    root_command = get_command(app)
    run_command = root_command.commands["features"].commands["run"]
    option_names = {
        option
        for parameter in run_command.params
        for option in getattr(parameter, "opts", [])
    }
    assert "--local-only" in option_names
    assert "--output-dir" in option_names



def test_local_artifact_materialization_keeps_training_views_only_in_subdirectory(tmp_path):
    output_dir = tmp_path / "clip"
    training_dir = output_dir / "training_views"
    training_dir.mkdir(parents=True)
    training = training_dir / "training_asr.jsonl"
    training.write_text('{"transcript":"machine output"}\n', encoding="utf-8")
    sfdl = output_dir / "extract.sfdl.json"
    sfdl.write_text("{}", encoding="utf-8")
    upload_feature = output_dir / "upload.fe-v4.json"
    upload_feature.write_text("{}", encoding="utf-8")

    copied = _copy_local_artifacts(
        {
            "remote/clip.training-asr.jsonl": training,
            "remote/clip.sfdl.json": sfdl,
            "remote/clip.fe-v4.json": upload_feature,
        },
        output_dir,
    )

    assert "training_views/training_asr.jsonl" in copied
    assert "clip.training-asr.jsonl" not in copied
    assert not (output_dir / "clip.training-asr.jsonl").exists()
    assert (output_dir / "clip.sfdl.json").is_file()
    assert (output_dir / "clip.fe-v4.json").is_file()
    assert "upload.fe-v4.json" not in copied



def test_reprocess_backup_restores_previous_bundle_after_failure(tmp_path):
    output_dir = tmp_path / "instagram" / "clip-1"
    output_dir.mkdir(parents=True)
    (output_dir / "clip-1.fe-v4.json").write_text("old-good-output", encoding="utf-8")

    backup_dir = _backup_local_output(output_dir)

    assert backup_dir is not None
    assert not output_dir.exists()
    assert (backup_dir / "clip-1.fe-v4.json").read_text(encoding="utf-8") == "old-good-output"

    output_dir.mkdir(parents=True)
    (output_dir / "partial.json").write_text("partial-new-output", encoding="utf-8")
    _restore_local_output(output_dir, backup_dir)

    assert (output_dir / "clip-1.fe-v4.json").read_text(encoding="utf-8") == "old-good-output"
    assert not (output_dir / "partial.json").exists()
    assert not backup_dir.exists()


def test_reprocess_backup_is_discarded_only_after_success(tmp_path):
    output_dir = tmp_path / "youtube" / "clip-2"
    output_dir.mkdir(parents=True)
    (output_dir / "clip-2.fe-v4.json").write_text("old-output", encoding="utf-8")

    backup_dir = _backup_local_output(output_dir)
    assert backup_dir is not None

    output_dir.mkdir(parents=True)
    (output_dir / "clip-2.fe-v4.json").write_text("new-output", encoding="utf-8")
    _discard_local_backup(backup_dir)

    assert (output_dir / "clip-2.fe-v4.json").read_text(encoding="utf-8") == "new-output"
    assert not backup_dir.exists()



def test_recover_interrupted_reprocess_restores_previous_output(tmp_path):
    output_root = tmp_path / "features"
    platform_dir = output_root / "instagram"
    platform_dir.mkdir(parents=True)
    backup_dir = platform_dir / ".clip-1.reprocess-backup"
    backup_dir.mkdir()
    (backup_dir / "clip-1.fe-v4.json").write_text("previous-good-output", encoding="utf-8")
    partial_output = platform_dir / "clip-1"
    partial_output.mkdir()
    (partial_output / "partial.json").write_text("interrupted-output", encoding="utf-8")

    recovered = _recover_local_output_backups(output_root)

    assert recovered == 1
    assert (partial_output / "clip-1.fe-v4.json").read_text(encoding="utf-8") == "previous-good-output"
    assert not (partial_output / "partial.json").exists()
    assert not backup_dir.exists()


def test_recover_interrupted_reprocess_keeps_complete_new_bundle(tmp_path):
    output_root = tmp_path / "features"
    platform_dir = output_root / "youtube"
    platform_dir.mkdir(parents=True)
    backup_dir = platform_dir / ".clip-2.reprocess-backup"
    backup_dir.mkdir()
    (backup_dir / "clip-2.fe-v4.json").write_text("previous-output", encoding="utf-8")
    output_dir = platform_dir / "clip-2"
    output_dir.mkdir()
    (output_dir / "clip-2.fe-v4.json").write_text("new-output", encoding="utf-8")
    (output_dir / "local-run-manifest.json").write_text(
        json.dumps({"schema_version": "shortslm.local-feature-manifest.v1"}),
        encoding="utf-8",
    )

    recovered = _recover_local_output_backups(output_root)

    assert recovered == 0
    assert (output_dir / "clip-2.fe-v4.json").read_text(encoding="utf-8") == "new-output"
    assert not backup_dir.exists()



def test_gpu_detection_falls_back_when_cuda_runtime_libraries_are_missing(monkeypatch):
    fake_ct2 = ModuleType("ctranslate2")
    fake_ct2.get_cuda_device_count = lambda: 1
    fake_paddle = ModuleType("paddle")
    fake_paddle.is_compiled_with_cuda = lambda: True
    fake_paddle.device = SimpleNamespace(
        cuda=SimpleNamespace(device_count=lambda: 1)
    )
    monkeypatch.setitem(sys.modules, "ctranslate2", fake_ct2)
    monkeypatch.setitem(sys.modules, "paddle", fake_paddle)
    monkeypatch.setattr("shutil.which", lambda _name: None)
    monkeypatch.setattr(
        local_runner,
        "_probe_asr_cuda_runtime",
        lambda: (False, ["cublas64_12.dll", "cudnn64_9.dll"]),
    )

    devices = detect_local_devices("auto", "auto")

    assert devices["asr_cuda_count"] == 1
    assert devices["asr_cuda_available"] is False
    assert devices["asr_device"] == "cpu"
    assert devices["asr_cuda_missing_libraries"] == [
        "cublas64_12.dll", "cudnn64_9.dll"
    ]
    assert devices["ocr_device"] == "cuda"



def test_sqlite_claims_are_atomic_and_completed_ids_never_repeat(tmp_path):
    store_a = LocalFeatureStore(tmp_path / "project" / ".shortslm" / "local_features.sqlite3")
    store_b = LocalFeatureStore(tmp_path / "project" / ".shortslm" / "local_features.sqlite3")
    items = [
        URLItem("youtube", f"VideoID{i:06d}", f"https://www.youtube.com/shorts/VideoID{i:06d}")
        for i in range(4)
    ]
    try:
        first, first_stats = store_a.claim_batch(
            items, limit=2, lease_owner="worker-a", retry_failed=False
        )
        second, second_stats = store_b.claim_batch(
            items, limit=2, lease_owner="worker-b", retry_failed=False
        )

        assert [item.media_id for item in first] == ["VideoID000000", "VideoID000001"]
        assert [item.media_id for item in second] == ["VideoID000002", "VideoID000003"]
        assert first_stats["claimed"] == 2
        assert second_stats["claimed"] == 2
        assert not ({item.key for item in first} & {item.key for item in second})

        store_a.mark_local_completed(first[0], tmp_path / "features" / "youtube" / first[0].media_id)
        store_a.release_claims("worker-a")
        store_b.release_claims("worker-b")

        third, third_stats = store_b.claim_batch(
            items, limit=4, lease_owner="worker-c", retry_failed=False
        )
        assert first[0].key not in {item.key for item in third}
        assert third_stats["completed"] == 1
        assert len(third) == 3

        rebuilt, rebuild_stats = store_a.claim_batch(
            [first[0]],
            limit=1,
            lease_owner="rebuild",
            retry_failed=False,
            rebuild_completed=True,
        )
        assert [item.media_id for item in rebuilt] == ["VideoID000000"]
        assert rebuild_stats["claimed"] == 1
    finally:
        store_a.close()
        store_b.close()


def test_sqlite_claims_are_unique_across_concurrent_store_connections(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    database = tmp_path / "state.sqlite3"
    inventory = [
        URLItem("instagram", f"Reel{i:08d}", f"https://www.instagram.com/reel/Reel{i:08d}/")
        for i in range(100)
    ]
    stores = [LocalFeatureStore(database), LocalFeatureStore(database)]

    def claim(index):
        return stores[index].claim_batch(
            inventory,
            limit=50,
            lease_owner=f"parallel-{index}",
            retry_failed=False,
        )[0]

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = list(pool.map(claim, range(2)))
        first_keys = {item.key for item in first}
        second_keys = {item.key for item in second}
        assert len(first) == 50
        assert len(second) == 50
        assert first_keys.isdisjoint(second_keys)
        assert len(first_keys | second_keys) == 100
    finally:
        for store in stores:
            store.close()


def test_legacy_feature_ledger_migrates_completed_ids_once(tmp_path):
    legacy_path = (
        tmp_path / "Personal features" / "features-output" / ".shortslm"
        / "local_features_v4_1_4.sqlite3"
    )
    legacy = LocalFeatureStore(legacy_path)
    item = URLItem("youtube", "AbCdEf12345", "https://www.youtube.com/shorts/AbCdEf12345")
    unfinished = URLItem("instagram", "IG000001", "https://www.instagram.com/reel/IG000001/")
    try:
        legacy.queue(item)
        legacy.mark_local_completed(item, tmp_path / "features" / "youtube" / item.media_id)
        legacy.queue(unfinished)
    finally:
        legacy.close()

    project_store = LocalFeatureStore(tmp_path / "Shorts-Language-Model" / ".shortslm" / "local_features.sqlite3")
    try:
        migrated = project_store.import_legacy_database(legacy_path)
        assert migrated == 2
        assert project_store.states()[item.key] == "completed"
        assert project_store.states()[unfinished.key] == "deferred"
        assert project_store.import_legacy_database(legacy_path) == 0
    finally:
        project_store.close()


def test_local_manifests_recover_completed_ids_when_legacy_sqlite_is_missing(tmp_path):
    output_root = tmp_path / "Personal features" / "Local features"
    item = URLItem(
        "youtube",
        "AbCdEf12345",
        "https://www.youtube.com/shorts/AbCdEf12345",
    )
    output_dir = output_root / item.platform / item.media_id
    output_dir.mkdir(parents=True)
    manifest = {
        "schema_version": "shortslm.local-feature-manifest.v1",
        "platform": item.platform,
        "media_id": item.media_id,
        "canonical_url": item.url,
    }
    (output_dir / "local-run-manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )

    store = LocalFeatureStore(
        tmp_path / "Shorts-Language-Model" / ".shortslm" / "local_features.sqlite3"
    )
    try:
        assert store.seed_local_manifests(output_root) == 1
        assert store.states()[item.key] == "completed"
        assert store.seed_local_manifests(output_root) == 0

        # History remains after the output directory is later cleaned from F:.
        (output_dir / "local-run-manifest.json").unlink()
        assert store.states()[item.key] == "completed"
    finally:
        store.close()


def test_completed_ids_remain_excluded_after_source_inventory_changes(tmp_path):
    input_dir = tmp_path / "urls"
    input_dir.mkdir()
    insta_path = input_dir / "instagram_reels.txt"
    youtube_path = input_dir / "youtube_shorts.txt"
    insta_path.write_text(
        "https://www.instagram.com/reel/IG000001/\n"
        "https://www.instagram.com/reel/IG000002/\n",
        encoding="utf-8",
    )
    youtube_path.write_text("https://www.youtube.com/shorts/AbCdEf12345\n", encoding="utf-8")
    first_inventory, _ = load_url_inventory(input_dir)
    store = LocalFeatureStore(tmp_path / "project" / ".shortslm" / "local_features.sqlite3")
    try:
        claimed, _ = store.claim_batch(
            first_inventory, limit=2, lease_owner="first", retry_failed=False
        )
        for item in claimed:
            store.mark_local_completed(item, tmp_path / "outputs" / item.media_id)

        # Simulate deleting the old input text files and replacing them with
        # fresh discovery files that still contain one previously completed ID.
        insta_path.unlink()
        youtube_path.unlink()
        insta_path.write_text(
            "https://www.instagram.com/reel/IG000001/\n"
            "https://www.instagram.com/reel/IG000003/\n",
            encoding="utf-8",
        )
        youtube_path.write_text(
            "https://www.youtube.com/shorts/ZYXwvu98765\n",
            encoding="utf-8",
        )
        second_inventory, _ = load_url_inventory(input_dir)
        next_batch, stats = store.claim_batch(
            second_inventory, limit=10, lease_owner="second", retry_failed=False
        )

        assert {item.media_id for item in next_batch} == {"IG000003", "ZYXwvu98765"}
        assert stats["completed"] == 1
    finally:
        store.close()



def test_project_root_is_found_from_a_nested_working_directory(monkeypatch, tmp_path):
    project = tmp_path / "Shorts-Language-Model"
    nested = project / "scripts" / "local"
    (project / "src" / "shorts_intelligence").mkdir(parents=True)
    nested.mkdir(parents=True)
    (project / "pyproject.toml").write_text("[project]\nname='shorts-lm'\n", encoding="utf-8")
    monkeypatch.chdir(nested)

    assert _find_project_root() == project.resolve()



def test_rebuild_completed_selects_only_completed_ids_and_never_new_urls(tmp_path):
    store = LocalFeatureStore(tmp_path / "state.sqlite3")
    completed = URLItem("youtube", "AbCdEf12345", "https://www.youtube.com/shorts/AbCdEf12345")
    unseen = URLItem("youtube", "ZyXwVu98765", "https://www.youtube.com/shorts/ZyXwVu98765")
    try:
        claimed, _ = store.claim_batch(
            [completed], limit=1, lease_owner="first", retry_failed=False
        )
        assert claimed == [completed]
        store.mark_local_completed(completed, tmp_path / "out" / completed.media_id)

        rebuilt, stats = store.claim_batch(
            [completed, unseen],
            limit=10,
            lease_owner="rebuild",
            retry_failed=False,
            rebuild_completed=True,
        )
        assert rebuilt == [completed]
        assert stats["claimed"] == 1
        assert unseen.key not in store.states()
        assert store.states()[completed.key] == "queued"
    finally:
        store.close()


def test_failed_completed_rebuild_restores_previous_bundle_and_completion_state(tmp_path):
    runner = local_runner.LocalFeatureRunner.__new__(local_runner.LocalFeatureRunner)
    runner.local_only = True
    runner.output_dir = tmp_path / "features"
    runner._reprocess_backups = {}
    runner.store = LocalFeatureStore(tmp_path / "state.sqlite3")
    item = URLItem("instagram", "IG000001", "https://www.instagram.com/reel/IG000001/")
    output_dir = runner.output_dir / item.platform / item.media_id
    output_dir.mkdir(parents=True)
    (output_dir / "local-run-manifest.json").write_text(
        '{"schema_version":"shortslm.local-feature-manifest.v1"}',
        encoding="utf-8",
    )
    runner.store.queue(item)
    runner.store.mark_local_completed(item, output_dir)
    original = output_dir / "local-run-manifest.json"

    try:
        runner._backup_existing_output(item)
        assert not output_dir.exists()
        assert (output_dir.parent / ".IG000001.reprocess-backup").exists()

        output_dir.mkdir(parents=True)
        (output_dir / "partial.txt").write_text("incomplete", encoding="utf-8")
        runner.store.set_status(item, "failed", "simulated rebuild failure")
        runner._restore_existing_output(item)

        assert original.is_file()
        assert not (output_dir / "partial.txt").exists()
        assert runner.store.states()[item.key] == "completed"
    finally:
        runner.close()
