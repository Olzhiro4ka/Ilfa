from uuid import UUID

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.core.auth import Role, require_role
from app.main import app


def test_live_and_errors():
    client = TestClient(app)
    live = client.get("/health/live")
    assert live.json() == {"status": "ok"}
    rid = live.headers["x-request-id"]
    UUID(rid)
    response = client.get("/api/v1/session", headers={"X-Request-ID": rid})
    assert response.status_code == 401
    assert response.json()["request_id"] == rid == response.headers["x-request-id"]


@pytest.mark.parametrize(
    ("role", "origin", "expected"),
    [
        ("viewer", "https://clinic.example", 403),
        ("operator", "https://other.example", 403),
        ("admin", "", 403),
        ("operator", "https://clinic.example", 200),
        ("admin", "https://clinic.example", 200),
    ],
)
def test_mutation_guard(monkeypatch, role, origin, expected):
    secret = "a" * 32
    monkeypatch.setenv("ILFA_PROXY_TOKEN", secret)
    monkeypatch.setenv("ILFA_PUBLIC_ORIGIN", "https://clinic.example")
    probe = FastAPI()

    @probe.post("/change", dependencies=[Depends(require_role(Role.operator))])
    def change():
        return {}

    headers = {"Authorization": f"Bearer {secret}", "X-Ilfa-Role": role, "Origin": origin}
    assert TestClient(probe).post("/change", headers=headers).status_code == expected


def test_unconfigured_readiness(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert TestClient(app).get("/health/ready").status_code == 503
