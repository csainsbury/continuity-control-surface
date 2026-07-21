from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
import time
from pathlib import Path
from typing import Any

from pccp.event_store import EventStore
from pccp.ids import new_id

from .capture import ACTOR_TYPES, CONTEXT_DEFAULTS, CONTEXT_ENV
from .continuity_join import join_surfaces
from .execution import execution_rows
from .execution_tui import dashboard_lines, run_execution_tui
from .iterm2_adapter import probe_iterm2_current
from .navigation import execute_navigation, navigation_action
from .presence_models import (
    OUTWARD_PRESENCE_KEYS,
    new_operational_id,
)
from .presence_store import PresenceConflict, PresenceNotFound, PresenceStore
from .remote_registry import RemoteRegistry
from .ssh_transport import pull_remote_host
from .zellij_adapter import probe_zellij_current

PRESENCE_ENV = "CONTROL_SURFACE_PRESENCE_DB"
SURFACE_ENV = "CONTROL_SURFACE_SURFACE_ID"
CENTRAL_ENV = "CONTROL_SURFACE_CENTRAL_DB"
MODES = ("waiting_human", "waiting_tool", "prompt_ready", "working", "idle")
ZSH_INTEGRATION = r"""# Control Surface local terminal lifecycle; explicit context only.
autoload -Uz add-zsh-hook

_control_surface_context_ready() {
  [[ -n ${CONTROL_SURFACE_PRESENCE_DB:-} &&
     -n ${CONTROL_SURFACE_WORKSPACE_ID:-} &&
     -n ${CONTROL_SURFACE_PROJECT_ID:-} &&
     -n ${CONTROL_SURFACE_SESSION_ID:-} &&
     -n ${CONTROL_SURFACE_HOST_ID:-} &&
     -n ${CONTROL_SURFACE_ACTOR_ID:-} &&
     -n ${CONTROL_SURFACE_SURFACE_ID:-} ]]
}

_control_surface_register_and_heartbeat() {
  _control_surface_context_ready || return 0
  local -a register_args
  register_args=(terminal register
    --surface-incarnation-id "$CONTROL_SURFACE_SURFACE_ID"
    --adapter "${CONTROL_SURFACE_TERMINAL_ADAPTER:-generic}"
    --lease-seconds "${CONTROL_SURFACE_TERMINAL_LEASE_SECONDS:-300}")
  if [[ -n ${CONTROL_SURFACE_TERMINAL_LABEL:-} ]]; then
    register_args+=(--label "$CONTROL_SURFACE_TERMINAL_LABEL")
  fi
  command surface "${register_args[@]}" >/dev/null || return 1
  command surface terminal heartbeat "$CONTROL_SURFACE_SURFACE_ID" >/dev/null || return 1
}

_control_surface_start_heartbeat() {
  _control_surface_context_ready || return 1
  if [[ -n ${CONTROL_SURFACE_HEARTBEAT_PID:-} ]]; then
    if kill -0 "$CONTROL_SURFACE_HEARTBEAT_PID" 2>/dev/null; then
      return 0
    fi
    wait "$CONTROL_SURFACE_HEARTBEAT_PID" 2>/dev/null || true
    unset CONTROL_SURFACE_HEARTBEAT_PID
  fi
  local interval=$(( ${CONTROL_SURFACE_TERMINAL_LEASE_SECONDS:-300} / 3 ))
  (( interval >= 1 )) || interval=1
  command surface terminal heartbeat-loop "$CONTROL_SURFACE_SURFACE_ID" \
    --interval-seconds "$interval" --owner-pid "$$" >/dev/null 2>&1 &
  typeset -g CONTROL_SURFACE_HEARTBEAT_PID=$!
}

_control_surface_stop_heartbeat() {
  [[ -n ${CONTROL_SURFACE_HEARTBEAT_PID:-} ]] || return 0
  kill "$CONTROL_SURFACE_HEARTBEAT_PID" 2>/dev/null || true
  wait "$CONTROL_SURFACE_HEARTBEAT_PID" 2>/dev/null || true
  unset CONTROL_SURFACE_HEARTBEAT_PID
}

_control_surface_precmd() {
  _control_surface_register_and_heartbeat || return 1
  _control_surface_start_heartbeat
}

_control_surface_chpwd() {
  # Reuses only the explicit project/session environment; the directory is never inspected.
  _control_surface_register_and_heartbeat
}

_control_surface_zshexit() {
  _control_surface_context_ready || return 0
  _control_surface_stop_heartbeat
  command surface terminal close "$CONTROL_SURFACE_SURFACE_ID" >/dev/null || true
}

add-zsh-hook -d precmd _control_surface_precmd 2>/dev/null
add-zsh-hook -d chpwd _control_surface_chpwd 2>/dev/null
add-zsh-hook -d zshexit _control_surface_zshexit 2>/dev/null
add-zsh-hook precmd _control_surface_precmd
add-zsh-hook chpwd _control_surface_chpwd
add-zsh-hook zshexit _control_surface_zshexit
"""


