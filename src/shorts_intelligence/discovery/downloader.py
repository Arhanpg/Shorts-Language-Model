"""Local MP4 acquisition adapters for discovered candidates."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import threading
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from shorts_intelligence.discovery.models import DiscoveredCandidate


class DownloadError(RuntimeError):
    """A source-specific downloader could not produce a local MP4."""


class DownloadDeferredError(DownloadError):
    """A URL was deferred because its source is temporarily rate-limited or blocked."""


# Keep YouTube extractor sessions serialized across download-worker threads. Other
# platform downloads remain concurrent; yt-dlp also applies bounded request pacing.
_YOUTUBE_DOWNLOAD_LOCK = threading.Lock()
_YOUTUBE_ACCESS_BLOCKED = threading.Event()


def _is_youtube_guest_block(error: BaseException) -> bool:
    message = str(error).casefold()
    return any(
        marker in message
        for marker in (
            "429", "too many requests", "rate limit",
            "sign in to confirm", "not a bot", "bot check",
        )
    )


def _is_access_or_transport_failure(error: BaseException) -> bool:
    """Identify hard blocks where trying more extractors would only amplify requests.

    A plain anonymous Instaloader "login required" response is deliberately
    NOT a hard stop: public Reels can sometimes still resolve through the
    repository's yt-dlp or gallery-dl fallback. Explicit challenges,
    checkpoints, rate limits, HTTP denials, and transport failures stop fallback.
    """
    message = str(error).casefold()
    markers = (
        "401 unauthorized", "403 forbidden", "http error 401", "http error 403",
        "429", "rate limit", "too many requests", "checkpoint",
        "challenge_required", "challenge required", "challenge page",
        "sign in to confirm", "not a bot", "temporarily blocked",
        "timed out", "timeout", "connection reset", "connection refused",
    )
    return any(marker in message for marker in markers)


def _safe_nonnegative_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if number >= 0 else None


def _safe_attribute(
    obj: Any,
    name: str,
    *,
    candidate: DiscoveredCandidate | None = None,
) -> Any:
    """Read optional source metadata without turning a missing field into a download failure."""
    try:
        return getattr(obj, name, None)
    except Exception as exc:
        if candidate is not None:
            warnings = candidate.metadata.setdefault("metadata_warnings", [])
            if isinstance(warnings, list):
                warnings.append(
                    f"Optional Instaloader field {name} unavailable: {type(exc).__name__}."
                )
        return None


def _hashtags_from_text(text: str | None) -> list[str]:
    if not text:
        return []
    return list(dict.fromkeys(
        match.group(1).casefold()
        for match in re.finditer(r"(?<![\w#])#([\w]+)", text, flags=re.UNICODE)
    ))


def _capture_youtube_metadata(
    candidate: DiscoveredCandidate,
    info: dict[str, Any],
) -> None:
    """Keep platform-native public metadata; never relabel counts as engagement truth."""
    candidate.title = str(info.get("title") or candidate.title or "") or None
    candidate.description = str(info.get("description") or candidate.description or "") or None
    candidate.creator = str(
        info.get("uploader") or info.get("channel") or info.get("creator") or candidate.creator or ""
    ) or None
    views = _safe_nonnegative_int(info.get("view_count"))
    if views is not None:
        candidate.view_count = views
        candidate.metric_source = "yt-dlp:view_count"
    duration = info.get("duration")
    try:
        if duration is not None and float(duration) > 0:
            candidate.duration_seconds = float(duration)
    except (TypeError, ValueError):
        pass
    upload_date = str(info.get("upload_date") or "")
    if re.fullmatch(r"\d{8}", upload_date):
        candidate.upload_date = upload_date
    tags = info.get("tags") or []
    candidate.hashtags = list(dict.fromkeys([
        *candidate.hashtags,
        *[str(tag).lstrip("#").casefold() for tag in tags if str(tag).strip()],
        *_hashtags_from_text(candidate.description),
    ]))
    candidate.metadata.update({
        "acquisition": {
            "extractor": "yt-dlp",
            "extractor_key": info.get("extractor_key") or info.get("extractor"),
            "source_webpage_url": info.get("webpage_url") or str(candidate.canonical_url),
            "observed_at": datetime.now(UTC).isoformat(),
        },
        "platform_metadata": {
            "metric_name": "view_count",
            "metric_kind": "views",
            "metric_value_exact_as_reported": views,
            "view_count_exact_as_reported": views,
            "like_count": _safe_nonnegative_int(info.get("like_count")),
            "comment_count": _safe_nonnegative_int(info.get("comment_count")),
            "age_limit": _safe_nonnegative_int(info.get("age_limit")),
            "language": info.get("language"),
            "categories": info.get("categories") or [],
            "tags": [str(tag) for tag in tags if str(tag).strip()],
        },
    })


def _write_metadata(candidate: DiscoveredCandidate, path: Path) -> None:
    """Write a small source/download sidecar beside the MP4."""
    metadata_path = path.with_suffix(".metadata.json")
    payload = {
        "candidate": candidate.model_dump(mode="json"),
        "downloaded_at": datetime.now(UTC).isoformat(),
    }
    temporary = metadata_path.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False, default=str),
        encoding="utf-8",
    )
    temporary.replace(metadata_path)


def _configure_ytdlp_js_runtime(options: dict[str, Any]) -> None:
    """Use the recommended Deno runtime when installed; never force an unknown Node."""
    deno_runtime = shutil.which("deno")
    if deno_runtime:
        options["js_runtimes"] = {"deno": {"path": deno_runtime}}


def _download_with_ytdlp(candidate: DiscoveredCandidate, output_dir: Path) -> Path:
    try:
        from yt_dlp import YoutubeDL
    except ImportError as exc:
        raise DownloadError('Install yt-dlp with: pip install -e ".[discovery]"') from exc

    options: dict[str, Any] = {
        "quiet": False,
        "noplaylist": True,
        # Short-form analysis does not need 4K source files. A 1080p ceiling
        # materially reduces transfer and remux time without downscaling the
        # downloaded source before feature extraction.
        "format": "bv*[height<=1080]+ba/b[height<=1080]/b",
        "merge_output_format": "mp4",
        "outtmpl": str(output_dir / "%(id)s.%(ext)s"),
        "retries": 2,
        "fragment_retries": 2,
        "socket_timeout": 30,
        "postprocessors": [{"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"}],
    }
    if candidate.platform == "youtube":
        # Keep a small gap between extractor API requests, but do not add the
        # previous random 5-10 second delay before every media download.
        options["sleep_requests"] = 0.5

    # Deno is yt-dlp's recommended EJS runtime and is enabled by default.
    _configure_ytdlp_js_runtime(options)

    try:
        download_guard = (
            _YOUTUBE_DOWNLOAD_LOCK
            if candidate.platform == "youtube"
            else nullcontext()
        )
        with download_guard:
            if candidate.platform == "youtube" and _YOUTUBE_ACCESS_BLOCKED.is_set():
                raise DownloadDeferredError(
                    "YouTube downloads are paused for this run after an earlier 429 "
                    "or bot-verification response. Instagram downloads can continue. "
                    "This URL is deferred for the next run after a cooldown."
                )
            try:
                with YoutubeDL(options) as ydl:
                    info = ydl.extract_info(str(candidate.canonical_url), download=True)
                    if not isinstance(info, dict):
                        raise DownloadError("yt-dlp returned no video information.")
                    _capture_youtube_metadata(candidate, info)
                    requested = info.get("requested_downloads") or []
                    candidate_paths = [
                        Path(item["filepath"]) for item in requested
                        if isinstance(item, dict) and item.get("filepath")
                    ]
                    candidate_paths += [
                        Path(ydl.prepare_filename(info)),
                        output_dir / f"{candidate.source_id}.mp4",
                    ]
            except Exception as exc:
                if candidate.platform == "youtube" and _is_youtube_guest_block(exc):
                    _YOUTUBE_ACCESS_BLOCKED.set()
                raise
    except DownloadError:
        raise
    except Exception as exc:
        detail = str(exc)
        if candidate.platform == "youtube" and _is_youtube_guest_block(exc):
            raise DownloadDeferredError(
                "YouTube refused this anonymous request (rate limit or bot verification). "
                "The runner paused further YouTube requests for this batch and deferred "
                "this URL. A fresh run after a cooldown can retry it; an optional yt-dlp "
                "PO-token provider may help but cannot guarantee access from a blocked IP. "
                f"Original error: {detail}"
            ) from exc
        raise DownloadError(f"yt-dlp failed for {candidate.canonical_url}: {detail}") from exc

    for path in candidate_paths:
        if path.exists() and path.suffix.lower() == ".mp4" and path.stat().st_size > 0:
            return path
        remuxed = path.with_suffix(".mp4")
        if remuxed.exists() and remuxed.stat().st_size > 0:
            return remuxed
    matches = sorted(output_dir.glob(f"{candidate.source_id}*.mp4"))
    if matches:
        return matches[0]
    raise DownloadError("yt-dlp finished but no MP4 file was found; check FFmpeg installation.")


def _download_instagram(
    candidate: DiscoveredCandidate,
    output_dir: Path,
    *,
    session_username: str | None,
    session_file: str | None,
) -> Path:
    try:
        import instaloader
    except ImportError as exc:
        raise DownloadError('Install Instaloader with: pip install -e ".[discovery]"') from exc

    # Isolate each post's download directory so the resulting video is unambiguous.
    with tempfile.TemporaryDirectory(prefix="shortslm_instagram_") as temp_dir:
        temp_root = Path(temp_dir)
        loader = instaloader.Instaloader(
            quiet=False,
            dirname_pattern=str(temp_root / "{target}"),
            filename_pattern="{shortcode}",
            download_pictures=False,
            download_videos=True,
            download_video_thumbnails=False,
            download_comments=False,
            save_metadata=False,
            post_metadata_txt_pattern="",
        )
        if session_username:
            loader.load_session_from_file(session_username, filename=session_file)
        try:
            post = instaloader.Post.from_shortcode(loader.context, candidate.source_id)
            if not post.is_video:
                raise DownloadError("Instagram item is not a video Reel.")
            caption = str(_safe_attribute(post, "caption", candidate=candidate) or "")
            accessibility_caption = str(
                _safe_attribute(post, "accessibility_caption", candidate=candidate) or ""
            )
            title = str(_safe_attribute(post, "title", candidate=candidate) or "")
            owner = _safe_attribute(post, "owner_username", candidate=candidate)
            if caption:
                candidate.description = caption
            if title:
                candidate.title = title
            if owner:
                candidate.creator = str(owner)
            like_count = _safe_nonnegative_int(
                _safe_attribute(post, "likes", candidate=candidate)
            )
            comment_count = _safe_nonnegative_int(
                _safe_attribute(post, "comments", candidate=candidate)
            )
            view_count = _safe_nonnegative_int(
                _safe_attribute(post, "video_view_count", candidate=candidate)
            )
            play_count = _safe_nonnegative_int(
                _safe_attribute(post, "video_play_count", candidate=candidate)
            )
            if view_count is not None:
                candidate.view_count = view_count
            if play_count is not None:
                candidate.play_count = play_count
            if view_count is not None and play_count is not None:
                candidate.metric_source = "instaloader:video_view_count+video_play_count"
            elif view_count is not None:
                candidate.metric_source = "instaloader:video_view_count"
            elif play_count is not None:
                candidate.metric_source = "instaloader:video_play_count"
            duration = _safe_attribute(post, "video_duration", candidate=candidate)
            try:
                if duration is not None and float(duration) > 0:
                    candidate.duration_seconds = float(duration)
            except (TypeError, ValueError):
                pass
            date_utc = _safe_attribute(post, "date_utc", candidate=candidate)
            if date_utc is not None and hasattr(date_utc, "strftime"):
                candidate.upload_date = date_utc.strftime("%Y%m%d")
            candidate.hashtags = list(dict.fromkeys([
                *candidate.hashtags, *_hashtags_from_text(caption)
            ]))
            candidate.metadata.update({
                "acquisition": {
                    "extractor": "instaloader",
                    "observed_at": datetime.now(UTC).isoformat(),
                },
                "platform_metadata": {
                    "metric_names": {
                        "views": "video_view_count",
                        "plays": "video_play_count",
                    },
                    "metric_kind": (
                        "views_and_plays"
                        if view_count is not None and play_count is not None
                        else "views"
                        if view_count is not None
                        else "plays"
                        if play_count is not None
                        else "unavailable"
                    ),
                    "views_exact_as_reported": view_count,
                    "plays_exact_as_reported": play_count,
                    "view_count_exact_as_reported": view_count,
                    "play_count_exact_as_reported": play_count,
                    "like_count": like_count,
                    "comment_count": comment_count,
                    "accessibility_caption": accessibility_caption or None,
                },
            })
            loader.download_post(post, target=candidate.source_id)
        except DownloadError:
            raise
        except Exception as exc:
            raise DownloadError(f"Instaloader failed for {candidate.canonical_url}: {exc}") from exc

        videos = [p for p in temp_root.rglob("*") if p.is_file() and p.suffix.lower() == ".mp4"]
        if not videos:
            raise DownloadError(
                "Instaloader completed but did not produce an MP4. "
                "The item may be unavailable, restricted or unsupported."
            )
        source = max(videos, key=lambda p: p.stat().st_size)
        target = output_dir / f"instagram_{candidate.source_id}.mp4"
        shutil.copy2(source, target)
        candidate.metadata.setdefault("acquisition", {}).update({
            "extractor": "instaloader",
            "observed_at": datetime.now(UTC).isoformat(),
        })
        return target


def _download_gallery_dl(candidate: DiscoveredCandidate, output_dir: Path) -> Path:
    """Secondary Instagram extractor using gallery-dl when Instaloader cannot resolve a Reel."""
    executable = shutil.which("gallery-dl")
    if executable is None:
        raise DownloadError("gallery-dl is not installed; install the instagram-fallback extra.")
    with tempfile.TemporaryDirectory(prefix="shortslm_gallerydl_") as temp_dir:
        result = subprocess.run(
            [executable, "-D", temp_dir, str(candidate.canonical_url)],
            check=False,
            capture_output=True,
            text=True,
            timeout=180,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "gallery-dl failed").strip()[-500:]
            raise DownloadError(detail)
        videos = [p for p in Path(temp_dir).rglob("*") if p.is_file() and p.suffix.lower() == ".mp4"]
        if not videos:
            raise DownloadError("gallery-dl completed but returned no MP4 file.")
        source = max(videos, key=lambda p: p.stat().st_size)
        target = output_dir / f"instagram_{candidate.source_id}.mp4"
        shutil.copy2(source, target)
        candidate.metadata.setdefault("acquisition", {}).update({
            "extractor": "gallery-dl",
            "observed_at": datetime.now(UTC).isoformat(),
        })
        return target


def download_candidate(
    candidate: DiscoveredCandidate,
    output_dir: Path,
    *,
    instagram_session_username: str | None = None,
    instagram_session_file: str | None = None,
) -> Path:
    """Download a discovered video with the configured public-media extractor."""
    output_dir = output_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    if candidate.platform == "youtube":
        media_path = _download_with_ytdlp(candidate, output_dir)
    else:
        try:
            media_path = _download_instagram(
                candidate,
                output_dir,
                session_username=instagram_session_username,
                session_file=instagram_session_file,
            )
        except DownloadError as instaloader_error:
            # Do not cascade more extractors after access denials or network outages.
            if _is_access_or_transport_failure(instaloader_error):
                raise DownloadError(
                    f"Instagram access/transport failure; stopped fallback attempts: {instaloader_error}"
                ) from instaloader_error
            try:
                media_path = _download_with_ytdlp(candidate, output_dir)
            except DownloadError as ytdlp_error:
                if _is_access_or_transport_failure(ytdlp_error):
                    raise DownloadError(
                        f"Instagram access/transport failure; stopped fallback attempts: {ytdlp_error}"
                    ) from ytdlp_error
                try:
                    media_path = _download_gallery_dl(candidate, output_dir)
                except (DownloadError, subprocess.TimeoutExpired) as gallery_error:
                    raise DownloadError(
                        "Instagram download attempts failed: "
                        f"Instaloader ({instaloader_error}); yt-dlp ({ytdlp_error}); "
                        f"gallery-dl ({gallery_error})."
                    ) from gallery_error
    if not media_path.exists() or media_path.stat().st_size == 0:
        raise DownloadError("Downloaded media file is empty or missing.")
    _write_metadata(candidate, media_path)
    return media_path
