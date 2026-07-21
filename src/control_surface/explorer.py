from __future__ import annotations

import hashlib
from html import escape
from typing import Any
from urllib.parse import urlencode, urlsplit

from pccp.briefing import render_briefing
from pccp.domain import CanonicalEvent
from pccp.projection import ProjectState

VIEW_LABELS: dict[str, str] = {
    "overview": "Overview",
    "recent": "Recent",
    "decisions": "Decisions",
    "forward": "Forward",
    "timeline": "Timeline",
    "agent-brief": "Agent Brief",
}
TIMELINE_PAGE_SIZE = 25

EVENT_LABELS = {
    "core.project.created": "Project created",
    "core.project.updated": "Project updated",
    "core.milestone.started": "Milestone started",
    "core.milestone.completed": "Milestone completed",
    "core.task.created": "Task created",
    "core.task.status_changed": "Task status changed",
    "core.finding.recorded": "Finding recorded",
    "core.attempt.recorded": "Attempt recorded",
    "core.decision.proposed": "Decision proposed",
    "core.decision.accepted": "Decision accepted",
    "core.decision.required": "Decision required",
    "core.session.handoff": "Session handoff",
}


def html_text(value: Any) -> str:
    return escape(str(value), quote=True)


def attention_badges(state: ProjectState) -> tuple[str, ...]:
    badges: list[str] = []
    if state.human_review_required or state.decision_requests or state.human_next_actions:
        badges.append("NEEDS HUMAN")
    if state.tasks["blocked"]:
        badges.append("BLOCKED")
    if state.agent_next_actions or state.human_next_actions or state.system_next_actions:
        badges.append("READY")
    return tuple(badges)


def attention_reason(state: ProjectState) -> str:
    badges = attention_badges(state)
    if "NEEDS HUMAN" in badges:
        if state.decision_requests:
            return state.decision_requests[0]["question"]
        if state.human_next_actions:
            return f"Human-owned ready work: {state.human_next_actions[0]['title']}"
        return "Human review is required by the recorded state."
    if "BLOCKED" in badges:
        task = state.tasks["blocked"][0]
        reason = task.get("status_reason") or "A recorded task is blocked."
        return f"{task['title']}: {reason}"
    if "READY" in badges:
        actions = [
            *state.agent_next_actions,
            *state.human_next_actions,
            *state.system_next_actions,
        ]
        return f"Ready now: {actions[0]['title']}"
    return "No projected human, blocked, or ready action."


def portfolio_sort_key(state: ProjectState) -> tuple[int, str, str]:
    badges = set(attention_badges(state))
    if "NEEDS HUMAN" in badges:
        tier = 0
    elif "BLOCKED" in badges:
        tier = 1
    elif "READY" in badges:
        tier = 2
    else:
        tier = 3
    return (tier, (state.name or state.project_id).casefold(), state.project_id)


def display_order(events: list[CanonicalEvent]) -> list[CanonicalEvent]:
    return sorted(
        events,
        key=lambda event: (
            event.occurred_at.isoformat(),
            event.host_id,
            event.host_sequence,
            event.event_id,
        ),
    )


def recent_window(events: list[CanonicalEvent]) -> tuple[list[CanonicalEvent], str]:
    ordered = display_order(events)
    handoff_indexes = [
        index for index, event in enumerate(ordered) if event.event_type == "core.session.handoff"
    ]
    if len(handoff_indexes) >= 2:
        start = handoff_indexes[-2] + 1
        return (
            ordered[start:],
            "Events strictly after the penultimate handoff through the latest handoff, plus subsequent events, in deterministic display order.",
        )
    return (
        ordered[-8:],
        "Latest eight canonical events because fewer than two handoffs are recorded, in deterministic display order.",
    )


def safe_external_url(value: str) -> str | None:
    if value != value.strip() or any(char.isspace() for char in value) or "\\" in value:
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme.lower() not in {"http", "https"}:
            return None
        if not parsed.netloc or parsed.hostname is None:
            return None
        if parsed.username is not None or parsed.password is not None:
            return None
        _ = parsed.port
    except ValueError:
        return None
    return value


