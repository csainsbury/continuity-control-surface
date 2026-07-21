from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, replace
from urllib.parse import urlencode

from pccp.domain import CanonicalEvent
from pccp.event_store import EventStore
from pccp.projection import ProjectState, project

from .continuity_join import ContinuitySummary, join_surface
from .explorer import html_text
from .navigation import NavigationAction, navigation_action
from .presence_models import PresenceSnapshot, SurfaceRegistration
from .presence_store import PresenceNotFound, PresenceStore
from .remote_registry import RemoteRegistry

VIEW_LINKS = (
    ("overview", "Overview"),
    ("recent", "Recent"),
    ("decisions", "Decisions"),
    ("forward", "Forward"),
    ("timeline", "Timeline"),
    ("agent-brief", "Agent Brief"),
)

_LOCAL_ROW_KEY = re.compile(r"^local/(srf_[0-9a-f]{32})$")
_REMOTE_ROW_KEY = re.compile(r"^remote/([a-z0-9][a-z0-9._-]{1,62})/(srf_[0-9a-f]{32})$")
_CLOSED_NAVIGATION_LIMITATION = "Closed surface lifetime ended; navigation is disabled."
_ITERM2_OBSERVE_ONLY = (
    "iTerm2 session identity is validated; exact visible reveal is unavailable — observe-only."
)


@dataclass(frozen=True)
class ExecutionFilters:
    project_id: str | None = None
    harness: str | None = None
    model: str | None = None
    mode: str | None = None
    observation: str | None = None
    continuity: str | None = None
    refresh_seconds: int | None = None
    show_filters: bool = False


@dataclass(frozen=True)
class ExecutionRow:
    source_key: str
    surface: SurfaceRegistration | PresenceSnapshot
    snapshot: PresenceSnapshot
    continuity: ContinuitySummary
    project_state: ProjectState | None
    project_name: str
    purpose: str
    milestone: str
    work_session_objective: str | None
    human_attention: str | None
    next_human_action: str | None
    next_agent_action: str | None
    command_preview: str | None
    navigation_href: str | None
    navigation_label: str | None
    navigation: NavigationAction | None
    location: str
    display_label: str
    pulled_at: str | None = None


@dataclass(frozen=True)
class ExecutionSummary:
    waiting_human: int
    observed: int
    stale: int
    handoff_at_risk: int
    unassigned: int


def local_execution_row_key(surface_incarnation_id: str) -> str:
    candidate = f"local/{surface_incarnation_id}"
    if not _LOCAL_ROW_KEY.fullmatch(candidate):
        raise ValueError("invalid local execution row identity")
    return candidate


def remote_execution_row_key(remote_alias: str, surface_incarnation_id: str) -> str:
    candidate = f"remote/{remote_alias}/{surface_incarnation_id}"
    if not _REMOTE_ROW_KEY.fullmatch(candidate):
        raise ValueError("invalid remote execution row identity")
    return candidate


def validate_execution_row_key(value: str) -> str:
    if _LOCAL_ROW_KEY.fullmatch(value) or _REMOTE_ROW_KEY.fullmatch(value):
        return value
    raise ValueError("invalid execution row identity")


def _task_text(task: dict[str, object] | None) -> str | None:
    if not task:
        return None
    title = str(task.get("title") or "Untitled task")
    objective = str(task.get("objective") or "")
    return f"{title}: {objective}" if objective else title


def _human_attention(state: ProjectState | None) -> str | None:
    if state is None:
        return None
    if state.decision_requests:
        return str(state.decision_requests[-1]["question"])
    if state.tasks["blocked"]:
        task = state.tasks["blocked"][0]
        reason = task.get("status_reason") or task.get("objective")
        return f"{task['title']}: {reason}"
    return _task_text(state.human_next_actions[0] if state.human_next_actions else None)


def _session_objective(
    surface: SurfaceRegistration | PresenceSnapshot,
    continuity: ContinuitySummary,
    presence_store: PresenceStore,
) -> str | None:
    if isinstance(surface, SurfaceRegistration):
        try:
            explicit = presence_store.work_session(surface.session_id).objective
        except PresenceNotFound:
            explicit = None
        if explicit:
            return explicit
    return continuity.handoff_objective


