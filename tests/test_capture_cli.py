from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

from control_surface.capture import CONTEXT_ENV
from pccp.ids import new_id, valid_id
from pccp.local_queue import LocalQueue


def _context(tmp_path: Path) -> tuple[dict[str, str], dict[str, str]]:
    values = {
        "relay_db": str(tmp_path / "relay.sqlite"),
        "workspace_id": new_id("ws"),
        "project_id": new_id("prj"),
        "session_id": new_id("ses"),
        "host_id": "host_capture-test",
        "actor_id": "actor_capture-test",
        "actor_type": "agent",
        "harness": "codex",
        "model": "gpt-5.6-sol",
        "confidence": "tested",
    }
    environment = os.environ.copy()
    environment.update({CONTEXT_ENV[name]: value for name, value in values.items()})
    return values, environment


def _run(
    command: list[str],
    *,
    environment: dict[str, str],
    cwd: Path,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "control_surface.cli", *command],
        cwd=cwd,
        env=environment,
        check=check,
        capture_output=True,
        text=True,
    )


def test_record_finding_uses_environment_and_repeatable_evidence(tmp_path: Path):
    values, environment = _context(tmp_path)
    completed = _run(
        [
            "record-finding",
            "--statement",
            "The archive omitted the Explorer module.",
            "--epistemic-status",
            "tested",
            "--implication",
            "Commit the reviewed checkpoint.",
            "--implication",
            "Verify the archive contents.",
            "--requires-follow-up",
            "--evidence",
            "test",
            "git archive HEAD",
            "Archive inspection",
            "--evidence",
            "manual_note",
            "checkpoint-review",
            "Review verdict",
            "--occurred-at",
            "2026-07-18T12:00:00+00:00",
        ],
        environment=environment,
        cwd=tmp_path,
    )

    event = LocalQueue(values["relay_db"]).pending()[0]
    assert event.event_type == "core.finding.recorded"
    assert valid_id(event.payload["finding_id"], "fnd")
    assert event.payload["implications"] == [
        "Commit the reviewed checkpoint.",
        "Verify the archive contents.",
    ]
    assert event.payload["requires_follow_up"] is True
    assert [item.type for item in event.evidence_refs] == ["test", "manual_note"]
    assert all(valid_id(item.evidence_id, "evd") for item in event.evidence_refs)
    assert event.occurred_at.isoformat() == "2026-07-18T12:00:00+00:00"
    assert event.idempotency_key.startswith("surface:core.finding.recorded:")
    assert "Queue state: pending." in completed.stdout
    assert "Relay: relay.sqlite" in completed.stdout
    assert "Synchronization: not attempted" in completed.stdout
    assert "synchronized" not in completed.stdout.lower()


def test_record_attempt_enforces_failure_reason_and_captures_retry_conditions(
    tmp_path: Path,
):
    values, environment = _context(tmp_path)
    missing_reason = _run(
        [
            "record-attempt",
            "--objective",
            "Export before checkpointing",
            "--method",
            "Run git archive HEAD",
            "--result",
            "The Explorer was absent",
            "--outcome",
            "failed",
        ],
        environment=environment,
        cwd=tmp_path,
        check=False,
    )
    assert missing_reason.returncode != 0
    assert missing_reason.stderr.strip() == ("--failure-reason is required when --outcome failed")
    assert not Path(values["relay_db"]).exists()

    completed = _run(
        [
            "record-attempt",
            "--objective",
            "Export before checkpointing",
            "--method",
            "Run git archive HEAD",
            "--result",
            "The Explorer was absent",
            "--outcome",
            "failed",
            "--failure-reason",
            "git archive includes committed files only",
            "--condition",
            "Explorer files are untracked",
            "--retry-when",
            "The reviewed checkpoint is committed",
            "--idempotency-key",
            "controlled-export-retry",
        ],
        environment=environment,
        cwd=tmp_path,
    )
    event = LocalQueue(values["relay_db"]).pending()[0]
    assert valid_id(event.payload["attempt_id"], "att")
    assert event.payload["failure_reason"] == "git archive includes committed files only"
    assert event.payload["conditions"] == ["Explorer files are untracked"]
    assert event.payload["retry_when"] == ["The reviewed checkpoint is committed"]
    assert event.idempotency_key == "controlled-export-retry"
    assert "core.attempt.recorded" in completed.stdout


