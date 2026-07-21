from __future__ import annotations

import os
import shlex
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

from pccp.briefing import render_briefing
from pccp.event_store import EventStore
from pccp.local_queue import LocalQueue
from pccp.projection import project
from pccp.sync import sync_once

WORKSPACE_ID = "ws_00000000000000000000000001"
READY_PROJECT_ID = "prj_00000000000000000000000001"
BLOCKED_PROJECT_ID = "prj_00000000000000000000000002"
AGENT_READY_PROJECT_ID = "prj_00000000000000000000000003"
HOST_STUDIO = "host_studio"
HOST_FIELD = "host_field"
BASE_TIME = datetime(2026, 7, 18, 9, 0, tzinfo=timezone.utc)


def _id(prefix: str, number: int) -> str:
    return f"{prefix}_{number:026d}"


def _draft(
    event_type: str,
    payload: dict[str, Any],
    *,
    project_id: str,
    session_id: str,
    host_id: str,
    number: int,
    human_review_required: bool = False,
    actor_id: str = "actor_codex-demo",
    actor_snapshot: dict[str, Any] | None = None,
    evidence_refs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "event_type": event_type,
        "workspace_id": WORKSPACE_ID,
        "project_id": project_id,
        "session_id": session_id,
        "host_id": host_id,
        "actor_id": actor_id,
        "actor_snapshot": actor_snapshot
        or {"type": "agent", "harness": "codex", "model": "gpt-5.6"},
        "occurred_at": (BASE_TIME + timedelta(minutes=number)).isoformat(),
        "idempotency_key": f"judge-demo:{host_id}:{project_id}:{number}",
        "payload": payload,
        "evidence_refs": evidence_refs or [],
        "supersedes": [],
        "confidence": "tested",
        "human_review_required": human_review_required,
    }


