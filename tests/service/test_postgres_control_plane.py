from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from urllib.parse import unquote, urlparse
from uuid import uuid4

import httpx
import psycopg
import pytest

from inspect_ai_service import (
    InspectServiceClient,
    RunCreateRequest,
    RunSpec,
    RunStatus,
    WorkerRegisterRequest,
)
from inspect_ai_service.db.repository import PostgresRunRepository, utcnow
from inspect_ai_service.schemas import UpdateAttemptRequest
from inspect_ai_service.worker import ControlPlaneWorker, ControlPlaneWorkerConfig
from inspect_ai_service.worker import SubprocessWorker

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
TASK_FILE = REPO_ROOT / "tests" / "test_helpers" / "tasks.py"
SERVICE_TASK_FILE = Path(__file__).with_name("service_tasks.py")


def free_port() -> int:
    """Allocate a free localhost TCP port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        return int(sock.getsockname()[1])


def file_uri_path(uri: str) -> Path:
    """Convert a file URI into a local path."""
    parsed = urlparse(uri)
    if parsed.scheme != "file":
        raise ValueError(f"Expected file URI, got: {uri}")
    return Path(unquote(parsed.path))


def wait_for(
    condition: Callable[[], bool], timeout: float, interval: float = 0.5
) -> None:
    """Poll until a condition succeeds or the timeout expires."""
    deadline = time.time() + timeout
    last_error: Exception | None = None
    while time.time() < deadline:
        try:
            if condition():
                return
        except Exception as ex:  # pragma: no cover - exercised in polling loop
            last_error = ex
        time.sleep(interval)
    if last_error is not None:
        raise last_error
    raise TimeoutError("Timed out waiting for condition")


def wait_for_run_status(
    client: InspectServiceClient,
    run_id: str,
    expected: RunStatus,
    timeout: float = 60.0,
    interval: float = 0.2,
):
    """Poll until the run reaches the expected status."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        run = client.get_run(run_id)
        if run.status == expected:
            return run
        time.sleep(interval)
    raise TimeoutError(f"Run {run_id} did not reach status {expected}")


@pytest.fixture()
def postgres_database_url() -> Iterator[str]:
    """Provide a Postgres database URL for the integration test."""
    database_url = os.getenv("INSPECT_SERVICE_TEST_DATABASE_URL")
    if database_url:
        yield database_url
        return

    try:
        with psycopg.connect("postgresql:///postgres") as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                assert cur.fetchone() == (1,)
    except Exception as ex:
        pytest.skip(f"Postgres server is not available: {ex}")

    database = f"inspect_service_{uuid4().hex[:8]}"
    subprocess.run(
        ["createdb", database],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    try:
        yield f"postgresql:///{database}"
    finally:
        subprocess.run(
            ["dropdb", "--if-exists", database],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )


@pytest.fixture()
def service_base_url(postgres_database_url: str) -> Iterator[str]:
    """Start the FastAPI service against the temporary Postgres database."""
    port = free_port()
    env = os.environ.copy()
    pythonpath = [entry for entry in env.get("PYTHONPATH", "").split(os.pathsep) if entry]
    src_root = SRC_ROOT.as_posix()
    if src_root not in pythonpath:
        pythonpath.insert(0, src_root)
    env["PYTHONPATH"] = os.pathsep.join(pythonpath)
    env["INSPECT_SERVICE_DATABASE_URL"] = postgres_database_url

    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "inspect_ai_service.api.app:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=REPO_ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    base_url = f"http://127.0.0.1:{port}"

    def service_ready() -> bool:
        if process.poll() is not None:
            stderr = process.stderr.read() if process.stderr else ""
            raise RuntimeError(f"Service exited early: {stderr}")
        response = httpx.get(f"{base_url}/healthz", timeout=2.0)
        return response.status_code == 200

    try:
        wait_for(service_ready, timeout=60)
        yield base_url
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)


def test_postgres_control_plane_runs_real_eval(
    tmp_path: Path, service_base_url: str
) -> None:
    """Submit a real eval, lease it via a worker, and persist results in Postgres."""
    spec = RunSpec(
        tasks=[f"{TASK_FILE.as_posix()}@minimal_task"],
        model="mockllm/model",
    )

    with InspectServiceClient(service_base_url) as client:
        run = client.create_run(
            RunCreateRequest(
                project="test-project",
                display_name="minimal task",
                spec=spec,
            )
        ).run
        worker = ControlPlaneWorker(
            client=client,
            config=ControlPlaneWorkerConfig(
                name="test-worker",
                project="test-project",
                work_root=tmp_path,
                viewer_log_dir=tmp_path / "viewer-logs",
                heartbeat_interval=1.0,
                poll_interval=0.1,
            ),
        )

        assert worker.poll_once()
        run = client.get_run(run.id)

    assert run.status == "succeeded"
    assert len(run.attempts) == 1
    assert run.attempts[0].started_at is not None
    assert run.attempts[0].completed_at is not None
    assert run.attempts[0].log_uri is not None
    assert any(artifact.kind == "inspect.log_dir" for artifact in run.artifacts)

    log_dir = file_uri_path(run.attempts[0].log_uri)
    assert log_dir.exists()
    assert list(log_dir.rglob("*.eval"))


