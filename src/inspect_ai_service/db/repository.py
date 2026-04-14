from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Protocol
from uuid import uuid4

from ..schemas import (
    AttemptEventRequest,
    CompleteAttemptRequest,
    LeaseRunResponse,
    RunArtifactRecord,
    RunAttemptRecord,
    RunCreateRequest,
    RunRecord,
    RunStatus,
    UpdateAttemptRequest,
    WorkerRecord,
    WorkerRegisterRequest,
)


def utcnow() -> datetime:
    """Return a timezone-aware current UTC timestamp."""
    return datetime.now(timezone.utc)


class RunRepository(Protocol):
    """Persistence interface for run and worker state."""

    def create_run(self, request: RunCreateRequest) -> RunRecord: ...

    def list_runs(
        self,
        *,
        project: str | None = None,
        status: RunStatus | None = None,
    ) -> list[RunRecord]: ...

    def get_run(self, run_id: str) -> RunRecord | None: ...

    def cancel_run(self, run_id: str) -> RunRecord | None: ...

    def register_worker(self, request: WorkerRegisterRequest) -> WorkerRecord: ...

    def heartbeat_worker(self, worker_id: str) -> WorkerRecord | None: ...

    def lease_run(
        self,
        worker_id: str,
        *,
        queue_name: str | None = None,
        project: str | None = None,
    ) -> LeaseRunResponse: ...

    def complete_attempt(
        self,
        attempt_id: str,
        request: CompleteAttemptRequest,
    ) -> RunAttemptRecord | None: ...

    def update_attempt(
        self,
        attempt_id: str,
        request: UpdateAttemptRequest,
    ) -> RunAttemptRecord | None: ...

    def reap_stale_workers(self) -> int: ...

    def append_attempt_event(
        self,
        attempt_id: str,
        request: AttemptEventRequest,
    ) -> None: ...


