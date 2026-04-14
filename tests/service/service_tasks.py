from __future__ import annotations

import anyio

from inspect_ai import Task, task
from inspect_ai.dataset import Sample
from inspect_ai.scorer import includes
from inspect_ai.solver import Generate, TaskState, solver


@solver
def sleep_before_generate(seconds: float):
    async def solve(state: TaskState, generate: Generate):
        await anyio.sleep(seconds)
        return await generate(state)

    return solve


@task
def slow_service_task(seconds: float = 2.0, label: str = "slow") -> Task:
    return Task(
        dataset=[Sample(input="What is 1+1?", target="2")],
        solver=[sleep_before_generate(seconds)],
        scorer=includes(),
        metadata={"label": label},
        name=f"slow-{label}",
    )
