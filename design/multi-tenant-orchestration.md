# Multi-Tenant Orchestration

## Summary

This document proposes a Vivaria-style control plane for Inspect.

The key decision is:

- Keep the existing Inspect runtime as the execution engine for tasks, samples, scoring, sandboxing, logging, and model interaction.
- Add a new distributed control plane around it for job submission, scheduling, worker coordination, tenancy, auth, quotas, and live run state.

This is a new subsystem, not a small refactor.

## Goals

- Allow many users to submit jobs concurrently through a CLI and API.
- Run many jobs in parallel across a worker fleet.
- Support multi-tenant isolation, quotas, and fair scheduling.
- Provide durable job state, retries, cancellation, auditability, and artifact retention.
- Preserve existing Inspect task semantics and log formats where practical.
- Minimize changes to Inspect internals so the orchestration layer can track upstream Inspect releases with low merge cost.
- Support remote live viewing and post-hoc analysis without relying on process-local state.

## Non-Goals

- Replacing the current Inspect task runtime with a new evaluator.
- Rewriting all task, solver, scorer, sandbox, or log code.
- Matching Vivaria feature-for-feature on day one.
- Building a polished web UI before the control plane exists.
- Forking Inspect into a permanently divergent service-specific runtime.

## Compatibility Constraint

The orchestration layer should assume that Inspect will continue to evolve independently.

That implies the following design rule:

- Prefer wrapping Inspect over modifying Inspect.

In practice, the safest model is:

- a control plane that lives outside the eval runtime
- workers that invoke Inspect through stable public surfaces
- narrow compatibility shims only where public surfaces are insufficient

If there is a choice between:

- adding a new scheduler feature by editing deep runtime internals, or
- adding a wrapper around the CLI / Python entrypoints with some duplication

the wrapper should be preferred unless the operational cost is clearly unacceptable.

## Current State

Inspect today is a local-first CLI that executes evals in-process.

- `inspect` is a Click CLI that dispatches directly to local commands: `src/inspect_ai/_cli/main.py`
- `eval_exec()` resolves CLI options and calls `eval()` / `eval_set()` directly: `src/inspect_ai/_cli/eval.py`
- `eval_run()` builds task runs and executes them inside the current process: `src/inspect_ai/_eval/run.py`
- `task_run()` already has strong intra-process concurrency for samples and sample-level work: `src/inspect_ai/_eval/task/run.py`
- Model and generic concurrency limits are abstracted, but the default implementation is process-local and in-memory: `src/inspect_ai/util/_concurrency.py`
- The existing FastAPI server is for viewing logs, not for job orchestration: `src/inspect_ai/_view/fastapi_server.py`
- Realtime log viewing relies on local SQLite sample buffers with optional sync to shared filesystems: `src/inspect_ai/log/_recorders/buffer/database.py`, `docs/log-viewer.qmd`

This means the repo already has:

- A good execution kernel
- Good local concurrency controls
- Good log and artifact primitives
- A viewer

But it does not yet have:

- A durable job database
- A queue / scheduler
- Worker leasing
- Shared cluster-level quota enforcement
- Multi-user authentication and authorization
- A submission API
- A remote CLI mode

## Target Architecture

The target architecture has five major components:

1. Control Plane API
2. Scheduler
3. Worker Fleet
4. Artifact / Event Storage
5. Client Surfaces

This can be implemented either:

1. inside this repo in a clearly separated `_service` package, or
2. as a sibling repo / package that depends on Inspect as a library

From a compatibility perspective, option 2 is cleaner.

If the primary goal is staying close to upstream Inspect, the recommended long-term shape is:

- Inspect remains the runtime dependency
- the orchestration system is a separate package or deployable service
- only a very small compatibility layer, if any, lives in Inspect itself

### 1. Control Plane API

This is the durable system of record.

Responsibilities:

