from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from control_surface.demo import READY_PROJECT_ID, WORKSPACE_ID, run_judge_demo
from control_surface.execution import execution_rows
from control_surface.execution_tui import (
    _navigation_failure_message,
    _selected_index,
    dashboard_lines,
)
from control_surface.presence_models import new_operational_id
from control_surface.presence_store import PresenceStore
from pccp.event_store import EventStore


def test_text_dashboard_keeps_four_parallel_surfaces_distinct_and_actionable(tmp_path: Path):
    result = run_judge_demo(tmp_path / "judge")
    presence = PresenceStore(
        tmp_path / "presence" / "presence.sqlite",
        now=lambda: datetime(2026, 7, 19, tzinfo=timezone.utc),
    )
    surfaces = []
    for number, label, harness, model in (
        (1, "Claude A", "claude", "opus-4.1"),
        (2, "Claude B", "claude", "sonnet-4"),
        (3, "GPT A", "codex", "gpt-5.6-sol"),
        (4, "GPT B", "codex", "gpt-5.6-sol"),
    ):
        surfaces.append(
            presence.register(
                surface_incarnation_id=new_operational_id("srf"),
                workspace_id=WORKSPACE_ID,
                project_id=READY_PROJECT_ID,
                session_id=f"ses_{number:026d}",
                host_id="host_tui-test",
                actor_id="actor_tui-test",
                adapter="zellij-current" if number in (3, 4) else "generic",
                adapter_version="0.42.2" if number in (3, 4) else "manual-1",
                harness=harness,
                model=model,
                local_label=label,
                lease_seconds=300,
                native_zellij_session="shared-container" if number in (3, 4) else None,
            )[0]
        )
    presence.set_mode(
        surfaces[-1].surface_incarnation_id,
        "waiting_human",
        reported_by="user",
        report_source="user",
    )
    rows = execution_rows(EventStore(result.central_db), presence)
    lines = dashboard_lines(rows, width=180)
    text = "\n".join(lines)
    assert len(rows) == 4
    for label in ("Claude A", "Claude B", "GPT A", "GPT B"):
        assert text.count(label) == 1
    assert "WAITING FOR YOU  GPT B" in text
    assert "Project attention:" in text
    assert "Session objective:" in text
    assert "Next action:" in text
    assert "[OPEN]" in text


def test_text_dashboard_uses_local_objective_and_no_milestone_fallback(tmp_path: Path):
    result = run_judge_demo(tmp_path / "judge")
    presence = PresenceStore(tmp_path / "presence" / "presence.sqlite")
    surface = presence.register(
        surface_incarnation_id=new_operational_id("srf"),
        workspace_id=WORKSPACE_ID,
        project_id=READY_PROJECT_ID,
        session_id="ses_00000000000000000000000099",
        host_id="host_tui-test",
        actor_id="actor_tui-test",
        adapter="generic",
        adapter_version="manual-1",
        harness="codex",
        model="gpt-5.6-sol",
        local_label="No objective",
        lease_seconds=300,
    )[0]
    rows = execution_rows(EventStore(result.central_db), presence)
    assert rows[0].surface.surface_incarnation_id == surface.surface_incarnation_id
    assert "Session objective: No session objective recorded." in "\n".join(
        dashboard_lines(rows, width=180)
    )