def _seed_ready_project(queue: LocalQueue) -> int:
    project_id = READY_PROJECT_ID
    session_id = _id("ses", 1)
    milestone_id = _id("mil", 1)
    completed_task_id = _id("tsk", 1)
    ready_task_id = _id("tsk", 2)
    decision_id = _id("dec", 1)
    request_id = _id("req", 1)
    project_event = queue.enqueue(
        _draft(
            "core.project.created",
            {
                "name": "Release Relay",
                "purpose": "Coordinate a release candidate across validation, review, and approval handoffs.",
                "stable_constraints": ["Use only deterministic local event projections."],
                "tags": ["fictional", "judge-demo"],
            },
            project_id=project_id,
            session_id=session_id,
            host_id=HOST_STUDIO,
            number=0,
        )
    ).event
    milestone_event = queue.enqueue(
        _draft(
            "core.milestone.started",
            {
                "milestone_id": milestone_id,
                "title": "Prepare release candidate",
                "objective": "Produce a reviewable Atlas 1.4 release candidate.",
                "acceptance_criteria": ["Candidate checklist is complete."],
            },
            project_id=project_id,
            session_id=session_id,
            host_id=HOST_STUDIO,
            number=1,
        )
    ).event
    completed_task_event = queue.enqueue(
        _draft(
            "core.task.created",
            {
                "task_id": completed_task_id,
                "milestone_id": milestone_id,
                "title": "Verify release fixture",
                "objective": "Check the Atlas 1.4 candidate against its recorded expectations.",
                "acceptance_criteria": [
                    "The fixture passes the deterministic validation checklist."
                ],
                "status": "active",
                "dependencies": [],
                "owner_type": "agent",
                "owner_id": "actor_codex-demo",
            },
            project_id=project_id,
            session_id=session_id,
            host_id=HOST_STUDIO,
            number=2,
            evidence_refs=[
                {
                    "evidence_id": _id("evd", 1),
                    "type": "file",
                    "location": "demo/release-fixture.json",
                    "description": "Atlas 1.4 release fixture",
                }
            ],
        )
    ).event
    completed_status_event = queue.enqueue(
        _draft(
            "core.task.status_changed",
            {
                "task_id": completed_task_id,
                "from_status": "active",
                "to_status": "completed",
                "reason": "The deterministic fixture checklist passed.",
                "blocked_by_request_ids": [],
            },
            project_id=project_id,
            session_id=session_id,
            host_id=HOST_STUDIO,
            number=3,
        )
    ).event
    proposal_event = queue.enqueue(
        _draft(
            "core.decision.proposed",
            {
                "decision_id": decision_id,
                "subject": "Release validation policy",
                "question": "How should release candidates cross the validation gate?",
                "decision": "Require deterministic checks before a focused human approval.",
                "rationale": [
                    "Automated checks make repeatable claims while the final release judgement remains human-owned.",
                    "The policy preserves a short judge path without weakening the review gate.",
                ],
                "alternatives_considered": [
                    {
                        "option": "Release immediately after generation",
                        "rejected_because": "Generation alone does not establish that the fixture meets its criteria.",
                    },
                    {
                        "option": "Use a manual-only checklist",
                        "rejected_because": "It would make repeated demonstrations less deterministic.",
                    },
                ],
                "consequences": [
                    "Every candidate carries deterministic validation evidence.",
                    "A human still decides whether to release it.",
                ],
                "reversibility": "easy",
            },
            project_id=project_id,
            session_id=session_id,
            host_id=HOST_STUDIO,
            number=4,
            evidence_refs=[
                {
                    "evidence_id": _id("evd", 2),
                    "type": "url",
                    "location": "https://example.invalid/control-surface/validation-policy",
                    "description": "Validation policy reference",
                }
            ],
        )
    ).event
    accepted_event = queue.enqueue(
        _draft(
            "core.decision.accepted",
            {
                "decision_id": decision_id,
                "proposal_event_id": proposal_event.event_id,
                "acceptance_basis": "The release lead selected the repeatable gate after reviewing its tradeoffs.",
            },
            project_id=project_id,
            session_id=session_id,
            host_id=HOST_STUDIO,
            number=5,
            actor_id="actor_release-lead",
            actor_snapshot={"type": "human"},
            evidence_refs=[
                {
                    "evidence_id": _id("evd", 3),
                    "type": "manual_note",
                    "location": "judge-demo/release-approval",
                    "description": "Approval record",
                }
            ],
        )
    ).event
    decision_event = queue.enqueue(
        _draft(
            "core.decision.required",
            {
                "request_id": request_id,
                "question": "Which release window should Atlas 1.4 target?",
                "options": [
                    {
                        "option": "Next maintenance window",
                        "benefits": ["Ships the validated changes promptly."],
                        "costs": ["Leaves less time for optional soak testing."],
                    },
                    {
                        "option": "Following maintenance window",
                        "benefits": ["Adds a longer soak period."],
                        "costs": ["Delays the release by one cycle."],
                    },
                ],
                "agent_recommendation": "Use the next window if the review packet remains clean.",
                "blocked_task_ids": [],
                "consequence_of_deferral": "Release scheduling remains uncertain.",
                "severity": "high",
            },
            project_id=project_id,
            session_id=session_id,
            host_id=HOST_STUDIO,
            number=6,
            human_review_required=True,
        )
    ).event
    finding_event = queue.enqueue(
        _draft(
            "core.finding.recorded",
            {
                "finding_id": _id("fnd", 1),
                "statement": "The review-packet task has no unmet dependencies.",
                "epistemic_status": "tested",
                "implications": ["The task is available as deterministic ready work."],
                "requires_follow_up": False,
            },
            project_id=project_id,
            session_id=session_id,
            host_id=HOST_STUDIO,
            number=7,
            evidence_refs=[
                {
                    "evidence_id": _id("evd", 4),
                    "type": "test",
                    "location": "surface judge-demo deterministic-validation",
                    "description": "Atlas 1.4 validation result",
                }
            ],
        )
    ).event
    queue.enqueue(
        _draft(
            "core.session.handoff",
            {
                "objective": "Prepare the Atlas 1.4 release workflow for re-entry.",
                "completed": [
                    "Validated the release fixture.",
                    "Recorded and accepted the validation policy.",
                ],
                "changes": [],
                "tests": [],
                "finding_event_ids": [finding_event.event_id],
                "attempt_event_ids": [],
                "decision_event_ids": [
                    proposal_event.event_id,
                    accepted_event.event_id,
                    decision_event.event_id,
                ],
                "task_event_ids": [
                    completed_task_event.event_id,
                    completed_status_event.event_id,
                ],
                "unresolved_questions": ["Which maintenance window should Atlas 1.4 target?"],
                "recommended_next_actions": ["Retrieve the deterministic project briefing."],
                "human_review_required": True,
            },
            project_id=project_event.project_id,
            session_id=session_id,
            host_id=milestone_event.host_id,
            number=8,
            human_review_required=True,
        )
    )

    second_session_id = _id("ses", 4)
    ready_task_event = queue.enqueue(
        _draft(
            "core.task.created",
            {
                "task_id": ready_task_id,
                "milestone_id": milestone_id,
                "title": "Assemble review packet",
                "objective": "Package the validated candidate for focused human review.",
                "acceptance_criteria": [
                    "The packet links the fixture, policy, and validation result."
                ],
                "status": "ready",
                "dependencies": [completed_task_id],
                "owner_type": "agent",
                "owner_id": "actor_codex-demo",
            },
            project_id=project_id,
            session_id=second_session_id,
            host_id=HOST_STUDIO,
            number=9,
        )
    ).event
    second_finding = queue.enqueue(
        _draft(
            "core.finding.recorded",
            {
                "finding_id": _id("fnd", 2),
                "statement": "The accepted policy and validation result are available to the review-packet task.",
                "epistemic_status": "tested",
                "implications": [
                    "An agent can assemble the packet without another policy decision."
                ],
                "requires_follow_up": False,
            },
            project_id=project_id,
            session_id=second_session_id,
            host_id=HOST_STUDIO,
            number=10,
        )
    ).event
    queue.enqueue(
        _draft(
            "core.session.handoff",
            {
                "objective": "Hand off packet assembly and the outstanding release-window choice.",
                "completed": [
                    "Confirmed the accepted policy and prepared agent-ready packet work."
                ],
                "changes": [],
                "tests": [],
                "finding_event_ids": [second_finding.event_id],
                "attempt_event_ids": [],
                "decision_event_ids": [decision_event.event_id],
                "task_event_ids": [ready_task_event.event_id],
                "unresolved_questions": ["Which maintenance window should Atlas 1.4 target?"],
                "recommended_next_actions": [
                    "Assemble the review packet, then request release-lead approval."
                ],
                "human_review_required": True,
            },
            project_id=project_id,
            session_id=second_session_id,
            host_id=HOST_STUDIO,
            number=11,
            human_review_required=True,
        )
    )
    queue.enqueue(
        _draft(
            "core.finding.recorded",
            {
                "finding_id": _id("fnd", 3),
                "statement": "No release-window selection has been recorded after the latest handoff.",
                "epistemic_status": "observed",
                "implications": ["The human gate remains the principal attention reason."],
                "requires_follow_up": True,
            },
            project_id=project_id,
            session_id=second_session_id,
            host_id=HOST_STUDIO,
            number=12,
        )
    )
    return 13


