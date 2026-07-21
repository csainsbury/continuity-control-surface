from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .canonical import canonical_text
from .domain import CanonicalEvent, validate_event
from .ids import valid_id
from .sqlite import connect


@dataclass(frozen=True)
class IngestResult:
    event_id: str
    status: str
    code: str | None = None
    reason: str | None = None
    canonical_event_id: str | None = None

    def as_dict(self) -> dict[str, str]:
        return {
            key: value
            for key, value in {
                "event_id": self.event_id,
                "status": self.status,
                "code": self.code,
                "reason": self.reason,
                "canonical_event_id": self.canonical_event_id,
            }.items()
            if value is not None
        }


class EventStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialise()

    def _initialise(self) -> None:
        with connect(self.path) as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS events (
                    ingest_seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT NOT NULL UNIQUE,
                    workspace_id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    host_id TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    host_sequence INTEGER NOT NULL,
                    event_type TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    recorded_at TEXT NOT NULL,
                    draft_fingerprint TEXT NOT NULL,
                    canonical_sha256 TEXT NOT NULL,
                    canonical_json TEXT NOT NULL,
                    received_at TEXT NOT NULL,
                    UNIQUE(workspace_id,host_id,host_sequence),
                    UNIQUE(workspace_id,host_id,actor_id,idempotency_key)
                );
                CREATE TRIGGER IF NOT EXISTS events_no_update
                BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT, 'immutable canonical event'); END;
                CREATE TRIGGER IF NOT EXISTS events_no_delete
                BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT, 'immutable canonical event'); END;
                """
            )

    @staticmethod
    def _validation_rejection(raw: Any) -> IngestResult:
        candidate = raw.get("event_id") if isinstance(raw, dict) else None
        event_id = (
            candidate if isinstance(candidate, str) and valid_id(candidate, "evt") else "invalid"
        )
        return IngestResult(event_id, "rejected", "validation_error", "event failed validation")

    def _ingest_locked(self, event: CanonicalEvent, connection) -> IngestResult:
        event_hash = event.content_hash()
        draft_hash = event.draft_fingerprint()
        by_event = connection.execute(
            "SELECT * FROM events WHERE event_id=?", (event.event_id,)
        ).fetchone()
        by_scope = connection.execute(
            """SELECT * FROM events WHERE workspace_id=? AND host_id=?
               AND actor_id=? AND idempotency_key=?""",
            (event.workspace_id, event.host_id, event.actor_id, event.idempotency_key),
        ).fetchone()
        by_sequence = connection.execute(
            "SELECT * FROM events WHERE workspace_id=? AND host_id=? AND host_sequence=?",
            (event.workspace_id, event.host_id, event.host_sequence),
        ).fetchone()

        if by_event and by_event["canonical_sha256"] != event_hash:
            return IngestResult(
                event.event_id,
                "conflict",
                "event_id_conflict",
                "event identity has different content",
            )
        if by_scope and by_scope["draft_fingerprint"] != draft_hash:
            return IngestResult(
                event.event_id,
                "conflict",
                "idempotency_conflict",
                "idempotency identity has different content",
            )
        if by_sequence and by_sequence["canonical_sha256"] != event_hash:
            return IngestResult(
                event.event_id,
                "conflict",
                "host_sequence_conflict",
                "host sequence has different content",
            )
        duplicate = by_event or by_scope or by_sequence
        if duplicate:
            return IngestResult(
                event.event_id,
                "duplicate",
                canonical_event_id=duplicate["event_id"],
            )

        connection.execute(
            """INSERT INTO events(event_id,workspace_id,project_id,host_id,actor_id,host_sequence,
               event_type,idempotency_key,occurred_at,recorded_at,draft_fingerprint,canonical_sha256,
               canonical_json,received_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                event.event_id,
                event.workspace_id,
                event.project_id,
                event.host_id,
                event.actor_id,
                event.host_sequence,
                event.event_type,
                event.idempotency_key,
                event.occurred_at.isoformat(),
                event.recorded_at.isoformat(),
                draft_hash,
                event_hash,
                canonical_text(event),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        return IngestResult(event.event_id, "accepted", canonical_event_id=event.event_id)

    def ingest(self, raw: Any, db=None) -> IngestResult:
        try:
            serialisable = raw.model_dump(mode="json") if isinstance(raw, CanonicalEvent) else raw
            event = validate_event(serialisable)
        except Exception:
            return self._validation_rejection(raw)
        own = db is None
        connection = db or connect(self.path)
        try:
            if own:
                connection.execute("BEGIN IMMEDIATE")
            result = self._ingest_locked(event, connection)
            if own:
                connection.commit()
            return result
        except Exception:
            if own:
                connection.rollback()
            raise
        finally:
            if own:
                connection.close()

    def ingest_batch(self, raw_events: list[Any]) -> list[dict[str, str]]:
        if len(raw_events) > 100:
            return [
                IngestResult(
                    "invalid", "rejected", "batch_too_large", "maximum 100 events"
                ).as_dict()
            ]
        results: list[dict[str, str]] = []
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            for raw in raw_events:
                db.execute("SAVEPOINT event_ingest")
                result = self.ingest(raw, db=db)
                if result.status == "accepted":
                    db.execute("RELEASE event_ingest")
                else:
                    db.execute("ROLLBACK TO event_ingest")
                    db.execute("RELEASE event_ingest")
                results.append(result.as_dict())
            db.commit()
        return results

    def events_for_project(self, project_id: str) -> list[CanonicalEvent]:
        with connect(self.path) as db:
            rows = db.execute(
                """SELECT canonical_json FROM events WHERE project_id=?
                   ORDER BY occurred_at,host_id,host_sequence,event_id""",
                (project_id,),
            ).fetchall()
        return [CanonicalEvent.model_validate_json(row["canonical_json"]) for row in rows]

    def all_events(self) -> list[CanonicalEvent]:
        with connect(self.path) as db:
            rows = db.execute(
                "SELECT canonical_json FROM events ORDER BY workspace_id,project_id,occurred_at,host_id,host_sequence,event_id"
            ).fetchall()
        return [CanonicalEvent.model_validate_json(row["canonical_json"]) for row in rows]

    def count(self) -> int:
        with connect(self.path) as db:
            return int(db.execute("SELECT COUNT(*) FROM events").fetchone()[0])