def event_anchor(event_id: str) -> str:
    digest = hashlib.sha256(event_id.encode("utf-8")).hexdigest()[:20]
    return f"event-{digest}"


def view_href(
    project_id: str,
    view: str,
    event_id: str | None = None,
    page: int | None = None,
) -> str:
    params: dict[str, str | int] = {"project": project_id, "view": view}
    if page is not None:
        params["page"] = page
    query = "?" + urlencode(params)
    fragment = f"#{event_anchor(event_id)}" if event_id else ""
    return html_text(query + fragment)


def _bullets(values: list[str], empty: str = "None recorded.") -> str:
    if not values:
        return f'<p class="empty">{html_text(empty)}</p>'
    return (
        '<ul class="plain-list">'
        + "".join(f"<li>{html_text(value)}</li>" for value in values)
        + "</ul>"
    )


def _evidence_for_events(state: ProjectState, event_ids: set[str]) -> list[dict[str, Any]]:
    return [item for item in state.evidence if item["event_id"] in event_ids]


def render_evidence_refs(items: list[dict[str, Any]]) -> str:
    if not items:
        return ""
    rendered: list[str] = []
    for item in items:
        location = str(item["location"])
        safe_url = safe_external_url(location) if item.get("type") == "url" else None
        if safe_url:
            location_markup = (
                f'<a href="{html_text(safe_url)}" target="_blank" rel="noreferrer">'
                f"{html_text(location)}</a>"
            )
        else:
            location_markup = f"<span>{html_text(location)}</span>"
        rendered.append(
            '<li><span class="evidence-type">'
            f"{html_text(str(item['type']).upper())}</span> "
            f"<strong>{html_text(item['description'])}</strong> {location_markup}</li>"
        )
    return (
        '<div class="evidence"><p class="micro-label">Evidence</p><ul>'
        + "".join(rendered)
        + "</ul></div>"
    )


def _status_label(value: str) -> str:
    return value.replace("_", " ").upper()


def _task_index(state: ProjectState) -> dict[str, dict[str, Any]]:
    return {
        task["task_id"]: task
        for tasks in state.tasks.values()
        for task in tasks
        if "task_id" in task
    }


def _task_reference(task_id: str, tasks_by_id: dict[str, dict[str, Any]]) -> str:
    task = tasks_by_id.get(task_id)
    title = task["title"] if task else "Unknown task"
    return (
        f'<span class="task-reference"><strong>{html_text(title)}</strong> '
        f'<span class="forensic-id">{html_text(task_id)}</span></span>'
    )


def _task_references(task_ids: list[str], tasks_by_id: dict[str, dict[str, Any]]) -> str:
    if not task_ids:
        return "None"
    return ", ".join(_task_reference(task_id, tasks_by_id) for task_id in task_ids)


def _task_card(
    task: dict[str, Any],
    tasks_by_id: dict[str, dict[str, Any]],
    tone: str = "neutral",
) -> str:
    owner = f"{task['owner_type']}:{task['owner_id']}"
    dependencies = task.get("dependencies", [])
    blocked = task.get("status_reason")
    return f"""
      <article class="item-card task-card tone-{html_text(tone)}">
        <div class="item-topline"><h4>{html_text(task["title"])}</h4><span class="owner owner-{html_text(task["owner_type"])}">{html_text(owner)}</span></div>
        <p>{html_text(task["objective"])}</p>
        <dl class="compact-fields">
          <div><dt>Status</dt><dd>{html_text(_status_label(task["status"]))}</dd></div>
          <div><dt>Done when</dt><dd>{html_text("; ".join(task["acceptance_criteria"]))}</dd></div>
          <div><dt>Dependencies</dt><dd>{_task_references(dependencies, tasks_by_id)}</dd></div>
          {f"<div><dt>Blocking reason</dt><dd>{html_text(blocked)}</dd></div>" if blocked else ""}
        </dl>
      </article>
    """


