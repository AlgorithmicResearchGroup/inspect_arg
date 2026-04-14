from __future__ import annotations

from typing import cast

from pydantic import TypeAdapter

from ..db.repository import (
    InMemoryRunRepository,
    PostgresRunRepository,
    RunRepository,
)
from ..schemas import (
    AttemptEventRequest,
    CompleteAttemptRequest,
    LeaseRunRequest,
    LeaseRunResponse,
    RunAttemptRecord,
    RunCreateRequest,
    RunCreateResponse,
    RunRecord,
    RunStatus,
    UpdateAttemptRequest,
    WorkerRecord,
    WorkerRegisterRequest,
)
from ..settings import ServiceSettings, load_settings


def resolve_repository(
    settings: ServiceSettings | None = None,
    repository: RunRepository | None = None,
) -> RunRepository:
    """Resolve the repository implementation for the API app."""
    if repository is not None:
        return repository
    settings = settings or load_settings()
    if settings.database_url:
        postgres = PostgresRunRepository(
            settings.database_url,
            worker_stale_timeout_seconds=settings.worker_stale_timeout_seconds,
        )
        postgres.initialize()
        return postgres
    return InMemoryRunRepository(
        worker_stale_timeout_seconds=settings.worker_stale_timeout_seconds,
    )


def create_app(
    repository: RunRepository | None = None,
    settings: ServiceSettings | None = None,
) -> object:
    """Create the FastAPI control-plane app."""
    try:
        from fastapi import FastAPI, HTTPException, Query
    except ImportError as ex:  # pragma: no cover - optional dependency
        raise RuntimeError(
            "FastAPI is required to run the inspect_ai_service API app."
        ) from ex

    app = FastAPI(title="Inspect AI Service")
    repo = resolve_repository(settings=settings, repository=repository)
    run_list_adapter = TypeAdapter(list[RunRecord])

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/runs", response_model=RunCreateResponse)
    def create_run(request: RunCreateRequest) -> RunCreateResponse:
        return RunCreateResponse(run=repo.create_run(request))

    @app.get("/v1/runs", response_model=list[RunRecord])
    def list_runs(
        project: str | None = Query(default=None),
        status: RunStatus | None = Query(default=None),
    ) -> list[RunRecord]:
        return run_list_adapter.validate_python(
            repo.list_runs(project=project, status=status)
        )

    @app.get("/v1/runs/{run_id}", response_model=RunRecord)
    def get_run(run_id: str) -> RunRecord:
        run = repo.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        return run

    @app.post("/v1/runs/{run_id}/cancel", response_model=RunRecord)
    def cancel_run(run_id: str) -> RunRecord:
        run = repo.cancel_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        return run

    @app.post("/v1/workers/register", response_model=WorkerRecord)
    def register_worker(request: WorkerRegisterRequest) -> WorkerRecord:
        return repo.register_worker(request)

    @app.post("/v1/workers/{worker_id}/heartbeat", response_model=WorkerRecord)
    def heartbeat_worker(worker_id: str) -> WorkerRecord:
        worker = repo.heartbeat_worker(worker_id)
        if worker is None:
            raise HTTPException(status_code=404, detail="Worker not found")
        return worker

    @app.post("/v1/workers/{worker_id}/lease", response_model=LeaseRunResponse)
    def lease_run(worker_id: str, request: LeaseRunRequest) -> LeaseRunResponse:
        return repo.lease_run(
            worker_id,
            queue_name=request.queue_name,
            project=request.project,
        )

    @app.post("/v1/attempts/{attempt_id}/complete")
    def complete_attempt(
        attempt_id: str,
        request: CompleteAttemptRequest,
    ) -> dict[str, bool]:
        attempt = repo.complete_attempt(attempt_id, request)
        if attempt is None:
            raise HTTPException(status_code=404, detail="Attempt not found")
        return {"ok": cast(bool, attempt is not None)}

    @app.post("/v1/attempts/{attempt_id}", response_model=RunAttemptRecord)
    def update_attempt(
        attempt_id: str,
        request: UpdateAttemptRequest,
    ) -> RunAttemptRecord:
        attempt = repo.update_attempt(attempt_id, request)
        if attempt is None:
            raise HTTPException(status_code=404, detail="Attempt not found")
        return attempt

    @app.post("/v1/attempts/{attempt_id}/events")
    def append_attempt_event(
        attempt_id: str,
        request: AttemptEventRequest,
    ) -> dict[str, bool]:
        repo.append_attempt_event(attempt_id, request)
        return {"ok": True}

    return app