- Authenticate users and service accounts
- Authorize access to orgs, projects, runs, and artifacts
- Accept run submissions from CLI / API
- Validate and normalize run specs
- Persist job, run, attempt, worker, and event metadata
- Expose status, history, logs, and artifact references
- Accept cancel, retry, reprioritize, and admin actions

Suggested implementation:

- New FastAPI app under a new package, for example `src/inspect_ai/_service/`
- Postgres as the primary transactional store
- Alembic for schema migrations
- Pydantic models for API contracts

### 2. Scheduler

The scheduler decides what should run next and where.

Responsibilities:

- Maintain queues per priority / project / capability
- Enforce fair sharing across tenants
- Respect worker capabilities such as:
  - sandbox provider availability
  - GPU requirements
  - Docker availability
  - region / network access
  - provider-specific credentials
- Issue leases to workers
- Detect and recover orphaned work
- Retry failed attempts according to policy

The first version can be DB-backed rather than introducing a separate message broker.

Recommended initial approach:

- Postgres queue tables
- `FOR UPDATE SKIP LOCKED` leasing
- Heartbeat columns with lease expiration
- A lightweight scheduler loop in the API process or a dedicated scheduler process

Later options:

- Redis streams for transient dispatch acceleration
- NATS / Kafka only if scale actually requires it

### 3. Worker Fleet

Workers are long-running processes that lease jobs and execute them.

Responsibilities:

- Poll or receive leased runs
- Materialize job inputs into a working directory
- Launch the Inspect runtime for the run
- Stream structured events back to the control plane
- Upload artifacts and logs
- Heartbeat while work is active
- Support cancellation and graceful shutdown

Important design choice:

- Do not embed all eval execution inside the API server.
- Workers should own execution.

Recommended worker execution model:

- One worker process can manage multiple concurrent attempts
- Each attempt should execute in a subprocess for isolation
- The subprocess uses the existing Inspect runtime with a generated run spec

This preserves existing code paths while keeping the control plane thin.

### 4. Artifact and Event Storage

Split metadata from large artifacts.

Metadata:

- Postgres

Artifacts:

- `.eval` logs
- JSON summaries
- traces
- images
- attachments
- bundled viewer exports if needed

Recommended storage:

- S3 or GCS for artifacts
- Local filesystem only for development

Events:

- First version: append structured run events to Postgres
- Optional fan-out to websocket / SSE subscribers from the API
- Later: move hot event streaming to Redis or NATS if required

### 5. Client Surfaces

There should be three user-facing access patterns:

1. CLI
2. API
3. Viewer / UI

The CLI remains the primary authoring and submission tool.

The viewer can initially remain log-centric, but should evolve to understand service-backed runs rather than only local directories.

## Proposed System Boundaries

### Existing Runtime Boundary

Treat the following as the runtime boundary:

- Task loading and resolution
- Sample execution
- Scoring
- Sandbox orchestration
- Log generation
- Existing trace / transcript behavior

These should remain in the current `inspect_ai._eval`, `solver`, `tool`, `model`, `log`, and `util._sandbox` modules as much as possible.

These modules should be treated as upstream-owned runtime code.

The orchestration project should avoid editing them except for:

- bug fixes that are generally useful outside orchestration
- new public extension points with broad utility
- small lifecycle hooks that can remain stable across releases

### New Control Plane Boundary

New packages should own:

- API contracts
- job submission schema
- persistent run state
- worker registration / leasing
- queueing and scheduling
- tenancy and auth
- cluster-level quotas
- event fan-out
- artifact indexing

Suggested package layout:

```text
src/inspect_ai/_service/
  api/
  auth/
  db/
  scheduler/
  worker/
  artifacts/
  events/
  schemas/
  settings/
```

If implemented out-of-tree, the equivalent layout should exist in the orchestration repo instead.

## Preferred Integration Strategy

The preferred integration order is:

1. Public CLI invocation
2. Public Python API invocation
3. Stable artifact contracts such as `.eval`
4. Small new extension hooks
5. Internal module imports only as a last resort

### 1. Public CLI Invocation

The lowest-maintenance worker model is to invoke Inspect as a subprocess using a generated config/spec.

Advantages:

- closest to supported user workflows
- naturally isolated execution
- minimal coupling to internal Python module structure

Costs:

- less efficient than in-process calls
- some status/event detail may need to be reconstructed from artifacts or wrapper logs

This is the right default for the first production version.

### 2. Public Python API Invocation

If subprocess invocation becomes too limiting, workers can call the public Python API.

This should still avoid depending on private modules unless absolutely necessary.

Good targets:

- top-level `eval()` / `eval_set()` style entrypoints
- documented public log readers/writers

### 3. Stable Artifact Contracts

The orchestration layer should rely heavily on stable outputs rather than deep callbacks:

- `.eval` logs
- stdout/stderr from the worker subprocess
- explicit wrapper-generated metadata files

### 4. Small New Extension Hooks

If Inspect needs changes, they should look like extension seams rather than orchestration logic.

Examples of acceptable additions:

- lifecycle callbacks around task start / task end
- artifact writer abstraction improvements
- cancellation hook improvements
- a stable event sink interface

Examples to avoid:

- embedding queue logic into eval execution
- embedding worker lease logic into runtime code
- making the viewer the source of truth for distributed run state

## Core Data Model

The control plane should have durable relational entities.

### Tenancy

- `users`
- `service_accounts`
- `orgs`
- `projects`
- `project_memberships`
- `api_tokens`

### Run Submission

- `run_submissions`
- `run_specs`
- `run_tags`
- `run_metadata`

### Scheduling and Execution

- `runs`
- `run_attempts`
- `run_queue_entries`
- `workers`
- `worker_heartbeats`
- `worker_capabilities`
- `leases`

### Artifacts and Events

- `run_events`
- `run_artifacts`
- `run_logs`
- `run_metrics`
- `run_costs`

### Policy and Governance

- `quotas`
- `rate_limit_budgets`
- `sandbox_policies`
- `audit_events`

## Minimal Schema Sketch

### `runs`

Fields:

- `id`
- `project_id`
- `submitted_by`
- `created_at`
- `priority`
- `status`
- `display_name`
- `spec_version`
- `spec_json`
- `requested_capabilities_json`
- `queue_name`
- `cancel_requested_at`
- `terminal_at`

Statuses:

- `pending`
- `queued`
- `leased`
- `preparing`
- `running`
- `cancelling`
- `succeeded`
- `failed`
- `cancelled`

### `run_attempts`

Fields:

- `id`
- `run_id`
- `attempt_number`
- `worker_id`
- `status`
- `started_at`
- `heartbeat_at`
- `completed_at`
- `exit_reason`
- `failure_class`
- `failure_message`
- `log_uri`
- `artifact_prefix`

Statuses:

- `leased`
- `starting`
- `running`
- `uploading`
- `succeeded`
- `failed`
- `lost`
- `cancelled`

### `workers`

Fields:

- `id`
- `name`
- `region`
- `status`
- `last_heartbeat_at`
- `concurrency_limit`
- `active_attempts`
- `labels_json`
- `capabilities_json`

### `run_events`

Fields:

- `id`
- `run_id`
- `attempt_id`
- `seq`
- `ts`
- `event_type`
- `payload_json`

This should be append-only.

### `run_artifacts`

Fields:

- `id`
- `run_id`
- `attempt_id`
- `kind`
- `uri`
- `content_type`
- `size_bytes`
- `checksum`

## Run Spec

The control plane needs an explicit run spec independent of ad hoc CLI argument passing.

Recommended structure:

```json
{
  "tasks": ["path-or-registry-ref"],
  "task_args": {},
  "solver": null,
  "solver_args": {},
  "models": ["openai/gpt-5"],
  "model_args": {},
  "model_roles": {},
  "sandbox": null,
  "eval_config": {
    "max_samples": 20,
    "max_tasks": 2,
    "max_sandboxes": 4,
    "retry_on_error": 2
  },
  "generate_config": {
    "max_connections": 10
  },
  "metadata": {},
  "tags": ["experiment-a"]
}
```

Important:

- This spec must be immutable once a run starts.
- CLI and API should both compile down to the same canonical run spec.

## Worker Execution Contract

Each worker attempt should follow this lifecycle:

1. Lease a run attempt from the scheduler
2. Transition attempt to `starting`
3. Materialize working dir and environment
4. Launch Inspect execution subprocess
5. Stream heartbeat and events
6. Upload logs and artifacts
7. Mark terminal status

The subprocess should receive:

- canonical run spec file
- run and attempt IDs
- output artifact target
- event sink configuration
- credential handles or mounted secrets

Recommended default:

- the worker launches `inspect` as a subprocess, not by importing private runtime modules

Recommended fallback:

- only if needed, a thin worker adapter can invoke public Python entrypoints directly

## How the Existing Runtime Fits

### Keep

- `eval()`
- `eval_set()`
- `eval_run()`
- task/sample execution flow
- current `.eval` output
- sandbox APIs
- scoring and metrics logic

### Change

- Prefer no runtime changes for the first working version
- If needed later, add a programmatic entrypoint for service workers that does not assume an interactive CLI
- If needed later, add narrow hooks for event emission to the control plane
- If needed later, add a storage abstraction for logs / artifacts that can target object storage directly
- Ensure cancellation signals propagate cleanly into running tasks and sandboxes

### Avoid

- Shoving scheduler state into the current log files
- Making the view server the source of truth for run state
- Reusing local-only SQLite sample buffers as cluster coordination state
- Importing broad swaths of private runtime modules into the control plane
- Building the scheduler into `inspect_ai._eval`

## Cluster-Wide Concurrency and Quotas

This is the biggest architectural gap from current Inspect.

Today:

- sample concurrency is a local `anyio.Semaphore`
- model connection concurrency is process-local
- subprocess concurrency is process-local

This works for a single machine, but not for a fleet.

### Required Changes

#### 1. Shared Provider Quotas

Need shared limits such as:

- max concurrent OpenAI requests for a project
- max Anthropic TPS budget
- max GPU-backed sandbox count
- max active runs per tenant

#### 2. Shared Scheduler Fairness

Need queue selection that prevents one tenant from starving others.

#### 3. Capability-Aware Dispatch

A run that needs Docker + browser sandbox should not land on a worker that only supports pure-model evals.

### Suggested Implementation

- Keep the existing `ConcurrencySemaphoreRegistry` abstraction
- Add a distributed implementation for worker-wide / cluster-wide scopes
- Do not try to make every inner semaphore globally distributed on day one

Instead:

- enforce cluster-wide concurrency primarily at scheduling time
- keep fine-grained per-process semaphores inside a worker

This avoids unnecessary global lock contention.

## Logging, Events, and Live View

The current viewer model is log-directory oriented.

For service mode, the source of truth should be:

- run metadata in Postgres
- run events in Postgres or a stream
- artifacts in object storage

### Recommended Model

- Workers emit structured events to the control plane
- Workers still write `.eval` logs for compatibility
- The viewer can render:
  - live state from the event API
  - historical detail from `.eval` artifacts

This gives a clean split:

- control plane for live orchestration state
- `.eval` for deep Inspect-native analysis

## API Surface

Recommended initial endpoints:

### Submission

- `POST /v1/runs`
- `POST /v1/runs/validate`

### Listing and Detail

- `GET /v1/runs`
- `GET /v1/runs/{run_id}`
- `GET /v1/runs/{run_id}/attempts`
- `GET /v1/runs/{run_id}/events`
- `GET /v1/runs/{run_id}/artifacts`