def _task_group(
    title: str,
    tasks: list[dict[str, Any]],
    tasks_by_id: dict[str, dict[str, Any]],
    tone: str = "neutral",
) -> str:
    cards = "".join(_task_card(task, tasks_by_id, tone) for task in tasks)
    return f"""
      <section class="content-section">
        <div class="section-heading"><h3>{html_text(title)}</h3><span>{html_text(len(tasks))}</span></div>
        <div class="item-grid">{cards or '<p class="empty">None recorded.</p>'}</div>
      </section>
    """


def _warnings(state: ProjectState) -> str:
    structural = state.warnings or ["No structural warnings recorded."]
    return f"""
      <section class="trust-panel" aria-label="Trust and coverage">
        <div><p class="micro-label">Freshness</p><strong class="warning-text">{html_text(_status_label(state.temporal_freshness))}</strong></div>
        <div><p class="micro-label">Continuity coverage</p><strong>{html_text(_status_label(state.continuity_coverage))}</strong></div>
        <div class="trust-wide"><p class="micro-label">Coverage limits</p>{_bullets(state.coverage_warnings)}</div>
        <div class="trust-wide"><p class="micro-label">Structural state</p>{_bullets(structural)}</div>
      </section>
    """


def render_orientation_header(state: ProjectState) -> str:
    milestone = state.current_milestone
    if milestone:
        milestone_markup = f"""
          <div class="milestone-summary">
            <p class="micro-label">Current milestone</p>
            <h3>{html_text(milestone["title"])}</h3>
            <p>{html_text(milestone["objective"])}</p>
            <p class="criteria"><strong>Complete when:</strong> {html_text("; ".join(milestone["acceptance_criteria"]))}</p>
          </div>
        """
    else:
        milestone_markup = '<div class="milestone-summary"><p class="micro-label">Current milestone</p><p class="empty">Not recorded.</p></div>'
    return f"""
      <header class="orientation-header">
        <div class="orientation-title">
          <p class="eyebrow">Selected project</p>
          <h2>{html_text(state.name or state.project_id)}</h2>
          <p class="project-purpose-main">{html_text(state.purpose or "Purpose not recorded.")}</p>
          <div class="state-line">
            <span class="state-chip">{html_text(_status_label(state.project_status))}</span>
            <span class="freshness-chip">Freshness: {html_text(_status_label(state.temporal_freshness))}</span>
            <span class="coverage-chip">Coverage: {html_text(_status_label(state.continuity_coverage))}</span>
          </div>
        </div>
        {milestone_markup}
      </header>
    """


def render_view_navigation(project_id: str, selected_view: str) -> str:
    links: list[str] = []
    for view, label in VIEW_LABELS.items():
        current = ' aria-current="page"' if view == selected_view else ""
        active = " is-active" if view == selected_view else ""
        links.append(
            f'<a class="view-tab{active}" href="{view_href(project_id, view)}"{current}>{html_text(label)}</a>'
        )
    return '<nav class="view-tabs" aria-label="Project views">' + "".join(links) + "</nav>"


def _accepted_direction(state: ProjectState) -> str:
    if not state.accepted_decisions:
        return '<p class="empty">No accepted strategic direction recorded.</p>'
    return "".join(
        f"""
          <div class="direction-row">
            <strong>{html_text(item["subject"])}</strong>
            <p>{html_text(item["decision"])}</p>
            <p class="supporting">Why: {html_text("; ".join(item["rationale"]))}</p>
          </div>
        """
        for item in state.accepted_decisions
    )


def _next_action(state: ProjectState) -> str:
    if state.decision_requests:
        return state.decision_requests[0]["question"]
    actions = [*state.human_next_actions, *state.agent_next_actions, *state.system_next_actions]
    if actions:
        return actions[0]["title"]
    if state.handoff_recommendations:
        return state.handoff_recommendations[0]
    return "No next action recorded."