class InMemoryRunRepository:
    """Development-only repository implementation."""

    def __init__(self, worker_stale_timeout_seconds: int = 300) -> None:
        self._runs: dict[str, RunRecord] = {}
        self._workers: dict[str, WorkerRecord] = {}
        self.worker_stale_timeout_seconds = worker_stale_timeout_seconds

    def create_run(self, request: RunCreateRequest) -> RunRecord:
        now = utcnow()
        run = RunRecord(
            id=uuid4().hex,
            project=request.project,
            queue_name=request.queue_name,
            priority=request.priority,
            status="queued",
            display_name=request.display_name,
            owner=request.owner,
            submitted_by=request.submitted_by,
            created_from=request.created_from,
            tags=list(request.tags),
            created_at=now,
            updated_at=now,
            spec=request.spec,
        )
        self._runs[run.id] = run
        return run

    def list_runs(
        self,
        *,
        project: str | None = None,
        status: RunStatus | None = None,
    ) -> list[RunRecord]:
        runs = list(self._runs.values())
        if project is not None:
            runs = [run for run in runs if run.project == project]
        if status is not None:
            runs = [run for run in runs if run.status == status]
        return sorted(runs, key=lambda run: run.created_at, reverse=True)

    def get_run(self, run_id: str) -> RunRecord | None:
        return self._runs.get(run_id)

    def cancel_run(self, run_id: str) -> RunRecord | None:
        run = self._runs.get(run_id)
        if run is None:
            return None
        run.status = (
            "cancelled"
            if run.status in {"queued", "pending"}
            else "cancelling"
            if run.status in {"leased", "preparing", "running"}
            else run.status
        )
        run.updated_at = utcnow()
        return run

    def register_worker(self, request: WorkerRegisterRequest) -> WorkerRecord:
        worker = WorkerRecord(
            id=uuid4().hex,
            name=request.name,
            status="online",
            labels=request.labels,
            capabilities=request.capabilities,
            concurrency_limit=request.concurrency_limit,
            last_heartbeat_at=utcnow(),
        )
        self._workers[worker.id] = worker
        return worker

    def heartbeat_worker(self, worker_id: str) -> WorkerRecord | None:
        worker = self._workers.get(worker_id)
        if worker is None:
            return None
        worker.last_heartbeat_at = utcnow()
        return worker

    def lease_run(
        self,
        worker_id: str,
        *,
        queue_name: str | None = None,
        project: str | None = None,
    ) -> LeaseRunResponse:
        self.reap_stale_workers()
        worker = self._workers.get(worker_id)
        if worker is None:
            return LeaseRunResponse()
        if worker.active_attempts >= worker.concurrency_limit:
            return LeaseRunResponse()

        candidates = self.list_runs(project=project, status="queued")
        if queue_name is not None:
            candidates = [run for run in candidates if run.queue_name == queue_name]
        if not candidates:
            return LeaseRunResponse()

        run = sorted(candidates, key=lambda item: (-item.priority, item.created_at))[0]
        run.status = "leased"
        run.updated_at = utcnow()
        attempt = RunAttemptRecord(
            id=uuid4().hex,
            run_id=run.id,
            attempt_number=len(run.attempts) + 1,
            status="leased",
            worker_id=worker_id,
            heartbeat_at=utcnow(),
        )
        run.attempts.append(attempt)
        worker.active_attempts += 1
        worker.last_heartbeat_at = utcnow()
        return LeaseRunResponse(run=run, attempt=attempt)

    def complete_attempt(
        self,
        attempt_id: str,
        request: CompleteAttemptRequest,
    ) -> RunAttemptRecord | None:
        for run in self._runs.values():
            for attempt in run.attempts:
                if attempt.id != attempt_id:
                    continue
                attempt.status = request.status
                attempt.completed_at = utcnow()
                attempt.heartbeat_at = utcnow()
                attempt.log_uri = request.log_uri
                run.status = (
                    "succeeded"
                    if request.status == "succeeded"
                    else "failed"
                    if request.status == "failed"
                    else "cancelled"
                )
                run.updated_at = utcnow()
                run.artifacts.extend(request.artifacts)
                if attempt.worker_id and attempt.worker_id in self._workers:
                    worker = self._workers[attempt.worker_id]
                    worker.active_attempts = max(0, worker.active_attempts - 1)
                    worker.last_heartbeat_at = utcnow()
                return attempt
        return None

    def update_attempt(
        self,
        attempt_id: str,
        request: UpdateAttemptRequest,
    ) -> RunAttemptRecord | None:
        run_status = "preparing" if request.status == "starting" else "running"
        for run in self._runs.values():
            for attempt in run.attempts:
                if attempt.id != attempt_id:
                    continue
                attempt.status = request.status
                attempt.heartbeat_at = utcnow()
                if attempt.started_at is None:
                    attempt.started_at = attempt.heartbeat_at
                run.status = run_status
                run.updated_at = utcnow()
                return attempt
        return None

    def reap_stale_workers(self) -> int:
        cutoff = utcnow() - timedelta(seconds=self.worker_stale_timeout_seconds)
        stale_worker_ids = [
            worker.id
            for worker in self._workers.values()
            if worker.status == "online" and worker.last_heartbeat_at < cutoff
        ]
        if not stale_worker_ids:
            return 0

        now = utcnow()
        for worker_id in stale_worker_ids:
            worker = self._workers[worker_id]
            worker.status = "offline"
            worker.active_attempts = 0

        active_attempt_statuses = {"leased", "starting", "running", "uploading"}
        for run in self._runs.values():
            for attempt in run.attempts:
                if (
                    attempt.worker_id in stale_worker_ids
                    and attempt.status in active_attempt_statuses
                ):
                    attempt.status = "lost"
                    attempt.completed_at = now
                    attempt.heartbeat_at = now
                    if run.status in {"leased", "preparing", "running"}:
                        run.status = "queued"
                        run.updated_at = now
        return len(stale_worker_ids)

    def append_attempt_event(
        self,
        attempt_id: str,
        request: AttemptEventRequest,
    ) -> None:
        return None


