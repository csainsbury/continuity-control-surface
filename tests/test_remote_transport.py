from __future__ import annotations

import json
import stat
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from control_surface.demo import READY_PROJECT_ID, WORKSPACE_ID, run_judge_demo
from control_surface.execution import execution_rows, render_execution
from control_surface.presence_models import PresenceSnapshot
from control_surface.presence_store import PresenceConflict, PresenceStore
from control_surface.remote_models import RemoteHostConfig
from control_surface.remote_registry import RemoteRegistry
from control_surface.ssh_transport import (
    BoundedSSHResult,
    RemotePullError,
    pull_remote_host,
    render_ssh_snapshot_argv,
    run_ssh_bounded,
)
from control_surface.web import portfolio_app
from pccp.event_store import EventStore

NOW = datetime(2026, 7, 19, 12, tzinfo=timezone.utc)


def _registry(tmp_path: Path) -> RemoteRegistry:
    registry = RemoteRegistry(
        PresenceStore(tmp_path / "owner" / "presence.sqlite", now=lambda: NOW),
        now=lambda: NOW,
    )
    registry.enroll(
        remote_alias="lab-linux",
        ssh_target="lab-linux",
        remote_presence_db="/var/lib/control-surface/presence.sqlite",
    )
    return registry


def _snapshot(tmp_path: Path, *, number: int = 1) -> PresenceSnapshot:
    store = PresenceStore(
        tmp_path / f"remote-{number}" / "presence.sqlite",
        now=lambda: NOW,
        host_alias="linux-lab",
    )
    surface, _ = store.register(
        surface_incarnation_id=f"srf_{number:032x}",
        workspace_id=WORKSPACE_ID,
        project_id=READY_PROJECT_ID,
        session_id=f"ses_{number:026d}",
        host_id="host_remote-test",
        actor_id="actor_remote-test",
        adapter="generic",
        adapter_version="manual-1",
        harness="codex",
        model="gpt-5.6-sol",
        local_label=None,
        lease_seconds=300,
    )
    return store.base_snapshot(surface)


def test_remote_config_rejects_shell_syntax_and_argv_is_fixed():
    with pytest.raises(ValidationError):
        RemoteHostConfig(
            remote_alias="lab-linux",
            ssh_target="lab;touch /tmp/owned",
            remote_presence_db="/tmp/presence.sqlite",
            created_at=NOW,
        )
    config = RemoteHostConfig(
        remote_alias="lab-linux",
        ssh_target="ops@lab-linux",
        remote_presence_db="/var/lib/control-surface/presence.sqlite",
        created_at=NOW,
    )
    argv = render_ssh_snapshot_argv(config)
    assert argv[:3] == ["ssh", "-o", "BatchMode=yes"]
    assert argv[-6:] == [
        "terminal",
        "list",
        "--presence-db",
        "/var/lib/control-surface/presence.sqlite",
        "--format",
        "json",
    ]
    assert "StrictHostKeyChecking=yes" in argv


def test_bounded_reader_terminates_excessive_executable_output(tmp_path: Path):
    executable = tmp_path / "excessive-output"
    executable.write_text("#!/bin/sh\nwhile :; do printf '1234567890'; done\n", encoding="ascii")
    executable.chmod(executable.stat().st_mode | stat.S_IXUSR)
    result = run_ssh_bounded([str(executable)])
    assert result.overflowed is True
    assert len(result.stdout) == 524_288


def test_pull_pins_remote_identity_and_preserves_cache_after_invalid_response(tmp_path: Path):
    registry = _registry(tmp_path)
    snapshot = _snapshot(tmp_path)
    valid = BoundedSSHResult(
        returncode=0,
        stdout=json.dumps([snapshot.model_dump(mode="json")], default=str).encode(),
        stderr=b"",
    )
    count, _ = pull_remote_host(registry, "lab-linux", runner=lambda _: valid)
    assert count == 1
    assert registry.host("lab-linux").enrolled_host_id == snapshot.enrolled_host_id

    invalid = BoundedSSHResult(returncode=0, stdout=b'{"not":"a list"}', stderr=b"")
    with pytest.raises(RemotePullError, match="cardinality"):
        pull_remote_host(registry, "lab-linux", runner=lambda _: invalid)
    assert [item.snapshot.surface_incarnation_id for item in registry.cached_surfaces()] == [
        snapshot.surface_incarnation_id
    ]

    changed = _snapshot(tmp_path, number=2)
    with pytest.raises(PresenceConflict, match="identity changed"):
        registry.replace_snapshots("lab-linux", [changed])


def test_concurrent_first_pulls_cannot_replace_the_pinned_host_identity(tmp_path: Path):
    registry = _registry(tmp_path)
    candidates = [_snapshot(tmp_path, number=number) for number in (21, 22)]

    def replace(snapshot: PresenceSnapshot) -> str:
        try:
            registry.replace_snapshots("lab-linux", [snapshot])
        except PresenceConflict:
            return "conflict"
        return "stored"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(replace, candidates))
    assert sorted(results) == ["conflict", "stored"]
    pinned = registry.host("lab-linux").enrolled_host_id
    assert pinned in {snapshot.enrolled_host_id for snapshot in candidates}
    assert {item.snapshot.enrolled_host_id for item in registry.cached_surfaces()} == {pinned}


