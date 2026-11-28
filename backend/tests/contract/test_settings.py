from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from occupational_health.api.main import create_app
from occupational_health.core.config import Settings
from occupational_health.core.security import MemoryAuthStore
from occupational_health.services.audit.service import MemoryAuditService
from tests.conftest import StubHealthChecker


@pytest.fixture
def client(tmp_path, auth_store: MemoryAuthStore) -> TestClient:
    app = create_app(
        settings=Settings(
            _env_file=None,
            session_secret="test-only-secret-with-at-least-32-characters",
            cookie_secure=True,
            storage_root=tmp_path / "storage",
        ),
        auth_store=auth_store,
        audit_service=MemoryAuditService(),
        health_checker=StubHealthChecker(),
        document_service=object(),
        retrieval_service=object(),
        management_service=object(),
    )
    return TestClient(app, base_url="https://testserver")


def login_admin(client: TestClient) -> None:
    client.post(
        "/api/v1/auth/login",
        json={"login_name": "admin", "password": "correct-horse-admin"},
    )


def test_mineru_settings_admin_only(client: TestClient) -> None:
    client.post(
        "/api/v1/auth/login",
        json={"login_name": "viewer", "password": "correct-horse-viewer"},
    )
    assert client.get("/api/v1/settings/mineru").status_code == 403
    assert (
        client.put("/api/v1/settings/mineru", json={"mode": "local"}).status_code == 403
    )


def test_mineru_settings_update_and_mask(client: TestClient) -> None:
    login_admin(client)
    initial = client.get("/api/v1/settings/mineru")
    assert initial.status_code == 200
    assert initial.json()["data"]["mode"] == "local"

    saved = client.put(
        "/api/v1/settings/mineru",
        json={"mode": "cloud", "api_key": "sk-test-9876", "tier": "standard"},
    )
    assert saved.status_code == 200
    data = saved.json()["data"]
    assert data["mode"] == "cloud"
    assert data["api_key_set"] is True
    assert data["api_key_hint"] == "…9876"
    assert "sk-test" not in str(data)

    cleared = client.put(
        "/api/v1/settings/mineru",
        json={"mode": "local", "api_key": ""},
    )
    assert cleared.status_code == 200
    assert cleared.json()["data"]["api_key_set"] is False
