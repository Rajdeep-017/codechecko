"""Tests for the root and health endpoints."""

from fastapi.testclient import TestClient


def test_root_endpoint(client: TestClient) -> None:
    response = client.get("/", headers={"X-Request-ID": "test-request-123"})

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "test-request-123"
    payload = response.json()
    assert payload["application"] == "CodePilot"
    assert payload["environment"] == "test"
    assert payload["status"] == "running"
    assert payload["docs"] == "/docs"
    assert payload["version"]


def test_health_endpoint(client: TestClient) -> None:
    response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "healthy",
        "application": "CodePilot",
        "environment": "test",
    }


def test_database_health_endpoint(client: TestClient) -> None:
    response = client.get("/api/v1/health/database")

    assert response.status_code == 200
    assert response.json() == {
        "status": "healthy",
        "database": "connected",
    }