def render_overview(state: ProjectState) -> str:
    tasks_by_id = _task_index(state)
    milestone = state.current_milestone
    milestone_text = milestone["title"] if milestone else "No current milestone"
    present = []
    for status in (
        "active",
        "ready",
        "blocked",
        "review",
        "pending",
        "completed",
        "abandoned",
    ):
        if state.tasks[status]:
            present.append(f"{len(state.tasks[status])} {_status_label(status).lower()}")
    task_sections = "".join(
        _task_group(
            _status_label(status),
            state.tasks[status],
            tasks_by_id,
            "blocked" if status == "blocked" else status,
        )
        for status in (
            "active",
            "ready",
            "blocked",
            "review",
            "pending",
            "completed",
            "abandoned",
        )
        if state.tasks[status]
    )
    return f"""
      <div class="orientation-spine" aria-label="Orientation spine">
        <div><span>1</span><p class="micro-label">Purpose</p><strong>{html_text(state.purpose or "Not recorded")}</strong></div>
        <div><span>2</span><p class="micro-label">Current milestone</p><strong>{html_text(milestone_text)}</strong></div>
        <div><span>3</span><p class="micro-label">Present state</p><strong>{html_text(", ".join(present) or "No task state recorded")}</strong></div>
        <div><span>4</span><p class="micro-label">Next action</p><strong>{html_text(_next_action(state))}</strong></div>
      </div>
      <section class="overview-grid">
        <div class="overview-column">
          <section class="content-section"><div class="section-heading"><h3>Stable constraints</h3></div>{_bullets(state.stable_constraints)}</section>
          <section class="content-section"><div class="section-heading"><h3>Accepted direction</h3></div>{_accepted_direction(state)}</section>
        </div>
        <div class="attention-panel">
          <p class="micro-label">Attention required</p>
          <div class="attention-title">{html_text(" / ".join(attention_badges(state)) or "NO ACTIVE FLAGS")}</div>
          <p>{html_text(attention_reason(state))}</p>
        </div>
      </section>
      {task_sections or '<section class="content-section"><p class="empty">No tasks recorded.</p></section>'}
      {_warnings(state)}
    """


def _event_summary(event: CanonicalEvent, by_id: dict[str, CanonicalEvent]) -> str:
    payload = event.payload
    event_type = event.event_type
    if event_type == "core.project.created":
        return f"{payload['name']}: {payload['purpose']}"
    if event_type == "core.project.updated":
        return payload.get("purpose") or f"Project status set to {payload.get('status', 'updated')}"
    if event_type == "core.milestone.started":
        return f"{payload['title']}: {payload['objective']}"
    if event_type == "core.milestone.completed":
        return payload["outcome"]
    if event_type == "core.task.created":
        return f"{payload['title']} entered {_status_label(payload['status']).lower()} state"
    if event_type == "core.task.status_changed":
        return f"{_status_label(payload['from_status'])} to {_status_label(payload['to_status'])}: {payload['reason']}"
    if event_type == "core.finding.recorded":
        return payload["statement"]
    if event_type == "core.attempt.recorded":
        return f"{payload['objective']} - {_status_label(payload['outcome'])}: {payload['result']}"
    if event_type == "core.decision.proposed":
        return f"{payload['subject']}: {payload['decision']}"
    if event_type == "core.decision.accepted":
        proposal = by_id.get(payload["proposal_event_id"])
        subject = proposal.payload["subject"] if proposal else payload["decision_id"]
        return f"Accepted {subject}: {payload['acceptance_basis']}"
    if event_type == "core.decision.required":
        return payload["question"]
    if event_type == "core.session.handoff":
        return payload["objective"]
    return event_type


def _event_category(event: CanonicalEvent) -> str:
    if event.supersedes:
        return "correction"
    return {
        "core.milestone.started": "milestone",
        "core.milestone.completed": "milestone",
        "core.task.created": "task",
        "core.task.status_changed": "task",
        "core.decision.proposed": "decision",
        "core.decision.accepted": "decision",
        "core.decision.required": "decision",
        "core.finding.recorded": "finding",
        "core.attempt.recorded": "attempt",
        "core.session.handoff": "handoff",
    }.get(event.event_type, "project")


