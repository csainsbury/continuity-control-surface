from __future__ import annotations

from pathlib import Path

from .canonical import canonical_text
from .domain import CanonicalEvent, validate_event
from .errors import IdentityConflict, ValidationFailure
from .event_store import EventStore
from .sqlite import connect


def export_jsonl(store: EventStore, output: str | Path) -> int:
    events = store.all_events()
    text = "".join(canonical_text(event) + "\n" for event in events)
    Path(output).write_text(text, encoding="utf-8")
    return len(events)


def read_validated(path: str | Path) -> list[CanonicalEvent]:
    events: list[CanonicalEvent] = []
    seen_ids: set[str] = set()
    for line_number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            event = validate_event(__import__("json").loads(line))
        except Exception as exc:
            raise ValidationFailure(f"invalid JSONL event at line {line_number}") from exc
        if event.event_id in seen_ids:
            raise IdentityConflict(f"duplicate event identity at line {line_number}")
        seen_ids.add(event.event_id)
        events.append(event)
    return events


def import_jsonl(store: EventStore, source: str | Path, apply: bool = False) -> dict[str, int]:
    events = read_validated(source)
    if not apply:
        return {"validated": len(events), "applied": 0}
    with connect(store.path) as db:
        db.execute("BEGIN IMMEDIATE")
        results = [store.ingest(event, db=db) for event in events]
        conflicts = [result for result in results if result.status not in {"accepted", "duplicate"}]
        if conflicts:
            db.rollback()
            raise IdentityConflict("JSONL import conflicts with target store")
        db.commit()
    return {
        "validated": len(events),
        "applied": sum(result.status == "accepted" for result in results),
    }