def _seed_blocked_project(queue: LocalQueue) -> int:
    project_id = BLOCKED_PROJECT_ID
    session_id = _id("ses", 2)
    milestone_id = _id("mil", 2)
    task_id = _id("tsk", 2)
    queue.enqueue(
        _draft(
            "core.project.created",
            {
                "name": "Schema Harbor",
                "purpose": "Stabilize a partner import without changing published event contracts.",
                "stable_constraints": ["Keep event contracts unchanged."],
                "tags": ["fictional", "judge-demo"],
            },
            project_id=project_id,
            session_id=session_id,
            host_id=HOST_FIELD,
            number=10,
        )
    )
    queue.enqueue(
        _draft(
            "core.milestone.started",
            {
                "milestone_id": milestone_id,
                "title": "Validate import boundary",
                "objective": "Confirm that the Northstar import remains contract-compatible.",
                "acceptance_criteria": ["The blocked precondition is resolved."],
            },
            project_id=project_id,
            session_id=session_id,
            host_id=HOST_FIELD,
            number=11,
        )
    )
    task_event = queue.enqueue(
        _draft(
            "core.task.created",
            {
                "task_id": task_id,
                "milestone_id": milestone_id,
                "title": "Run compatibility import",
                "objective": "Import the Northstar compatibility fixture.",
                "acceptance_criteria": ["The projected event set matches the source."],
                "status": "ready",
                "dependencies": [],
                "owner_type": "agent",
                "owner_id": "actor_codex-demo",
            },
            project_id=project_id,
            session_id=session_id,
            host_id=HOST_FIELD,
            number=12,
        )
    ).event
    attempt_event = queue.enqueue(
        _draft(
            "core.attempt.recorded",
            {
                "attempt_id": _id("att", 1),
                "objective": "Run the compatibility import before its fixture exists.",
                "method": "Checked the Northstar fixture location.",
                "result": "The prerequisite fixture was deliberately absent.",
                "outcome": "failed",
                "failure_reason": "The Northstar prerequisite fixture has not been created.",
                "conditions": ["Offline judge demonstration"],
                "retry_when": ["The Northstar fixture is available."],
            },
            project_id=project_id,
            session_id=session_id,
            host_id=HOST_FIELD,
            number=13,
        )
    ).event
    queue.enqueue(
        _draft(
            "core.task.status_changed",
            {
                "task_id": task_id,
                "from_status": "ready",
                "to_status": "blocked",
                "reason": "The required Northstar compatibility fixture is absent.",
                "blocked_by_request_ids": [],
            },
            project_id=project_id,
            session_id=session_id,
            host_id=HOST_FIELD,
            number=14,
        )
    )
    queue.enqueue(
        _draft(
            "core.session.handoff",
            {
                "objective": "Preserve the blocked Northstar import state.",
                "completed": ["Recorded the failed attempt and blocked task."],
                "changes": [],
                "tests": [],
                "finding_event_ids": [],
                "attempt_event_ids": [attempt_event.event_id],
                "decision_event_ids": [],
                "task_event_ids": [task_event.event_id],
                "unresolved_questions": [],
                "recommended_next_actions": ["Create the Northstar fixture before retrying."],
                "human_review_required": False,
            },
            project_id=project_id,
            session_id=session_id,
            host_id=HOST_FIELD,
            number=15,
        )
    )
    queue.enqueue(
        _draft(
            "core.finding.recorded",
            {
                "finding_id": _id("fnd", 4),
                "statement": "Retrying before the fixture exists would reproduce the same failure.",
                "epistemic_status": "observed",
                "implications": [
                    "Wait for the explicit retry condition before rerunning the import."
                ],
                "requires_follow_up": True,
            },
            project_id=project_id,
            session_id=session_id,
            host_id=HOST_FIELD,
            number=16,
        )
    )
    return 7