def test_iterm_binding_requires_explicit_replace(tmp_path: Path):
    registry = _registry(tmp_path)
    snapshot = _snapshot(tmp_path)
    registry.replace_snapshots("lab-linux", [snapshot])
    first = "w0t1p1:12345678-1234-1234-1234-123456789abc"
    second = "w0t1p2:12345678-1234-1234-1234-123456789abc"
    registry.bind_iterm2(
        remote_alias="lab-linux",
        surface_incarnation_id=snapshot.surface_incarnation_id,
        local_iterm_session_id=first,
        local_label="GPT A",
    )
    with pytest.raises(PresenceConflict, match="--replace"):
        registry.bind_iterm2(
            remote_alias="lab-linux",
            surface_incarnation_id=snapshot.surface_incarnation_id,
            local_iterm_session_id=second,
            local_label="GPT A",
        )
    registry.bind_iterm2(
        remote_alias="lab-linux",
        surface_incarnation_id=snapshot.surface_incarnation_id,
        local_iterm_session_id=second,
        local_label="GPT A",
        replace=True,
    )
    assert (
        registry.binding("lab-linux", snapshot.surface_incarnation_id).local_iterm_session_id
        == second
    )


def test_execution_keeps_four_remote_surfaces_distinct_and_independently_bound(tmp_path: Path):
    demo = run_judge_demo(tmp_path / "judge")
    registry = _registry(tmp_path)
    source_store = PresenceStore(
        tmp_path / "linux" / "presence.sqlite", now=lambda: NOW, host_alias="linux-lab"
    )
    snapshots = []
    for number, _label, harness in (
        (11, "Claude A", "claude"),
        (12, "Claude B", "claude"),
        (13, "GPT A", "codex"),
        (14, "GPT B", "codex"),
    ):
        surface, _ = source_store.register(
            surface_incarnation_id=f"srf_{number:032x}",
            workspace_id=WORKSPACE_ID,
            project_id=READY_PROJECT_ID,
            session_id=f"ses_{number:026d}",
            host_id="host_remote-test",
            actor_id=f"actor_remote-{number}",
            adapter="generic",
            adapter_version="manual-1",
            harness=harness,
            model="test-model",
            local_label=None,
            lease_seconds=300,
        )
        if number == 11:
            source_store.set_mode(
                surface.surface_incarnation_id,
                "waiting_human",
                reported_by="user",
                report_source="user",
            )
            surface = source_store.get(surface.surface_incarnation_id)
        snapshots.append(source_store.base_snapshot(surface))
    registry.replace_snapshots("lab-linux", snapshots)
    for number, label in ((11, "Claude A"), (12, "Claude B"), (13, "GPT A"), (14, "GPT B")):
        registry.bind_iterm2(
            remote_alias="lab-linux",
            surface_incarnation_id=f"srf_{number:032x}",
            local_iterm_session_id=f"w0t1p{number}:12345678-1234-1234-1234-123456789abc",
            local_label=label,
        )
    rows = execution_rows(EventStore(demo.central_db), registry.presence_store)
    assert [row.display_label for row in rows] == ["Claude A", "Claude B", "GPT A", "GPT B"]
    assert len({row.surface.surface_incarnation_id for row in rows}) == 4
    assert all(row.snapshot.host_reachability == "remote_cached" for row in rows)
    assert all(row.navigation is None for row in rows)
    assert all(row.snapshot.navigation_capability == "observe_only" for row in rows)
    assert all("identity is validated" in row.snapshot.navigation_limitation for row in rows)
    html = render_execution(
        EventStore(demo.central_db), registry.presence_store, reveal_nonce="test-nonce"
    )
    assert all(f'name="row_key" value="{row.source_key}"' not in html for row in rows)
    assert 'action="/execution/reveal"' not in html
    assert rows[0].snapshot.reported_mode == "waiting_human"


def test_source_qualified_identity_distinguishes_local_and_remote_collisions(tmp_path: Path):
    demo = run_judge_demo(tmp_path / "judge")
    registry = _registry(tmp_path)
    registry.enroll(
        remote_alias="lab-two",
        ssh_target="lab-two",
        remote_presence_db="/var/lib/control-surface/presence.sqlite",
    )
    surface_id = "srf_00000000000000000000000000000151"
    registry.presence_store.register(
        surface_incarnation_id=surface_id,
        workspace_id=WORKSPACE_ID,
        project_id=READY_PROJECT_ID,
        session_id="ses_00000000000000000000000151",
        host_id="host_owner-test",
        actor_id="actor_owner-test",
        adapter="iterm2-current",
        adapter_version="3.6.11",
        harness="codex",
        model="gpt-5.6-sol",
        local_label="Local collision",
        lease_seconds=300,
        native_iterm2_session="w1t1p0:AAAAAAAA-1111-2222-3333-444444444444",
    )
    remote_snapshot = _snapshot(tmp_path, number=151).model_copy(
        update={"surface_incarnation_id": surface_id}
    )
    for alias, locator, label in (
        ("lab-linux", "w2t1p0:BBBBBBBB-1111-2222-3333-444444444444", "Remote one"),
        ("lab-two", "w3t1p0:CCCCCCCC-1111-2222-3333-444444444444", "Remote two"),
    ):
        registry.replace_snapshots(alias, [remote_snapshot])
        registry.bind_iterm2(
            remote_alias=alias,
            surface_incarnation_id=surface_id,
            local_iterm_session_id=locator,
            local_label=label,
        )

    event_store = EventStore(demo.central_db)
    rows = execution_rows(event_store, registry.presence_store)
    collision_rows = [row for row in rows if row.surface.surface_incarnation_id == surface_id]
    assert {row.source_key for row in collision_rows} == {
        f"local/{surface_id}",
        f"remote/lab-linux/{surface_id}",
        f"remote/lab-two/{surface_id}",
    }

    client = TestClient(portfolio_app(event_store, presence_store=registry.presence_store))
    html = client.get("/execution").text
    assert all(row.navigation is None for row in collision_rows)
    assert all(row.snapshot.navigation_capability == "observe_only" for row in collision_rows)
    assert 'action="/execution/reveal"' not in html
    assert html.count("iTerm2 session identity is validated") == 3
