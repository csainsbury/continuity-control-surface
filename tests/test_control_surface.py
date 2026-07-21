from __future__ import annotations

import os
import shlex
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from control_surface.demo import (
    AGENT_READY_PROJECT_ID,
    BLOCKED_PROJECT_ID,
    HOST_FIELD,
    HOST_STUDIO,
    READY_PROJECT_ID,
    run_judge_demo,
)
from control_surface.web import (
    attention_badges,
    portfolio_app,
    portfolio_sort_key,
    render_portfolio,
)
from pccp.briefing import render_briefing
from pccp.event_store import EventStore
from pccp.ids import new_id
from pccp.local_queue import LocalQueue
from pccp.projection import ProjectState, project


def _state(name: str, attention: str | None) -> ProjectState:
    state = ProjectState(
        project_id=f"project-{name.casefold()}",
        name=name,
        source_event_count=0,
        source_fingerprint="test",
    )
    if attention == "NEEDS HUMAN":
        state.human_review_required = True
    elif attention == "BLOCKED":
        state.tasks["blocked"] = [{"title": "Blocked"}]
    elif attention == "READY":
        state.agent_next_actions = [{"title": "Ready"}]
    return state


def test_portfolio_attention_priority_precedes_alphabetical_order():
    states = [
        _state("Able", None),
        _state("Aaron", "READY"),
        _state("Aardvark", "BLOCKED"),
        _state("Zulu", "NEEDS HUMAN"),
        _state("Alpha", "NEEDS HUMAN"),
    ]
    ordered = sorted(states, key=portfolio_sort_key)
    assert [state.name for state in ordered] == [
        "Alpha",
        "Zulu",
        "Aardvark",
        "Aaron",
        "Able",
    ]


def test_judge_demo_exercises_offline_replay_and_fresh_context(tmp_path: Path):
    result = run_judge_demo(tmp_path / "judge")
    assert result.studio_pending_offline == 20
    assert result.field_pending_offline == 7
    assert result.accepted_before_lost_ack == 20
    assert result.duplicate_replay_count == 20
    assert result.field_accepted_count == 7
    assert result.fresh_context_project_id == READY_PROJECT_ID

    store = EventStore(result.central_db)
    assert store.count() == 27
    ready = project(store.events_for_project(READY_PROJECT_ID), READY_PROJECT_ID)
    blocked = project(store.events_for_project(BLOCKED_PROJECT_ID), BLOCKED_PROJECT_ID)
    agent_ready = project(store.events_for_project(AGENT_READY_PROJECT_ID), AGENT_READY_PROJECT_ID)
    assert attention_badges(ready) == ("NEEDS HUMAN", "READY")
    assert attention_badges(blocked) == ("BLOCKED",)
    assert attention_badges(agent_ready) == ("READY",)
    assert result.briefing_path.read_text(encoding="utf-8") == render_briefing(ready)
    assert render_portfolio(store) == render_portfolio(store)
    repeated = run_judge_demo(tmp_path / "judge-repeat")
    assert repeated.briefing_path.read_bytes() == result.briefing_path.read_bytes()

    status_by_host = {
        HOST_STUDIO: LocalQueue(tmp_path / "judge" / "relay-studio.sqlite").status(),
        HOST_FIELD: LocalQueue(tmp_path / "judge" / "relay-field.sqlite").status(),
    }
    assert status_by_host[HOST_STUDIO]["counts"] == {
        "pending": 0,
        "acknowledged": 20,
        "rejected": 0,
    }
    assert status_by_host[HOST_FIELD]["counts"] == {
        "pending": 0,
        "acknowledged": 7,
        "rejected": 0,
    }


