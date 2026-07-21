from __future__ import annotations

import os
import re
import selectors
import shutil
import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from .presence_models import validate_zellij_session_name

MINIMUM_ZELLIJ_VERSION = (0, 40, 0)
ZELLIJ_OUTPUT_LIMIT = 16_384
ZELLIJ_PROBE_TIMEOUT = 3.0
_VERSION = re.compile(r"^zellij\s+(\d+)\.(\d+)\.(\d+)(?:[-+][A-Za-z0-9.-]+)?$")


@dataclass(frozen=True)
class ZellijCapability:
    adapter: str
    adapter_version: str
    native_session_name: str | None
    reason: str

    @property
    def navigable(self) -> bool:
        return self.adapter == "zellij-current" and self.native_session_name is not None


@dataclass(frozen=True)
class BoundedCommandResult:
    returncode: int
    stdout: str
    overflowed: bool = False


def _terminate(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=0.2)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=0.2)


def _run_bounded(argv: list[str]) -> BoundedCommandResult:
    process = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert process.stdout is not None
    output = bytearray()
    overflowed = False
    deadline = time.monotonic() + ZELLIJ_PROBE_TIMEOUT
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _terminate(process)
                raise subprocess.TimeoutExpired(argv, ZELLIJ_PROBE_TIMEOUT)
            if not selector.select(remaining):
                if process.poll() is not None:
                    break
                _terminate(process)
                raise subprocess.TimeoutExpired(argv, ZELLIJ_PROBE_TIMEOUT)
            chunk = os.read(
                process.stdout.fileno(),
                min(4096, ZELLIJ_OUTPUT_LIMIT + 1 - len(output)),
            )
            if not chunk:
                break
            output.extend(chunk)
            if len(output) > ZELLIJ_OUTPUT_LIMIT:
                overflowed = True
                _terminate(process)
                break
        if not overflowed:
            remaining = max(0.01, deadline - time.monotonic())
            try:
                returncode = process.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                _terminate(process)
                raise
        else:
            returncode = process.returncode if process.returncode is not None else -1
    finally:
        selector.close()
        process.stdout.close()
    return BoundedCommandResult(
        returncode=returncode,
        stdout=bytes(output[:ZELLIJ_OUTPUT_LIMIT]).decode("utf-8", errors="replace"),
        overflowed=overflowed,
    )


def probe_zellij_current(
    *,
    environment: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] = shutil.which,
    runner: Callable[
        [list[str]], subprocess.CompletedProcess[str] | BoundedCommandResult
    ] = _run_bounded,
) -> ZellijCapability:
    environment = environment if environment is not None else os.environ
    session_name = environment.get("ZELLIJ_SESSION_NAME")
    if not environment.get("ZELLIJ") or not session_name:
        return ZellijCapability(
            adapter="generic",
            adapter_version="manual-1",
            native_session_name=None,
            reason="Current Zellij environment evidence is absent; registered observe-only.",
        )
    validate_zellij_session_name(session_name)
    binary = which("zellij")
    if binary is None:
        return ZellijCapability(
            adapter="generic",
            adapter_version="manual-1",
            native_session_name=None,
            reason="Zellij is unavailable; registered observe-only.",
        )
    try:
        version_result = runner([binary, "--version"])
    except (OSError, subprocess.SubprocessError):
        return ZellijCapability(
            adapter="generic",
            adapter_version="manual-1",
            native_session_name=None,
            reason="Zellij capability probing failed; registered observe-only.",
        )
    if getattr(version_result, "overflowed", False):
        return ZellijCapability(
            adapter="generic",
            adapter_version="manual-1",
            native_session_name=None,
            reason="Zellij version output exceeded the safe limit; registered observe-only.",
        )
    version_text = version_result.stdout.strip()[:80]
    match = _VERSION.fullmatch(version_text)
    if version_result.returncode != 0 or match is None:
        return ZellijCapability(
            adapter="generic",
            adapter_version="manual-1",
            native_session_name=None,
            reason="Zellij version is unsupported; registered observe-only.",
        )
    version = tuple(int(part) for part in match.groups())
    if version < MINIMUM_ZELLIJ_VERSION:
        return ZellijCapability(
            adapter="generic",
            adapter_version="manual-1",
            native_session_name=None,
            reason="Zellij version is unsupported; registered observe-only.",
        )
    try:
        sessions_result = runner([binary, "list-sessions", "--short", "--no-formatting"])
    except (OSError, subprocess.SubprocessError):
        sessions_result = None
    if sessions_result is not None and getattr(sessions_result, "overflowed", False):
        return ZellijCapability(
            adapter="generic",
            adapter_version="manual-1",
            native_session_name=None,
            reason="Zellij session output exceeded the safe limit; registered observe-only.",
        )
    if sessions_result is None or sessions_result.returncode != 0:
        return ZellijCapability(
            adapter="generic",
            adapter_version="manual-1",
            native_session_name=None,
            reason="Current Zellij session could not be revalidated; registered observe-only.",
        )
    sessions = {line.strip() for line in sessions_result.stdout.splitlines() if line.strip()}
    if session_name not in sessions:
        return ZellijCapability(
            adapter="generic",
            adapter_version="manual-1",
            native_session_name=None,
            reason="Current Zellij session disappeared; registered observe-only.",
        )
    return ZellijCapability(
        adapter="zellij-current",
        adapter_version=".".join(str(part) for part in version),
        native_session_name=session_name,
        reason=(
            "Session-level navigation is available; it may enter the Zellij container "
            "rather than the exact pane."
        ),
    )


def render_zellij_navigation_argv(native_session_name: str) -> list[str]:
    return ["zellij", "attach", validate_zellij_session_name(native_session_name)]