def _attention_rank(row: ExecutionRow) -> int:
    mode = row.snapshot.reported_mode
    observation = row.snapshot.observation_state
    if observation == "observed" and mode == "waiting_human":
        return 0
    if (
        row.snapshot.observation_state in {"stale", "explicitly_closed"}
        and row.snapshot.continuity_state == "handoff_at_risk"
    ):
        return 1
    if observation == "observed" and mode == "prompt_ready":
        return 2
    if row.continuity.ownership_conflict:
        return 3
    if observation in {"stale", "unknown"} or (
        mode == "unknown" and observation != "explicitly_closed"
    ):
        return 4
    if observation == "observed" and mode == "idle":
        return 5
    if observation == "explicitly_closed":
        return 7
    return 6


def _priority_class(row: ExecutionRow) -> str:
    return {
        0: "waiting",
        1: "risk",
        2: "prompt",
        3: "conflict",
        4: "stale",
        5: "idle",
        6: "working",
        7: "closed",
    }[_attention_rank(row)]


def _navigation_policy(
    snapshot: PresenceSnapshot, action: NavigationAction | None
) -> tuple[PresenceSnapshot, NavigationAction | None]:
    if snapshot.observation_state == "explicitly_closed":
        return (
            snapshot.model_copy(
                update={
                    "navigation_capability": "observe_only",
                    "navigation_limitation": _CLOSED_NAVIGATION_LIMITATION,
                }
            ),
            None,
        )
    if snapshot.observation_state == "stale" and action is not None:
        action = replace(
            action,
            label="Attach to potentially stale Zellij session",
            limitation=(
                "Potentially stale container binding; attach remains session-level, "
                "not exact pane focus."
            ),
        )
        snapshot = snapshot.model_copy(update={"navigation_limitation": action.limitation})
    return snapshot, action


def execution_rows(event_store: EventStore, presence_store: PresenceStore) -> list[ExecutionRow]:
    events = event_store.all_events()
    surfaces = presence_store.list()
    cached_surfaces = RemoteRegistry(presence_store).cached_surfaces()
    observations = {
        surface.surface_incarnation_id: presence_store.observation_state(surface)
        for surface in surfaces
    }
    ownership: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for surface in [*surfaces, *(cached.snapshot for cached in cached_surfaces)]:
        ownership[surface.session_id].add((surface.workspace_id, surface.project_id))
    events_by_project: dict[str, list[CanonicalEvent]] = defaultdict(list)
    for event in events:
        events_by_project[event.project_id].append(event)
    states = {
        project_id: project(project_events, project_id)
        for project_id, project_events in events_by_project.items()
    }
    rows: list[ExecutionRow] = []
    for surface in surfaces:
        continuity = join_surface(
            surface,
            events,
            observation_state=observations[surface.surface_incarnation_id],
            ownership_conflict=len(ownership[surface.session_id]) > 1,
        )
        snapshot = presence_store.base_snapshot(
            surface,
            continuity_state=continuity.state,
            continuity_reason=continuity.reason,
        )
        state = states.get(surface.project_id)
        milestone = state.current_milestone if state else None
        milestone_text = (
            f"{milestone['title']}: {milestone['objective']}"
            if milestone
            else "No current milestone recorded."
        )
        action = navigation_action(surface)
        snapshot, action = _navigation_policy(snapshot, action)
        rows.append(
            ExecutionRow(
                source_key=local_execution_row_key(surface.surface_incarnation_id),
                surface=surface,
                snapshot=snapshot,
                continuity=continuity,
                project_state=state,
                project_name=(state.name if state and state.name else "Unassigned"),
                purpose=(
                    state.purpose if state and state.purpose else "No project purpose recorded."
                ),
                milestone=milestone_text,
                work_session_objective=_session_objective(surface, continuity, presence_store),
                human_attention=_human_attention(state),
                next_human_action=_task_text(
                    state.human_next_actions[0] if state and state.human_next_actions else None
                ),
                next_agent_action=_task_text(
                    state.agent_next_actions[0] if state and state.agent_next_actions else None
                ),
                command_preview=action.command_preview if action else None,
                navigation_href=action.href if action else None,
                navigation_label=action.label if action else None,
                navigation=action,
                location=f"local · {snapshot.host_alias}",
                display_label=surface.local_label or "Unlabelled surface",
            )
        )
    for cached in cached_surfaces:
        source = cached.snapshot
        continuity = join_surface(
            source,
            events,
            observation_state=source.observation_state,
            ownership_conflict=len(ownership[source.session_id]) > 1,
        )
        action = None
        snapshot = source.model_copy(
            update={
                "host_reachability": "remote_cached",
                "host_trust": "ssh_config",
                "continuity_state": continuity.state,
                "continuity_reason": continuity.reason,
                "navigation_capability": "observe_only",
                "navigation_limitation": (
                    _ITERM2_OBSERVE_ONLY
                    if cached.local_iterm_session_id
                    else "No owner-local iTerm2 binding has been recorded for this remote surface."
                ),
            }
        )
        snapshot, action = _navigation_policy(snapshot, action)
        state = states.get(source.project_id)
        milestone = state.current_milestone if state else None
        milestone_text = (
            f"{milestone['title']}: {milestone['objective']}"
            if milestone
            else "No current milestone recorded."
        )
        label = (
            cached.local_label or f"{cached.remote_alias} · {source.surface_incarnation_id[-6:]}"
        )
        rows.append(
            ExecutionRow(
                source_key=remote_execution_row_key(
                    cached.remote_alias, source.surface_incarnation_id
                ),
                surface=source,
                snapshot=snapshot,
                continuity=continuity,
                project_state=state,
                project_name=(state.name if state and state.name else "Unassigned"),
                purpose=(
                    state.purpose if state and state.purpose else "No project purpose recorded."
                ),
                milestone=milestone_text,
                work_session_objective=continuity.handoff_objective,
                human_attention=_human_attention(state),
                next_human_action=_task_text(
                    state.human_next_actions[0] if state and state.human_next_actions else None
                ),
                next_agent_action=_task_text(
                    state.agent_next_actions[0] if state and state.agent_next_actions else None
                ),
                command_preview=action.command_preview if action else None,
                navigation_href=action.href if action else None,
                navigation_label=action.label if action else None,
                navigation=action,
                location=f"remote cache · {cached.remote_alias}",
                display_label=label,
                pulled_at=cached.pulled_at.isoformat(),
            )
        )
    return sorted(
        rows,
        key=lambda row: (
            _attention_rank(row),
            row.project_name.casefold(),
            row.display_label.casefold(),
            row.source_key,
        ),
    )


