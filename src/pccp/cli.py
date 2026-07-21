from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import uvicorn

from .api import central_app, relay_app
from .briefing import render_briefing
from .event_store import EventStore
from .jsonl import export_jsonl, import_jsonl
from .local_queue import LocalQueue
from .projection import project
from .sync import sync_once


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="pccp")
    commands = root.add_subparsers(dest="command", required=True)

    init = commands.add_parser("init")
    init.add_argument("--relay-db", type=Path)
    init.add_argument("--central-db", type=Path)

    enqueue = commands.add_parser("enqueue")
    enqueue.add_argument("--relay-db", type=Path, required=True)
    enqueue.add_argument("--file", type=Path, required=True)

    status = commands.add_parser("queue-status")
    status.add_argument("--relay-db", type=Path, required=True)

    sync = commands.add_parser("sync-once")
    sync.add_argument("--relay-db", type=Path, required=True)
    destination = sync.add_mutually_exclusive_group(required=True)
    destination.add_argument("--central-db", type=Path)
    destination.add_argument("--central-url")

    brief = commands.add_parser("brief")
    brief.add_argument("project_id")
    brief.add_argument("--central-db", type=Path, required=True)

    export = commands.add_parser("export")
    export.add_argument("--central-db", type=Path, required=True)
    export.add_argument("--output", type=Path, required=True)

    restore = commands.add_parser("import")
    restore.add_argument("--central-db", type=Path, required=True)
    restore.add_argument("--input", type=Path, required=True)
    restore.add_argument("--apply", action="store_true")

    central = commands.add_parser("central-serve")
    central.add_argument("--central-db", type=Path, required=True)
    central.add_argument("--port", type=int, default=7442)

    relay = commands.add_parser("relay-serve")
    relay.add_argument("--relay-db", type=Path, required=True)
    relay.add_argument("--central-url")
    relay.add_argument("--port", type=int, default=7441)
    return root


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
            result = sync_once(
                queue,
                central_url=args.central_url,
                token=os.environ.get("PCCP_API_TOKEN"),
            )
        print(json.dumps(result, sort_keys=True))
    elif args.command == "brief":
        store = EventStore(args.central_db)
        print(
            render_briefing(project(store.events_for_project(args.project_id), args.project_id)),
            end="",
        )
    elif args.command == "export":
        print(json.dumps({"exported": export_jsonl(EventStore(args.central_db), args.output)}))
    elif args.command == "import":
        print(
            json.dumps(
                import_jsonl(EventStore(args.central_db), args.input, apply=args.apply),
                sort_keys=True,
            )
        )
    elif args.command == "central-serve":
        token = os.environ.get("PCCP_API_TOKEN")
        if not token:
            raise SystemExit("PCCP_API_TOKEN is required")
        uvicorn.run(
            central_app(EventStore(args.central_db), token), host="127.0.0.1", port=args.port
        )
    elif args.command == "relay-serve":
        uvicorn.run(
            relay_app(
                LocalQueue(args.relay_db),
                central_url=args.central_url,
                token=os.environ.get("PCCP_API_TOKEN"),
            ),
            host="127.0.0.1",
            port=args.port,
        )


if __name__ == "__main__":
    main()
