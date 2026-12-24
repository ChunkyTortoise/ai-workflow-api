"""The built-in LLM workflows route on what the model returned, and fail when it does not."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services.claude_client import ClaudeClient
from app.services.workflow_engine import WorkflowDefinition, WorkflowEngine

WORKFLOWS = Path(__file__).resolve().parent.parent / "workflows"


def fake_model(monkeypatch, content: str, error: str | None = None) -> None:
    async def complete(self, **kwargs):
        result = {"content": content, "usage": {}, "model": kwargs["model"]}
        if error:
            result["error"] = error
        return result

    monkeypatch.setattr(ClaudeClient, "complete", complete)


async def run(name: str):
    definition = WorkflowDefinition((WORKFLOWS / f"{name}.yaml").read_text())
    results = await WorkflowEngine().execute_workflow(definition, {"body": {}, "headers": {}})
    return {r.step_id: r for r in results}


@pytest.mark.parametrize(
    ("score", "taken", "skipped"),
    [(9, "notify_sales", "send_nurture"), (3, "send_nurture", "notify_sales")],
)
async def test_lead_qualification_routes_on_the_score(monkeypatch, score, taken, skipped):
    fake_model(monkeypatch, json.dumps({"score": score, "summary": "Acme, 40 seats"}))
    steps = await run("lead_qualification")
    assert steps[taken].status == "completed"
    assert steps[skipped].status == "skipped"
    if taken == "notify_sales":
        assert steps[taken].output["message"] == (
            "New qualified lead (score: 9): Acme, 40 seats"
        )


@pytest.mark.parametrize(
    ("priority", "taken", "skipped"),
    [(1, "escalate", "route_normal"), (4, "route_normal", "escalate")],
)
async def test_support_triage_routes_on_the_priority(monkeypatch, priority, taken, skipped):
    reply = {"priority": priority, "category": "billing", "summary": "s",
             "sentiment": "neutral", "suggested_response": "r"}
    fake_model(monkeypatch, f"```json\n{json.dumps(reply)}\n```")
    steps = await run("support_triage")
    assert steps[taken].status == "completed"
    assert steps[skipped].status == "skipped"
    assert "{" not in steps[taken].output["message"]


async def test_failed_model_call_fails_the_step(monkeypatch):
    fake_model(monkeypatch, "", error="authentication_error")
    steps = await run("lead_qualification")
    assert steps["qualify"].status == "failed"
    assert "authentication_error" in steps["qualify"].error
    assert steps["notify_sales"].status == "skipped"
