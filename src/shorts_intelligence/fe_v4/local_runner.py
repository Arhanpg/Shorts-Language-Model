"""Windows-friendly local-first feature extraction with durable resume and optional publishing."""

from __future__ import annotations

import base64
import getpass
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import uuid
from collections import defaultdict, deque
from collections.abc import Iterable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Semaphore, Thread
from typing import Any, Literal
from urllib.parse import parse_qs, quote, urlparse

import requests
import typer
from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table

from shorts_intelligence.discovery.downloader import (
    DownloadDeferredError,
    DownloadError,
    download_candidate,
)
from shorts_intelligence.discovery.models import DiscoveredCandidate
from shorts_intelligence.fe_v4.ledger import StageLedger
from shorts_intelligence.fe_v4.parallel import iter_parallel_results
from shorts_intelligence.fe_v4.pipeline import extract_v4
from shorts_intelligence.fe_v4.training_export import build_training_views
from shorts_intelligence.telemetry.asr import (
    _load_nvidia_cuda_library,
    register_nvidia_cuda_dll_directories,
    shutdown_persistent_asr_worker,
)

features_app = typer.Typer(
    name="features",
    help="Extract local Shorts/Reels features; save on this computer or publish when explicitly enabled.",
    no_args_is_help=True,
)
console = Console()
# Load only the project-root/current-directory .env; existing process variables win.
# The file is ignored by Git and must never be committed.
load_dotenv(dotenv_path=Path.cwd() / ".env", override=False)
_DEFAULT_DESTINATION_REPO = "Arhanpg/ShortsLM-Personal-Features"
_DEFAULT_DESTINATION_PREFIX = "personal_pilot/features_v4_1_4"
_FEATURE_SUFFIX = ".fe-v4.json"
_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_IG_ID_RE = re.compile(r"^[A-Za-z0-9_-]{5,32}$")
_DOWNLOAD_DONE = object()


@dataclass(frozen=True, slots=True)
class URLItem:
    platform: Literal["youtube", "instagram"]
    media_id: str
    url: str

    @property
    def key(self) -> tuple[str, str]:
        return self.platform, self.media_id


def canonicalize_url(platform: str, raw_url: str) -> URLItem | None:
    """Normalize YouTube and Instagram links to stable platform-specific IDs."""
    raw_url = raw_url.strip().strip("<>")
    if not raw_url:
        return None
    if not re.match(r"^https?://", raw_url, flags=re.IGNORECASE):
        raw_url = "https://" + raw_url.lstrip("/")
    parsed = urlparse(raw_url)
    host = (parsed.hostname or "").casefold()
    parts = [part for part in parsed.path.split("/") if part]

    if platform == "youtube":
        if host not in {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "www.youtu.be"}:
            return None
        media_id: str | None = None
        if host.endswith("youtu.be") and parts:
            media_id = parts[0]
        elif parts and parts[0].casefold() in {"shorts", "embed", "live", "v"}:
            media_id = parts[1] if len(parts) > 1 else None
        elif parts and parts[0].casefold() == "watch":
            media_id = parse_qs(parsed.query).get("v", [None])[0]
        if not media_id or not _YT_ID_RE.fullmatch(media_id):
            return None
        return URLItem("youtube", media_id, f"https://www.youtube.com/shorts/{media_id}")

    if platform == "instagram":
        if host not in {"instagram.com", "www.instagram.com", "m.instagram.com"}:
            return None
        if len(parts) < 2 or parts[0].casefold() not in {"reel", "reels", "p"}:
            return None
        media_id = parts[1]
        if not _IG_ID_RE.fullmatch(media_id):
            return None
        return URLItem("instagram", media_id, f"https://www.instagram.com/reel/{media_id}/")
    return None


def _find_source_file(input_dir: Path, stem: str) -> Path:
    allowed = {stem.casefold(), f"{stem}.txt".casefold()}
    matches = [
        path for path in input_dir.iterdir()
        if path.is_file() and path.name.casefold() in allowed
    ]
    if not matches:
        raise FileNotFoundError(
            f"Missing {stem}.txt (Windows may hide the extension) in {input_dir}"
        )
    if len(matches) > 1:
        raise RuntimeError(f"Multiple files match {stem}: {matches}")
    return matches[0]


def load_url_inventory(
    input_dir: Path, platform: str = "all"
) -> tuple[list[URLItem], dict[str, int]]:
    """Read the URL text files, deduplicate IDs, and interleave platforms stably."""
    input_dir = input_dir.expanduser().resolve(strict=True)
    if not input_dir.is_dir():
        raise NotADirectoryError(input_dir)
    selected = ("instagram", "youtube") if platform == "all" else (platform,)
    grouped: dict[str, deque[URLItem]] = defaultdict(deque)
    seen: set[tuple[str, str]] = set()
    stats = {
        "lines": 0, "valid_unique": 0, "duplicate_ids": 0,
        "invalid_lines": 0, "instagram": 0, "youtube": 0,
    }
    stems = {"instagram": "instagram_reels", "youtube": "youtube_shorts"}
    for source_platform in selected:
        source_path = _find_source_file(input_dir, stems[source_platform])
        with source_path.open("r", encoding="utf-8-sig", errors="replace") as stream:
            for line in stream:
                stats["lines"] += 1
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                match = re.search(r"https?://[^\s<>]+", stripped, flags=re.IGNORECASE)
                raw_url = match.group(0) if match else stripped.split()[0]
                raw_url = raw_url.rstrip(".,;:!?)]}")
                item = canonicalize_url(source_platform, raw_url)
                if item is None:
                    stats["invalid_lines"] += 1
                    continue
                if item.key in seen:
                    stats["duplicate_ids"] += 1
                    continue
                seen.add(item.key)
                grouped[source_platform].append(item)
                stats["valid_unique"] += 1
                stats[source_platform] += 1

    ordered: list[URLItem] = []
    while any(grouped[name] for name in selected):
        for name in selected:
            if grouped[name]:
                ordered.append(grouped[name].popleft())
    return ordered, stats


