"""SQLite WAL stage ledger with content-addressed idempotent stage keys."""
from __future__ import annotations

import hashlib,json,sqlite3,time
from pathlib import Path


class StageLedger:
    def __init__(self,path:Path|str):
        self.path=Path(path); self.path.parent.mkdir(parents=True,exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS stages(
            stage_key TEXT PRIMARY KEY,media_sha256 TEXT NOT NULL,stage_name TEXT NOT NULL,
            extractor_revision TEXT NOT NULL,config_sha256 TEXT NOT NULL,status TEXT NOT NULL,
            artifact_path TEXT,error TEXT,started_at REAL,finished_at REAL,attempts INTEGER NOT NULL DEFAULT 0)""")
            db.execute("CREATE INDEX IF NOT EXISTS idx_stages_media ON stages(media_sha256)")

    def _connect(self):
        db=sqlite3.connect(self.path,timeout=30); db.execute("PRAGMA busy_timeout=30000"); return db

    @staticmethod
    def key(media_sha256:str,stage_name:str,extractor_revision:str,config:dict)->tuple[str,str]:
        encoded=json.dumps(config,sort_keys=True,separators=(",",":"))
        cfg=hashlib.sha256(encoded.encode()).hexdigest()
        raw="|".join((media_sha256,stage_name,extractor_revision,cfg))
        return hashlib.sha256(raw.encode()).hexdigest(),cfg

    def start(self,media_sha256:str,stage_name:str,extractor_revision:str,config:dict)->str:
        key,cfg=self.key(media_sha256,stage_name,extractor_revision,config)
        with self._connect() as db:
            db.execute("""INSERT INTO stages(stage_key,media_sha256,stage_name,extractor_revision,config_sha256,status,started_at,attempts)
            VALUES(?,?,?,?,?,'running',?,1) ON CONFLICT(stage_key) DO UPDATE SET status='running',error=NULL,
            started_at=excluded.started_at,finished_at=NULL,attempts=stages.attempts+1""",
            (key,media_sha256,stage_name,extractor_revision,cfg,time.time()))
        return key

    def finish(self,stage_key:str,status:str,artifact_path:str|None=None,error:str|None=None)->None:
        if status not in {"complete","partial","failed","skipped","unavailable"}: raise ValueError(status)
        with self._connect() as db:
            cur=db.execute("UPDATE stages SET status=?,artifact_path=?,error=?,finished_at=? WHERE stage_key=?",
                           (status,artifact_path,error,time.time(),stage_key))
            if cur.rowcount!=1: raise KeyError(stage_key)

    def reusable(self,media_sha256:str,stage_name:str,extractor_revision:str,config:dict)->str|None:
        key,_=self.key(media_sha256,stage_name,extractor_revision,config)
        with self._connect() as db: row=db.execute("SELECT artifact_path,status FROM stages WHERE stage_key=?",(key,)).fetchone()
        if row and row[1] in {"complete","partial"} and row[0] and Path(row[0]).is_file(): return row[0]
        return None