### Actions

- `POST /v1/runs/{run_id}/cancel`
- `POST /v1/runs/{run_id}/retry`
- `POST /v1/runs/{run_id}/reprioritize`

### Worker Control

- `POST /v1/workers/register`
- `POST /v1/workers/{worker_id}/heartbeat`
- `POST /v1/workers/{worker_id}/lease`
- `POST /v1/attempts/{attempt_id}/events`
- `POST /v1/attempts/{attempt_id}/complete`

### Streaming

- `GET /v1/runs/{run_id}/events/stream`

SSE is a good first choice. Websockets can come later.

## CLI Changes

The CLI should support both local mode and service mode.

### Principles

- Preserve existing local workflows
- Make remote mode explicit
- Compile CLI input to a canonical run spec

### Recommended Additions

New global option:

- `--server <url>`

New behavior:

- If `--server` is absent, current local execution remains
- If `--server` is present, `inspect eval` submits instead of running locally

### Proposed Commands

- `inspect eval ... --server <url>`
- `inspect run submit ...`
- `inspect run list`
- `inspect run show <id>`
- `inspect run cancel <id>`
- `inspect run retry <id>`
- `inspect run logs <id>`
- `inspect worker start`

### Backward Compatibility

Existing commands should remain usable locally:

- `inspect eval`
- `inspect eval-set`
- `inspect eval-retry`
- `inspect view`

Remote mode can initially focus on `eval`.

## Security Model

Minimum requirements:

- Authenticated users and service accounts
- Project-scoped RBAC
- Secrets never stored in plaintext inside run specs
- Worker credentials separated from user credentials
- Audit logs for submission, cancellation, retry, and admin overrides

Recommended:

- OIDC / OAuth2 for user auth
- PATs for CLI auth
- short-lived worker registration tokens
- secret references in run specs rather than raw values

## Deployment Topology

### Phase 1 Deployment

- 1 API service
- 1 scheduler loop
- N workers
- Postgres
- S3-compatible artifact store

### Phase 2 Deployment

- separate API and scheduler services
- autoscaled workers by capability pool
- dedicated event cache / fan-out tier

### Worker Pools

Likely separate pools:

- pure model eval workers
- Docker sandbox workers
- browser/computer-use workers
- GPU workers

## Failure Handling

The control plane must expect failures.

### Worker Loss

- detect stale `heartbeat_at`
- expire leases
- mark attempts `lost`
- requeue eligible runs

### Run Cancellation

- API marks `cancel_requested_at`
- worker sees cancellation during heartbeat or poll
- worker sends signal to subprocess
- subprocess performs best-effort sandbox cleanup
- attempt becomes `cancelled`

### Artifact Upload Failure

- attempt can finish execution but fail terminalization
- store separate terminalization state if needed
- allow resume/finalize operation

### Partial Logs

- keep existing `.eval` recovery ideas compatible
- do not assume the control plane event stream alone is enough for deep run reconstruction

## Migration Strategy

This should be implemented in slices.

### Phase 0: Service Foundations

- Add Postgres-backed service package
- Define schema and migrations
- Implement canonical run spec
- Add API auth and project model

Exit criteria:

- API can accept and persist a validated run submission

### Phase 1: Remote Submission Without Scheduling Sophistication

- Add `--server`
- Implement `POST /v1/runs`
- Implement `inspect run list/show/cancel`
- Add single worker process that polls DB
- Worker launches Inspect subprocess from run spec
- Avoid direct imports from private runtime modules in this phase

Exit criteria:

- remote CLI submission works end-to-end for one worker

### Phase 2: Durable Run State and Artifacts

- Persist attempts, worker heartbeats, run events, artifact URIs
- Upload `.eval` logs to object storage
- Expose event stream and artifact listing APIs

Exit criteria:

- users can submit, watch, and inspect completed runs remotely