def _matches(row: ExecutionRow, filters: ExecutionFilters) -> bool:
    return all(
        (
            filters.project_id is None or row.surface.project_id == filters.project_id,
            filters.harness is None or row.surface.harness == filters.harness,
            filters.model is None or row.surface.model == filters.model,
            filters.mode is None or row.snapshot.reported_mode == filters.mode,
            filters.observation is None or row.snapshot.observation_state == filters.observation,
            filters.continuity is None or row.snapshot.continuity_state == filters.continuity,
        )
    )


def _summary(rows: list[ExecutionRow]) -> ExecutionSummary:
    return ExecutionSummary(
        waiting_human=sum(
            row.snapshot.observation_state == "observed"
            and row.snapshot.reported_mode == "waiting_human"
            for row in rows
        ),
        observed=sum(row.snapshot.observation_state == "observed" for row in rows),
        stale=sum(row.snapshot.observation_state == "stale" for row in rows),
        handoff_at_risk=sum(row.snapshot.continuity_state == "handoff_at_risk" for row in rows),
        unassigned=sum(row.project_state is None for row in rows),
    )


def _filter_query(filters: ExecutionFilters) -> dict[str, str]:
    values = {
        "project": filters.project_id,
        "harness": filters.harness,
        "model": filters.model,
        "mode": filters.mode,
        "observation": filters.observation,
        "continuity": filters.continuity,
        "refresh": (str(filters.refresh_seconds) if filters.refresh_seconds is not None else None),
        "filters": "show" if filters.show_filters else None,
    }
    return {key: value for key, value in values.items() if value is not None}


def _execution_url(filters: ExecutionFilters) -> str:
    query = urlencode(_filter_query(filters))
    return "/execution" + (f"?{query}" if query else "")


def _option(value: str, label: str, selected: str | None) -> str:
    selection = " selected" if value == (selected or "") else ""
    return f'<option value="{html_text(value)}"{selection}>{html_text(label)}</option>'


