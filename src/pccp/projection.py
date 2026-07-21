from __future__ import annotations

from collections import defaultdict
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .canonical import sha256
from .domain import CanonicalEvent

TASK_STATUSES = ("pending", "ready", "active", "blocked", "review", "completed", "abandoned")
ALLOWED_TASK_TRANSITIONS: dict[str, set[str]] = {
    "pending": {"ready", "blocked", "abandoned"},
    "ready": {"active", "blocked", "abandoned"},
    "active": {"blocked", "review", "completed", "abandoned"},
    "blocked": {"ready", "active", "abandoned"},
    "review": {"active", "blocked", "completed", "abandoned"},
    "completed": set(),
    "abandoned": set(),
}
HANDOFF_REFERENCE_TYPES = {
    "finding_event_ids": {"core.finding.recorded"},
    "attempt_event_ids": {"core.attempt.recorded"},
    "decision_event_ids": {
        "core.decision.proposed",
        "core.decision.accepted",
        "core.decision.required",
    },
    "task_event_ids": {"core.task.created", "core.task.status_changed"},
}


class ProjectState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    name: str | None = None
    purpose: str | None = None
    project_status: str = "active"
    stable_constraints: list[str] = Field(default_factory=list)
    current_milestone: dict[str, Any] | None = None
    tasks: dict[str, list[dict[str, Any]]] = Field(
        default_factory=lambda: {status: [] for status in TASK_STATUSES}
    )
    human_next_actions: list[dict[str, Any]] = Field(default_factory=list)
    agent_next_actions: list[dict[str, Any]] = Field(default_factory=list)
    system_next_actions: list[dict[str, Any]] = Field(default_factory=list)
    findings: list[dict[str, Any]] = Field(default_factory=list)
    failed_attempts: list[dict[str, Any]] = Field(default_factory=list)
    other_attempts: list[dict[str, Any]] = Field(default_factory=list)
    accepted_decisions: list[dict[str, Any]] = Field(default_factory=list)
    proposed_decisions: list[dict[str, Any]] = Field(default_factory=list)
    decision_requests: list[dict[str, Any]] = Field(default_factory=list)
    handoffs: list[dict[str, Any]] = Field(default_factory=list)
    handoff_recommendations: list[str] = Field(default_factory=list)
    unresolved_questions: list[str] = Field(default_factory=list)
    human_review_required: bool = False
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    latest_event_at: str | None = None
    latest_handoff_at: str | None = None
    temporal_freshness: str = "not_assessed"
    continuity_coverage: str = "manual_history_only"
    coverage_warnings: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    source_event_count: int
    source_fingerprint: str

    def canonical_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)


def _display_key(event: CanonicalEvent) -> tuple[str, str, int, str]:
    return (event.occurred_at.isoformat(), event.host_id, event.host_sequence, event.event_id)


def _causal_key(event: CanonicalEvent) -> tuple[str, int, str]:
    """Preserve relay order per host; explicit entity transitions resolve cross-host chains."""
    return (event.host_id, event.host_sequence, event.event_id)