def _add_presence_db(command: argparse.ArgumentParser) -> None:
    command.add_argument("--presence-db", type=Path)


def _add_binding_context(command: argparse.ArgumentParser, *, include_relay: bool = False) -> None:
    if include_relay:
        command.add_argument("--relay-db", type=Path)
    command.add_argument("--workspace-id")
    command.add_argument("--project-id")
    command.add_argument("--session-id")
    command.add_argument("--host-id")
    command.add_argument("--actor-id")
    command.add_argument("--harness")
    command.add_argument("--model")


def add_terminal_commands(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    terminal = commands.add_parser("terminal", help="manage explicit local terminal presence")
    terminal_commands = terminal.add_subparsers(dest="terminal_command", required=True)

    register = terminal_commands.add_parser("register", help="register one terminal lifetime")
    _add_presence_db(register)
    _add_binding_context(register)
    register.add_argument("--surface-incarnation-id")
    register.add_argument(
        "--adapter",
        choices=("generic", "zellij-current", "iterm2-current"),
        default="generic",
    )
    register.add_argument("--label")
    register.add_argument("--lease-seconds", type=int, default=300)
    register.add_argument("--host-alias", default="local-enrolled-host")

    listing = terminal_commands.add_parser("list", help="list registered local surfaces")
    _add_presence_db(listing)
    listing.add_argument("--central-db", type=Path)
    listing.add_argument("--format", choices=("text", "json"), default="text")

    show = terminal_commands.add_parser("show", help="show one registered local surface")
    show.add_argument("surface_incarnation_id")
    _add_presence_db(show)
    show.add_argument("--central-db", type=Path)
    show.add_argument("--format", choices=("text", "json"), default="text")

    heartbeat = terminal_commands.add_parser("heartbeat", help="observe one surface now")
    heartbeat.add_argument("surface_incarnation_id")
    _add_presence_db(heartbeat)

    heartbeat_loop = terminal_commands.add_parser(
        "heartbeat-loop", help="keep one explicitly owned surface observed"
    )
    heartbeat_loop.add_argument("surface_incarnation_id")
    _add_presence_db(heartbeat_loop)
    heartbeat_loop.add_argument("--interval-seconds", type=float, default=60.0)
    heartbeat_loop.add_argument("--owner-pid", type=int, required=True)

    mode = terminal_commands.add_parser("mode", help="record an explicit surface mode")
    mode.add_argument("surface_incarnation_id")
    mode.add_argument("mode", choices=MODES)
    _add_presence_db(mode)
    mode.add_argument("--reported-by")
    mode.add_argument("--report-source", choices=("user", "adapter"), default="user")

    close = terminal_commands.add_parser("close", help="explicitly close one surface")
    close.add_argument("surface_incarnation_id")
    _add_presence_db(close)

    open_surface = terminal_commands.add_parser(
        "open", help="navigate to one explicitly registered local surface"
    )
    open_surface.add_argument("surface_incarnation_id")
    _add_presence_db(open_surface)

    terminal_commands.add_parser(
        "zsh-init", help="emit idempotent add-zsh-hook lifecycle integration"
    )

    session = commands.add_parser("session", help="manage explicit project work sessions")
    session_commands = session.add_subparsers(dest="session_command", required=True)

    start = session_commands.add_parser("start", help="start and export a project work session")
    _add_presence_db(start)
    _add_binding_context(start, include_relay=True)
    start.add_argument("--surface-incarnation-id")
    start.add_argument("--actor-type", choices=ACTOR_TYPES)
    start.add_argument("--host-alias", default="local-enrolled-host")
    start.add_argument(
        "--adapter",
        choices=("generic", "zellij-current", "iterm2-current"),
        default="generic",
    )
    start.add_argument("--label")
    start.add_argument("--objective")
    start.add_argument("--lease-seconds", type=int, default=300)
    start.add_argument("--format", choices=("text", "shell"), default="text")

    status = session_commands.add_parser("status", help="show current work-session binding")
    _add_presence_db(status)
    status.add_argument("--workspace-id")
    status.add_argument("--project-id")
    status.add_argument("--session-id")

    execution = commands.add_parser("execution", help="open the keyboard terminal attention queue")
    execution.add_argument("--presence-db", type=Path)
    execution.add_argument("--central-db", type=Path)
    execution.add_argument("--format", choices=("tui", "text"), default="tui")
    execution.add_argument(
        "--pull-remote",
        action="store_true",
        help="pull every enrolled SSH snapshot before opening the queue",
    )


def _value(args: argparse.Namespace, name: str, *, default: Any = None) -> Any:
    explicit = getattr(args, name, None)
    if explicit is not None:
        return explicit
    environment_name = {
        "presence_db": PRESENCE_ENV,
        "surface_incarnation_id": SURFACE_ENV,
        "central_db": CENTRAL_ENV,
        **CONTEXT_ENV,
    }.get(name)
    if environment_name:
        environment = os.environ.get(environment_name)
        if environment:
            return Path(environment) if name.endswith("_db") else environment
    return CONTEXT_DEFAULTS.get(name, default)


def _required(args: argparse.Namespace, names: tuple[str, ...]) -> dict[str, Any]:
    values = {name: _value(args, name) for name in names}
    missing = []
    for name, value in values.items():
        if value is None:
            env = {
                "presence_db": PRESENCE_ENV,
                "surface_incarnation_id": SURFACE_ENV,
                "central_db": CENTRAL_ENV,
                **CONTEXT_ENV,
            }[name]
            missing.append(f"--{name.replace('_', '-')} or {env}")
    if missing:
        raise ValueError("missing terminal context: " + ", ".join(missing))
    return values


def _safe_path(value: Path) -> Path:
    if any(character in str(value) for character in ("\0", "\n", "\r")):
        raise ValueError("database path contains unsupported control characters")
    return value


def _display_path(value: Path) -> Path:
    return Path(os.path.relpath(value.resolve(), Path.cwd()))


def _store(args: argparse.Namespace) -> PresenceStore:
    path = _required(args, ("presence_db",))["presence_db"]
    return PresenceStore(
        _safe_path(Path(path)),
        host_alias=getattr(args, "host_alias", None) or "local-enrolled-host",
    )


def _joined_snapshots(store: PresenceStore, central_db: Path | None) -> dict[str, tuple[Any, Any]]:
    surfaces = store.list()
    observations = {
        surface.surface_incarnation_id: store.observation_state(surface) for surface in surfaces
    }
    if central_db is None:
        return {
            surface.surface_incarnation_id: (
                store.base_snapshot(surface),
                None,
            )
            for surface in surfaces
        }
    events = EventStore(_safe_path(central_db)).all_events()
    joined = join_surfaces(surfaces, events, observation_states=observations)
    return {
        surface.surface_incarnation_id: (
            store.base_snapshot(
                surface,
                continuity_state=joined[surface.surface_incarnation_id].state,
                continuity_reason=joined[surface.surface_incarnation_id].reason,
            ),
            joined[surface.surface_incarnation_id],
        )
        for surface in surfaces
    }


def _surface_text(store: PresenceStore, surface: Any, snapshot: Any) -> str:
    provenance = "not explicitly reported"
    if snapshot.report_source:
        source = "user-explicit" if snapshot.report_source == "user" else "adapter-explicit"
        provenance = f"{source} by {snapshot.reported_by} at {snapshot.reported_at.isoformat()}"
    preview = "none"
    closed = snapshot.observation_state == "explicitly_closed"
    action = None if closed else navigation_action(surface)
    if action is not None:
        preview = action.command_preview
    navigation_capability = "observe_only" if closed else snapshot.navigation_capability
    navigation_limitation = (
        "Closed surface lifetime ended; navigation is disabled."
        if closed
        else snapshot.navigation_limitation
    )
    return "\n".join(
        (
            f"Surface: {surface.surface_incarnation_id}",
            f"Local label: {surface.local_label or 'none'}",
            f"Project/work session: {surface.workspace_id} / {surface.project_id} / {surface.session_id}",
            f"Adapter: {snapshot.adapter} {snapshot.adapter_version}",
            f"Harness/model: {surface.harness or 'unknown'} / {surface.model or 'unknown'}",
            f"Presence: {snapshot.observation_state}; as of {snapshot.observed_at.isoformat()}",
            f"Mode: {snapshot.reported_mode}; {provenance}",
            f"Continuity: {snapshot.continuity_state}; {snapshot.continuity_reason}",
            f"Navigation: {navigation_capability}; {navigation_limitation}",
            f"Command preview: {preview}",
            "Synchronization: not performed; presence is local mutable state.",
        )
    )


def _register(args: argparse.Namespace) -> None:
    context = _required(
        args,
        ("presence_db", "workspace_id", "project_id", "session_id", "host_id", "actor_id"),
    )
    store = PresenceStore(
        _safe_path(Path(context["presence_db"])),
        host_alias=args.host_alias,
    )
    surface_id = _value(args, "surface_incarnation_id") or new_operational_id("srf")
    adapter = args.adapter
    adapter_version = "manual-1"
    locator = None
    iterm2_locator = None
    capability_reason = "Generic plain shell registered observe-only."
    if adapter == "zellij-current":
        capability = probe_zellij_current()
        adapter = capability.adapter
        adapter_version = capability.adapter_version
        locator = capability.native_session_name
        capability_reason = capability.reason
    elif adapter == "iterm2-current":
        capability = probe_iterm2_current()
        adapter = capability.adapter
        adapter_version = capability.adapter_version
        iterm2_locator = capability.native_session_id
        capability_reason = capability.reason
    surface, created = store.register(
        surface_incarnation_id=surface_id,
        workspace_id=context["workspace_id"],
        project_id=context["project_id"],
        session_id=context["session_id"],
        host_id=context["host_id"],
        actor_id=context["actor_id"],
        adapter=adapter,
        adapter_version=adapter_version,
        harness=_value(args, "harness"),
        model=_value(args, "model"),
        local_label=args.label,
        lease_seconds=args.lease_seconds,
        native_zellij_session=locator,
        native_iterm2_session=iterm2_locator,
    )
    print(f"Registration: {'created' if created else 'existing unchanged'}.")
    print(f"Surface incarnation: {surface.surface_incarnation_id}")
    print(f"Presence store: {_display_path(store.path)}")
    print(f"Capability: {store.base_snapshot(surface).navigation_capability}. {capability_reason}")
    print("Synchronization: not performed; presence is local mutable state.")


def _list_or_show(args: argparse.Namespace) -> None:
    store = _store(args)
    central = _value(args, "central_db")
    central_path = _safe_path(Path(central)) if central is not None else None
    joined = _joined_snapshots(store, central_path)
    surfaces = store.list()
    if args.terminal_command == "show":
        surfaces = [store.get(args.surface_incarnation_id)]
    if args.format == "json":
        payload = [
            joined[surface.surface_incarnation_id][0].model_dump(mode="json")
            for surface in surfaces
        ]
        assert all(set(item) == OUTWARD_PRESENCE_KEYS for item in payload)
        print(
            json.dumps(payload[0] if args.terminal_command == "show" else payload, sort_keys=True)
        )
        return
    if not surfaces:
        print("No registered terminal surfaces.")
        return
    print(
        "\n\n".join(
            _surface_text(store, surface, joined[surface.surface_incarnation_id][0])
            for surface in surfaces
        )
    )


def _session_start(args: argparse.Namespace) -> None:
    context = _required(
        args,
        ("presence_db", "relay_db", "workspace_id", "project_id", "host_id", "actor_id"),
    )
    presence_path = _safe_path(Path(context["presence_db"]))
    relay_path = _safe_path(Path(context["relay_db"]))
    store = PresenceStore(presence_path, host_alias=args.host_alias)
    session_id = _value(args, "session_id") or new_id("ses")
    surface_id = _value(args, "surface_incarnation_id") or new_operational_id("srf")
    store.ensure_work_session(
        context["workspace_id"], context["project_id"], session_id, objective=args.objective
    )
    exports = {
        "CONTROL_SURFACE_RELAY_DB": str(relay_path),
        "CONTROL_SURFACE_WORKSPACE_ID": context["workspace_id"],
        "CONTROL_SURFACE_PROJECT_ID": context["project_id"],
        "CONTROL_SURFACE_SESSION_ID": session_id,
        "CONTROL_SURFACE_HOST_ID": context["host_id"],
        "CONTROL_SURFACE_ACTOR_ID": context["actor_id"],
        "CONTROL_SURFACE_ACTOR_TYPE": _value(args, "actor_type", default="agent"),
        "CONTROL_SURFACE_HARNESS": _value(args, "harness", default="codex"),
        "CONTROL_SURFACE_MODEL": _value(args, "model", default="gpt-5.6-sol"),
        "CONTROL_SURFACE_PRESENCE_DB": str(presence_path),
        "CONTROL_SURFACE_SURFACE_ID": surface_id,
        "CONTROL_SURFACE_TERMINAL_ADAPTER": args.adapter,
        "CONTROL_SURFACE_TERMINAL_LABEL": args.label or "",
        "CONTROL_SURFACE_TERMINAL_LEASE_SECONDS": str(args.lease_seconds),
    }
    if args.format == "shell":
        for name, value in exports.items():
            print(f"export {name}={shlex.quote(str(value))}")
        return
    print(f"Work session: {session_id}")
    print(f"Surface incarnation: {surface_id}")
    print(f"Presence store: {_display_path(presence_path)}")
    print("Use --format shell with explicit eval to update the parent shell.")


def _session_status(args: argparse.Namespace) -> None:
    context = _required(args, ("presence_db", "workspace_id", "project_id", "session_id"))
    store = _store(args)
    binding = store.work_session(context["session_id"])
    if (binding.workspace_id, binding.project_id) != (
        context["workspace_id"],
        context["project_id"],
    ):
        raise ValueError("session identifier belongs to another workspace/project")
    surfaces = [
        surface
        for surface in store.list()
        if (surface.workspace_id, surface.project_id, surface.session_id)
        == (binding.workspace_id, binding.project_id, binding.session_id)
    ]
    print(f"Work session: {binding.workspace_id} / {binding.project_id} / {binding.session_id}")
    print(f"Objective: {binding.objective or 'No session objective recorded.'}")
    print(f"Registered surfaces: {len(surfaces)}")
    for surface in surfaces:
        print(f"- {surface.surface_incarnation_id}: {store.observation_state(surface)}")


def handle_terminal_command(args: argparse.Namespace) -> None:
    if args.command == "execution":
        context = _required(args, ("presence_db", "central_db"))
        presence = PresenceStore(_safe_path(Path(context["presence_db"])))
        events = EventStore(_safe_path(Path(context["central_db"])))
        if args.pull_remote:
            registry = RemoteRegistry(presence)
            hosts = registry.hosts()
            if not hosts:
                raise ValueError("no remote hosts are enrolled")
            for host in hosts:
                count, _ = pull_remote_host(registry, host.remote_alias)
                print(f"Pulled {host.remote_alias}: {count} cached surfaces.")
        if args.format == "text":
            print("\n".join(dashboard_lines(execution_rows(events, presence))))
        else:
            if not sys.stdin.isatty() or not sys.stdout.isatty():
                raise ValueError("surface execution requires a terminal; use --format text")
            run_execution_tui(events, presence)
    elif args.command == "terminal":
        if args.terminal_command == "register":
            _register(args)
        elif args.terminal_command in {"list", "show"}:
            _list_or_show(args)
        elif args.terminal_command == "heartbeat":
            surface = _store(args).heartbeat(args.surface_incarnation_id)
            print(f"Observed {surface.surface_incarnation_id}; synchronization not performed.")
        elif args.terminal_command == "heartbeat-loop":
            if not 0 < args.interval_seconds <= 28_800:
                raise ValueError("heartbeat interval must be greater than zero and at most 28800")
            if args.owner_pid <= 1 or os.getppid() != args.owner_pid:
                raise ValueError("heartbeat owner must be the explicit parent process")
            store = _store(args)
            while True:
                if os.getppid() != args.owner_pid:
                    return
                try:
                    store.heartbeat(args.surface_incarnation_id)
                except (PresenceConflict, PresenceNotFound):
                    return
                deadline = time.monotonic() + args.interval_seconds
                while (remaining := deadline - time.monotonic()) > 0:
                    time.sleep(min(1.0, remaining))
                    if os.getppid() != args.owner_pid:
                        return
        elif args.terminal_command == "mode":
            reported_by = args.reported_by or (
                "user" if args.report_source == "user" else _value(args, "actor_id")
            )
            if not reported_by:
                raise ValueError("--reported-by or CONTROL_SURFACE_ACTOR_ID is required")
            surface = _store(args).set_mode(
                args.surface_incarnation_id,
                args.mode,
                reported_by=reported_by,
                report_source=args.report_source,
            )
            source = "user-explicit" if args.report_source == "user" else "adapter-explicit"
            print(f"Mode: {surface.reported_mode}; {source} by {surface.reported_by}.")
        elif args.terminal_command == "close":
            surface = _store(args).close(args.surface_incarnation_id)
            print(f"Explicitly closed {surface.surface_incarnation_id}; tombstone retained.")
        elif args.terminal_command == "open":
            store = _store(args)
            surface = store.get(args.surface_incarnation_id)
            if store.observation_state(surface) == "explicitly_closed":
                raise ValueError("closed surface is view-only")
            action = navigation_action(surface)
            if action is None:
                if surface.adapter == "iterm2-current":
                    raise ValueError(
                        "iTerm2 session identity is validated; exact visible reveal is unavailable "
                        "— observe-only"
                    )
                raise ValueError(surface.adapter + " surface has no local navigation action")
            execute_navigation(action)
            print(f"Navigation: {action.label}. {action.limitation}")
        elif args.terminal_command == "zsh-init":
            print(ZSH_INTEGRATION, end="")
    elif args.session_command == "start":
        _session_start(args)
    else:
        _session_status(args)