class LocalFeatureStore:
    """SQLite/WAL job ledger; completion is recorded only after remote upload."""

    def __init__(self, database_path: Path):
        self.path = database_path.expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.execute("PRAGMA busy_timeout=30000")
        self._db.execute(
            """CREATE TABLE IF NOT EXISTS feature_jobs (
                platform TEXT NOT NULL, media_id TEXT NOT NULL,
                canonical_url TEXT NOT NULL, status TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0, media_sha256 TEXT,
                commit_sha TEXT, local_output_dir TEXT, files_json TEXT,
                last_error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                completed_at TEXT, lease_owner TEXT, lease_expires_at TEXT,
                PRIMARY KEY(platform,media_id)
            )"""
        )
        columns = {
            str(row[1]) for row in self._db.execute("PRAGMA table_info(feature_jobs)").fetchall()
        }
        if "lease_owner" not in columns:
            self._db.execute("ALTER TABLE feature_jobs ADD COLUMN lease_owner TEXT")
        if "lease_expires_at" not in columns:
            self._db.execute("ALTER TABLE feature_jobs ADD COLUMN lease_expires_at TEXT")
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_feature_jobs_status ON feature_jobs(status)"
        )
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS feature_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def import_legacy_database(self, legacy_path: Path) -> int:
        """Merge a previous feature-output ledger into the project-local ledger once."""
        legacy_path = legacy_path.expanduser().resolve()
        if not legacy_path.is_file() or legacy_path == self.path:
            return 0
        marker = f"migration:{legacy_path}"
        if self.get_meta(marker) == "complete":
            return 0
        source = sqlite3.connect(f"{legacy_path.as_uri()}?mode=ro", uri=True, timeout=15)
        source.row_factory = sqlite3.Row
        migrated = 0
        try:
            tables = {
                str(row[0]) for row in source.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "feature_jobs" not in tables:
                self.set_meta(marker, "complete")
                return 0
            old_rows = source.execute("SELECT * FROM feature_jobs").fetchall()
            now = datetime.now(UTC).isoformat()
            with self._lock:
                self._db.execute("BEGIN IMMEDIATE")
                try:
                    for row in old_rows:
                        data = dict(row)
                        platform = str(data.get("platform") or "")
                        media_id = str(data.get("media_id") or "")
                        if not platform or not media_id:
                            continue
                        old_status = str(data.get("status") or "deferred")
                        # In-flight states belong to a process that used the old
                        # database. Requeue them; they are not completed evidence.
                        status = "deferred" if old_status in {
                            "queued", "downloading", "extracting"
                        } else old_status
                        existing = self._db.execute(
                            "SELECT status FROM feature_jobs WHERE platform=? AND media_id=?",
                            (platform, media_id),
                        ).fetchone()
                        if existing and existing["status"] == "completed":
                            continue
                        if existing and status != "completed":
                            continue
                        self._db.execute(
                            """INSERT INTO feature_jobs(
                                platform,media_id,canonical_url,status,attempts,media_sha256,
                                commit_sha,local_output_dir,files_json,last_error,created_at,
                                updated_at,completed_at,lease_owner,lease_expires_at
                            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,NULL)
                            ON CONFLICT(platform,media_id) DO UPDATE SET
                                canonical_url=excluded.canonical_url,
                                status=excluded.status,
                                attempts=MAX(feature_jobs.attempts,excluded.attempts),
                                media_sha256=COALESCE(excluded.media_sha256,feature_jobs.media_sha256),
                                commit_sha=COALESCE(excluded.commit_sha,feature_jobs.commit_sha),
                                local_output_dir=COALESCE(excluded.local_output_dir,feature_jobs.local_output_dir),
                                files_json=CASE WHEN excluded.status='pending_publish'
                                    THEN excluded.files_json ELSE feature_jobs.files_json END,
                                last_error=excluded.last_error,
                                updated_at=excluded.updated_at,
                                completed_at=COALESCE(feature_jobs.completed_at,excluded.completed_at),
                                lease_owner=NULL,lease_expires_at=NULL""",
                            (
                                platform, media_id, str(data.get("canonical_url") or ""),
                                status, int(data.get("attempts") or 0),
                                data.get("media_sha256"), data.get("commit_sha"),
                                data.get("local_output_dir"), data.get("files_json"),
                                ("Recovered an in-flight item from the legacy ledger; eligible for retry."
                                 if old_status in {"queued", "downloading", "extracting"}
                                 else data.get("last_error")),
                                str(data.get("created_at") or now), now,
                                data.get("completed_at") or (now if status == "completed" else None),
                            ),
                        )
                        migrated += 1
                    if "feature_meta" in tables:
                        for meta_row in source.execute("SELECT key,value FROM feature_meta").fetchall():
                            self._db.execute(
                                "INSERT OR IGNORE INTO feature_meta(key,value) VALUES(?,?)",
                                (str(meta_row[0]), str(meta_row[1])),
                            )
                    self._db.execute(
                        "INSERT INTO feature_meta(key,value) VALUES(?,?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (marker, "complete"),
                    )
                    self._db.commit()
                except Exception:
                    self._db.rollback()
                    raise
        finally:
            source.close()
        return migrated

    def seed_local_manifests(self, output_root: Path) -> int:
        """Recover completed local jobs from valid manifests when an old SQLite file is gone."""
        root = output_root.expanduser().resolve()
        marker = f"local_manifest_scan:{root}"
        if self.get_meta(marker) == "complete":
            return 0
        seeded = 0
        for manifest_path in root.glob("*/*/local-run-manifest.json"):
            try:
                payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if (
                not isinstance(payload, dict)
                or payload.get("schema_version") != "shortslm.local-feature-manifest.v1"
            ):
                continue
            platform = str(payload.get("platform") or "")
            media_id = str(payload.get("media_id") or "")
            canonical_url = str(payload.get("canonical_url") or "")
            if (
                platform not in {"youtube", "instagram"}
                or not media_id
                or manifest_path.parent.name != media_id
                or manifest_path.parent.parent.name != platform
                or not canonical_url
            ):
                continue
            now = datetime.now(UTC).isoformat()
            with self._lock, self._db:
                self._db.execute(
                    """INSERT INTO feature_jobs(
                        platform,media_id,canonical_url,status,attempts,
                        local_output_dir,created_at,updated_at,completed_at
                    ) VALUES(?,?,?,'completed',0,?,?,?,?)
                    ON CONFLICT(platform,media_id) DO UPDATE SET
                        canonical_url=excluded.canonical_url,
                        status='completed',
                        local_output_dir=excluded.local_output_dir,
                        files_json=NULL,
                        last_error=NULL,
                        updated_at=excluded.updated_at,
                        completed_at=COALESCE(feature_jobs.completed_at,excluded.completed_at),
                        lease_owner=NULL,
                        lease_expires_at=NULL""",
                    (
                        platform, media_id, canonical_url,
                        str(manifest_path.parent.resolve()), now, now, now,
                    ),
                )
            seeded += 1
        self.set_meta(marker, "complete")
        return seeded

    def claim_batch(
        self,
        inventory: list[URLItem],
        *,
        limit: int,
        lease_owner: str,
        retry_failed: bool,
        rebuild_completed: bool = False,
        lease_seconds: int = 120,
    ) -> tuple[list[URLItem], dict[str, int]]:
        """Atomically reserve only unseen/retryable IDs; completed IDs are immutable skips."""
        now = datetime.now(UTC)
        now_iso = now.isoformat()
        expires = (now + timedelta(seconds=lease_seconds)).isoformat()
        selected: list[URLItem] = []
        stats = {"completed": 0, "failed": 0, "active": 0, "claimed": 0}
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                rows = self._db.execute(
                    """SELECT platform,media_id,status,lease_expires_at
                    FROM feature_jobs"""
                ).fetchall()
                states = {
                    (str(row["platform"]), str(row["media_id"])): row
                    for row in rows
                }
                for item in inventory:
                    current = states.get(item.key)
                    if rebuild_completed and (
                        current is None or str(current["status"]) != "completed"
                    ):
                        continue
                    if current is not None:
                        status = str(current["status"])
                        if status == "completed" and not rebuild_completed:
                            stats["completed"] += 1
                            continue
                        if status == "pending_publish":
                            stats["active"] += 1
                            continue
                        if status == "failed" and not retry_failed:
                            stats["failed"] += 1
                            continue
                        if status in {"queued", "downloading", "extracting"}:
                            lease_until = str(current["lease_expires_at"] or "")
                            if lease_until and lease_until > now_iso:
                                stats["active"] += 1
                                continue
                    self._db.execute(
                        """INSERT INTO feature_jobs(
                            platform,media_id,canonical_url,status,attempts,created_at,
                            updated_at,lease_owner,lease_expires_at
                        ) VALUES(?,?,?,'queued',1,?,?,?,?)
                        ON CONFLICT(platform,media_id) DO UPDATE SET
                            canonical_url=excluded.canonical_url,
                            status='queued',
                            attempts=feature_jobs.attempts+1,
                            last_error=NULL,
                            updated_at=excluded.updated_at,
                            lease_owner=excluded.lease_owner,
                            lease_expires_at=excluded.lease_expires_at""",
                        (item.platform,item.media_id,item.url,now_iso,now_iso,lease_owner,expires),
                    )
                    selected.append(item)
                    if len(selected) >= limit:
                        break
                self._db.commit()
            except Exception:
                self._db.rollback()
                raise
        stats["claimed"] = len(selected)
        return selected, stats

    def heartbeat_claims(self, lease_owner: str, lease_seconds: int = 120) -> int:
        now = datetime.now(UTC)
        with self._lock, self._db:
            cursor = self._db.execute(
                """UPDATE feature_jobs SET lease_expires_at=?,updated_at=?
                WHERE lease_owner=? AND status IN ('queued','downloading','extracting')""",
                ((now + timedelta(seconds=lease_seconds)).isoformat(), now.isoformat(), lease_owner),
            )
            return int(cursor.rowcount)

    def release_claims(self, lease_owner: str) -> int:
        now = datetime.now(UTC).isoformat()
        with self._lock, self._db:
            cursor = self._db.execute(
                """UPDATE feature_jobs SET status='deferred',
                    last_error='Released unfinished claim at the end of the run.',
                    lease_owner=NULL,lease_expires_at=NULL,updated_at=?
                WHERE lease_owner=? AND status IN ('queued','downloading','extracting')""",
                (now, lease_owner),
            )
            return int(cursor.rowcount)

    def get_meta(self, key: str) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT value FROM feature_meta WHERE key=?", (key,)).fetchone()
            return str(row[0]) if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO feature_meta(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    def states(self) -> dict[tuple[str, str], str]:
        with self._lock:
            rows = self._db.execute("SELECT platform,media_id,status FROM feature_jobs").fetchall()
        return {(row[0], row[1]): row[2] for row in rows}

    def seed_remote_completed(self, item: URLItem) -> None:
        now = datetime.now(UTC).isoformat()
        old_output: str | None = None
        with self._lock:
            row = self._db.execute(
                "SELECT status,local_output_dir FROM feature_jobs WHERE platform=? AND media_id=?",
                (item.platform, item.media_id),
            ).fetchone()
            if row and row["status"] == "pending_publish":
                old_output = row["local_output_dir"]
            with self._db:
                self._db.execute(
                    """INSERT INTO feature_jobs(
                        platform,media_id,canonical_url,status,created_at,updated_at,completed_at
                    ) VALUES(?,?,?,'completed',?,?,?)
                    ON CONFLICT(platform,media_id) DO UPDATE SET
                        status='completed',files_json=NULL,local_output_dir=NULL,last_error=NULL,
                        updated_at=excluded.updated_at,
                        completed_at=COALESCE(feature_jobs.completed_at,excluded.completed_at),
                        lease_owner=NULL,lease_expires_at=NULL""",
                    (item.platform, item.media_id, item.url, now, now, now),
                )
        if old_output:
            shutil.rmtree(Path(old_output), ignore_errors=True)
            if not Path(old_output).exists():
                self.clear_completed_output(item)

    def queue(self, item: URLItem) -> None:
        now = datetime.now(UTC).isoformat()
        with self._lock, self._db:
            self._db.execute(
                """INSERT INTO feature_jobs(
                    platform,media_id,canonical_url,status,attempts,created_at,updated_at
                ) VALUES(?,?,?,'downloading',1,?,?)
                ON CONFLICT(platform,media_id) DO UPDATE SET
                    canonical_url=excluded.canonical_url,status='downloading',
                    attempts=feature_jobs.attempts+1,last_error=NULL,updated_at=excluded.updated_at""",
                (item.platform, item.media_id, item.url, now, now),
            )

    def set_status(self, item: URLItem, status: str, error: str | None = None) -> None:
        now = datetime.now(UTC).isoformat()
        with self._lock, self._db:
            self._db.execute(
                """UPDATE feature_jobs SET status=?,last_error=?,updated_at=?,
                    lease_owner=CASE WHEN ? IN ('queued','downloading','extracting')
                        THEN lease_owner ELSE NULL END,
                    lease_expires_at=CASE WHEN ? IN ('queued','downloading','extracting')
                        THEN lease_expires_at ELSE NULL END
                WHERE platform=? AND media_id=?""",
                (status,error,now,status,status,item.platform,item.media_id),
            )

    def set_pending_publish(
        self, item: URLItem, media_sha256: str, output_dir: Path, files: dict[str, Path]
    ) -> None:
        now = datetime.now(UTC).isoformat()
        files_json = json.dumps({remote: str(local.resolve()) for remote, local in files.items()})
        with self._lock, self._db:
            self._db.execute(
                """UPDATE feature_jobs SET status='pending_publish',media_sha256=?,
                    local_output_dir=?,files_json=?,last_error=NULL,updated_at=?,
                    lease_owner=NULL,lease_expires_at=NULL
                WHERE platform=? AND media_id=?""",
                (media_sha256, str(output_dir.resolve()), files_json, now, item.platform, item.media_id),
            )

    def pending_publications(self) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(
                "SELECT * FROM feature_jobs WHERE status='pending_publish' ORDER BY updated_at"
            ).fetchall()

    def mark_completed(self, item: URLItem, commit_sha: str | None) -> None:
        now = datetime.now(UTC).isoformat()
        with self._lock, self._db:
            self._db.execute(
                """UPDATE feature_jobs SET status='completed',commit_sha=?,
                    files_json=NULL,last_error=NULL,
                    updated_at=?,completed_at=?,lease_owner=NULL,lease_expires_at=NULL
                WHERE platform=? AND media_id=?""",
                (commit_sha, now, now, item.platform, item.media_id),
            )

    def mark_local_completed(self, item: URLItem, output_dir: Path) -> None:
        """Mark a clip complete only after all durable local artifacts are written."""
        now = datetime.now(UTC).isoformat()
        with self._lock, self._db:
            self._db.execute(
                """UPDATE feature_jobs SET status='completed',commit_sha=NULL,
                    local_output_dir=?,files_json=NULL,last_error=NULL,
                    updated_at=?,completed_at=?,lease_owner=NULL,lease_expires_at=NULL
                    WHERE platform=? AND media_id=?""",
                (str(output_dir.resolve()), now, now, item.platform, item.media_id),
            )

    def completed_outputs(self) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(
                """SELECT platform,media_id,local_output_dir FROM feature_jobs
                WHERE status='completed' AND local_output_dir IS NOT NULL"""
            ).fetchall()

    def clear_completed_output(self, item: URLItem) -> None:
        with self._lock, self._db:
            self._db.execute(
                """UPDATE feature_jobs SET local_output_dir=NULL
                WHERE platform=? AND media_id=? AND status='completed'""",
                (item.platform, item.media_id),
            )

    def counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._db.execute(
                "SELECT status,COUNT(*) FROM feature_jobs GROUP BY status"
            ).fetchall()
        return {str(row[0]): int(row[1]) for row in rows}


class GitHubFeaturePublisher:
    """Publish per-video artifacts to a private GitHub repo via the Contents API."""

    def __init__(
        self, repository: str, branch: str, prefix: str, token: str,
        *, session: requests.Session | None = None, timeout_seconds: int = 45,
    ):
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
            raise ValueError("destination repository must be owner/repository")
        self.repository = repository
        self.branch = branch
        self.prefix = prefix.strip("/")
        self.timeout_seconds = timeout_seconds
        self.api = "https://api.github.com"
        self.session = session or requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ShortsLM-Local-Feature-Runner/1.0",
        })
        self._validate_destination()

    def _url(self, suffix: str) -> str:
        return f"{self.api}/repos/{self.repository}/{suffix.lstrip('/')}"

    def _request(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        try:
            response = self.session.request(method, url, timeout=self.timeout_seconds, **kwargs)
        except requests.RequestException as exc:
            raise RuntimeError(f"GitHub {method} request failed: {type(exc).__name__}: {exc}") from exc
        if response.status_code == 403 and response.headers.get("X-RateLimit-Remaining") == "0":
            reset = response.headers.get("X-RateLimit-Reset", "unknown")
            raise RuntimeError(f"GitHub API rate limit exhausted; reset epoch={reset}")
        return response

    def get_branch_head(self) -> str:
        branch = quote(self.branch, safe="/")
        response = self._request("GET", self._url(f"git/ref/heads/{branch}"))
        if response.status_code == 404:
            return ""
        if response.status_code != 200:
            raise RuntimeError(f"Could not read destination branch (HTTP {response.status_code}).")
        return str(response.json().get("object", {}).get("sha", ""))

    def _validate_destination(self) -> None:
        response = self._request("GET", self._url(""))
        if response.status_code == 401:
            raise RuntimeError(
                "GitHub rejected the supplied token (HTTP 401). It may be expired, revoked, "
                "malformed, or copied with extra whitespace. Create a new fine-grained token "
                "and pass it using --github-token."
            )
        if response.status_code == 404:
            # GitHub intentionally returns 404 for private repositories that the
            # credential cannot see. Resolve /user separately so the user can tell
            # an owner/account mismatch from a token repository-selection problem.
            identity = self._request("GET", f"{self.api}/user")
            if identity.status_code == 200:
                try:
                    login = str(identity.json().get("login") or "").strip()
                except (ValueError, AttributeError):
                    login = ""
                expected_owner = self.repository.split("/", 1)[0]
                if login and login.casefold() != expected_owner.casefold():
                    raise RuntimeError(
                        f"GitHub authenticated this token as @{login}, but the destination "
                        f"repository owner is @{expected_owner}. Create/use a token owned by "
                        f"the account that can access {self.repository}, or correct "
                        " --destination-repo. The token itself was accepted; no videos were downloaded."
                    )
                if login:
                    raise RuntimeError(
                        f"GitHub returned HTTP 404 for {self.repository}. It authenticated "
                        f"this token as @{login}, but it cannot see {self.repository}. "
                        "This is not a token-format problem. Confirm the "
                        "repository exists at the exact owner/name, then edit the fine-grained "
                        "token and set Repository access to 'Only select repositories' with "
                        f"{self.repository.split('/', 1)[1]} selected (or use a classic PAT "
                        "with the repo scope). Ensure the token is active/not pending approval "
                        "and that organization SSO/approval is complete. Contents: Read and write "
                        "is needed for publishing; Metadata: Read is required. No videos were downloaded."
                    )
            elif identity.status_code == 401:
                raise RuntimeError(
                    "GitHub rejected the token at /user (HTTP 401). The entered token is invalid, "
                    "expired, revoked, or malformed. No videos were downloaded."
                )
            raise RuntimeError(
                f"GitHub returned HTTP 404 for {self.repository}, and the authenticated account "
                "could not be confirmed. Verify the exact owner/repository, token account, selected "
                "repository access, token expiry, organization approval/SSO, and Metadata: Read. "
                "For a classic PAT, use the repo scope. No videos were downloaded."
            )
        if response.status_code == 403:
            try:
                message = str(response.json().get("message", "")).strip()
            except (ValueError, AttributeError):
                message = ""
            raise RuntimeError(
                "GitHub denied access to the destination repository (HTTP 403). Check fine-grained "
                "token repository selection, Contents: Read and write, organization approval/SSO, "
                f"and rate limits. GitHub message: {message or 'not provided'}. No videos were downloaded."
            )
        if response.status_code != 200:
            raise RuntimeError(
                f"GitHub repository validation failed with HTTP {response.status_code}. "
                "Check network connectivity and GitHub availability. No videos were downloaded."
            )
        try:
            metadata = response.json()
        except ValueError as exc:
            raise RuntimeError("GitHub returned an invalid repository metadata response.") from exc
        if metadata.get("private") is not True:
            raise RuntimeError(
                "Destination repository is not private; refusing to publish feature data."
            )
        if not self.get_branch_head():
            raise RuntimeError(
                f"Destination branch {self.branch!r} does not exist or is not readable. "
                "Check the branch name and token permissions. No videos were downloaded."
            )


    def _contents_url(self, path: str) -> str:
        encoded = "/".join(quote(part, safe="") for part in path.split("/"))
        return self._url(f"contents/{encoded}")

    def _get_content_sha(self, path: str) -> str | None:
        response = self._request("GET", self._contents_url(path), params={"ref": self.branch})
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise RuntimeError(f"Could not inspect remote file {path} (HTTP {response.status_code}).")
        return str(response.json().get("sha") or "") or None

    def _put_one_file(self, path: str, local_path: Path, message: str) -> str | None:
        raw = local_path.read_bytes()
        if not raw:
            raise RuntimeError(f"Refusing to upload an empty artifact: {local_path}")
        blob_sha = self._git_blob_sha(raw)
        body: dict[str, Any] = {
            "message": message,
            "content": base64.b64encode(raw).decode("ascii"),
            "branch": self.branch,
        }
        url = self._contents_url(path)
        for _attempt in range(3):
            response = self._request("PUT", url, json=body)
            if response.status_code in (200, 201):
                return str(response.json().get("commit", {}).get("sha") or "") or None
            if response.status_code in (409, 422):
                existing_sha = self._get_content_sha(path)
                if existing_sha == blob_sha:
                    return None
                if existing_sha:
                    body["sha"] = existing_sha
                    continue
            detail = response.text[:700]
            raise RuntimeError(f"GitHub rejected {path} (HTTP {response.status_code}): {detail}")
        raise RuntimeError(f"Could not safely update {path} after concurrent remote changes.")

    @staticmethod
    def _write_error(operation: str, response: requests.Response) -> RuntimeError:
        status = response.status_code
        detail = response.text[:500]
        if status == 401:
            return RuntimeError(
                f"GitHub rejected the token while attempting to {operation} (HTTP 401). "
                "Replace it with a valid fine-grained token."
            )
        if status == 403:
            return RuntimeError(
                f"GitHub denied permission to {operation} (HTTP 403). The token can see "
                "the repository, but it may not have Contents: Read and write, or may "
                "require organization approval/SSO. Check the token's repository selection "
                f"and permissions. GitHub message: {detail or 'not provided'}"
            )
        if status == 404:
            return RuntimeError(
                f"GitHub could not access the destination while attempting to {operation} "
                "(HTTP 404). Recheck repository selection and Contents: Read and write "
                "permission for this private repository. No local media will be retained "
                "after this upload failure; extracted features remain queued for retry."
            )
        return RuntimeError(
            f"GitHub could not {operation} (HTTP {status}): {detail}"
        )

    def publish(self, files: dict[str, Path], *, message_prefix: str) -> str | None:
        """Publish one clip's files in one atomic Git tree/commit/ref update."""
        if not files:
            raise ValueError("No feature artifacts were provided.")
        entries = []
        for remote_path, local_path in sorted(files.items()):
            raw = Path(local_path).read_bytes()
            if not raw:
                raise RuntimeError(f"Refusing to upload an empty artifact: {local_path}")
            blob = self._request(
                "POST",
                self._url("git/blobs"),
                json={"content": base64.b64encode(raw).decode("ascii"), "encoding": "base64"},
            )
            if blob.status_code != 201:
                raise self._write_error(f"create the feature artifact {remote_path}", blob)
            entries.append({
                "path": remote_path,
                "mode": "100644",
                "type": "blob",
                "sha": blob.json()["sha"],
            })

        for attempt in range(3):
            parent_sha = self.get_branch_head()
            if not parent_sha:
                raise RuntimeError(f"Destination branch {self.branch!r} disappeared.")
            parent_response = self._request(
                "GET", self._url(f"git/commits/{parent_sha}")
            )
            if parent_response.status_code != 200:
                raise RuntimeError(
                    f"Could not read destination parent commit (HTTP {parent_response.status_code})."
                )
            base_tree = parent_response.json()["tree"]["sha"]
            tree_response = self._request(
                "POST",
                self._url("git/trees"),
                json={"base_tree": base_tree, "tree": entries},
            )
            if tree_response.status_code != 201:
                raise self._write_error("create the feature tree", tree_response)
            commit_response = self._request(
                "POST",
                self._url("git/commits"),
                json={
                    "message": message_prefix,
                    "tree": tree_response.json()["sha"],
                    "parents": [parent_sha],
                },
            )
            if commit_response.status_code != 201:
                raise self._write_error("create the feature commit", commit_response)
            commit_sha = str(commit_response.json()["sha"])
            ref_response = self._request(
                "PATCH",
                self._url(f"git/refs/heads/{quote(self.branch, safe='/')}"),
                json={"sha": commit_sha, "force": False},
            )
            if ref_response.status_code == 200:
                return commit_sha
            if ref_response.status_code not in {409, 422}:
                raise self._write_error("update the destination branch", ref_response)
            if attempt == 2:
                raise RuntimeError("Destination branch moved repeatedly during publication.")
        return None
    def list_existing_feature_ids(self) -> tuple[set[tuple[str, str]], bool, str]:
        """Seed a fresh local ledger from current remote feature JSON paths."""
        head = self.get_branch_head()
        if not head:
            return set(), False, ""
        commit_response = self._request("GET", self._url(f"git/commits/{head}"))
        if commit_response.status_code != 200:
            raise RuntimeError(f"Could not inspect destination commit (HTTP {commit_response.status_code}).")
        tree_sha = str(commit_response.json().get("tree", {}).get("sha", ""))
        tree_response = self._request(
            "GET", self._url(f"git/trees/{tree_sha}"), params={"recursive": "1"}
        )
        if tree_response.status_code != 200:
            raise RuntimeError(f"Could not inspect destination tree (HTTP {tree_response.status_code}).")
        payload = tree_response.json()
        existing: set[tuple[str, str]] = set()
        # Seed deduplication from every historical v4 output version, not just
        # the current v4.1.3 destination prefix. This prevents reprocessing the
        # earlier Colab pilot and previously completed videos on a new laptop.
        for entry in payload.get("tree", []):
            path = entry.get("path", "")
            if not path.startswith("personal_pilot/features_v4") or not path.endswith(_FEATURE_SUFFIX):
                continue
            relative = path[len("personal_pilot/"):].split("/")
            if (
                len(relative) != 3
                or not relative[0].startswith("features_v4")
                or relative[1] not in {"youtube", "instagram"}
            ):
                continue
            existing.add((relative[1], relative[2][:-len(_FEATURE_SUFFIX)]))
        return existing, bool(payload.get("truncated")), head

    def has_feature(self, platform: str, media_id: str) -> bool:
        # The remote inventory may be truncated on repositories with a very
        # large tree. Fall back to per-ID reads across every known v4 prefix.
        prefixes = [
            "personal_pilot/features_v4",
            "personal_pilot/features_v4_1",
            "personal_pilot/features_v4_1_1",
            "personal_pilot/features_v4_1_2",
            "personal_pilot/features_v4_1_3",
            "personal_pilot/features_v4_1_4",
            self.prefix,
        ]
        for prefix in dict.fromkeys(prefixes):
            path = f"{prefix}/{platform}/{media_id}{_FEATURE_SUFFIX}"
            if self._get_content_sha(path) is not None:
                return True
        return False


def build_upload_files(
    item: URLItem, record: dict[str, Any], output_dir: Path, destination_prefix: str
) -> dict[str, Path]:
    """Prepare the feature JSON, SFDL and optional Parquet without local path leakage."""
    artifacts = record.get("artifacts", {})
    feature_json = Path(artifacts.get("feature_json_path", ""))
    tier_b = Path(artifacts.get("tier_b", {}).get("path", ""))
    if not feature_json.is_file() or not tier_b.is_file():
        raise FileNotFoundError("Feature JSON or SFDL artifact is missing after extraction.")
    base = f"{destination_prefix.strip('/')}/{item.platform}/{item.media_id}"
    remotes = {
        "feature": f"{base}{_FEATURE_SUFFIX}",
        "tier_b": f"{base}.sfdl.json",
    }
    files: dict[str, Path] = {}
    tier_a = artifacts.get("tier_a", {})
    if tier_a.get("status") == "complete":
        parquet_path = Path(tier_a.get("path", ""))
        if not parquet_path.is_file():
            raise FileNotFoundError("Tier-A Parquet is marked complete but is missing.")
        remotes["tier_a"] = f"{base}.tier-a.parquet"
        files[remotes["tier_a"]] = parquet_path

    payload = json.loads(feature_json.read_text(encoding="utf-8"))
    safe_artifacts = payload.get("artifacts", {})
    if isinstance(safe_artifacts.get("tier_a"), dict):
        safe_artifacts["tier_a"].pop("path", None)
        if "tier_a" in remotes:
            safe_artifacts["tier_a"]["remote_path"] = remotes["tier_a"]
    if isinstance(safe_artifacts.get("tier_b"), dict):
        safe_artifacts["tier_b"].pop("path", None)
        safe_artifacts["tier_b"]["remote_path"] = remotes["tier_b"]
    # Task-specific JSONL views are schema-ready, but never auto-authorized for training.
    training_views = build_training_views(record, output_dir / "training_views")
    training_remote_names = {
        "general_lm": f"{base}.training-general-lm.jsonl",
        "asr": f"{base}.training-asr.jsonl",
        "vlm": f"{base}.training-vlm.jsonl",
        "manifest": f"{base}.training-manifest.json",
    }
    for view_name, details in training_views.items():
        local_path = Path(details["path"])
        if not local_path.is_file():
            raise FileNotFoundError(f"Training view {view_name} is missing: {local_path}")
        # Empty JSONL views are represented by row counts in the manifest;
        # the publisher intentionally rejects zero-byte blobs.
        if local_path.stat().st_size > 0:
            files[training_remote_names[view_name]] = local_path

    annotation = artifacts.get("vlm_annotation_template", {})
    remote_annotation = f"{base}.vlm-annotation.json"
    annotation_path = Path(annotation.get("path", ""))
    if annotation and not annotation_path.is_file():
        raise FileNotFoundError(
            "VLM annotation template is declared in the feature record but its file is missing."
        )
    if isinstance(safe_artifacts.get("vlm_annotation_template"), dict):
        safe_artifacts["vlm_annotation_template"].pop("path", None)
        safe_artifacts["vlm_annotation_template"]["remote_path"] = remote_annotation
    safe_artifacts.pop("feature_json_path", None)
    safe_artifacts["feature_json_remote_path"] = remotes["feature"]
    safe_feature = output_dir / "upload.fe-v4.json"
    safe_feature.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    files[remotes["tier_b"]] = tier_b
    if annotation_path.is_file():
        files[remote_annotation] = annotation_path
    files[remotes["feature"]] = safe_feature
    return files


def build_vlm_annotation_template(
    record: dict[str, Any],
) -> dict[str, Any]:
    """Create an explicit, unlabeled VLM supervision contract from measured evidence."""
    media = record.get("media", {})
    source = media.get("source_metadata", {})
    events = record.get("events", [])
    event_refs = {
        "transcript": [
            event.get("event_id") for event in events
            if event.get("event_type") == "speech_segment"
        ],
        "ocr": [
            event.get("event_id") for event in events
            if event.get("event_type") == "ocr_text_span"
        ],
        "visual": [
            event.get("event_id") for event in events
            if event.get("modality") == "visual"
        ],
        "audio": [
            event.get("event_id") for event in events
            if event.get("modality") == "audio"
        ],
    }
    rights = record.get("rights", {})
    training_allowed = rights.get("model_training_permitted") is True
    return {
        "schema_version": "shortslm.vlm-annotation.v1",
        "clip": {
            "platform": media.get("platform"),
            "media_id": media.get("media_id"),
            "media_sha256": media.get("sha256"),
            "duration_ms": media.get("duration_ms"),
            "source_url": source.get("canonical_url"),
            "title": source.get("title"),
            "description_or_caption": source.get("description"),
            "creator": source.get("creator"),
            "hashtags": source.get("hashtags", []),
            "published_at": source.get("published_at"),
            "metrics": source.get("platform_native_metrics", {}),
            "metrics_observed_at": source.get("observed_at"),
        },
        "evidence": {
            "feature_record_schema": record.get("schema_version"),
            "event_references": event_refs,
            "measured_features": record.get("features", {}),
            "modality_status": record.get("modalities", {}),
        },
        "visual_assets": {
            "status": "NOT_EXPORTED_BY_BASELINE",
            "required_for_vision_language_finetuning": True,
            "reason": (
                "The baseline exports timestamped OCR and visual proxy evidence, "
                "but does not retain frame images. A separate permission-gated "
                "visual asset pack must be produced before VLM fine-tuning."
            ),
            "future_asset_reference_field": "frame_assets[].uri",
            "frame_assets": [],
        },
        "annotation": {
            "status": "UNLABELED",
            "review_status": "NOT_REVIEWED",
            "annotator_id": None,
            "adjudicator_id": None,
            "annotation_version": None,
            "labels": None,
        },
        "target_fields": {
            "opening_hook": {
                "hook_window_s": [0.0, 3.0],
                "verbal_hook": None,
                "visual_hook": None,
                "audio_hook": None,
                "mechanisms": [],
                "evidence_event_ids": [],
            },
            "script_and_delivery": {
                "verbatim_transcript_reference": "evidence.event_references.transcript",
                "script_summary": None,
                "delivery_style": None,
                "code_switching_notes": None,
            },
            "narrative_structure": {
                "setup": None,
                "context": None,
                "tension_or_question": None,
                "escalation": None,
                "reveal_or_payoff": None,
                "call_to_action": None,
                "loop_or_rewatch_device": None,
                "chronology": [],
            },
            "visual_storytelling": {
                "shot_sequence": [],
                "subject_actions": [],
                "camera_or_editing_observations": [],
                "on_screen_text_role": None,
                "audio_visual_alignment": None,
            },
            "attention_and_engagement_hypotheses": {
                "hypotheses": [],
                "supporting_evidence_event_ids": [],
                "alternative_explanations": [],
                "causal_status": "HYPOTHESIS_NOT_ESTABLISHED",
            },
            "audience_and_topic": {
                "topic": None,
                "intended_audience_hypothesis": None,
                "audience_label_confidence": None,
            },
        },
        "training_eligibility": {
            "permission_status": rights.get("status", "NOT_ASSESSED"),
            "model_training_permitted": training_allowed,
            "eligible_for_finetuning": False,
            "blocking_reasons": [
                reason for reason, blocked in [
                    ("visual_frame_assets_not_exported", True),
                    ("human_annotation_missing", True),
                    ("model_training_permission_not_confirmed", not training_allowed),
                ] if blocked
            ],
        },
        "annotation_guidelines": [
            "Separate observable facts from interpretation and causal hypotheses.",
            "Every hook, story, and visual label must cite timestamped evidence.",
            "Do not infer why a clip received views from view count alone.",
            "Keep views and plays as distinct platform-native metrics.",
            "Do not infer sensitive traits or identify people.",
            "Do not use this template as a training label until human-reviewed.",
        ],
    }


def _probe_asr_cuda_runtime() -> tuple[bool, list[str]]:
    """Verify the CUDA/cuDNN shared libraries required by Faster-Whisper."""
    if os.name == "nt":
        register_nvidia_cuda_dll_directories()
        required = ("cublas64_12.dll", "cudnn64_9.dll")
        missing: list[str] = []
        for library in required:
            try:
                _load_nvidia_cuda_library(library)
            except OSError:
                missing.append(library)
        return not missing, missing

    import ctypes

    required = ("libcublas.so.12", "libcudnn.so.9")
    missing = []
    for library in required:
        try:
            ctypes.CDLL(library)
        except OSError:
            missing.append(library)
    return not missing, missing


def detect_local_devices(
    device: str = "auto",
    ocr_device: str = "auto",
) -> dict[str, Any]:
    """Verify CTranslate2/Paddle CUDA separately and protect small laptop VRAM."""
    if device not in {"auto", "cuda", "cpu"}:
        raise ValueError("device must be auto, cuda or cpu")
    if ocr_device not in {"auto", "cuda", "cpu"}:
        raise ValueError("ocr_device must be auto, cuda or cpu")
    gpu_name = None
    gpu_memory_mb: int | None = None
    import shutil as _shutil
    nvidia_smi = _shutil.which("nvidia-smi")
    if nvidia_smi:
        import subprocess
        result = subprocess.run(
            [nvidia_smi, "--query-gpu=name,memory.total", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=8, check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            gpu_name = result.stdout.strip().splitlines()[0]
            memory_match = re.search(r"(\d+)\s*MiB", gpu_name, flags=re.IGNORECASE)
            if memory_match:
                gpu_memory_mb = int(memory_match.group(1))
    asr_cuda_count = 0
    try:
        import ctranslate2
        asr_cuda_count = int(ctranslate2.get_cuda_device_count())
    except Exception:
        pass
    asr_cuda_runtime_available, asr_cuda_missing_libraries = _probe_asr_cuda_runtime()
    ocr_cuda_count = 0
    try:
        import paddle
        if paddle.is_compiled_with_cuda():
            ocr_cuda_count = int(paddle.device.cuda.device_count())
    except Exception:
        pass
    asr_cuda_available = asr_cuda_count > 0 and asr_cuda_runtime_available
    asr_device = "cuda" if device != "cpu" and asr_cuda_available else "cpu"
    if ocr_device == "cpu":
        ocr_prefer_gpu = False
    elif ocr_device == "cuda":
        ocr_prefer_gpu = ocr_cuda_count > 0
    else:
        # Whisper runs in an isolated process and PaddleOCR retains its predictor.
        # On a shared laptop GPU, keep OCR on CPU whenever ASR is using CUDA;
        # users can explicitly choose --device cpu --ocr-device cuda to reverse this.
        ocr_prefer_gpu = ocr_cuda_count > 0 and asr_device != "cuda"
    return {
        "gpu_name": gpu_name,
        "gpu_memory_mb": gpu_memory_mb,
        "asr_cuda_count": asr_cuda_count,
        "asr_cuda_available": asr_cuda_available,
        "asr_cuda_missing_libraries": asr_cuda_missing_libraries,
        "asr_device": asr_device,
        "asr_device_reason": (
            "CUDA 12/cuDNN runtime libraries and CTranslate2 device are available."
            if asr_device == "cuda"
            else (
                "CUDA was explicitly disabled."
                if device == "cpu"
                else (
                    "CTranslate2 reports no CUDA device."
                    if asr_cuda_count < 1
                    else "Missing Faster-Whisper runtime libraries: "
                    + ", ".join(asr_cuda_missing_libraries)
                )
            )
        ),
        "ocr_cuda_count": ocr_cuda_count,
        "ocr_device": "cuda" if ocr_prefer_gpu else "cpu",
        "ocr_prefer_gpu": ocr_prefer_gpu,
    }


def _find_project_root() -> Path:
    """Locate the ShortsLM checkout independently of the feature-output drive."""
    candidates = [Path.cwd().resolve(), Path(__file__).resolve()]
    for candidate in candidates:
        for parent in (candidate, *candidate.parents):
            if (
                (parent / "pyproject.toml").is_file()
                and (parent / "src" / "shorts_intelligence").is_dir()
            ):
                return parent
    return Path.cwd().resolve()


def _remove_local_tree(path: Path, *, attempts: int = 3) -> bool:
    """Delete a local artifact directory, retrying transient Windows file locks."""
    path = path.expanduser()
    for attempt in range(attempts):
        try:
            shutil.rmtree(path)
        except FileNotFoundError:
            return True
        except OSError:
            if attempt + 1 == attempts:
                return not path.exists()
            time.sleep(0.25 * (attempt + 1))
        if not path.exists():
            return True
    return not path.exists()


def _append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def _should_process_item(
    item_status: str | None,
    *,
    retry_failed: bool,
    reprocess_completed: bool,
    pending_publish: bool,
    rebuild_completed: bool = False,
) -> bool:
    if pending_publish or item_status == "pending_publish":
        return False
    if item_status == "completed" and not rebuild_completed:
        return False
    return not (item_status == "failed" and not retry_failed)


def _backup_local_output(output_dir: Path) -> Path | None:
    """Move an existing output folder aside before a replacement attempt."""
    output_dir = output_dir.expanduser().resolve()
    backup_dir = output_dir.with_name(f".{output_dir.name}.reprocess-backup")
    if backup_dir.exists():
        if output_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)
        else:
            backup_dir.replace(output_dir)
    if not output_dir.exists():
        return None
    backup_dir.parent.mkdir(parents=True, exist_ok=True)
    output_dir.replace(backup_dir)
    return backup_dir


def _recover_local_output_backups(output_root: Path) -> int:
    """Restore a previous bundle if a process exited before replacement finished."""
    if not output_root.exists():
        return 0
    recovered = 0
    for backup_dir in output_root.glob("*/.*.reprocess-backup"):
        name = backup_dir.name
        suffix = ".reprocess-backup"
        if not name.startswith(".") or not name.endswith(suffix):
            continue
        output_dir = backup_dir.with_name(name[1:-len(suffix)])
        try:
            manifest_path = output_dir / "local-run-manifest.json"
            complete_manifest = False
            if output_dir.exists() and manifest_path.is_file():
                try:
                    manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
                    complete_manifest = (
                        isinstance(manifest_data, dict)
                        and manifest_data.get("schema_version") == "shortslm.local-feature-manifest.v1"
                    )
                except (OSError, ValueError):
                    complete_manifest = False

            if complete_manifest:
                if not _remove_local_tree(backup_dir):
                    console.print(
                        f"[yellow]Could not remove previous feature backup yet:[/yellow] {backup_dir}"
                    )
            else:
                if output_dir.exists() and not _remove_local_tree(output_dir):
                    console.print(
                        f"[yellow]Could not replace partial feature output during recovery:[/yellow] {output_dir}"
                    )
                    continue
                backup_dir.replace(output_dir)
                recovered += 1
        except OSError as exc:
            console.print(
                f"[yellow]Could not recover interrupted local feature backup:[/yellow] {backup_dir} — {exc}"
            )
    return recovered


def _restore_local_output(output_dir: Path, backup_dir: Path | None) -> None:
    if backup_dir is None or not backup_dir.exists():
        return
    output_dir = output_dir.expanduser().resolve()
    if output_dir.exists():
        shutil.rmtree(output_dir, ignore_errors=True)
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    backup_dir.replace(output_dir)


def _discard_local_backup(backup_dir: Path | None) -> None:
    if backup_dir is not None and backup_dir.exists():
        shutil.rmtree(backup_dir, ignore_errors=True)


def _copy_local_artifacts(
    files: dict[str, Path],
    output_dir: Path,
) -> list[str]:
    """Copy upload-shaped artifacts into a tidy local tree without duplicate training views."""
    root = output_dir.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    local_files: list[str] = []

    for remote_name, source_path in sorted(files.items()):
        source_resolved = source_path.resolve()
        try:
            relative_source = source_resolved.relative_to(root)
        except ValueError:
            relative_source = None

        # build_training_views already writes one canonical copy under this directory.
        if relative_source and relative_source.parts[:1] == ("training_views",):
            local_files.append(relative_source.as_posix())
            continue

        target_path = root / Path(remote_name).name
        if source_resolved != target_path.resolve():
            shutil.copy2(source_resolved, target_path)
        if target_path.name != "upload.fe-v4.json":
            local_files.append(target_path.name)

    return sorted(set(local_files))


class LocalFeatureRunner:
    def __init__(
        self, *, input_dir: Path, limit: int, platform: str,
        download_workers: int, feature_workers: int,
        state_db: Path, work_dir: Path, destination_repo: str,
        destination_branch: str, destination_prefix: str, token: str,
        asr_model: str, device: str, asr_timeout_seconds: int,
        cpu_threads: int, max_duration_seconds: float, max_file_size_mb: int,
        ocr_max_frames: int, local_only: bool = False,
        output_dir: Path | None = None, ocr_device: str = "auto",
        retry_failed: bool = False,
        reprocess_completed: bool = False,
        rebuild_completed: bool = False,
        instagram_session_username: str | None = None,
        instagram_session_file: Path | None = None, dry_run: bool = False,
    ):
        if limit < 1 or download_workers < 1 or feature_workers < 1:
            raise ValueError("limit and worker counts must be positive")
        if feature_workers > 4:
            raise ValueError("feature_workers is capped at 4 to protect local RAM/VRAM")
        self.input_dir = input_dir
        self.limit = limit
        self.platform = platform
        self.download_workers = download_workers
        self.feature_workers = feature_workers
        self.state_db = state_db.expanduser().resolve()
        self.work_dir = work_dir.expanduser().resolve()
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.state_root = self.state_db.parent
        self.failed_log = self.state_root / "local-feature-failures.jsonl"
        self.destination_prefix = destination_prefix.strip("/")
        self.local_only = local_only
        self.output_dir = (output_dir or (self.state_root / "local_feature_outputs")).expanduser().resolve()
        if self.local_only:
            self.output_dir.mkdir(parents=True, exist_ok=True)
        self._reprocess_backups: dict[tuple[str, str], tuple[Path, Path]] = {}
        self.asr_model = asr_model
        self.device_option = device
        self.asr_timeout_seconds = asr_timeout_seconds
        self.cpu_threads = cpu_threads
        self.max_duration_seconds = max_duration_seconds
        self.max_file_size_mb = max_file_size_mb
        self.ocr_max_frames = ocr_max_frames
        self.retry_failed = retry_failed
        self.reprocess_completed = reprocess_completed
        self.rebuild_completed = rebuild_completed
        if self.rebuild_completed and not self.local_only:
            raise ValueError("--rebuild-completed is available only with --local-only.")
        self.instagram_session_username = instagram_session_username
        self.instagram_session_file = instagram_session_file
        self.dry_run = dry_run
        self.devices = detect_local_devices(device, ocr_device)
        # Validate remote access before opening persistent SQLite resources.
        self.publisher = (
            GitHubFeaturePublisher(
                destination_repo, destination_branch, self.destination_prefix, token
            )
            if token and not self.local_only else None
        )
        self.store = LocalFeatureStore(self.state_db)
        self.lease_owner = uuid.uuid4().hex
        self.legacy_rows_migrated = 0
        self.seeded_local_manifests = 0
        if self.local_only:
            legacy_candidates = [
                self.output_dir / ".shortslm" / "local_features_v4_1_4.sqlite3",
                self.output_dir / ".shortslm" / "local_features.sqlite3",
            ]
            for legacy_path in legacy_candidates:
                if legacy_path.resolve() != self.state_db and legacy_path.is_file():
                    self.legacy_rows_migrated += self.store.import_legacy_database(legacy_path)
            self.seeded_local_manifests = self.store.seed_local_manifests(self.output_dir)
        self.gpu_semaphore = Semaphore(1)
        self.ledger = StageLedger(self.state_root / "fe_v4_stage_ledger.sqlite3")

    def close(self) -> None:
        try:
            for key, (output_dir, backup_dir) in list(self._reprocess_backups.items()):
                _restore_local_output(output_dir, backup_dir)
                if output_dir.is_dir():
                    self.store.mark_local_completed(
                        URLItem(key[0], key[1], ""),
                        output_dir,
                    )
            self._reprocess_backups.clear()
            self.store.close()
        finally:
            shutdown_persistent_asr_worker()

    def _backup_existing_output(self, item: URLItem) -> None:
        if not self.local_only:
            return
        output_dir = self.output_dir / item.platform / item.media_id
        backup_dir = _backup_local_output(output_dir)
        if backup_dir is not None:
            self._reprocess_backups[item.key] = (output_dir, backup_dir)

    def _restore_existing_output(self, item: URLItem) -> None:
        previous = self._reprocess_backups.pop(item.key, None)
        if previous is not None:
            _restore_local_output(*previous)
            if previous[0].is_dir():
                # A failed rebuild must not demote an intact previous bundle to
                # a failed/new status; preserve the original completed-ID state.
                self.store.mark_local_completed(item, previous[0])

    def _discard_existing_output_backup(self, item: URLItem) -> None:
        previous = self._reprocess_backups.pop(item.key, None)
        if previous is not None:
            _discard_local_backup(previous[1])

    def _cleanup_completed_outputs(self) -> int:
        """Finish local cleanup interrupted after a remote upload was confirmed."""
        cleaned = 0
        for row in self.store.completed_outputs():
            item = URLItem(row["platform"], row["media_id"], "")
            local_dir = Path(row["local_output_dir"])
            if _remove_local_tree(local_dir):

                self.store.clear_completed_output(item)
                cleaned += 1
            else:
                console.print(
                    f"[yellow]Could not clean completed feature directory yet:[/yellow] {local_dir}"
                )
        return cleaned

    def _update_remote_head(self, commit_sha: str | None) -> None:
        """Best-effort acceleration hint; publication success is tracked separately."""
        if self.publisher is None:
            return
        try:
            head = commit_sha or self.publisher.get_branch_head()
            if head:
                self.store.set_meta(
                    f"remote_head:{self.publisher.repository}:{self.publisher.branch}", head
                )
        except Exception as exc:
            # Never turn a confirmed remote upload into a failed/pending local job
            # because an optional HEAD-cache update could not be recorded.
            console.print(
                f"[yellow]Remote HEAD cache update deferred; next run will rescan GitHub:[/yellow] {exc}"
            )

    def _sync_remote_inventory(self) -> tuple[int, bool]:
        assert self.publisher is not None
        remote_head = self.publisher.get_branch_head()
        key = f"remote_head:{self.publisher.repository}:{self.publisher.branch}"
        if remote_head and remote_head == self.store.get_meta(key):
            was_truncated = self.store.get_meta(f"{key}:truncated") == "1"
            return 0, was_truncated
        existing, truncated, scanned_head = self.publisher.list_existing_feature_ids()
        inventory, _stats = load_url_inventory(self.input_dir, self.platform)
        by_key = {item.key: item for item in inventory}
        seeded = 0
        for key_pair in existing:
            item = by_key.get(key_pair)
            if item:
                self.store.seed_remote_completed(item)
                seeded += 1
        if scanned_head:
            self.store.set_meta(key, scanned_head)
        self.store.set_meta(f"{key}:truncated", "1" if truncated else "0")
        return seeded, truncated

    def _retry_pending_publications(self) -> tuple[int, int]:
        assert self.publisher is not None
        successes = failures = 0
        for row in self.store.pending_publications():
            item = URLItem(row["platform"], row["media_id"], row["canonical_url"])
            local_dir = Path(row["local_output_dir"] or "")
            try:
                raw_files = json.loads(row["files_json"] or "{}")
                files = {remote: Path(local) for remote, local in raw_files.items()}
                if not files or any(not path.is_file() for path in files.values()):
                    raise FileNotFoundError("A pending feature artifact is missing locally.")
                commit_sha = self.publisher.publish(
                    files, message_prefix=f"ShortsLM-FE v4.1.3 {item.platform}:{item.media_id}"
                )
                self.store.mark_completed(item, commit_sha)
                self._update_remote_head(commit_sha)
                if _remove_local_tree(local_dir):

                    self.store.clear_completed_output(item)
                successes += 1
                console.print(f"[green]Recovered pending upload[/green] {item.platform}:{item.media_id}")
            except Exception as exc:
                self.store.set_status(item, "pending_publish", f"{type(exc).__name__}: {exc}")
                _append_jsonl(self.failed_log, {
                    "platform": item.platform, "media_id": item.media_id, "url": item.url,
                    "stage": "pending_publish_retry",
                    "error": f"{type(exc).__name__}: {exc}",
                    "at": datetime.now(UTC).isoformat(),
                })
                failures += 1
                console.print(f"[yellow]Pending upload still failing[/yellow] {item.media_id}: {exc}")
        return successes, failures

    def _download_one(self, item: URLItem) -> tuple[Path, Path]:
        download_root = self.work_dir / "downloads"
        download_root.mkdir(parents=True, exist_ok=True)
        temp_dir = Path(tempfile.mkdtemp(
            prefix=f"{item.platform}_{item.media_id}_", dir=download_root
        ))
        candidate = DiscoveredCandidate(
            platform=item.platform, source_id=item.media_id, canonical_url=item.url,
            short_format_status="unknown", status="metric_unknown",
            metadata={
                "source": "discovered_urls_txt",
                "download_mode": "repository_downloader",
                "rights_status": "not_assessed",
                "model_training_permitted": False,
            },
        )
        try:
            media = download_candidate(
                candidate, temp_dir,
                instagram_session_username=self.instagram_session_username,
                instagram_session_file=(
                    str(self.instagram_session_file) if self.instagram_session_file else None
                ),
            )
            media_path = Path(media).resolve(strict=True)
            if not media_path.is_file() or media_path.stat().st_size <= 0:
                raise DownloadError("Downloader returned an empty/missing media file.")
            return media_path, temp_dir
        except Exception:
            shutil.rmtree(temp_dir, ignore_errors=True)
            raise

    def _extract_one(self, item: URLItem, media_path: Path) -> tuple[dict[str, Any], Path]:
        local_only = getattr(self, "local_only", False)
        output_root = getattr(self, "output_dir", self.work_dir / "features") if local_only else self.work_dir / "features"
        output_dir = output_root / item.platform / item.media_id
        output_dir.mkdir(parents=True, exist_ok=True)
        record = extract_v4(
            media_path, output_dir, platform=item.platform, media_id=item.media_id,
            ledger=self.ledger,
            max_duration_seconds=self.max_duration_seconds,
            max_file_size_mb=self.max_file_size_mb,
            asr_model=self.asr_model,
            asr_device=self.devices["asr_device"],
            asr_compute_type="int8_float16" if self.devices["asr_device"] == "cuda" else "int8",
            asr_timeout_seconds=self.asr_timeout_seconds,
            asr_cpu_threads=self.cpu_threads,
            persistent_asr_worker=True,
            enable_asr=True, enable_audio_analysis=True, enable_ocr=True,
            ocr_max_frames=self.ocr_max_frames,
            ocr_confidence_threshold=0.50,
            ocr_prefer_gpu=self.devices["ocr_prefer_gpu"],
            gpu_semaphore=self.gpu_semaphore,
        )

        sidecar_path = media_path.with_suffix(".metadata.json")
        acquisition_payload: dict[str, Any] = {}
        if sidecar_path.is_file():
            try:
                acquisition_payload = json.loads(sidecar_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                record.setdefault("quality", {}).setdefault("warnings", []).append(
                    f"Acquisition metadata sidecar could not be parsed: {type(exc).__name__}."
                )
        candidate_data = acquisition_payload.get("candidate", {})
        candidate_meta = candidate_data.get("metadata", {})
        platform_metadata = candidate_meta.get("platform_metadata", {})
        upload_date = str(candidate_data.get("upload_date") or "")
        published_at = (
            f"{upload_date[:4]}-{upload_date[4:6]}-{upload_date[6:]}"
            if re.fullmatch(r"\d{8}", upload_date)
            else upload_date or None
        )
        metric_kind = platform_metadata.get(
            "metric_kind",
            "views" if item.platform == "youtube" else "unavailable",
        )
        metric_names = platform_metadata.get("metric_names", {})
        if item.platform == "youtube":
            metric_name = platform_metadata.get("metric_name", "view_count")
            metric_value = platform_metadata.get(
                "metric_value_exact_as_reported", candidate_data.get("view_count")
            )
        else:
            available_metric_names = [
                metric_names.get("views", "video_view_count")
                for value in [platform_metadata.get("views_exact_as_reported")]
                if value is not None
            ] + [
                metric_names.get("plays", "video_play_count")
                for value in [platform_metadata.get("plays_exact_as_reported")]
                if value is not None
            ]
            metric_name = "+".join(available_metric_names) or "unavailable"
            metric_value = None
        source_metadata = {
            "status": "PRESENT" if candidate_data else "UNAVAILABLE",
            "platform": item.platform,
            "media_id": item.media_id,
            "canonical_url": candidate_data.get("canonical_url", item.url),
            "title": candidate_data.get("title"),
            "description": candidate_data.get("description"),
            "creator": candidate_data.get("creator"),
            "hashtags": candidate_data.get("hashtags", []),
            "upload_date": candidate_data.get("upload_date"),
            "published_at": published_at,
            "view_count": candidate_data.get("view_count"),
            "play_count": candidate_data.get("play_count"),
            "metric_source": candidate_data.get("metric_source"),
            "platform_native_metrics": {
                "metric_name": metric_name,
                "metric_kind": metric_kind,
                "metric_value": metric_value,
                "views": platform_metadata.get(
                    "views_exact_as_reported",
                    platform_metadata.get("view_count_exact_as_reported"),
                ),
                "plays": platform_metadata.get(
                    "plays_exact_as_reported",
                    platform_metadata.get("play_count_exact_as_reported"),
                ),
                "likes": platform_metadata.get("like_count"),
                "comments": platform_metadata.get("comment_count"),
                "source": candidate_data.get("metric_source"),
            },
            "observed_at": acquisition_payload.get("downloaded_at"),
            "acquisition": candidate_data.get("metadata", {}).get("acquisition", {}),
            "rights_status": candidate_data.get("metadata", {}).get("rights_status", "NOT_ASSESSED"),
            "model_training_permitted": candidate_data.get("metadata", {}).get(
                "model_training_permitted", False
            ),
        }
        record.setdefault("media", {})["source_metadata"] = source_metadata
        record.setdefault("provenance", {})["acquisition"] = source_metadata["acquisition"]
        record.setdefault("rights", {})["model_training_permitted"] = (
            source_metadata["model_training_permitted"] is True
        )

        annotation_path = output_dir / f"{item.media_id}.vlm-annotation.json"
        annotation = build_vlm_annotation_template(record)
        annotation_path.write_text(
            json.dumps(annotation, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        record.setdefault("artifacts", {})["vlm_annotation_template"] = {
            "status": "UNLABELED_TEMPLATE",
            "schema_version": annotation["schema_version"],
            "path": str(annotation_path),
        }

        feature_path = Path(record["artifacts"]["feature_json_path"])
        temporary_feature_path = feature_path.with_suffix(feature_path.suffix + ".tmp")
        temporary_feature_path.write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temporary_feature_path.replace(feature_path)
        return record, output_dir

    def run(self) -> dict[str, Any]:
        if self.local_only:
            recovered_backups = _recover_local_output_backups(self.output_dir)
            if recovered_backups:
                console.print(
                    f"[yellow]Restored {recovered_backups:,} previous feature bundle(s) "
                    "after an interrupted reprocessing run.[/yellow]"
                )
        cleaned_after_prior_run = 0 if self.local_only else self._cleanup_completed_outputs()
        if cleaned_after_prior_run:
            console.print(
                f"[dim]Removed {cleaned_after_prior_run:,} completed feature directories left by an interrupted cleanup.[/dim]"
            )
        inventory, input_stats = load_url_inventory(self.input_dir, self.platform)
        if not inventory:
            raise RuntimeError("No valid YouTube Shorts or Instagram Reels URLs were found.")
        console.print(f"[bold]Input inventory:[/bold] {len(inventory):,} unique URLs")
        console.print(
            f"[dim]Invalid lines: {input_stats['invalid_lines']:,} | "
            f"duplicates in source files: {input_stats['duplicate_ids']:,}[/dim]"
        )
        console.print(
            f"[bold]Runtime:[/bold] {self.devices['gpu_name'] or 'NVIDIA GPU not detected'} | "
            f"ASR={self.devices['asr_device']} | "
            f"OCR={'cuda' if self.devices['ocr_prefer_gpu'] else 'cpu'}"
        )
        if self.devices["asr_device"] == "cpu" and self.devices.get("asr_cuda_missing_libraries"):
            console.print(
                "[yellow]Faster-Whisper CUDA unavailable; using CPU because these runtime "
                "libraries could not be loaded: "
                + ", ".join(self.devices["asr_cuda_missing_libraries"])
                + ".[/yellow]"
            )
        if self.reprocess_completed:
            console.print(
                "[yellow]--reprocess-completed is deprecated and ignored. "
                "Completed video IDs remain excluded permanently by the local ledger.[/yellow]"
            )
        console.print(
            f"[bold]Parallelism:[/bold] downloads={self.download_workers} | "
            f"feature jobs={self.feature_workers} | GPU inference concurrency=1"
        )

        remote_seeded = 0
        remote_tree_truncated = False
        if self.publisher is not None:
            remote_seeded, remote_tree_truncated = self._sync_remote_inventory()
            if remote_seeded:
                console.print(f"[dim]Seeded {remote_seeded:,} existing remote features into the local ledger.[/dim]")
            if remote_tree_truncated:
                console.print(
                    "[yellow]GitHub truncated its repository tree response. Local SQLite will "
                    "deduplicate future runs on this laptop; this remote scan may not include "
                    "every old feature from a different machine.[/yellow]"
                )
            if self.dry_run:
                recovered = pending_failures = 0
            else:
                recovered, pending_failures = self._retry_pending_publications()
        else:
            recovered = pending_failures = 0

        current_states = self.store.states()
        skipped_completed = sum(
            1 for item in inventory
            if current_states.get(item.key) == "completed" and not self.rebuild_completed
        )
        skipped_failed = sum(
            1 for item in inventory
            if current_states.get(item.key) == "failed" and not self.retry_failed
        )
        pending_keys = set() if self.local_only else {
            (row["platform"], row["media_id"])
            for row in self.store.pending_publications()
        }
        proposed: list[URLItem] = []
        for item in inventory:
            item_status = current_states.get(item.key)
            if self.rebuild_completed:
                if item_status != "completed":
                    continue
            elif not _should_process_item(
                item_status,
                retry_failed=self.retry_failed,
                reprocess_completed=False,
                pending_publish=item.key in pending_keys,
            ):
                continue
            if (
                remote_tree_truncated
                and self.publisher is not None
                and not self.rebuild_completed
                and len(proposed) < self.limit
                and self.publisher.has_feature(item.platform, item.media_id)
            ):
                self.store.seed_remote_completed(item)
                skipped_completed += 1
                continue
            proposed.append(item)
            if (
                remote_tree_truncated
                and self.publisher is not None
                and len(proposed) >= self.limit
            ):
                break

        if self.dry_run:
            preview = proposed[:self.limit]
            mode = "completed feature bundles to rebuild" if self.rebuild_completed else "new unique videos"
            console.print(
                f"[bold green]Dry run:[/bold green] next batch = {len(preview):,} {mode}."
            )
            for item in preview[:20]:
                console.print(f"  {item.platform}: {item.media_id}  {item.url}")
            return {
                "inventory": len(inventory),
                "skipped_completed": skipped_completed,
                "skipped_failed": skipped_failed,
                "selected": len(preview),
                "dry_run": True,
                "state_database": str(self.state_db),
                "rebuild_completed": self.rebuild_completed,
            }

        selected, claim_stats = self.store.claim_batch(
            proposed,
            limit=self.limit,
            lease_owner=self.lease_owner,
            retry_failed=self.retry_failed,
            rebuild_completed=self.rebuild_completed,
        )
        skipped_completed += claim_stats["completed"]
        skipped_failed += claim_stats["failed"]
        if not selected:
            if self.rebuild_completed:
                console.print("[green]No completed feature bundles remain in this input inventory to rebuild.[/green]")
            else:
                console.print(
                    "[green]No new URLs were claimable.[/green] "
                    f"Completed skipped: {skipped_completed:,}; "
                    f"already claimed by another run: {claim_stats['active']:,}.",
                )
            return {
                "inventory": len(inventory),
                "skipped_completed": skipped_completed,
                "skipped_failed": skipped_failed,
                "selected": 0,
                "completed_this_run": recovered,
                "pending_publish_failures": pending_failures,
                "failed_or_pending_this_run": pending_failures,
                "state_database": str(self.state_db),
                "rebuild_completed": self.rebuild_completed,
            }

        if self.rebuild_completed:
            console.print(
                f"[yellow]Rebuilding {len(selected):,} completed feature bundle(s) only. "
                "No new or unfinished URLs are included in this mode.[/yellow]"
            )
        if self.reprocess_completed:
            console.print(
                "[yellow]Ignoring --reprocess-completed: completed media IDs are immutable "
                "in normal batch mode. Use --rebuild-completed for an explicit local-only refresh.[/yellow]"
            )
        if self.legacy_rows_migrated:
            console.print(
                f"[green]Migrated {self.legacy_rows_migrated:,} legacy rows into the "
                f"project-local ledger: {self.state_db}[/green]"
            )

        if self.rebuild_completed:
            try:
                for item in selected:
                    self._backup_existing_output(item)
            except Exception:
                self.store.release_claims(self.lease_owner)
                raise
        results_queue: Queue[Any] = Queue(maxsize=max(2, self.feature_workers * 2))
        stop_producer = Event()
        producer_done = Event()

        def download_producer() -> None:
            try:
                for result in iter_parallel_results(
                    selected, self._download_one, max_workers=self.download_workers,
                    stop_submitting=stop_producer.is_set,
                ):
                    results_queue.put(result)
            finally:
                results_queue.put(_DOWNLOAD_DONE)
                producer_done.set()

        producer = Thread(
            target=download_producer, name="shortslm-local-download-producer", daemon=True
        )
        producer.start()
        feature_pool = ThreadPoolExecutor(
            max_workers=self.feature_workers, thread_name_prefix="shortslm-local-feature"
        )
        pending: dict[Future[tuple[dict[str, Any], Path]], tuple[URLItem, Path]] = {}
        download_finished = False
        completed_this_run = recovered
        rebuilt_this_run = 0
        failures = pending_failures
        deferred_downloads = 0
        uploaded_bytes = 0
        started = time.monotonic()
        last_heartbeat = started

        def handle_finished(done_futures: Iterable[Future[tuple[dict[str, Any], Path]]]) -> None:
            nonlocal completed_this_run, rebuilt_this_run, failures, uploaded_bytes
            for future in done_futures:
                item, download_dir = pending.pop(future)
                try:
                    record, output_dir = future.result()
                    # Feature extraction has finished; the MP4 is no longer needed.
                    shutil.rmtree(download_dir, ignore_errors=True)
                    files = build_upload_files(item, record, output_dir, self.destination_prefix)
                    if self.local_only:
                        local_files = _copy_local_artifacts(files, output_dir)
                        # Keep the sanitized, portable feature JSON as the canonical
                        # feature record while preserving raw extractor artifacts too.
                        feature_name = f"{item.media_id}{_FEATURE_SUFFIX}"
                        safe_feature = output_dir / feature_name
                        feature_source = next(
                            (path for remote, path in files.items() if remote.endswith(_FEATURE_SUFFIX)),
                            None,
                        )
                        if feature_source is None:
                            raise FileNotFoundError("Sanitized feature JSON was not built.")
                        if feature_source.resolve() != safe_feature.resolve():
                            shutil.copy2(feature_source, safe_feature)
                        (output_dir / "upload.fe-v4.json").unlink(missing_ok=True)
                        manifest = {
                            "schema_version": "shortslm.local-feature-manifest.v1",
                            "platform": item.platform,
                            "media_id": item.media_id,
                            "canonical_url": item.url,
                            "media_sha256": record.get("media", {}).get("sha256"),
                            "created_at": datetime.now(UTC).isoformat(),
                            "feature_engine_version": "4.2.3",
                            "runner_version": "4.2.3",
                            "artifacts": sorted(set(local_files + [feature_name])),
                            "training_views_directory": "training_views",
                            "source_media_retained": False,
                            "rights": record.get("rights", {
                                "status": "NOT_ASSESSED",
                                "model_training_permitted": False,
                            }),
                            "training_eligibility": "NOT_APPROVED_PENDING_RIGHTS_AND_REVIEW",
                            "note": (
                                "Local extraction output only. Public availability does not "
                                "grant permission to download, retain, redistribute, or train."
                            ),
                        }
                        manifest_path = output_dir / "local-run-manifest.json"
                        manifest_path.write_text(
                            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8",
                        )
                        self.store.mark_local_completed(item, output_dir)
                        self._discard_existing_output_backup(item)
                        feature_values = record.get("features", {})

                        def _local_value(name: str, values: dict[str, Any] = feature_values) -> Any:
                            value = values.get(name)
                            return value.get("value") if isinstance(value, dict) else value

                        console.print(
                            f"[green]SAVED LOCALLY[/green] {item.platform}:{item.media_id} "
                            f"| ASR={record['modalities'].get('asr', {}).get('engine')} "
                            f"(segments={_local_value('speech_segment_count')}) "
                            f"| OCR={record['modalities'].get('ocr', {}).get('engine')} "
                            f"| output={output_dir}"
                        )
                        completed_this_run += 1
                        if self.rebuild_completed:
                            rebuilt_this_run += 1
                        continue
                    self.store.set_pending_publish(item, str(record["media"]["sha256"]), output_dir, files)
                    try:
                        commit_sha = self.publisher.publish(
                            files, message_prefix=f"ShortsLM-FE v4.1.3 {item.platform}:{item.media_id}"
                        )
                    except Exception as exc:
                        self.store.set_status(item, "pending_publish", f"{type(exc).__name__}: {exc}")
                        _append_jsonl(self.failed_log, {
                            "platform": item.platform, "media_id": item.media_id, "url": item.url,
                            "stage": "publish", "error": f"{type(exc).__name__}: {exc}",
                            "at": datetime.now(UTC).isoformat(),
                        })
                        failures += 1
                        console.print(f"[yellow]UPLOAD PENDING[/yellow] {item.media_id} — {exc}")
                        continue
                    self.store.mark_completed(item, commit_sha)
                    self._update_remote_head(commit_sha)
                    uploaded_bytes += sum(Path(path).stat().st_size for path in files.values())
                    if _remove_local_tree(output_dir):

                        self.store.clear_completed_output(item)
                    feature_values = record.get("features", {})

                    def _value(name: str, values: dict[str, Any] = feature_values) -> Any:
                        value = values.get(name)
                        return value.get("value") if isinstance(value, dict) else value

                    console.print(
                        f"[green]PUBLISHED + CLEANED[/green] {item.platform}:{item.media_id} "
                        f"| ASR={record['modalities'].get('asr', {}).get('engine')} "
                        f"(segments={_value('speech_segment_count')}) "
                        f"| OCR={record['modalities'].get('ocr', {}).get('engine')} "
                        f"(accepted/raw={_value('ocr_accepted_count')}/{_value('ocr_span_count')}, "
                        f"review={_value('ocr_review_count')}, "
                        f"frame_coverage={_value('ocr_frame_text_coverage')}) "
                        f"| elapsed={record.get('provenance', {}).get('elapsed_ms', 0)/1000:.1f}s "
                        f"| readiness={record.get('training_readiness', 'NOT_READY')} "
                        f"| commit={commit_sha or 'already present'}"
                    )
                    completed_this_run += 1
                except Exception as exc:
                    self.store.set_status(item, "failed", f"{type(exc).__name__}: {exc}")
                    _append_jsonl(self.failed_log, {
                        "platform": item.platform, "media_id": item.media_id, "url": item.url,
                        "stage": "feature_extraction",
                        "error": f"{type(exc).__name__}: {exc}",
                        "at": datetime.now(UTC).isoformat(),
                    })
                    failures += 1
                    console.print(f"[red]FEATURE FAILED[/red] {item.media_id} — {exc}")
                    shutil.rmtree(download_dir, ignore_errors=True)
                    # A failed extraction is not a pending upload: discard every
                    # partial per-video artifact so limited laptop storage is reclaimed.
                    partial_root = self.output_dir if self.local_only else self.work_dir / "features"
                    partial_output_dir = partial_root / item.platform / item.media_id
                    shutil.rmtree(partial_output_dir, ignore_errors=True)
                    self._restore_existing_output(item)

        try:
            with feature_pool:
                while not download_finished or pending:
                    now = time.monotonic()
                    if now - last_heartbeat >= 20:
                        self.store.heartbeat_claims(self.lease_owner, lease_seconds=120)
                        last_heartbeat = now
                    if len(pending) >= self.feature_workers:
                        done, _ = wait(tuple(pending), return_when=FIRST_COMPLETED, timeout=0.35)
                        if done:
                            handle_finished(done)
                        continue
                    try:
                        result = results_queue.get(timeout=0.4 if pending else 1.0)
                    except Empty:
                        if pending:
                            done, _ = wait(tuple(pending), return_when=FIRST_COMPLETED, timeout=0.35)
                            if done:
                                handle_finished(done)
                        elif not producer.is_alive() or producer_done.is_set():
                            download_finished = True
                        continue
                    if result is _DOWNLOAD_DONE:
                        download_finished = True
                        continue
                    item, downloaded, error = result
                    if error is not None:
                        is_deferred = isinstance(error, DownloadDeferredError)
                        state = "deferred" if is_deferred else "failed"
                        stage = "download_deferred" if is_deferred else "download"
                        self.store.set_status(item, state, f"{type(error).__name__}: {error}")
                        self._restore_existing_output(item)
                        _append_jsonl(self.failed_log, {
                            "platform": item.platform, "media_id": item.media_id, "url": item.url,
                            "stage": stage, "error": f"{type(error).__name__}: {error}",
                            "at": datetime.now(UTC).isoformat(),
                        })
                        if is_deferred:
                            deferred_downloads += 1
                            console.print(
                                f"[yellow]DOWNLOAD DEFERRED[/yellow] {item.media_id} — {error}"
                            )
                        else:
                            failures += 1
                            console.print(f"[red]DOWNLOAD FAILED[/red] {item.media_id} — {error}")
                        continue
                    media_path, download_dir = downloaded
                    self.store.set_status(item, "extracting")
                    future = feature_pool.submit(self._extract_one, item, media_path)
                    pending[future] = (item, download_dir)
        except KeyboardInterrupt:
            stop_producer.set()
            console.print("[yellow]Interrupted. Stopping new downloads and checkpointing completed feature jobs.[/yellow]")
            raise
        finally:
            stop_producer.set()
            while pending:
                done, _ = wait(tuple(pending), return_when=FIRST_COMPLETED)
                handle_finished(done)
            while producer.is_alive():
                try:
                    result = results_queue.get(timeout=0.5)
                except Empty:
                    continue
                if result is _DOWNLOAD_DONE:
                    break
                _item, downloaded, error = result
                if error is None:
                    _media, download_dir = downloaded
                    shutil.rmtree(download_dir, ignore_errors=True)
            producer.join()
            while not results_queue.empty():
                result = results_queue.get_nowait()
                if result is _DOWNLOAD_DONE:
                    continue
                _item, downloaded, error = result
                if error is None:
                    _media, download_dir = downloaded
                    shutil.rmtree(download_dir, ignore_errors=True)
            released = self.store.release_claims(self.lease_owner)
            if released:
                console.print(
                    f"[yellow]Released {released:,} unfinished URL claims for safe retry.[/yellow]"
                )

        elapsed = time.monotonic() - started
        report = {
            "schema_version": "shortslm.local-feature-run.v1",
            "runner_version": "4.2.3",
            "feature_engine_version": "4.2.3",
            "input_dir": str(self.input_dir.resolve()),
            "mode": "local_only" if self.local_only else "github_publish",
            "output_directory": str(self.output_dir) if self.local_only else None,
            "completed_ids_are_immutable_in_normal_runs": True,
            "legacy_reprocess_flag_ignored": self.reprocess_completed,
            "rebuild_completed_mode": self.rebuild_completed,
            "legacy_rows_migrated": self.legacy_rows_migrated,
            "existing_output_manifests_seeded": self.seeded_local_manifests,
            "destination_repo": self.publisher.repository if self.publisher else None,
            "destination_branch": self.publisher.branch if self.publisher else None,
            "destination_prefix": self.destination_prefix if self.publisher else None,
            "inventory_unique": len(inventory),
            "skipped_completed_at_start": skipped_completed,
            "selected_this_run": len(selected),
            "completed_this_run": completed_this_run,
            "failed_or_pending_this_run": failures,
            "download_deferred_this_run": deferred_downloads,
            "download_workers": self.download_workers,
            "feature_workers": self.feature_workers,
            "devices": self.devices,
            "state_migration": {
                "legacy_rows_migrated": self.legacy_rows_migrated,
                "existing_output_manifests_seeded": self.seeded_local_manifests,
                "completed_ids_immutable": True,
                "atomic_claim_leases_seconds": 120,
            },
            "inference_runtime": {
                "asr_worker": "persistent_faster_whisper_only_worker",
                "asr_alignment": "segment_only_word_timestamps_disabled",
                "asr_timeout_seconds": self.asr_timeout_seconds,
                "asr_device_reason": self.devices.get("asr_device_reason"),
                "asr_model": self.asr_model,
                "ocr_cache": "process_wide_ppocrv6_small_detector_ppocrv5_script_recognizers",
                "ocr_engine": (
                    "paddle-static-gpu"
                    if self.devices["ocr_prefer_gpu"] else "onnxruntime-cpu"
                ),
                "ocr_device": self.devices["ocr_device"],
                "ocr_cpu_threads": "adaptive-4-to-6" if not self.devices["ocr_prefer_gpu"] else None,
                "ocr_inter_op_threads": 1 if not self.devices["ocr_prefer_gpu"] else None,
                "ocr_execution_mode": (
                    "sequential" if not self.devices["ocr_prefer_gpu"] else "paddle-static"
                ),
                "ocr_graph_optimization": (
                    "ORT_ENABLE_ALL" if not self.devices["ocr_prefer_gpu"] else None
                ),
                "ocr_frame_limit": self.ocr_max_frames,
                "visual_sampling_fps": 2.0,
                "visual_sampling_max_frames": 180,
                "visual_sampling_policy": "adaptive_full_duration_at_2fps_target",
                "visual_motion_method": "farneback_96x54_proxy",
                "gpu_inference_concurrency": 1,
            },
            "youtube_download_policy": {
                "serialized_extractor_sessions": True,
                "sleep_requests_seconds": 0.5,
                "sleep_before_download_seconds": None,
                "maximum_video_height": 1080,
                "js_runtime": "deno_when_available",
                "optional_pot_provider": "bgutil-ytdlp-pot-provider",
            },
            "elapsed_seconds": round(elapsed, 2),
            "new_videos_published": 0 if self.local_only else max(0, completed_this_run - recovered),
            "new_videos_saved_locally": (
                max(0, completed_this_run - recovered - rebuilt_this_run)
                if self.local_only and not self.rebuild_completed else 0
            ),
            "rebuilt_videos_saved_locally": rebuilt_this_run,
            "videos_per_hour": round(max(0, completed_this_run - recovered) / (elapsed / 3600), 2) if elapsed > 0 else 0.0,
            "average_seconds_per_selected_video": round(elapsed / max(1, len(selected)), 2),
            "uploaded_artifact_bytes": uploaded_bytes,
            "state_database": str(self.state_db),
            "work_directory": str(self.work_dir),
            "completed_totals": self.store.counts(),
            "generated_at": datetime.now(UTC).isoformat(),
        }
        reports_dir = self.state_root / "reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        report_path = reports_dir / f"local-feature-run-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S')}.json"
        report_path.write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        table = Table(title="ShortsLM local feature run")
        table.add_column("Metric")
        table.add_column("Value", justify="right")
        for label, value in [
            ("URLs in source lists", f"{len(inventory):,}"),
            ("Previously completed/skipped", f"{skipped_completed:,}"),
            ("Previously failed/skipped", f"{skipped_failed:,}"),
            ("Selected this run", f"{len(selected):,}"),
            ("Saved locally this run" if self.local_only else "Published this run", f"{completed_this_run:,}"),
            ("Failures/pending uploads" if not self.local_only else "Failures", f"{failures:,}"),
            ("Deferred by source limit", f"{deferred_downloads:,}"),
            ("Elapsed", f"{elapsed/60:.1f} min"),
            ("Throughput", f"{report['videos_per_hour']:.1f} videos/hour"),
        ]:
            table.add_row(label, value)
        console.print(table)
        console.print(f"[dim]Run report: {report_path}[/dim]")
        console.print(f"[dim]Persistent dedup ledger: {self.state_db}[/dim]")
        return report


def _github_cli_token() -> str:
    """Read the authenticated github.com token from GitHub CLI without displaying it."""
    try:
        # Preserve the caller's environment: gh auth status reports which
        # credential is active, and gh auth token must return that same token.
        # Stripping GH_TOKEN can silently switch to a different keyring
        # credential that may not have access to this private repository.
        result = subprocess.run(
            ["gh", "auth", "token", "--hostname", "github.com"],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(
            "GitHub CLI (gh) was not found on PATH. Install GitHub CLI or use "
            "--github-token-prompt / GH_TOKEN instead."
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("GitHub CLI timed out while retrieving its authentication token.") from exc
    if result.returncode != 0:
        raise RuntimeError(
            "GitHub CLI could not return an authenticated token. Run "
            "'gh auth login --hostname github.com' and verify with 'gh auth status'."
        )
    token = (result.stdout or "").strip()
    if not token:
        raise RuntimeError("GitHub CLI returned an empty token. Re-authenticate with 'gh auth login'.")
    return token


def _resolve_github_token(
    cli_token: str | None,
    token_env: str,
    *,
    prompt: bool = False,
    use_github_cli: bool = False,
) -> str:
    """Resolve a token from one explicit source, never silently mixing credentials."""
    selected_modes = sum((prompt, use_github_cli))
    if selected_modes > 1 or (cli_token is not None and selected_modes):
        raise ValueError(
            "Choose exactly one token source: --github-token, --github-token-prompt, "
            "--github-token-gh-cli, or the configured environment variable."
        )
    if prompt:
        return getpass.getpass("GitHub fine-grained token (input hidden): ").strip()
    if use_github_cli:
        return _github_cli_token()
    selected = cli_token if cli_token is not None else os.environ.get(token_env, "")
    return (selected or "").strip()


def _resolve_github_token_candidates(
    cli_token: str | None,
    token_env: str,
    *,
    prompt: bool = False,
    use_github_cli: bool = False,
) -> list[tuple[str, str]]:
    """Return named credentials to try, without logging or exposing token values.

    Explicit CLI sources remain exclusive. With no explicit source, try both
    project .env tokens (fine-grained, then classic), then legacy environment
    variables. Duplicate token values are removed.
    """
    explicit = cli_token is not None or prompt or use_github_cli
    if explicit:
        token = _resolve_github_token(
            cli_token, token_env, prompt=prompt, use_github_cli=use_github_cli
        )
        return [("explicit CLI credential", token)] if token else []

    candidates = [
        ("fine-grained .env token", os.environ.get("SHORTSLM_GITHUB_FINE_GRAINED_TOKEN", "")),
        ("classic .env token", os.environ.get("SHORTSLM_GITHUB_CLASSIC_TOKEN", "")),
        (f"{token_env} environment token", os.environ.get(token_env, "")),
        ("GITHUB_TOKEN environment token", os.environ.get("GITHUB_TOKEN", "")),
    ]
    result: list[tuple[str, str]] = []
    seen: set[str] = set()
    for label, raw_token in candidates:
        token = (raw_token or "").strip()
        if token and token not in seen:
            seen.add(token)
            result.append((label, token))
    return result


def _select_accessible_github_token(
    candidates: list[tuple[str, str]],
    destination_repo: str,
    destination_branch: str,
    destination_prefix: str,
 ) -> tuple[str, GitHubFeaturePublisher, str]:
    """Try each credential against the real destination and return the first working one."""
    failures: list[str] = []
    for label, token in candidates:
        try:
            publisher = GitHubFeaturePublisher(
                destination_repo, destination_branch, destination_prefix, token
            )
            branch_head = publisher.get_branch_head()
            if not branch_head:
                raise RuntimeError(
                    f"Credential can access {destination_repo}, but branch "
                    f"{destination_branch!r} does not exist or is not readable."
                )
            console.print(f"[dim]GitHub credential accepted: {label}[/dim]")
            return token, publisher, label
        except (ValueError, RuntimeError, requests.RequestException) as exc:
            # Error text contains API diagnostics only; never include token material.
            failures.append(f"{label}: {exc}")
    if not candidates:
        raise RuntimeError(
            "No GitHub token was found. Add SHORTSLM_GITHUB_FINE_GRAINED_TOKEN and/or "
            "SHORTSLM_GITHUB_CLASSIC_TOKEN to the project-root .env file."
        )
    raise RuntimeError(
        "None of the configured GitHub credentials can access the destination. "
        + " | ".join(failures)
    )


@features_app.command("check-destination")
def check_feature_destination(
    github_token: str | None = typer.Option(
        None,
        "--github-token",
        help="Fine-grained PAT. Overrides the token environment variable. Avoid saving tokens in shell history.",
    ),
    token_env: str = typer.Option("GH_TOKEN", "--token-env"),
    github_token_prompt: bool = typer.Option(
        False, "--github-token-prompt",
        help="Prompt for the token without echoing or putting it in shell history.",
    ),
    github_token_gh_cli: bool = typer.Option(
        False, "--github-token-gh-cli",
        help="Read the authenticated github.com token from GitHub CLI (gh auth token).",
    ),
    destination_repo: str = typer.Option(
        _DEFAULT_DESTINATION_REPO, "--destination-repo"
    ),
    destination_branch: str = typer.Option("main", "--destination-branch"),
    destination_prefix: str = typer.Option(
        _DEFAULT_DESTINATION_PREFIX, "--destination-prefix"
    ),
) -> None:
    """Verify token access to the private feature repository without downloading media."""
    try:
        candidates = _resolve_github_token_candidates(
            github_token, token_env,
            prompt=github_token_prompt,
            use_github_cli=github_token_gh_cli,
        )
        if not candidates:
            raise RuntimeError(
                "No GitHub token found. Configure the two token variables in the project-root .env."
            )
        token, publisher, _credential_label = _select_accessible_github_token(
            candidates, destination_repo, destination_branch, destination_prefix
        )
        head = publisher.get_branch_head()
    except (ValueError, RuntimeError, requests.RequestException) as exc:
        console.print(f"[bold red]Destination check failed:[/bold red] {exc}")
        raise typer.Exit(code=2) from exc
    console.print("[green]GitHub destination is accessible and private.[/green]")
    console.print(f"Repository: {destination_repo}")
    console.print(f"Branch: {destination_branch}")
    console.print(f"Current HEAD: {head[:12]}")


@features_app.command("run")
def run_local_features(
    input_dir: Path = typer.Option(Path("data/discovered_urls"), "--input-dir", exists=True, file_okay=False),
    limit: int = typer.Option(1000, "--limit", min=1, max=100000),
    platform: Literal["all", "instagram", "youtube"] = typer.Option("all", "--platform"),
    download_workers: int = typer.Option(4, "--download-workers", min=1, max=16),
    feature_workers: int = typer.Option(2, "--feature-workers", min=1, max=4),
    state_db: Path = typer.Option(Path(".shortslm/local_features.sqlite3"), "--state-db"),
    work_dir: Path = typer.Option(Path(".shortslm/work"), "--work-dir"),
    local_only: bool = typer.Option(
        False, "--local-only",
        help="Never contact GitHub; retain all generated feature artifacts on this computer.",
    ),
    output_dir: Path = typer.Option(
        Path(r"F:\Personal features\ShortsLM-Personal-Features\personal_pilot\Local features"),
        "--output-dir",
        help="Root directory for durable per-video feature outputs in local-only mode.",
    ),
    destination_repo: str = typer.Option(_DEFAULT_DESTINATION_REPO, "--destination-repo"),
    destination_branch: str = typer.Option("main", "--destination-branch"),
    destination_prefix: str = typer.Option(_DEFAULT_DESTINATION_PREFIX, "--destination-prefix"),
    token_env: str = typer.Option("GH_TOKEN", "--token-env"),
    github_token: str | None = typer.Option(
        None,
        "--github-token",
        help="Fine-grained PAT. Overrides the environment token; it may be saved in shell history/process arguments.",
    ),
    github_token_prompt: bool = typer.Option(
        False,
        "--github-token-prompt",
        help="Prompt for the token without echoing or putting it in shell history.",
    ),
    github_token_gh_cli: bool = typer.Option(
        False,
        "--github-token-gh-cli",
        help="Read the authenticated github.com token from GitHub CLI (gh auth token).",
    ),
    asr_model: str = typer.Option("large-v3-turbo", "--asr-model"),
    device: Literal["auto", "cuda", "cpu"] = typer.Option("auto", "--device"),
    asr_timeout_seconds: int = typer.Option(300, "--asr-timeout-seconds", min=30, max=3600),
    cpu_threads: int = typer.Option(6, "--cpu-threads", min=1, max=16, help="CPU threads for Faster-Whisper when CUDA is unavailable (default: 6)."),
    max_duration_seconds: float = typer.Option(180.0, "--max-duration-seconds", min=1.0, max=1800.0),
    max_file_size_mb: int = typer.Option(1000, "--max-file-size-mb", min=1, max=10000),
    ocr_max_frames: int = typer.Option(12, "--ocr-max-frames", min=1, max=48),
    ocr_device: Literal["auto", "cuda", "cpu"] = typer.Option(
        "auto", "--ocr-device",
        help="auto uses CPU OCR on low-VRAM cards while ASR uses CUDA; cuda is an explicit override.",
    ),
    instagram_session_username: str | None = typer.Option(None, "--instagram-session-username"),
    instagram_session_file: Path | None = typer.Option(None, "--instagram-session-file"),
    retry_failed: bool = typer.Option(
        False, "--retry-failed",
        help="Include URLs previously marked failed in the next batch.",
    ),
    reprocess_completed: bool = typer.Option(
        False, "--reprocess-completed",
        help="Deprecated compatibility flag; completed media IDs are skipped.",
    ),
    rebuild_completed: bool = typer.Option(
        False, "--rebuild-completed",
        help="Local-only one-time refresh of already completed IDs; does not select new URLs.",
    ),
    dry_run: bool = typer.Option(False, "--dry-run"),
) -> None:
    """Process the next N unique URLs, saving locally or publishing when explicitly configured."""
    try:
        candidates = [] if local_only else _resolve_github_token_candidates(
            github_token, token_env,
            prompt=github_token_prompt,
            use_github_cli=github_token_gh_cli,
        )
        if not dry_run and not local_only:
            token, _validated_publisher, _credential_label = _select_accessible_github_token(
                candidates, destination_repo, destination_branch, destination_prefix
            )
        else:
            token = candidates[0][1] if candidates and not local_only else ""
    except (ValueError, RuntimeError, requests.RequestException) as exc:
        console.print(f"[bold red]GitHub credential error:[/bold red] {exc}")
        raise typer.Exit(code=2) from exc
    if local_only:
        output_dir = output_dir.expanduser().resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        project_root = _find_project_root()
        default_state = Path(".shortslm/local_features.sqlite3")
        default_work = Path(".shortslm/work")
        if state_db == default_state:
            state_db = project_root / ".shortslm" / "local_features.sqlite3"
        if work_dir == default_work:
            work_dir = output_dir / ".work"
    for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ.setdefault(key, "1")
    runner: LocalFeatureRunner | None = None
    try:
        runner = LocalFeatureRunner(
            input_dir=input_dir, limit=limit, platform=platform,
            download_workers=download_workers, feature_workers=feature_workers,
            state_db=state_db, work_dir=work_dir,
            destination_repo=destination_repo, destination_branch=destination_branch,
            destination_prefix=destination_prefix, token=token,
            local_only=local_only, output_dir=output_dir,
            asr_model=asr_model, device=device,
            asr_timeout_seconds=asr_timeout_seconds, cpu_threads=cpu_threads,
            max_duration_seconds=max_duration_seconds, max_file_size_mb=max_file_size_mb,
            ocr_max_frames=ocr_max_frames,
            ocr_device=ocr_device,
            retry_failed=retry_failed,
            reprocess_completed=reprocess_completed,
            rebuild_completed=rebuild_completed,
            instagram_session_username=instagram_session_username,
            instagram_session_file=instagram_session_file, dry_run=dry_run,
        )
        report = runner.run()
    except (OSError, ValueError, RuntimeError, requests.RequestException) as exc:
        console.print(
            f"[bold red]Local feature pipeline failed:[/bold red] "
            f"{type(exc).__name__}: {exc}"
        )
        raise typer.Exit(code=2) from exc
    finally:
        if runner is not None:
            runner.close()
    if report.get("failed_or_pending_this_run", 0):
        raise typer.Exit(code=1)


@features_app.command("status")
def local_feature_status(
    state_db: Path = typer.Option(
        Path(".shortslm/local_features.sqlite3"),
        "--state-db",
    ),
) -> None:
    """Show local completion and pending-upload counts."""
    if state_db == Path(".shortslm/local_features.sqlite3"):
        state_db = _find_project_root() / ".shortslm" / "local_features.sqlite3"
    store = LocalFeatureStore(state_db)
    try:
        table = Table(title="ShortsLM local feature ledger")
        table.add_column("Status")
        table.add_column("Videos", justify="right")
        for status, count in sorted(store.counts().items()):
            table.add_row(status, f"{count:,}")
        console.print(table)
        console.print(f"[dim]Database: {state_db.expanduser().resolve()}[/dim]")
    finally:
        store.close()
