from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import datetime, timezone

from .presence_models import PresenceSnapshot
from .presence_store import PresenceConflict, PresenceNotFound, PresenceStore
from .remote_models import CachedRemoteSurface, RemoteHostConfig, RemoteSurfaceBinding


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class RemoteRegistry:
    def __init__(
        self,
        presence_store: PresenceStore,
        *,
        now: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.presence_store = presence_store
        self.path = presence_store.path
        self._now = now
        with self._connect() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS remote_hosts_local (
                    remote_alias TEXT PRIMARY KEY,
                    ssh_target TEXT NOT NULL,
                    remote_presence_db TEXT NOT NULL,
                    surface_command TEXT NOT NULL,
                    enrolled_host_id TEXT,
                    last_host_incarnation_id TEXT,
                    created_at TEXT NOT NULL,
                    last_pull_at TEXT
                );
                CREATE TABLE IF NOT EXISTS remote_surface_cache_local (
                    remote_alias TEXT NOT NULL,
                    surface_incarnation_id TEXT NOT NULL,
                    snapshot_json TEXT NOT NULL,
                    pulled_at TEXT NOT NULL,
                    PRIMARY KEY (remote_alias, surface_incarnation_id),
                    FOREIGN KEY (remote_alias) REFERENCES remote_hosts_local(remote_alias)
                        ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS remote_surface_bindings_local (
                    remote_alias TEXT NOT NULL,
                    surface_incarnation_id TEXT NOT NULL,
                    local_iterm_session_id TEXT NOT NULL,
                    local_label TEXT,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (remote_alias, surface_incarnation_id),
                    FOREIGN KEY (remote_alias) REFERENCES remote_hosts_local(remote_alias)
                        ON DELETE CASCADE
                );
                """
            )
        self.presence_store._secure_files()

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(str(self.path), timeout=5.0)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA journal_mode = WAL")
        return db

    @staticmethod
    def _host(row: sqlite3.Row) -> RemoteHostConfig:
        return RemoteHostConfig(
            remote_alias=row["remote_alias"],
            ssh_target=row["ssh_target"],
            remote_presence_db=row["remote_presence_db"],
            surface_command=row["surface_command"],
            enrolled_host_id=row["enrolled_host_id"],
            last_host_incarnation_id=row["last_host_incarnation_id"],
            created_at=datetime.fromisoformat(row["created_at"]),
            last_pull_at=(
                datetime.fromisoformat(row["last_pull_at"]) if row["last_pull_at"] else None
            ),
        )

    def enroll(
        self,
        *,
        remote_alias: str,
        ssh_target: str,
        remote_presence_db: str,
        surface_command: str = "surface",
    ) -> tuple[RemoteHostConfig, bool]:
        candidate = RemoteHostConfig(
            remote_alias=remote_alias,
            ssh_target=ssh_target,
            remote_presence_db=remote_presence_db,
            surface_command=surface_command,
            created_at=self._now(),
        )
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM remote_hosts_local WHERE remote_alias = ?",
                (candidate.remote_alias,),
            ).fetchone()
            if row is not None:
                existing = self._host(row)
                attributes = ("ssh_target", "remote_presence_db", "surface_command")
                if any(getattr(existing, key) != getattr(candidate, key) for key in attributes):
                    raise PresenceConflict(
                        "remote host alias is already enrolled with different attributes"
                    )
                return existing, False
            db.execute(
                """
                INSERT INTO remote_hosts_local
                    (remote_alias, ssh_target, remote_presence_db, surface_command,
                     enrolled_host_id, last_host_incarnation_id, created_at, last_pull_at)
                VALUES (?, ?, ?, ?, NULL, NULL, ?, NULL)
                """,
                (
                    candidate.remote_alias,
                    candidate.ssh_target,
                    candidate.remote_presence_db,
                    candidate.surface_command,
                    candidate.created_at.isoformat(),
                ),
            )
        self.presence_store._secure_files()
        return candidate, True

    def host(self, remote_alias: str) -> RemoteHostConfig:
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM remote_hosts_local WHERE remote_alias = ?", (remote_alias,)
            ).fetchone()
        self.presence_store._secure_files()
        if row is None:
            raise PresenceNotFound("remote host is not enrolled")
        return self._host(row)

    def hosts(self) -> list[RemoteHostConfig]:
        with self._connect() as db:
            rows = db.execute("SELECT * FROM remote_hosts_local ORDER BY remote_alias").fetchall()
        self.presence_store._secure_files()
        return [self._host(row) for row in rows]

    def replace_snapshots(
        self,
        remote_alias: str,
        snapshots: list[PresenceSnapshot],
    ) -> datetime:
        surface_ids = {snapshot.surface_incarnation_id for snapshot in snapshots}
        if len(surface_ids) != len(snapshots):
            raise PresenceConflict("remote snapshot contains duplicate surface identities")
        enrolled_ids = {snapshot.enrolled_host_id for snapshot in snapshots}
        if len(enrolled_ids) > 1:
            raise PresenceConflict("remote snapshot contains more than one enrolled host")
        incarnations = {snapshot.host_incarnation_id for snapshot in snapshots}
        if len(incarnations) > 1:
            raise PresenceConflict("remote snapshot contains more than one host incarnation")
        pulled_at = self._now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM remote_hosts_local WHERE remote_alias = ?", (remote_alias,)
            ).fetchone()
            if row is None:
                raise PresenceNotFound("remote host is not enrolled")
            host = self._host(row)
            enrolled_id = next(iter(enrolled_ids), host.enrolled_host_id)
            if host.enrolled_host_id and enrolled_id and enrolled_id != host.enrolled_host_id:
                raise PresenceConflict(
                    "remote enrolled-host identity changed; re-enrollment required"
                )
            incarnation_id = next(iter(incarnations), host.last_host_incarnation_id)
            db.execute(
                "DELETE FROM remote_surface_cache_local WHERE remote_alias = ?",
                (remote_alias,),
            )
            db.executemany(
                """
                INSERT INTO remote_surface_cache_local
                    (remote_alias, surface_incarnation_id, snapshot_json, pulled_at)
                VALUES (?, ?, ?, ?)
                """,
                [
                    (
                        remote_alias,
                        snapshot.surface_incarnation_id,
                        snapshot.model_dump_json(),
                        pulled_at.isoformat(),
                    )
                    for snapshot in snapshots
                ],
            )
            db.execute(
                """
                UPDATE remote_hosts_local
                SET enrolled_host_id = ?, last_host_incarnation_id = ?, last_pull_at = ?
                WHERE remote_alias = ?
                """,
                (enrolled_id, incarnation_id, pulled_at.isoformat(), remote_alias),
            )
        self.presence_store._secure_files()
        return pulled_at

    def bind_iterm2(
        self,
        *,
        remote_alias: str,
        surface_incarnation_id: str,
        local_iterm_session_id: str,
        local_label: str | None = None,
        replace: bool = False,
    ) -> tuple[RemoteSurfaceBinding, bool]:
        self.host(remote_alias)
        cached_ids = {
            cached.snapshot.surface_incarnation_id
            for cached in self.cached_surfaces()
            if cached.remote_alias == remote_alias
        }
        if surface_incarnation_id not in cached_ids:
            raise PresenceNotFound("remote surface is not present in the cached snapshot")
        candidate = RemoteSurfaceBinding(
            remote_alias=remote_alias,
            surface_incarnation_id=surface_incarnation_id,
            local_iterm_session_id=local_iterm_session_id,
            local_label=local_label,
            created_at=self._now(),
        )
        with self._connect() as db:
            row = db.execute(
                """
                SELECT * FROM remote_surface_bindings_local
                WHERE remote_alias = ? AND surface_incarnation_id = ?
                """,
                (remote_alias, surface_incarnation_id),
            ).fetchone()
            if row is not None:
                existing = RemoteSurfaceBinding(
                    remote_alias=row["remote_alias"],
                    surface_incarnation_id=row["surface_incarnation_id"],
                    local_iterm_session_id=row["local_iterm_session_id"],
                    local_label=row["local_label"],
                    created_at=datetime.fromisoformat(row["created_at"]),
                )
                if (
                    existing.local_iterm_session_id,
                    existing.local_label,
                ) != (candidate.local_iterm_session_id, candidate.local_label):
                    if not replace:
                        raise PresenceConflict(
                            "remote surface is already bound differently; use --replace explicitly"
                        )
                    db.execute(
                        """
                        UPDATE remote_surface_bindings_local
                        SET local_iterm_session_id = ?, local_label = ?, created_at = ?
                        WHERE remote_alias = ? AND surface_incarnation_id = ?
                        """,
                        (
                            candidate.local_iterm_session_id,
                            candidate.local_label,
                            candidate.created_at.isoformat(),
                            candidate.remote_alias,
                            candidate.surface_incarnation_id,
                        ),
                    )
                    self.presence_store._secure_files()
                    return candidate, True
                return existing, False
            db.execute(
                """
                INSERT INTO remote_surface_bindings_local
                    (remote_alias, surface_incarnation_id, local_iterm_session_id,
                     local_label, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    candidate.remote_alias,
                    candidate.surface_incarnation_id,
                    candidate.local_iterm_session_id,
                    candidate.local_label,
                    candidate.created_at.isoformat(),
                ),
            )
        self.presence_store._secure_files()
        return candidate, True

    def binding(self, remote_alias: str, surface_incarnation_id: str) -> RemoteSurfaceBinding:
        with self._connect() as db:
            row = db.execute(
                """
                SELECT * FROM remote_surface_bindings_local
                WHERE remote_alias = ? AND surface_incarnation_id = ?
                """,
                (remote_alias, surface_incarnation_id),
            ).fetchone()
        self.presence_store._secure_files()
        if row is None:
            raise PresenceNotFound("remote surface has no local iTerm2 binding")
        return RemoteSurfaceBinding(
            remote_alias=row["remote_alias"],
            surface_incarnation_id=row["surface_incarnation_id"],
            local_iterm_session_id=row["local_iterm_session_id"],
            local_label=row["local_label"],
            created_at=datetime.fromisoformat(row["created_at"]),
        )

    def cached_surfaces(self) -> list[CachedRemoteSurface]:
        with self._connect() as db:
            rows = db.execute(
                """
                SELECT cache.*, binding.local_iterm_session_id, binding.local_label
                FROM remote_surface_cache_local AS cache
                LEFT JOIN remote_surface_bindings_local AS binding
                  ON binding.remote_alias = cache.remote_alias
                 AND binding.surface_incarnation_id = cache.surface_incarnation_id
                ORDER BY cache.remote_alias, cache.surface_incarnation_id
                """
            ).fetchall()
        self.presence_store._secure_files()
        return [
            CachedRemoteSurface(
                remote_alias=row["remote_alias"],
                snapshot=PresenceSnapshot.model_validate_json(row["snapshot_json"]),
                pulled_at=datetime.fromisoformat(row["pulled_at"]),
                local_label=row["local_label"],
                local_iterm_session_id=row["local_iterm_session_id"],
            )
            for row in rows
        ]
