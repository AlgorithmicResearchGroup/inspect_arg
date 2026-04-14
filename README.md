# Inspect ARG

This is the ARG-maintained fork of Inspect, available at <https://github.com/AlgorithmicResearchGroup/inspect_arg>.

Inspect ARG keeps the core Inspect eval runtime and CLI workflow, but adds a lightweight Postgres-backed control plane for queued remote execution with workers. The goal of this fork is to make Inspect usable as a multi-run, worker-backed evaluation service while preserving compatibility with upstream Inspect as much as possible.

If you are looking for the original project, see upstream Inspect from the [UK AI Security Institute](https://github.com/UKGovernmentBEIS/inspect_ai) and the official documentation at <https://inspect.aisi.org.uk/>.

## How This Fork Differs

- Upstream Inspect is primarily a local eval runner with log viewing.
- Inspect ARG adds `inspect run api` and `inspect run worker` for Postgres-backed queued execution.
- Inspect ARG keeps `inspect eval` and `inspect view` as the main human interface rather than introducing a separate frontend.
- The orchestration layer is intentionally kept outside the core eval internals where possible so the fork can track upstream more easily.

Inspect also includes a collection of over 100 pre-built evaluations ready to run on any model at [Inspect Evals](https://ukgovernmentbeis.github.io/inspect_evals/).

## Install

For normal development:

```bash
git clone https://github.com/AlgorithmicResearchGroup/inspect_arg.git
cd inspect_arg
pip install -e ".[dev]"
```

If you want to use the Postgres-backed control plane as well:

```bash
pip install -e ".[dev,service]"
```

Optionally install pre-commit hooks:

```bash
make hooks
```

Run linting, formatting, and tests:

```bash
make check
make test
```

If you use VS Code, install the recommended extensions for Python, Ruff, and MyPy.

## Two Ways To Run Inspect

### Local

This is the standard Inspect workflow. Set your common options in `.env`, then run evals directly:

```env
OPENAI_API_KEY=...
INSPECT_EVAL_MODEL=openai/gpt-4o
INSPECT_LOG_DIR=./logs
```

```bash
inspect eval examples/hello_world.py@hello_world
inspect view
```

### Docker Compose

If you want Postgres, the API, the worker pool, and the existing Inspect UI to come up together, use Docker Compose:

```bash
make docker-up
```

Or directly:

```bash
docker compose up -d --build
```

That starts:

- `postgres` on `localhost:5432`
- `inspect run api` on `localhost:8010`
- `inspect run worker` using `INSPECT_SERVICE_WORKER_COUNT`
- `inspect view` on `localhost:7575`

Then submit runs from the host:

```bash
inspect eval examples/hello_world.py@hello_world
inspect eval examples/theory_of_mind.py@theory_of_mind
```

Or from inside the API container:

```bash
docker compose exec api inspect eval examples/hello_world.py@hello_world
```

Stop the stack with:

```bash
make docker-down
```

### Remote Workers

This repo also includes a minimal control plane for queueing runs in Postgres and executing them with one or more workers. The important part is that the human interface stays close to normal Inspect:

- submit with `inspect eval`
- view results with `inspect view`
- run the API with `inspect run api`
- run workers with `inspect run worker`

Use a repo-root `.env` like this:

```env
OPENAI_API_KEY=...

INSPECT_EVAL_MODEL=openai/gpt-4o
INSPECT_SERVER_URL=http://127.0.0.1:8010
INSPECT_SERVER_PROJECT=demo
INSPECT_RUN_OWNER=research
INSPECT_RUN_SUBMITTED_BY=arg-local

INSPECT_LOG_DIR=./.inspect-logs
INSPECT_SERVICE_DATABASE_URL=postgresql:///inspect_service_dev
INSPECT_SERVICE_WORK_ROOT=./.inspect-service
INSPECT_SERVICE_WORKER_COUNT=2
INSPECT_SERVICE_WORKER_NAME_PREFIX=worker
```

Create the database once:

```bash
createdb inspect_service_dev
```

Start the control plane:

```bash
inspect run api
```

Start the local worker pool:

```bash
inspect run worker
```

With `INSPECT_SERVICE_WORKER_COUNT=2`, that single command starts two local workers automatically.

Start the existing Inspect web UI:

```bash
inspect view
```

Submit runs with the normal CLI:

```bash
inspect eval examples/hello_world.py@hello_world
inspect eval examples/theory_of_mind.py@theory_of_mind
```

Optional run metadata:

- `INSPECT_RUN_OWNER` sets the top-level run owner.
- `INSPECT_RUN_SUBMITTED_BY` sets who submitted the run.
- `--created-from` overrides the origin label for a run.
- `--tags` are stored both in the eval spec and at the top-level run record for inspection.

Inspect the queue from the CLI:

```bash
inspect run list
inspect run show <run-id>
inspect run logs <run-id>
inspect run tail <run-id>
inspect run cancel <run-id>
```

Notes:

- `inspect view` reads from `INSPECT_LOG_DIR`, so workers that should appear in one UI need to share that log location.
- `docker compose up --build` uses the same control-plane workflow, but starts Postgres, the API, workers, and the viewer together.
- On one machine, a local directory like `./.inspect-logs` is enough.
- On multiple machines, point `INSPECT_LOG_DIR` at shared storage.
- `INSPECT_SERVICE_WORKER_COUNT` controls how many local worker processes the pool starts.
- `INSPECT_SERVICE_WORKER_NAME_PREFIX` controls the generated worker names.
- The current worker model is intentionally small and pragmatic: one leased run per worker process by default.

## Examples

Run a simple example:

```bash
inspect eval examples/hello_world.py@hello_world
```

Run a larger example:

```bash
inspect eval examples/theory_of_mind.py@theory_of_mind
```

## Frontend Development

The web UI lives in the git submodule at `src/inspect_ai/_view/ts-mono/`. These steps are only needed if you plan to work on the TypeScript/React frontend.

Initialize the submodule and install dependencies using the [one-time setup guide](src/inspect_ai/_view/ts-mono/docs/submodule-guide.md#one-time-setup).

## Documentation

To work on the Inspect documentation, install the docs dependencies and build with Quarto:

```bash
pip install -e ".[doc]"
cd docs
quarto render
```

For iterative docs work, using the Quarto VS Code extension is recommended.