def _filter_controls(rows: list[ExecutionRow], filters: ExecutionFilters) -> str:
    projects = sorted(
        {(row.surface.project_id, row.project_name) for row in rows},
        key=lambda item: (item[1].casefold(), item[0]),
    )
    harnesses = sorted({row.surface.harness for row in rows if row.surface.harness})
    models = sorted({row.surface.model for row in rows if row.surface.model})
    modes = ("waiting_human", "prompt_ready", "working", "waiting_tool", "idle", "unknown")
    observations = ("observed", "stale", "explicitly_closed", "unknown")
    continuities = ("handoff_at_risk", "handoff_confirmed", "handoff_unknown", "not_applicable")
    toggle_target = replace(filters, show_filters=not filters.show_filters)
    toggle_label = "Hide filters" if filters.show_filters else "Show filters"
    open_class = " is-open" if filters.show_filters else ""
    return f"""
      <a class="filter-toggle" href="{html_text(_execution_url(toggle_target))}">{toggle_label}</a>
      <form class="filters{open_class}" action="/execution" method="get" aria-label="Filter terminal surfaces">
        <label>Project<select name="project">{_option("", "All projects", filters.project_id)}{"".join(_option(project_id, name, filters.project_id) for project_id, name in projects)}</select></label>
        <label>Harness<select name="harness">{_option("", "All harnesses", filters.harness)}{"".join(_option(value, value, filters.harness) for value in harnesses)}</select></label>
        <label>Model<select name="model">{_option("", "All models", filters.model)}{"".join(_option(value, value, filters.model) for value in models)}</select></label>
        <label>Mode<select name="mode">{_option("", "All modes", filters.mode)}{"".join(_option(value, value.replace("_", " "), filters.mode) for value in modes)}</select></label>
        <label>Presence<select name="observation">{_option("", "All presence", filters.observation)}{"".join(_option(value, value.replace("_", " "), filters.observation) for value in observations)}</select></label>
        <label>Continuity<select name="continuity">{_option("", "All continuity", filters.continuity)}{"".join(_option(value, value.replace("_", " "), filters.continuity) for value in continuities)}</select></label>
        <label>Auto-refresh<select name="refresh">{_option("", "Off", str(filters.refresh_seconds) if filters.refresh_seconds else None)}{"".join(_option(str(value), f"{value} seconds", str(filters.refresh_seconds) if filters.refresh_seconds else None) for value in (5, 15, 30, 60))}</select></label>
        <div class="filter-actions"><button type="submit">Apply filters</button><a href="/execution">Clear</a></div>
      </form>
    """


def _mode_provenance(snapshot: PresenceSnapshot) -> str:
    if snapshot.reported_mode == "unknown":
        return "No explicit mode report."
    source = "user-explicit" if snapshot.report_source == "user" else "adapter-explicit"
    return f"{source} by {snapshot.reported_by} at {snapshot.reported_at.isoformat()}"


def _project_links(row: ExecutionRow) -> str:
    if row.project_state is None:
        return '<span class="quiet">No canonical project views available.</span>'
    links = "".join(
        f'<a href="/?{html_text(urlencode({"project": row.surface.project_id, "view": view}))}">{html_text(label)}</a>'
        for view, label in VIEW_LINKS
    )
    label = row.display_label
    return f'<nav class="project-links" aria-label="Open {html_text(row.project_name)} history for {html_text(label)}">{links}</nav>'


