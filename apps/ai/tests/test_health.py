from fastapi.testclient import TestClient

from triagebot_ai.main import app


def test_healthz_reports_ok() -> None:
    with TestClient(app) as client:
        response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "ai"}