def test_text_dashboard_keeps_selected_details_visible_in_a_24_line_viewport(
    tmp_path: Path,
):
    result = run_judge_demo(tmp_path / "judge")
    presence = PresenceStore(tmp_path / "presence" / "presence.sqlite")
    surface = presence.register(
        surface_incarnation_id="srf_00000000000000000000000000000100",
        workspace_id=WORKSPACE_ID,
        project_id=READY_PROJECT_ID,
        session_id="ses_00000000000000000000000100",
        host_id="host_tui-test",
        actor_id="actor_tui-test",
        adapter="generic",
        adapter_version="manual-1",
        harness="codex",
        model="gpt-5.6-sol",
        local_label="Surface 00",
        lease_seconds=300,
    )[0]
    base = execution_rows(EventStore(result.central_db), presence)[0]
    rows = []
    for index in range(20):
        surface_id = f"srf_{index + 100:032x}"
        cloned_surface = surface.model_copy(
            update={"surface_incarnation_id": surface_id, "local_label": f"Surface {index:02d}"}
        )
        rows.append(
            replace(
                base,
                surface=cloned_surface,
                snapshot=base.snapshot.model_copy(update={"surface_incarnation_id": surface_id}),
                display_label=f"Surface {index:02d}",
            )
        )

    for selected in (0, 10, 19):
        lines = dashboard_lines(rows, selected=selected, width=100, height=24)
        text = "\n".join(lines)
        assert len(lines) <= 24
        assert f"> UNKNOWN          Surface {selected:02d}" in text
        assert "Project attention:" in text
        assert "Session objective:" in text
        assert "Next action:" in text
        assert "Navigation:" in text
        assert "[Enter/o] open" in text

    filtered = "\n".join(dashboard_lines([rows[10]], height=24, width=100))
    assert "> UNKNOWN          Surface 10" in filtered
    assert "Session objective:" in filtered
    assert "Navigation:" in filtered
    assert "[Enter/o] open" in filtered

    assert "No terminal surfaces registered." in "\n".join(dashboard_lines([], height=24))
    assert "No surfaces match the filter." in "\n".join(
        dashboard_lines([], height=24, empty_message="No surfaces match the filter.")
    )


def test_text_dashboard_never_emits_controls_from_legacy_display_values(tmp_path: Path):
    result = run_judge_demo(tmp_path / "judge")
    presence = PresenceStore(tmp_path / "presence" / "presence.sqlite")
    surface = presence.register(
        surface_incarnation_id="srf_00000000000000000000000000000121",
        workspace_id=WORKSPACE_ID,
        project_id=READY_PROJECT_ID,
        session_id="ses_00000000000000000000000121",
        host_id="host_tui-test",
        actor_id="actor_tui-test",
        adapter="generic",
        adapter_version="manual-1",
        harness="codex",
        model="gpt-5.6-sol",
        local_label="Safe",
        lease_seconds=300,
    )[0]
    base = execution_rows(EventStore(result.central_db), presence)[0]
    hostile_surface = surface.model_copy(
        update={"local_label": "bad\x1b[31m", "harness": "bad\nname", "model": "bad\tmodel"}
    )
    hostile = replace(base, surface=hostile_surface, display_label="bad\rlabel")
    rendered = "\n".join(dashboard_lines([hostile], width=180))
    assert "\x1b" not in rendered
    assert "\r" not in rendered
    assert "\t" not in rendered
    assert "bad\nname" not in rendered
    assert "[unsafe display value]" in rendered


def test_tui_selection_uses_source_qualified_identity_for_colliding_surface_ids(
    tmp_path: Path,
):
    result = run_judge_demo(tmp_path / "judge")
    presence = PresenceStore(tmp_path / "presence" / "presence.sqlite")
    surface = presence.register(
        surface_incarnation_id="srf_00000000000000000000000000000131",
        workspace_id=WORKSPACE_ID,
        project_id=READY_PROJECT_ID,
        session_id="ses_00000000000000000000000131",
        host_id="host_tui-test",
        actor_id="actor_tui-test",
        adapter="generic",
        adapter_version="manual-1",
        harness="codex",
        model="gpt-5.6-sol",
        local_label="Local collision",
        lease_seconds=300,
    )[0]
    local = execution_rows(EventStore(result.central_db), presence)[0]
    remote = replace(
        local,
        source_key=f"remote/lab-linux/{surface.surface_incarnation_id}",
        display_label="Remote collision",
    )
    reordered = [remote, local]
    assert _selected_index(reordered, local.source_key, 0) == 1
    assert _selected_index([remote], local.source_key, 0) == 0
    assert _selected_index(reordered, remote.source_key, 1) == 0


def test_tui_navigation_failure_message_is_bounded():
    message = _navigation_failure_message()
    assert message == "Terminal navigation failed; target is unavailable or stale."
    assert "/" not in message
