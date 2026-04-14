from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path

from .schemas import RunSpec


@dataclass
class PreparedRun:
    """Prepared filesystem inputs for a worker execution."""

    spec_path: Path
    log_dir: Path


class InspectRunAdapter:
    """Prepare run specs and build subprocess commands for Inspect execution."""

    def prepare_run(self, spec: RunSpec, work_dir: Path, log_dir: Path) -> PreparedRun:
        work_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        spec_path = work_dir / "run-spec.json"
        spec_path.write_text(spec.model_dump_json(indent=2), encoding="utf-8")
        return PreparedRun(spec_path=spec_path, log_dir=log_dir)

    def build_command(self, prepared: PreparedRun) -> list[str]:
        return [
            sys.executable,
            "-m",
            "inspect_ai_service.worker_runner",
            "--spec-file",
            prepared.spec_path.as_posix(),
            "--log-dir",
            prepared.log_dir.as_posix(),
        ]

    @staticmethod
    def read_spec(spec_path: Path) -> RunSpec:
        return RunSpec.model_validate(json.loads(spec_path.read_text(encoding="utf-8")))
