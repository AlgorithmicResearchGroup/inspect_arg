import os
from pathlib import Path

import pytest
from click import ClickException

from inspect_ai._cli.run import (
    _artifact_file_path,
    _artifact_paths,
    _latest_artifact_path,
    _read_last_lines,
    _resolve_api_bind,
    _resolve_worker_names,
)
from inspect_ai_service.schemas import RunArtifactRecord, RunRecord, RunSpec


def test_resolve_api_bind_defaults() -> None:
    assert _resolve_api_bind(host=None, port=None, server_url=None) == (
        "127.0.0.1",
        8000,
    )


def test_resolve_api_bind_uses_server_url() -> None:
    assert _resolve_api_bind(
        host=None,
        port=None,
        server_url="http://127.0.0.1:8010",
    ) == ("127.0.0.1", 8010)


def test_resolve_api_bind_prefers_explicit_flags() -> None:
    assert _resolve_api_bind(
        host="0.0.0.0",
        port=9000,
        server_url="http://127.0.0.1:8010",
    ) == ("0.0.0.0", 9000)


def test_resolve_worker_names_uses_explicit_name() -> None:
    assert _resolve_worker_names(name="worker-a", count=1, name_prefix=None) == [
        "worker-a"
    ]


def test_resolve_worker_names_uses_prefix_and_count() -> None:
    assert _resolve_worker_names(name=None, count=3, name_prefix="pool") == [
        "pool-1",
        "pool-2",
        "pool-3",
    ]


def test_resolve_worker_names_uses_default_prefix() -> None:
    assert _resolve_worker_names(name=None, count=2, name_prefix=None) == [
        "worker-1",
        "worker-2",
    ]


def test_resolve_worker_names_rejects_name_with_pool_count() -> None:
    with pytest.raises(ClickException):
        _resolve_worker_names(name="worker-a", count=2, name_prefix=None)


def test_artifact_file_path_handles_file_uri() -> None:
    artifact = RunArtifactRecord(kind="worker.stdout", uri="file:///tmp/stdout.txt")
    assert _artifact_file_path(artifact) == Path("/tmp/stdout.txt")


def test_artifact_paths_filters_by_kind() -> None:
    run = RunRecord(
        id="run-1",
        project="demo",
        queue_name="default",
        priority=0,
        status="queued",
        spec=RunSpec(tasks=["task.py@task"]),
        artifacts=[
            RunArtifactRecord(kind="worker.stdout", uri="file:///tmp/stdout.txt"),
            RunArtifactRecord(kind="worker.stderr", uri="file:///tmp/stderr.txt"),
        ],
    )
    assert _artifact_paths(run, "worker.stdout") == [Path("/tmp/stdout.txt")]


def test_latest_artifact_path_uses_mtime(tmp_path: Path) -> None:
    older = tmp_path / "older.txt"
    newer = tmp_path / "newer.txt"
    older.write_text("older", encoding="utf-8")
    newer.write_text("newer", encoding="utf-8")
    os.utime(older, (1, 1))
    os.utime(newer, (2, 2))

    run = RunRecord(
        id="run-1",
        project="demo",
        queue_name="default",
        priority=0,
        status="running",
        spec=RunSpec(tasks=["task.py@task"]),
        artifacts=[
            RunArtifactRecord(kind="worker.stdout", uri=older.as_uri()),
            RunArtifactRecord(kind="worker.stdout", uri=newer.as_uri()),
        ],
    )
    assert _latest_artifact_path(run, "worker.stdout") == newer


def test_read_last_lines_returns_tail(tmp_path: Path) -> None:
    path = tmp_path / "stdout.txt"
    path.write_text("a\nb\nc\n", encoding="utf-8")
    assert _read_last_lines(path, 2) == "b\nc"
