from __future__ import annotations

from typing import Any

import httpx

from .schemas import (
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


class InspectServiceError(RuntimeError):
    """Error raised for control-plane request failures."""


class InspectServiceClient:
    """Thin HTTP client for the orchestration control plane."""

    def __init__(
        self,
        base_url: str,
        token: str | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        headers: dict[str, str] = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=timeout,
            headers=headers,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "InspectServiceClient":
        return self

    def __exit__(self, *excinfo: Any) -> None:
        self.close()

    def create_run(self, request: RunCreateRequest) -> RunCreateResponse:
        response = self._client.post("/v1/runs", json=request.model_dump(mode="json"))
        return RunCreateResponse.model_validate(self._validate_response(response))

    def list_runs(
        self,
        *,
        project: str | None = None,
        status: RunStatus | None = None,
    ) -> list[RunRecord]:
        params: dict[str, str] = {}
        if project is not None:
            params["project"] = project
        if status is not None:
            params["status"] = status
        response = self._client.get("/v1/runs", params=params)
        payload = self._validate_response(response)
        return [RunRecord.model_validate(run) for run in payload]

    def get_run(self, run_id: str) -> RunRecord:
        response = self._client.get(f"/v1/runs/{run_id}")
        return RunRecord.model_validate(self._validate_response(response))

    def cancel_run(self, run_id: str) -> RunRecord:
        response = self._client.post(f"/v1/runs/{run_id}/cancel")
        return RunRecord.model_validate(self._validate_response(response))

    def register_worker(self, request: WorkerRegisterRequest) -> WorkerRecord:
        response = self._client.post(
            "/v1/workers/register",
            json=request.model_dump(mode="json"),
        )
        return WorkerRecord.model_validate(self._validate_response(response))

    def heartbeat_worker(self, worker_id: str) -> WorkerRecord:
        response = self._client.post(f"/v1/workers/{worker_id}/heartbeat")
        return WorkerRecord.model_validate(self._validate_response(response))

    def lease_run(
        self,
        worker_id: str,
        request: LeaseRunRequest,
    ) -> LeaseRunResponse:
        response = self._client.post(
            f"/v1/workers/{worker_id}/lease",
            json=request.model_dump(mode="json"),
        )
        return LeaseRunResponse.model_validate(self._validate_response(response))

    def update_attempt(
        self,
        attempt_id: str,
        request: UpdateAttemptRequest,
    ) -> RunAttemptRecord:
        response = self._client.post(
            f"/v1/attempts/{attempt_id}",
            json=request.model_dump(mode="json"),
        )
        return RunAttemptRecord.model_validate(self._validate_response(response))

    def complete_attempt(
        self,
        attempt_id: str,
        request: CompleteAttemptRequest,
    ) -> None:
        response = self._client.post(
            f"/v1/attempts/{attempt_id}/complete",
            json=request.model_dump(mode="json"),
        )
        self._validate_response(response)

    def append_attempt_event(
        self,
        attempt_id: str,
        request: AttemptEventRequest,
    ) -> None:
        response = self._client.post(
            f"/v1/attempts/{attempt_id}/events",
            json=request.model_dump(mode="json"),
        )
        self._validate_response(response)

    def _validate_response(self, response: httpx.Response) -> Any:
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as ex:
            detail = response.text.strip()
            raise InspectServiceError(
                f"Service request failed with status {response.status_code}: {detail}"
            ) from ex
        return response.json()
