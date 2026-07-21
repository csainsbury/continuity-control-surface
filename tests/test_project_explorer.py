from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from control_surface.demo import (
    AGENT_READY_PROJECT_ID,
    BLOCKED_PROJECT_ID,
    READY_PROJECT_ID,
    run_judge_demo,
)
from control_surface.explorer import (
    TIMELINE_PAGE_SIZE,
    VIEW_LABELS,
    display_order,
    event_anchor,
    recent_window,
    render_decisions,
    render_evidence_refs,
    render_forward,
    render_overview,
    safe_external_url,
)
from control_surface.web import portfolio_app
from pccp.event_store import EventStore
from pccp.ids import new_id
from pccp.local_queue import LocalQueue
from pccp.projection import ProjectState, project


def _demo_client(tmp_path: Path) -> tuple[TestClient, EventStore]:
    result = run_judge_demo(tmp_path / "demo")
    store = EventStore(result.central_db)
    return TestClient(portfolio_app(store)), store


def _project_draft(
    project_id: str,
    *,
    name: str = "Hostile <script>alert(1)</script>",
    evidence_refs: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "event_type": "core.project.created",
        "workspace_id": new_id("ws"),
        "project_id": project_id,
        "session_id": new_id("ses"),
        "host_id": "host_hostile-test",
        "actor_id": "actor_hostile-test",
        "actor_snapshot": {"type": "agent", "harness": "test", "model": "test"},
        "occurred_at": "2026-07-18T00:00:00+00:00",
        "idempotency_key": "hostile-project",
        "payload": {
            "name": name,
            "purpose": '"><img src=x onerror=alert(2)>',
            "stable_constraints": ["<b>constraint</b>"],
            "tags": [],
        },
        "evidence_refs": evidence_refs or [],
        "supersedes": [],
        "confidence": "tested",
        "human_review_required": False,
    }


def _task(
    title: str,
    status: str,
    *,
    owner_type: str = "agent",
    dependencies: list[str] | None = None,
) -> dict[str, object]:
    return {
        "event_id": new_id("evt"),
        "task_id": new_id("tsk"),
        "milestone_id": None,
        "title": title,
        "objective": f"Complete {title}.",
        "acceptance_criteria": [f"{title} is complete."],
        "status": status,
        "dependencies": dependencies or [],
        "owner_type": owner_type,
        "owner_id": f"actor_{owner_type}-runner",
        "status_event_ids": [],
        "transition_valid": True,
    }


def test_default_and_each_project_view_are_read_only_and_deterministic(tmp_path: Path):
    client, _ = _demo_client(tmp_path)

    default = client.get("/")
    assert default.status_code == 200
    assert "Overview" in default.text
    assert "Complete project briefing" not in default.text
    assert "<pre>" not in default.text

    for view, label in VIEW_LABELS.items():
        first = client.get("/", params={"project": READY_PROJECT_ID, "view": view})
        second = client.get("/", params={"project": READY_PROJECT_ID, "view": view})
        assert first.status_code == 200
        assert first.text == second.text
        assert f">{label}</a>" in first.text
        assert first.headers["cache-control"] == "no-store"

    assert client.post("/", json={"mutation": True}).status_code == 405
    assert client.put("/").status_code == 405
    assert client.delete("/").status_code == 405


def test_explorer_rejects_non_loopback_host_headers(tmp_path: Path):
    client, _ = _demo_client(tmp_path)
    assert client.get("/", headers={"host": "localhost:8000"}).status_code == 200
    assert client.get("/", headers={"host": "127.0.0.1:8000"}).status_code == 200
    assert client.get("/", headers={"host": "[::1]:8000"}).status_code == 200
    assert client.get("/", headers={"host": "testserver"}).status_code == 200
    for host in (
        "attacker.example",
        "127.0.0.1.attacker.example",
        "localhost.attacker.example",
        "[::2]:8000",
        "",
    ):
        response = client.get("/", headers={"host": host})
        assert response.status_code == 400
        assert response.text == "Invalid host header"


def test_render_uses_one_store_snapshot_and_no_per_project_queries(tmp_path: Path):
    result = run_judge_demo(tmp_path / "single-load-demo")

    class CountingStore(EventStore):
        all_event_calls = 0
        project_event_calls = 0

        def all_events(self):
            self.all_event_calls += 1
            return super().all_events()

        def events_for_project(self, project_id: str):
            self.project_event_calls += 1
            return super().events_for_project(project_id)

    store = CountingStore(result.central_db)
    response = TestClient(portfolio_app(store)).get(
        "/", params={"project": BLOCKED_PROJECT_ID, "view": "timeline"}
    )
    assert response.status_code == 200
    assert store.all_event_calls == 1
    assert store.project_event_calls == 0