def _reference_link(event_id: str, by_id: dict[str, CanonicalEvent], project_id: str) -> str:
    target = by_id.get(event_id)
    if target is None:
        return f'<span class="missing-ref">Missing event {html_text(event_id)}</span>'
    label = EVENT_LABELS.get(target.event_type, target.event_type)
    ordered_ids = list(by_id)
    event_index = ordered_ids.index(event_id)
    page = (len(ordered_ids) - 1 - event_index) // TIMELINE_PAGE_SIZE + 1
    return f'<a href="{view_href(project_id, "timeline", event_id, page)}">{html_text(label)}</a>'


def _event_references(event: CanonicalEvent) -> list[str]:
    payload = event.payload
    references = list(event.supersedes)
    if event.event_type == "core.decision.accepted":
        references.append(payload["proposal_event_id"])
    if event.event_type == "core.session.handoff":
        for field in (
            "finding_event_ids",
            "attempt_event_ids",
            "decision_event_ids",
            "task_event_ids",
        ):
            references.extend(payload.get(field, []))
    return references


def _event_details(event: CanonicalEvent) -> list[tuple[str, str]]:
    payload = event.payload
    details: list[tuple[str, str]] = []
    if event.event_type == "core.attempt.recorded":
        details.extend(
            [
                ("Method", payload["method"]),
                ("Failure reason", payload.get("failure_reason") or "None"),
                ("Conditions", "; ".join(payload.get("conditions", [])) or "None"),
                ("Retry when", "; ".join(payload.get("retry_when", [])) or "None"),
            ]
        )
    elif event.event_type == "core.decision.proposed":
        details.extend(
            [
                ("Question", payload["question"]),
                ("Rationale", "; ".join(payload["rationale"])),
                ("Consequences", "; ".join(payload.get("consequences", [])) or "None"),
            ]
        )
    elif event.event_type == "core.decision.required":
        details.extend(
            [
                ("Recommendation", payload.get("agent_recommendation") or "None"),
                ("If deferred", payload["consequence_of_deferral"]),
            ]
        )
    elif event.event_type == "core.session.handoff":
        details.extend(
            [
                ("Completed", "; ".join(payload.get("completed", [])) or "None"),
                ("Unresolved", "; ".join(payload.get("unresolved_questions", [])) or "None"),
                (
                    "Recommended next",
                    "; ".join(payload.get("recommended_next_actions", [])) or "None",
                ),
            ]
        )
    elif event.event_type == "core.finding.recorded":
        details.append(("Implications", "; ".join(payload.get("implications", [])) or "None"))
    elif event.event_type == "core.task.created":
        details.extend(
            [
                ("Objective", payload["objective"]),
                ("Done when", "; ".join(payload["acceptance_criteria"])),
                ("Owner", f"{payload['owner_type']}:{payload['owner_id']}"),
            ]
        )
    return details


def _event_row(
    event: CanonicalEvent,
    state: ProjectState,
    by_id: dict[str, CanonicalEvent],
) -> str:
    label = EVENT_LABELS.get(event.event_type, event.event_type)
    if event.supersedes:
        label = f"Correction: {label}"
    summary = _event_summary(event, by_id)
    timestamp = event.occurred_at.strftime("%Y-%m-%d %H:%M UTC")
    meta = (
        f"{event.actor_snapshot.type}:{event.actor_id} | {event.host_id} "
        f"| sequence {event.host_sequence}"
    )
    if event.session_id:
        meta += f" | {event.session_id}"
    references = _event_references(event)
    reference_markup = ""
    if references:
        reference_markup = (
            '<div class="event-links"><span>References:</span> '
            + ", ".join(
                _reference_link(reference, by_id, state.project_id) for reference in references
            )
            + "</div>"
        )
    evidence = render_evidence_refs(_evidence_for_events(state, {event.event_id}))
    detail_pairs = _event_details(event)
    details = "".join(
        f"<div><dt>{html_text(name)}</dt><dd>{html_text(value)}</dd></div>"
        for name, value in detail_pairs
    )
    detail_markup = ""
    if details or reference_markup or evidence:
        detail_markup = f"""
          <details>
            <summary aria-label="Inspect details for {html_text(label)}: {html_text(summary)}">Inspect recorded detail</summary>
            {f'<dl class="compact-fields">{details}</dl>' if details else ""}
            {reference_markup}
            {evidence}
          </details>
        """
    return f"""
      <article id="{event_anchor(event.event_id)}" class="event-row category-{html_text(_event_category(event))}">
        <div class="event-marker" aria-hidden="true"></div>
        <div class="event-body">
          <div class="event-topline"><span class="event-label">{html_text(label)}</span><time datetime="{html_text(event.occurred_at.isoformat())}">{html_text(timestamp)}</time></div>
          <p>{html_text(summary)}</p>
          <p class="event-meta">{html_text(meta)}</p>
          {detail_markup}
        </div>
      </article>
    """


