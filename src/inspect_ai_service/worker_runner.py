from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import click

from inspect_ai import Epochs, eval, eval_set
from inspect_ai.model import (
    BatchConfig,
    CachePolicy,
    GenerateConfig,
    ImageOutput,
    ResponseSchema,
    get_model,
)
from inspect_ai.solver import SolverSpec

from .schemas import RunSpec


def materialize_model_roles(model_roles: dict[str, Any]) -> dict[str, Any]:
    """Materialize model role configs into values accepted by Inspect."""
    resolved: dict[str, Any] = {}
    for role_name, value in model_roles.items():
        if isinstance(value, dict):
            model_name = value.get("model")
            model_args = value.get("model_args", {})
            config_args = {
                key: config_value
                for key, config_value in value.items()
                if key not in {"model", "model_args"}
            }
            resolved[role_name] = get_model(
                model_name,
                config=GenerateConfig(**config_args),
                **model_args,
            )
        else:
            resolved[role_name] = value
    return resolved


def build_eval_kwargs(spec: RunSpec, log_dir: str) -> dict[str, Any]:
    """Build kwargs for public Inspect eval entrypoints."""
    eval_options = dict(spec.eval_options)
    epochs = eval_options.get("epochs")
    if isinstance(epochs, dict):
        eval_options["epochs"] = Epochs(
            epochs["epochs"],
            epochs.get("reducers"),
        )

    generate_config = dict(spec.generate_config)
    cache = generate_config.get("cache")
    if isinstance(cache, dict):
        generate_config["cache"] = CachePolicy.model_validate(cache)

    batch = generate_config.get("batch")
    if isinstance(batch, dict):
        generate_config["batch"] = BatchConfig.model_validate(batch)

    response_schema = generate_config.get("response_schema")
    if isinstance(response_schema, dict):
        generate_config["response_schema"] = ResponseSchema.model_validate(
            response_schema
        )

    modalities = generate_config.get("modalities")
    if isinstance(modalities, list):
        generate_config["modalities"] = [
            ImageOutput.model_validate(modality)
            if isinstance(modality, dict)
            else modality
            for modality in modalities
        ]

    kwargs: dict[str, Any] = {
        "tasks": spec.tasks,
        "model": spec.model,
        "model_base_url": spec.model_base_url,
        "model_args": spec.model_args,
        "model_roles": (
            materialize_model_roles(spec.model_roles) if spec.model_roles else None
        ),
        "task_args": spec.task_args,
        "tags": spec.tags or None,
        "metadata": spec.metadata or None,
        "sandbox": spec.sandbox,
        "log_dir": log_dir,
    }
    if spec.solver:
        kwargs["solver"] = SolverSpec(spec.solver, spec.solver_args, spec.solver_args)
    kwargs.update(eval_options)
    kwargs.update(generate_config)
    return {key: value for key, value in kwargs.items() if value is not None}


@click.command("worker-runner")
@click.option("--spec-file", required=True, type=click.Path(exists=True, dir_okay=False))
@click.option("--log-dir", required=True, type=click.Path(file_okay=False))
def main(spec_file: str, log_dir: str) -> None:
    """Execute a run spec using public Inspect Python APIs."""
    spec = RunSpec.model_validate(json.loads(Path(spec_file).read_text(encoding="utf-8")))
    kwargs = build_eval_kwargs(spec, log_dir)
    if spec.execution_mode == "eval_set":
        kwargs.update(spec.eval_set_options)
        success, _ = eval_set(**kwargs)
        raise SystemExit(0 if success else 1)
    eval(**kwargs)


if __name__ == "__main__":
    main()