def test_subprocess_worker_resolves_project_root_from_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Allow installed/container workers to override the project root explicitly."""
    project_root = tmp_path / "project"
    (project_root / "src").mkdir(parents=True)
    (project_root / "examples").mkdir()
    (project_root / "pyproject.toml").write_text("[project]\nname='test'\n")

    monkeypatch.setenv("INSPECT_SERVICE_PROJECT_ROOT", project_root.as_posix())
    worker = SubprocessWorker()

    assert worker._project_root == project_root.resolve()
    assert worker._src_root == (project_root / "src").resolve()


def test_postgres_control_plane_persists_run_metadata(service_base_url: str) -> None:
    """Persist top-level run metadata through the service API."""
    spec = RunSpec(
        tasks=[f"{TASK_FILE.as_posix()}@minimal_task"],
        model="mockllm/model",
    )

    with InspectServiceClient(service_base_url) as client:
        run = client.create_run(
            RunCreateRequest(
                project="metadata-project",
                display_name="metadata task",
                owner="alice",
                submitted_by="alice@example.com",
                created_from="integration-test",
                tags=["nightly", "smoke"],
                spec=spec,
            )
        ).run
        hydrated = client.get_run(run.id)

    assert hydrated.owner == "alice"
    assert hydrated.submitted_by == "alice@example.com"
    assert hydrated.created_from == "integration-test"
    assert hydrated.tags == ["nightly", "smoke"]


def test_postgres_repository_reaps_stale_worker_attempts(
    postgres_database_url: str,
) -> None:
    """Requeue runs from stale workers when a new lease request arrives."""
    repo = PostgresRunRepository(
        postgres_database_url,
        worker_stale_timeout_seconds=1,
    )
    repo.initialize()
    run = repo.create_run(
        RunCreateRequest(
            project="reap-test",
            spec=RunSpec(
                tasks=[f"{TASK_FILE.as_posix()}@minimal_task"],
                model="mockllm/model",
            ),
        )
    )
    stale_worker = repo.register_worker(WorkerRegisterRequest(name="stale-worker"))
    stale_lease = repo.lease_run(stale_worker.id, project="reap-test")
    assert stale_lease.attempt is not None
    repo.update_attempt(
        stale_lease.attempt.id,
        UpdateAttemptRequest(status="running"),
    )

    with repo.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE workers
                SET last_heartbeat_at = %(ts)s
                WHERE id = %(worker_id)s
                """,
                {
                    "worker_id": stale_worker.id,
                    "ts": utcnow() - timedelta(seconds=10),
                },
            )
        conn.commit()

    replacement_worker = repo.register_worker(WorkerRegisterRequest(name="replacement"))
    replacement_lease = repo.lease_run(replacement_worker.id, project="reap-test")

    assert replacement_lease.run is not None
    assert replacement_lease.attempt is not None
    assert replacement_lease.run.id == run.id

    rehydrated_run = repo.get_run(run.id)
    assert rehydrated_run is not None
    assert [attempt.status for attempt in rehydrated_run.attempts] == ["lost", "leased"]


def test_postgres_control_plane_runs_jobs_in_parallel(
    tmp_path: Path, service_base_url: str
) -> None:
    """Run two slow evals across two workers and verify they overlap."""
    project = "parallel-project"
    run_ids: list[str] = []

    with InspectServiceClient(service_base_url) as client:
        for label in ("one", "two"):
            run = client.create_run(
                RunCreateRequest(
                    project=project,
                    display_name=f"slow-{label}",
                    spec=RunSpec(
                        tasks=[f"{SERVICE_TASK_FILE.as_posix()}@slow_service_task"],
                        task_args={"seconds": 2.0, "label": label},
                        model="mockllm/model",
                    ),
                )
            ).run
            run_ids.append(run.id)

    def run_worker(name: str) -> bool:
        with InspectServiceClient(service_base_url) as client:
            worker = ControlPlaneWorker(
                client=client,
                config=ControlPlaneWorkerConfig(
                    name=name,
                    project=project,
                    work_root=tmp_path / name,
                    viewer_log_dir=tmp_path / "viewer-logs",
                    heartbeat_interval=0.5,
                    poll_interval=0.1,
                ),
            )
            return worker.poll_once()

    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(run_worker, "parallel-worker-1"),
            pool.submit(run_worker, "parallel-worker-2"),
        ]
        assert all(future.result() for future in futures)
    duration = time.monotonic() - start

    with InspectServiceClient(service_base_url) as client:
        runs = [client.get_run(run_id) for run_id in run_ids]

    assert all(run.status == "succeeded" for run in runs)
    assert duration < 4.5


def test_postgres_control_plane_cancels_running_job(
    tmp_path: Path, service_base_url: str
) -> None:
    """Cancel a running job and ensure the worker reports it as cancelled."""
    project = "cancel-project"

    with InspectServiceClient(service_base_url) as client:
        run = client.create_run(
            RunCreateRequest(
                project=project,
                display_name="cancel-me",
                spec=RunSpec(
                    tasks=[f"{SERVICE_TASK_FILE.as_posix()}@slow_service_task"],
                    task_args={"seconds": 5.0, "label": "cancel"},
                    model="mockllm/model",
                ),
            )
        ).run

    def run_worker() -> bool:
        with InspectServiceClient(service_base_url) as worker_client:
            worker = ControlPlaneWorker(
                client=worker_client,
                config=ControlPlaneWorkerConfig(
                    name="cancel-worker",
                    project=project,
                    work_root=tmp_path / "cancel-worker",
                    viewer_log_dir=tmp_path / "viewer-logs",
                    heartbeat_interval=0.5,
                    poll_interval=0.1,
                ),
            )
            return worker.poll_once()

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(run_worker)
        with InspectServiceClient(service_base_url) as client:
            wait_for_run_status(client, run.id, "running", timeout=30)
            cancelled = client.cancel_run(run.id)
            assert cancelled.status == "cancelling"
            final_run = wait_for_run_status(client, run.id, "cancelled", timeout=30)
        assert future.result()

    assert final_run.attempts
    assert final_run.attempts[0].status == "cancelled"