def render_recent(state: ProjectState, events: list[CanonicalEvent]) -> str:
    selected, rule = recent_window(events)
    by_id = {event.event_id: event for event in display_order(events)}
    latest_handoff = next(
        (event for event in reversed(selected) if event.event_type == "core.session.handoff"),
        None,
    )
    if latest_handoff:
        payload = latest_handoff.payload
        handoff_summary = f"""
          <section class="handoff-focus">
            <p class="micro-label">Latest handoff in window</p>
            <h3>{html_text(payload["objective"])}</h3>
            <div class="recent-columns">
              <div><h4>Completed</h4>{_bullets(payload.get("completed", []))}</div>
              <div><h4>Unresolved</h4>{_bullets(payload.get("unresolved_questions", []))}</div>
              <div><h4>Recommended next</h4>{_bullets(payload.get("recommended_next_actions", []))}</div>
            </div>
          </section>
        """
    else:
        handoff_summary = '<section class="handoff-focus"><p class="empty">No handoff appears in this recent window.</p></section>'
    rows = "".join(_event_row(event, state, by_id) for event in selected)
    return f"""
      {handoff_summary}
      <section class="content-section"><div class="section-heading"><h3>Semantic context in window</h3><span>{html_text(len(selected))}</span></div><div class="event-list compact-events">{rows}</div></section>
      <details class="methodology"><summary>How recent is determined</summary><p>{html_text(rule)}</p></details>
    """


def _decision_evidence(state: ProjectState, event_ids: set[str]) -> str:
    return render_evidence_refs(_evidence_for_events(state, event_ids))


