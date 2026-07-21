from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .canonical import canonical_text, sha256
from .domain import CanonicalEvent, EventDraft, validate_draft
from .errors import IdentityConflict
from .ids import new_id
from .sqlite import connect


@dataclass(frozen=True)
class EnqueueResult:
    status: str
    event: CanonicalEvent


class LocalQueue:
    def __init__(self, path: str | Path, now: Callable[[], datetime] | None = None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.now = now or (lambda: datetime.now(timezone.utc))
        self._initialise()

    def _initialise(self) -> None:
        with connect(self.path) as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS relay_state (
                    workspace_id TEXT NOT NULL,
                    host_id TEXT NOT NULL,
                    next_host_sequence INTEGER NOT NULL CHECK(next_host_sequence > 0),
                    PRIMARY KEY(workspace_id, host_id)
                );
                CREATE TABLE IF NOT EXISTS local_events (
                    event_id TEXT PRIMARY KEY,
                    workspace_id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    host_id TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    host_sequence INTEGER NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    draft_fingerprint TEXT NOT NULL,
                    canonical_sha256 TEXT NOT NULL,
                    canonical_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(workspace_id, host_id, host_sequence),
                    UNIQUE(workspace_id, host_id, actor_id, idempotency_key)
                );
                CREATE TABLE IF NOT EXISTS local_delivery (
                    event_id TEXT PRIMARY KEY REFERENCES local_events(event_id),
                    state TEXT NOT NULL CHECK(state IN ('pending','acknowledged','rejected')),
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    last_attempt_at TEXT,
                    acknowledged_at TEXT,
                    rejection_code TEXT,
                    rejection_detail TEXT
                );
                CREATE TABLE IF NOT EXISTS sync_attempts (
                    attempt_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at TEXT NOT NULL,
                    ended_at TEXT,
                    event_ids_json TEXT NOT NULL,
                    outcome TEXT,
                    detail TEXT
                );
                CREATE TRIGGER IF NOT EXISTS local_events_no_update
                BEFORE UPDATE ON local_events BEGIN SELECT RAISE(ABORT, 'immutable local event'); END;
                CREATE TRIGGER IF NOT EXISTS local_events_no_delete
                BEFORE DELETE ON local_events BEGIN SELECT RAISE(ABORT, 'immutable local event'); END;
                CREATE TRIGGER IF NOT EXISTS delivery_monotonic
                BEFORE UPDATE OF state ON local_delivery
                WHEN OLD.state != 'pending' AND NEW.state != OLD.state
                BEGIN SELECT RAISE(ABORT, 'delivery state is terminal'); END;
                """
            )

    def enqueue(self, raw: Any) -> EnqueueResult:
        serialisable = raw.model_dump(mode="json") if isinstance(raw, EventDraft) else raw
        draft = validate_draft(serialisable)
        fingerprint = sha256(draft)
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                """SELECT e.canonical_json, e.draft_fingerprint
                   FROM local_events e
                   WHERE e.workspace_id=? AND e.host_id=? AND e.actor_id=? AND e.idempotency_key=?""",
                (draft.workspace_id, draft.host_id, draft.actor_id, draft.idempotency_key),
            ).fetchone()
            if existing:
                if existing["draft_fingerprint"] != fingerprint:
                    db.rollback()
                    raise IdentityConflict("idempotency key reused with different content")
                event = CanonicalEvent.model_validate_json(existing["canonical_json"])
                db.commit()
                return EnqueueResult("duplicate", event)

            state = db.execute(
                "SELECT next_host_sequence FROM relay_state WHERE workspace_id=? AND host_id=?",
                (draft.workspace_id, draft.host_id),
            ).fetchone()
            sequence = int(state["next_host_sequence"]) if state else 1
            if state:
                db.execute(
                    "UPDATE relay_state SET next_host_sequence=? WHERE workspace_id=? AND host_id=?",
                    (sequence + 1, draft.workspace_id, draft.host_id),
                )
            else:
                db.execute(
                    "INSERT INTO relay_state(workspace_id,host_id,next_host_sequence) VALUES(?,?,?)",
                    (draft.workspace_id, draft.host_id, 2),
                )
            event = CanonicalEvent.model_validate(
                {
                    **draft.model_dump(mode="json"),
                    "event_id": new_id("evt"),
                    "recorded_at": self.now(),
                    "host_sequence": sequence,
                }
            )
            encoded = canonical_text(event)
            db.execute(
                """INSERT INTO local_events(
                       event_id,workspace_id,project_id,host_id,actor_id,host_sequence,
                       idempotency_key,draft_fingerprint,canonical_sha256,canonical_json,created_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    event.event_id,
                    event.workspace_id,
                    event.project_id,
                    event.host_id,
                    event.actor_id,
                    event.host_sequence,
                    event.idempotency_key,
                    fingerprint,
                    event.content_hash(),
                    encoded,
                    self.now().isoformat(),
                ),
            )
            db.execute(
                "INSERT INTO local_delivery(event_id,state) VALUES(?, 'pending')", (event.event_id,)
            )
            db.commit()
            return EnqueueResult("accepted", event)

    def pending(self, limit: int = 100, max_bytes: int = 1024 * 1024) -> list[CanonicalEvent]:
        events: list[CanonicalEvent] = []
        total = 2
        with connect(self.path) as db:
            rows = db.execute(
                """SELECT e.canonical_json FROM local_events e JOIN local_delivery d USING(event_id)
                   WHERE d.state='pending' ORDER BY e.host_id,e.host_sequence,e.event_id LIMIT ?""",
                (limit,),
            ).fetchall()
        for row in rows:
            size = len(row["canonical_json"].encode("utf-8")) + 1
            if events and total + size > max_bytes:
                break
            if total + size > max_bytes:
                raise ValueError("single event exceeds batch size")
            events.append(CanonicalEvent.model_validate_json(row["canonical_json"]))
            total += size
        return events

    def begin_attempt(self, event_ids: list[str]) -> int:
        with connect(self.path) as db:
            cursor = db.execute(
                "INSERT INTO sync_attempts(started_at,event_ids_json) VALUES(?,?)",
                (self.now().isoformat(), json.dumps(event_ids)),
            )
            db.execute(
                f"UPDATE local_delivery SET attempt_count=attempt_count+1,last_attempt_at=? WHERE event_id IN ({','.join('?' for _ in event_ids)})",
                (self.now().isoformat(), *event_ids),
            ) if event_ids else None
            return int(cursor.lastrowid)

    def apply_results(self, attempt_id: int, results: list[dict[str, str]]) -> None:
        now = self.now().isoformat()
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            attempt = db.execute(
                "SELECT event_ids_json FROM sync_attempts WHERE attempt_id=?", (attempt_id,)
            ).fetchone()
            if attempt is None:
                db.rollback()
                raise ValueError("unknown sync attempt")
            expected = json.loads(attempt["event_ids_json"])
            received = [result.get("event_id") for result in results]
            if len(received) != len(set(received)) or set(received) != set(expected):
                db.rollback()
                raise ValueError("sync results do not match attempted events")
            for result in results:
                event_id = result["event_id"]
                status = result["status"]
                if status in {"accepted", "duplicate"}:
                    db.execute(
                        "UPDATE local_delivery SET state='acknowledged',acknowledged_at=? WHERE event_id=? AND state='pending'",
                        (now, event_id),
                    )
                elif status in {"rejected", "conflict"}:
                    candidate_code = result.get("code", status)
                    rejection_code = (
                        candidate_code
                        if re.fullmatch(r"[a-z0-9_]{1,80}", candidate_code)
                        else status
                    )
                    db.execute(
                        """UPDATE local_delivery SET state='rejected',rejection_code=?,rejection_detail=?
                           WHERE event_id=? AND state='pending'""",
                        (rejection_code, "central rejection", event_id),
                    )
                else:
                    db.rollback()
                    raise ValueError("unknown sync result status")
            db.execute(
                "UPDATE sync_attempts SET ended_at=?,outcome='completed' WHERE attempt_id=?",
                (now, attempt_id),
            )
            db.commit()

    def finish_failed_attempt(self, attempt_id: int, detail: str = "transport failure") -> None:
        with connect(self.path) as db:
            db.execute(
                "UPDATE sync_attempts SET ended_at=?,outcome='failed',detail=? WHERE attempt_id=?",
                (self.now().isoformat(), detail[:500], attempt_id),
            )

    def status(self) -> dict[str, Any]:
        with connect(self.path) as db:
            counts = {
                row["state"]: row["n"]
                for row in db.execute("SELECT state,COUNT(*) n FROM local_delivery GROUP BY state")
            }
            rejected = [
                dict(row)
                for row in db.execute(
                    "SELECT event_id,rejection_code,rejection_detail FROM local_delivery WHERE state='rejected' ORDER BY event_id"
                )
            ]
        return {
            "counts": {
                name: counts.get(name, 0) for name in ("pending", "acknowledged", "rejected")
            },
            "rejected": rejected,
        }
