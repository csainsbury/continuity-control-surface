from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

from control_surface.demo import run_judge_demo
from control_surface.presence_models import OUTWARD_PRESENCE_KEYS
from control_surface.presence_store import PresenceStore

WORKSPACE_ID = "ws_00000000000000000000000081"
PROJECT_ID = "prj_00000000000000000000000081"
OTHER_PROJECT_ID = "prj_00000000000000000000000082"
SESSION_ID = "ses_00000000000000000000000081"


def _environment(tmp_path: Path) -> dict[str, str]:
    environment = os.environ.copy()
    environment.update(
        {
            "CONTROL_SURFACE_RELAY_DB": str(tmp_path / "relay.sqlite"),
            "CONTROL_SURFACE_PRESENCE_DB": str(tmp_path / "presence" / "presence.sqlite"),
            "CONTROL_SURFACE_WORKSPACE_ID": WORKSPACE_ID,
            "CONTROL_SURFACE_PROJECT_ID": PROJECT_ID,
            "CONTROL_SURFACE_SESSION_ID": SESSION_ID,
            "CONTROL_SURFACE_HOST_ID": "host_terminal-cli",
            "CONTROL_SURFACE_ACTOR_ID": "actor_terminal-cli",
            "CONTROL_SURFACE_ACTOR_TYPE": "agent",
            "CONTROL_SURFACE_HARNESS": "codex",
            "CONTROL_SURFACE_MODEL": "gpt-5.6-sol",
        }
    )
    environment.pop("ZELLIJ", None)
    environment.pop("ZELLIJ_SESSION_NAME", None)
    return environment


def _run(
    args: list[str],
    *,
    environment: dict[str, str],
    cwd: Path,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "control_surface.cli", *args],
        env=environment,
        cwd=cwd,
        check=check,
        capture_output=True,
        text=True,
    )


def test_iterm2_registration_preserves_identity_but_open_is_observe_only(tmp_path: Path):
    environment = _environment(tmp_path)
    environment.update(
        {
            "TERM_PROGRAM": "iTerm.app",
            "TERM_PROGRAM_VERSION": "3.6.11",
            "ITERM_SESSION_ID": "w0t0p0:AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE",
        }
    )
    surface_id = "srf_00000000000000000000000000000089"
    registered = _run(
        [
            "terminal",
            "register",
            "--adapter",
            "iterm2-current",
            "--surface-incarnation-id",
            surface_id,
        ],
        environment=environment,
        cwd=tmp_path,
    )
    assert "Capability: observe_only" in registered.stdout
    assert "iTerm2 session identity is validated" in registered.stdout

    opened = _run(
        ["terminal", "open", surface_id],
        environment=environment,
        cwd=tmp_path,
        check=False,
    )
    assert opened.returncode != 0
    assert "exact visible reveal is unavailable" in opened.stderr
    assert "observe-only" in opened.stderr


def test_session_start_emits_complete_shell_safe_capture_context(tmp_path: Path):
    environment = _environment(tmp_path)
    unsafe_presence = tmp_path / "presence db;not-a-command" / "presence.sqlite"
    completed = _run(
        [
            "session",
            "start",
            "--presence-db",
            str(unsafe_presence),
            "--session-id",
            SESSION_ID,
            "--surface-incarnation-id",
            "srf_00000000000000000000000000000081",
            "--adapter",
            "zellij-current",
            "--label",
            "GPT A",
            "--lease-seconds",
            "45",
            "--format",
            "shell",
        ],
        environment=environment,
        cwd=tmp_path,
    )
    exports = {}
    for line in completed.stdout.splitlines():
        assert line.startswith("export CONTROL_SURFACE_")
        name, quoted = line.removeprefix("export ").split("=", 1)
        exports[name] = shlex.split(quoted)[0]
    assert set(exports) == {
        "CONTROL_SURFACE_RELAY_DB",
        "CONTROL_SURFACE_WORKSPACE_ID",
        "CONTROL_SURFACE_PROJECT_ID",
        "CONTROL_SURFACE_SESSION_ID",
        "CONTROL_SURFACE_HOST_ID",
        "CONTROL_SURFACE_ACTOR_ID",
        "CONTROL_SURFACE_ACTOR_TYPE",
        "CONTROL_SURFACE_HARNESS",
        "CONTROL_SURFACE_MODEL",
        "CONTROL_SURFACE_PRESENCE_DB",
        "CONTROL_SURFACE_SURFACE_ID",
        "CONTROL_SURFACE_TERMINAL_ADAPTER",
        "CONTROL_SURFACE_TERMINAL_LABEL",
        "CONTROL_SURFACE_TERMINAL_LEASE_SECONDS",
    }
    assert exports["CONTROL_SURFACE_PRESENCE_DB"] == str(unsafe_presence)
    assert exports["CONTROL_SURFACE_SESSION_ID"] == SESSION_ID
    assert exports["CONTROL_SURFACE_SURFACE_ID"].startswith("srf_")
    assert exports["CONTROL_SURFACE_TERMINAL_ADAPTER"] == "zellij-current"
    assert exports["CONTROL_SURFACE_TERMINAL_LABEL"] == "GPT A"
    assert exports["CONTROL_SURFACE_TERMINAL_LEASE_SECONDS"] == "45"
    assert not (tmp_path / "not-a-command").exists()