def _row(row: ExecutionRow, reveal_nonce: str | None) -> str:
    snapshot = row.snapshot
    surface = row.surface
    label = row.display_label
    tool = " / ".join(value for value in (surface.harness, surface.model) if value)
    source = (
        "user-explicit"
        if snapshot.report_source == "user"
        else "adapter-explicit"
        if snapshot.report_source == "adapter"
        else "not reported"
    )
    if row.navigation and row.navigation.adapter == "iterm2-current" and reveal_nonce is not None:
        navigation = f'<div class="navigation-preview"><form method="post" action="/execution/reveal"><input type="hidden" name="row_key" value="{html_text(row.source_key)}"><input type="hidden" name="reveal_nonce" value="{html_text(reveal_nonce)}"><button class="open-terminal" type="submit" aria-label="{html_text(row.navigation_label)} {html_text(label)}">{html_text(row.navigation_label)}</button></form><small>{html_text(snapshot.navigation_limitation)}</small></div>'
    elif row.navigation and row.navigation.adapter == "iterm2-current":
        navigation = f'<div class="navigation-preview quiet"><span>View only</span><small>{html_text(snapshot.navigation_limitation)}</small></div>'
    elif row.navigation_href:
        navigation = f'<div class="navigation-preview"><a class="open-terminal" href="{html_text(row.navigation_href)}" aria-label="{html_text(row.navigation_label)} {html_text(label)}">{html_text(row.navigation_label)}</a><small>{html_text(snapshot.navigation_limitation)}</small></div>'
    elif row.command_preview:
        navigation = f'<div class="navigation-preview"><span>{html_text(row.navigation_label or "Open terminal")}</span><code>{html_text(row.command_preview)}</code><small>{html_text(snapshot.navigation_limitation)}</small></div>'
    else:
        navigation = f'<div class="navigation-preview quiet"><span>View only</span><small>{html_text(snapshot.navigation_limitation)}</small></div>'
    current_objective = row.work_session_objective or "No session objective recorded."
    if row.continuity.ownership_conflict:
        attention_label = "Ownership conflict"
        attention_text = snapshot.continuity_reason
    elif snapshot.continuity_state == "handoff_at_risk":
        attention_label = "Continuity risk"
        attention_text = snapshot.continuity_reason
    elif snapshot.observation_state == "observed" and snapshot.reported_mode == "waiting_human":
        attention_label = "Project attention"
        attention_text = row.human_attention or "No current project attention item recorded."
    else:
        attention_label = "Session objective"
        attention_text = current_objective
    recorded = (
        ", ".join(
            f"{context.actor_type}:{context.actor_id} / {context.harness or 'unknown'} / {context.host_id}"
            for context in row.continuity.recorded_context
        )
        or "No exact-tuple semantic events recorded."
    )
    closed = snapshot.observation_state == "explicitly_closed"
    mode_class = "closed" if closed else snapshot.reported_mode.replace("_", "-")
    mode_label = "CLOSED" if closed else snapshot.reported_mode.replace("_", " ").upper()
    observation_label = (
        f"LAST MODE {snapshot.reported_mode.replace('_', ' ').upper()}"
        if closed
        else snapshot.observation_state.replace("_", " ").upper()
    )
    dom_id = row.source_key.replace("/", "-")
    return f"""
      <article class="surface-row priority-{html_text(_priority_class(row))}" id="surface-{html_text(dom_id)}">
        <header class="row-heading">
          <div class="surface-identity"><span class="mode mode-{html_text(mode_class)}">{html_text(mode_label)}</span><div><h3>{html_text(label)}</h3><p>{html_text(row.project_name)} · {html_text(tool or "Harness/model not supplied")} · {html_text(row.location)}</p></div></div>
          <div class="row-states"><span class="state-{html_text(snapshot.observation_state)}">{html_text(observation_label)}</span><span class="continuity-{html_text(snapshot.continuity_state.replace("_", "-"))}">{html_text(snapshot.continuity_state.replace("_", " ").upper())}</span>{'<span class="ownership-conflict">OWNERSHIP CONFLICT</span>' if row.continuity.ownership_conflict else ""}</div>
        </header>
        <div class="attention-line"><span>{html_text(attention_label)}</span><strong>{html_text(attention_text)}</strong><small>Observed <time datetime="{html_text(snapshot.observed_at.isoformat())}">{html_text(snapshot.observed_at.isoformat())}</time> · mode {html_text(source)}</small></div>
        <div class="row-actions">{navigation}</div>
        <details><summary aria-label="Inspect project and continuity context for {html_text(label)}">Project and continuity context</summary>
          {_project_links(row)}
          <dl class="context-grid">
            <div><dt>Purpose</dt><dd>{html_text(row.purpose)}</dd></div>
            <div><dt>Current milestone</dt><dd>{html_text(row.milestone)}</dd></div>
            <div><dt>Work-session objective</dt><dd>{html_text(current_objective)}</dd></div>
            <div><dt>Latest handoff</dt><dd>{html_text(row.continuity.handoff_objective or "No exact-session handoff visible.")}</dd></div>
            <div><dt>Next human action</dt><dd>{html_text(row.next_human_action or "None currently executable.")}</dd></div>
            <div><dt>Next agent action</dt><dd>{html_text(row.next_agent_action or "None currently executable.")}</dd></div>
          </dl>
        </details>
        <details><summary aria-label="Inspect operational detail for {html_text(label)}">Operational detail</summary>
          <dl class="forensic-grid">
            <div><dt>Surface</dt><dd>{html_text(snapshot.surface_incarnation_id)}</dd></div><div><dt>Session</dt><dd>{html_text(snapshot.session_id)}</dd></div>
            <div><dt>Operational row</dt><dd>{html_text(row.source_key)}</dd></div>
            <div><dt>Host identity</dt><dd>{html_text(snapshot.enrolled_host_id)} / {html_text(snapshot.host_incarnation_id)} / {html_text(snapshot.host_alias)}</dd></div>
            <div><dt>Trust</dt><dd>{html_text(snapshot.host_reachability)} / {html_text(snapshot.host_trust)}</dd></div>
            <div><dt>Observed at</dt><dd><time datetime="{html_text(snapshot.observed_at.isoformat())}">{html_text(snapshot.observed_at.isoformat())}</time></dd></div>
            <div><dt>Remote cache</dt><dd>{html_text(row.pulled_at or "Not remote; live local store read.")}</dd></div>
            <div><dt>Mode provenance</dt><dd>{html_text(_mode_provenance(snapshot))}</dd></div>
            <div><dt>Continuity basis</dt><dd>{html_text(snapshot.continuity_reason)} {html_text(row.continuity.semantic_event_count)} exact-tuple events; available-ledger coverage.</dd></div>
            <div><dt>Recorded actors</dt><dd>{html_text(recorded)}</dd></div>
          </dl>
        </details>
      </article>
    """


