from __future__ import annotations

import os
import tempfile
from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio

# The fixture below drops tables. Never inherit the application's database or
# session settings, even when the developer has sourced .env before pytest.
test_directory = tempfile.TemporaryDirectory(prefix="pulse-tests-")
test_database_url = f"sqlite+aiosqlite:///{test_directory.name}/tests.sqlite3"
os.environ.update(
    PULSE_ENVIRONMENT="test",
    PULSE_DATABASE_URL=test_database_url,
    PULSE_JOB_RUNNER_ENABLED="false",
    PULSE_MCP_ENABLED="false",
    PULSE_MCP_RECORDS_ENABLED="false",
    PULSE_MCP_OAUTH_ISSUER="",
    PULSE_MCP_OAUTH_REDIRECT_URIS="[]",
    PULSE_COOKIE_SECURE="false",
    PULSE_BOOTSTRAP_TOKEN="test-bootstrap-token",
    PULSE_ALLOWED_HOSTS='["testserver"]',
)

from app.db import Base, engine  # noqa: E402
from app.integrations import models as integration_models  # noqa: E402, F401
from app.main import app  # noqa: E402


@pytest_asyncio.fixture(autouse=True)
async def reset_database() -> AsyncIterator[None]:
    if str(engine.url) != test_database_url:
        raise RuntimeError("Refusing to reset a database outside the pytest temporary directory")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)
    yield


@pytest_asyncio.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as test_client:
        yield test_client


@pytest.fixture
def owner_payload() -> dict[str, str]:
    return {
        "workspace_name": "Test Workspace",
        "workspace_slug": "test-workspace",
        "email": "owner@example.com",
        "full_name": "Owner User",
        "password": "correct horse battery staple",
    }


@pytest_asyncio.fixture
async def owner_auth(client: httpx.AsyncClient, owner_payload: dict[str, str]) -> dict[str, object]:
    response = await client.post(
        "/api/v1/auth/bootstrap",
        headers={"X-Bootstrap-Token": "test-bootstrap-token"},
        json=owner_payload,
    )
    assert response.status_code == 201, response.text
    return response.json()