def _seed_agent_ready_project(queue: LocalQueue) -> int:
    project_id = AGENT_READY_PROJECT_ID
    session_id = _id("ses", 3)
    milestone_id = _id("mil", 3)
    completed_task_id = _id("tsk", 3)
    ready_task_id = _id("tsk", 4)
    queue.enqueue(
        _draft(
            "core.project.created",
            {
                "name": "Briefing Forge",
                "purpose": "Prepare reliable re-entry briefs for rotating engineering sessions.",
                "stable_constraints": ["Briefings must remain deterministic and evidence-linked."],
                "tags": ["fictional", "judge-demo"],
            },
            project_id=project_id,
            session_id=session_id,
            host_id=HOST_STUDIO,
            number=30,
        )
    )
    queue.enqueue(
        _draft(
            "core.milestone.started",
            {
                "milestone_id": milestone_id,
                "title": "Prepare re-entry brief",
                "objective": "Produce a deterministic briefing from the Meridian history.",
                "acceptance_criteria": ["A fresh agent retrieves the same briefing bytes."],
            },
            project_id=project_id,
            session_id=session_id,
            host_id=HOST_STUDIO,
            number=31,
        )
    )
    completed_task_event = queue.enqueue(
        _draft(
            "core.task.created",
            {
                "task_id": completed_task_id,
                "milestone_id": milestone_id,
                "title": "Capture structured history",
                "objective": "Record the Meridian project state as canonical events.",
                "acceptance_criteria": ["The local queue contains the complete seed history."],
                "status": "active",
                "dependencies": [],
                "owner_type": "agent",
                "owner_id": "actor_codex-demo",
            },
            project_id=project_id,
            session_id=session_id,
            host_id=HOST_STUDIO,
            number=32,
        )
    ).event
    completed_status_event = queue.enqueue(
        _draft(
            "core.task.status_changed",
            {
                "task_id": completed_task_id,
                "from_status": "active",
                "to_status": "completed",
                "reason": "The Meridian history was captured offline.",
                "blocked_by_request_ids": [],
            },
            project_id=project_id,
            session_id=session_id,
            host_id=HOST_STUDIO,
            number=33,
        )
    ).event
    ready_task_event = queue.enqueue(
        _draft(
            "core.task.created",
            {
                "task_id": ready_task_id,
                "milestone_id": milestone_id,
                "title": "Render deterministic briefing",
                "objective": "Render the fresh-context briefing from canonical state.",
                "acceptance_criteria": ["Repeated rendering produces identical bytes."],
                "status": "ready",
                "dependencies": [completed_task_id],
                "owner_type": "agent",
                "owner_id": "actor_codex-demo",
            },
            project_id=project_id,
            session_id=session_id,
            host_id=HOST_STUDIO,
            number=34,
        )
    ).event
    finding_event = queue.enqueue(
        _draft(
            "core.finding.recorded",
            {
                "finding_id": _id("fnd", 5),
                "statement": "The captured history contains every prerequisite for briefing generation.",
                "epistemic_status": "tested",
                "implications": ["The next task is executable by an agent."],
                "requires_follow_up": False,
            },
            project_id=project_id,
            session_id=session_id,
            host_id=HOST_STUDIO,
            number=35,
        )
    ).event
    queue.enqueue(
        _draft(
            "core.session.handoff",
            {
                "objective": "Continue with deterministic briefing generation.",
                "completed": ["Captured the complete Meridian history offline."],
                "changes": [],
                "tests": [],
                "finding_event_ids": [finding_event.event_id],
                "attempt_event_ids": [],
                "decision_event_ids": [],
                "task_event_ids": [
                    completed_task_event.event_id,
                    completed_status_event.event_id,
                    ready_task_event.event_id,
                ],
                "unresolved_questions": [],
                "recommended_next_actions": ["Render and compare the deterministic briefing."],
                "human_review_required": False,
            },
            project_id=project_id,
            session_id=session_id,
            host_id=HOST_STUDIO,
            number=36,
        )
    )
    return 7


