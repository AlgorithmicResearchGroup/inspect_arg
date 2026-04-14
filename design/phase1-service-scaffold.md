# Phase 1 Service Scaffold

## Intent

This scaffold establishes a wrapper-first service boundary for remote job submission and worker execution.

The design constraint is:

- keep orchestration logic outside the Inspect eval core
- use public Inspect entrypoints where possible
- localize any compatibility logic into a very small adapter layer

## Package Boundary

The new package is:

`src/inspect_ai_service/`

It is separate from `inspect_ai` even though it ships in the same repo for now.

This is intentional. The goal is to make it straightforward to split the orchestration layer into its own package or repo later without dragging eval internals with it.

## Files

### Schemas and Client

- `src/inspect_ai_service/schemas.py`
- `src/inspect_ai_service/client.py`

These define the Phase 1 run spec, create/list/show/cancel payloads, and the thin HTTP client used by the CLI.

### Worker Compatibility Layer

- `src/inspect_ai_service/adapter.py`
- `src/inspect_ai_service/worker.py`
- `src/inspect_ai_service/worker_runner.py`

These files are the critical compatibility seam.

`worker_runner.py` is the only place where the remote run spec is materialized back into the types needed by Inspect. It calls the public `inspect_ai.eval` / `inspect_ai.eval_set` APIs rather than reaching into `inspect_ai._eval.run` or other deep runtime internals.

### API Scaffold

- `src/inspect_ai_service/api/app.py`

This is a minimal FastAPI scaffold with an in-memory store. It is not the final persistence model. Its job is to lock in the HTTP boundary and response shapes before Postgres-backed storage is introduced.

### DB Shape

- `src/inspect_ai_service/db/schema.sql`

This is a Phase 1 relational sketch only. It gives the project a concrete persistence target without introducing ORM or migration dependencies yet.

### CLI Boundary

- `src/inspect_ai/_cli/run.py`
- `src/inspect_ai/_cli/service.py`
- updates in `src/inspect_ai/_cli/eval.py`

These changes add:

- `inspect run submit`
- `inspect run list`
- `inspect run show`
- `inspect run cancel`
- `inspect eval --server ...`

The important point is that `inspect eval` still runs locally by default. Remote execution is an explicit opt-in boundary.

## What This Does Not Do Yet

- durable Postgres-backed storage
- real worker leasing
- event streaming
- artifact upload management
- auth beyond bearer token plumb-through
- remote log viewing

Those are Phase 2+ concerns.

## Why This Shape

This scaffold prefers:

1. external service package boundary
2. JSON run spec contract
3. subprocess worker isolation
4. public Inspect entrypoints inside the worker runner

over:

1. embedding queueing into `inspect_ai._eval`
2. depending directly on task/sample runtime internals
3. making the existing viewer or sample buffer infrastructure the distributed control plane

## Next Steps

1. Replace the in-memory API store with a Postgres-backed repository.
2. Add a scheduler loop and worker lease protocol.
3. Persist artifacts and `.eval` locations.
4. Add integration tests that exercise remote submit against a fake or local service.
5. Keep the compatibility surface concentrated in `inspect_ai_service.worker_runner`.
