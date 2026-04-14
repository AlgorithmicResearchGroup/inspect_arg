import json
import os
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import click
from pydantic_core import to_jsonable_python

from inspect_ai_service.api import create_app
from inspect_ai_service.schemas import RunArtifactRecord, RunCreateRequest, RunRecord, RunSpec
from inspect_ai_service.settings import ServiceSettings, load_settings
from inspect_ai_service.worker import ControlPlaneWorker, ControlPlaneWorkerConfig

from .service import (
    INSPECT_SERVER_TOKEN_ENV,
    INSPECT_SERVER_URL_ENV,
    service_client,
)

INSPECT_SERVER_PROJECT_ENV = "INSPECT_SERVER_PROJECT"
INSPECT_SERVICE_DATABASE_URL_ENV = "INSPECT_SERVICE_DATABASE_URL"
INSPECT_SERVICE_WORK_ROOT_ENV = "INSPECT_SERVICE_WORK_ROOT"
INSPECT_SERVICE_WORKER_COUNT_ENV = "INSPECT_SERVICE_WORKER_COUNT"
INSPECT_SERVICE_WORKER_NAME_PREFIX_ENV = "INSPECT_SERVICE_WORKER_NAME_PREFIX"
INSPECT_RUN_OWNER_ENV = "INSPECT_RUN_OWNER"
INSPECT_RUN_SUBMITTED_BY_ENV = "INSPECT_RUN_SUBMITTED_BY"
INSPECT_RUN_CREATED_FROM_ENV = "INSPECT_RUN_CREATED_FROM"
INSPECT_RUN_TAGS_ENV = "INSPECT_RUN_TAGS"


def _resolve_api_bind(
    host: str | None, port: int | None, server_url: str | None
) -> tuple[str, int]:
    resolved_host = host
    resolved_port = port

    if server_url:
        parsed = urlparse(server_url)
        if resolved_host is None and parsed.hostname:
            resolved_host = parsed.hostname
        if resolved_port is None and parsed.port is not None:
            resolved_port = parsed.port

    return resolved_host or "127.0.0.1", resolved_port or 8000


def _resolve_worker_names(
    name: str | None, count: int, name_prefix: str | None
) -> list[str]:
    if count < 1:
        raise click.ClickException("Worker count must be at least 1.")
    if name and count > 1:
        raise click.ClickException(
            "Use either --name for one worker or --count for an auto-named worker pool."
        )
    if name:
        return [name]

    prefix = name_prefix or "worker"
    return [f"{prefix}-{index}" for index in range(1, count + 1)]


def _parse_comma_separated(value: str | None) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()] if value else []


def _artifact_file_path(artifact: RunArtifactRecord) -> Path | None:
    parsed = urlparse(artifact.uri)
    if parsed.scheme != "file":
        return None
    return Path(unquote(parsed.path))


def _artifact_paths(run: RunRecord, kind: str) -> list[Path]:
    paths: list[Path] = []
    for artifact in run.artifacts:
        if artifact.kind != kind:
            continue
        path = _artifact_file_path(artifact)
        if path is not None:
            paths.append(path)
    return paths


def _latest_artifact_path(run: RunRecord, kind: str) -> Path | None:
    paths = [path for path in _artifact_paths(run, kind) if path.exists()]
    if not paths:
        return None
    return max(paths, key=lambda path: path.stat().st_mtime)


def _read_last_lines(path: Path, lines: int) -> str:
    content = path.read_text(encoding="utf-8", errors="replace").splitlines()
    if lines <= 0:
        return ""
    return "\n".join(content[-lines:])


def _run_worker(
    *,
    name: str,
    project: str | None,
    queue_name: str | None,
    work_root: Path,
    viewer_log_dir: Path,
    poll_interval: float,
    heartbeat_interval: float,
    concurrency_limit: int,
    once: bool,
    token: str | None,
    server: str,
) -> None:
    with service_client(server, token=token) as client:
        worker = ControlPlaneWorker(
            client=client,
            config=ControlPlaneWorkerConfig(
                name=name,
                project=project,
                queue_name=queue_name,
                work_root=work_root.resolve(),
                viewer_log_dir=viewer_log_dir.resolve(),
                poll_interval=poll_interval,
                heartbeat_interval=heartbeat_interval,
                concurrency_limit=concurrency_limit,
            ),
        )
        if once:
            worker.poll_once()
        else:
            worker.serve_forever()


def _server_option(required: bool = True) -> Any:
    return click.option(
        "--server",
        required=required,
        envvar=INSPECT_SERVER_URL_ENV,
        show_envvar=True,
        help="Control-plane base URL.",
    )