def test_unknown_project_is_404_for_empty_and_populated_stores(tmp_path: Path):
    unknown = "prj_00000000000000000000000099"
    empty_client = TestClient(portfolio_app(EventStore(tmp_path / "empty.sqlite")))
    assert empty_client.get("/").status_code == 200
    assert empty_client.get("/", params={"project": unknown}).status_code == 404

    populated, _ = _demo_client(tmp_path)
    assert populated.get("/", params={"project": unknown}).status_code == 404


def test_timeline_is_bounded_with_transparent_older_newer_navigation(tmp_path: Path):
    project_id = new_id("prj")
    queue = LocalQueue(
        tmp_path / "timeline-relay.sqlite",
        now=lambda: datetime(2026, 7, 18, tzinfo=timezone.utc),
    )
    creation = queue.enqueue(_project_draft(project_id, name="Long Horizon")).event
    for number in range(1, 31):
        queue.enqueue(
            {
                "schema_version": 1,
                "event_type": "core.finding.recorded",
                "workspace_id": creation.workspace_id,
                "project_id": project_id,
                "session_id": creation.session_id,
                "host_id": creation.host_id,
                "actor_id": creation.actor_id,
                "actor_snapshot": creation.actor_snapshot.model_dump(mode="json"),
                "occurred_at": f"2026-07-18T00:{number:02d}:00+00:00",
                "idempotency_key": f"timeline-finding-{number}",
                "payload": {
                    "finding_id": new_id("fnd"),
                    "statement": f"Finding {number}",
                    "epistemic_status": "observed",
                    "implications": [],
                    "requires_follow_up": False,
                },
                "evidence_refs": [],
                "supersedes": [],
                "confidence": "observed",
                "human_review_required": False,
            }
        )
    store = EventStore(tmp_path / "timeline-central.sqlite")
    for event in queue.pending():
        assert store.ingest(event).status == "accepted"
    client = TestClient(portfolio_app(store))

    newest = client.get("/", params={"project": project_id, "view": "timeline"})
    assert newest.status_code == 200
    assert "Showing 7-31 of 31 events" in newest.text
    assert newest.text.count('class="event-row ') == TIMELINE_PAGE_SIZE
    assert "Finding 6" in newest.text
    assert "Finding 5" not in newest.text
    assert "Older events" in newest.text
    assert "Newest page" in newest.text

    older = client.get("/", params={"project": project_id, "view": "timeline", "page": 2})
    assert older.status_code == 200
    assert "Showing 1-6 of 31 events" in older.text
    assert older.text.count('class="event-row ') == 6
    assert "Finding 5" in older.text
    assert "Newer events" in older.text
    assert "No older events" in older.text
    assert (
        client.get("/", params={"project": project_id, "view": "timeline", "page": 3}).status_code
        == 404
    )


def test_recent_boundary_uses_penultimate_handoff_and_fallback(tmp_path: Path):
    _, store = _demo_client(tmp_path)
    release_events = display_order(store.events_for_project(READY_PROJECT_ID))
    selected, rule = recent_window(release_events)

    assert [event.event_type for event in selected] == [
        "core.task.created",
        "core.finding.recorded",
        "core.session.handoff",
        "core.finding.recorded",
    ]
    assert selected[0].payload["title"] == "Assemble review packet"
    assert selected[-1].payload["statement"].startswith("No release-window selection")
    assert rule == (
        "Events strictly after the penultimate handoff through the latest handoff, "
        "plus subsequent events, in deterministic display order."
    )

    blocked, fallback_rule = recent_window(store.events_for_project(BLOCKED_PROJECT_ID))
    assert len(blocked) == 7
    assert fallback_rule == (
        "Latest eight canonical events because fewer than two handoffs are recorded, "
        "in deterministic display order."
    )


def test_recent_view_states_rule_and_preserves_failure_retry_detail(tmp_path: Path):
    client, _ = _demo_client(tmp_path)
    release = client.get("/", params={"project": READY_PROJECT_ID, "view": "recent"})
    assert "strictly after the penultimate handoff" in release.text
    assert '<details class="methodology">' in release.text
    assert '<details class="methodology" open>' not in release.text
    assert release.text.index("Latest handoff in window") < release.text.index(
        "How recent is determined"
    )
    assert "Assemble review packet" in release.text
    assert "No release-window selection has been recorded after the latest handoff" in release.text
    assert "Verify release fixture" not in release.text

    blocked = client.get("/", params={"project": BLOCKED_PROJECT_ID, "view": "recent"})
    assert "Latest eight canonical events" in blocked.text
    assert "The Northstar prerequisite fixture has not been created" in blocked.text
    assert "The Northstar fixture is available" in blocked.text