class PostgresRunRepository:
    """Postgres-backed repository using psycopg."""

    def __init__(
        self,
        database_url: str,
        worker_stale_timeout_seconds: int = 300,
    ) -> None:
        self.database_url = database_url
        self.worker_stale_timeout_seconds = worker_stale_timeout_seconds
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as ex:  # pragma: no cover - optional dependency
            raise RuntimeError(
                "psycopg is required to use the Postgres run repository."
            ) from ex
        self._psycopg = psycopg
        self._dict_row = dict_row

    @contextmanager
    def connect(self) -> Iterator[Any]:
        with self._psycopg.connect(self.database_url, row_factory=self._dict_row) as conn:
            yield conn

    def initialize(self) -> None:
        schema_path = Path(__file__).with_name("schema.sql")
        with self.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(schema_path.read_text(encoding="utf-8"))
            conn.commit()

    def create_run(self, request: RunCreateRequest) -> RunRecord:
        run = RunRecord(
            id=uuid4().hex,
            project=request.project,
            queue_name=request.queue_name,
            priority=request.priority,
            status="queued",
            display_name=request.display_name,
            owner=request.owner,
            submitted_by=request.submitted_by,
            created_from=request.created_from,
            tags=list(request.tags),
            created_at=utcnow(),
            updated_at=utcnow(),
            spec=request.spec,
        )
        with self.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO runs (
                        id, project, queue_name, priority, status,
                        display_name, owner, submitted_by, created_from, tags_json,
                        created_at, updated_at, spec_json
                    ) VALUES (
                        %(id)s, %(project)s, %(queue_name)s, %(priority)s, %(status)s,
                        %(display_name)s, %(owner)s, %(submitted_by)s, %(created_from)s,
                        %(tags_json)s, %(created_at)s, %(updated_at)s, %(spec_json)s
                    )
                    """,
                    {
                        "id": run.id,
                        "project": run.project,
                        "queue_name": run.queue_name,
                        "priority": run.priority,
                        "status": run.status,
                        "display_name": run.display_name,
                        "owner": run.owner,
                        "submitted_by": run.submitted_by,
                        "created_from": run.created_from,
                        "tags_json": json.dumps(run.tags),
                        "created_at": run.created_at,
                        "updated_at": run.updated_at,
                        "spec_json": run.spec.model_dump_json(),
                    },
                )
            conn.commit()
        return run

    def list_runs(
        self,
        *,
        project: str | None = None,
        status: RunStatus | None = None,
    ) -> list[RunRecord]:
        clauses: list[str] = []
        params: dict[str, Any] = {}
        if project is not None:
            clauses.append("project = %(project)s")
            params["project"] = project
        if status is not None:
            clauses.append("status = %(status)s")
            params["status"] = status
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT *
                    FROM runs
                    {where}
                    ORDER BY priority DESC, created_at ASC
                    """,
                    params,
                )
                rows = cur.fetchall()
        return [self._hydrate_run(row) for row in rows]

    def get_run(self, run_id: str) -> RunRecord | None:
        with self.connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM runs WHERE id = %(run_id)s", {"run_id": run_id})
                row = cur.fetchone()
        return self._hydrate_run(row) if row else None

    def cancel_run(self, run_id: str) -> RunRecord | None:
        with self.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE runs
                    SET status = CASE
                            WHEN status IN ('queued', 'pending') THEN 'cancelled'
                            WHEN status IN ('leased', 'preparing', 'running') THEN 'cancelling'
                            ELSE status
                        END,
                        updated_at = %(updated_at)s
                    WHERE id = %(run_id)s
                    RETURNING *
                    """,
                    {"run_id": run_id, "updated_at": utcnow()},
                )
                row = cur.fetchone()
            conn.commit()
        return self._hydrate_run(row) if row else None

    def register_worker(self, request: WorkerRegisterRequest) -> WorkerRecord:
        worker = WorkerRecord(
            id=uuid4().hex,
            name=request.name,
            status="online",
            last_heartbeat_at=utcnow(),
            labels=request.labels,
            capabilities=request.capabilities,
            concurrency_limit=request.concurrency_limit,
            active_attempts=0,
        )
        with self.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO workers (
                        id, name, status, last_heartbeat_at, labels_json,
                        capabilities_json, concurrency_limit, active_attempts
                    ) VALUES (
                        %(id)s, %(name)s, %(status)s, %(last_heartbeat_at)s,
                        %(labels_json)s, %(capabilities_json)s,
                        %(concurrency_limit)s, %(active_attempts)s
                    )
                    """,
                    {
                        "id": worker.id,
                        "name": worker.name,
                        "status": worker.status,
                        "last_heartbeat_at": worker.last_heartbeat_at,
                        "labels_json": json.dumps(worker.labels),
                        "capabilities_json": json.dumps(worker.capabilities),
                        "concurrency_limit": worker.concurrency_limit,
                        "active_attempts": worker.active_attempts,
                    },
                )
            conn.commit()
        return worker

    def heartbeat_worker(self, worker_id: str) -> WorkerRecord | None:
        with self.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE workers
                    SET last_heartbeat_at = %(ts)s, status = 'online'
                    WHERE id = %(worker_id)s
                    RETURNING *
                    """,
                    {"worker_id": worker_id, "ts": utcnow()},
                )
                row = cur.fetchone()
            conn.commit()
        return self._hydrate_worker(row) if row else None

    def lease_run(
        self,
        worker_id: str,
        *,
        queue_name: str | None = None,
        project: str | None = None,
    ) -> LeaseRunResponse:
        self.reap_stale_workers()
        with self.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT *
                    FROM workers
                    WHERE id = %(worker_id)s
                    FOR UPDATE
                    """,
                    {"worker_id": worker_id},
                )
                worker = cur.fetchone()
                if worker is None:
                    conn.rollback()
                    return LeaseRunResponse()
                if worker["active_attempts"] >= worker["concurrency_limit"]:
                    conn.rollback()
                    return LeaseRunResponse()

                clauses = ["status = 'queued'"]
                params: dict[str, Any] = {"worker_id": worker_id}
                if queue_name is not None:
                    clauses.append("queue_name = %(queue_name)s")
                    params["queue_name"] = queue_name
                if project is not None:
                    clauses.append("project = %(project)s")
                    params["project"] = project

                cur.execute(
                    f"""
                    SELECT *
                    FROM runs
                    WHERE {' AND '.join(clauses)}
                    ORDER BY priority DESC, created_at ASC
                    FOR UPDATE SKIP LOCKED
                    LIMIT 1
                    """,
                    params,
                )
                run_row = cur.fetchone()
                if run_row is None:
                    conn.rollback()
                    return LeaseRunResponse()

                cur.execute(
                    "SELECT COALESCE(MAX(attempt_number), 0) AS attempt_number FROM run_attempts WHERE run_id = %(run_id)s",
                    {"run_id": run_row["id"]},
                )
                attempt_number = int(cur.fetchone()["attempt_number"]) + 1
                attempt = RunAttemptRecord(
                    id=uuid4().hex,
                    run_id=run_row["id"],
                    attempt_number=attempt_number,
                    status="leased",
                    worker_id=worker_id,
                    heartbeat_at=utcnow(),
                )
                cur.execute(
                    """
                    INSERT INTO run_attempts (
                        id, run_id, attempt_number, status, worker_id, heartbeat_at
                    ) VALUES (
                        %(id)s, %(run_id)s, %(attempt_number)s, %(status)s,
                        %(worker_id)s, %(heartbeat_at)s
                    )
                    """,
                    {
                        "id": attempt.id,
                        "run_id": attempt.run_id,
                        "attempt_number": attempt.attempt_number,
                        "status": attempt.status,
                        "worker_id": attempt.worker_id,
                        "heartbeat_at": attempt.heartbeat_at,
                    },
                )
                cur.execute(
                    """
                    UPDATE runs
                    SET status = 'leased', updated_at = %(updated_at)s
                    WHERE id = %(run_id)s
                    """,
                    {"run_id": run_row["id"], "updated_at": utcnow()},
                )
                cur.execute(
                    """
                    UPDATE workers
                    SET active_attempts = active_attempts + 1, last_heartbeat_at = %(ts)s
                    WHERE id = %(worker_id)s
                    """,
                    {"worker_id": worker_id, "ts": utcnow()},
                )
            conn.commit()
        run = self.get_run(run_row["id"])
        return LeaseRunResponse(run=run, attempt=attempt) if run else LeaseRunResponse()

    def complete_attempt(
        self,
        attempt_id: str,
        request: CompleteAttemptRequest,
    ) -> RunAttemptRecord | None:
        terminal_run_status = (
            "succeeded"
            if request.status == "succeeded"
            else "failed"
            if request.status == "failed"
            else "cancelled"
        )
        with self.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE run_attempts
                    SET status = %(status)s,
                        completed_at = %(completed_at)s,
                        heartbeat_at = %(heartbeat_at)s,
                        log_uri = %(log_uri)s
                    WHERE id = %(attempt_id)s
                    RETURNING *
                    """,
                    {
                        "attempt_id": attempt_id,
                        "status": request.status,
                        "completed_at": utcnow(),
                        "heartbeat_at": utcnow(),
                        "log_uri": request.log_uri,
                    },
                )
                attempt_row = cur.fetchone()
                if attempt_row is None:
                    conn.rollback()
                    return None
                cur.execute(
                    """
                    UPDATE runs
                    SET status = %(status)s, updated_at = %(updated_at)s
                    WHERE id = %(run_id)s
                    """,
                    {
                        "run_id": attempt_row["run_id"],
                        "status": terminal_run_status,
                        "updated_at": utcnow(),
                    },
                )
                if attempt_row["worker_id"] is not None:
                    cur.execute(
                        """
                        UPDATE workers
                        SET active_attempts = GREATEST(active_attempts - 1, 0),
                            last_heartbeat_at = %(ts)s
                        WHERE id = %(worker_id)s
                        """,
                        {"worker_id": attempt_row["worker_id"], "ts": utcnow()},
                    )
                for artifact in request.artifacts:
                    cur.execute(
                        """
                        INSERT INTO run_artifacts (
                            id, run_id, attempt_id, kind, uri, content_type, size_bytes
                        ) VALUES (
                            %(id)s, %(run_id)s, %(attempt_id)s, %(kind)s, %(uri)s,
                            %(content_type)s, %(size_bytes)s
                        )
                        """,
                        {
                            "id": uuid4().hex,
                            "run_id": attempt_row["run_id"],
                            "attempt_id": attempt_id,
                            "kind": artifact.kind,
                            "uri": artifact.uri,
                            "content_type": artifact.content_type,
                            "size_bytes": artifact.size_bytes,
                        },
                    )
            conn.commit()
        return self._hydrate_attempt(attempt_row)

    def reap_stale_workers(self) -> int:
        cutoff = utcnow() - timedelta(seconds=self.worker_stale_timeout_seconds)
        now = utcnow()
        active_attempt_statuses = ("leased", "starting", "running", "uploading")
        active_run_statuses = ("leased", "preparing", "running")
        with self.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id
                    FROM workers
                    WHERE status = 'online'
                      AND last_heartbeat_at < %(cutoff)s
                    FOR UPDATE
                    """,
                    {"cutoff": cutoff},
                )
                stale_worker_ids = [row["id"] for row in cur.fetchall()]
                if not stale_worker_ids:
                    conn.rollback()
                    return 0

                cur.execute(
                    """
                    UPDATE workers
                    SET status = 'offline',
                        active_attempts = 0
                    WHERE id = ANY(%(worker_ids)s)
                    """,
                    {"worker_ids": stale_worker_ids},
                )
                cur.execute(
                    """
                    UPDATE run_attempts
                    SET status = 'lost',
                        completed_at = %(completed_at)s,
                        heartbeat_at = %(heartbeat_at)s
                    WHERE worker_id = ANY(%(worker_ids)s)
                      AND status = ANY(%(attempt_statuses)s)
                    RETURNING run_id
                    """,
                    {
                        "worker_ids": stale_worker_ids,
                        "attempt_statuses": list(active_attempt_statuses),
                        "completed_at": now,
                        "heartbeat_at": now,
                    },
                )
                stale_run_ids = list({row["run_id"] for row in cur.fetchall()})
                if stale_run_ids:
                    cur.execute(
                        """
                        UPDATE runs
                        SET status = 'queued',
                            updated_at = %(updated_at)s
                        WHERE id = ANY(%(run_ids)s)
                          AND status = ANY(%(run_statuses)s)
                        """,
                        {
                            "run_ids": stale_run_ids,
                            "run_statuses": list(active_run_statuses),
                            "updated_at": now,
                        },
                    )
            conn.commit()
        return len(stale_worker_ids)

    def update_attempt(
        self,
        attempt_id: str,
        request: UpdateAttemptRequest,
    ) -> RunAttemptRecord | None:
        run_status = "preparing" if request.status == "starting" else "running"
        now = utcnow()
        with self.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE run_attempts
                    SET status = %(status)s,
                        started_at = COALESCE(started_at, %(started_at)s),
                        heartbeat_at = %(heartbeat_at)s
                    WHERE id = %(attempt_id)s
                    RETURNING *
                    """,
                    {
                        "attempt_id": attempt_id,
                        "status": request.status,
                        "started_at": now,
                        "heartbeat_at": now,
                    },
                )
                attempt_row = cur.fetchone()
                if attempt_row is None:
                    conn.rollback()
                    return None
                cur.execute(
                    """
                    UPDATE runs
                    SET status = %(status)s, updated_at = %(updated_at)s
                    WHERE id = %(run_id)s
                    """,
                    {
                        "run_id": attempt_row["run_id"],
                        "status": run_status,
                        "updated_at": now,
                    },
                )
            conn.commit()
        return self._hydrate_attempt(attempt_row)

    def append_attempt_event(
        self,
        attempt_id: str,
        request: AttemptEventRequest,
    ) -> None:
        with self.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT run_id FROM run_attempts WHERE id = %(attempt_id)s",
                    {"attempt_id": attempt_id},
                )
                attempt = cur.fetchone()
                if attempt is None:
                    conn.rollback()
                    return
                cur.execute(
                    "SELECT COALESCE(MAX(seq), 0) AS seq FROM run_events WHERE attempt_id = %(attempt_id)s",
                    {"attempt_id": attempt_id},
                )
                seq = int(cur.fetchone()["seq"]) + 1
                cur.execute(
                    """
                    INSERT INTO run_events (
                        id, run_id, attempt_id, seq, ts, event_type, payload_json
                    ) VALUES (
                        %(id)s, %(run_id)s, %(attempt_id)s, %(seq)s, %(ts)s,
                        %(event_type)s, %(payload_json)s
                    )
                    """,
                    {
                        "id": uuid4().hex,
                        "run_id": attempt["run_id"],
                        "attempt_id": attempt_id,
                        "seq": seq,
                        "ts": utcnow(),
                        "event_type": request.event_type,
                        "payload_json": json.dumps(request.payload),
                    },
                )
            conn.commit()

    def _hydrate_run(self, row: dict[str, Any]) -> RunRecord:
        run_id = row["id"]
        with self.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM run_attempts WHERE run_id = %(run_id)s ORDER BY attempt_number ASC",
                    {"run_id": run_id},
                )
                attempts = [self._hydrate_attempt(r) for r in cur.fetchall()]
                cur.execute(
                    "SELECT * FROM run_artifacts WHERE run_id = %(run_id)s ORDER BY kind ASC, uri ASC",
                    {"run_id": run_id},
                )
                artifacts = [self._hydrate_artifact(r) for r in cur.fetchall()]
        return RunRecord(
            id=row["id"],
            project=row["project"],
            queue_name=row["queue_name"],
            priority=row["priority"],
            status=row["status"],
            display_name=row["display_name"],
            owner=row.get("owner"),
            submitted_by=row.get("submitted_by"),
            created_from=row.get("created_from"),
            tags=json.loads(row["tags_json"]) if row.get("tags_json") else [],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            spec=self._parse_spec(row["spec_json"]),
            attempts=attempts,
            artifacts=artifacts,
        )

    def _hydrate_worker(self, row: dict[str, Any]) -> WorkerRecord:
        return WorkerRecord(
            id=row["id"],
            name=row["name"],
            status=row["status"],
            last_heartbeat_at=row["last_heartbeat_at"],
            labels=json.loads(row["labels_json"]),
            capabilities=json.loads(row["capabilities_json"]),
            concurrency_limit=row["concurrency_limit"],
            active_attempts=row["active_attempts"],
        )

    def _hydrate_attempt(self, row: dict[str, Any]) -> RunAttemptRecord:
        return RunAttemptRecord(
            id=row["id"],
            run_id=row["run_id"],
            attempt_number=row["attempt_number"],
            status=row["status"],
            worker_id=row["worker_id"],
            started_at=row["started_at"],
            heartbeat_at=row["heartbeat_at"],
            completed_at=row["completed_at"],
            log_uri=row["log_uri"],
        )

    def _hydrate_artifact(self, row: dict[str, Any]) -> RunArtifactRecord:
        return RunArtifactRecord(
            kind=row["kind"],
            uri=row["uri"],
            content_type=row["content_type"],
            size_bytes=row["size_bytes"],
        )

    @staticmethod
    def _parse_spec(spec_json: str | dict[str, Any]) -> Any:
        from ..schemas import RunSpec

        if isinstance(spec_json, str):
            return RunSpec.model_validate_json(spec_json)
        return RunSpec.model_validate(spec_json)
