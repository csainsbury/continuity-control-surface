from __future__ import annotations

import os
import sqlite3
import stat
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .presence_models import (
    HostIdentity,
    PresenceSnapshot,
    ReportedMode,
    ReportSource,
    SurfaceRegistration,
    WorkSessionBinding,
    new_operational_id,
)


class PresenceConflict(ValueError):
    pass


class PresenceNotFound(ValueError):
    pass


PRESENCE_DIRECTORY_MARKER = ".control-surface-presence"
_MARKER_CONTENT = "Control Surface local presence directory\n"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class PresenceStore:
    def __init__(
        self,
        path: str | Path,
        *,
        now: Callable[[], datetime] = _utc_now,
        host_alias: str = "local-enrolled-host",
    ) -> None:
        self.path = Path(path)
        self._now = now
        self._prepare_directory()
        with self._connect() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS host_identity (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    enrolled_host_id TEXT NOT NULL,
                    host_incarnation_id TEXT NOT NULL,
                    host_alias TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS work_session_bindings (
                    session_id TEXT PRIMARY KEY,
                    workspace_id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    objective TEXT
                );
                CREATE TABLE IF NOT EXISTS terminal_surfaces (
                    surface_incarnation_id TEXT PRIMARY KEY,
                    enrolled_host_id TEXT NOT NULL,
                    host_incarnation_id TEXT NOT NULL,
                    workspace_id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    host_id TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    adapter TEXT NOT NULL,
                    adapter_version TEXT NOT NULL,
                    harness TEXT,
                    model TEXT,
                    local_label TEXT,
                    first_observed_at TEXT NOT NULL,
                    last_observed_at TEXT NOT NULL,
                    lease_seconds INTEGER NOT NULL,
                    reported_mode TEXT NOT NULL,
                    reported_by TEXT,
                    report_source TEXT,
                    reported_at TEXT,
                    closed_at TEXT,
                    FOREIGN KEY (session_id) REFERENCES work_session_bindings(session_id)
                );
                CREATE TABLE IF NOT EXISTS zellij_locators_local (
                    surface_incarnation_id TEXT PRIMARY KEY,
                    native_session_name TEXT NOT NULL,
                    FOREIGN KEY (surface_incarnation_id)
                        REFERENCES terminal_surfaces(surface_incarnation_id)
                        ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS iterm2_locators_local (
                    surface_incarnation_id TEXT PRIMARY KEY,
                    native_session_id TEXT NOT NULL,
                    FOREIGN KEY (surface_incarnation_id)
                        REFERENCES terminal_surfaces(surface_incarnation_id)
                        ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS terminal_surfaces_project
                    ON terminal_surfaces(workspace_id, project_id, session_id);
                """
            )
            binding_columns = {
                row["name"]
                for row in db.execute("PRAGMA table_info(work_session_bindings)").fetchall()
            }
            if "objective" not in binding_columns:
                db.execute("ALTER TABLE work_session_bindings ADD COLUMN objective TEXT")
            row = db.execute("SELECT * FROM host_identity WHERE singleton = 1").fetchone()
            if row is None:
                identity = HostIdentity(
                    enrolled_host_id=new_operational_id("enr"),
                    host_incarnation_id=new_operational_id("hinc"),
                    host_alias=host_alias,
                    created_at=self._now(),
                )
                db.execute(
                    """
                    INSERT INTO host_identity
                        (singleton, enrolled_host_id, host_incarnation_id, host_alias, created_at)
                    VALUES (1, ?, ?, ?, ?)
                    """,
                    (
                        identity.enrolled_host_id,
                        identity.host_incarnation_id,
                        identity.host_alias,
                        identity.created_at.isoformat(),
                    ),
                )
        self._secure_files()

    def _prepare_directory(self) -> None:
        parent = self.path.parent
        marker = parent / PRESENCE_DIRECTORY_MARKER
        if self.path.name in {"", ".", ".."}:
            raise ValueError("presence database path must name a file")
        if self.path.is_symlink():
            raise ValueError("presence database cannot be a symbolic link")
        if parent.exists():
            if parent.is_symlink() or not parent.is_dir():
                raise ValueError("presence database parent must be a real directory")
            mode = stat.S_IMODE(parent.stat().st_mode)
            if marker.exists():
                if marker.is_symlink() or not marker.is_file():
                    raise ValueError("presence directory marker is unsafe")
                if marker.read_text(encoding="ascii") != _MARKER_CONTENT:
                    raise ValueError("presence directory marker is invalid")
                if mode != 0o700:
                    raise ValueError("presence directory must retain owner-only permissions")
                return
            legacy_files = {
                self.path.name,
                f"{self.path.name}-wal",
                f"{self.path.name}-shm",
            }
            existing = {candidate.name for candidate in parent.iterdir()}
            if mode != 0o700 or not existing.issubset(legacy_files):
                raise ValueError(
                    "presence database requires a dedicated empty owner-only directory"
                )
        else:
            grandparent = parent.parent
            if grandparent.is_symlink() or not grandparent.is_dir():
                raise ValueError("presence database parent must be inside an existing directory")
            parent.mkdir(mode=0o700)
            os.chmod(parent, 0o700)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            descriptor = os.open(marker, flags, 0o600)
        except FileExistsError:
            if (
                marker.is_symlink()
                or not marker.is_file()
                or marker.read_text(encoding="ascii") != _MARKER_CONTENT
            ):
                raise ValueError("presence directory marker is unsafe") from None
        else:
            with os.fdopen(descriptor, "w", encoding="ascii") as stream:
                stream.write(_MARKER_CONTENT)
            os.chmod(marker, 0o600)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(str(self.path), timeout=5.0)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA journal_mode = WAL")
        return db

    def _secure_files(self) -> None:
        for candidate in (
            self.path,
            Path(f"{self.path}-wal"),
            Path(f"{self.path}-shm"),
            self.path.parent / PRESENCE_DIRECTORY_MARKER,
        ):
            if candidate.exists():
                os.chmod(candidate, 0o600)

    def identity(self) -> HostIdentity:
        with self._connect() as db:
            row = db.execute("SELECT * FROM host_identity WHERE singleton = 1").fetchone()
        self._secure_files()
        assert row is not None
        return HostIdentity(
            enrolled_host_id=row["enrolled_host_id"],
            host_incarnation_id=row["host_incarnation_id"],
            host_alias=row["host_alias"],
            created_at=datetime.fromisoformat(row["created_at"]),
        )

    def ensure_work_session(
        self,
        workspace_id: str,
        project_id: str,
        session_id: str,
        objective: str | None = None,
    ) -> WorkSessionBinding:
        candidate = WorkSessionBinding(
            workspace_id=workspace_id,
            project_id=project_id,
            session_id=session_id,
            created_at=self._now(),
            objective=objective,
        )
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM work_session_bindings WHERE session_id = ?", (session_id,)
            ).fetchone()
            if row is None:
                db.execute(
                    """
                    INSERT INTO work_session_bindings
                        (session_id, workspace_id, project_id, created_at, objective)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        candidate.session_id,
                        candidate.workspace_id,
                        candidate.project_id,
                        candidate.created_at.isoformat(),
                        candidate.objective,
                    ),
                )
                result = candidate
            else:
                result = WorkSessionBinding(
                    workspace_id=row["workspace_id"],
                    project_id=row["project_id"],
                    session_id=row["session_id"],
                    created_at=datetime.fromisoformat(row["created_at"]),
                    objective=row["objective"],
                )
                if (result.workspace_id, result.project_id) != (workspace_id, project_id):
                    raise PresenceConflict(
                        "session identifier already belongs to another workspace/project"
                    )
                if objective is not None and result.objective != candidate.objective:
                    db.execute(
                        "UPDATE work_session_bindings SET objective = ? WHERE session_id = ?",
                        (candidate.objective, session_id),
                    )
                    result = result.model_copy(update={"objective": candidate.objective})
        self._secure_files()
        return result

    def work_session(self, session_id: str) -> WorkSessionBinding:
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM work_session_bindings WHERE session_id = ?", (session_id,)
            ).fetchone()
        self._secure_files()
        if row is None:
            raise PresenceNotFound("project work session not found")
        return WorkSessionBinding(
            workspace_id=row["workspace_id"],
            project_id=row["project_id"],
            session_id=row["session_id"],
            created_at=datetime.fromisoformat(row["created_at"]),
            objective=row["objective"],
        )

    def register(
        self,
        *,
        surface_incarnation_id: str,
        workspace_id: str,
        project_id: str,
        session_id: str,
        host_id: str,
        actor_id: str,
        adapter: str,
        adapter_version: str,
        harness: str | None,
        model: str | None,
        local_label: str | None,
        lease_seconds: int,
        native_zellij_session: str | None = None,
        native_iterm2_session: str | None = None,
    ) -> tuple[SurfaceRegistration, bool]:
        identity = self.identity()
        self.ensure_work_session(workspace_id, project_id, session_id)
        observed_at = self._now()
        candidate = SurfaceRegistration(
            surface_incarnation_id=surface_incarnation_id,
            enrolled_host_id=identity.enrolled_host_id,
            host_incarnation_id=identity.host_incarnation_id,
            workspace_id=workspace_id,
            project_id=project_id,
            session_id=session_id,
            host_id=host_id,
            actor_id=actor_id,
            adapter=adapter,
            adapter_version=adapter_version,
            harness=harness,
            model=model,
            local_label=local_label,
            first_observed_at=observed_at,
            last_observed_at=observed_at,
            lease_seconds=lease_seconds,
            native_zellij_session=native_zellij_session,
            native_iterm2_session=native_iterm2_session,
        )
        with self._connect() as db:
            existing = self._get_with_db(db, surface_incarnation_id)
            if existing is not None:
                immutable = (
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
                    "lease_seconds",
                    "native_zellij_session",
                    "native_iterm2_session",
                )
                if any(getattr(existing, key) != getattr(candidate, key) for key in immutable):
                    raise PresenceConflict(
                        "surface incarnation is already registered with different attributes"
                    )
                return existing, False
            db.execute(
                """
                INSERT INTO terminal_surfaces (
                    surface_incarnation_id, enrolled_host_id, host_incarnation_id,
                    workspace_id, project_id, session_id, host_id, actor_id,
                    adapter, adapter_version, harness, model, local_label,
                    first_observed_at, last_observed_at, lease_seconds,
                    reported_mode, reported_by, report_source, reported_at, closed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    candidate.surface_incarnation_id,
                    candidate.enrolled_host_id,
                    candidate.host_incarnation_id,
                    candidate.workspace_id,
                    candidate.project_id,
                    candidate.session_id,
                    candidate.host_id,
                    candidate.actor_id,
                    candidate.adapter,
                    candidate.adapter_version,
                    candidate.harness,
                    candidate.model,
                    candidate.local_label,
                    candidate.first_observed_at.isoformat(),
                    candidate.last_observed_at.isoformat(),
                    candidate.lease_seconds,
                    candidate.reported_mode,
                    None,
                    None,
                    None,
                    None,
                ),
            )
            if candidate.native_zellij_session is not None:
                db.execute(
                    """
                    INSERT INTO zellij_locators_local
                        (surface_incarnation_id, native_session_name)
                    VALUES (?, ?)
                    """,
                    (candidate.surface_incarnation_id, candidate.native_zellij_session),
                )
            if candidate.native_iterm2_session is not None:
                db.execute(
                    """
                    INSERT INTO iterm2_locators_local
                        (surface_incarnation_id, native_session_id)
                    VALUES (?, ?)
                    """,
                    (candidate.surface_incarnation_id, candidate.native_iterm2_session),
                )
        self._secure_files()
        return candidate, True

    def _get_with_db(
        self, db: sqlite3.Connection, surface_incarnation_id: str
    ) -> SurfaceRegistration | None:
        row = db.execute(
            """
            SELECT surface.*, zellij.native_session_name, iterm.native_session_id
            FROM terminal_surfaces AS surface
            LEFT JOIN zellij_locators_local AS zellij USING (surface_incarnation_id)
            LEFT JOIN iterm2_locators_local AS iterm USING (surface_incarnation_id)
            WHERE surface.surface_incarnation_id = ?
            """,
            (surface_incarnation_id,),
        ).fetchone()
        return self._registration(row) if row is not None else None

    @staticmethod
    def _registration(row: sqlite3.Row) -> SurfaceRegistration:
        return SurfaceRegistration(
            surface_incarnation_id=row["surface_incarnation_id"],
            enrolled_host_id=row["enrolled_host_id"],
            host_incarnation_id=row["host_incarnation_id"],
            workspace_id=row["workspace_id"],
            project_id=row["project_id"],
            session_id=row["session_id"],
            host_id=row["host_id"],
            actor_id=row["actor_id"],
            adapter=row["adapter"],
            adapter_version=row["adapter_version"],
            harness=row["harness"],
            model=row["model"],
            local_label=row["local_label"],
            first_observed_at=datetime.fromisoformat(row["first_observed_at"]),
            last_observed_at=datetime.fromisoformat(row["last_observed_at"]),
            lease_seconds=row["lease_seconds"],
            reported_mode=row["reported_mode"],
            reported_by=row["reported_by"],
            report_source=row["report_source"],
            reported_at=(
                datetime.fromisoformat(row["reported_at"]) if row["reported_at"] else None
            ),
            closed_at=datetime.fromisoformat(row["closed_at"]) if row["closed_at"] else None,
            native_zellij_session=row["native_session_name"],
            native_iterm2_session=row["native_session_id"],
        )

    def get(self, surface_incarnation_id: str) -> SurfaceRegistration:
        with self._connect() as db:
            result = self._get_with_db(db, surface_incarnation_id)
        self._secure_files()
        if result is None:
            raise PresenceNotFound("terminal surface not found")
        return result

    def list(self) -> list[SurfaceRegistration]:
        with self._connect() as db:
            rows = db.execute(
                """
                SELECT surface.*, zellij.native_session_name, iterm.native_session_id
                FROM terminal_surfaces AS surface
                LEFT JOIN zellij_locators_local AS zellij USING (surface_incarnation_id)
                LEFT JOIN iterm2_locators_local AS iterm USING (surface_incarnation_id)
                ORDER BY surface.project_id,
                         COALESCE(surface.local_label, ''),
                         surface.surface_incarnation_id
                """
            ).fetchall()
        self._secure_files()
        return [self._registration(row) for row in rows]

    def heartbeat(self, surface_incarnation_id: str) -> SurfaceRegistration:
        with self._connect() as db:
            updated = db.execute(
                """
                UPDATE terminal_surfaces
                SET last_observed_at = ?
                WHERE surface_incarnation_id = ? AND closed_at IS NULL
                """,
                (self._now().isoformat(), surface_incarnation_id),
            )
            if updated.rowcount != 1:
                row = db.execute(
                    "SELECT closed_at FROM terminal_surfaces WHERE surface_incarnation_id = ?",
                    (surface_incarnation_id,),
                ).fetchone()
                if row is None:
                    raise PresenceNotFound("terminal surface not found")
                raise PresenceConflict("explicitly closed surface cannot be observed again")
        self._secure_files()
        return self.get(surface_incarnation_id)

    def set_mode(
        self,
        surface_incarnation_id: str,
        mode: ReportedMode,
        *,
        reported_by: str,
        report_source: ReportSource,
    ) -> SurfaceRegistration:
        with self._connect() as db:
            updated = db.execute(
                """
                UPDATE terminal_surfaces
                SET reported_mode = ?, reported_by = ?, report_source = ?, reported_at = ?
                WHERE surface_incarnation_id = ? AND closed_at IS NULL
                """,
                (
                    mode,
                    reported_by,
                    report_source,
                    self._now().isoformat(),
                    surface_incarnation_id,
                ),
            )
            if updated.rowcount != 1:
                row = db.execute(
                    "SELECT closed_at FROM terminal_surfaces WHERE surface_incarnation_id = ?",
                    (surface_incarnation_id,),
                ).fetchone()
                if row is None:
                    raise PresenceNotFound("terminal surface not found")
                raise PresenceConflict("cannot report mode for an explicitly closed surface")
        self._secure_files()
        return self.get(surface_incarnation_id)

    def close(self, surface_incarnation_id: str) -> SurfaceRegistration:
        with self._connect() as db:
            updated = db.execute(
                """
                UPDATE terminal_surfaces
                SET closed_at = ?
                WHERE surface_incarnation_id = ? AND closed_at IS NULL
                """,
                (self._now().isoformat(), surface_incarnation_id),
            )
            if updated.rowcount != 1:
                row = db.execute(
                    "SELECT closed_at FROM terminal_surfaces WHERE surface_incarnation_id = ?",
                    (surface_incarnation_id,),
                ).fetchone()
                if row is None:
                    raise PresenceNotFound("terminal surface not found")
        self._secure_files()
        return self.get(surface_incarnation_id)

    def observation_state(self, surface: SurfaceRegistration) -> str:
        if surface.closed_at is not None:
            return "explicitly_closed"
        if self._now() - surface.last_observed_at > timedelta(seconds=surface.lease_seconds):
            return "stale"
        return "observed"

    def base_snapshot(
        self,
        surface: SurfaceRegistration,
        *,
        continuity_state: str = "handoff_unknown",
        continuity_reason: str = "Available-ledger continuity has not been joined.",
    ) -> PresenceSnapshot:
        identity = self.identity()
        navigation_capability = (
            "navigable" if surface.adapter == "zellij-current" else "observe_only"
        )
        if surface.adapter == "zellij-current":
            navigation_limitation = "Session-level navigation; may enter the Zellij container rather than the exact pane."
        elif surface.adapter == "iterm2-current":
            navigation_limitation = (
                "iTerm2 session identity is validated; exact visible reveal is unavailable "
                "— observe-only."
            )
        else:
            navigation_limitation = (
                "This plain shell is observable but has no generic navigation mechanism."
            )
        return PresenceSnapshot(
            surface_incarnation_id=surface.surface_incarnation_id,
            enrolled_host_id=surface.enrolled_host_id,
            host_incarnation_id=surface.host_incarnation_id,
            host_alias=identity.host_alias,
            workspace_id=surface.workspace_id,
            project_id=surface.project_id,
            session_id=surface.session_id,
            host_id=surface.host_id,
            actor_id=surface.actor_id,
            adapter=surface.adapter,
            adapter_version=surface.adapter_version,
            harness=surface.harness,
            model=surface.model,
            host_reachability="local",
            host_trust="local",
            observation_state=self.observation_state(surface),
            observed_at=surface.last_observed_at,
            reported_mode=surface.reported_mode,
            reported_by=surface.reported_by,
            report_source=surface.report_source,
            reported_at=surface.reported_at,
            continuity_state=continuity_state,
            continuity_reason=continuity_reason,
            navigation_capability=navigation_capability,
            navigation_limitation=navigation_limitation,
        )

    def zellij_locator(self, surface_incarnation_id: str) -> str | None:
        surface = self.get(surface_incarnation_id)
        return surface.native_zellij_session

    def iterm2_locator(self, surface_incarnation_id: str) -> str | None:
        surface = self.get(surface_incarnation_id)
        return surface.native_iterm2_session

    def garbage_collect(self, *, retention_seconds: int) -> int:
        if retention_seconds < 1:
            raise ValueError("retention_seconds must be positive")
        cutoff = self._now() - timedelta(seconds=retention_seconds)
        with self._connect() as db:
            rows = db.execute(
                """
                SELECT surface_incarnation_id
                FROM terminal_surfaces
                WHERE (closed_at IS NOT NULL AND closed_at < ?)
                   OR (closed_at IS NULL AND last_observed_at < ?)
                """,
                (cutoff.isoformat(), cutoff.isoformat()),
            ).fetchall()
            ids = [row["surface_incarnation_id"] for row in rows]
            db.executemany(
                "DELETE FROM terminal_surfaces WHERE surface_incarnation_id = ?",
                [(surface_id,) for surface_id in ids],
            )
            db.execute(
                """
                DELETE FROM work_session_bindings
                WHERE session_id NOT IN (SELECT session_id FROM terminal_surfaces)
                """
            )
        self._secure_files()
        return len(ids)