def render_execution(
    event_store: EventStore,
    presence_store: PresenceStore,
    filters: ExecutionFilters | None = None,
    *,
    demo_mode: bool = False,
    reveal_nonce: str | None = None,
) -> str:
    filters = filters or ExecutionFilters()
    rows = execution_rows(event_store, presence_store)
    visible_rows = [row for row in rows if _matches(row, filters)]
    summary = _summary(rows)
    rendered_rows = "".join(_row(row, reveal_nonce) for row in visible_rows)
    if not rendered_rows:
        rendered_rows = (
            '<section class="empty"><h2>No real terminal surfaces registered</h2><p>Activate one explicitly:</p><ol><li><code>eval "$(surface session start ... --format shell)"</code></li><li><code>surface terminal register --adapter ... --label "..."</code></li><li><code>eval "$(surface terminal zsh-init)"</code></li></ol></section>'
            if not rows
            else '<section class="empty"><h2>No matching surfaces</h2><p>No local surfaces match the selected filters.</p></section>'
        )
    refresh_meta = (
        f'<meta http-equiv="refresh" content="{html_text(filters.refresh_seconds)}">'
        if filters.refresh_seconds is not None
        else ""
    )
    refresh_url = html_text(_execution_url(filters))
    demo_banner = (
        '<div class="demo-banner" role="status">DEMO FIXTURES — NOT LIVE TERMINALS</div>'
        if demo_mode
        else ""
    )
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  {refresh_meta}
  <title>Execution | Control Surface</title>
  <style>
    :root {{ --ink:#172027; --muted:#66737c; --line:#d5dde1; --paper:#fff; --panel:#f3f5f6; --accent:#086c73; --human:#875000; --human-soft:#fff5df; --blocked:#a23a35; --ready:#246842; --info:#315e87; }}
    * {{ box-sizing:border-box; }} html,body {{ margin:0; max-width:100%; }}
    body {{ color:var(--ink); background:var(--paper); font-family:Inter,ui-sans-serif,system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif; font-size:14px; letter-spacing:0; }}
    a {{ color:var(--accent); }} a:focus-visible,summary:focus-visible,select:focus-visible,button:focus-visible {{ outline:3px solid #69aeb2; outline-offset:2px; }}
    .app-header {{ align-items:center; border-bottom:1px solid var(--line); display:flex; justify-content:space-between; min-height:74px; padding:14px 26px; }}
    .brand {{ align-items:center; display:flex; gap:12px; }} .brand-mark {{ background:var(--ink); border:6px solid var(--accent); box-shadow:inset 0 0 0 3px var(--paper); height:30px; width:30px; }}
    h1 {{ font-size:19px; margin:0; }} .tagline {{ color:var(--muted); font-size:12px; margin:3px 0 0; }}
    .global-nav {{ align-items:center; display:flex; gap:8px; }} .global-nav a {{ border-bottom:2px solid transparent; font-size:12px; font-weight:750; padding:8px; text-decoration:none; }} .global-nav a[aria-current="page"] {{ border-color:var(--accent); color:var(--ink); }}
    main {{ margin:0 auto; max-width:1500px; padding:24px clamp(16px,4vw,56px) 60px; }}
    .intro {{ align-items:start; display:flex; gap:28px; justify-content:space-between; }} .intro>div {{ min-width:0; }} .intro h2 {{ font-size:clamp(26px,3.5vw,42px); margin:2px 0 8px; }} .intro p {{ color:#39464e; line-height:1.45; margin:0; max-width:78ch; }}
    .eyebrow,.micro-label,dt,.navigation-preview span {{ color:var(--muted); font-size:9px; font-weight:800; text-transform:uppercase; }} .eyebrow {{ margin:0; }}
    .refresh {{ align-items:center; display:flex; gap:10px; white-space:nowrap; }}
    .summary-band {{ border-bottom:1px solid var(--line); border-top:1px solid var(--line); display:grid; grid-template-columns:repeat(5,minmax(0,1fr)); margin:22px 0 16px; }}
    .summary-band div {{ padding:12px 14px; }} .summary-band div+div {{ border-left:1px solid var(--line); }} .summary-band strong {{ display:block; font-size:22px; margin-top:3px; }}
    .filter-toggle {{ display:inline-block; font-size:12px; font-weight:750; margin:12px 0; }} .filters:not(.is-open) {{ display:none; }} .filters {{ align-items:end; background:var(--panel); display:grid; gap:8px; grid-template-columns:repeat(7,minmax(110px,1fr)) auto; padding:12px; }}
    .filters label {{ color:var(--muted); display:grid; font-size:9px; font-weight:800; gap:5px; text-transform:uppercase; }} select,button {{ background:var(--paper); border:1px solid #aeb9bf; border-radius:4px; color:var(--ink); font:inherit; min-height:36px; padding:6px 8px; }} button {{ background:var(--ink); color:var(--paper); cursor:pointer; font-weight:750; }} .filter-actions {{ align-items:center; display:flex; gap:9px; }}
    .queue-meta {{ align-items:center; display:flex; justify-content:space-between; margin:18px 0 8px; }} .queue-meta h2 {{ font-size:18px; margin:0; }} .queue-meta span {{ color:var(--muted); font-size:11px; }}
    .surface-list {{ display:grid; gap:9px; }} .surface-row {{ border:1px solid var(--line); border-left:4px solid var(--accent); border-radius:5px; min-width:0; padding:13px 15px; }} .surface-row.priority-waiting {{ border-left-color:var(--human); background:linear-gradient(90deg,var(--human-soft),#fff 28%); }} .surface-row.priority-risk,.surface-row.priority-conflict,.surface-row.priority-stale {{ border-left-color:var(--blocked); }} .surface-row.priority-prompt {{ border-left-color:var(--info); }} .surface-row.priority-idle,.surface-row.priority-working {{ border-left-color:#84929a; }}
    .row-heading,.surface-identity,.row-states,.row-actions {{ align-items:center; display:flex; }} .row-heading {{ gap:14px; justify-content:space-between; }} .surface-identity {{ gap:10px; min-width:0; }} .surface-identity h3 {{ font-size:16px; margin:0; overflow-wrap:anywhere; }} .surface-identity p {{ color:var(--muted); font-size:11px; margin:3px 0 0; }}
    .mode {{ border:1px solid currentColor; border-radius:4px; flex:0 0 auto; font-size:9px; font-weight:800; padding:4px 7px; }} .mode-waiting-human {{ background:var(--human-soft); color:var(--human); }} .mode-working,.mode-prompt-ready {{ color:var(--info); }}
    .row-states {{ gap:8px; }} .row-states span {{ font-size:9px; font-weight:800; text-transform:uppercase; white-space:nowrap; }} .state-observed,.continuity-handoff-confirmed {{ color:var(--ready); }} .state-stale,.state-explicitly-closed,.continuity-handoff-at-risk,.ownership-conflict {{ color:var(--blocked); }} .continuity-handoff-unknown {{ color:var(--human); }}
    .attention-line {{ align-items:baseline; border-bottom:1px solid var(--line); border-top:1px solid var(--line); display:grid; gap:10px; grid-template-columns:140px minmax(0,1fr) auto; margin-top:11px; padding:9px 0; }} .attention-line>span {{ color:var(--human); font-size:10px; font-weight:800; text-transform:uppercase; }} .attention-line strong {{ font-size:13px; }} .attention-line small {{ color:var(--muted); }}
    .context-grid,.forensic-grid {{ display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); margin:0; }} .context-grid>div {{ padding:10px 12px 8px 0; }} dt {{ margin-bottom:5px; }} dd {{ line-height:1.4; margin:0; overflow-wrap:anywhere; }}
    .row-actions {{ border-top:1px solid var(--line); gap:18px; justify-content:space-between; padding-top:9px; }} .project-links {{ display:flex; flex-wrap:wrap; gap:4px 12px; }} .project-links a {{ font-size:11px; font-weight:700; }}
    .navigation-preview {{ align-items:center; display:flex; gap:8px; min-width:0; }} .navigation-preview form {{ margin:0; }} .navigation-preview code {{ background:#20282d; border-radius:3px; color:#f5f7f8; overflow-wrap:anywhere; padding:6px 8px; }} .navigation-preview small {{ color:var(--muted); max-width:40ch; }} .open-terminal {{ background:var(--ink); border:0; border-radius:4px; color:var(--paper); cursor:pointer; font:inherit; font-size:11px; font-weight:800; padding:7px 10px; text-decoration:none; white-space:nowrap; }} .quiet {{ color:var(--muted); }}
    details {{ margin-top:8px; }} summary {{ color:var(--accent); cursor:pointer; font-size:11px; font-weight:750; }} .forensic-grid {{ background:var(--panel); gap:1px; margin-top:8px; }} .forensic-grid>div {{ background:var(--paper); padding:9px; }} .forensic-grid dd {{ font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; font-size:10px; }}
    .empty {{ border-top:1px solid var(--line); margin-top:12px; padding-top:24px; }} .empty li {{ margin:5px 0; overflow-wrap:anywhere; }} .empty code {{ white-space:normal; }}
    .demo-banner {{ background:#fff5df; border-bottom:1px solid #d8b866; color:#704600; font-size:11px; font-weight:850; padding:8px 26px; text-align:center; }}
    @media (max-width:1000px) {{ .filters {{ grid-template-columns:repeat(4,minmax(0,1fr)); }} .context-grid {{ grid-template-columns:repeat(2,minmax(0,1fr)); }} }}
    @media (max-width:680px) {{
      html,body {{ overflow-x:hidden; width:100%; }} .app-header {{ align-items:flex-start; flex-wrap:wrap; gap:5px; padding:13px 16px; }} .brand {{ min-width:0; }} .global-nav {{ gap:8px; justify-content:flex-start; width:100%; }} .global-nav a {{ padding:7px 0; }} main {{ min-width:0; padding:20px 16px 42px; }}
      .intro {{ flex-direction:column; gap:12px; min-width:0; }} .intro h2 {{ font-size:30px; overflow-wrap:anywhere; }} .refresh {{ flex-wrap:wrap; width:100%; }} .summary-band {{ grid-template-columns:repeat(2,minmax(0,1fr)); }} .summary-band div+div {{ border-left:0; }} .summary-band div:nth-child(even) {{ border-left:1px solid var(--line); }} .summary-band div:nth-child(n+3) {{ border-top:1px solid var(--line); }}
      .filters {{ grid-template-columns:repeat(2,minmax(0,1fr)); }} .filter-actions {{ min-height:36px; }} .row-heading {{ align-items:flex-start; flex-direction:column; }} .row-states {{ flex-wrap:wrap; }} .attention-line {{ grid-template-columns:minmax(0,1fr); gap:4px; }} .context-grid,.forensic-grid {{ grid-template-columns:minmax(0,1fr); }} .context-grid>div {{ border-top:1px solid var(--line); padding:9px 0; }} .row-actions,.navigation-preview {{ align-items:flex-start; flex-direction:column; }} .navigation-preview code,.navigation-preview small {{ max-width:100%; width:100%; }}
      .queue-meta {{ align-items:flex-start; flex-direction:column; gap:4px; }} .queue-meta span {{ white-space:normal; }} .surface-row {{ overflow:hidden; width:100%; }} .surface-identity {{ align-items:flex-start; flex-wrap:wrap; width:100%; }} .surface-identity>div {{ min-width:0; }} .surface-identity p {{ overflow-wrap:anywhere; }} .project-links {{ width:100%; }}
    }}
  </style>
</head>
<body>
  {demo_banner}
  <header class="app-header"><div class="brand"><span class="brand-mark" aria-hidden="true"></span><div><h1>Control Surface</h1><p class="tagline">Never lose the thread.</p></div></div><nav class="global-nav" aria-label="Primary"><a href="/">Portfolio</a><a href="/execution" aria-current="page">Execution</a></nav></header>
  <main>
    <section class="intro"><div><p class="eyebrow">Execution queue</p><h2>Which terminal needs attention?</h2><p>Explicit local presence and owner-pulled remote cache joined to deterministic project and exact-session history. Waiting state is reported, never inferred.</p></div><div class="refresh"><a href="{refresh_url}">Reread local state</a><span class="quiet">Read-only · no remote or network pull</span></div></section>
    <section class="summary-band" aria-label="Execution summary"><div><span class="micro-label">Waiting human</span><strong>{html_text(summary.waiting_human)}</strong></div><div><span class="micro-label">Observed</span><strong>{html_text(summary.observed)}</strong></div><div><span class="micro-label">Stale</span><strong>{html_text(summary.stale)}</strong></div><div><span class="micro-label">Handoff at risk</span><strong>{html_text(summary.handoff_at_risk)}</strong></div><div><span class="micro-label">Unassigned</span><strong>{html_text(summary.unassigned)}</strong></div></section>
    {_filter_controls(rows, filters)}
    <div class="queue-meta"><h2>Terminal surfaces</h2><span>{html_text(len(visible_rows))} of {html_text(len(rows))} shown · deterministic attention order</span></div>
    <section class="surface-list" aria-label="Terminal attention queue">{rendered_rows}</section>
  </main>
</body>
</html>"""
