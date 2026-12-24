"""API key authentication: refuse by default, explicit opt-out, key comparison."""
from __future__ import annotations

import hmac

import pytest
from httpx import AsyncClient

from app.config import settings
from app.main import app
from tests.conftest import MINIMAL_WORKFLOW_YAML

PROTECTED_OPERATIONS = sorted(
    (method.upper(), path)
    for path, operations in app.openapi()["paths"].items()
    if path.startswith("/api/")
    for method in operations
)


@pytest.fixture
def no_key_no_opt_out(monkeypatch):
    monkeypatch.setattr(settings, "auth_disabled", False)


@pytest.fixture
def with_key(monkeypatch):
    monkeypatch.setattr(settings, "api_key", "test-key")
    monkeypatch.setattr(settings, "auth_disabled", False)


def test_protected_operations_cover_every_api_route():
    assert len(PROTECTED_OPERATIONS) == 10


@pytest.mark.parametrize(("method", "path"), PROTECTED_OPERATIONS)
async def test_refused_when_nothing_is_configured(
    client: AsyncClient, no_key_no_opt_out, method: str, path: str
):
    response = await client.request(method, path.replace("{", "").replace("}", ""), json={})
    assert response.status_code == 401
    assert "AUTH_DISABLED" in response.json()["detail"]


@pytest.mark.parametrize(("method", "path"), PROTECTED_OPERATIONS)
async def test_refused_without_the_key(client: AsyncClient, with_key, method: str, path: str):
    url = path.replace("{", "").replace("}", "")
    for headers in ({}, {"X-API-Key": "wrong"}, {"X-API-Key": "test-ke\u00ff".encode("latin-1")}):
        response = await client.request(method, url, json={}, headers=headers)
        assert response.status_code == 401


async def test_correct_key_is_accepted(client: AsyncClient, with_key):
    response = await client.get("/api/v1/workflows", headers={"X-API-Key": "test-key"})
    assert response.status_code == 200


async def test_configured_key_is_enforced_even_with_opt_out(client: AsyncClient, monkeypatch):
    monkeypatch.setattr(settings, "api_key", "test-key")
    monkeypatch.setattr(settings, "auth_disabled", True)
    assert (await client.get("/api/v1/workflows")).status_code == 401


async def test_health_and_mock_demo_stay_open(client: AsyncClient, no_key_no_opt_out):
    assert (await client.get("/health")).status_code == 200
    assert (await client.post("/demo", json={})).status_code == 200


async def test_key_comparison_is_constant_time(client: AsyncClient, with_key, monkeypatch):
    calls = []
    real = hmac.compare_digest

    def spy(a, b):
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(hmac, "compare_digest", spy)
    await client.get("/api/v1/workflows", headers={"X-API-Key": "test-key"})
    assert calls == [(b"test-key", b"test-key")]


async def test_credential_headers_are_not_stored_with_the_run(client: AsyncClient, with_key):
    auth = {"X-API-Key": "test-key"}
    await client.post(
        "/api/v1/workflows", json={"yaml_content": MINIMAL_WORKFLOW_YAML}, headers=auth
    )
    triggered = await client.post(
        "/api/v1/runs/trigger/minimal",
        json={},
        headers={**auth, "Authorization": "Bearer abc", "Cookie": "s=1", "X-Source": "crm"},
    )
    detail = await client.get(f"/api/v1/runs/{triggered.json()['run_id']}", headers=auth)
    stored = detail.json()["steps"][0]["output_data"]["headers"]
    assert stored["x-source"] == "crm"
    assert not {"x-api-key", "authorization", "cookie"} & set(stored)
