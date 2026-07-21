from __future__ import annotations

import argparse
import os
from pathlib import Path

from .iterm2_adapter import probe_iterm2_current
from .presence_store import PresenceStore
from .remote_registry import RemoteRegistry
from .ssh_transport import pull_remote_host

PRESENCE_ENV = "CONTROL_SURFACE_PRESENCE_DB"


def add_remote_commands(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    remote = commands.add_parser("remote", help="manage explicit SSH snapshot sources")
    subcommands = remote.add_subparsers(dest="remote_command", required=True)

    enroll = subcommands.add_parser("enroll", help="enroll one SSH config host alias")
    enroll.add_argument("remote_alias")
    enroll.add_argument("--presence-db", type=Path)
    enroll.add_argument("--ssh-target", required=True)
    enroll.add_argument("--remote-presence-db", required=True)
    enroll.add_argument("--surface-command", default="surface")

    pull = subcommands.add_parser("pull", help="pull sanitized presence snapshots over SSH")
    pull.add_argument("remote_alias", nargs="?")
    pull.add_argument("--all", action="store_true")
    pull.add_argument("--presence-db", type=Path)

    listing = subcommands.add_parser("list", help="list enrolled hosts and cached surfaces")
    listing.add_argument("--presence-db", type=Path)

    bind = subcommands.add_parser("bind", help="bind a remote surface to this iTerm2 session")
    bind.add_argument("remote_alias")
    bind.add_argument("surface_incarnation_id")
    bind.add_argument("--presence-db", type=Path)
    bind.add_argument("--label")
    bind.add_argument(
        "--replace",
        action="store_true",
        help="explicitly replace an existing owner-local iTerm2 binding",
    )

    open_surface = subcommands.add_parser(
        "open", help="report the observe-only state of a bound iTerm2 identity"
    )
    open_surface.add_argument("remote_alias")
    open_surface.add_argument("surface_incarnation_id")
    open_surface.add_argument("--presence-db", type=Path)


def _registry(args: argparse.Namespace) -> RemoteRegistry:
    path = args.presence_db or os.environ.get(PRESENCE_ENV)
    if path is None:
        raise ValueError(f"missing remote context: --presence-db or {PRESENCE_ENV}")
    return RemoteRegistry(PresenceStore(Path(path)))


def _pull(registry: RemoteRegistry, aliases: list[str]) -> None:
    for alias in aliases:
        count, pulled_at = pull_remote_host(registry, alias)
        print(f"Remote: {alias}; cached surfaces: {count}; pulled at: {pulled_at.isoformat()}.")
    print("Reachability: cached SSH snapshot only; current remote liveness is not inferred.")


def handle_remote_command(args: argparse.Namespace) -> None:
    registry = _registry(args)
    if args.remote_command == "enroll":
        host, created = registry.enroll(
            remote_alias=args.remote_alias,
            ssh_target=args.ssh_target,
            remote_presence_db=args.remote_presence_db,
            surface_command=args.surface_command,
        )
        print(f"Remote: {host.remote_alias}; {'enrolled' if created else 'existing unchanged'}.")
        print("Connection details remain owner-local in the protected presence store.")
    elif args.remote_command == "pull":
        if args.all == bool(args.remote_alias):
            raise ValueError("choose exactly one remote alias or --all")
        aliases = (
            [host.remote_alias for host in registry.hosts()] if args.all else [args.remote_alias]
        )
        if not aliases:
            raise ValueError("no remote hosts are enrolled")
        _pull(registry, aliases)
    elif args.remote_command == "list":
        cached = registry.cached_surfaces()
        for host in registry.hosts():
            surfaces = [item for item in cached if item.remote_alias == host.remote_alias]
            status = host.last_pull_at.isoformat() if host.last_pull_at else "never"
            print(f"Remote: {host.remote_alias}; cached: {len(surfaces)}; last pull: {status}.")
            for item in surfaces:
                label = item.local_label or item.snapshot.surface_incarnation_id
                binding = "iTerm2 bound" if item.local_iterm_session_id else "view only"
                print(f"- {label}: {item.snapshot.reported_mode}; {binding}")
        if not registry.hosts():
            print("No remote hosts enrolled.")
    elif args.remote_command == "bind":
        capability = probe_iterm2_current()
        if capability.native_session_id is None:
            raise ValueError("run remote bind inside the iTerm2 session that owns the SSH terminal")
        _, created = registry.bind_iterm2(
            remote_alias=args.remote_alias,
            surface_incarnation_id=args.surface_incarnation_id,
            local_iterm_session_id=capability.native_session_id,
            local_label=args.label,
            replace=args.replace,
        )
        status = (
            "replaced"
            if created and args.replace
            else "created"
            if created
            else "existing unchanged"
        )
        print(f"Binding: {status}; owner-local iTerm2 session identity recorded.")
        print(
            "iTerm2 session identity is validated; exact visible reveal is unavailable "
            "— observe-only."
        )
    else:
        matches = [
            cached
            for cached in registry.cached_surfaces()
            if (
                cached.remote_alias,
                cached.snapshot.surface_incarnation_id,
            )
            == (args.remote_alias, args.surface_incarnation_id)
        ]
        if len(matches) != 1:
            raise ValueError("remote surface is not present in the exact cached source")
        if matches[0].snapshot.observation_state == "explicitly_closed":
            raise ValueError("closed remote surface is view-only")
        registry.binding(args.remote_alias, args.surface_incarnation_id)
        raise ValueError(
            "iTerm2 session identity is validated; exact visible reveal is unavailable "
            "— observe-only"
        )