@dataclass(frozen=True)
class DemoResult:
    output_dir: Path
    display_output_dir: Path
    central_db: Path
    briefing_path: Path
    studio_pending_offline: int
    field_pending_offline: int
    accepted_before_lost_ack: int
    duplicate_replay_count: int
    field_accepted_count: int
    fresh_context_project_id: str

    def lines(self) -> list[str]:
        display_central_db = self.display_output_dir / "central.sqlite"
        display_briefing = self.display_output_dir / "fresh-context-briefing.txt"
        command = shlex.join(
            [
                "uv",
                "run",
                "surface",
                "serve",
                "--central-db",
                str(display_central_db),
                "--demo-mode",
            ]
        )
        return [
            "Control Surface judge demo seeded.",
            f"Offline capture: {HOST_STUDIO}={self.studio_pending_offline} pending; {HOST_FIELD}={self.field_pending_offline} pending.",
            f"Lost acknowledgement: central accepted {self.accepted_before_lost_ack}; {HOST_STUDIO} stayed pending.",
            f"Duplicate-safe replay: {self.duplicate_replay_count} duplicate events acknowledged.",
            f"Second host sync: {self.field_accepted_count} events accepted.",
            f"Deterministic fresh-context briefing retrieved for {self.fresh_context_project_id} and written to {display_briefing}.",
            f"Next command: {command}",
        ]