### Phase 3: Multi-Worker Scheduling

- add queue priorities
- add worker capability matching
- add lease expiration and stuck-run recovery
- add retry policies

Exit criteria:

- multiple workers can safely process runs concurrently

### Phase 4: Quotas and Fair Sharing

- per-project active run limits
- provider budget controls
- worker-pool capacity controls
- fair scheduler across tenants

Exit criteria:

- one noisy tenant cannot starve the system

### Phase 5: Viewer / UI Integration

- extend the existing viewer or build a new run-centric surface
- show run history, attempts, events, artifacts, and live state

Exit criteria:

- users no longer need direct filesystem access to inspect remote runs

## Suggested First Implementation Slice

The first slice should be deliberately narrow:

- remote submit
- DB-backed queue
- one worker
- one attempt per run
- object-storage log upload
- polling-based status

Specifically:

1. Define `RunSpec`
2. Implement `POST /v1/runs`
3. Implement worker leasing via Postgres
4. Launch existing Inspect runtime in a subprocess using the public CLI
5. Store terminal state and `.eval` URI
6. Add `inspect run list/show/cancel`

This proves the architecture without prematurely building complex distributed coordination.

## Upgrade Strategy

The orchestration layer should be designed to survive upstream Inspect upgrades with minimal breakage.

### Rules

- Depend on documented/public entrypoints first
- Centralize all Inspect-specific adaptation into one small compatibility module
- Never scatter private imports across the scheduler, API, and worker code
- Treat runtime internals as volatile unless explicitly stabilized

### Recommended Compatibility Layer

Create one adapter module responsible for:

- building the command line or public API invocation
- translating run specs into Inspect-compatible config files
- locating emitted artifacts and logs
- extracting normalized terminal results

Everything else in the control plane should talk to that adapter, not to Inspect internals directly.

### Upgrade Procedure

For each new Inspect release:

1. run orchestration integration tests against the new version
2. update only the compatibility adapter if behavior changed
3. avoid touching scheduler, API, DB, or tenancy code unless the public contract truly changed

This keeps the blast radius of upstream changes small.

## Repo Changes Required

### New Code

- `src/inspect_ai/_service/*`
- DB migrations
- service config and settings
- worker launcher
- API auth

### Modified Existing Code

- CLI to support remote submission mode
- runtime hooks for service event emission
- log / artifact writing path to support object storage targets cleanly
- cancellation plumbing for worker-managed subprocesses

### Deferred

- sophisticated web UI
- broker-based dispatch
- globally distributed inner-loop semaphores

## Main Risks

### 1. Tight Coupling To Local Assumptions

The current runtime has several local-first assumptions:

- local file paths
- local process ownership of semaphores
- local sample buffer DBs
- terminal-oriented task display

These are manageable, but they need explicit service-mode seams.

### 2. Sandbox Complexity

Browser and container workloads will drive the real ops complexity more than simple model-only evals.

Treat worker pools and capability matching as first-class from the beginning.

### 3. Over-Distributing Too Early

Do not start with Kafka, Kubernetes operators, and globally distributed semaphores everywhere.

Postgres + workers + object storage is enough for the first real version.

### 4. Ambiguous Spec Ownership

If CLI parsing and API payloads evolve separately, the system will drift.

There must be one canonical run spec format.

## Recommendation

Build a new orchestration layer around Inspect rather than trying to morph the current log viewer or CLI into the control plane.

The recommended order is:

1. canonical run spec
2. Postgres control plane
3. worker subprocess execution
4. remote CLI
5. multi-worker scheduling
6. quotas and live UI

That path reuses the strongest parts of the current repo and avoids a rewrite of the eval engine.

Given the compatibility constraint, the strongest recommendation is:

- keep orchestration logic out of `inspect_ai._eval`
- run Inspect from workers as an external runtime
- introduce only minimal, broadly useful extension points into Inspect if they become necessary