def test_record_handoff_captures_sparse_lists_and_event_references(tmp_path: Path):
    values, environment = _context(tmp_path)
    finding_event = new_id("evt")
    attempt_event = new_id("evt")
    decision_event = new_id("evt")
    task_event = new_id("evt")
    completed = _run(
        [
            "record-handoff",
            "--objective",
            "Prepare measured re-entry",
            "--completed",
            "Implemented semantic capture",
            "--completed",
            "Checkpointed the Explorer",
            "--unresolved-question",
            "What does the trial show?",
            "--next-action",
            "Run the fixed evaluation",
            "--human-review-required",
            "--finding-event",
            finding_event,
            "--attempt-event",
            attempt_event,
            "--decision-event",
            decision_event,
            "--task-event",
            task_event,
        ],
        environment=environment,
        cwd=tmp_path,
    )
    event = LocalQueue(values["relay_db"]).pending()[0]
    assert event.payload["completed"] == [
        "Implemented semantic capture",
        "Checkpointed the Explorer",
    ]
    assert event.payload["unresolved_questions"] == ["What does the trial show?"]
    assert event.payload["recommended_next_actions"] == ["Run the fixed evaluation"]
    assert event.payload["finding_event_ids"] == [finding_event]
    assert event.payload["attempt_event_ids"] == [attempt_event]
    assert event.payload["decision_event_ids"] == [decision_event]
    assert event.payload["task_event_ids"] == [task_event]
    assert event.payload["changes"] == []
    assert event.payload["tests"] == []
    assert event.human_review_required is True
    assert event.payload["human_review_required"] is True
    assert "core.session.handoff" in completed.stdout


def test_flags_override_environment_defaults(tmp_path: Path):
    values, environment = _context(tmp_path)
    overridden_project = new_id("prj")
    overridden_actor = "actor_flag-wins"
    overridden_relay = tmp_path / "flag-relay.sqlite"
    _run(
        [
            "record-finding",
            "--statement",
            "Flags win.",
            "--epistemic-status",
            "observed",
            "--project-id",
            overridden_project,
            "--actor-id",
            overridden_actor,
            "--relay-db",
            str(overridden_relay),
            "--confidence",
            "validated",
        ],
        environment=environment,
        cwd=tmp_path,
    )
    assert not Path(values["relay_db"]).exists()
    event = LocalQueue(overridden_relay).pending()[0]
    assert event.project_id == overridden_project
    assert event.actor_id == overridden_actor
    assert event.confidence == "validated"


def test_missing_context_names_each_flag_and_environment_variable(tmp_path: Path):
    environment = os.environ.copy()
    for variable in CONTEXT_ENV.values():
        environment.pop(variable, None)
    completed = _run(
        [
            "record-finding",
            "--statement",
            "Missing context.",
            "--epistemic-status",
            "asserted",
        ],
        environment=environment,
        cwd=tmp_path,
        check=False,
    )
    assert completed.returncode != 0
    for flag, variable in (
        ("--relay-db", "CONTROL_SURFACE_RELAY_DB"),
        ("--workspace-id", "CONTROL_SURFACE_WORKSPACE_ID"),
        ("--project-id", "CONTROL_SURFACE_PROJECT_ID"),
        ("--session-id", "CONTROL_SURFACE_SESSION_ID"),
        ("--host-id", "CONTROL_SURFACE_HOST_ID"),
        ("--actor-id", "CONTROL_SURFACE_ACTOR_ID"),
    ):
        assert f"{flag} or {variable}" in completed.stderr


def test_privacy_rejection_is_sanitized_and_not_persisted(tmp_path: Path):
    values, environment = _context(tmp_path)
    hostile = "sk_0123456789abcdefghijklmnop"
    completed = _run(
        [
            "record-finding",
            "--statement",
            hostile,
            "--epistemic-status",
            "observed",
        ],
        environment=environment,
        cwd=tmp_path,
        check=False,
    )
    assert completed.returncode != 0
    assert completed.stderr.strip() == "event rejected by privacy policy"
    assert hostile not in completed.stderr
    assert not Path(values["relay_db"]).exists()


def test_generated_idempotency_keys_are_unique_and_capture_stays_pending_offline(
    tmp_path: Path,
):
    values, environment = _context(tmp_path)
    for statement in ("First offline finding.", "Second offline finding."):
        _run(
            [
                "record-finding",
                "--statement",
                statement,
                "--epistemic-status",
                "observed",
            ],
            environment=environment,
            cwd=tmp_path,
        )
    queue = LocalQueue(values["relay_db"])
    events = queue.pending()
    assert len(events) == 2
    assert len({event.idempotency_key for event in events}) == 2
    assert all(
        re.fullmatch(r"surface:core\.finding\.recorded:[0-9a-f]{32}", event.idempotency_key)
        for event in events
    )
    assert queue.status()["counts"] == {
        "pending": 2,
        "acknowledged": 0,
        "rejected": 0,
    }
