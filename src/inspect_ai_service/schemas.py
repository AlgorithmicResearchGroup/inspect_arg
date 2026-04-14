from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

RunStatus = Literal[
    "pending",
    "queued",
    "leased",
    "preparing",
    "running",
    "cancelling",
    "succeeded",
    "failed",
    "cancelled",
]

AttemptStatus = Literal[
    "leased",
    "starting",
    "running",
    "uploading",
    "succeeded",
    "failed",
    "lost",
    "cancelled",
]


class RunSpec(BaseModel):
    """Canonical run specification for remote execution."""

    execution_mode: Literal["eval", "eval_set"] = Field(default="eval")
    tasks: list[str] = Field(default_factory=list)
    task_args: dict[str, Any] = Field(default_factory=dict)
    solver: str | None = None
    solver_args: dict[str, Any] = Field(default_factory=dict)
    model: str | None = None
    model_base_url: str | None = None
    model_args: dict[str, Any] = Field(default_factory=dict)
    model_roles: dict[str, Any] = Field(default_factory=dict)
    sandbox: str | None = None
    tags: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    eval_options: dict[str, Any] = Field(default_factory=dict)
    generate_config: dict[str, Any] = Field(default_factory=dict)
    eval_set_options: dict[str, Any] = Field(default_factory=dict)


class RunCreateRequest(BaseModel):
    """Create-run request accepted by the control plane."""

    project: str = Field(default="default")
    display_name: str | None = None
    owner: str | None = None
    submitted_by: str | None = None
    created_from: str | None = None
    tags: list[str] = Field(default_factory=list)
    queue_name: str = Field(default="default")
    priority: int = Field(default=0)
    idempotency_key: str | None = None
    spec: RunSpec


class RunArtifactRecord(BaseModel):
    """Artifact metadata associated with a run."""

    kind: str
    uri: str
    content_type: str | None = None
    size_bytes: int | None = None


class RunAttemptRecord(BaseModel):
    """Execution attempt record."""

    id: str
    run_id: str
    attempt_number: int
    status: AttemptStatus
    worker_id: str | None = None
    started_at: datetime | None = None
    heartbeat_at: datetime | None = None
    completed_at: datetime | None = None
    log_uri: str | None = None


class RunRecord(BaseModel):
    """Persisted run state returned by the service."""

    id: str
    project: str
    queue_name: str
    priority: int
    status: RunStatus
    display_name: str | None = None
    owner: str | None = None
    submitted_by: str | None = None
    created_from: str | None = None
    tags: list[str] = Field(default_factory=list)
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
    )
    spec: RunSpec
    attempts: list[RunAttemptRecord] = Field(default_factory=list)
    artifacts: list[RunArtifactRecord] = Field(default_factory=list)


class RunCreateResponse(BaseModel):
    """Response returned when a run is created."""

    run: RunRecord


class WorkerRegisterRequest(BaseModel):
    """Worker registration request."""

    name: str
    labels: dict[str, Any] = Field(default_factory=dict)
    capabilities: dict[str, Any] = Field(default_factory=dict)
    concurrency_limit: int = Field(default=1)


class WorkerRecord(BaseModel):
    """Registered worker state."""

    id: str
    name: str
    status: Literal["online", "offline", "draining"]
    last_heartbeat_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
    )
    labels: dict[str, Any] = Field(default_factory=dict)
    capabilities: dict[str, Any] = Field(default_factory=dict)
    concurrency_limit: int = Field(default=1)
    active_attempts: int = Field(default=0)


class LeaseRunRequest(BaseModel):
    """Lease request from a worker."""

    queue_name: str | None = None
    project: str | None = None


class LeaseRunResponse(BaseModel):
    """Response to a worker lease request."""

    run: RunRecord | None = None
    attempt: RunAttemptRecord | None = None


class CompleteAttemptRequest(BaseModel):
    """Terminal update for a leased attempt."""

    status: Literal["succeeded", "failed", "cancelled"]
    log_uri: str | None = None
    artifacts: list[RunArtifactRecord] = Field(default_factory=list)


class UpdateAttemptRequest(BaseModel):
    """Non-terminal status update for a leased attempt."""

    status: Literal["starting", "running", "uploading"]


class AttemptEventRequest(BaseModel):
    """Structured event emitted by a worker."""

    event_type: str
    payload: dict[str, Any] = Field(default_factory=dict)
