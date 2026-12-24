"""Redelivered and failed jobs must not repeat finished work or leave a run stuck."""
from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import sessionmaker

import worker.worker as w
from app.config import settings
from app.models import WorkflowRun, WorkflowStep
from app.services.workflow_engine import WorkflowEngine

YAML = """
name: recovery
trigger: {type: webhook, path: /triggers/recovery}
steps:
  - {id: receive, type: trigger}
  - {id: tell, type: notify, channel: log, message: hi}
"""
TRIGGER = {"body": {}, "headers": {}}


@pytest.fixture
def sessions(db_engine, monkeypatch):
    factory = sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(w, "async_session", factory)
    return factory


async def make_run(sessions, **fields) -> str:
    async with sessions() as db:
        run = WorkflowRun(workflow_id="wf", trigger_data={}, total_steps=2, **fields)
        db.add(run)
        await db.commit()
        return run.id


async def load(sessions, run_id):
    async with sessions() as db:
        run = (await db.execute(select(WorkflowRun).where(WorkflowRun.id == run_id))).scalar_one()
        rows = await db.execute(select(WorkflowStep).where(WorkflowStep.run_id == run_id))
        return run, list(rows.scalars())


def events(redis) -> list[str]:
    return [json.loads(c.args[1])["type"] for c in redis.publish.await_args_list]


@pytest.mark.parametrize(("status", "event"), [("completed", "run_completed"),
                                               ("failed", "run_failed")])
async def test_finished_run_is_not_executed_again(sessions, status, event):
    run_id = await make_run(sessions, status=status, steps_completed=2)
    redis = AsyncMock()
    result = await w.execute_workflow_job({"redis": redis}, run_id, YAML, TRIGGER)
    run, steps = await load(sessions, run_id)
    assert result["status"] == status
    assert run.status == status
    assert steps == []
    assert events(redis) == [event]


async def test_rerun_after_a_crash_replaces_the_partial_step_records(sessions):
    run_id = await make_run(sessions, status="running", steps_completed=1)
    async with sessions() as db:
        db.add(WorkflowStep(run_id=run_id, step_id="receive", node_type="trigger"))
        await db.commit()
    await w.execute_workflow_job({"redis": AsyncMock()}, run_id, YAML, TRIGGER)
    run, steps = await load(sessions, run_id)
    assert run.status == "completed"
    assert sorted(s.step_id for s in steps) == ["receive", "tell"]


async def test_timed_out_run_is_marked_failed(sessions, monkeypatch):
    async def hang(self, step_config):
        await asyncio.sleep(5)

    monkeypatch.setattr(WorkflowEngine, "execute_step", hang)
    monkeypatch.setattr(settings, "job_timeout_seconds", 0.05)
    run_id = await make_run(sessions, status="queued")
    redis = AsyncMock()
    await w.execute_workflow_job({"redis": redis}, run_id, YAML, TRIGGER)
    run, _ = await load(sessions, run_id)
    assert run.status == "failed"
    assert "0.05" in run.error_message
    assert events(redis)[-1] == "run_failed"


async def test_unexpected_error_marks_the_run_failed(sessions):
    run_id = await make_run(sessions, status="queued")
    redis = AsyncMock()
    await w.execute_workflow_job({"redis": redis}, run_id, "steps: [", TRIGGER)
    run, _ = await load(sessions, run_id)
    assert run.status == "failed"
    assert run.completed_at is not None
    assert events(redis)[-1] == "run_failed"


async def test_cancelled_job_stays_running_so_arq_can_retry_it(sessions, monkeypatch):
    async def cancelled(self, step_config):
        raise asyncio.CancelledError

    monkeypatch.setattr(WorkflowEngine, "execute_step", cancelled)
    run_id = await make_run(sessions, status="queued")
    with pytest.raises(asyncio.CancelledError):
        await w.execute_workflow_job({"redis": AsyncMock()}, run_id, YAML, TRIGGER)
    run, _ = await load(sessions, run_id)
    assert run.status == "running"


def test_arq_timeout_leaves_room_to_record_the_failure():
    assert w.WorkerSettings.job_timeout > settings.job_timeout_seconds
