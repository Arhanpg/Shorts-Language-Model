"""SQLite WAL stage ledger with content-addressed idempotent stage keys."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from pathlib import Path


class StageLedger:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as database:
            database.execute("PRAGMA journal_mode=WAL")
            database.execute(
                """CREATE TABLE IF NOT EXISTS stages (
                    stage_key TEXT PRIMARY KEY,
                    media_sha256 TEXT NOT NULL,
                    stage_name TEXT NOT NULL,
                    extractor_revision TEXT NOT NULL,
                    config_sha256 TEXT NOT NULL,
                    status TEXT NOT NULL,
                    artifact_path TEXT,
                    error TEXT,
                    started_at REAL,
                    finished_at REAL,
                    attempts INTEGER NOT NULL DEFAULT 0
                )"""
            )
            database.execute(
                "CREATE INDEX IF NOT EXISTS idx_stages_media ON stages(media_sha256)"
            )

    def _connect(self):
        database = sqlite3.connect(self.path, timeout=30)
        database.execute("PRAGMA busy_timeout=30000")
        return database

    @staticmethod
    def key(
        media_sha256: str,
        stage_name: str,
        extractor_revision: str,
        config: dict,
    ) -> tuple[str, str]:
        encoded = json.dumps(config, sort_keys=True, separators=(",", ":"))
        config_sha256 = hashlib.sha256(encoded.encode()).hexdigest()
        raw = "|".join((
            media_sha256,
            stage_name,
            extractor_revision,
            config_sha256,
        ))
        return hashlib.sha256(raw.encode()).hexdigest(), config_sha256

    def start(
        self,
        media_sha256: str,
        stage_name: str,
        extractor_revision: str,
        config: dict,
    ) -> str:
        stage_key, config_sha256 = self.key(
            media_sha256, stage_name, extractor_revision, config
        )
        with self._connect() as database:
            database.execute(
                """INSERT INTO stages(
                    stage_key, media_sha256, stage_name, extractor_revision,
                    config_sha256, status, started_at, attempts
                )
                VALUES(?,?,?,?,?,'running',?,1)
                ON CONFLICT(stage_key) DO UPDATE SET
                    status='running',
                    artifact_path=NULL,
                    error=NULL,
                    started_at=excluded.started_at,
                    finished_at=NULL,
                    attempts=stages.attempts+1""",
                (
                    stage_key, media_sha256, stage_name, extractor_revision,
                    config_sha256, time.time(),
                ),
            )
        return stage_key

    def finish(
        self,
        stage_key: str,
        status: str,
        artifact_path: str | None = None,
        error: str | None = None,
    ) -> None:
        valid_statuses = {"complete", "partial", "failed", "skipped", "unavailable"}
        if status not in valid_statuses:
            raise ValueError(f"invalid stage status: {status}")
        with self._connect() as database:
            result = database.execute(
                """UPDATE stages
                SET status=?, artifact_path=?, error=?, finished_at=?
                WHERE stage_key=?""",
                (status, artifact_path, error, time.time(), stage_key),
            )
            if result.rowcount != 1:
                raise KeyError(stage_key)

    def reusable(
        self,
        media_sha256: str,
        stage_name: str,
        extractor_revision: str,
        config: dict,
    ) -> str | None:
        stage_key, _ = self.key(
            media_sha256, stage_name, extractor_revision, config
        )
        with self._connect() as database:
            row = database.execute(
                "SELECT artifact_path, status FROM stages WHERE stage_key=?",
                (stage_key,),
            ).fetchone()
        if (
            row
            and row[1] in {"complete", "partial"}
            and row[0]
            and Path(row[0]).is_file()
        ):
            return row[0]
        return None
