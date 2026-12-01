"""Local MP4 acquisition adapters for discovered candidates."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from shorts_intelligence.discovery.models import DiscoveredCandidate


class DownloadError(RuntimeError):
    """A source-specific downloader could not produce a local MP4."""


class RateLimitError(DownloadError):
    """A source has rate-limited the request; pause that platform instead of retrying."""


def _is_rate_limit_failure(error: BaseException) -> bool:
    """Recognize explicit HTTP 429/rate-limit responses without broad substring guesses."""
    message = str(error).casefold()
    markers = (
        "http error 429",
        "http 429",
        "429 too many requests",
        "too many requests",
        "rate limit",
        "ratelimit",
    )
    return any(marker in message for marker in markers)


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


def _download_with_ytdlp(candidate: DiscoveredCandidate, output_dir: Path) -> Path:
    try:
        from yt_dlp import YoutubeDL
    except ImportError as exc:
        raise DownloadError('Install yt-dlp with: pip install -e ".[discovery]"') from exc

    options: dict[str, Any] = {
        "quiet": False,
        "noplaylist": True,
        "format": "bv*+ba/b",
        "merge_output_format": "mp4",
        "outtmpl": str(output_dir / "%(id)s.%(ext)s"),
        "retries": 2,
        "fragment_retries": 2,
        "socket_timeout": 30,
        "postprocessors": [{"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"}],
    }
    # Prefer Node when available. Deno remains yt-dlp's default on machines
    # without Node, while this avoids the observed Deno challenge-runtime error.
    node_runtime = shutil.which("node")
    if node_runtime:
        options["js_runtimes"] = {"node": {"path": node_runtime}}

    try:
        with YoutubeDL(options) as ydl:
            info = ydl.extract_info(str(candidate.canonical_url), download=True)
            if not isinstance(info, dict):
                raise DownloadError("yt-dlp returned no video information.")
            requested = info.get("requested_downloads") or []
            candidate_paths = [
                Path(item["filepath"]) for item in requested
                if isinstance(item, dict) and item.get("filepath")
            ]
            candidate_paths += [
                Path(ydl.prepare_filename(info)),
                output_dir / f"{candidate.source_id}.mp4",
            ]
    except DownloadError:
        raise
    except Exception as exc:
        raise DownloadError(f"yt-dlp failed for {candidate.canonical_url}: {exc}") from exc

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
            loader.download_post(post, target=candidate.source_id)
        except DownloadError:
            raise
        except Exception as exc:
            if _is_rate_limit_failure(exc):
                raise RateLimitError(
                    f"Instagram rate limit reached for {candidate.canonical_url}: {exc}"
                ) from exc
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
        try:
            media_path = _download_with_ytdlp(candidate, output_dir)
        except DownloadError as exc:
            if _is_rate_limit_failure(exc):
                raise RateLimitError(
                    f"YouTube rate limit reached; pause this platform before retrying: {exc}"
                ) from exc
            raise
    else:
        try:
            media_path = _download_instagram(
                candidate,
                output_dir,
                session_username=instagram_session_username,
                session_file=instagram_session_file,
            )
        except RateLimitError:
            raise
        except DownloadError as instaloader_error:
            if _is_rate_limit_failure(instaloader_error):
                raise RateLimitError(
                    f"Instagram rate limit reached; no extractor fallback attempted: {instaloader_error}"
                ) from instaloader_error
            # Do not cascade more extractors after access denials or network outages.
            if _is_access_or_transport_failure(instaloader_error):
                raise DownloadError(
                    f"Instagram access/transport failure; stopped fallback attempts: {instaloader_error}"
                ) from instaloader_error
            try:
                media_path = _download_with_ytdlp(candidate, output_dir)
            except DownloadError as ytdlp_error:
                if _is_rate_limit_failure(ytdlp_error):
                    raise RateLimitError(
                        f"Instagram rate limit reached; no further extractor fallback attempted: {ytdlp_error}"
                    ) from ytdlp_error
                if _is_access_or_transport_failure(ytdlp_error):
                    raise DownloadError(
                        f"Instagram access/transport failure; stopped fallback attempts: {ytdlp_error}"
                    ) from ytdlp_error
                try:
                    media_path = _download_gallery_dl(candidate, output_dir)
                except (DownloadError, subprocess.TimeoutExpired) as gallery_error:
                    if _is_rate_limit_failure(gallery_error):
                        raise RateLimitError(
                            "Instagram rate limit reached in gallery-dl; pause this platform: "
                            f"{gallery_error}"
                        ) from gallery_error
                    raise DownloadError(
                        "Instagram download attempts failed: "
                        f"Instaloader ({instaloader_error}); yt-dlp ({ytdlp_error}); "
                        f"gallery-dl ({gallery_error})."
                    ) from gallery_error
    if not media_path.exists() or media_path.stat().st_size == 0:
        raise DownloadError("Downloaded media file is empty or missing.")
    _write_metadata(candidate, media_path)
    return media_path
