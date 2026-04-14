import pytest
from click import ClickException

from inspect_ai._cli.run import _resolve_api_bind, _resolve_worker_names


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
