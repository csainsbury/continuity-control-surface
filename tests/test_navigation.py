from __future__ import annotations

import subprocess
from datetime import datetime, timezone

import pytest

from control_surface.navigation import (
    NAVIGATION_TIMEOUT_SECONDS,
    execute_navigation,
    navigation_action,
)
from control_surface.presence_models import SurfaceRegistration


def _surface(adapter: str, **locators: str) -> SurfaceRegistration:
    return SurfaceRegistration(
        surface_incarnation_id="srf_00000000000000000000000000000101",
        enrolled_host_id="enr_00000000000000000000000000000101",
        host_incarnation_id="hinc_00000000000000000000000000000101",
        workspace_id="ws_00000000000000000000000101",
        project_id="prj_00000000000000000000000101",
        session_id="ses_00000000000000000000000101",
        host_id="host_navigation-test",
        actor_id="actor_navigation-test",
        adapter=adapter,
        adapter_version="manual-1",
        first_observed_at=datetime(2026, 7, 19, tzinfo=timezone.utc),
        last_observed_at=datetime(2026, 7, 19, tzinfo=timezone.utc),
        lease_seconds=300,
        **locators,
    )


def test_only_zellij_navigation_actions_are_derived_as_structured_argv():
    zellij = navigation_action(_surface("zellij-current", native_zellij_session="shared-container"))
    assert zellij is not None
    assert zellij.argv == ("zellij", "attach", "shared-container")
    assert zellij.href is None

    iterm = navigation_action(
        _surface("iterm2-current", native_iterm2_session="w0t0p0:ABCD-1234"),
    )
    assert iterm is None
    assert navigation_action(_surface("generic")) is None

    calls: list[tuple[list[str], bool, int]] = []

    def runner(argv: list[str], *, check: bool, timeout: int):
        calls.append((argv, check, timeout))
        return subprocess.CompletedProcess(argv, 0)

    execute_navigation(zellij, runner=runner)
    assert calls == [(list(zellij.argv), False, NAVIGATION_TIMEOUT_SECONDS)]


def test_navigation_failures_are_bounded_and_do_not_expose_diagnostics():
    action = navigation_action(_surface("zellij-current", native_zellij_session="bounded"))
    assert action is not None

    def timed_out(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"], stderr=b"private path")

    def unavailable(*args, **kwargs):
        raise OSError("/private/tool is absent")

    def failed(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 19, stderr=b"private diagnostics")

    for runner, expected in (
        (timed_out, "Attach to Zellij session timed out"),
        (unavailable, "Attach to Zellij session is unavailable"),
        (failed, "Attach to Zellij session failed"),
    ):
        with pytest.raises(ValueError, match=expected) as error:
            execute_navigation(action, runner=runner)
        assert "private" not in str(error.value)
