"""ARQ worker for async workflow execution."""
from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

import redis.asyncio as aioredis
from arq.connections import RedisSettings
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.events import publish_event
from app.models import WorkflowRun, WorkflowStep, async_session
from app.services.workflow_engine import WorkflowDefinition, WorkflowEngine

logger = logging.getLogger(__name__)


_TERMINAL_STATUSES = ("completed", "failed")


def _terminal_event(run: WorkflowRun) -> dict[str, Any]:
    return {
        "type": "run_completed" if run.status == "completed" else "run_failed",
        "status": run.status,
        "steps_completed": run.steps_completed,
        "total_steps": run.total_steps,
        "error": run.error_message,
    }


def _summary(run: WorkflowRun) -> dict[str, Any]:
    return {"run_id": run.id, "status": run.status, "steps_completed": run.steps_completed}


async def execute_workflow_job(
    ctx: dict[str, Any],
    run_id: str,
    workflow_yaml: str,
    trigger_data: dict[str, Any],
) -> dict[str, Any]:
    """ARQ job: execute a workflow asynchronously.

    ARQ delivers a job at least once. A finished run is not executed again. A run that
    was interrupted starts over from the first step, so steps can repeat. A timeout or
    an unexpected error marks the run failed; cancellation (worker shutdown) is left
    for ARQ to retry.

    Args:
        ctx: ARQ context with Redis connection.
        run_id: WorkflowRun ID.
        workflow_yaml: Raw YAML content.
        trigger_data: Trigger/webhook data.

    Returns:
        Dict with run status and step count.
    """
    redis: aioredis.Redis = ctx["redis"]

    async with async_session() as db:
        result = await db.execute(select(WorkflowRun).where(WorkflowRun.id == run_id))
        run = result.scalar_one_or_none()
        if not run:
            logger.error("Run %s not found", run_id)
            return {"error": "Run not found"}

        if run.status in _TERMINAL_STATUSES:
            # Redelivered after it finished. Re-send the last event in case the
            # first worker died before publishing it.
            await publish_event(redis, run_id, _terminal_event(run))
            return _summary(run)

        try:
            async with asyncio.timeout(settings.job_timeout_seconds):
                await _run_steps(redis, db, run, workflow_yaml, trigger_data)
        except Exception as e:
            logger.exception("Run %s failed", run_id)
            await db.rollback()
            await db.refresh(run)
            run.status = "failed"
            run.error_message = (
                f"Run exceeded {settings.job_timeout_seconds} seconds"
                if isinstance(e, TimeoutError)
                else f"Run aborted: {type(e).__name__}"
            )

        run.completed_at = datetime.now(UTC)
        await db.commit()
        await publish_event(redis, run_id, _terminal_event(run))
        return _summary(run)


async def _run_steps(
    redis: aioredis.Redis,
    db: AsyncSession,
    run: WorkflowRun,
    workflow_yaml: str,
    trigger_data: dict[str, Any],
) -> None:
    """Run every step, recording and publishing progress. Sets the final status."""
    definition = WorkflowDefinition(workflow_yaml)
    run_id = run.id

    # Drop records left by an interrupted attempt so the run shows only this one.
    await db.execute(delete(WorkflowStep).where(WorkflowStep.run_id == run_id))
    run.status = "running"
    run.steps_completed = 0
    run.started_at = datetime.now(UTC)
    await db.commit()

    await publish_event(redis, run_id, {
        "type": "run_started",
        "status": "running",
        "total_steps": len(definition.steps),
    })

    async def on_step_complete(
        step_id: str, completed: int, total: int, step_result: Any
    ) -> None:
        step_record = WorkflowStep(
            run_id=run_id,
            step_id=step_id,
            node_type=step_result.node_type,
            status=step_result.status,
            output_data=step_result.output,
            error_message=step_result.error,
            started_at=datetime.now(UTC),
            completed_at=datetime.now(UTC),
        )
        db.add(step_record)
        run.steps_completed = completed
        await db.commit()

        await publish_event(redis, run_id, {
            "type": "step_completed",
            "step_id": step_id,
            "node_type": step_result.node_type,
            "status": step_result.status,
            "steps_completed": completed,
            "total_steps": total,
            "progress": int((completed / total) * 100) if total > 0 else 0,
        })

    results = await WorkflowEngine().execute_workflow(definition, trigger_data, on_step_complete)

    failed_steps = [r for r in results if r.status == "failed"]
    run.status = "failed" if failed_steps else "completed"
    if failed_steps:
        run.error_message = (
            f"Step '{failed_steps[0].step_id}' failed: {failed_steps[0].error}"
        )


async def startup(ctx: dict[str, Any]) -> None:
    """ARQ worker startup."""
    ctx["redis"] = aioredis.from_url(settings.redis_url)
    logger.info("Worker started")


async def shutdown(ctx: dict[str, Any]) -> None:
    """ARQ worker shutdown."""
    redis = ctx.get("redis")
    if redis:
        await redis.close()
    logger.info("Worker shut down")


class WorkerSettings:
    """ARQ worker configuration."""

    functions = [execute_workflow_job]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    max_jobs = settings.worker_max_jobs
    # The job enforces its own timeout and records the failure; ARQ's is the backstop.
    job_timeout = settings.job_timeout_seconds + 30