def test_portfolio_is_one_read_only_selectable_page(tmp_path: Path):
    result = run_judge_demo(tmp_path / "portfolio")
    client = TestClient(portfolio_app(EventStore(result.central_db), demo_mode=True))

    default = client.get("/")
    assert default.status_code == 200
    assert "Control Surface" in default.text
    assert "Release Relay" in default.text
    assert "Schema Harbor" in default.text
    assert "Briefing Forge" in default.text
    assert default.text.count("Demo workspace") == 1
    assert "synthetic" not in default.text.lower()
    assert "NEEDS HUMAN" in default.text
    assert "BLOCKED" in default.text
    assert "READY" in default.text
    assert "Release Relay" in default.text
    assert "Prepare release candidate" in default.text
    assert "Current milestone" in default.text
    assert "source events" not in default.text
    assert "Orientation spine" in default.text
    assert "Complete project briefing" not in default.text
    assert default.headers["cache-control"] == "no-store"
    assert "default-src 'none'" in default.headers["content-security-policy"]

    selected = client.get("/", params={"project": BLOCKED_PROJECT_ID})
    assert selected.status_code == 200
    assert 'aria-current="page"' in selected.text
    assert selected.text.count('class="project-row is-active"') == 1
    assert (
        'class="project-row is-active" href="?project=prj_00000000000000000000000002&amp;view=overview" aria-current="true"'
        in selected.text
    )
    assert "Schema Harbor" in selected.text
    assert client.get("/", params={"project": "prj_00000000000000000000000099"}).status_code == 404
    assert client.get("/", params={"view": "unknown"}).status_code == 404
    assert client.post("/").status_code == 405
    assert client.get("/v1/projects").status_code == 404


def test_projected_values_are_html_escaped(tmp_path: Path):
    project_id = new_id("prj")
    queue = LocalQueue(
        tmp_path / "relay.sqlite", now=lambda: datetime(2026, 7, 18, tzinfo=timezone.utc)
    )
    event = queue.enqueue(
        {
            "schema_version": 1,
            "event_type": "core.project.created",
            "workspace_id": new_id("ws"),
            "project_id": project_id,
            "session_id": new_id("ses"),
            "host_id": "host_escape-test",
            "actor_id": "actor_escape-test",
            "actor_snapshot": {"type": "agent", "harness": "test", "model": "test"},
            "occurred_at": "2026-07-18T00:00:00+00:00",
            "idempotency_key": "escape-test",
            "payload": {
                "name": '<script>alert("projected")</script>',
                "purpose": '"><img src=x onerror=alert(1)>',
                "stable_constraints": ["<b>not markup</b>"],
                "tags": [],
            },
            "evidence_refs": [],
            "supersedes": [],
            "confidence": "tested",
            "human_review_required": False,
        }
    ).event
    store = EventStore(tmp_path / "central.sqlite")
    assert store.ingest(event).status == "accepted"

    response = TestClient(portfolio_app(store)).get("/")
    assert response.status_code == 200
    assert '<script>alert("projected")</script>' not in response.text
    assert "<img src=x onerror=alert(1)>" not in response.text
    assert "<b>not markup</b>" not in response.text
    assert "&lt;script&gt;alert" in response.text
    assert "&lt;img src=x onerror=alert(1)&gt;" in response.text
    assert "&lt;b&gt;not markup&lt;/b&gt;" in response.text


def test_surface_judge_demo_prints_one_exact_follow_up_command(tmp_path: Path):
    output_dir = tmp_path / "cli-demo"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "control_surface.cli",
            "judge-demo",
            "--output-dir",
            str(output_dir),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    display_path = os.path.relpath(output_dir.resolve() / "central.sqlite", Path.cwd())
    expected = f"Next command: uv run surface serve --central-db {display_path} --demo-mode"
    assert completed.stdout.splitlines()[-1] == expected
    displayed_command = shlex.split(
        completed.stdout.splitlines()[-1].removeprefix("Next command: ")
    )
    assert not Path(displayed_command[-2]).is_absolute()
    assert "understood" not in completed.stdout.lower()
    assert "Deterministic fresh-context briefing retrieved" in completed.stdout


def test_surface_judge_demo_default_output_uses_safe_relative_paths(tmp_path: Path):
    completed = subprocess.run(
        [sys.executable, "-m", "control_surface.cli", "judge-demo"],
        check=True,
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    assert completed.stdout.splitlines()[-1] == (
        "Next command: uv run surface serve --central-db control-surface-demo/central.sqlite"
        " --demo-mode"
    )
    assert "written to control-surface-demo/fresh-context-briefing.txt" in completed.stdout
    assert str(tmp_path) not in completed.stdout


def test_surface_cli_retains_pccp_commands():
    completed = subprocess.run(
        [sys.executable, "-m", "control_surface.cli", "--help"],
        check=True,
        capture_output=True,
        text=True,
    )
    for command in (
        "init",
        "enqueue",
        "queue-status",
        "sync-once",
        "brief",
        "export",
        "import",
        "central-serve",
        "relay-serve",
        "serve",
        "judge-demo",
    ):
        assert command in completed.stdout