def _token_option() -> Any:
    return click.option(
        "--token",
        required=False,
        envvar=INSPECT_SERVER_TOKEN_ENV,
        show_envvar=True,
        help="Bearer token used to authenticate with the control plane.",
    )


@click.group("run")
def run_command() -> None:
    """Submit and inspect remote runs."""
    return None


@run_command.command("api")
@click.option(
    "--host",
    default=None,
    type=str,
    help="Bind host. Defaults to INSPECT_SERVER_URL host, else 127.0.0.1.",
)
@click.option(
    "--port",
    default=None,
    type=int,
    help="Bind port. Defaults to INSPECT_SERVER_URL port, else 8000.",
)
@click.option(
    "--database-url",
    type=str,
    envvar=INSPECT_SERVICE_DATABASE_URL_ENV,
    show_envvar=True,
    help="Postgres database URL for the control plane.",
)
def api_command(host: str, port: int, database_url: str | None) -> None:
    """Run the control-plane API server."""
    try:
        import uvicorn
    except ImportError as ex:  # pragma: no cover - optional dependency
        raise click.ClickException(
            "uvicorn is required to run the control-plane API. Install the 'service' extra."
        ) from ex

    settings = (
        ServiceSettings(database_url=database_url)
        if database_url is not None
        else load_settings()
    )
    bind_host, bind_port = _resolve_api_bind(
        host=host,
        port=port,
        server_url=os.getenv(INSPECT_SERVER_URL_ENV),
    )
    uvicorn.run(create_app(settings=settings), host=bind_host, port=bind_port)


@run_command.command("submit")
@click.argument("spec_file", type=click.Path(exists=True, dir_okay=False))
@click.option(
    "--project",
    default="default",
    envvar=INSPECT_SERVER_PROJECT_ENV,
    show_envvar=True,
    help="Project for the submitted run.",
)
@click.option(
    "--owner",
    type=str,
    envvar=INSPECT_RUN_OWNER_ENV,
    show_envvar=True,
    help="Owner associated with the run.",
)
@click.option(
    "--submitted-by",
    type=str,
    envvar=INSPECT_RUN_SUBMITTED_BY_ENV,
    show_envvar=True,
    help="Principal that submitted the run.",
)
@click.option(
    "--created-from",
    type=str,
    envvar=INSPECT_RUN_CREATED_FROM_ENV,
    show_envvar=True,
    help="Origin of the run, e.g. cli, api, automation.",
)
@click.option(
    "--tags",
    type=str,
    envvar=INSPECT_RUN_TAGS_ENV,
    show_envvar=True,
    help="Comma-separated run tags.",
)
@click.option("--display-name", type=str, help="Optional display name for the run.")
@click.option("--queue", "queue_name", default="default", help="Queue name.")
@click.option("--priority", default=0, type=int, help="Queue priority.")
@_token_option()
@_server_option(required=True)
def submit_command(
    spec_file: str,
    project: str,
    owner: str | None,
    submitted_by: str | None,
    created_from: str | None,
    tags: str | None,
    display_name: str | None,
    queue_name: str,
    priority: int,
    token: str | None,
    server: str,
) -> None:
    """Submit a run spec to the remote control plane."""
    payload = json.loads(Path(spec_file).read_text(encoding="utf-8"))
    if "spec" in payload:
        request = RunCreateRequest.model_validate(payload)
    else:
        request = RunCreateRequest(
            project=project,
            owner=owner,
            submitted_by=submitted_by,
            created_from=created_from,
            tags=_parse_comma_separated(tags),
            display_name=display_name,
            queue_name=queue_name,
            priority=priority,
            spec=RunSpec.model_validate(payload),
        )

    with service_client(server, token=token) as client:
        created = client.create_run(request)
    print(created.run.id)


@run_command.command("list")
@click.option(
    "--project",
    type=str,
    envvar=INSPECT_SERVER_PROJECT_ENV,
    show_envvar=True,
    help="Filter by project.",
)
@click.option(
    "--status",
    type=click.Choice(
        ["pending", "queued", "leased", "preparing", "running", "cancelling", "succeeded", "failed", "cancelled"],
        case_sensitive=False,
    ),
    help="Filter by run status.",
)
@click.option("--json", "as_json", is_flag=True, help="Print JSON output.")
@_token_option()
@_server_option(required=True)
def list_command(
    project: str | None,
    status: str | None,
    as_json: bool,
    token: str | None,
    server: str,
) -> None:
    """List remote runs."""
    with service_client(server, token=token) as client:
        runs = client.list_runs(project=project, status=status)

    if as_json:
        print(json.dumps(to_jsonable_python(runs, exclude_none=True), indent=2))
        return

    for run in runs:
        print(
            "\t".join(
                [
                    run.id,
                    run.status,
                    run.project,
                    run.owner or "-",
                    ",".join(run.tags) if run.tags else "-",
                    run.display_name or "-",
                ]
            )
        )