def test_decision_rationale_alternatives_and_acceptance_are_directly_visible(tmp_path: Path):
    client, _ = _demo_client(tmp_path)
    response = client.get("/", params={"project": READY_PROJECT_ID, "view": "decisions"})

    assert response.status_code == 200
    assert "Release validation policy" in response.text
    assert "Automated checks make repeatable claims" in response.text
    assert "Release immediately after generation" in response.text
    assert "Generation alone does not establish" in response.text
    assert "The release lead selected the repeatable gate" in response.text
    assert "human:actor_release-lead" in response.text
    assert "Which release window should Atlas 1.4 target?" in response.text
    assert 'href="https://example.invalid/control-surface/validation-policy"' in response.text


def test_forward_lanes_separate_responsibility_and_blockers(tmp_path: Path):
    client, _ = _demo_client(tmp_path)
    release = client.get("/", params={"project": READY_PROJECT_ID, "view": "forward"})
    for lane in (
        "Needs you",
        "Agent-ready",
        "Blocked",
        "Unresolved questions",
        "Recommended next actions",
    ):
        assert lane in release.text
    assert "Assemble review packet" in release.text
    assert "Which maintenance window should Atlas 1.4 target?" in release.text

    blocked = client.get("/", params={"project": BLOCKED_PROJECT_ID, "view": "forward"})
    assert "Run compatibility import" in blocked.text
    assert "The required Northstar compatibility fixture is absent" in blocked.text

    agent_ready = client.get("/", params={"project": AGENT_READY_PROJECT_ID, "view": "forward"})
    assert "Render deterministic briefing" in agent_ready.text


def test_release_gate_does_not_block_agent_ready_packet(tmp_path: Path):
    _, store = _demo_client(tmp_path)
    state = project(store.events_for_project(READY_PROJECT_ID), READY_PROJECT_ID)
    executable_ids = {
        task["task_id"]
        for task in [
            *state.agent_next_actions,
            *state.human_next_actions,
            *state.system_next_actions,
        ]
    }
    decision_blocked_ids = {
        task_id for request in state.decision_requests for task_id in request["blocked_task_ids"]
    }

    assert state.agent_next_actions[0]["title"] == "Assemble review packet"
    assert executable_ids.isdisjoint(decision_blocked_ids)
    assert state.decision_requests[0]["blocked_task_ids"] == []
    assert all("release-note task" not in item["statement"] for item in state.findings)
    assert "Assemble the review packet, then request release-lead approval." in (
        state.handoff_recommendations
    )


def test_task_references_use_titles_with_ids_as_secondary_detail(tmp_path: Path):
    client, store = _demo_client(tmp_path)
    state = project(store.events_for_project(READY_PROJECT_ID), READY_PROJECT_ID)
    prerequisite = state.tasks["completed"][0]
    forward = client.get("/", params={"project": READY_PROJECT_ID, "view": "forward"}).text
    assert "Verify release fixture" in forward
    assert f'<span class="forensic-id">{prerequisite["task_id"]}</span>' in forward

    blocked_task = _task("Publish signed candidate", "blocked")
    decision_state = ProjectState(
        project_id=new_id("prj"),
        name="Decision task references",
        source_event_count=0,
        source_fingerprint="test",
    )
    decision_state.tasks["blocked"] = [blocked_task]
    decision_state.decision_requests = [
        {
            "event_id": new_id("evt"),
            "request_id": new_id("req"),
            "question": "Approve publication?",
            "options": [{"option": "Approve", "benefits": [], "costs": []}],
            "agent_recommendation": "Review evidence.",
            "blocked_task_ids": [blocked_task["task_id"]],
            "consequence_of_deferral": "Publication waits.",
            "severity": "high",
        }
    ]
    rendered = render_decisions(decision_state, [])
    assert "Publish signed candidate" in rendered
    assert f'<span class="forensic-id">{blocked_task["task_id"]}</span>' in rendered


def test_forward_renders_system_work_and_overview_renders_abandoned_work():
    state = ProjectState(
        project_id=new_id("prj"),
        name="Complete task states",
        source_event_count=0,
        source_fingerprint="test",
    )
    system_task = _task("Refresh local index", "ready", owner_type="system")
    abandoned_task = _task("Retire obsolete adapter", "abandoned")
    state.tasks["ready"] = [system_task]
    state.tasks["abandoned"] = [abandoned_task]
    state.system_next_actions = [system_task]

    forward = render_forward(state)
    overview = render_overview(state)
    assert "System-ready" in forward
    assert "Refresh local index" in forward
    assert "ABANDONED" in overview
    assert "Retire obsolete adapter" in overview


