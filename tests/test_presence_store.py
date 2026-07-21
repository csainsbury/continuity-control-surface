from __future__ import annotations

import json
import sqlite3
import stat
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier

import pytest
from pydantic import ValidationError

from control_surface.presence_models import (
    OUTWARD_PRESENCE_KEYS,
    PresenceSnapshot,
    new_operational_id,
)
from control_surface.presence_store import PresenceConflict, PresenceNotFound, PresenceStore

WORKSPACE_ID = "ws_00000000000000000000000041"
PROJECT_ID = "prj_00000000000000000000000041"
OTHER_PROJECT_ID = "prj_00000000000000000000000042"
HOST_ID = "host_terminal-test"
ACTOR_ID = "actor_terminal-test"


class Clock:
    def __init__(self) -> None:
        self.value = datetime(2026, 7, 18, 14, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.value

    def advance(self, seconds: int) -> None:
        self.value += timedelta(seconds=seconds)


def _session(number: int) -> str:
    return f"ses_{number:026d}"


def _register(
    store: PresenceStore,
    *,
    surface_id: str | None = None,
    session_id: str | None = None,
    label: str | None = None,
    adapter: str = "generic",
    harness: str | None = "codex",
    model: str | None = "gpt-5.6-sol",
    locator: str | None = None,
    lease_seconds: int = 60,
):
    return store.register(
        surface_incarnation_id=surface_id or new_operational_id("srf"),
        workspace_id=WORKSPACE_ID,
        project_id=PROJECT_ID,
        session_id=session_id or _session(41),
        host_id=HOST_ID,
        actor_id=ACTOR_ID,
        adapter=adapter,
        adapter_version="0.42.2" if adapter == "zellij-current" else "manual-1",
        harness=harness,
        model=model,
        local_label=label,
        lease_seconds=lease_seconds,
        native_zellij_session=locator,
    )


def test_complete_outward_presence_schema_has_exact_privacy_allowlist(tmp_path: Path):
    store = PresenceStore(tmp_path / "presence" / "presence.sqlite")
    surface, _ = _register(
        store,
        label="GPT A private local label",
        adapter="zellij-current",
        locator="shared-container",
    )
    snapshot = store.base_snapshot(surface)
    payload = snapshot.model_dump(mode="json")
    serialized = json.dumps(payload, sort_keys=True)

    assert set(payload) == OUTWARD_PRESENCE_KEYS
    for prohibited in (
        "local_label",
        "native_zellij_session",
        "native_iterm2_session",
        "command",
        "argv",
        "cwd",
        "environment",
        "username",
        "hostname",
        "address",
        "stdout",
        "stderr",
        "scrollback",
        "shell_history",
    ):
        assert prohibited not in serialized
    assert "GPT A private local label" not in serialized
    assert "shared-container" not in serialized

    with pytest.raises(ValidationError):
        PresenceSnapshot.model_validate({**payload, "cwd": "not-allowed"})


def test_iterm2_locator_is_owner_local_persistent_and_not_outward(tmp_path: Path):
    path = tmp_path / "presence" / "presence.sqlite"
    session_locator = "w1t2p3:ABCDEF01-2345-6789-ABCD-EF0123456789"
    store = PresenceStore(path)
    surface, _ = store.register(
        surface_incarnation_id=new_operational_id("srf"),
        workspace_id=WORKSPACE_ID,
        project_id=PROJECT_ID,
        session_id=_session(45),
        host_id=HOST_ID,
        actor_id=ACTOR_ID,
        adapter="iterm2-current",
        adapter_version="3.6.11",
        harness="codex",
        model="gpt-5.6-sol",
        local_label="GPT iTerm",
        lease_seconds=60,
        native_iterm2_session=session_locator,
    )
    restarted = PresenceStore(path)
    restored = restarted.get(surface.surface_incarnation_id)
    assert restored.native_iterm2_session == session_locator
    snapshot = restarted.base_snapshot(restored)
    assert snapshot.navigation_capability == "observe_only"
    assert snapshot.navigation_limitation == (
        "iTerm2 session identity is validated; exact visible reveal is unavailable — observe-only."
    )
    outward = json.dumps(restarted.base_snapshot(restored).model_dump(mode="json"))
    assert session_locator not in outward
    assert "native_iterm2_session" not in outward


def test_presence_database_schema_has_only_bounded_operational_columns(tmp_path: Path):
    path = tmp_path / "presence" / "presence.sqlite"
    PresenceStore(path)
    with sqlite3.connect(path) as db:
        schema = {
            table: [row[1] for row in db.execute(f"PRAGMA table_info({table})").fetchall()]
            for table in (
                "host_identity",
                "work_session_bindings",
                "terminal_surfaces",
                "zellij_locators_local",
                "iterm2_locators_local",
            )
        }
    assert schema == {
        "host_identity": [
            "singleton",
            "enrolled_host_id",
            "host_incarnation_id",
            "host_alias",
            "created_at",
        ],
        "work_session_bindings": [
            "session_id",
            "workspace_id",
            "project_id",
            "created_at",
            "objective",
        ],
        "terminal_surfaces": [
            "surface_incarnation_id",
            "enrolled_host_id",
            "host_incarnation_id",
            "workspace_id",
            "project_id",
            "session_id",
            "host_id",
            "actor_id",
            "adapter",
            "adapter_version",
            "harness",
            "model",
            "local_label",
            "first_observed_at",
            "last_observed_at",
            "lease_seconds",
            "reported_mode",
            "reported_by",
            "report_source",
            "reported_at",
            "closed_at",
        ],
        "zellij_locators_local": ["surface_incarnation_id", "native_session_name"],
        "iterm2_locators_local": ["surface_incarnation_id", "native_session_id"],
    }
    prohibited = {
        "command",
        "argv",
        "cwd",
        "environment",
        "username",
        "hostname",
        "address",
        "stdin",
        "stdout",
        "stderr",
        "scrollback",
        "history",
        "prompt",
        "title",
        "diagnostic",
        "error",
    }
    assert prohibited.isdisjoint({column for columns in schema.values() for column in columns})


def test_existing_presence_database_migrates_owner_local_objective_forward(tmp_path: Path):
    parent = tmp_path / "presence"
    parent.mkdir(mode=0o700)
    parent.chmod(0o700)
    (parent / ".control-surface-presence").write_text(
        "Control Surface local presence directory\n", encoding="ascii"
    )
    path = parent / "presence.sqlite"
    with sqlite3.connect(path) as db:
        db.execute(
            """CREATE TABLE work_session_bindings (
            session_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL,
            project_id TEXT NOT NULL, created_at TEXT NOT NULL)"""
        )
    store = PresenceStore(path)
    binding = store.ensure_work_session(
        WORKSPACE_ID,
        PROJECT_ID,
        _session(49),
        objective="Review the bounded route decision",
    )
    assert binding.objective == "Review the bounded route decision"
    with sqlite3.connect(path) as db:
        assert "objective" in {
            row[1] for row in db.execute("PRAGMA table_info(work_session_bindings)")
        }


def test_session_objective_is_bounded_local_and_rejects_controls(tmp_path: Path):
    store = PresenceStore(tmp_path / "presence" / "presence.sqlite")
    binding = store.ensure_work_session(
        WORKSPACE_ID, PROJECT_ID, _session(48), objective="Prepare a safe comparator"
    )
    assert binding.objective == "Prepare a safe comparator"
    with pytest.raises(ValidationError, match="control characters"):
        store.ensure_work_session(
            WORKSPACE_ID, PROJECT_ID, _session(47), objective="unsafe\nobjective"
        )
    with pytest.raises(ValidationError, match="at most 240"):
        store.ensure_work_session(WORKSPACE_ID, PROJECT_ID, _session(46), objective="x" * 241)
    surface, _ = _register(store, session_id=_session(48), label="Local only")
    outward = json.dumps(store.base_snapshot(surface).model_dump(mode="json"))
    assert "Prepare a safe comparator" not in outward
    assert "objective" not in outward


@pytest.mark.parametrize("hostile", ("line\nfeed", "carriage\rreturn", "tab\tstop", "esc\x1b[31m"))
@pytest.mark.parametrize("field", ("label", "harness", "model"))
def test_operational_display_fields_reject_ascii_controls(
    tmp_path: Path,
    field: str,
    hostile: str,
):
    store = PresenceStore(tmp_path / field / "presence.sqlite")
    values = {"label": "Claude A", "harness": "claude", "model": "opus-4.1"}
    values[field] = hostile
    with pytest.raises(ValidationError, match="control characters"):
        _register(store, **values)


def test_operational_display_fields_accept_bounded_human_punctuation(tmp_path: Path):
    store = PresenceStore(tmp_path / "presence" / "presence.sqlite")
    surface, _ = _register(
        store,
        label="Claude A: route review (safe)",
        harness="claude-code",
        model="opus-4.1 / asserted",
    )
    assert surface.local_label == "Claude A: route review (safe)"


def test_restart_preserves_observation_and_registration_is_idempotent(tmp_path: Path):
    clock = Clock()
    path = tmp_path / "presence" / "presence.sqlite"
    first = PresenceStore(path, now=clock)
    surface_id = new_operational_id("srf")
    surface, created = _register(first, surface_id=surface_id)
    assert created is True
    observed_at = surface.last_observed_at

    clock.advance(20)
    restarted = PresenceStore(path, now=clock)
    replay, created = _register(restarted, surface_id=surface_id)
    assert created is False
    assert replay.first_observed_at == observed_at
    assert replay.last_observed_at == observed_at

    heartbeat = restarted.heartbeat(surface_id)
    assert heartbeat.first_observed_at == observed_at
    assert heartbeat.last_observed_at == clock.value


def test_expiry_close_gc_and_permissions(tmp_path: Path):
    clock = Clock()
    parent = tmp_path / "presence"
    path = parent / "presence.sqlite"
    store = PresenceStore(path, now=clock)
    stale, _ = _register(store, session_id=_session(41), lease_seconds=5)
    closed, _ = _register(store, session_id=_session(42), lease_seconds=60)
    assert store.observation_state(stale) == "observed"

    clock.advance(6)
    assert store.observation_state(store.get(stale.surface_incarnation_id)) == "stale"
    closed = store.close(closed.surface_incarnation_id)
    assert store.observation_state(closed) == "explicitly_closed"
    assert store.close(closed.surface_incarnation_id).closed_at == closed.closed_at
    with pytest.raises(PresenceConflict, match="cannot be observed again"):
        store.heartbeat(closed.surface_incarnation_id)

    assert stat.S_IMODE(parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{path}{suffix}")
        if sidecar.exists():
            assert stat.S_IMODE(sidecar.stat().st_mode) == 0o600

    clock.advance(100)
    assert store.garbage_collect(retention_seconds=30) == 2
    assert store.list() == []


@pytest.mark.parametrize(
    ("directory_name", "mode"),
    (("repository", 0o755), ("home", 0o700), ("temporary", 0o1777)),
)
def test_store_rejects_preexisting_nondedicated_parents_without_chmod(
    tmp_path: Path,
    directory_name: str,
    mode: int,
):
    parent = tmp_path / directory_name
    parent.mkdir()
    parent.chmod(mode)
    (parent / "keep.txt").write_text("untouched", encoding="ascii")
    before = stat.S_IMODE(parent.stat().st_mode)

    with pytest.raises(ValueError, match="dedicated empty owner-only directory"):
        PresenceStore(parent / "presence.sqlite")

    assert stat.S_IMODE(parent.stat().st_mode) == before
    assert (parent / "keep.txt").read_text(encoding="ascii") == "untouched"
    assert not (parent / "presence.sqlite").exists()


def test_store_creates_only_dedicated_child_and_preserves_repository_permissions(tmp_path: Path):
    repository = tmp_path / "repository"
    repository.mkdir(mode=0o755)
    repository.chmod(0o755)
    store = PresenceStore(repository / ".control-surface" / "presence.sqlite")

    assert stat.S_IMODE(repository.stat().st_mode) == 0o755
    assert stat.S_IMODE(store.path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE((store.path.parent / ".control-surface-presence").stat().st_mode) == 0o600


@pytest.mark.parametrize("transition", ("heartbeat", "mode"))
def test_close_interleaving_never_allows_a_post_close_transition(
    tmp_path: Path,
    transition: str,
):
    path = tmp_path / transition / "presence.sqlite"
    setup = PresenceStore(path)
    surface, _ = _register(setup, session_id=_session(70 if transition == "heartbeat" else 71))
    barrier = Barrier(2)

    def close_surface() -> str:
        store = PresenceStore(path)
        barrier.wait()
        store.close(surface.surface_incarnation_id)
        return "closed"

    def update_surface() -> str:
        store = PresenceStore(path)
        barrier.wait()
        try:
            if transition == "heartbeat":
                store.heartbeat(surface.surface_incarnation_id)
            else:
                store.set_mode(
                    surface.surface_incarnation_id,
                    "working",
                    reported_by="agent-test",
                    report_source="adapter",
                )
        except PresenceConflict:
            return "rejected"
        return "updated-before-close"

    with ThreadPoolExecutor(max_workers=2) as executor:
        close_future = executor.submit(close_surface)
        update_future = executor.submit(update_surface)
        results = {close_future.result(), update_future.result()}

    assert "closed" in results
    final = PresenceStore(path).get(surface.surface_incarnation_id)
    assert final.closed_at is not None
    with pytest.raises(PresenceConflict):
        PresenceStore(path).heartbeat(surface.surface_incarnation_id)
    with pytest.raises(PresenceConflict):
        PresenceStore(path).set_mode(
            surface.surface_incarnation_id,
            "working",
            reported_by="agent-test",
            report_source="adapter",
        )


def test_conditional_transitions_reject_missing_surface(tmp_path: Path):
    store = PresenceStore(tmp_path / "presence" / "presence.sqlite")
    missing = new_operational_id("srf")
    with pytest.raises(PresenceNotFound):
        store.heartbeat(missing)
    with pytest.raises(PresenceNotFound):
        store.set_mode(
            missing,
            "working",
            reported_by="agent-test",
            report_source="adapter",
        )
    with pytest.raises(PresenceNotFound):
        store.close(missing)


def test_session_ownership_is_immutable_but_many_surfaces_can_share_project(tmp_path: Path):
    store = PresenceStore(tmp_path / "presence" / "presence.sqlite")
    session_id = _session(41)
    _register(store, session_id=session_id)
    with pytest.raises(PresenceConflict, match="another workspace/project"):
        store.ensure_work_session(WORKSPACE_ID, OTHER_PROJECT_ID, session_id)

    second, _ = _register(store, session_id=_session(42), label="Second effort")
    assert second.project_id == PROJECT_ID
    assert len(store.list()) == 2


def test_four_parallel_surfaces_remain_distinct_and_independently_stateful(tmp_path: Path):
    clock = Clock()
    store = PresenceStore(tmp_path / "presence" / "presence.sqlite", now=clock)
    specifications = (
        ("Claude A", "claude", "opus-4.1", "generic", None),
        ("Claude B", "claude", "sonnet-4.1", "generic", None),
        ("GPT A", "codex", "gpt-5.6-sol", "zellij-current", "shared-work"),
        ("GPT B", "codex", "gpt-5.6-sol", "zellij-current", "shared-work"),
    )
    surfaces = []
    for index, (label, harness, model, adapter, locator) in enumerate(specifications, 51):
        surface, created = _register(
            store,
            session_id=_session(index),
            label=label,
            adapter=adapter,
            harness=harness,
            model=model,
            locator=locator,
        )
        assert created is True
        surfaces.append(surface)

    store.set_mode(
        surfaces[0].surface_incarnation_id,
        "waiting_human",
        reported_by="user",
        report_source="user",
    )
    clock.advance(2)
    store.heartbeat(surfaces[3].surface_incarnation_id)

    recorded = store.list()
    assert len(recorded) == 4
    assert len({surface.surface_incarnation_id for surface in recorded}) == 4
    assert len({surface.session_id for surface in recorded}) == 4
    assert {surface.project_id for surface in recorded} == {PROJECT_ID}
    assert {surface.local_label for surface in recorded} == {
        "Claude A",
        "Claude B",
        "GPT A",
        "GPT B",
    }
    shared = [surface for surface in recorded if surface.native_zellij_session == "shared-work"]
    assert len(shared) == 2
    assert len({surface.surface_incarnation_id for surface in shared}) == 2
    assert store.get(surfaces[0].surface_incarnation_id).reported_mode == "waiting_human"
    assert store.get(surfaces[1].surface_incarnation_id).reported_mode == "unknown"
    assert store.get(surfaces[3].surface_incarnation_id).last_observed_at == clock.value


def test_incompatible_surface_reuse_conflicts_but_locator_reuse_does_not_deduplicate(
    tmp_path: Path,
):
    store = PresenceStore(tmp_path / "presence" / "presence.sqlite")
    surface_id = new_operational_id("srf")
    first, _ = _register(
        store,
        surface_id=surface_id,
        session_id=_session(61),
        adapter="zellij-current",
        locator="container-a",
    )
    with pytest.raises(PresenceConflict, match="different attributes"):
        _register(
            store,
            surface_id=surface_id,
            session_id=_session(61),
            adapter="zellij-current",
            locator="container-b",
        )

    second, _ = _register(
        store,
        session_id=_session(62),
        adapter="zellij-current",
        locator="container-a",
    )
    assert first.surface_incarnation_id != second.surface_incarnation_id
    assert len(store.list()) == 2
