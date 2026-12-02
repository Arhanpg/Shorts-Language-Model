from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace

from shorts_intelligence.discovery.downloader import (
    DownloadDeferredError,
    DownloadError,
    _configure_ytdlp_js_runtime,
    _download_instagram,
    _download_with_ytdlp,
    _safe_attribute,
)
from shorts_intelligence.discovery.models import DiscoveredCandidate


def test_downloader_prefers_deno_and_removes_artificial_youtube_sleep(monkeypatch, tmp_path):
    candidate = DiscoveredCandidate(
        platform="youtube",
        source_id="NodeRuntime01",
        canonical_url="https://www.youtube.com/shorts/NodeRuntime01",
        short_format_status="confirmed",
    )
    captured = {}
    deno_path = r"C:\Users\arhan\.deno\bin\deno.exe"
    monkeypatch.setattr(
        "shorts_intelligence.discovery.downloader.shutil.which",
        lambda name: deno_path if name == "deno" else None,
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
        "deno": {"path": deno_path}
    }
    assert captured["options"]["sleep_requests"] == 0.5
    assert "sleep_interval" not in captured["options"]
    assert "max_sleep_interval" not in captured["options"]
    assert captured["options"]["format"] == "bv*[height<=1080]+ba/b[height<=1080]/b"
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


def test_instaloader_preserves_native_caption_metric_and_extractor_metadata(
    monkeypatch, tmp_path
):
    candidate = DiscoveredCandidate(
        platform="instagram",
        source_id="ABCde12345",
        canonical_url="https://www.instagram.com/reel/ABCde12345/",
        short_format_status="confirmed",
    )
    captured = {}

    class FakeInstaloader:
        def __init__(self, **kwargs):
            captured["dirname_pattern"] = kwargs["dirname_pattern"]
            self.context = object()

        def load_session_from_file(self, *_args, **_kwargs):
            raise AssertionError("No Instagram session was configured in this test.")

        def download_post(self, post, target):
            directory = Path(captured["dirname_pattern"].replace("{target}", target))
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "clip.mp4").write_bytes(b"instagram-mp4")

    post = SimpleNamespace(
        is_video=True,
        caption="The reveal is at the end #comedy #reels",
        owner_username="ExampleCreator",
        video_view_count=98765,
        video_play_count=87654,
        likes=4321,
        comments=123,
        accessibility_caption="A person demonstrates a product",
        title="A short example",
        video_duration=18.2,
        date_utc=datetime(2026, 11, 30, tzinfo=UTC),
    )
    module = ModuleType("instaloader")
    module.Instaloader = FakeInstaloader
    module.Post = SimpleNamespace(
        from_shortcode=lambda _context, _shortcode: post
    )
    monkeypatch.setitem(sys.modules, "instaloader", module)

    result = _download_instagram(
        candidate,
        tmp_path,
        session_username=None,
        session_file=None,
    )

    assert result.is_file()
    assert candidate.description == post.caption
    assert candidate.creator == "ExampleCreator"
    assert candidate.view_count == 98765
    assert candidate.play_count == 87654
    assert candidate.metric_source == "instaloader:video_view_count+video_play_count"
    assert candidate.title == "A short example"
    assert candidate.hashtags == ["comedy", "reels"]
    assert candidate.metadata["acquisition"]["extractor"] == "instaloader"
    assert candidate.metadata["platform_metadata"]["metric_kind"] == "views_and_plays"
    assert candidate.metadata["platform_metadata"]["views_exact_as_reported"] == 98765
    assert candidate.metadata["platform_metadata"]["plays_exact_as_reported"] == 87654
    assert candidate.metadata["platform_metadata"]["like_count"] == 4321
    assert candidate.metadata["platform_metadata"]["comment_count"] == 123
    assert candidate.metadata["platform_metadata"]["accessibility_caption"] == (
        "A person demonstrates a product"
    )


def test_unavailable_optional_instagram_metadata_is_recorded_not_fatal():
    candidate = DiscoveredCandidate(
        platform="instagram",
        source_id="ABCde12345",
        canonical_url="https://www.instagram.com/reel/ABCde12345/",
        short_format_status="confirmed",
    )

    class PartialPost:
        @property
        def likes(self):
            raise RuntimeError("likes unavailable in this response")

    assert _safe_attribute(PartialPost(), "likes", candidate=candidate) is None
    assert candidate.metadata["metadata_warnings"] == [
        "Optional Instaloader field likes unavailable: RuntimeError."
    ]



def test_youtube_bot_check_fails_fast_with_actionable_message(monkeypatch, tmp_path):
    from shorts_intelligence.discovery import downloader as downloader_module

    downloader_module._YOUTUBE_ACCESS_BLOCKED.clear()
    candidate = DiscoveredCandidate(
        platform="youtube",
        source_id="AbCdEf12345",
        canonical_url="https://www.youtube.com/shorts/AbCdEf12345",
        short_format_status="confirmed",
    )

    class FakeYoutubeDL:
        def __init__(self, _options):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def extract_info(self, _url, download=True):
            raise RuntimeError("HTTP Error 429: Too Many Requests; Sign in to confirm you're not a bot")

    module = ModuleType("yt_dlp")
    module.YoutubeDL = FakeYoutubeDL
    monkeypatch.setitem(sys.modules, "yt_dlp", module)

    try:
        _download_with_ytdlp(candidate, tmp_path)
    except DownloadError as exc:
        assert isinstance(exc, DownloadDeferredError)
        message = str(exc)
        assert "refused this anonymous request" in message
        assert "paused further YouTube requests" in message
        assert "PO-token" in message
    else:
        raise AssertionError("YouTube bot-check failures must be surfaced as DownloadError.")

    assert downloader_module._YOUTUBE_ACCESS_BLOCKED.is_set()

    class MustNotStartAnotherYoutubeDL:
        def __init__(self, _options):
            raise AssertionError("The run-level YouTube circuit breaker should stop new sessions.")

    module.YoutubeDL = MustNotStartAnotherYoutubeDL
    second_candidate = DiscoveredCandidate(
        platform="youtube",
        source_id="ZyXwVu98765",
        canonical_url="https://www.youtube.com/shorts/ZyXwVu98765",
        short_format_status="confirmed",
    )
    try:
        _download_with_ytdlp(second_candidate, tmp_path)
    except DownloadError as exc:
        assert isinstance(exc, DownloadDeferredError)
        assert "paused for this run" in str(exc)
    else:
        raise AssertionError("The run-level YouTube circuit breaker should reject later URLs.")
    downloader_module._YOUTUBE_ACCESS_BLOCKED.clear()



def test_ytdlp_does_not_force_node_when_deno_is_missing(monkeypatch):
    node_path = r"C:\Program Files\nodejs\node.exe"
    monkeypatch.setattr(
        "shorts_intelligence.discovery.downloader.shutil.which",
        lambda name: node_path if name == "node" else None,
    )
    options = {}

    _configure_ytdlp_js_runtime(options)

    assert "js_runtimes" not in options
