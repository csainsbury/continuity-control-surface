from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

from control_surface.zellij_adapter import (
    ZELLIJ_PROBE_TIMEOUT,
    probe_zellij_current,
    render_zellij_navigation_argv,
)


def _result(stdout: str, returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr="")


def test_absent_zellij_evidence_degrades_to_generic_without_failure():
    capability = probe_zellij_current(environment={}, which=lambda _: None)
    assert capability.adapter == "generic"
    assert capability.navigable is False
    assert "observe-only" in capability.reason


def test_hostile_current_session_name_is_rejected_before_process_use():
    with pytest.raises(ValueError, match="invalid Zellij session"):
        probe_zellij_current(
            environment={"ZELLIJ": "1", "ZELLIJ_SESSION_NAME": "--evil;touch unsafe"},
            which=lambda _: "/usr/bin/zellij",
            runner=lambda _: pytest.fail("runner must not receive hostile evidence"),
        )


def test_unsupported_version_degrades_to_observe_only():
    capability = probe_zellij_current(
        environment={"ZELLIJ": "1", "ZELLIJ_SESSION_NAME": "work"},
        which=lambda _: "/usr/bin/zellij",
        runner=lambda _: _result("zellij 0.39.2\n"),
    )
    assert capability.adapter == "generic"
    assert "unsupported" in capability.reason


def test_disappeared_session_degrades_instead_of_fuzzy_fallback():
    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if argv[-1] == "--version":
            return _result("zellij 0.42.2\n")
        return _result("different-session\n")

    capability = probe_zellij_current(
        environment={"ZELLIJ": "1", "ZELLIJ_SESSION_NAME": "work"},
        which=lambda _: "/usr/bin/zellij",
        runner=runner,
    )
    assert capability.adapter == "generic"
    assert "disappeared" in capability.reason


def test_validated_current_session_renders_structured_container_navigation_argv():
    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if argv[-1] == "--version":
            return _result("zellij 0.42.2\n")
        assert argv == [
            "/usr/bin/zellij",
            "list-sessions",
            "--short",
            "--no-formatting",
        ]
        return _result("work\nother\n")

    capability = probe_zellij_current(
        environment={"ZELLIJ": "1", "ZELLIJ_SESSION_NAME": "work"},
        which=lambda _: "/usr/bin/zellij",
        runner=runner,
    )
    assert capability.adapter == "zellij-current"
    assert capability.adapter_version == "0.42.2"
    assert capability.native_session_name == "work"
    assert "exact pane" in capability.reason
    assert render_zellij_navigation_argv("work") == ["zellij", "attach", "work"]
    with pytest.raises(ValueError):
        render_zellij_navigation_argv("work; rm -rf anything")


def test_excessive_executable_output_is_terminated_at_byte_limit(tmp_path: Path):
    executable = tmp_path / "zellij-output-fixture"
    executable.write_text(
        f"""#!{sys.executable}
import sys

if sys.argv[1:] == ["--version"]:
    print("zellij 0.42.2")
else:
    while True:
        sys.stdout.write("work\\n" * 1024)
        sys.stdout.flush()
""",
        encoding="ascii",
    )
    executable.chmod(0o700)
    started = time.monotonic()

    capability = probe_zellij_current(
        environment={"ZELLIJ": "1", "ZELLIJ_SESSION_NAME": "work"},
        which=lambda _: str(executable),
    )

    assert capability.adapter == "generic"
    assert "exceeded the safe limit" in capability.reason
    assert time.monotonic() - started < ZELLIJ_PROBE_TIMEOUT
