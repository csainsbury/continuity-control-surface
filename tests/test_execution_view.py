from __future__ import annotations

import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

from fastapi.testclient import TestClient

from control_surface.demo import (
    BLOCKED_PROJECT_ID,
    READY_PROJECT_ID,
    WORKSPACE_ID,
    run_judge_demo,
)
from control_surface.execution import _summary, execution_rows, render_execution
from control_surface.navigation import NavigationAction
from control_surface.presence_models import new_operational_id
from control_surface.presence_store import PresenceStore
from control_surface.remote_registry import RemoteRegistry
from control_surface.web import portfolio_app, render_portfolio
from pccp.event_store import EventStore


class Clock:
    def __init__(self) -> None:
        self.value = datetime(2026, 7, 18, 16, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.value


def _reveal_form(html: str, row_key: str) -> dict[str, str]:
    pattern = (
        r'<form method="post" action="/execution/reveal">'
        r'<input type="hidden" name="row_key" value="' + re.escape(row_key) + r'">'
        r'<input type="hidden" name="reveal_nonce" value="([A-Za-z0-9_-]+)">'
    )
    match = re.search(pattern, html)
    assert match is not None
    return {"row_key": row_key, "reveal_nonce": match.group(1)}


def _register(
    store: PresenceStore,
    *,
    project_id: str,
    session_number: int,
    label: str,
    adapter: str = "generic",
    locator: str | None = None,
    lease_seconds: int = 300,
):
    return store.register(
        surface_incarnation_id=new_operational_id("srf"),
        workspace_id=WORKSPACE_ID,
        project_id=project_id,
        session_id=f"ses_{session_number:026d}",
        host_id="host_studio",
        actor_id="actor_execution-demo",
        adapter=adapter,
        adapter_version="0.42.2" if adapter == "zellij-current" else "manual-1",
        harness="claude" if label.startswith("Claude") else "codex",
        model="opus-4.1" if label.startswith("Claude") else "gpt-5.6-sol",
        local_label=label,
        lease_seconds=lease_seconds,
        native_zellij_session=locator,
    )[0]


def test_execution_route_is_opt_in_and_default_explorer_html_is_unchanged(tmp_path: Path):
    result = run_judge_demo(tmp_path / "judge")
    store = EventStore(result.central_db)
    expected = render_portfolio(store)
    default_client = TestClient(portfolio_app(store))
    assert default_client.get("/").text == expected
    assert default_client.get("/execution").status_code == 404

    presence = PresenceStore(tmp_path / "presence" / "presence.sqlite")
    configured = TestClient(portfolio_app(store, presence_store=presence))
    assert configured.get("/").text == render_portfolio(store, execution_enabled=True)
    assert 'href="/execution"' in configured.get("/").text
    execution = configured.get("/execution")
    assert execution.status_code == 200
    assert "No real terminal surfaces registered" in execution.text
    assert 'eval "$(surface session start ... --format shell)"' in execution.text
    assert 'surface terminal register --adapter ... --label "..."' in execution.text
    assert 'eval "$(surface terminal zsh-init)"' in execution.text
    assert ".intro&gt;div" not in execution.text
    assert ".intro>div { min-width:0; }" in execution.text
    assert ".empty code { white-space:normal; }" in execution.text
    assert "DEMO FIXTURES" not in execution.text

    fixture_client = TestClient(portfolio_app(store, demo_mode=True, presence_store=presence))
    assert "DEMO FIXTURES — NOT LIVE TERMINALS" in fixture_client.get("/execution").text


def test_execution_renders_every_parallel_surface_and_separate_dimensions(tmp_path: Path):
    result = run_judge_demo(tmp_path / "judge")
    event_store = EventStore(result.central_db)
    clock = Clock()
    presence = PresenceStore(tmp_path / "presence" / "presence.sqlite", now=clock)
    surfaces = [
        _register(
            presence,
            project_id=READY_PROJECT_ID,
            session_number=1,
            label="Claude A <review>",
        ),
        _register(
            presence,
            project_id=READY_PROJECT_ID,
            session_number=91,
            label="Claude B",
        ),
        _register(
            presence,
            project_id=READY_PROJECT_ID,
            session_number=92,
            label="GPT A",
            adapter="zellij-current",
            locator="shared-release",
            lease_seconds=1,
        ),
        _register(
            presence,
            project_id=READY_PROJECT_ID,
            session_number=93,
            label="GPT B",
            adapter="zellij-current",
            locator="shared-release",
        ),
        _register(
            presence,
            project_id=BLOCKED_PROJECT_ID,
            session_number=94,
            label="Expired import check",
            lease_seconds=1,
        ),
    ]
    presence.set_mode(
        surfaces[0].surface_incarnation_id,
        "working",
        reported_by="agent_execution-demo",
        report_source="adapter",
    )
    presence.set_mode(
        surfaces[3].surface_incarnation_id,
        "waiting_human",
        reported_by="user",
        report_source="user",
    )
    clock.value += timedelta(seconds=2)

    client = TestClient(portfolio_app(event_store, presence_store=presence))
    response = client.get("/execution")
    assert response.status_code == 200
    assert "Release Relay" in response.text
    assert "Schema Harbor" in response.text
    for surface in surfaces:
        assert response.text.count(f'id="surface-local-{surface.surface_incarnation_id}"') == 1
    assert "Claude A &lt;review&gt;" in response.text
    assert "Claude A <review>" not in response.text
    assert "Claude B" in response.text
    assert "GPT A" in response.text
    assert "GPT B" in response.text
    assert response.text.index("GPT B") < response.text.index("Claude A &lt;review&gt;")
    assert response.text.index("GPT A") < response.text.index("Claude A &lt;review&gt;")
    assert response.text.count("zellij attach shared-release") == 2
    assert (
        response.text.count(
            "Session-level navigation; may enter the Zellij container rather than the exact pane."
        )
        == 1
    )
    assert "Attach to potentially stale Zellij session" in response.text
    assert "Potentially stale container binding" in response.text
    assert "user-explicit by user" in response.text
    assert "adapter-explicit by agent_execution-demo" in response.text
    assert "Codex reported waiting" not in response.text
    assert "HANDOFF CONFIRMED" in response.text
    assert "HANDOFF UNKNOWN" in response.text
    assert "HANDOFF AT RISK" in response.text
    assert "STALE" in response.text
    assert "available-ledger coverage" in response.text
    assert "handoff missing" not in response.text.lower()
    assert "Which terminal needs attention?" in response.text
    assert "WAITING HUMAN" in response.text
    assert "Current milestone" in response.text
    assert "Work-session objective" in response.text
    assert "Next human action" in response.text
    assert "Next agent action" in response.text
    assert 'href="/?project=prj_00000000000000000000000001&amp;view=decisions"' in response.text
    assert 'href="/?project=prj_00000000000000000000000001&amp;view=forward"' in response.text
    assert "Operational detail" in response.text
    assert "dimensions" not in response.text
    assert ">Show filters</a>" in response.text
    assert 'class="filters"' in response.text
    assert "Reread local state" in response.text
    assert "no remote or network pull" in response.text
    assert response.headers["cache-control"] == "no-store"
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert client.post("/execution").status_code == 405
    assert client.get("/execution", headers={"host": "attacker.invalid"}).status_code == 400

    filtered = client.get(
        "/execution",
        params={
            "project": READY_PROJECT_ID,
            "harness": "codex",
            "model": "gpt-5.6-sol",
            "mode": "waiting_human",
            "observation": "observed",
            "continuity": "handoff_unknown",
            "refresh": 15,
        },
    )
    assert filtered.status_code == 200
    assert '<meta http-equiv="refresh" content="15">' in filtered.text
    assert "GPT B" in filtered.text
    assert "GPT A" not in filtered.text
    assert "Claude A &lt;review&gt;" not in filtered.text
    assert "1 of 5 shown" in filtered.text
    assert (
        client.get(
            "/execution?project=&harness=&model=&mode=&observation=&continuity=&refresh="
        ).status_code
        == 200
    )
    assert client.get("/execution", params={"refresh": "unsafe"}).status_code == 422
    expanded_filters = client.get("/execution", params={"filters": "show"})
    assert 'class="filters is-open"' in expanded_filters.text
    assert ">Hide filters</a>" in expanded_filters.text
    assert client.get("/execution", params={"filters": "invalid"}).status_code == 422

    for view in ("overview", "recent", "decisions", "forward", "timeline", "agent-brief"):
        assert (
            client.get("/", params={"project": READY_PROJECT_ID, "view": view}).status_code == 200
        )


def test_terminal_objective_prefers_local_binding_then_exact_handoff_never_attempt_like_events(
    tmp_path: Path,
):
    result = run_judge_demo(tmp_path / "judge")
    events = EventStore(result.central_db)
    presence = PresenceStore(tmp_path / "presence" / "presence.sqlite")
    _register(
        presence,
        project_id=READY_PROJECT_ID,
        session_number=1,
        label="Handoff fallback",
    )
    explicit = _register(
        presence,
        project_id=READY_PROJECT_ID,
        session_number=4,
        label="Explicit objective",
    )
    presence.ensure_work_session(
        WORKSPACE_ID,
        READY_PROJECT_ID,
        explicit.session_id,
        objective="Assemble the owner review packet",
    )
    response = TestClient(portfolio_app(events, presence_store=presence)).get("/execution")
    assert response.status_code == 200
    assert "Prepare the Atlas 1.4 release workflow for re-entry." in response.text
    assert "Assemble the owner review packet" in response.text
    assert "Check the Atlas 1.4 candidate against its recorded expectations." not in response.text


def test_no_session_objective_is_explicit_in_web(tmp_path: Path):
    result = run_judge_demo(tmp_path / "judge")
    presence = PresenceStore(tmp_path / "presence" / "presence.sqlite")
    _register(
        presence,
        project_id=READY_PROJECT_ID,
        session_number=99,
        label="No objective",
    )
    response = TestClient(
        portfolio_app(EventStore(result.central_db), presence_store=presence)
    ).get("/execution")
    assert "No session objective recorded." in response.text


def test_presence_never_changes_portfolio_attention_order_or_badges(tmp_path: Path):
    result = run_judge_demo(tmp_path / "judge")
    event_store = EventStore(result.central_db)
    before = render_portfolio(event_store, demo_mode=True, execution_enabled=True)
    presence = PresenceStore(tmp_path / "presence" / "presence.sqlite")
    surface = _register(
        presence,
        project_id=BLOCKED_PROJECT_ID,
        session_number=99,
        label="Waiting terminal",
    )
    presence.set_mode(
        surface.surface_incarnation_id,
        "waiting_human",
        reported_by="user",
        report_source="user",
    )
    client = TestClient(portfolio_app(event_store, demo_mode=True, presence_store=presence))
    assert client.get("/").text == before


def test_execution_attention_order_uses_current_presence_and_cross_cache_ownership(
    tmp_path: Path,
):
    result = run_judge_demo(tmp_path / "judge")
    events = EventStore(result.central_db)
    clock = Clock()
    presence = PresenceStore(tmp_path / "presence" / "presence.sqlite", now=clock)
    risk = _register(
        presence,
        project_id=BLOCKED_PROJECT_ID,
        session_number=201,
        label="Stale waiting risk",
        lease_seconds=1,
    )
    presence.set_mode(
        risk.surface_incarnation_id,
        "waiting_human",
        reported_by="user",
        report_source="user",
    )
    closed_risk = _register(
        presence,
        project_id=BLOCKED_PROJECT_ID,
        session_number=208,
        label="Closed handoff risk",
    )
    presence.close(closed_risk.surface_incarnation_id)
    clock.value += timedelta(seconds=2)

    waiting = _register(
        presence, project_id=READY_PROJECT_ID, session_number=202, label="Current waiting"
    )
    prompt = _register(
        presence, project_id=READY_PROJECT_ID, session_number=203, label="Prompt ready"
    )
    conflict = _register(
        presence, project_id=READY_PROJECT_ID, session_number=204, label="Conflict local"
    )
    _register(presence, project_id=READY_PROJECT_ID, session_number=205, label="Unknown mode")
    idle = _register(
        presence, project_id=READY_PROJECT_ID, session_number=206, label="Idle observed"
    )
    working = _register(
        presence, project_id=READY_PROJECT_ID, session_number=207, label="Working observed"
    )
    for surface, mode in (
        (waiting, "waiting_human"),
        (prompt, "prompt_ready"),
        (conflict, "working"),
        (idle, "idle"),
        (working, "working"),
    ):
        presence.set_mode(
            surface.surface_incarnation_id,
            mode,
            reported_by="agent_execution-demo",
            report_source="adapter",
        )

    remote_store = PresenceStore(
        tmp_path / "remote" / "presence.sqlite",
        now=clock,
        host_alias="remote-test",
    )
    remote_surface = remote_store.register(
        surface_incarnation_id="srf_00000000000000000000000000000204",
        workspace_id=WORKSPACE_ID,
        project_id=BLOCKED_PROJECT_ID,
        session_id=conflict.session_id,
        host_id="host_remote-test",
        actor_id="actor_remote-test",
        adapter="generic",
        adapter_version="manual-1",
        harness="codex",
        model="gpt-5.6-sol",
        local_label=None,
        lease_seconds=300,
    )[0]
    registry = RemoteRegistry(presence, now=clock)
    registry.enroll(
        remote_alias="lab-linux",
        ssh_target="lab-linux",
        remote_presence_db="/var/lib/control-surface/presence.sqlite",
    )
    registry.replace_snapshots("lab-linux", [remote_store.base_snapshot(remote_surface)])

    rows = execution_rows(events, presence)
    positions = {row.display_label: index for index, row in enumerate(rows)}
    conflict_rows = [row for row in rows if row.continuity.ownership_conflict]
    assert positions["Current waiting"] < positions["Stale waiting risk"]
    assert positions["Current waiting"] < positions["Closed handoff risk"]
    assert positions["Stale waiting risk"] < positions["Prompt ready"]
    assert positions["Closed handoff risk"] < positions["Prompt ready"]
    assert positions["Prompt ready"] < min(rows.index(row) for row in conflict_rows)
    assert max(rows.index(row) for row in conflict_rows) < positions["Unknown mode"]
    assert positions["Unknown mode"] < positions["Idle observed"]
    assert positions["Idle observed"] < positions["Working observed"]
    assert {row.surface.project_id for row in conflict_rows} == {
        READY_PROJECT_ID,
        BLOCKED_PROJECT_ID,
    }
    assert _summary(rows).waiting_human == 1

    html = render_execution(events, presence)
    assert 'class="surface-row priority-waiting"' in html
    assert 'class="surface-row priority-risk"' in html
    assert 'class="surface-row priority-prompt"' in html
    assert 'class="surface-row priority-conflict"' in html
    assert ">Project attention<" in html
    assert "2 waiting for you" not in html


def test_execution_reveals_only_the_selected_validated_iterm2_surface(tmp_path: Path, monkeypatch):
    def test_navigation(surface):
        if surface.adapter != "iterm2-current" or not surface.native_iterm2_session:
            return None
        target_id = surface.native_iterm2_session.split(":", 1)[1]
        return NavigationAction(
            adapter="iterm2-current",
            argv=("test-reveal", f'set targetId to "{target_id}"'),
            label="Test reveal",
            limitation="Injected action for reveal-route security coverage.",
        )

    monkeypatch.setattr("control_surface.execution.navigation_action", test_navigation)
    result = run_judge_demo(tmp_path / "judge")
    presence = PresenceStore(tmp_path / "presence" / "presence.sqlite")
    session_locator = "w0t1p2:ABCDEF01-2345-6789-ABCD-EF0123456789"
    surface = presence.register(
        surface_incarnation_id=new_operational_id("srf"),
        workspace_id=WORKSPACE_ID,
        project_id=READY_PROJECT_ID,
        session_id="ses_00000000000000000000000111",
        host_id="host_studio",
        actor_id="actor_execution-demo",
        adapter="iterm2-current",
        adapter_version="3.6.11",
        harness="codex",
        model="gpt-5.6-sol",
        local_label="GPT iTerm",
        lease_seconds=300,
        native_iterm2_session=session_locator,
    )[0]
    second_locator = "w0t2p0:12345678-ABCD-4321-ABCD-1234567890AB"
    second_surface = presence.register(
        surface_incarnation_id=new_operational_id("srf"),
        workspace_id=WORKSPACE_ID,
        project_id=READY_PROJECT_ID,
        session_id="ses_00000000000000000000000112",
        host_id="host_studio",
        actor_id="actor_execution-demo",
        adapter="iterm2-current",
        adapter_version="3.6.11",
        harness="codex",
        model="gpt-5.6-sol",
        local_label="GPT iTerm B",
        lease_seconds=300,
        native_iterm2_session=second_locator,
    )[0]
    actions = []
    client = TestClient(
        portfolio_app(
            EventStore(result.central_db),
            presence_store=presence,
            navigator=actions.append,
        )
    )
    response = client.get("/execution")
    assert response.status_code == 200
    first_key = f"local/{surface.surface_incarnation_id}"
    second_key = f"local/{second_surface.surface_incarnation_id}"
    first_form = _reveal_form(response.text, first_key)
    second_form = _reveal_form(response.text, second_key)
    assert "Test reveal" in response.text
    assert session_locator not in response.text
    assert second_locator not in response.text
    assert surface.surface_incarnation_id in response.text
    assert first_form["reveal_nonce"] == second_form["reveal_nonce"]
    assert response.text.count(first_form["reveal_nonce"]) == 2
    assert all(
        first_form["reveal_nonce"] not in candidate.model_dump_json()
        for candidate in presence.list()
    )

    revealed = client.post(
        "/execution/reveal",
        data=first_form,
        headers={"origin": "http://testserver"},
        follow_redirects=False,
    )
    assert revealed.status_code == 303
    assert revealed.headers["location"] == "/execution"
    assert len(actions) == 1
    assert actions[0].adapter == "iterm2-current"
    assert 'set targetId to "ABCDEF01-2345-6789-ABCD-EF0123456789"' in actions[0].argv

    second_reveal = client.post(
        "/execution/reveal",
        data=second_form,
        headers={"origin": "http://testserver"},
        follow_redirects=False,
    )
    assert second_reveal.status_code == 303
    assert len(actions) == 2
    assert 'set targetId to "12345678-ABCD-4321-ABCD-1234567890AB"' in actions[1].argv
    assert actions[0].argv != actions[1].argv

    form_type = b"application/x-www-form-urlencoded"

    def request_headers(origin: bytes | None = b"http://testserver", *, form=True):
        headers = []
        if origin is not None:
            headers.append((b"origin", origin))
        headers.append((b"content-type", form_type if form else b"application/json"))
        return headers

    valid_body = urlencode(first_form).encode("ascii")
    nonce = first_form["reveal_nonce"]
    hostile_requests = (
        ("missing origin", request_headers(None), valid_body),
        ("null origin", request_headers(b"null"), valid_body),
        ("cross origin", request_headers(b"https://attacker.invalid"), valid_body),
        ("wrong scheme", request_headers(b"https://testserver"), valid_body),
        ("wrong port", request_headers(b"http://testserver:8000"), valid_body),
        ("non-ASCII origin", request_headers(b"http://testserver/\xc3\xa9"), valid_body),
        ("malformed origin", request_headers(b"http://[::1"), valid_body),
        ("control origin", request_headers(b"http://testserver/\x01"), valid_body),
        (
            "non-ASCII nonce",
            request_headers(),
            f"row_key={first_key}&reveal_nonce=%C3%A9".encode(),
        ),
        (
            "control nonce",
            request_headers(),
            f"row_key={first_key}&reveal_nonce=%0A".encode(),
        ),
        (
            "nonce alphabet",
            request_headers(),
            f"row_key={first_key}&reveal_nonce=!{nonce[1:]}".encode(),
        ),
        (
            "nonce length",
            request_headers(),
            f"row_key={first_key}&reveal_nonce={nonce[:-1]}".encode(),
        ),
        (
            "duplicate nonce",
            request_headers(),
            f"row_key={first_key}&reveal_nonce={nonce}&reveal_nonce={nonce}".encode(),
        ),
        ("missing nonce", request_headers(), f"row_key={first_key}".encode()),
        (
            "duplicate row key",
            request_headers(),
            f"row_key={first_key}&row_key={first_key}&reveal_nonce={nonce}".encode(),
        ),
        ("missing row key", request_headers(), f"reveal_nonce={nonce}".encode()),
        (
            "extra field",
            request_headers(),
            f"row_key={first_key}&reveal_nonce={nonce}&extra=value".encode(),
        ),
        (
            "malformed percent encoding",
            request_headers(),
            f"row_key={first_key}&reveal_nonce=%ZZ".encode(),
        ),
        (
            "non-ASCII row key",
            request_headers(),
            f"row_key=local%2F%C3%A9&reveal_nonce={nonce}".encode(),
        ),
        (
            "bare row key",
            request_headers(),
            f"row_key={surface.surface_incarnation_id}&reveal_nonce={nonce}".encode(),
        ),
        (
            "malformed row key",
            request_headers(),
            f"row_key=local%2Fnot-a-surface&reveal_nonce={nonce}".encode(),
        ),
        ("unsupported content type", request_headers(form=False), valid_body),
        ("oversized body", request_headers(), b"x" * 2049),
    )
    row_lookups = []

    def tracking_execution_rows(*args, **kwargs):
        row_lookups.append(True)
        return execution_rows(*args, **kwargs)

    monkeypatch.setattr("control_surface.web.execution_rows", tracking_execution_rows)
    for case, headers, body in hostile_requests:
        before_actions = len(actions)
        before_lookups = len(row_lookups)
        rejected = client.post("/execution/reveal", content=body, headers=headers)
        assert rejected.status_code == 403
        assert rejected.json() == {"detail": "reveal request rejected"}, case
        assert len(actions) == before_actions, case
        assert len(row_lookups) == before_lookups, case
        assert first_form["reveal_nonce"] not in rejected.text
        assert session_locator not in rejected.text
        assert second_locator not in rejected.text

    monkeypatch.setattr("control_surface.web.execution_rows", execution_rows)

    before = len(actions)
    hostile_host = client.post(
        "/execution/reveal",
        data=first_form,
        headers={"host": "attacker.invalid", "origin": "http://attacker.invalid"},
    )
    assert hostile_host.status_code == 400
    assert len(actions) == before

    missing = dict(first_form)
    missing["row_key"] = "local/srf_ffffffffffffffffffffffffffffffff"
    not_found = client.post(
        "/execution/reveal",
        data=missing,
        headers={"origin": "http://testserver"},
    )
    assert not_found.status_code == 404
    assert len(actions) == before

    for failure in (
        OSError("/private/tool is unavailable"),
        subprocess.TimeoutExpired(["private-command"], 8, stderr=b"private diagnostics"),
        ValueError("private raw failure"),
    ):

        def failing_navigator(action, failure=failure):
            raise failure

        failure_client = TestClient(
            portfolio_app(
                EventStore(result.central_db),
                presence_store=presence,
                navigator=failing_navigator,
            )
        )
        failure_html = failure_client.get("/execution").text
        failure_form = _reveal_form(failure_html, first_key)
        failed = failure_client.post(
            "/execution/reveal",
            data=failure_form,
            headers={"origin": "http://testserver"},
        )
        assert failed.status_code == 409
        assert failed.json()["detail"] == ("terminal reveal failed; target is unavailable or stale")
        assert "private" not in failed.text

    first_row = next(
        row
        for row in execution_rows(EventStore(result.central_db), presence)
        if row.source_key == first_key
    )
    monkeypatch.setattr("control_surface.web.execution_rows", lambda *args: [first_row, first_row])
    before = len(actions)
    ambiguous = client.post(
        "/execution/reveal",
        data=first_form,
        headers={"origin": "http://testserver"},
    )
    assert ambiguous.status_code == 404
    assert len(actions) == before


def test_iterm2_surfaces_are_identity_validated_observe_only(tmp_path: Path):
    result = run_judge_demo(tmp_path / "judge")
    clock = Clock()
    presence = PresenceStore(tmp_path / "presence" / "presence.sqlite", now=clock)
    closed = presence.register(
        surface_incarnation_id="srf_00000000000000000000000000000141",
        workspace_id=WORKSPACE_ID,
        project_id=READY_PROJECT_ID,
        session_id="ses_00000000000000000000000004",
        host_id="host_studio",
        actor_id="actor_codex-demo",
        adapter="iterm2-current",
        adapter_version="3.6.11",
        harness="codex",
        model="gpt-5.6-sol",
        local_label="Closed confirmed",
        lease_seconds=300,
        native_iterm2_session="w0t3p0:AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE",
    )[0]
    presence.set_mode(
        closed.surface_incarnation_id,
        "working",
        reported_by="actor_codex-demo",
        report_source="adapter",
    )
    presence.close(closed.surface_incarnation_id)
    active = presence.register(
        surface_incarnation_id="srf_00000000000000000000000000000142",
        workspace_id=WORKSPACE_ID,
        project_id=READY_PROJECT_ID,
        session_id="ses_00000000000000000000000142",
        host_id="host_studio",
        actor_id="actor_codex-demo",
        adapter="iterm2-current",
        adapter_version="3.6.11",
        harness="codex",
        model="gpt-5.6-sol",
        local_label="Active working",
        lease_seconds=300,
        native_iterm2_session="w0t4p0:11111111-2222-3333-4444-555555555555",
    )[0]
    presence.set_mode(
        active.surface_incarnation_id,
        "working",
        reported_by="actor_codex-demo",
        report_source="adapter",
    )
    presence.register(
        surface_incarnation_id="srf_00000000000000000000000000000143",
        workspace_id=WORKSPACE_ID,
        project_id=READY_PROJECT_ID,
        session_id="ses_00000000000000000000000143",
        host_id="host_studio",
        actor_id="actor_codex-demo",
        adapter="iterm2-current",
        adapter_version="3.6.11",
        harness="codex",
        model="gpt-5.6-sol",
        local_label="Stale target",
        lease_seconds=1,
        native_iterm2_session="w0t5p0:99999999-AAAA-BBBB-CCCC-DDDDDDDDDDDD",
    )[0]
    clock.value += timedelta(seconds=2)

    event_store = EventStore(result.central_db)
    rows = execution_rows(event_store, presence)
    by_label = {row.display_label: row for row in rows}
    assert by_label["Closed confirmed"].snapshot.continuity_state == "handoff_confirmed"
    assert by_label["Closed confirmed"].navigation is None
    assert by_label["Closed confirmed"].snapshot.navigation_capability == "observe_only"
    assert rows.index(by_label["Active working"]) < rows.index(by_label["Closed confirmed"])
    assert by_label["Active working"].navigation is None
    assert by_label["Stale target"].navigation is None
    assert by_label["Active working"].snapshot.navigation_limitation == (
        "iTerm2 session identity is validated; exact visible reveal is unavailable — observe-only."
    )

    actions = []
    client = TestClient(
        portfolio_app(event_store, presence_store=presence, navigator=actions.append)
    )
    html = client.get("/execution").text
    assert "CLOSED" in html
    assert "LAST MODE WORKING" in html
    assert "Reveal" not in html
    assert 'action="/execution/reveal"' not in html
    assert "iTerm2 session identity is validated" in html
    assert session_locator_not_visible(html, presence)
    assert actions == []


def session_locator_not_visible(html: str, presence: PresenceStore) -> bool:
    return all(
        not surface.native_iterm2_session or surface.native_iterm2_session not in html
        for surface in presence.list()
    )
