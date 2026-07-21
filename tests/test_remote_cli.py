from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from control_surface.cli import parser
from control_surface.presence_store import PresenceStore
from control_surface.remote_cli import handle_remote_command
from control_surface.remote_registry import RemoteRegistry


def test_remote_enroll_output_keeps_connection_details_private(tmp_path: Path, capsys):
    target = "private-host-alias"
    remote_path = "/srv/private/presence.sqlite"
    args = parser().parse_args(
        [
            "remote",
            "enroll",
            "lab-linux",
            "--presence-db",
            str(tmp_path / "presence" / "presence.sqlite"),
            "--ssh-target",
            target,
            "--remote-presence-db",
            remote_path,
        ]
    )
    handle_remote_command(args)
    output = capsys.readouterr().out
    assert "Remote: lab-linux; enrolled." in output
    assert target not in output
    assert remote_path not in output
    assert str(tmp_path) not in output


def test_remote_requires_presence_context(monkeypatch):
    monkeypatch.delenv("CONTROL_SURFACE_PRESENCE_DB", raising=False)
    args = parser().parse_args(["remote", "list"])
    try:
        handle_remote_command(args)
    except ValueError as exc:
        assert "--presence-db or CONTROL_SURFACE_PRESENCE_DB" in str(exc)
    else:
        raise AssertionError("missing context was accepted")


def test_remote_open_rejects_closed_cached_surface_without_navigation(tmp_path: Path):
    now = datetime(2026, 7, 21, tzinfo=timezone.utc)
    owner_db = tmp_path / "owner" / "presence.sqlite"
    registry = RemoteRegistry(PresenceStore(owner_db, now=lambda: now), now=lambda: now)
    registry.enroll(
        remote_alias="lab-linux",
        ssh_target="lab-linux",
        remote_presence_db="/srv/control-surface/presence.sqlite",
    )
    remote = PresenceStore(
        tmp_path / "remote" / "presence.sqlite",
        now=lambda: now,
        host_alias="linux-lab",
    )
    surface = remote.register(
        surface_incarnation_id="srf_00000000000000000000000000000161",
        workspace_id="ws_00000000000000000000000161",
        project_id="prj_00000000000000000000000161",
        session_id="ses_00000000000000000000000161",
        host_id="host_remote-test",
        actor_id="actor_remote-test",
        adapter="generic",
        adapter_version="manual-1",
        harness="codex",
        model="gpt-5.6-sol",
        local_label=None,
        lease_seconds=300,
    )[0]
    remote.close(surface.surface_incarnation_id)
    registry.replace_snapshots(
        "lab-linux", [remote.base_snapshot(remote.get(surface.surface_incarnation_id))]
    )
    registry.bind_iterm2(
        remote_alias="lab-linux",
        surface_incarnation_id=surface.surface_incarnation_id,
        local_iterm_session_id="w0t0p0:AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE",
    )
    args = parser().parse_args(
        [
            "remote",
            "open",
            "lab-linux",
            surface.surface_incarnation_id,
            "--presence-db",
            str(owner_db),
        ]
    )
    with pytest.raises(ValueError, match="closed remote surface is view-only"):
        handle_remote_command(args)


def test_remote_open_is_observe_only_for_active_bound_surface(tmp_path: Path):
    now = datetime(2026, 7, 21, tzinfo=timezone.utc)
    owner_db = tmp_path / "owner" / "presence.sqlite"
    registry = RemoteRegistry(PresenceStore(owner_db, now=lambda: now), now=lambda: now)
    registry.enroll(
        remote_alias="lab-linux",
        ssh_target="lab-linux",
        remote_presence_db="/srv/control-surface/presence.sqlite",
    )
    remote = PresenceStore(tmp_path / "remote" / "presence.sqlite", now=lambda: now)
    surface = remote.register(
        surface_incarnation_id="srf_00000000000000000000000000000162",
        workspace_id="ws_00000000000000000000000162",
        project_id="prj_00000000000000000000000162",
        session_id="ses_00000000000000000000000162",
        host_id="host_remote-test",
        actor_id="actor_remote-test",
        adapter="generic",
        adapter_version="manual-1",
        harness="codex",
        model="gpt-5.6-sol",
        local_label=None,
        lease_seconds=300,
    )[0]
    registry.replace_snapshots("lab-linux", [remote.base_snapshot(surface)])
    registry.bind_iterm2(
        remote_alias="lab-linux",
        surface_incarnation_id=surface.surface_incarnation_id,
        local_iterm_session_id="w0t0p0:AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE",
    )
    args = parser().parse_args(
        [
            "remote",
            "open",
            "lab-linux",
            surface.surface_incarnation_id,
            "--presence-db",
            str(owner_db),
        ]
    )
    with pytest.raises(ValueError, match="exact visible reveal is unavailable.*observe-only"):
        handle_remote_command(args)