def test_terminal_lifecycle_is_explicit_local_and_json_is_sanitized(tmp_path: Path):
    environment = _environment(tmp_path)
    surface_id = "srf_00000000000000000000000000000082"
    registered = _run(
        [
            "terminal",
            "register",
            "--surface-incarnation-id",
            surface_id,
            "--label",
            "GPT A <local>",
        ],
        environment=environment,
        cwd=tmp_path,
    )
    assert "Registration: created." in registered.stdout
    assert "observe_only" in registered.stdout
    assert "Synchronization: not performed" in registered.stdout
    assert str(tmp_path) not in registered.stdout

    replay = _run(
        [
            "terminal",
            "register",
            "--surface-incarnation-id",
            surface_id,
            "--label",
            "GPT A <local>",
        ],
        environment=environment,
        cwd=tmp_path,
    )
    assert "Registration: existing unchanged." in replay.stdout

    mode = _run(
        ["terminal", "mode", surface_id, "waiting_human"],
        environment=environment,
        cwd=tmp_path,
    )
    assert "user-explicit by user" in mode.stdout
    heartbeat = _run(
        ["terminal", "heartbeat", surface_id],
        environment=environment,
        cwd=tmp_path,
    )
    assert "synchronization not performed" in heartbeat.stdout

    shown = _run(
        ["terminal", "show", surface_id],
        environment=environment,
        cwd=tmp_path,
    )
    assert "GPT A <local>" in shown.stdout
    assert "Presence: observed" in shown.stdout
    assert "Mode: waiting_human; user-explicit by user" in shown.stdout
    assert "Continuity: handoff_unknown" in shown.stdout
    assert "Navigation: observe_only" in shown.stdout

    listed = _run(
        ["terminal", "list", "--format", "json"],
        environment=environment,
        cwd=tmp_path,
    )
    payload = json.loads(listed.stdout)
    assert len(payload) == 1
    assert set(payload[0]) == OUTWARD_PRESENCE_KEYS
    assert "GPT A <local>" not in listed.stdout
    assert "native_zellij_session" not in listed.stdout

    closed = _run(
        ["terminal", "close", surface_id],
        environment=environment,
        cwd=tmp_path,
    )
    assert "tombstone retained" in closed.stdout
    stored = PresenceStore(environment["CONTROL_SURFACE_PRESENCE_DB"]).get(surface_id)
    assert stored.closed_at is not None
    closed_show = _run(
        ["terminal", "show", surface_id],
        environment=environment,
        cwd=tmp_path,
    )
    assert "Presence: explicitly_closed" in closed_show.stdout
    assert "Navigation: observe_only; Closed surface lifetime ended" in closed_show.stdout
    closed_open = _run(
        ["terminal", "open", surface_id],
        environment=environment,
        cwd=tmp_path,
        check=False,
    )
    assert closed_open.returncode != 0
    assert "closed surface is view-only" in closed_open.stderr


def test_zellij_request_without_current_evidence_degrades_truthfully(tmp_path: Path):
    environment = _environment(tmp_path)
    completed = _run(
        [
            "terminal",
            "register",
            "--adapter",
            "zellij-current",
            "--surface-incarnation-id",
            "srf_00000000000000000000000000000083",
        ],
        environment=environment,
        cwd=tmp_path,
    )
    assert "registered observe-only" in completed.stdout
    assert PresenceStore(environment["CONTROL_SURFACE_PRESENCE_DB"]).list()[0].adapter == (
        "generic"
    )