def project(events: list[CanonicalEvent], project_id: str | None = None) -> ProjectState:
    ordered = sorted(events, key=_display_key)
    if not ordered and project_id is None:
        raise ValueError("project_id is required for an empty event set")
    selected_project = project_id or ordered[0].project_id
    ordered = [event for event in ordered if event.project_id == selected_project]
    by_id = {event.event_id: event for event in ordered}
    warnings: set[str] = set()
    superseders: dict[str, list[str]] = defaultdict(list)

    def reaches(start: str, target: str, seen: set[str]) -> bool:
        if start == target:
            return True
        if start in seen or start not in by_id:
            return False
        seen.add(start)
        return any(reaches(parent, target, seen) for parent in by_id[start].supersedes)

    for event in ordered:
        for target_id in event.supersedes:
            target = by_id.get(target_id)
            if target_id == event.event_id:
                warnings.add(f"self-supersession ignored: {event.event_id}")
            elif target is None:
                warnings.add(f"missing supersession target: {target_id}")
            elif target.project_id != event.project_id:
                warnings.add(f"cross-project supersession ignored: {target_id}")
            elif reaches(target_id, event.event_id, set()):
                warnings.add(f"supersession cycle ignored: {event.event_id}->{target_id}")
            else:
                superseders[target_id].append(event.event_id)
    for target, sources in superseders.items():
        if len(sources) > 1:
            warnings.add(f"multiple current superseders for {target}: {','.join(sorted(sources))}")
    current = [event for event in ordered if event.event_id not in set(superseders)]

    creations = [event for event in current if event.event_type == "core.project.created"]
    if len(creations) != 1:
        warnings.add(f"expected one current project creation event; found {len(creations)}")
    creation = creations[0] if creations else None
    name = creation.payload["name"] if creation else None
    purpose = creation.payload["purpose"] if creation else None
    stable_constraints = creation.payload.get("stable_constraints", []) if creation else []
    project_status = "active"
    project_updates = sorted(
        (event for event in current if event.event_type == "core.project.updated"),
        key=_causal_key,
    )
    if len({event.host_id for event in project_updates}) > 1:
        warnings.add("project updates span hosts without explicit predecessor links")
    for event in project_updates:
        project_status = event.payload.get("status", project_status)
        purpose = event.payload.get("purpose", purpose)
        stable_constraints = event.payload.get("stable_constraints", stable_constraints)

    # Milestone lifecycle is resolved by identity, not source timestamps.
    milestone_starts: dict[str, list[CanonicalEvent]] = defaultdict(list)
    milestone_completions: dict[str, list[CanonicalEvent]] = defaultdict(list)
    for event in current:
        if event.event_type == "core.milestone.started":
            milestone_starts[event.payload["milestone_id"]].append(event)
        elif event.event_type == "core.milestone.completed":
            milestone_completions[event.payload["milestone_id"]].append(event)
    milestones: dict[str, dict[str, Any]] = {}
    milestone_start_events: dict[str, CanonicalEvent] = {}
    for milestone_id, starts in milestone_starts.items():
        starts.sort(key=_causal_key)
        lifecycle_valid = len(starts) == 1
        if not lifecycle_valid:
            warnings.add(f"duplicate milestone start: {milestone_id}")
        start = starts[0]
        milestone_start_events[milestone_id] = start
        milestones[milestone_id] = {
            "event_id": start.event_id,
            **start.payload,
            "status": "active",
            "lifecycle_valid": lifecycle_valid,
        }
    for milestone_id, completions in milestone_completions.items():
        completions.sort(key=_causal_key)
        if len(completions) > 1:
            warnings.add(f"duplicate milestone completion: {milestone_id}")
        if milestone_id not in milestones:
            warnings.add(f"completed milestone was never started: {milestone_id}")
            continue
        milestone = milestones[milestone_id]
        if len(completions) != 1:
            milestone["lifecycle_valid"] = False
            continue
        completion = completions[0]
        start = milestone_start_events[milestone_id]
        if completion.host_id != start.host_id:
            warnings.add(f"cross-host milestone completion lacks predecessor link: {milestone_id}")
            milestone["lifecycle_valid"] = False
            continue
        if completion.host_sequence <= start.host_sequence:
            warnings.add(f"milestone completion precedes start in relay order: {milestone_id}")
            milestone["lifecycle_valid"] = False
            continue
        milestone["status"] = "completed"
        milestone["outcome"] = completion.payload["outcome"]
        milestone["completion_event_id"] = completion.event_id
    active_milestones = [
        value
        for value in milestones.values()
        if value["status"] == "active" and value["lifecycle_valid"]
    ]
    if len(active_milestones) > 1:
        warnings.add(
            "multiple active milestones: "
            + ",".join(sorted(value["milestone_id"] for value in active_milestones))
        )
    current_milestone = active_milestones[0] if len(active_milestones) == 1 else None

    # Task creation and transitions are resolved as an entity chain. Backdated timestamps do not reorder it.
    task_creations: dict[str, list[CanonicalEvent]] = defaultdict(list)
    task_transitions: dict[str, list[CanonicalEvent]] = defaultdict(list)
    for event in current:
        if event.event_type == "core.task.created":
            task_creations[event.payload["task_id"]].append(event)
        elif event.event_type == "core.task.status_changed":
            task_transitions[event.payload["task_id"]].append(event)
    task_records: dict[str, dict[str, Any]] = {}
    for task_id, creations_for_task in task_creations.items():
        creations_for_task.sort(key=_causal_key)
        if len(creations_for_task) > 1:
            warnings.add(f"duplicate task creation: {task_id}")
        created = creations_for_task[0]
        task = {
            "event_id": created.event_id,
            **created.payload,
            "status_event_ids": [],
            "transition_valid": len(creations_for_task) == 1,
        }
        remaining = sorted(task_transitions.get(task_id, []), key=_causal_key)
        previous_event = created
        while remaining:
            matching = [
                event for event in remaining if event.payload["from_status"] == task["status"]
            ]
            if len(matching) != 1:
                if not matching:
                    warnings.add(
                        f"task transition chain mismatch for {task_id}: projected={task['status']}"
                    )
                else:
                    warnings.add(
                        f"conflicting task transitions from {task['status']} for {task_id}"
                    )
                task["transition_valid"] = False
                break
            transition = matching[0]
            if transition.host_id != previous_event.host_id:
                warnings.add(f"cross-host task transition lacks predecessor link: {task_id}")
                task["transition_valid"] = False
                break
            if transition.host_sequence <= previous_event.host_sequence:
                warnings.add(f"task transition precedes predecessor in relay order: {task_id}")
                task["transition_valid"] = False
                break
            target = transition.payload["to_status"]
            if target not in ALLOWED_TASK_TRANSITIONS[task["status"]]:
                warnings.add(
                    f"disallowed task transition for {task_id}: {task['status']}->{target}"
                )
                task["transition_valid"] = False
                break
            task["status"] = target
            task["status_reason"] = transition.payload["reason"]
            task["blocked_by_request_ids"] = transition.payload.get("blocked_by_request_ids", [])
            task["status_event_ids"].append(transition.event_id)
            previous_event = transition
            remaining.remove(transition)
        task_records[task_id] = task
    for task_id in set(task_transitions) - set(task_creations):
        warnings.add(f"task status change without task: {task_id}")

    # Validate milestone links and dependency graph before deriving executable work.
    for task in task_records.values():
        milestone_id = task.get("milestone_id")
        if milestone_id and milestone_id not in milestones:
            warnings.add(
                f"task references milestone that was never started {task['task_id']}: {milestone_id}"
            )
            task["transition_valid"] = False
        for dependency in task.get("dependencies", []):
            if dependency not in task_records:
                warnings.add(f"task has missing dependency {task['task_id']}: {dependency}")
                task["transition_valid"] = False

    def dependency_cycle(task_id: str, path: set[str]) -> bool:
        if task_id in path:
            return True
        task = task_records.get(task_id)
        if task is None:
            return False
        return any(
            dependency_cycle(dependency, path | {task_id})
            for dependency in task.get("dependencies", [])
        )

    for task_id, task in task_records.items():
        if dependency_cycle(task_id, set()):
            warnings.add(f"task dependency cycle: {task_id}")
            task["transition_valid"] = False

    findings: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    other: list[dict[str, Any]] = []
    proposal_events: dict[str, dict[str, Any]] = {
        event.event_id: {"event_id": event.event_id, **event.payload}
        for event in current
        if event.event_type == "core.decision.proposed"
    }
    proposals_by_decision: dict[str, list[str]] = defaultdict(list)
    for proposal_id, proposal in proposal_events.items():
        proposals_by_decision[proposal["decision_id"]].append(proposal_id)
    for decision_id, proposal_ids in proposals_by_decision.items():
        if len(proposal_ids) > 1:
            warnings.add(
                f"multiple current proposals for decision {decision_id}: "
                + ",".join(sorted(proposal_ids))
            )
    accepted_decisions: list[dict[str, Any]] = []
    accepted_proposal_ids: set[str] = set()
    acceptance_events: dict[str, list[CanonicalEvent]] = defaultdict(list)
    for event in current:
        if event.event_type == "core.decision.accepted":
            acceptance_events[event.payload["proposal_event_id"]].append(event)
    for proposal_event_id, acceptances in acceptance_events.items():
        acceptances.sort(key=_causal_key)
        if len(acceptances) > 1:
            warnings.add(f"multiple acceptances for proposal: {proposal_event_id}")
            continue
        event = acceptances[0]
        proposal = proposal_events.get(proposal_event_id)
        if proposal is None:
            warnings.add(f"accepted decision references missing proposal: {proposal_event_id}")
        elif proposal["decision_id"] != event.payload["decision_id"]:
            warnings.add(
                f"accepted decision id does not match proposal: {event.payload['decision_id']}"
            )
        else:
            accepted_decisions.append(
                {
                    **proposal,
                    "accepted_event_id": event.event_id,
                    "accepted_by_actor_id": event.actor_id,
                    "accepted_by_actor_type": event.actor_snapshot.type,
                    "acceptance_basis": event.payload["acceptance_basis"],
                }
            )
            accepted_proposal_ids.add(proposal_event_id)

    requests: list[dict[str, Any]] = []
    handoffs: list[dict[str, Any]] = []
    recommendations: list[str] = []
    unresolved_questions: list[str] = []
    evidence: dict[str, dict[str, Any]] = {}
    human_review_required = False
    handled_types = {
        "core.project.created",
        "core.project.updated",
        "core.milestone.started",
        "core.milestone.completed",
        "core.task.created",
        "core.task.status_changed",
        "core.decision.proposed",
        "core.decision.accepted",
    }
    for event in current:
        item = {"event_id": event.event_id, **event.payload}
        if event.event_type in handled_types:
            pass
        elif event.event_type == "core.finding.recorded":
            findings.append(item)
        elif event.event_type == "core.attempt.recorded":
            (failed if event.payload["outcome"] == "failed" else other).append(item)
        elif event.event_type == "core.decision.required":
            requests.append(item)
        elif event.event_type == "core.session.handoff":
            handoffs.append(item)
            human_review_required = human_review_required or event.payload.get(
                "human_review_required", False
            )
            for action in event.payload.get("recommended_next_actions", []):
                if action not in recommendations:
                    recommendations.append(action)
            for question in event.payload.get("unresolved_questions", []):
                if question not in unresolved_questions:
                    unresolved_questions.append(question)
        elif event.event_type.startswith("core."):
            warnings.add(f"unprojected core event: {event.event_type}")
        else:
            warnings.add(f"unprojected extension event: {event.event_type}")
        human_review_required = human_review_required or event.human_review_required
        for ref in event.evidence_refs:
            evidence.setdefault(
                ref.evidence_id,
                {"event_id": event.event_id, **ref.model_dump(mode="json", exclude_none=True)},
            )

    # Validate typed handoff references and test evidence after the full event/evidence index exists.
    evidence_ids = set(evidence)
    for event in current:
        if event.event_type != "core.session.handoff":
            continue
        for field, expected_types in HANDOFF_REFERENCE_TYPES.items():
            for reference in event.payload.get(field, []):
                target = by_id.get(reference)
                if target is None:
                    warnings.add(f"handoff references missing event: {reference}")
                elif target.event_type not in expected_types:
                    warnings.add(
                        f"handoff {field} references wrong event type {reference}: {target.event_type}"
                    )
        for test in event.payload.get("tests", []):
            evidence_id = test.get("evidence_id")
            if evidence_id and evidence_id not in evidence_ids:
                warnings.add(f"handoff test references missing evidence: {evidence_id}")

    proposed_decisions = [
        proposal
        for proposal_event_id, proposal in proposal_events.items()
        if proposal_event_id not in accepted_proposal_ids
    ]
    tasks_by_status = {status: [] for status in TASK_STATUSES}
    for task in task_records.values():
        tasks_by_status[task["status"]].append(task)
    for values in tasks_by_status.values():
        values.sort(key=lambda item: (item["title"], item["task_id"]))

    human_actions: list[dict[str, Any]] = []
    agent_actions: list[dict[str, Any]] = []
    system_actions: list[dict[str, Any]] = []
    can_execute = project_status == "active" and current_milestone is not None
    for task in tasks_by_status["ready"]:
        incomplete = [
            dependency
            for dependency in task.get("dependencies", [])
            if task_records.get(dependency, {}).get("status") != "completed"
            or not task_records.get(dependency, {}).get("transition_valid", False)
        ]
        if incomplete:
            warnings.add(
                f"ready task has incomplete dependencies {task['task_id']}: {','.join(incomplete)}"
            )
            continue
        if not task.get("transition_valid", False) or not can_execute:
            continue
        if task.get("milestone_id") and task["milestone_id"] != current_milestone["milestone_id"]:
            warnings.add(
                f"ready task is outside current milestone {task['task_id']}: {task['milestone_id']}"
            )
            continue
        destination = {
            "human": human_actions,
            "agent": agent_actions,
            "system": system_actions,
        }[task["owner_type"]]
        destination.append(task)

    latest_event_at = max((event.occurred_at.isoformat() for event in ordered), default=None)
    latest_handoff_at = max(
        (
            event.occurred_at.isoformat()
            for event in ordered
            if event.event_type == "core.session.handoff"
        ),
        default=None,
    )
    coverage_warnings = [
        "Temporal freshness has not been assessed against repository activity.",
        "Handoff coverage is manual; missing sessions cannot yet be detected.",
        "Unsynchronised-host coverage is not available in the single-machine Phase 0 pilot.",
    ]
    fingerprint = sha256([event.content_hash() for event in ordered])
    return ProjectState(
        project_id=selected_project,
        name=name,
        purpose=purpose,
        project_status=project_status,
        stable_constraints=stable_constraints,
        current_milestone=current_milestone,
        tasks=tasks_by_status,
        human_next_actions=human_actions,
        agent_next_actions=agent_actions,
        system_next_actions=system_actions,
        findings=findings,
        failed_attempts=failed,
        other_attempts=other,
        accepted_decisions=accepted_decisions,
        proposed_decisions=proposed_decisions,
        decision_requests=requests,
        handoffs=handoffs,
        handoff_recommendations=recommendations,
        unresolved_questions=unresolved_questions,
        human_review_required=human_review_required,
        evidence=list(evidence.values()),
        latest_event_at=latest_event_at,
        latest_handoff_at=latest_handoff_at,
        coverage_warnings=coverage_warnings,
        warnings=sorted(warnings),
        source_event_count=len(ordered),
        source_fingerprint=fingerprint,
    )
