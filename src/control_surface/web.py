from __future__ import annotations

import secrets
import subprocess
from collections import defaultdict
from collections.abc import Callable
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from pccp.domain import CanonicalEvent
from pccp.event_store import EventStore
from pccp.projection import ProjectState, project

from .execution import (
    ExecutionFilters,
    execution_rows,
    render_execution,
    validate_execution_row_key,
)
from .explorer import (
    VIEW_LABELS,
    attention_badges,
    attention_reason,
    html_text,
    portfolio_sort_key,
    render_orientation_header,
    render_view,
    render_view_navigation,
)
from .navigation import NavigationAction, execute_navigation
from .presence_store import PresenceStore

__all__ = [
    "attention_badges",
    "portfolio_app",
    "portfolio_sort_key",
    "render_portfolio",
]


ALLOWED_EXPLORER_HOSTS = {"localhost", "127.0.0.1", "::1", "testserver"}
_MAX_REVEAL_FORM_BYTES = 2048
_MAX_ORIGIN_BYTES = 512
_MAX_ROW_KEY_BYTES = 256
_HEX_BYTES = frozenset(b"0123456789abcdefABCDEF")
_NONCE_BYTES = frozenset(b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")


def _bounded_ascii(value: str, *, maximum: int) -> bytes:
    encoded = value.encode("ascii")
    if (
        not encoded
        or len(encoded) > maximum
        or any(byte < 0x20 or byte == 0x7F for byte in encoded)
    ):
        raise ValueError("invalid ASCII value")
    return encoded


def _validate_reveal_origin(origin: str | None, expected_origin: str) -> None:
    if origin is None:
        raise ValueError("missing origin")
    origin_bytes = _bounded_ascii(origin, maximum=_MAX_ORIGIN_BYTES)
    expected_bytes = _bounded_ascii(expected_origin, maximum=_MAX_ORIGIN_BYTES)
    parsed = urlsplit(origin)
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.hostname is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("invalid origin")
    _ = parsed.port
    if not secrets.compare_digest(origin_bytes, expected_bytes):
        raise ValueError("cross-origin request")


def _validate_percent_encoding(body: bytes) -> None:
    index = 0
    while index < len(body):
        if body[index] == ord("%"):
            if index + 2 >= len(body) or any(
                byte not in _HEX_BYTES for byte in body[index + 1 : index + 3]
            ):
                raise ValueError("invalid percent encoding")
            index += 3
        else:
            index += 1


def _parse_reveal_form(body: bytes, reveal_nonce: str) -> str:
    _validate_percent_encoding(body)
    decoded = body.decode("ascii")
    fields = parse_qs(
        decoded,
        keep_blank_values=True,
        strict_parsing=True,
        max_num_fields=2,
    )
    if set(fields) != {"row_key", "reveal_nonce"} or any(
        len(values) != 1 for values in fields.values()
    ):
        raise ValueError("invalid reveal form")

    expected_nonce = _bounded_ascii(reveal_nonce, maximum=len(reveal_nonce))
    supplied_nonce = _bounded_ascii(fields["reveal_nonce"][0], maximum=len(expected_nonce))
    if (
        len(supplied_nonce) != len(expected_nonce)
        or any(byte not in _NONCE_BYTES for byte in supplied_nonce)
        or not secrets.compare_digest(supplied_nonce, expected_nonce)
    ):
        raise ValueError("invalid reveal capability")

    row_key = fields["row_key"][0]
    _bounded_ascii(row_key, maximum=_MAX_ROW_KEY_BYTES)
    return validate_execution_row_key(row_key)


class LoopbackHostMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        raw_host = next(
            (value.decode("latin-1") for key, value in scope["headers"] if key == b"host"),
            "",
        )
        try:
            hostname = urlsplit(f"//{raw_host}").hostname
        except ValueError:
            hostname = None
        if hostname is None or hostname.lower() not in ALLOWED_EXPLORER_HOSTS:
            response = PlainTextResponse("Invalid host header", status_code=400)
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def _project_states(
    events: list[CanonicalEvent],
) -> tuple[list[ProjectState], dict[str, list[CanonicalEvent]]]:
    events_by_project: dict[str, list[CanonicalEvent]] = defaultdict(list)
    for event in events:
        events_by_project[event.project_id].append(event)
    states = [
        project(events_by_project[project_id], project_id)
        for project_id in sorted(events_by_project)
    ]
    return sorted(states, key=portfolio_sort_key), events_by_project


def _badge_markup(state: ProjectState) -> str:
    badges = attention_badges(state)
    if not badges:
        return '<span class="badge badge-quiet">NO ACTIVE FLAGS</span>'
    return "".join(
        f'<span class="badge badge-{badge.lower().replace(" ", "-")}">{html_text(badge)}</span>'
        for badge in badges
    )


def _portfolio_item(state: ProjectState, selected: bool) -> str:
    query = html_text("?" + urlencode({"project": state.project_id, "view": "overview"}))
    active = " is-active" if selected else ""
    current = ' aria-current="true"' if selected else ""
    milestone = state.current_milestone
    milestone_title = milestone["title"] if milestone else "No active milestone"
    return f"""
      <a class="project-row{active}" href="{query}"{current}>
        <span class="project-row-top">
          <strong>{html_text(state.name or state.project_id)}</strong>
          <span class="project-state">{html_text(state.project_status.upper())}</span>
        </span>
        <span class="project-purpose">{html_text(state.purpose or "Purpose not recorded")}</span>
        <span class="project-milestone">{html_text(milestone_title)}</span>
        <span class="badges">{_badge_markup(state)}</span>
        <span class="attention-reason">{html_text(attention_reason(state))}</span>
      </a>
    """


def _empty_page(*, demo_mode: bool = False, execution_enabled: bool = False) -> str:
    return _page_shell(
        portfolio='<p class="empty">No projects have been synchronized.</p>',
        detail="""
          <section class="empty-state">
            <p class="eyebrow">Portfolio empty</p>
            <h2>Control Surface</h2>
            <p>No deterministic project state is available.</p>
          </section>
        """,
        project_count=0,
        demo_mode=demo_mode,
        execution_enabled=execution_enabled,
    )


def _page_shell(
    *,
    portfolio: str,
    detail: str,
    project_count: int,
    demo_mode: bool,
    execution_enabled: bool = False,
) -> str:
    demo_disclosure = (
        '<p class="demo-disclosure">Demo workspace | Fictional projects and data</p>'
        if demo_mode
        else ""
    )
    execution_link = (
        '<nav class="header-nav" aria-label="Primary"><a href="/execution">Execution</a></nav>'
        if execution_enabled
        else ""
    )
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Control Surface | Never lose the thread</title>
  <style>
    :root {{
      color-scheme: light;
      --ink: #172027;
      --muted: #65717a;
      --line: #d7dde1;
      --line-strong: #b9c2c8;
      --panel: #f3f5f6;
      --paper: #ffffff;
      --accent: #086c73;
      --accent-soft: #e9f4f4;
      --human: #875000;
      --human-soft: #fff5df;
      --blocked: #a23a35;
      --blocked-soft: #fff0ef;
      --ready: #246842;
      --ready-soft: #edf8f1;
      --info: #315e87;
      --info-soft: #edf4fa;
      --code: #20282d;
    }}
    * {{ box-sizing: border-box; }}
    html, body {{ margin: 0; max-width: 100%; }}
    body {{ background: var(--paper); color: var(--ink); font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; font-size: 14px; letter-spacing: 0; }}
    a {{ color: var(--accent); text-underline-offset: 2px; }}
    a:focus-visible, summary:focus-visible {{ outline: 3px solid #69aeb2; outline-offset: 2px; }}
    .app-header {{ min-height: 74px; border-bottom: 1px solid var(--line); display: flex; align-items: center; justify-content: space-between; gap: 24px; padding: 14px 26px; }}
    .brand {{ display: flex; align-items: center; gap: 12px; min-width: 0; }}
    .brand-mark {{ width: 30px; height: 30px; background: var(--ink); border: 6px solid var(--accent); box-shadow: inset 0 0 0 3px var(--paper); flex: 0 0 auto; }}
    .brand h1 {{ font-size: 19px; line-height: 1.15; margin: 0; }}
    .brand p, .header-meta {{ color: var(--muted); margin: 3px 0 0; font-size: 12px; }}
    .tagline {{ color: var(--ink); font-weight: 700; }}
    .header-meta {{ margin: 0; text-align: right; text-transform: uppercase; }}
    .demo-disclosure {{ color: var(--muted); font-size: 10px; font-weight: 750; margin: 0; text-transform: uppercase; }}
    .header-nav a {{ font-size: 12px; font-weight: 750; }}
    .layout {{ display: grid; grid-template-columns: minmax(300px, 355px) minmax(0, 1fr); min-height: calc(100vh - 75px); }}
    .portfolio {{ background: var(--panel); border-right: 1px solid var(--line); min-width: 0; padding: 20px 14px 40px; }}
    .section-label, .eyebrow, .micro-label {{ color: var(--muted); font-size: 10px; font-weight: 800; margin: 0 0 9px; text-transform: uppercase; }}
    .project-list {{ display: grid; gap: 8px; min-width: 0; }}
    .project-row {{ display: grid; gap: 7px; color: inherit; text-decoration: none; background: var(--paper); border: 1px solid var(--line); border-left: 4px solid transparent; border-radius: 6px; min-width: 0; padding: 12px; width: 100%; }}
    .project-row:hover {{ border-color: var(--line-strong); }}
    .project-row.is-active {{ border-left-color: var(--accent); box-shadow: 0 1px 0 rgba(23, 32, 39, .04); }}
    .project-row-top {{ display: flex; align-items: baseline; justify-content: space-between; gap: 12px; min-width: 0; }}
    .project-row strong {{ font-size: 14px; overflow-wrap: anywhere; }}
    .project-state, .project-milestone {{ color: var(--muted); font-size: 10px; font-weight: 750; }}
    .project-purpose {{ color: #39464e; line-height: 1.4; overflow-wrap: anywhere; }}
    .attention-reason {{ border-top: 1px solid var(--line); color: #46535b; font-size: 11px; line-height: 1.35; padding-top: 7px; overflow-wrap: anywhere; }}
    .badges, .state-line {{ display: flex; flex-wrap: wrap; gap: 5px; min-height: 21px; }}
    .badge, .state-chip, .freshness-chip, .coverage-chip, .owner {{ display: inline-flex; align-items: center; min-height: 21px; border: 1px solid currentColor; border-radius: 4px; padding: 2px 6px; font-size: 9px; font-weight: 800; white-space: nowrap; }}
    .badge-needs-human {{ color: var(--human); background: var(--human-soft); }}
    .badge-blocked {{ color: var(--blocked); background: var(--blocked-soft); }}
    .badge-ready {{ color: var(--ready); background: var(--ready-soft); }}
    .badge-quiet {{ color: var(--muted); background: var(--panel); }}
    .detail {{ min-width: 0; padding: 24px clamp(20px, 3.5vw, 54px) 60px; }}
    .orientation-header {{ display: grid; grid-template-columns: minmax(0, 1.35fr) minmax(260px, .65fr); gap: clamp(24px, 4vw, 52px); align-items: start; }}
    .orientation-title h2 {{ font-size: clamp(27px, 3vw, 40px); line-height: 1.08; margin: 0; overflow-wrap: anywhere; }}
    .project-purpose-main {{ color: #39464e; font-size: 15px; line-height: 1.55; margin: 10px 0 14px; max-width: 74ch; }}
    .state-chip {{ color: var(--accent); background: var(--accent-soft); }}
    .freshness-chip {{ color: var(--human); background: var(--human-soft); }}
    .coverage-chip {{ color: var(--info); background: var(--info-soft); }}
    .milestone-summary {{ border-left: 3px solid var(--accent); padding: 2px 0 2px 16px; }}
    .milestone-summary h3 {{ font-size: 17px; margin: 0 0 6px; }}
    .milestone-summary p {{ line-height: 1.45; margin: 0 0 7px; }}
    .milestone-summary .criteria {{ color: #46535b; font-size: 12px; }}
    .view-tabs {{ display: flex; gap: 0; border-bottom: 1px solid var(--line); margin: 24px 0; overflow-x: auto; scrollbar-width: thin; }}
    .view-tab {{ color: var(--muted); flex: 0 0 auto; font-size: 11px; font-weight: 800; padding: 11px 14px 10px; text-decoration: none; text-transform: uppercase; border-bottom: 3px solid transparent; }}
    .view-tab:hover {{ color: var(--ink); }}
    .view-tab.is-active {{ border-bottom-color: var(--accent); color: var(--ink); }}
    .orientation-spine {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); border-bottom: 1px solid var(--line); border-top: 1px solid var(--line); margin-bottom: 28px; }}
    .orientation-spine > div {{ min-width: 0; padding: 16px 18px 18px; position: relative; }}
    .orientation-spine > div + div {{ border-left: 1px solid var(--line); }}
    .orientation-spine > div > span {{ color: var(--accent); font-size: 10px; font-weight: 800; }}
    .orientation-spine strong {{ display: block; font-size: 13px; line-height: 1.4; overflow-wrap: anywhere; }}
    .overview-grid {{ display: grid; grid-template-columns: minmax(0, 1.3fr) minmax(250px, .7fr); gap: 26px; margin-bottom: 10px; }}
    .overview-column {{ min-width: 0; }}
    .attention-panel, .handoff-focus {{ border: 1px solid var(--line); border-radius: 6px; padding: 17px; }}
    .attention-panel {{ align-self: start; background: var(--human-soft); border-color: #dcc697; }}
    .attention-title {{ color: var(--human); font-size: 15px; font-weight: 850; margin-bottom: 8px; }}
    .content-section {{ border-top: 1px solid var(--line); padding: 20px 0 6px; }}
    .section-heading, .item-topline, .event-topline {{ display: flex; align-items: baseline; justify-content: space-between; gap: 16px; }}
    .section-heading h3 {{ font-size: 13px; margin: 0 0 13px; text-transform: uppercase; }}
    .section-heading > span {{ color: var(--muted); font-size: 11px; }}
    .plain-list {{ margin: 0; padding-left: 18px; }}
    .plain-list li {{ line-height: 1.5; margin: 4px 0; }}
    .empty {{ color: var(--muted); line-height: 1.5; margin: 6px 0; }}
    .direction-row {{ border-left: 3px solid var(--ready); margin: 8px 0 14px; padding-left: 12px; }}
    .direction-row p {{ margin: 4px 0; line-height: 1.45; }}
    .supporting {{ color: var(--muted); font-size: 12px; }}
    .item-grid, .decision-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 310px), 1fr)); gap: 10px; }}
    .item-card {{ border: 1px solid var(--line); border-radius: 6px; min-width: 0; padding: 14px; }}
    .item-card h4 {{ font-size: 14px; margin: 0; overflow-wrap: anywhere; }}
    .item-card > p {{ line-height: 1.48; margin: 8px 0; }}
    .tone-human {{ border-left: 4px solid var(--human); }}
    .tone-blocked {{ border-left: 4px solid var(--blocked); }}
    .tone-ready, .tone-accepted, .tone-completed {{ border-left: 4px solid var(--ready); }}
    .owner-human {{ color: var(--human); }}
    .owner-agent {{ color: var(--ready); }}
    .owner-system {{ color: var(--info); }}
    .forensic-id {{ color: var(--muted); display: inline-block; font: 9px/1.4 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; overflow-wrap: anywhere; }}
    .compact-fields {{ display: grid; gap: 6px; margin: 10px 0 0; }}
    .compact-fields > div {{ display: grid; grid-template-columns: minmax(90px, .35fr) minmax(0, 1fr); gap: 10px; }}
    .compact-fields dt {{ color: var(--muted); font-size: 10px; font-weight: 800; text-transform: uppercase; }}
    .compact-fields dd {{ line-height: 1.4; margin: 0; overflow-wrap: anywhere; }}
    .trust-panel {{ background: var(--panel); border: 1px solid var(--line); border-radius: 6px; display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 18px; margin-top: 24px; padding: 18px; }}
    .trust-wide {{ grid-column: 1 / -1; }}
    .warning-text {{ color: var(--human); }}
    .handoff-focus {{ margin-bottom: 18px; }}
    .handoff-focus h3 {{ font-size: 18px; margin: 0 0 16px; }}
    .recent-columns {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 18px; }}
    .recent-columns h4 {{ font-size: 11px; margin: 0 0 8px; text-transform: uppercase; }}
    .decision-section.tone-human .section-heading h3 {{ color: var(--human); }}
    .decision-section.tone-accepted .section-heading h3 {{ color: var(--ready); }}
    .decision-question {{ color: #39464e; font-weight: 650; }}
    .accepted-direction {{ font-size: 16px; font-weight: 750; }}
    .decision-options {{ display: grid; gap: 7px; margin: 12px 0; }}
    .decision-option {{ background: var(--panel); border-radius: 4px; padding: 10px; }}
    .decision-option p {{ font-size: 12px; margin: 5px 0 0; }}
    .decision-option span {{ color: var(--muted); font-weight: 750; }}
    .evidence {{ border-top: 1px solid var(--line); margin-top: 12px; padding-top: 11px; }}
    .evidence ul {{ list-style: none; margin: 0; padding: 0; }}
    .evidence li {{ line-height: 1.45; margin: 5px 0; overflow-wrap: anywhere; }}
    .evidence-type {{ color: var(--info); font-size: 9px; font-weight: 850; }}
    .event-links {{ font-size: 11px; line-height: 1.5; overflow-wrap: anywhere; }}
    .missing-ref {{ color: var(--blocked); }}
    .forward-grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }}
    .forward-lane {{ border-top: 4px solid var(--line-strong); padding: 14px 0 4px; }}
    .forward-lane .item-card {{ margin-bottom: 9px; }}
    .lane-human {{ border-top-color: var(--human); }}
    .lane-ready {{ border-top-color: var(--ready); }}
    .lane-blocked {{ border-top-color: var(--blocked); }}
    .lane-system {{ border-top-color: var(--info); }}
    .timeline-trust-cue {{ color: var(--muted); font-size: 11px; margin: 0 0 10px; }}
    .methodology {{ background: var(--panel); border: 1px solid var(--line); border-radius: 6px; margin-top: 18px; padding: 12px 14px; }}
    .methodology summary {{ color: var(--info); cursor: pointer; font-size: 11px; font-weight: 800; }}
    .methodology p {{ line-height: 1.5; margin: 10px 0 0; }}
    .timeline-legend {{ display: flex; flex-wrap: wrap; gap: 6px 12px; margin: 14px 0 20px; }}
    .timeline-legend span {{ font-size: 9px; font-weight: 850; text-transform: uppercase; }}
    .timeline-pagination {{ align-items: center; border-bottom: 1px solid var(--line); border-top: 1px solid var(--line); color: var(--muted); display: flex; font-size: 11px; justify-content: space-between; margin: 0 0 20px; padding: 10px 0; }}
    .timeline-pagination > div {{ display: flex; gap: 12px; }}
    .timeline-pagination-bottom {{ border-bottom: 0; margin: 4px 0 0; }}
    .pagination-disabled {{ color: #89939a; }}
    .event-list {{ position: relative; }}
    .timeline::before {{ background: var(--line); bottom: 0; content: ""; left: 7px; position: absolute; top: 0; width: 2px; }}
    .event-row {{ display: grid; grid-template-columns: 16px minmax(0, 1fr); gap: 12px; padding: 0 0 18px; position: relative; scroll-margin-top: 16px; }}
    .event-marker {{ background: var(--paper); border: 3px solid var(--line-strong); border-radius: 50%; height: 16px; position: relative; width: 16px; z-index: 1; }}
    .category-milestone .event-marker {{ border-color: var(--accent); }}
    .category-task .event-marker {{ border-color: var(--info); }}
    .category-decision .event-marker {{ border-color: var(--human); }}
    .category-finding .event-marker {{ border-color: var(--ready); }}
    .category-attempt .event-marker {{ border-color: var(--blocked); }}
    .category-handoff .event-marker {{ background: var(--ink); border-color: var(--ink); }}
    .category-correction .event-marker {{ background: var(--human-soft); border-color: var(--human); }}
    .event-body {{ min-width: 0; }}
    .event-topline time {{ color: var(--muted); flex: 0 0 auto; font-size: 10px; }}
    .event-label {{ font-size: 11px; font-weight: 850; text-transform: uppercase; }}
    .event-body > p {{ line-height: 1.45; margin: 5px 0; }}
    .event-meta {{ color: var(--muted); font-size: 10px; overflow-wrap: anywhere; }}
    details {{ border-top: 1px solid var(--line); margin-top: 9px; padding-top: 8px; }}
    summary {{ color: var(--accent); cursor: pointer; font-size: 11px; font-weight: 750; }}
    .compact-events .event-row {{ padding-bottom: 12px; }}
    .brief-panel pre {{ background: var(--code); color: #f5f7f8; border-radius: 6px; margin: 0; min-height: 360px; min-width: 0; max-width: 100%; overflow: auto; padding: 22px; white-space: pre-wrap; overflow-wrap: anywhere; font: 12px/1.58 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }}
    .fingerprint {{ color: var(--muted); font: 10px/1.5 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; overflow-wrap: anywhere; }}
    .empty-state h2 {{ font-size: 34px; margin: 0; }}
    @media (max-width: 900px) {{
      .layout {{ grid-template-columns: minmax(270px, 310px) minmax(0, 1fr); }}
      .orientation-header, .overview-grid {{ grid-template-columns: minmax(0, 1fr); }}
      .orientation-spine {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
      .orientation-spine > div:nth-child(3) {{ border-left: 0; border-top: 1px solid var(--line); }}
      .orientation-spine > div:nth-child(4) {{ border-top: 1px solid var(--line); }}
      .recent-columns {{ grid-template-columns: minmax(0, 1fr); }}
    }}
    @media (max-width: 680px) {{
      html, body {{ overflow-x: hidden; width: 100%; }}
      .app-header {{ align-items: flex-start; flex-wrap: wrap; padding: 13px 16px; }}
      .header-meta {{ display: none; }}
      .demo-disclosure {{ flex: 1 0 100%; padding-left: 42px; }}
      .layout {{ grid-template-columns: minmax(0, 1fr); width: 100%; }}
      .portfolio {{ border-bottom: 1px solid var(--line); border-right: 0; padding: 16px; width: 100%; }}
      .project-list {{ display: grid; gap: 8px; grid-template-columns: repeat(2, minmax(0, 1fr)); overflow: visible; }}
      .project-row {{ padding: 10px; }}
      .project-row.is-active {{ grid-column: 1 / -1; order: -1; }}
      .project-row:not(.is-active) .project-purpose {{ display: none; }}
      .project-row:not(.is-active) .project-row-top {{ align-items: flex-start; flex-direction: column; gap: 3px; }}
      .detail {{ padding: 22px 16px 42px; width: 100%; }}
      .state-line > span {{ min-width: 0; overflow-wrap: anywhere; white-space: normal; }}
      .orientation-spine, .forward-grid, .trust-panel {{ grid-template-columns: minmax(0, 1fr); }}
      .orientation-spine > div + div {{ border-left: 0; border-top: 1px solid var(--line); }}
      .trust-wide {{ grid-column: auto; }}
      .compact-fields > div {{ grid-template-columns: minmax(0, 1fr); gap: 2px; }}
      .section-heading, .event-topline {{ align-items: flex-start; flex-direction: column; gap: 3px; }}
      .view-tabs {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); overflow: visible; }}
      .view-tab {{ min-width: 0; padding: 10px 4px; text-align: center; white-space: nowrap; }}
      .timeline-pagination {{ align-items: flex-start; flex-direction: column; gap: 8px; }}
    }}
  </style>
</head>
<body>
  <header class="app-header">
    <div class="brand"><span class="brand-mark" aria-hidden="true"></span><div><h1>Control Surface</h1><p class="tagline">Never lose the thread.</p></div></div>
    {demo_disclosure}
    {execution_link}
    <p class="header-meta">{html_text(project_count)} projects<br>Read-only structured history</p>
  </header>
  <main class="layout">
    <aside class="portfolio" aria-label="Project portfolio"><p class="section-label">Where should I look?</p><nav class="project-list">{portfolio}</nav></aside>
    <article class="detail">{detail}</article>
  </main>
</body>
</html>"""


def render_portfolio(
    store: EventStore,
    selected_project_id: str | None = None,
    selected_view: str = "overview",
    timeline_page: int = 1,
    *,
    demo_mode: bool = False,
    execution_enabled: bool = False,
) -> str:
    if selected_view not in VIEW_LABELS:
        raise KeyError(selected_view)
    all_events = store.all_events()
    states, events_by_project = _project_states(all_events)
    if not states:
        if selected_project_id is not None:
            raise KeyError(selected_project_id)
        return _empty_page(demo_mode=demo_mode, execution_enabled=execution_enabled)
    by_id = {state.project_id: state for state in states}
    if selected_project_id is not None and selected_project_id not in by_id:
        raise KeyError(selected_project_id)
    selected = by_id[selected_project_id] if selected_project_id else states[0]
    portfolio = "".join(
        _portfolio_item(state, selected=state.project_id == selected.project_id) for state in states
    )
    events = events_by_project[selected.project_id]
    detail = (
        render_orientation_header(selected)
        + render_view_navigation(selected.project_id, selected_view)
        + f'<section class="view-content" aria-label="{html_text(VIEW_LABELS[selected_view])}">'
        + render_view(selected_view, selected, events, timeline_page)
        + "</section>"
    )
    return _page_shell(
        portfolio=portfolio,
        detail=detail,
        project_count=len(states),
        demo_mode=demo_mode,
        execution_enabled=execution_enabled,
    )


def portfolio_app(
    store: EventStore,
    *,
    demo_mode: bool = False,
    presence_store: PresenceStore | None = None,
    navigator: Callable[[NavigationAction], None] = execute_navigation,
) -> FastAPI:
    reveal_nonce = secrets.token_urlsafe(32)
    app = FastAPI(
        title="Control Surface",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.add_middleware(LoopbackHostMiddleware)

    @app.get("/", response_class=HTMLResponse)
    def portfolio(
        project_id: str | None = Query(default=None, alias="project"),
        selected_view: str = Query(default="overview", alias="view"),
        timeline_page: int = Query(default=1, alias="page", ge=1),
    ) -> HTMLResponse:
        try:
            content = render_portfolio(
                store,
                project_id,
                selected_view,
                timeline_page,
                demo_mode=demo_mode,
                execution_enabled=presence_store is not None,
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="project or view not found") from None
        return HTMLResponse(
            content,
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
                "X-Content-Type-Options": "nosniff",
            },
        )

    if presence_store is not None:

        @app.get("/execution", response_class=HTMLResponse)
        def execution(
            project_id: str | None = Query(default=None, alias="project"),
            harness: str | None = Query(default=None),
            model: str | None = Query(default=None),
            mode: str | None = Query(default=None),
            observation: str | None = Query(default=None),
            continuity: str | None = Query(default=None),
            refresh_value: str | None = Query(default=None, alias="refresh"),
            filter_display: str | None = Query(default=None, alias="filters"),
        ) -> HTMLResponse:
            try:
                refresh_seconds = int(refresh_value) if refresh_value else None
            except ValueError:
                raise HTTPException(status_code=422, detail="invalid refresh interval") from None
            if refresh_seconds is not None and not 5 <= refresh_seconds <= 300:
                raise HTTPException(status_code=422, detail="invalid refresh interval")
            if filter_display not in {None, "", "show"}:
                raise HTTPException(status_code=422, detail="invalid filter display")
            return HTMLResponse(
                render_execution(
                    store,
                    presence_store,
                    ExecutionFilters(
                        project_id=project_id or None,
                        harness=harness or None,
                        model=model or None,
                        mode=mode or None,
                        observation=observation or None,
                        continuity=continuity or None,
                        refresh_seconds=refresh_seconds,
                        show_filters=filter_display == "show",
                    ),
                    demo_mode=demo_mode,
                    reveal_nonce=reveal_nonce,
                ),
                headers={
                    "Cache-Control": "no-store",
                    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
                    "X-Content-Type-Options": "nosniff",
                },
            )

        @app.post("/execution/reveal")
        async def reveal_terminal(request: Request) -> RedirectResponse:
            host = request.headers.get("host", "")
            expected_origin = f"{request.url.scheme}://{host}"
            origin = request.headers.get("origin")
            try:
                _validate_reveal_origin(origin, expected_origin)
            except (TypeError, UnicodeError, ValueError):
                raise HTTPException(status_code=403, detail="reveal request rejected") from None

            content_type = request.headers.get("content-type", "").split(";", 1)[0].strip()
            if content_type != "application/x-www-form-urlencoded":
                raise HTTPException(status_code=403, detail="reveal request rejected")
            body = await request.body()
            if len(body) > _MAX_REVEAL_FORM_BYTES:
                raise HTTPException(status_code=403, detail="reveal request rejected")
            try:
                row_key = _parse_reveal_form(body, reveal_nonce)
            except (TypeError, UnicodeError, ValueError):
                raise HTTPException(status_code=403, detail="reveal request rejected") from None

            matches = [
                candidate
                for candidate in execution_rows(store, presence_store)
                if candidate.source_key == row_key
            ]
            if len(matches) != 1:
                raise HTTPException(status_code=404, detail="terminal surface not found")
            row = matches[0]
            if row.navigation is None or row.navigation.adapter != "iterm2-current":
                raise HTTPException(status_code=409, detail="terminal surface is not revealable")
            try:
                navigator(row.navigation)
            except (OSError, subprocess.SubprocessError, ValueError):
                raise HTTPException(
                    status_code=409,
                    detail="terminal reveal failed; target is unavailable or stale",
                ) from None
            return RedirectResponse("/execution", status_code=303)

    return app