def test_flags_override_environment_and_missing_context_names_both_sources(tmp_path: Path):
    environment = _environment(tmp_path)
    flag_db = tmp_path / "flag" / "presence.sqlite"
    _run(
        [
            "terminal",
            "register",
            "--presence-db",
            str(flag_db),
            "--project-id",
            OTHER_PROJECT_ID,
            "--session-id",
            "ses_00000000000000000000000082",
        ],
        environment=environment,
        cwd=tmp_path,
    )
    surface = PresenceStore(flag_db).list()[0]
    assert surface.project_id == OTHER_PROJECT_ID
    assert not Path(environment["CONTROL_SURFACE_PRESENCE_DB"]).exists()

    empty_environment = os.environ.copy()
    for name in (
        "CONTROL_SURFACE_PRESENCE_DB",
        "CONTROL_SURFACE_WORKSPACE_ID",
        "CONTROL_SURFACE_PROJECT_ID",
        "CONTROL_SURFACE_SESSION_ID",
        "CONTROL_SURFACE_HOST_ID",
        "CONTROL_SURFACE_ACTOR_ID",
    ):
        empty_environment.pop(name, None)
    missing = _run(
        ["terminal", "register"],
        environment=empty_environment,
        cwd=tmp_path,
        check=False,
    )
    assert missing.returncode != 0
    assert "--presence-db or CONTROL_SURFACE_PRESENCE_DB" in missing.stderr
    assert "--workspace-id or CONTROL_SURFACE_WORKSPACE_ID" in missing.stderr
    assert "--session-id or CONTROL_SURFACE_SESSION_ID" in missing.stderr


def test_session_status_does_not_claim_parent_shell_mutation(tmp_path: Path):
    environment = _environment(tmp_path)
    started = _run(
        [
            "session",
            "start",
            "--session-id",
            SESSION_ID,
            "--objective",
            "Review the bounded terminal fix",
        ],
        environment=environment,
        cwd=tmp_path,
    )
    assert "explicit eval" in started.stdout
    status = _run(
        ["session", "status"],
        environment=environment,
        cwd=tmp_path,
    )
    assert f"{WORKSPACE_ID} / {PROJECT_ID} / {SESSION_ID}" in status.stdout
    assert "Objective: Review the bounded terminal fix" in status.stdout
    assert "Registered surfaces: 0" in status.stdout


def test_heartbeat_loop_keeps_surface_observed_and_exits_after_close(tmp_path: Path):
    environment = _environment(tmp_path)
    surface_id = "srf_00000000000000000000000000000129"
    _run(
        [
            "terminal",
            "register",
            "--surface-incarnation-id",
            surface_id,
            "--lease-seconds",
            "1",
        ],
        environment=environment,
        cwd=tmp_path,
    )
    before = PresenceStore(environment["CONTROL_SURFACE_PRESENCE_DB"]).get(surface_id)
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "control_surface.cli",
            "terminal",
            "heartbeat-loop",
            surface_id,
            "--interval-seconds",
            "0.05",
            "--owner-pid",
            str(os.getpid()),
        ],
        env=environment,
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + 2
    during = before
    while during.last_observed_at == before.last_observed_at and time.monotonic() < deadline:
        time.sleep(0.05)
        during = PresenceStore(environment["CONTROL_SURFACE_PRESENCE_DB"]).get(surface_id)
    assert during.last_observed_at > before.last_observed_at
    first_loop_observation = during.last_observed_at
    time.sleep(0.12)
    during = PresenceStore(environment["CONTROL_SURFACE_PRESENCE_DB"]).get(surface_id)
    assert during.last_observed_at > first_loop_observation
    _run(["terminal", "close", surface_id], environment=environment, cwd=tmp_path)
    assert process.wait(timeout=2) == 0
    assert PresenceStore(environment["CONTROL_SURFACE_PRESENCE_DB"]).get(surface_id).closed_at


def test_execution_text_command_is_human_readable_and_requires_both_stores(tmp_path: Path):
    environment = _environment(tmp_path)
    demo = run_judge_demo(tmp_path / "judge")
    environment["CONTROL_SURFACE_CENTRAL_DB"] = str(demo.central_db)
    _run(
        [
            "terminal",
            "register",
            "--label",
            "GPT A",
            "--surface-incarnation-id",
            "srf_00000000000000000000000000000119",
        ],
        environment=environment,
        cwd=tmp_path,
    )
    rendered = _run(
        ["execution", "--format", "text"],
        environment=environment,
        cwd=tmp_path,
    )
    assert "CONTROL SURFACE  /  EXECUTION" in rendered.stdout
    assert "GPT A" in rendered.stdout
    assert "Project attention:" in rendered.stdout
    assert "[Enter/o] open" in rendered.stdout

    environment.pop("CONTROL_SURFACE_CENTRAL_DB")
    missing = _run(
        ["execution", "--format", "text"],
        environment=environment,
        cwd=tmp_path,
        check=False,
    )
    assert missing.returncode != 0
    assert "--central-db or CONTROL_SURFACE_CENTRAL_DB" in missing.stderr


