from __future__ import annotations

import subprocess
from collections.abc import Callable
from dataclasses import dataclass

from .presence_models import SurfaceRegistration
from .zellij_adapter import render_zellij_navigation_argv

NAVIGATION_TIMEOUT_SECONDS = 8


@dataclass(frozen=True)
class NavigationAction:
    adapter: str
    argv: tuple[str, ...]
    label: str
    limitation: str
    href: str | None = None

    @property
    def command_preview(self) -> str:
        import shlex

        return shlex.join(self.argv)


def navigation_action(
    surface: SurfaceRegistration,
) -> NavigationAction | None:
    if surface.adapter == "zellij-current" and surface.native_zellij_session:
        return NavigationAction(
            adapter=surface.adapter,
            argv=tuple(render_zellij_navigation_argv(surface.native_zellij_session)),
            label="Attach to Zellij session",
            limitation=(
                "Session-level navigation; may enter the Zellij container rather than the exact pane."
            ),
        )
    return None


def execute_navigation(
    action: NavigationAction,
    *,
    runner: Callable[..., subprocess.CompletedProcess[object]] = subprocess.run,
) -> None:
    try:
        completed = runner(
            list(action.argv),
            check=False,
            timeout=NAVIGATION_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        raise ValueError(f"{action.label} timed out") from None
    except subprocess.SubprocessError:
        raise ValueError(f"{action.label} failed") from None
    except OSError:
        raise ValueError(f"{action.label} is unavailable") from None
    if completed.returncode != 0:
        raise ValueError(f"{action.label} failed")