def test_timeline_is_semantic_traceable_display_order_not_causality(tmp_path: Path):
    client, store = _demo_client(tmp_path)
    response = client.get("/", params={"project": READY_PROJECT_ID, "view": "timeline"})

    assert "Deterministic display order, not inferred causality" in response.text
    assert "Deterministic display order; cross-host timestamps do not establish causality." in (
        response.text
    )
    assert response.text.index("Decision proposed") < response.text.index(
        "How timeline display order is determined"
    )
    assert (
        "Cross-host timestamps are presentation metadata and do not establish causal order"
        in response.text
    )
    assert "Per-host sequence and explicit event references" in response.text
    assert "sequence 1" in response.text
    assert "Decision proposed" in response.text
    assert "Decision accepted" in response.text
    assert "Session handoff" in response.text
    proposal = next(
        event
        for event in store.events_for_project(READY_PROJECT_ID)
        if event.event_type == "core.decision.proposed"
    )
    assert f'id="{event_anchor(proposal.event_id)}"' in response.text
    assert "References:" in response.text

    failed = client.get("/", params={"project": BLOCKED_PROJECT_ID, "view": "timeline"})
    assert "Attempt recorded" in failed.text
    assert "Failure reason" in failed.text
    assert "The Northstar prerequisite fixture has not been created" in failed.text
    assert "Retry when" in failed.text
    assert "The Northstar fixture is available" in failed.text
    assert 'aria-label="Inspect details for Attempt recorded:' in failed.text


def test_fictional_disclosure_is_enabled_only_for_demo_mode(tmp_path: Path):
    result = run_judge_demo(tmp_path / "disclosure")
    store = EventStore(result.central_db)

    assert "Demo workspace" not in TestClient(portfolio_app(store)).get("/").text
    assert "Demo workspace" in TestClient(portfolio_app(store, demo_mode=True)).get("/").text


def test_agent_brief_is_secondary_and_matches_deterministic_artifact(tmp_path: Path):
    client, _ = _demo_client(tmp_path)
    response = client.get("/", params={"project": READY_PROJECT_ID, "view": "agent-brief"})
    assert "Complete project briefing" in response.text
    assert "13 source events" in response.text
    assert "Source fingerprint:" in response.text
    assert "DECISIONS ACCEPTED" in response.text


def test_external_evidence_links_use_strict_scheme_and_url_allowlist():
    assert safe_external_url("https://example.com/evidence") is not None
    assert safe_external_url("http://example.com/evidence") is not None
    for hostile in (
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "file:///tmp/evidence",
        "http:example.com",
        "https://example.com/a b",
        "https://user:pass@example.com/evidence",
        "https://example.com\\@attacker.invalid/evidence",
    ):
        assert safe_external_url(hostile) is None

    items = [
        {
            "type": "url",
            "location": location,
            "description": f"reference {index}",
        }
        for index, location in enumerate(
            (
                "https://example.com/evidence?q=1&kind=test",
                "javascript:alert(1)",
                "data:text/html,<svg onload=alert(1)>",
                "http:example.com",
            )
        )
    ]
    rendered = render_evidence_refs(items)
    assert 'href="https://example.com/evidence?q=1&amp;kind=test"' in rendered
    assert 'href="javascript:' not in rendered
    assert 'href="data:' not in rendered
    assert "javascript:alert(1)" in rendered
    assert "data:text/html,&lt;svg onload=alert(1)&gt;" in rendered


def test_hostile_evidence_is_text_and_projected_html_is_escaped_in_every_view(
    tmp_path: Path,
):
    project_id = new_id("prj")
    queue = LocalQueue(
        tmp_path / "hostile-relay.sqlite",
        now=lambda: datetime(2026, 7, 18, tzinfo=timezone.utc),
    )
    evidence = [
        {
            "evidence_id": new_id("evd"),
            "type": "url",
            "location": "https://example.com/safe?q=1&view=proof",
            "description": "Safe <strong>reference</strong>",
        },
        {
            "evidence_id": new_id("evd"),
            "type": "url",
            "location": "javascript:alert(3)",
            "description": "Hostile JavaScript reference",
        },
        {
            "evidence_id": new_id("evd"),
            "type": "url",
            "location": "data:text/html,<svg onload=alert(4)>",
            "description": "Hostile data reference",
        },
    ]
    event = queue.enqueue(_project_draft(project_id, evidence_refs=evidence)).event
    store = EventStore(tmp_path / "hostile-central.sqlite")
    assert store.ingest(event).status == "accepted"
    client = TestClient(portfolio_app(store))

    for view in VIEW_LABELS:
        response = client.get("/", params={"project": project_id, "view": view})
        assert response.status_code == 200
        assert "<script>alert(1)</script>" not in response.text
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in response.text

    timeline = client.get("/", params={"project": project_id, "view": "timeline"}).text
    assert 'href="https://example.com/safe?q=1&amp;view=proof"' in timeline
    assert 'href="javascript:' not in timeline
    assert 'href="data:' not in timeline
    assert "javascript:alert(3)" in timeline
    assert "data:text/html,&lt;svg onload=alert(4)&gt;" in timeline
    assert "Safe &lt;strong&gt;reference&lt;/strong&gt;" in timeline