def test_zsh_integration_is_idempotent_preserves_hooks_and_has_no_preexec(tmp_path: Path):
    environment = _environment(tmp_path)
    emitted = _run(
        ["terminal", "zsh-init"],
        environment=environment,
        cwd=tmp_path,
    ).stdout
    assert "add-zsh-hook precmd _control_surface_precmd" in emitted
    assert "add-zsh-hook chpwd _control_surface_chpwd" in emitted
    assert "add-zsh-hook zshexit _control_surface_zshexit" in emitted
    assert "preexec" not in emitted
    assert "$PWD" not in emitted
    assert "HIST" not in emitted
    assert "BUFFER" not in emitted

    integration = tmp_path / "control-surface.zsh"
    integration.write_text(emitted, encoding="ascii")
    probe = tmp_path / "probe.zsh"
    probe.write_text(
        """autoload -Uz add-zsh-hook
existing_precmd() { :; }
add-zsh-hook precmd existing_precmd
source "$1"
source "$1"
print -l -- ${precmd_functions[@]}
print -- CHPWD
print -l -- ${chpwd_functions[@]}
print -- EXIT
print -l -- ${zshexit_functions[@]}
""",
        encoding="ascii",
    )
    checked = subprocess.run(
        ["zsh", "-f", str(probe), str(integration)],
        env={"PATH": os.environ["PATH"]},
        check=True,
        capture_output=True,
        text=True,
    )
    assert checked.stdout.count("existing_precmd") == 1
    assert checked.stdout.count("_control_surface_precmd") == 1
    assert checked.stdout.count("_control_surface_chpwd") == 1
    assert checked.stdout.count("_control_surface_zshexit") == 1


def test_zsh_hooks_register_heartbeat_and_close_from_explicit_context(tmp_path: Path):
    environment = _environment(tmp_path)
    emitted = _run(
        ["terminal", "zsh-init"],
        environment=environment,
        cwd=tmp_path,
    ).stdout
    integration = tmp_path / "control-surface.zsh"
    integration.write_text(emitted, encoding="ascii")
    log = tmp_path / "surface-calls.log"
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_surface = fake_bin / "surface"
    fake_surface.write_text(
        """#!/bin/sh
printf '%s\\n' "$*" >> "$CONTROL_SURFACE_TEST_LOG"
if [ "$1 $2" = "terminal heartbeat-loop" ]; then
  sleep 30
fi
""",
        encoding="ascii",
    )
    fake_surface.chmod(0o700)
    probe = tmp_path / "lifecycle.zsh"
    probe.write_text(
        """source "$1"
_control_surface_precmd
_control_surface_precmd
_control_surface_chpwd
first_pid=$CONTROL_SURFACE_HEARTBEAT_PID
kill "$first_pid"
wait "$first_pid" 2>/dev/null || true
CONTROL_SURFACE_HEARTBEAT_PID=999999
_control_surface_precmd
sleep 0.1
_control_surface_zshexit
""",
        encoding="ascii",
    )
    environment.update(
        {
            "PATH": f"{fake_bin}:{environment['PATH']}",
            "CONTROL_SURFACE_TEST_LOG": str(log),
            "CONTROL_SURFACE_TERMINAL_LABEL": "GPT A",
            "CONTROL_SURFACE_SURFACE_ID": "srf_00000000000000000000000000000099",
        }
    )

    subprocess.run(
        ["zsh", "-f", str(probe), str(integration)],
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )
    calls = log.read_text(encoding="ascii").splitlines()
    assert sum(call.startswith("terminal register ") for call in calls) == 4
    assert sum(call.startswith("terminal heartbeat ") for call in calls) == 4
    assert sum(call.startswith("terminal heartbeat-loop ") for call in calls) == 2
    assert sum(call.startswith("terminal close ") for call in calls) >= 1
    assert all(str(tmp_path.resolve()) not in call for call in calls)


def test_heartbeat_loop_rejects_a_process_that_is_not_its_explicit_owner(tmp_path: Path):
    environment = _environment(tmp_path)
    result = _run(
        [
            "terminal",
            "heartbeat-loop",
            "srf_00000000000000000000000000000130",
            "--owner-pid",
            str(os.getpid() + 1),
        ],
        environment=environment,
        cwd=tmp_path,
        check=False,
    )
    assert result.returncode != 0
    assert "heartbeat owner must be the explicit parent process" in result.stderr


def test_heartbeat_loop_exits_after_its_explicit_owner_process_disappears(tmp_path: Path):
    environment = _environment(tmp_path)
    surface_id = "srf_00000000000000000000000000000131"
    _run(
        ["terminal", "register", "--surface-incarnation-id", surface_id],
        environment=environment,
        cwd=tmp_path,
    )
    helper = subprocess.run(
        [
            sys.executable,
            "-c",
            """import os, subprocess, sys
p = subprocess.Popen([
    sys.executable, '-m', 'control_surface.cli', 'terminal', 'heartbeat-loop',
    sys.argv[1], '--interval-seconds', '10', '--owner-pid', str(os.getpid())
], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
print(p.pid, flush=True)
""",
            surface_id,
        ],
        env=environment,
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    )
    child_pid = int(helper.stdout.strip())
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        os.kill(child_pid, 15)
        pytest.fail("heartbeat loop remained alive after its explicit owner exited")