def run_judge_demo(output_dir: Path) -> DemoResult:
    display_output_dir = Path(os.path.relpath(output_dir.resolve(), Path.cwd()))
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    central_db = output_dir / "central.sqlite"
    studio_db = output_dir / "relay-studio.sqlite"
    field_db = output_dir / "relay-field.sqlite"
    briefing_path = output_dir / "fresh-context-briefing.txt"
    known_outputs = (central_db, studio_db, field_db, briefing_path)
    existing = [path.name for path in known_outputs if path.exists()]
    if existing:
        names = ", ".join(existing)
        raise FileExistsError(f"judge demo output already exists: {names}")

    fixed_now = lambda: BASE_TIME  # noqa: E731
    studio = LocalQueue(studio_db, now=fixed_now)
    field = LocalQueue(field_db, now=fixed_now)
    deterministic_event_ids = [_id("evt", number) for number in range(1, 28)]
    with patch("pccp.local_queue.new_id", side_effect=deterministic_event_ids):
        _seed_ready_project(studio)
        _seed_agent_ready_project(studio)
        _seed_blocked_project(field)
    studio_pending = studio.status()["counts"]["pending"]
    field_pending = field.status()["counts"]["pending"]
    store = EventStore(central_db)

    accepted_before_ack: list[dict[str, str]] = []

    def lose_acknowledgement(payload: list[dict[str, Any]]) -> list[dict[str, str]]:
        accepted_before_ack.extend(store.ingest_batch(payload))
        raise ConnectionError("synthetic acknowledgement loss")

    try:
        sync_once(studio, transport=lose_acknowledgement)
    except ConnectionError:
        pass
    else:
        raise RuntimeError("synthetic lost acknowledgement was not exercised")
    if studio.status()["counts"]["pending"] != studio_pending:
        raise RuntimeError("lost acknowledgement did not preserve pending events")

    replay = sync_once(studio, transport=store.ingest_batch)
    field_sync = sync_once(field, transport=store.ingest_batch)
    duplicate_count = sum(result["status"] == "duplicate" for result in replay["results"])
    field_accepted_count = sum(result["status"] == "accepted" for result in field_sync["results"])
    fresh_store = EventStore(central_db)
    briefing = render_briefing(
        project(fresh_store.events_for_project(READY_PROJECT_ID), READY_PROJECT_ID)
    )
    briefing_path.write_text(briefing, encoding="utf-8")
    return DemoResult(
        output_dir=output_dir,
        display_output_dir=display_output_dir,
        central_db=central_db,
        briefing_path=briefing_path,
        studio_pending_offline=studio_pending,
        field_pending_offline=field_pending,
        accepted_before_lost_ack=sum(
            result["status"] == "accepted" for result in accepted_before_ack
        ),
        duplicate_replay_count=duplicate_count,
        field_accepted_count=field_accepted_count,
        fresh_context_project_id=READY_PROJECT_ID,
    )