def render_decisions(state: ProjectState, events: list[CanonicalEvent]) -> str:
    by_id = {event.event_id: event for event in display_order(events)}
    tasks_by_id = _task_index(state)
    required_cards: list[str] = []
    for item in state.decision_requests:
        options = "".join(
            f"""
              <div class="decision-option"><strong>{html_text(option["option"])}</strong>
                <p><span>Benefits:</span> {html_text("; ".join(option.get("benefits", [])) or "None")}</p>
                <p><span>Costs:</span> {html_text("; ".join(option.get("costs", [])) or "None")}</p>
              </div>
            """
            for option in item["options"]
        )
        required_cards.append(
            f"""
              <article class="item-card decision-card tone-human">
                <p class="micro-label">Human judgement | {html_text(_status_label(item["severity"]))}</p>
                <h4>{html_text(item["question"])}</h4>
                <p><strong>Recommendation:</strong> {html_text(item.get("agent_recommendation") or "None")}</p>
                <div class="decision-options">{options}</div>
                <p><strong>Blocked tasks:</strong> {_task_references(item.get("blocked_task_ids", []), tasks_by_id)}</p>
                <p><strong>If deferred:</strong> {html_text(item["consequence_of_deferral"])}</p>
                {_decision_evidence(state, {item["event_id"]})}
              </article>
            """
        )
    proposed_cards: list[str] = []
    for item in state.proposed_decisions:
        alternatives = (
            "".join(
                f"<li><strong>{html_text(option['option'])}</strong>{f': {html_text(option["rejected_because"])}' if option.get('rejected_because') else ''}</li>"
                for option in item.get("alternatives_considered", [])
            )
            or "<li>None recorded.</li>"
        )
        proposed_cards.append(
            f"""
              <article class="item-card decision-card">
                <p class="micro-label">Proposed</p><h4>{html_text(item["subject"])}</h4>
                <p class="decision-question">{html_text(item["question"])}</p>
                <p><strong>Proposed direction:</strong> {html_text(item["decision"])}</p>
                <p><strong>Rationale:</strong> {html_text("; ".join(item["rationale"]))}</p>
                <p><strong>Consequences:</strong> {html_text("; ".join(item.get("consequences", [])) or "None")}</p>
                <div><p class="micro-label">Alternatives considered</p><ul>{alternatives}</ul></div>
                {_decision_evidence(state, {item["event_id"]})}
              </article>
            """
        )
    accepted_cards: list[str] = []
    for item in state.accepted_decisions:
        alternatives = (
            "".join(
                f"<li><strong>{html_text(option['option'])}</strong>{f': {html_text(option["rejected_because"])}' if option.get('rejected_because') else ''}</li>"
                for option in item.get("alternatives_considered", [])
            )
            or "<li>None recorded.</li>"
        )
        proposal_link = _reference_link(item["event_id"], by_id, state.project_id)
        acceptance_link = _reference_link(item["accepted_event_id"], by_id, state.project_id)
        accepted_cards.append(
            f"""
              <article class="item-card decision-card tone-accepted">
                <p class="micro-label">Accepted direction</p><h4>{html_text(item["subject"])}</h4>
                <p class="decision-question">{html_text(item["question"])}</p>
                <p class="accepted-direction">{html_text(item["decision"])}</p>
                <p><strong>Rationale:</strong> {html_text("; ".join(item["rationale"]))}</p>
                <p><strong>Acceptance basis:</strong> {html_text(item["acceptance_basis"])}</p>
                <p><strong>Accepted by:</strong> {html_text(item["accepted_by_actor_type"])}:{html_text(item["accepted_by_actor_id"])}</p>
                <div><p class="micro-label">Alternatives rejected</p><ul>{alternatives}</ul></div>
                <p class="event-links">Trace: {proposal_link} -> {acceptance_link}</p>
                {_decision_evidence(state, {item["event_id"], item["accepted_event_id"]})}
              </article>
            """
        )
    return "".join(
        [
            _decision_section("Needs human judgement", required_cards, "human"),
            _decision_section("Accepted decisions", accepted_cards, "accepted"),
            _decision_section("Proposed decisions", proposed_cards, "neutral"),
        ]
    )


def _decision_section(title: str, cards: list[str], tone: str) -> str:
    return f"""
      <section class="content-section decision-section tone-{html_text(tone)}">
        <div class="section-heading"><h3>{html_text(title)}</h3><span>{html_text(len(cards))}</span></div>
        <div class="decision-grid">{"".join(cards) or '<p class="empty">None recorded.</p>'}</div>
      </section>
    """


def render_forward(state: ProjectState) -> str:
    tasks_by_id = _task_index(state)
    human_tasks = "".join(
        _task_card(task, tasks_by_id, "human") for task in state.human_next_actions
    )
    decisions = "".join(
        f"""
          <article class="item-card tone-human"><p class="micro-label">Decision required</p><h4>{html_text(item["question"])}</h4><p>{html_text(item.get("agent_recommendation") or "No recommendation recorded.")}</p><p><strong>If deferred:</strong> {html_text(item["consequence_of_deferral"])}</p></article>
        """
        for item in state.decision_requests
    )
    agent = "".join(_task_card(task, tasks_by_id, "ready") for task in state.agent_next_actions)
    system = "".join(_task_card(task, tasks_by_id, "system") for task in state.system_next_actions)
    blocked = "".join(_task_card(task, tasks_by_id, "blocked") for task in state.tasks["blocked"])
    return f"""
      <div class="forward-grid">
        <section class="forward-lane lane-human"><div class="section-heading"><h3>Needs you</h3></div>{decisions}{human_tasks or ""}{'<p class="empty">None recorded.</p>' if not decisions and not human_tasks else ""}</section>
        <section class="forward-lane lane-ready"><div class="section-heading"><h3>Agent-ready</h3></div>{agent or '<p class="empty">None recorded.</p>'}</section>
        <section class="forward-lane lane-system"><div class="section-heading"><h3>System-ready</h3></div>{system or '<p class="empty">None recorded.</p>'}</section>
        <section class="forward-lane lane-blocked"><div class="section-heading"><h3>Blocked</h3></div>{blocked or '<p class="empty">None recorded.</p>'}</section>
        <section class="forward-lane"><div class="section-heading"><h3>Unresolved questions</h3></div>{_bullets(state.unresolved_questions)}</section>
        <section class="forward-lane"><div class="section-heading"><h3>Recommended next actions</h3></div>{_bullets(state.handoff_recommendations)}</section>
      </div>
    """


