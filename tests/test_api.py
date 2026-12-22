"""HTTP tests."""

import pytest
from fastapi.testclient import TestClient

import app as app_module


@pytest.fixture
def client():
    return TestClient(app_module.app)


def test_pages_load(client):
    assert client.get("/health").json()["status"] == "ok"
    assert "TripMate AI" in client.get("/").text


def test_empty_message_and_missing_feedback_are_rejected(client):
    assert client.post("/api/travel", json={"message": "  "}).status_code == 400
    response = client.post(
        "/api/travel/approve", json={"thread_id": "t", "approved": False}
    )
    assert response.status_code == 400


def test_errors_do_not_expose_api_keys(client, monkeypatch, capsys):
    def fail(**kwargs):
        raise RuntimeError("401 for https://example.com/?tavilyApiKey=test-tavily-key")

    monkeypatch.setattr(app_module, "run_travel_agent", fail)
    response = client.post("/api/travel", json={"message": "Trip to Goa"})

    assert response.status_code == 500
    assert "test-tavily-key" not in response.text
    logs = capsys.readouterr().out
    assert "[redacted]" in logs and "test-tavily-key" not in logs
