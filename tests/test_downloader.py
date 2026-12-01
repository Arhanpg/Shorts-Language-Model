from __future__ import annotations

import sys
from types import ModuleType

import pytest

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


def test_rate_limit_classifier_and_error_type_are_specific():
    from shorts_intelligence.discovery.downloader import (
        RateLimitError,
        _is_rate_limit_failure,
    )

    assert issubclass(RateLimitError, RuntimeError)
    assert _is_rate_limit_failure(RuntimeError("HTTP Error 429: Too Many Requests"))
    assert _is_rate_limit_failure(RuntimeError("rate limit exceeded"))
    assert not _is_rate_limit_failure(RuntimeError("HTTP Error 403: Forbidden"))
    assert not _is_rate_limit_failure(RuntimeError("unsupported media format"))


def test_youtube_429_is_promoted_to_platform_rate_limit(monkeypatch, tmp_path):
    from shorts_intelligence.discovery import downloader

    candidate = DiscoveredCandidate(
        platform="youtube",
        source_id="RateLimit01",
        canonical_url="https://www.youtube.com/shorts/RateLimit01",
        short_format_status="confirmed",
    )

    def fake_ytdlp(_candidate, _output_dir):
        raise downloader.DownloadError(
            "yt-dlp failed: HTTP Error 429: Too Many Requests"
        )

    monkeypatch.setattr(downloader, "_download_with_ytdlp", fake_ytdlp)

    with pytest.raises(downloader.RateLimitError):
        downloader.download_candidate(candidate, tmp_path)


def test_instagram_429_becomes_rate_limit_without_extractor_fallback(monkeypatch, tmp_path):
    from shorts_intelligence.discovery import downloader

    candidate = DiscoveredCandidate(
        platform="instagram",
        source_id="Instagram429",
        canonical_url="https://www.instagram.com/reel/Instagram429/",
        short_format_status="confirmed",
    )

    class FakeLoader:
        def __init__(self, **_kwargs):
            self.context = object()

    class FakePost:
        @staticmethod
        def from_shortcode(_context, _shortcode):
            raise RuntimeError("HTTP Error 429: Too Many Requests")

    fake_instaloader = ModuleType("instaloader")
    fake_instaloader.Instaloader = FakeLoader
    fake_instaloader.Post = FakePost
    monkeypatch.setitem(sys.modules, "instaloader", fake_instaloader)

    def fallback_must_not_run(*_args, **_kwargs):
        pytest.fail("A rate-limited Instagram request must not trigger extractor fallbacks")

    monkeypatch.setattr(downloader, "_download_with_ytdlp", fallback_must_not_run)
    monkeypatch.setattr(downloader, "_download_gallery_dl", fallback_must_not_run)

    with pytest.raises(downloader.RateLimitError):
        downloader.download_candidate(candidate, tmp_path)