@run_command.command("show")
@click.argument("run_id")
@click.option("--json", "as_json", is_flag=True, help="Print JSON output.")
@_token_option()
@_server_option(required=True)
def show_command(
    run_id: str, as_json: bool, token: str | None, server: str
) -> None:
    """Show a remote run."""
    with service_client(server, token=token) as client:
        run = client.get_run(run_id)

    if as_json:
        print(json.dumps(to_jsonable_python(run, exclude_none=True), indent=2))
    else:
        print(f"id: {run.id}")
        print(f"status: {run.status}")
        print(f"project: {run.project}")
        print(f"owner: {run.owner or '-'}")
        print(f"submitted_by: {run.submitted_by or '-'}")
        print(f"created_from: {run.created_from or '-'}")
        print(f"tags: {', '.join(run.tags) if run.tags else '-'}")
        print(f"queue: {run.queue_name}")
        print(f"priority: {run.priority}")
        print(f"display_name: {run.display_name or '-'}")


@run_command.command("cancel")
@click.argument("run_id")
@_token_option()
@_server_option(required=True)
def cancel_command(run_id: str, token: str | None, server: str) -> None:
    """Cancel a remote run."""
    with service_client(server, token=token) as client:
        run = client.cancel_run(run_id)
    print(f"{run.id}\t{run.status}")


@run_command.command("logs")
@click.argument("run_id")
@click.option(
    "--stream",
    "stream_name",
    type=click.Choice(["all", "stdout", "stderr"], case_sensitive=False),
    default="all",
    show_default=True,
    help="Which worker stream to print.",
)
@_token_option()
@_server_option(required=True)
def logs_command(
    run_id: str,
    stream_name: str,
    token: str | None,
    server: str,
) -> None:
    """Print persisted worker logs for a remote run."""
    with service_client(server, token=token) as client:
        run = client.get_run(run_id)

    kinds = (
        ["worker.stdout", "worker.stderr"]
        if stream_name == "all"
        else [f"worker.{stream_name}"]
    )

    found = False
    for kind in kinds:
        paths = _artifact_paths(run, kind)
        if not paths:
            continue
        found = True
        for path in paths:
            click.echo(f"==> {kind} {path} <==")
            if path.exists():
                click.echo(path.read_text(encoding="utf-8", errors="replace"), nl=False)
            else:
                click.echo("(missing local file)")
            click.echo()

    if not found:
        click.echo("No local worker logs found for this run.")


@run_command.command("tail")
@click.argument("run_id")
@click.option(
    "--stream",
    "stream_name",
    type=click.Choice(["stdout", "stderr"], case_sensitive=False),
    default="stdout",
    show_default=True,
    help="Which worker stream to follow.",
)
@click.option(
    "--lines",
    default=40,
    show_default=True,
    type=int,
    help="Number of trailing lines to print before following.",
)
@click.option(
    "--follow/--no-follow",
    default=True,
    show_default=True,
    help="Continue streaming until the run finishes.",
)
@click.option(
    "--poll-interval",
    default=1.0,
    show_default=True,
    type=float,
    help="Polling interval in seconds while waiting for updates.",
)
@_token_option()
@_server_option(required=True)
def tail_command(
    run_id: str,
    stream_name: str,
    lines: int,
    follow: bool,
    poll_interval: float,
    token: str | None,
    server: str,
) -> None:
    """Tail worker logs for a remote run."""
    artifact_kind = f"worker.{stream_name}"
    terminal_statuses = {"succeeded", "failed", "cancelled"}

    with service_client(server, token=token) as client:
        run = client.get_run(run_id)
        path = _latest_artifact_path(run, artifact_kind)

        while path is None and run.status not in terminal_statuses:
            time.sleep(poll_interval)
            run = client.get_run(run_id)
            path = _latest_artifact_path(run, artifact_kind)

        if path is None:
            raise click.ClickException(
                f"No local {stream_name} log is available for run {run_id}."
            )

        click.echo(f"==> {artifact_kind} {path} <==")
        if path.exists():
            initial = _read_last_lines(path, lines)
            if initial:
                click.echo(initial, nl=not initial.endswith("\n"))

        if not follow:
            return

        last_size = path.stat().st_size if path.exists() else 0
        idle_terminal_polls = 0
        while True:
            if path.exists():
                current_size = path.stat().st_size
                if current_size > last_size:
                    with path.open("r", encoding="utf-8", errors="replace") as handle:
                        handle.seek(last_size)
                        chunk = handle.read()
                    if chunk:
                        click.echo(chunk, nl=not chunk.endswith("\n"))
                    last_size = current_size
                    idle_terminal_polls = 0

            run = client.get_run(run_id)
            if run.status in terminal_statuses:
                idle_terminal_polls += 1
                if idle_terminal_polls >= 2:
                    return
            time.sleep(poll_interval)


