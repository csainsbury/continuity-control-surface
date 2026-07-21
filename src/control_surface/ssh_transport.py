from __future__ import annotations

import json
import os
import selectors
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from .presence_models import OUTWARD_PRESENCE_KEYS, PresenceSnapshot
from .remote_models import RemoteHostConfig
from .remote_registry import RemoteRegistry

SSH_SNAPSHOT_LIMIT = 524_288
SSH_ERROR_LIMIT = 8_192
SSH_PULL_TIMEOUT = 8.0
SSH_MAX_SURFACES = 512


class RemotePullError(ValueError):
    pass


@dataclass(frozen=True)
class BoundedSSHResult:
    returncode: int
    stdout: bytes
    stderr: bytes
    overflowed: bool = False


def render_ssh_snapshot_argv(config: RemoteHostConfig) -> list[str]:
    return [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=5",
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "RequestTTY=no",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "LogLevel=ERROR",
        "--",
        config.ssh_target,
        config.surface_command,
        "terminal",
        "list",
        "--presence-db",
        config.remote_presence_db,
        "--format",
        "json",
    ]


def _terminate(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=0.3)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=0.3)


def run_ssh_bounded(argv: list[str]) -> BoundedSSHResult:
    process = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert process.stdout is not None
    assert process.stderr is not None
    stdout_fd = process.stdout.fileno()
    stderr_fd = process.stderr.fileno()
    streams = {
        stdout_fd: (process.stdout, SSH_SNAPSHOT_LIMIT),
        stderr_fd: (process.stderr, SSH_ERROR_LIMIT),
    }
    buffers = {stdout_fd: bytearray(), stderr_fd: bytearray()}
    selector = selectors.DefaultSelector()
    for stream, _ in streams.values():
        selector.register(stream, selectors.EVENT_READ)
    deadline = time.monotonic() + SSH_PULL_TIMEOUT
    overflowed = False
    try:
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _terminate(process)
                raise RemotePullError("remote snapshot timed out")
            ready = selector.select(remaining)
            if not ready:
                _terminate(process)
                raise RemotePullError("remote snapshot timed out")
            for key, _ in ready:
                descriptor = key.fileobj.fileno()
                stream, limit = streams[descriptor]
                chunk = os.read(descriptor, min(4096, limit + 1 - len(buffers[descriptor])))
                if not chunk:
                    selector.unregister(stream)
                    continue
                buffers[descriptor].extend(chunk)
                if len(buffers[descriptor]) > limit:
                    overflowed = True
                    _terminate(process)
                    break
            if overflowed:
                break
        if not overflowed:
            remaining = max(0.01, deadline - time.monotonic())
            try:
                returncode = process.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                _terminate(process)
                raise RemotePullError("remote snapshot timed out") from None
        else:
            returncode = process.returncode if process.returncode is not None else -1
    finally:
        selector.close()
        process.stdout.close()
        process.stderr.close()
    return BoundedSSHResult(
        returncode=returncode,
        stdout=bytes(buffers[stdout_fd][:SSH_SNAPSHOT_LIMIT]),
        stderr=bytes(buffers[stderr_fd][:SSH_ERROR_LIMIT]),
        overflowed=overflowed,
    )


def pull_remote_host(
    registry: RemoteRegistry,
    remote_alias: str,
    *,
    runner: Callable[[list[str]], BoundedSSHResult] = run_ssh_bounded,
) -> tuple[int, datetime]:
    config = registry.host(remote_alias)
    try:
        result = runner(render_ssh_snapshot_argv(config))
    except (OSError, subprocess.SubprocessError) as exc:
        raise RemotePullError("remote snapshot transport failed") from exc
    if result.overflowed:
        raise RemotePullError("remote snapshot exceeded the safe output limit")
    if result.returncode != 0:
        raise RemotePullError("remote snapshot command failed")
    try:
        raw = json.loads(result.stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RemotePullError("remote snapshot was not valid UTF-8 JSON") from exc
    if not isinstance(raw, list) or len(raw) > SSH_MAX_SURFACES:
        raise RemotePullError("remote snapshot has invalid surface cardinality")
    snapshots = []
    for item in raw:
        if not isinstance(item, dict) or set(item) != OUTWARD_PRESENCE_KEYS:
            raise RemotePullError("remote snapshot does not match the presence allowlist")
        try:
            snapshot = PresenceSnapshot.model_validate(item)
        except ValueError as exc:
            raise RemotePullError("remote snapshot failed presence validation") from exc
        if snapshot.host_reachability != "local" or snapshot.host_trust != "local":
            raise RemotePullError("remote snapshot has invalid source trust dimensions")
        snapshots.append(snapshot)
    pulled_at = registry.replace_snapshots(remote_alias, snapshots)
    return len(snapshots), pulled_at
