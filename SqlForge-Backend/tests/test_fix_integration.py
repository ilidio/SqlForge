import pytest
from fastapi.testclient import TestClient

import internal_db
from main import app

client = TestClient(app)


@pytest.mark.parametrize("origin", ["null", "file://"])
def test_packaged_app_origins_need_the_token(monkeypatch, origin):
    monkeypatch.setenv("SQLFORGE_TOKEN", "secret")

    assert client.get("/", headers={"Origin": origin}).status_code == 403
    ok = client.get("/", headers={"Origin": origin, "X-SqlForge-Token": "secret"})
    assert ok.status_code == 200
    assert ok.headers["access-control-allow-origin"] == origin


def test_invalid_schedule_is_rejected_before_saving(monkeypatch):
    saved = []
    monkeypatch.setattr(internal_db, "save_scheduled_task", saved.append)

    res = client.post("/automation/tasks", json={"schedule_config": {"type": "cron", "expression": "nope"}})

    assert res.status_code == 400
    assert saved == []
