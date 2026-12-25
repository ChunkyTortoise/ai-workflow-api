"""Execute a run's steps and record them. Shared by the API routes and the worker."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import WorkflowRun, WorkflowStep
from app.services.workflow_engine import StepResult, WorkflowDefinition, WorkflowEngine

StepCallback = Callable[[str, int, int, StepResult], Awaitable[None]]


async def execute_run(
    db: AsyncSession,
    run: WorkflowRun,
    definition: WorkflowDefinition,
    trigger_data: dict[str, Any],
    on_step_saved: StepCallback | None = None,
) -> None:
    """Execute every step, committing each result, then set the run's final status.

    The caller commits the final status.
    """

    async def save_step(step_id: str, completed: int, total: int, result: StepResult) -> None:
        now = datetime.now(UTC)
        db.add(
            WorkflowStep(
                run_id=run.id,
                step_id=step_id,
                node_type=result.node_type,
                status=result.status,
                output_data=result.output,
                error_message=result.error,
                started_at=now,
                completed_at=now,
            )
        )
        run.steps_completed = completed
        await db.commit()
        if on_step_saved:
            await on_step_saved(step_id, completed, total, result)

    results = await WorkflowEngine().execute_workflow(definition, trigger_data, save_step)

    failed = next((r for r in results if r.status == "failed"), None)
    run.status = "failed" if failed else "completed"
    if failed:
        run.error_message = f"Step '{failed.step_id}' failed: {failed.error}"
    run.completed_at = datetime.now(UTC)