def render_timeline(
    state: ProjectState,
    events: list[CanonicalEvent],
    page: int = 1,
) -> str:
    ordered = display_order(events)
    total = len(ordered)
    page_count = max(1, (total + TIMELINE_PAGE_SIZE - 1) // TIMELINE_PAGE_SIZE)
    if page > page_count:
        raise KeyError(page)
    end = total - (page - 1) * TIMELINE_PAGE_SIZE
    start = max(0, end - TIMELINE_PAGE_SIZE)
    visible = ordered[start:end]
    by_id = {event.event_id: event for event in ordered}
    rows = "".join(_event_row(event, state, by_id) for event in visible)
    older = (
        f'<a rel="next" href="{view_href(state.project_id, "timeline", page=page + 1)}">Older events</a>'
        if start > 0
        else '<span class="pagination-disabled">No older events</span>'
    )
    newer = (
        f'<a rel="prev" href="{view_href(state.project_id, "timeline", page=page - 1)}">Newer events</a>'
        if page > 1
        else '<span class="pagination-disabled">Newest page</span>'
    )
    shown = f"{start + 1}-{end}" if total else "0"
    return f"""
      <p class="timeline-trust-cue">Deterministic display order; cross-host timestamps do not establish causality.</p>
      <div class="timeline-legend"><span class="legend-milestone">Milestone</span><span class="legend-task">Task</span><span class="legend-decision">Decision</span><span class="legend-finding">Finding</span><span class="legend-attempt">Attempt</span><span class="legend-handoff">Handoff</span><span class="legend-correction">Correction</span></div>
      <nav class="timeline-pagination" aria-label="Timeline pages"><span>Showing {html_text(shown)} of {html_text(total)} events</span><div>{older}{newer}</div></nav>
      <section class="event-list timeline">{rows or '<p class="empty">No canonical events recorded.</p>'}</section>
      <nav class="timeline-pagination timeline-pagination-bottom" aria-label="Timeline pages"> <span>Page {html_text(page)} of {html_text(page_count)}</span><div>{older}{newer}</div></nav>
      <details class="methodology"><summary>How timeline display order is determined</summary><p><strong>Deterministic display order, not inferred causality.</strong> Events are shown oldest to newest by occurred_at, host_id, host_sequence, and event_id. Cross-host timestamps are presentation metadata and do not establish causal order. Per-host sequence and explicit event references remain the available ordering evidence.</p></details>
    """


def render_agent_brief(state: ProjectState) -> str:
    briefing = render_briefing(state)
    return f"""
      <section class="brief-panel">
        <div class="section-heading"><div><p class="micro-label">Deterministic agent-facing artifact</p><h3>Complete project briefing</h3></div><span>{html_text(state.source_event_count)} source events</span></div>
        <pre>{html_text(briefing)}</pre>
        <p class="fingerprint">Source fingerprint: {html_text(state.source_fingerprint)}</p>
      </section>
    """


def render_view(
    view: str,
    state: ProjectState,
    events: list[CanonicalEvent],
    timeline_page: int = 1,
) -> str:
    if view == "overview":
        return render_overview(state)
    if view == "recent":
        return render_recent(state, events)
    if view == "decisions":
        return render_decisions(state, events)
    if view == "forward":
        return render_forward(state)
    if view == "timeline":
        return render_timeline(state, events, timeline_page)
    if view == "agent-brief":
        return render_agent_brief(state)
    raise KeyError(view)
