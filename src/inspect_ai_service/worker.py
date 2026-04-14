from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .adapter import InspectRunAdapter
from .client import InspectServiceClient
from .schemas import (
    AttemptEventRequest,
    CompleteAttemptRequest,
    LeaseRunRequest,
    LeaseRunResponse,
    RunArtifactRecord,
    RunSpec,
    UpdateAttemptRequest,
    WorkerRecord,
    WorkerRegisterRequest,
)


@dataclass
class WorkerExecutionResult:
    """Subprocess execution result for a leased run."""

    success: bool
    cancelled: bool
    returncode: int
    stdout: str
    stderr: str
    log_dir: Path


class SubprocessWorker:
    """Execute Inspect runs via an isolated subprocess."""

    def __init__(self, adapter: InspectRunAdapter | None = None) -> None:
        self.adapter = adapter or InspectRunAdapter()
        self._project_root = self._resolve_project_root()
        src_root = self._project_root / "src"
        self._src_root = src_root if src_root.exists() else None

    @staticmethod
    def _is_project_root(path: Path) -> bool:
        return (path / "pyproject.toml").exists() or (path / "examples").exists()

    @classmethod
    def _resolve_project_root(cls) -> Path:
        configured_root = os.getenv("INSPECT_SERVICE_PROJECT_ROOT")
        candidates: list[Path] = []
        if configured_root:
            candidates.append(Path(configured_root).expanduser())
        candidates.extend(
            [
                Path.cwd(),
                Path("/app"),
                *Path(__file__).resolve().parents,
            ]
        )

        seen: set[Path] = set()
        for candidate in candidates:
            resolved = candidate.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            if cls._is_project_root(resolved):
                return resolved

        return Path.cwd().resolve()

    def execute_run(
        self,
        spec: RunSpec,
        work_dir: Path,
        log_dir: Path,
        heartbeat_interval: float | None = None,
        heartbeat: Callable[[], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> WorkerExecutionResult:
        prepared = self.adapter.prepare_run(spec, work_dir=work_dir, log_dir=log_dir)
        env = os.environ.copy()
        pythonpath_entries = [
            entry for entry in env.get("PYTHONPATH", "").split(os.pathsep) if entry
        ]
        if self._src_root is not None:
            src_root = self._src_root.as_posix()
            if src_root not in pythonpath_entries:
                pythonpath_entries.insert(0, src_root)
            env["PYTHONPATH"] = os.pathsep.join(pythonpath_entries)
        process = subprocess.Popen(
            self.adapter.build_command(prepared),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=self._project_root,
            env=env,
        )
        cancelled = False
        if heartbeat_interval and heartbeat:
            while process.poll() is None:
                if should_cancel and should_cancel():
                    cancelled = True
                    process.terminate()
                    try:
                        process.wait(timeout=max(heartbeat_interval, 1.0))
                    except subprocess.TimeoutExpired:
                        process.kill()
                    break
                heartbeat()
                time.sleep(heartbeat_interval)
        stdout, stderr = process.communicate()
        return WorkerExecutionResult(
            success=(process.returncode == 0) and not cancelled,
            cancelled=cancelled,
            returncode=process.returncode,
            stdout=stdout,
            stderr=stderr,
            log_dir=prepared.log_dir,
        )


@dataclass
class ControlPlaneWorkerConfig:
    """Runtime configuration for a polling control-plane worker."""

    name: str
    work_root: Path
    viewer_log_dir: Path | None = None
    queue_name: str | None = None
    project: str | None = None
    poll_interval: float = 2.0
    heartbeat_interval: float = 15.0
    concurrency_limit: int = 1
    labels: dict[str, str] | None = None
    capabilities: dict[str, str] | None = None


class ControlPlaneWorker:
    """Poll the control plane, lease runs, and execute them via subprocess."""

    def __init__(
        self,
        client: InspectServiceClient,
        config: ControlPlaneWorkerConfig,
        executor: SubprocessWorker | None = None,
    ) -> None:
        self.client = client
        self.config = config
        self.executor = executor or SubprocessWorker()
        self.worker: WorkerRecord | None = None

    def ensure_registered(self) -> WorkerRecord:
        if self.worker is None:
            self.worker = self.client.register_worker(
                WorkerRegisterRequest(
                    name=self.config.name,
                    labels=self.config.labels or {},
                    capabilities=self.config.capabilities or {},
                    concurrency_limit=self.config.concurrency_limit,
                )
            )
        else:
            self.worker = self.client.heartbeat_worker(self.worker.id)
        return self.worker

    def poll_once(self) -> bool:
        worker = self.ensure_registered()
        lease = self.client.lease_run(
            worker.id,
            LeaseRunRequest(
                queue_name=self.config.queue_name,
                project=self.config.project,
            ),
        )
        if lease.run is None or lease.attempt is None:
            return False
        self._execute_lease(lease)
        return True

    def serve_forever(self) -> None:
        while True:
            processed = self.poll_once()
            if not processed:
                time.sleep(self.config.poll_interval)

    def _execute_lease(self, lease: LeaseRunResponse) -> None:
        if self.worker is None or lease.run is None or lease.attempt is None:
            return

        attempt_id = lease.attempt.id
        attempt_root = self.config.work_root / self.worker.id / attempt_id
        work_dir = attempt_root / "work"
        log_dir = (
            self.config.viewer_log_dir.resolve()
            if self.config.viewer_log_dir is not None
            else attempt_root / "logs"
        )

        self.client.update_attempt(
            attempt_id,
            UpdateAttemptRequest(status="starting"),
        )
        self.client.append_attempt_event(
            attempt_id,
            AttemptEventRequest(
                event_type="attempt.starting",
                payload={"run_id": lease.run.id, "worker_id": self.worker.id},
            ),
        )

        def should_cancel() -> bool:
            run = self.client.get_run(lease.run.id)
            return run.status in {"cancelling", "cancelled"}

        def heartbeat() -> None:
            self.worker = self.client.heartbeat_worker(self.worker.id)
            self.client.update_attempt(
                attempt_id,
                UpdateAttemptRequest(status="running"),
            )

        try:
            result = self.executor.execute_run(
                lease.run.spec,
                work_dir=work_dir,
                log_dir=log_dir,
                heartbeat_interval=self.config.heartbeat_interval,
                heartbeat=heartbeat,
                should_cancel=should_cancel,
            )
        except Exception as ex:
            self.client.append_attempt_event(
                attempt_id,
                AttemptEventRequest(
                    event_type="attempt.exception",
                    payload={"error": str(ex)},
                ),
            )
            self.client.complete_attempt(
                attempt_id,
                CompleteAttemptRequest(status="failed"),
            )
            return

        artifacts: list[RunArtifactRecord] = []
        stdout_path = attempt_root / "stdout.txt"
        stderr_path = attempt_root / "stderr.txt"
        if result.stdout:
            stdout_path.parent.mkdir(parents=True, exist_ok=True)
            stdout_path.write_text(result.stdout, encoding="utf-8")
            artifacts.append(
                RunArtifactRecord(
                    kind="worker.stdout",
                    uri=stdout_path.as_uri(),
                    content_type="text/plain",
                    size_bytes=stdout_path.stat().st_size,
                )
            )
        if result.stderr:
            stderr_path.parent.mkdir(parents=True, exist_ok=True)
            stderr_path.write_text(result.stderr, encoding="utf-8")
            artifacts.append(
                RunArtifactRecord(
                    kind="worker.stderr",
                    uri=stderr_path.as_uri(),
                    content_type="text/plain",
                    size_bytes=stderr_path.stat().st_size,
                )
            )

        self.client.update_attempt(
            attempt_id,
            UpdateAttemptRequest(status="uploading"),
        )
        log_uri = result.log_dir.as_uri()
        artifacts.append(
            RunArtifactRecord(
                kind="inspect.log_dir",
                uri=log_uri,
            )
        )
        self.client.append_attempt_event(
            attempt_id,
            AttemptEventRequest(
                event_type="attempt.finished",
                payload={
                    "returncode": result.returncode,
                    "success": result.success,
                    "cancelled": result.cancelled,
                },
            ),
        )
        self.client.complete_attempt(
            attempt_id,
            CompleteAttemptRequest(
                status=(
                    "cancelled"
                    if result.cancelled
                    else "succeeded"
                    if result.success
                    else "failed"
                ),
                log_uri=log_uri,
                artifacts=artifacts,
            ),
        )
