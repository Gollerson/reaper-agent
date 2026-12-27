"""Atomic file-IPC client for communicating with reaper/agent_worker.lua."""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class IpcError(RuntimeError):
    """Base error for REAPER file-IPC failures."""


class WorkerNotRunningError(IpcError):
    """Raised when reaper/agent_worker.lua heartbeat is missing, stopped, or stale."""


class JobTimeoutError(IpcError):
    """Raised when REAPER does not write an outbox response before timeout."""


class ReaperExecutionError(IpcError):
    """Raised when REAPER returns ok=false and raise_on_error=True."""

    def __init__(self, response: dict[str, Any]) -> None:
        self.response = response
        self.error_code = str(response.get("error_code", "EXECUTION_ERROR"))
        self.rolled_back = bool(response.get("rolled_back", False))
        msg = response.get("error") or f"REAPER job failed ({self.error_code})"
        super().__init__(f"[{self.error_code}] {msg}")


class ReaperIpcClient:
    """Client for atomic JSON file-IPC with the persistent REAPER Lua worker."""

    def __init__(
        self,
        root_dir: Path | str,
        *,
        default_timeout_sec: float = 15.0,
        heartbeat_max_age_sec: float = 6.0,
        poll_interval_sec: float = 0.025,
    ) -> None:
        self.root_dir = Path(root_dir)
        self.ipc_dir = self.root_dir / "ipc"
        self.inbox_dir = self.ipc_dir / "inbox"
        self.outbox_dir = self.ipc_dir / "outbox"
        self.deadletter_dir = self.ipc_dir / "deadletter"
        self.heartbeat_path = self.ipc_dir / "heartbeat.json"
        self.default_timeout_sec = float(default_timeout_sec)
        self.heartbeat_max_age_sec = float(heartbeat_max_age_sec)
        self.poll_interval_sec = float(poll_interval_sec)

    def _ensure_dirs(self) -> None:
        self.inbox_dir.mkdir(parents=True, exist_ok=True)
        self.outbox_dir.mkdir(parents=True, exist_ok=True)
        self.deadletter_dir.mkdir(parents=True, exist_ok=True)

    def _write_json_atomic(self, target_path: Path, payload: dict[str, Any]) -> None:
        tmp_path = target_path.with_name(f"{target_path.name}.tmp")
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            with tmp_path.open("wb") as fh:
                fh.write(encoded)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, target_path)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def check_heartbeat(self) -> dict[str, Any]:
        """Verify that agent_worker.lua is running and its heartbeat is fresh."""
        last_error: Exception | None = None
        hb: dict[str, Any] | None = None

        # Short retry loop covers Windows remove+rename window on heartbeat.json.
        for attempt in range(3):
            try:
                raw = self.heartbeat_path.read_text(encoding="utf-8")
                parsed = json.loads(raw)
                if not isinstance(parsed, dict):
                    raise WorkerNotRunningError(
                        "Heartbeat file is invalid (expected JSON object). "
                        "Start Script: agent_worker.lua in REAPER."
                    )
                hb = parsed
                break
            except (FileNotFoundError, PermissionError, json.JSONDecodeError) as exc:
                last_error = exc
                if attempt < 2:
                    time.sleep(0.025)

        if hb is None:
            raise WorkerNotRunningError(
                f"REAPER worker not active (cannot read {self.heartbeat_path}: {last_error}). "
                "Open REAPER and start Script: agent_worker.lua."
            )

        status = hb.get("status")
        if status != "running":
            raise WorkerNotRunningError(
                f"REAPER worker is not running (status={status!r}). "
                "Start Script: agent_worker.lua in REAPER."
            )

        ts = hb.get("timestamp")
        if not isinstance(ts, (int, float)):
            raise WorkerNotRunningError(
                "REAPER worker heartbeat is missing a numeric timestamp. "
                "Restart Script: agent_worker.lua in REAPER."
            )

        age_sec = time.time() - float(ts)
        if age_sec > self.heartbeat_max_age_sec:
            raise WorkerNotRunningError(
                f"REAPER worker heartbeat is stale ({age_sec:.1f}s > "
                f"{self.heartbeat_max_age_sec:.1f}s). "
                "Check that REAPER is responsive and agent_worker.lua is running."
            )

        return hb

    def send_job(
        self,
        action: str,
        params: dict[str, Any] | None = None,
        *,
        turn_id: str | None = None,
        description: str | None = None,
        expected_project_path: str | None = None,
        ttl_sec: int = 60,
        timeout_sec: float | None = None,
        require_heartbeat: bool = True,
        raise_on_error: bool = False,
    ) -> dict[str, Any]:
        """Submit a job atomically to ipc/inbox/ and wait for ipc/outbox/<job_id>.json."""
        self._ensure_dirs()

        if require_heartbeat:
            self.check_heartbeat()

        job_id = f"{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
        payload: dict[str, Any] = {
            "job_id": job_id,
            "created_at": time.time(),
            "ttl_sec": int(ttl_sec),
            "action": action,
            "params": params if params is not None else {},
        }
        if turn_id is not None:
            payload["turn_id"] = turn_id
        if description is not None:
            payload["description"] = description
        if expected_project_path is not None:
            payload["expected_project_path"] = expected_project_path

        inbox_path = self.inbox_dir / f"{job_id}.json"
        outbox_path = self.outbox_dir / f"{job_id}.json"
        effective_timeout = (
            self.default_timeout_sec if timeout_sec is None else float(timeout_sec)
        )

        logger.debug("Sending IPC job %s (%s)", job_id, action)
        self._write_json_atomic(inbox_path, payload)

        deadline = time.monotonic() + effective_timeout
        response: dict[str, Any] | None = None

        while time.monotonic() < deadline:
            if outbox_path.exists():
                try:
                    raw = outbox_path.read_text(encoding="utf-8")
                    parsed = json.loads(raw)
                    if not isinstance(parsed, dict):
                        raise IpcError(
                            f"Invalid outbox response for job {job_id}: expected JSON object."
                        )
                    response = parsed
                    break
                except (PermissionError, json.JSONDecodeError) as exc:
                    logger.debug("Transient read error on %s: %s", outbox_path, exc)
                except FileNotFoundError:
                    pass
            time.sleep(self.poll_interval_sec)

        if response is None:
            try:
                inbox_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise JobTimeoutError(
                f"Timed out after {effective_timeout:.1f}s waiting for REAPER response "
                f"to job {job_id} ({action})."
            )

        try:
            outbox_path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Failed to remove outbox file %s: %s", outbox_path, exc)

        if raise_on_error and not response.get("ok", False):
            raise ReaperExecutionError(response)

        return response
