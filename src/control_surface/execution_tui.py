from __future__ import annotations

import curses
import re
import subprocess
from collections.abc import Callable

from pccp.event_store import EventStore

from .execution import ExecutionRow, execution_rows
from .navigation import NavigationAction, execute_navigation
from .presence_store import PresenceStore

_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")
_NAVIGATION_FAILURE_MESSAGE = "Terminal navigation failed; target is unavailable or stale."


def _mode_label(row: ExecutionRow) -> str:
    if row.snapshot.observation_state == "explicitly_closed":
        return "CLOSED"
    return {
        "waiting_human": "WAITING FOR YOU",
        "prompt_ready": "PROMPT READY",
        "working": "WORKING",
        "waiting_tool": "WAITING TOOL",
        "idle": "IDLE",
        "unknown": "UNKNOWN",
    }[row.snapshot.reported_mode]


def _clip(value: str, width: int) -> str:
    if width <= 0:
        return ""
    return value if len(value) <= width else value[: max(1, width - 3)] + "..."


def _terminal_safe(value: str | None, *, fallback: str = "") -> str:
    if value is None:
        return fallback
    if _CONTROL_CHARACTERS.search(value):
        return "[unsafe display value]"
    return value


def dashboard_lines(
    rows: list[ExecutionRow],
    *,
    selected: int = 0,
    width: int = 120,
    height: int | None = None,
    message: str | None = None,
    empty_message: str = "No terminal surfaces registered.",
) -> list[str]:
    waiting = sum(
        row.snapshot.observation_state == "observed"
        and row.snapshot.reported_mode == "waiting_human"
        for row in rows
    )
    stale = sum(row.snapshot.observation_state == "stale" for row in rows)
    risk = sum(row.snapshot.continuity_state == "handoff_at_risk" for row in rows)
    lines = [
        _clip("CONTROL SURFACE  /  EXECUTION", width),
        _clip(
            f"{len(rows)} surfaces   {waiting} waiting for you   {stale} stale   {risk} handoff at risk",
            width,
        ),
        "",
    ]
    if not rows:
        lines.extend((empty_message, "", "[/] filter  [r] refresh  [q] quit"))
        return lines
    selected = min(max(selected, 0), len(rows) - 1)
    indexed_rows = list(enumerate(rows))
    if height is not None:
        list_height = max(1, height - 11)
        row_capacity = max(1, list_height - 2)
        start = max(0, min(selected - row_capacity // 2, len(rows) - row_capacity))
        end = min(len(rows), start + row_capacity)
        indexed_rows = list(enumerate(rows[start:end], start=start))
        if start:
            lines.append(_clip(f"  ↑ {start} rows above", width))
        rows_below = len(rows) - end
    else:
        rows_below = 0
    for index, row in indexed_rows:
        marker = ">" if index == selected else " "
        label = _terminal_safe(row.display_label, fallback="Unlabelled surface")
        tool = "/".join(
            _terminal_safe(value) for value in (row.surface.harness, row.surface.model) if value
        )
        action = row.navigation
        open_state = "OPEN" if action else "VIEW ONLY"
        line = (
            f"{marker} {_mode_label(row):15}  {label}  |  {row.project_name}  |  "
            f"{tool or 'tool unknown'}  [{open_state}]"
        )
        lines.append(_clip(line, width))
    if rows_below:
        lines.append(_clip(f"  ↓ {rows_below} rows below", width))
    row = rows[selected]
    action = row.navigation
    lines.extend(
        (
            "",
            _clip(f"Project attention: {row.human_attention or 'None recorded.'}", width),
            _clip(
                f"Session objective: {row.work_session_objective or 'No session objective recorded.'}",
                width,
            ),
            _clip(
                f"Next action: {row.next_human_action or row.next_agent_action or 'None recorded.'}",
                width,
            ),
            _clip(
                f"Continuity: {row.snapshot.continuity_state.replace('_', ' ')}. "
                f"{row.continuity.handoff_objective or 'No exact-session handoff visible.'}",
                width,
            ),
            _clip(
                f"Navigation: {action.label + '. ' + action.limitation if action else row.snapshot.navigation_limitation}",
                width,
            ),
            "",
            _clip(
                message
                or "[Enter/o] open  [j/k or arrows] move  [/] filter  [r] refresh  [q] quit",
                width,
            ),
        )
    )
    return lines


def _filtered(rows: list[ExecutionRow], query: str) -> list[ExecutionRow]:
    needle = query.casefold().strip()
    if not needle:
        return rows
    return [
        row
        for row in rows
        if needle
        in " ".join(
            value
            for value in (
                row.display_label,
                row.location,
                row.project_name,
                row.surface.harness,
                row.surface.model,
                row.snapshot.reported_mode,
            )
            if value
        ).casefold()
    ]


def _selected_index(rows: list[ExecutionRow], selected_key: str | None, fallback: int) -> int:
    if not rows:
        return 0
    if selected_key is not None:
        for index, row in enumerate(rows):
            if row.source_key == selected_key:
                return index
    return min(max(fallback, 0), len(rows) - 1)


def _navigation_failure_message() -> str:
    return _NAVIGATION_FAILURE_MESSAGE


def run_execution_tui(
    event_store: EventStore,
    presence_store: PresenceStore,
    *,
    navigator: Callable[[NavigationAction], None] = execute_navigation,
) -> None:
    def main(screen: curses.window) -> None:
        curses.curs_set(0)
        selected = 0
        selected_row_key = None
        query = ""
        message = None
        while True:
            all_rows = execution_rows(event_store, presence_store)
            rows = _filtered(all_rows, query)
            selected = _selected_index(rows, selected_row_key, selected)
            if rows:
                selected_row_key = rows[selected].source_key
            height, width = screen.getmaxyx()
            screen.erase()
            for y, line in enumerate(
                dashboard_lines(
                    rows,
                    selected=selected,
                    width=max(1, width - 1),
                    height=max(1, height - 1),
                    message=message,
                    empty_message=(
                        "No surfaces match the filter."
                        if query and all_rows
                        else "No terminal surfaces registered."
                    ),
                )
            ):
                if y >= height - 1:
                    break
                screen.addstr(y, 0, line)
            screen.refresh()
            key = screen.get_wch()
            message = None
            if key in ("q", "Q"):
                return
            if key in (curses.KEY_DOWN, "j") and rows:
                selected = min(selected + 1, len(rows) - 1)
                selected_row_key = rows[selected].source_key
            elif key in (curses.KEY_UP, "k") and rows:
                selected = max(selected - 1, 0)
                selected_row_key = rows[selected].source_key
            elif key in ("\n", "\r", curses.KEY_ENTER, "o") and rows:
                action = rows[selected].navigation
                if action is None:
                    message = "This surface is view-only on the current host."
                else:
                    curses.def_prog_mode()
                    curses.endwin()
                    try:
                        navigator(action)
                    except (OSError, subprocess.SubprocessError, ValueError):
                        message = _navigation_failure_message()
                    else:
                        message = f"Opened {rows[selected].display_label}."
                    finally:
                        curses.reset_prog_mode()
                        screen.refresh()
            elif key == "/":
                curses.echo()
                curses.curs_set(1)
                screen.addstr(min(height - 1, len(rows) + 4), 0, "Filter: ")
                query = screen.getstr().decode("utf-8", errors="replace")[:80]
                curses.noecho()
                curses.curs_set(0)
            elif key == 27:
                query = ""

    curses.wrapper(main)
