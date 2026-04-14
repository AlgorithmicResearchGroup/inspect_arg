[<img width="295" src="https://inspect.aisi.org.uk/images/aisi-logo.svg" />](https://aisi.gov.uk/)

Inspect is a framework for large language model evaluations created by the [UK AI Security Institute](https://aisi.gov.uk/).

It provides the core runtime for authoring and running evals, including prompt engineering, tool use, multi-turn dialog, and model-graded evaluations. This repo now also includes a lightweight Postgres-backed control plane for submitting runs remotely and executing them with one or more workers, while still using the normal `inspect eval` and `inspect view` workflow.

To get started with Inspect itself, see the documentation at <https://inspect.aisi.org.uk/>.

Inspect also includes a collection of over 100 pre-built evaluations ready to run on any model at [Inspect Evals](https://ukgovernmentbeis.github.io/inspect_evals/).

## Install

For normal development:

```bash
git clone https://github.com/UKGovernmentBEIS/inspect_ai.git
cd inspect_ai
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

Inspect the queue from the CLI:

```bash
inspect run list
inspect run show <run-id>
inspect run cancel <run-id>
```

Notes:

- `inspect view` reads from `INSPECT_LOG_DIR`, so workers that should appear in one UI need to share that log location.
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
