from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Callable

from assistant_app.models import digest, now, uid


class Conflict(ValueError):
    pass


class Store:
    """Short SQLite transactions, shared by API and stdio workers."""

    def __init__(self, path: Path | str):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS objects (
                    kind TEXT NOT NULL, id TEXT NOT NULL, workspace TEXT NOT NULL,
                    data TEXT NOT NULL, created TEXT NOT NULL,
                    PRIMARY KEY(kind,id));
                CREATE INDEX IF NOT EXISTS object_scope ON objects(kind,workspace,created);
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL,
                    workspace TEXT NOT NULL, data TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS event_scope ON events(workspace,task_id,seq);
                CREATE TABLE IF NOT EXISTS requests (
                    workspace TEXT, key TEXT, task_id TEXT, fingerprint TEXT,
                    PRIMARY KEY(workspace,key));
                CREATE TABLE IF NOT EXISTS operations (
                    task_id TEXT, action_hash TEXT, data TEXT,
                    PRIMARY KEY(task_id,action_hash));
            """)

    @contextmanager
    def connection(self, write=False):
        db = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=15000")
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            if write:
                db.commit()
        except BaseException:
            if write:
                db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _put(db, kind, value):
        db.execute("INSERT INTO objects VALUES(?,?,?,?,?) ON CONFLICT(kind,id) DO UPDATE SET data=excluded.data",
                   (kind, value["id"], value["workspace"], json.dumps(value, ensure_ascii=False), value.get("created_at", now())))

    def put(self, kind, value):
        with self.connection(True) as db:
            self._put(db, kind, value)
        return value

    def get(self, kind, id, workspace):
        with self.connection() as db:
            row = db.execute("SELECT data FROM objects WHERE kind=? AND id=? AND workspace=?", (kind, id, workspace)).fetchone()
        if row is None:
            raise KeyError(f"{kind} not found")
        return json.loads(row[0])

    def list(self, kind, workspace, limit=200):
        with self.connection() as db:
            rows = db.execute("SELECT data FROM objects WHERE kind=? AND workspace=? ORDER BY created DESC LIMIT ?", (kind, workspace, limit)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def asset_versions(self, workspace, name):
        # Version assignment must not depend on the UI's 200-item listing limit.
        with self.connection() as db:
            rows = db.execute("SELECT data FROM objects WHERE kind='asset' AND workspace=? AND json_extract(data,'$.name')=?",
                              (workspace, name)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def mutate(self, kind, id, workspace, change: Callable):
        with self.connection(True) as db:
            row = db.execute("SELECT data FROM objects WHERE kind=? AND id=? AND workspace=?", (kind, id, workspace)).fetchone()
            if row is None:
                raise KeyError(f"{kind} not found")
            value = json.loads(row[0])
            change(value)
            value["revision"] = value.get("revision", 0) + 1
            value["updated_at"] = now()
            self._put(db, kind, value)
        return value

    def create_task(self, task, key=None):
        fingerprint = digest(task["request"])
        with self.connection(True) as db:
            if key:
                row = db.execute("SELECT * FROM requests WHERE workspace=? AND key=?", (task["workspace"], key)).fetchone()
                if row:
                    if row["fingerprint"] != fingerprint:
                        raise Conflict("Idempotency-Key 已用于不同请求")
                    return json.loads(db.execute("SELECT data FROM objects WHERE kind='task' AND id=?", (row["task_id"],)).fetchone()[0]), False
                db.execute("INSERT INTO requests VALUES(?,?,?,?)", (task["workspace"], key, task["id"], fingerprint))
            self._put(db, "task", task)
        return task, True

    def event(self, task_id, workspace, kind, **data):
        value = {"kind": kind, "at": now(), **data}
        with self.connection(True) as db:
            cur = db.execute("INSERT INTO events(task_id,workspace,data) VALUES(?,?,?)", (task_id, workspace, json.dumps(value, ensure_ascii=False)))
            value["seq"] = cur.lastrowid
        return value

    def events(self, task_id, workspace, after=0):
        with self.connection() as db:
            rows = db.execute("SELECT seq,data FROM events WHERE task_id=? AND workspace=? AND seq>? ORDER BY seq LIMIT 2000", (task_id, workspace, after)).fetchall()
        return [{**json.loads(r["data"]), "seq": r["seq"]} for r in rows]

    def interrupt_running(self):
        with self.connection(True) as db:
            rows = db.execute("SELECT data FROM objects WHERE kind='task'").fetchall()
            for row in rows:
                task = json.loads(row[0])
                if task["status"] in ("running", "queued"):
                    task.update(status="interrupted", error="服务重启，任务可恢复", updated_at=now())
                    self._put(db, "task", task)
            for row in db.execute("SELECT data FROM objects WHERE kind='evaluation'").fetchall():
                report = json.loads(row[0])
                if report["status"] == "running":
                    report.update(status="interrupted", error="服务重启，评测可重新运行")
                    self._put(db, "evaluation", report)

    def approved_write(self, task_id, workspace):
        """Commit approval-bound action and receipt atomically; replay returns receipt."""
        with self.connection(True) as db:
            row = db.execute("SELECT data FROM objects WHERE kind='task' AND id=? AND workspace=?", (task_id, workspace)).fetchone()
            if not row:
                raise KeyError("task not found")
            task = json.loads(row[0])
            action_hash = digest({"task_id": task_id, "workspace": workspace, "draft": task.get("draft")})
            if not task.get("draft") or task.get("approved_hash") != action_hash or task.get("approval_hash") != action_hash:
                raise PermissionError("approval_required_or_stale")
            receipt = db.execute("SELECT data FROM operations WHERE task_id=? AND action_hash=?", (task_id, action_hash)).fetchone()
            if receipt:
                return json.loads(receipt[0])
            if task["status"] != "running":
                raise Conflict("task_not_running")
            record = {"id": uid("record"), "workspace": workspace, "task_id": task_id, "action_hash": action_hash, **task["draft"], "created_at": now()}
            self._put(db, "record", record)
            db.execute("INSERT INTO operations VALUES(?,?,?)", (task_id, action_hash, json.dumps(record, ensure_ascii=False)))
            return record
