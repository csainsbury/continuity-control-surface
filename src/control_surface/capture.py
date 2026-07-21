from __future__ import annotations

import argparse
import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pccp.domain import EventDraft, validate_draft
from pccp.ids import new_id
from pccp.local_queue import EnqueueResult, LocalQueue

ACTOR_TYPES = ("human", "agent", "system")
CONFIDENCE_VALUES = (
    "asserted",
    "observed",
    "tested",
    "accepted",
    "validated",
    "provisional",
    "superseded",
)
EPISTEMIC_STATUSES = ("asserted", "observed", "tested", "accepted", "validated", "superseded")
ATTEMPT_OUTCOMES = ("succeeded", "failed", "inconclusive")

CONTEXT_ENV = {
    "relay_db": "CONTROL_SURFACE_RELAY_DB",
    "workspace_id": "CONTROL_SURFACE_WORKSPACE_ID",
    "project_id": "CONTROL_SURFACE_PROJECT_ID",
    "session_id": "CONTROL_SURFACE_SESSION_ID",
    "host_id": "CONTROL_SURFACE_HOST_ID",
    "actor_id": "CONTROL_SURFACE_ACTOR_ID",
    "actor_type": "CONTROL_SURFACE_ACTOR_TYPE",
    "harness": "CONTROL_SURFACE_HARNESS",
    "model": "CONTROL_SURFACE_MODEL",
    "confidence": "CONTROL_SURFACE_CONFIDENCE",
    "occurred_at": "CONTROL_SURFACE_OCCURRED_AT",
    "idempotency_key": "CONTROL_SURFACE_IDEMPOTENCY_KEY",
}

CONTEXT_DEFAULTS = {
    "actor_type": "agent",
    "harness": "codex",
    "model": "gpt-5.6-sol",
    "confidence": "asserted",
}

REQUIRED_CONTEXT = (
    "relay_db",
    "workspace_id",
    "project_id",
    "session_id",
    "host_id",
    "actor_id",
)


@dataclass(frozen=True)
class CaptureContext:
    relay_db: Path
    workspace_id: str
    project_id: str
    session_id: str
    host_id: str
    actor_id: str
    actor_type: str
    harness: str | None
    model: str | None
    confidence: str
    occurred_at: str
    idempotency_key: str


def add_capture_context_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument("--relay-db", type=Path)
    command.add_argument("--workspace-id")
    command.add_argument("--project-id")
    command.add_argument("--session-id")
    command.add_argument("--host-id")
    command.add_argument("--actor-id")
    command.add_argument("--actor-type", choices=ACTOR_TYPES)
    command.add_argument("--harness")
    command.add_argument("--model")
    command.add_argument("--confidence", choices=CONFIDENCE_VALUES)
    command.add_argument("--occurred-at")
    command.add_argument("--idempotency-key")
    command.add_argument(
        "--evidence",
        action="append",
        default=[],
        nargs=3,
        metavar=("TYPE", "LOCATION", "DESCRIPTION"),
    )


def _context_value(args: argparse.Namespace, name: str) -> Any:
    explicit = getattr(args, name, None)
    if explicit is not None:
        return explicit
    environment = os.environ.get(CONTEXT_ENV[name])
    if environment is not None:
        return environment
    return CONTEXT_DEFAULTS.get(name)


def resolve_capture_context(args: argparse.Namespace, event_type: str) -> CaptureContext:
    values = {name: _context_value(args, name) for name in CONTEXT_ENV}
    missing = [
        f"--{name.replace('_', '-')} or {CONTEXT_ENV[name]}"
        for name in REQUIRED_CONTEXT
        if values[name] is None
    ]
    if missing:
        raise ValueError("missing capture context: " + ", ".join(missing))
    occurred_at = values["occurred_at"] or datetime.now(timezone.utc).isoformat()
    idempotency_key = values["idempotency_key"] or (f"surface:{event_type}:{uuid.uuid4().hex}")
    return CaptureContext(
        relay_db=Path(values["relay_db"]),
        workspace_id=values["workspace_id"],
        project_id=values["project_id"],
        session_id=values["session_id"],
        host_id=values["host_id"],
        actor_id=values["actor_id"],
        actor_type=values["actor_type"],
        harness=values["harness"],
        model=values["model"],
        confidence=values["confidence"],
        occurred_at=occurred_at,
        idempotency_key=idempotency_key,
    )


def _evidence(values: list[list[str]]) -> list[dict[str, Any]]:
    return [
        {
            "evidence_id": new_id("evd"),
            "type": evidence_type,
            "location": location,
            "description": description,
        }
        for evidence_type, location, description in values
    ]


def _draft(
    context: CaptureContext,
    event_type: str,
    payload: dict[str, Any],
    evidence: list[list[str]],
    *,
    human_review_required: bool = False,
) -> EventDraft:
    return validate_draft(
        {
            "schema_version": 1,
            "event_type": event_type,
            "workspace_id": context.workspace_id,
            "project_id": context.project_id,
            "session_id": context.session_id,
            "host_id": context.host_id,
            "actor_id": context.actor_id,
            "actor_snapshot": {
                "type": context.actor_type,
                "harness": context.harness,
                "model": context.model,
            },
            "occurred_at": context.occurred_at,
            "idempotency_key": context.idempotency_key,
            "payload": payload,
            "evidence_refs": _evidence(evidence),
            "supersedes": [],
            "confidence": context.confidence,
            "human_review_required": human_review_required,
        }
    )


def record_from_args(args: argparse.Namespace) -> tuple[CaptureContext, EnqueueResult]:
    event_type = {
        "record-finding": "core.finding.recorded",
        "record-attempt": "core.attempt.recorded",
        "record-handoff": "core.session.handoff",
    }[args.command]
    context = resolve_capture_context(args, event_type)
    human_review_required = False
    if args.command == "record-finding":
        payload = {
            "finding_id": new_id("fnd"),
            "statement": args.statement,
            "epistemic_status": args.epistemic_status,
            "implications": args.implication,
            "requires_follow_up": args.requires_follow_up,
        }
    elif args.command == "record-attempt":
        if args.outcome == "failed" and not args.failure_reason:
            raise ValueError("--failure-reason is required when --outcome failed")
        payload = {
            "attempt_id": new_id("att"),
            "objective": args.objective,
            "method": args.method,
            "result": args.result,
            "outcome": args.outcome,
            "failure_reason": args.failure_reason,
            "conditions": args.condition,
            "retry_when": args.retry_when,
        }
    else:
        human_review_required = args.human_review_required
        payload = {
            "objective": args.objective,
            "completed": args.completed,
            "changes": [],
            "tests": [],
            "finding_event_ids": args.finding_event,
            "attempt_event_ids": args.attempt_event,
            "decision_event_ids": args.decision_event,
            "task_event_ids": args.task_event,
            "unresolved_questions": args.unresolved_question,
            "recommended_next_actions": args.next_action,
            "human_review_required": human_review_required,
        }
    draft = _draft(
        context,
        event_type,
        payload,
        args.evidence,
        human_review_required=human_review_required,
    )
    return context, LocalQueue(context.relay_db).enqueue(draft)


def capture_output(context: CaptureContext, result: EnqueueResult) -> list[str]:
    relay_display = Path(os.path.relpath(context.relay_db.resolve(), Path.cwd()))
    queue_state = "pending" if result.status == "accepted" else "existing event unchanged"
    return [
        f"Recorded {result.event.event_type} {result.event.event_id}.",
        f"Queue state: {queue_state}.",
        f"Relay: {relay_display}",
        "Synchronization: not attempted; run surface sync-once explicitly.",
    ]
