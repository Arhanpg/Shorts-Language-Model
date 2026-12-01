from __future__ import annotations

import sys
from types import ModuleType

from shorts_intelligence.discovery.downloader import _download_with_ytdlp
from shorts_intelligence.discovery.models import DiscoveredCandidate


def test_downloader_prefers_node_runtime_when_node_is_available(monkeypatch, tmp_path):
    candidate = DiscoveredCandidate(
        platform="youtube",
        source_id="NodeRuntime01",
        canonical_url="https://www.youtube.com/shorts/NodeRuntime01",
        short_format_status="confirmed",
    )
    captured = {}
    node_path = r"C:\Program Files\nodejs\node.exe"
    monkeypatch.setattr(
        "shorts_intelligence.discovery.downloader.shutil.which",
        lambda name: node_path if name == "node" else None,
    )

    class FakeYoutubeDL:
        def __init__(self, options):
            captured["options"] = options

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return None

        def extract_info(self, url, download=True):
            assert url == str(candidate.canonical_url)
            assert download is True
            media_path = tmp_path / f"{candidate.source_id}.mp4"
            media_path.write_bytes(b"fake-mp4")
            return {
                "id": candidate.source_id,
                "title": "A surprising short",
                "description": "Watch until the end #Shorts #Comedy",
                "uploader": "ExampleCreator",
                "view_count": 123456,
                "like_count": 4321,
                "comment_count": 123,
                "duration": 27.5,
                "upload_date": "20261130",
                "tags": ["comedy", "shorts"],
                "extractor_key": "Youtube",
                "requested_downloads": [{"filepath": str(media_path)}],
            }

        def prepare_filename(self, info):
            return str(tmp_path / f"{info['id']}.mp4")

    module = ModuleType("yt_dlp")
    module.YoutubeDL = FakeYoutubeDL
    monkeypatch.setitem(sys.modules, "yt_dlp", module)

    result = _download_with_ytdlp(candidate, tmp_path)

    assert result.is_file()
    assert captured["options"]["js_runtimes"] == {
        "node": {"path": node_path}
    }
    assert candidate.title == "A surprising short"
    assert candidate.creator == "ExampleCreator"
    assert candidate.view_count == 123456
    assert candidate.duration_seconds == 27.5
    assert "shorts" in candidate.hashtags
    assert candidate.metadata["platform_metadata"]["like_count"] == 4321
    assert candidate.metadata["acquisition"]["extractor"] == "yt-dlp"


def test_instagram_access_and_transport_failures_are_classified_for_fast_stop():
    from shorts_intelligence.discovery.downloader import _is_access_or_transport_failure

    assert _is_access_or_transport_failure(RuntimeError("401 Unauthorized"))
    assert _is_access_or_transport_failure(RuntimeError("Connection timed out"))
    assert _is_access_or_transport_failure(RuntimeError("HTTP 429 rate limit"))
    assert _is_access_or_transport_failure(RuntimeError("challenge_required"))
    assert _is_access_or_transport_failure(RuntimeError("Sign in to confirm you are not a bot"))
    # A generic Instaloader anonymous login wall should still permit the
    # project's yt-dlp and gallery-dl fallback attempts.
    assert not _is_access_or_transport_failure(RuntimeError("Login required"))
    assert not _is_access_or_transport_failure(RuntimeError("unsupported media format"))
