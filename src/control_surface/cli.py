from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import uvicorn

from pccp.api import central_app, relay_app
from pccp.briefing import render_briefing
from pccp.errors import PCCPError
from pccp.event_store import EventStore
from pccp.jsonl import export_jsonl, import_jsonl
from pccp.local_queue import LocalQueue
from pccp.projection import project
from pccp.sync import sync_once

from .capture import (
    ATTEMPT_OUTCOMES,
    EPISTEMIC_STATUSES,
    add_capture_context_arguments,
    capture_output,
    record_from_args,
)
from .demo import run_judge_demo
from .presence_store import PresenceStore
from .remote_cli import add_remote_commands, handle_remote_command
from .terminal_cli import add_terminal_commands, handle_terminal_command
from .web import portfolio_app


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="surface")
    commands = root.add_subparsers(dest="command", required=True)

    init = commands.add_parser("init", help="initialize relay or central storage")
    init.add_argument("--relay-db", type=Path)
    init.add_argument("--central-db", type=Path)

    enqueue = commands.add_parser("enqueue", help="validate and capture an event draft")
    enqueue.add_argument("--relay-db", type=Path, required=True)
    enqueue.add_argument("--file", type=Path, required=True)

    status = commands.add_parser("queue-status", help="show local delivery state")
    status.add_argument("--relay-db", type=Path, required=True)

    sync = commands.add_parser("sync-once", help="synchronize pending events once")
    sync.add_argument("--relay-db", type=Path, required=True)
    destination = sync.add_mutually_exclusive_group(required=True)
    destination.add_argument("--central-db", type=Path)
    destination.add_argument("--central-url")

    brief = commands.add_parser("brief", help="render a deterministic project briefing")
    brief.add_argument("project_id")
    brief.add_argument("--central-db", type=Path, required=True)

    export = commands.add_parser("export", help="export immutable events as JSONL")
    export.add_argument("--central-db", type=Path, required=True)
    export.add_argument("--output", type=Path, required=True)

    restore = commands.add_parser("import", help="validate or import a JSONL event set")
    restore.add_argument("--central-db", type=Path, required=True)
    restore.add_argument("--input", type=Path, required=True)
    restore.add_argument("--apply", action="store_true")

    central = commands.add_parser("central-serve", help="serve the authenticated event API")
    central.add_argument("--central-db", type=Path, required=True)
    central.add_argument("--port", type=int, default=7442)

    relay = commands.add_parser("relay-serve", help="serve the local relay API")
    relay.add_argument("--relay-db", type=Path, required=True)
    relay.add_argument("--central-url")
    relay.add_argument("--port", type=int, default=7441)

    serve = commands.add_parser("serve", help="serve the read-only portfolio")
    serve.add_argument("--central-db", type=Path, required=True)
    serve.add_argument("--presence-db", type=Path)
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument(
        "--demo-mode",
        action="store_true",
        help="disclose that the served workspace contains fictional demo data",
    )

    demo = commands.add_parser("judge-demo", help="seed the deterministic judge demonstration")
    demo.add_argument("--output-dir", type=Path, default=Path("control-surface-demo"))

    finding = commands.add_parser("record-finding", help="capture a structured finding locally")
    finding.add_argument("--statement", required=True)
    finding.add_argument("--epistemic-status", choices=EPISTEMIC_STATUSES, required=True)
    finding.add_argument("--implication", action="append", default=[])
    finding.add_argument("--requires-follow-up", action="store_true")
    add_capture_context_arguments(finding)

    attempt = commands.add_parser("record-attempt", help="capture a structured attempt locally")
    attempt.add_argument("--objective", required=True)
    attempt.add_argument("--method", required=True)
    attempt.add_argument("--result", required=True)
    attempt.add_argument("--outcome", choices=ATTEMPT_OUTCOMES, required=True)
    attempt.add_argument("--failure-reason")
    attempt.add_argument("--condition", action="append", default=[])
    attempt.add_argument("--retry-when", action="append", default=[])
    add_capture_context_arguments(attempt)

    handoff = commands.add_parser("record-handoff", help="capture a structured handoff locally")
    handoff.add_argument("--objective", required=True)
    handoff.add_argument("--completed", action="append", default=[])
    handoff.add_argument("--unresolved-question", action="append", default=[])
    handoff.add_argument("--next-action", action="append", default=[])
    handoff.add_argument("--human-review-required", action="store_true")
    handoff.add_argument("--finding-event", action="append", default=[])
    handoff.add_argument("--attempt-event", action="append", default=[])
    handoff.add_argument("--decision-event", action="append", default=[])
    handoff.add_argument("--task-event", action="append", default=[])
    add_capture_context_arguments(handoff)
    add_terminal_commands(commands)
    add_remote_commands(commands)
    return root