@run_command.command("worker")
@click.option(
    "--name",
    required=False,
    help="Worker name. Omit to auto-name from INSPECT_SERVICE_WORKER_NAME_PREFIX.",
)
@click.option(
    "--count",
    default=1,
    show_default=True,
    type=int,
    envvar=INSPECT_SERVICE_WORKER_COUNT_ENV,
    show_envvar=True,
    help="Number of local workers to start with auto-generated names.",
)
@click.option(
    "--name-prefix",
    default=None,
    type=str,
    envvar=INSPECT_SERVICE_WORKER_NAME_PREFIX_ENV,
    show_envvar=True,
    help="Prefix for auto-generated worker names.",
)
@click.option(
    "--project",
    type=str,
    envvar=INSPECT_SERVER_PROJECT_ENV,
    show_envvar=True,
    help="Project filter for leased runs.",
)
@click.option("--queue", "queue_name", type=str, help="Queue filter for leased runs.")
@click.option(
    "--work-root",
    type=click.Path(file_okay=False, path_type=Path),
    default=Path(".inspect-service"),
    show_default=True,
    envvar=INSPECT_SERVICE_WORK_ROOT_ENV,
    show_envvar=True,
    help="Root directory for worker scratch data and logs.",
)
@click.option(
    "--viewer-log-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=Path(".inspect-logs"),
    show_default=True,
    envvar="INSPECT_LOG_DIR",
    show_envvar=True,
    help="Flat log directory for .eval files consumed by inspect view.",
)
@click.option(
    "--poll-interval",
    default=2.0,
    show_default=True,
    type=float,
    help="Seconds to sleep when no runs are available.",
)
@click.option(
    "--heartbeat-interval",
    default=15.0,
    show_default=True,
    type=float,
    help="Seconds between worker heartbeats while a run is executing.",
)
@click.option(
    "--concurrency-limit",
    default=1,
    show_default=True,
    type=int,
    help="Maximum concurrent attempts this worker may lease.",
)
@click.option(
    "--once",
    is_flag=True,
    help="Lease at most one run, execute it, then exit.",
)
@_token_option()
@_server_option(required=True)
def worker_command(
    name: str | None,
    count: int,
    name_prefix: str | None,
    project: str | None,
    queue_name: str | None,
    work_root: Path,
    viewer_log_dir: Path,
    poll_interval: float,
    heartbeat_interval: float,
    concurrency_limit: int,
    once: bool,
    token: str | None,
    server: str,
) -> None:
    """Run a polling worker against the remote control plane."""
    worker_names = _resolve_worker_names(name=name, count=count, name_prefix=name_prefix)

    if len(worker_names) == 1:
        _run_worker(
            name=worker_names[0],
            project=project,
            queue_name=queue_name,
            work_root=work_root,
            viewer_log_dir=viewer_log_dir,
            poll_interval=poll_interval,
            heartbeat_interval=heartbeat_interval,
            concurrency_limit=concurrency_limit,
            once=once,
            token=token,
            server=server,
        )
        return

    threads: list[threading.Thread] = []
    for worker_name in worker_names:
        thread = threading.Thread(
            target=_run_worker,
            kwargs={
                "name": worker_name,
                "project": project,
                "queue_name": queue_name,
                "work_root": work_root,
                "viewer_log_dir": viewer_log_dir,
                "poll_interval": poll_interval,
                "heartbeat_interval": heartbeat_interval,
                "concurrency_limit": concurrency_limit,
                "once": once,
                "token": token,
                "server": server,
            },
            name=worker_name,
            daemon=True,
        )
        thread.start()
        threads.append(thread)

    try:
        while any(thread.is_alive() for thread in threads):
            time.sleep(0.5)
    except KeyboardInterrupt:
        return
