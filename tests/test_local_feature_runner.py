from __future__ import annotations

import json
import sys
from types import ModuleType, SimpleNamespace

from typer.main import get_command

from shorts_intelligence.cli import app
from shorts_intelligence.fe_v4.local_runner import (
    GitHubFeaturePublisher,
    LocalFeatureStore,
    URLItem,
    build_upload_files,
    canonicalize_url,
    detect_local_devices,
    load_url_inventory,
    _resolve_github_token,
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

    destination_command = features_command.commands["check-destination"]
    destination_options = {
        option
        for parameter in destination_command.params
        for option in getattr(parameter, "opts", [])
    }
    assert "--github-token" in destination_options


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
