from __future__ import annotations

from typing import Any

from .projection import ProjectState


def _bullets(values: list[str], empty: str = "None recorded.") -> list[str]:
    return [f"- {value}" for value in values] or [empty]


def _evidence_ids(state: ProjectState, event_ids: set[str]) -> str:
    identifiers = [item["evidence_id"] for item in state.evidence if item["event_id"] in event_ids]
    return f" [evidence: {', '.join(identifiers)}]" if identifiers else ""


def _task_lines(state: ProjectState, tasks: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for task in tasks:
        owner = f"{task['owner_type']}:{task['owner_id']}"
        task_event_ids = {task["event_id"], *task.get("status_event_ids", [])}
        evidence = _evidence_ids(state, task_event_ids)
        validity = "" if task.get("transition_valid", True) else " [INVALID TRANSITION CHAIN]"
        lines.append(f"- {task['title']} ({owner}){validity}{evidence}")
        lines.append(f"  Objective: {task['objective']}")
        lines.append(f"  Done when: {'; '.join(task['acceptance_criteria'])}")
        if task.get("dependencies"):
            lines.append(f"  Dependencies: {', '.join(task['dependencies'])}")
        if task.get("status_reason"):
            lines.append(f"  Status reason: {task['status_reason']}")
    return lines or ["None recorded."]


def render_briefing(state: ProjectState) -> str:
    lines = [state.name.upper() if state.name else state.project_id, "", "PURPOSE"]
    lines.append(state.purpose or "Purpose is not established by a current project event.")
    if state.stable_constraints:
        lines.extend(["", "STABLE CONSTRAINTS", *_bullets(state.stable_constraints)])

    lines.extend(["", "CURRENT STATE", f"Project status: {state.project_status}"])
    if state.current_milestone:
        milestone = state.current_milestone
        lines.append(f"Milestone: {milestone['title']}")
        lines.append(f"Objective: {milestone['objective']}")
        lines.append(f"Done when: {'; '.join(milestone['acceptance_criteria'])}")
    else:
        lines.append("Milestone: not recorded")
    lines.append(f"Human review required: {'yes' if state.human_review_required else 'no'}")

    integrity = "INCONSISTENT" if state.warnings else "STRUCTURALLY CONSISTENT"
    lines.extend(["", "STATE INTEGRITY AND COVERAGE", f"Structural integrity: {integrity}"])
    lines.append("Temporal freshness: NOT ASSESSED")
    lines.append(f"Latest recorded source-event timestamp: {state.latest_event_at or 'none'}")
    lines.append(f"Latest recorded handoff: {state.latest_handoff_at or 'none'}")
    lines.append(
        f"Source events: {state.source_event_count}; fingerprint: {state.source_fingerprint}"
    )
    lines.extend(_bullets(state.coverage_warnings, empty="No coverage limitations recorded."))

    completed: list[str] = []
    for handoff in state.handoffs:
        completed.extend(handoff.get("completed", []))
    lines.extend(["", "COMPLETED WORK", *_bullets(completed)])

    finding_lines: list[str] = []
    for item in state.findings:
        follow_up = "; follow-up required" if item.get("requires_follow_up") else ""
        evidence = _evidence_ids(state, {item["event_id"]})
        finding_lines.append(
            f"{item['statement']} [{item['epistemic_status']}{follow_up}]{evidence}"
        )
        for implication in item.get("implications", []):
            finding_lines.append(f"  Implication: {implication}")
    lines.extend(["", "FINDINGS", *_bullets(finding_lines)])

    attempt_lines: list[str] = []
    for item in [*state.failed_attempts, *state.other_attempts]:
        evidence = _evidence_ids(state, {item["event_id"]})
        attempt_lines.append(f"{item['objective']} — outcome: {item['outcome']}{evidence}")
        attempt_lines.append(f"  Method: {item['method']}")
        attempt_lines.append(f"  Result: {item['result']}")
        if item.get("failure_reason"):
            attempt_lines.append(f"  Failure mechanism: {item['failure_reason']}")
        if item.get("retry_when"):
            attempt_lines.append(f"  Retry only when: {'; '.join(item['retry_when'])}")
    lines.extend(["", "FAILED OR INCONCLUSIVE ATTEMPTS", *_bullets(attempt_lines)])

    accepted_lines: list[str] = []
    for item in state.accepted_decisions:
        evidence = _evidence_ids(state, {item["event_id"], item["accepted_event_id"]})
        accepted_lines.append(f"{item['subject']}: {item['decision']}{evidence}")
        accepted_lines.append(f"  Rationale: {'; '.join(item['rationale'])}")
        accepted_lines.append(
            f"  Accepted by: {item['accepted_by_actor_type']}:{item['accepted_by_actor_id']}"
        )
        accepted_lines.append(f"  Basis: {item['acceptance_basis']}")
    lines.extend(["", "DECISIONS ACCEPTED", *_bullets(accepted_lines)])

    proposed_lines: list[str] = []
    for item in state.proposed_decisions:
        evidence = _evidence_ids(state, {item["event_id"]})
        proposed_lines.append(f"{item['subject']}: {item['decision']}{evidence}")
        proposed_lines.append(f"  Rationale: {'; '.join(item['rationale'])}")
        if item.get("consequences"):
            proposed_lines.append(f"  Consequences: {'; '.join(item['consequences'])}")
    lines.extend(["", "DECISIONS PROPOSED", *_bullets(proposed_lines)])

    request_lines: list[str] = []
    for item in state.decision_requests:
        evidence = _evidence_ids(state, {item["event_id"]})
        request_lines.append(f"{item['question']} (severity: {item['severity']}){evidence}")
        for option in item["options"]:
            request_lines.append(
                f"  Option: {option['option']} | benefits: {'; '.join(option.get('benefits', [])) or 'none'} "
                f"| costs: {'; '.join(option.get('costs', [])) or 'none'}"
            )
        if item.get("agent_recommendation"):
            request_lines.append(f"  Recommendation: {item['agent_recommendation']}")
        request_lines.append(f"  If deferred: {item['consequence_of_deferral']}")
    lines.extend(["", "DECISIONS REQUIRED", *_bullets(request_lines)])

    lines.extend(["", "ACTIVE WORK", *_task_lines(state, state.tasks["active"])])
    lines.extend(["", "READY WORK", *_task_lines(state, state.tasks["ready"])])
    lines.extend(["", "BLOCKED WORK", *_task_lines(state, state.tasks["blocked"])])
    lines.extend(["", "PENDING WORK", *_task_lines(state, state.tasks["pending"])])
    lines.extend(["", "WORK IN REVIEW", *_task_lines(state, state.tasks["review"])])
    lines.extend(["", "COMPLETED TASKS", *_task_lines(state, state.tasks["completed"])])
    lines.extend(["", "ABANDONED TASKS", *_task_lines(state, state.tasks["abandoned"])])
    lines.extend(
        ["", "AGENT-EXECUTABLE NEXT ACTIONS", *_task_lines(state, state.agent_next_actions)]
    )
    lines.extend(["", "HUMAN NEXT ACTIONS", *_task_lines(state, state.human_next_actions)])
    lines.extend(["", "SYSTEM NEXT ACTIONS", *_task_lines(state, state.system_next_actions)])
    lines.extend(
        [
            "",
            "HANDOFF RECOMMENDATIONS (NOT DEPENDENCY-VALIDATED)",
            *_bullets(state.handoff_recommendations),
        ]
    )
    lines.extend(["", "UNRESOLVED QUESTIONS", *_bullets(state.unresolved_questions)])

    lines.extend(
        [
            "",
            "EVIDENCE INDEX",
            *_bullets(
                [
                    f"{item['evidence_id']}: {item['description']} [{item['location']}]"
                    for item in state.evidence
                ]
            ),
        ]
    )
    lines.extend(["", "STRUCTURAL WARNINGS", *_bullets(state.warnings)])
    return "\n".join(lines).rstrip() + "\n"
