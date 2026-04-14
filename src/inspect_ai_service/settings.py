from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class ServiceSettings:
    """Runtime settings for the service scaffold."""

    database_url: str | None
    worker_stale_timeout_seconds: int = 300


def load_settings() -> ServiceSettings:
    """Load service settings from environment variables."""
    return ServiceSettings(
        database_url=os.getenv("INSPECT_SERVICE_DATABASE_URL"),
        worker_stale_timeout_seconds=int(
            os.getenv("INSPECT_SERVICE_WORKER_STALE_TIMEOUT", "300")
        ),
    )