def _api_token() -> str | None:
    return os.environ.get("SURFACE_API_TOKEN") or os.environ.get("PCCP_API_TOKEN")


def main() -> None:
    args = parser().parse_args()
    if args.command == "init":
        if not args.relay_db and not args.central_db:
            raise SystemExit("at least one database path is required")
        if args.relay_db:
            LocalQueue(args.relay_db)
        if args.central_db:
            EventStore(args.central_db)
    elif args.command == "enqueue":
        raw = json.loads(args.file.read_text(encoding="utf-8"))
        result = LocalQueue(args.relay_db).enqueue(raw)
        print(json.dumps({"status": result.status, "event_id": result.event.event_id}))
    elif args.command == "queue-status":
        print(json.dumps(LocalQueue(args.relay_db).status(), sort_keys=True))
    elif args.command == "sync-once":
        queue = LocalQueue(args.relay_db)
        if args.central_db:
            result = sync_once(queue, transport=EventStore(args.central_db).ingest_batch)
        else:
            result = sync_once(queue, central_url=args.central_url, token=_api_token())
        print(json.dumps(result, sort_keys=True))
    elif args.command == "brief":
        store = EventStore(args.central_db)
        state = project(store.events_for_project(args.project_id), args.project_id)
        print(render_briefing(state), end="")
    elif args.command == "export":
        print(json.dumps({"exported": export_jsonl(EventStore(args.central_db), args.output)}))
    elif args.command == "import":
        result = import_jsonl(EventStore(args.central_db), args.input, apply=args.apply)
        print(json.dumps(result, sort_keys=True))
    elif args.command == "central-serve":
        token = _api_token()
        if not token:
            raise SystemExit("SURFACE_API_TOKEN or PCCP_API_TOKEN is required")
        uvicorn.run(
            central_app(EventStore(args.central_db), token),
            host="127.0.0.1",
            port=args.port,
        )
    elif args.command == "relay-serve":
        uvicorn.run(
            relay_app(
                LocalQueue(args.relay_db),
                central_url=args.central_url,
                token=_api_token(),
            ),
            host="127.0.0.1",
            port=args.port,
        )
    elif args.command == "serve":
        presence_store = PresenceStore(args.presence_db) if args.presence_db else None
        uvicorn.run(
            portfolio_app(
                EventStore(args.central_db),
                demo_mode=args.demo_mode,
                presence_store=presence_store,
            ),
            host="127.0.0.1",
            port=args.port,
        )
    elif args.command == "judge-demo":
        try:
            result = run_judge_demo(args.output_dir)
        except FileExistsError as exc:
            raise SystemExit(str(exc)) from None
        print("\n".join(result.lines()))
    elif args.command in {"record-finding", "record-attempt", "record-handoff"}:
        try:
            context, result = record_from_args(args)
        except (PCCPError, ValueError) as exc:
            raise SystemExit(str(exc)) from None
        print("\n".join(capture_output(context, result)))
    elif args.command in {"terminal", "session", "execution"}:
        try:
            handle_terminal_command(args)
        except (PCCPError, ValueError) as exc:
            raise SystemExit(str(exc)) from None
    elif args.command == "remote":
        try:
            handle_remote_command(args)
        except (PCCPError, ValueError) as exc:
            raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
