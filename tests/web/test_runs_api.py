"""Interrupted runs over REST (#7): list/get expose `recovery`, retry is the
owner's click only, and it never runs without a confirmer that can deny."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from kraveil import runtime
from kraveil.server import create_app

TOKEN = "t" * 32
HEAD = {"Authorization": f"Bearer {TOKEN}"}


def _run(rid, principal="browser", **over):
    run = {
        "id": rid, "status": "failed", "text": "clean up", "source": "web", "principal": principal,
        "created": 1.0, "ended": 2.0, "error": "interrupted: stopped", "interrupted": True,
        "retried_by": "", "retried_from": "", "profile": "", "journal": [], "taint": [],
        "recovery": {"interrupted": True, "tracked": True, "completed": [{"name": "a"}],
                     "stopped_at": {"name": "wipe"}, "in_flight": [{"name": "wipe"}],
                     "unknown": {"name": "wipe"}, "can_retry": True, "retry_refused": ""},
    }
    run.update(over)
    return run


@pytest.fixture
def app_client(monkeypatch):
    runs = {r["id"]: r for r in (_run("r1"), _run("r2", principal="device:other"))}
    monkeypatch.setattr(runtime, "listing", lambda status="", limit=50: list(runs.values()))
    monkeypatch.setattr(runtime, "get", lambda rid: runs.get(rid))
    app = create_app(TOKEN)
    return TestClient(app, base_url="http://127.0.0.1:8787"), app, runs


def _attach(app, monkeypatch, confirm):
    held = SimpleNamespace(principal="browser", client=object(), session=SimpleNamespace(confirm=confirm))
    monkeypatch.setattr(app.state.sessions, "items", lambda: [held])


def test_list_shows_recovery_and_only_my_runs(app_client):
    client, _app, _ = app_client
    body = client.get("/api/runs", headers=HEAD).json()
    assert [r["id"] for r in body["runs"]] == ["r1"]
    assert body["runs"][0]["recovery"]["can_retry"] is True
    assert body["runs"][0]["interrupted"] is True
    assert "principal" not in body["runs"][0] and "journal" not in body["runs"][0]


def test_get_unknown_and_foreign_look_identical(app_client):
    client, _app, _ = app_client
    foreign = client.get("/api/runs/r2", headers=HEAD)
    unknown = client.get("/api/runs/nope", headers=HEAD)
    assert foreign.status_code == unknown.status_code == 404
    assert foreign.json() == unknown.json()
    assert client.get("/api/runs/r1", headers=HEAD).json()["run"]["recovery"]["unknown"]


def test_runs_need_a_token(app_client):
    client, _app, _ = app_client
    assert client.get("/api/runs").status_code == 401
    assert client.post("/api/runs/r1/retry").status_code == 401


def test_nothing_is_retried_by_reading(app_client, monkeypatch):
    client, _app, _ = app_client
    called = []
    monkeypatch.setattr(runtime, "retry", lambda *a, **k: called.append(1))
    client.get("/api/runs", headers=HEAD)
    client.get("/api/runs/r1", headers=HEAD)
    assert not called


def test_retry_passes_principal_and_the_live_sessions_confirmer(app_client, monkeypatch):
    client, app, _ = app_client
    seen = {}

    def confirm(*a):
        return False

    def fake(run_id, source="", **kw):
        seen.update(run_id=run_id, source=source, **kw)
        return SimpleNamespace(run_id="r9")

    monkeypatch.setattr(runtime, "retry", fake)
    _attach(app, monkeypatch, confirm)
    r = client.post("/api/runs/r1/retry", headers=HEAD)
    assert r.status_code == 200 and r.json() == {"ok": True, "started": True, "can_confirm": True}
    assert seen["principal"] == "browser" and seen["confirmer"] is confirm
    assert seen["run_id"] == "r1" and seen["source"] == "web"


def test_retry_without_a_browser_has_no_confirmer(app_client, monkeypatch):
    client, app, _ = app_client
    seen = {}
    monkeypatch.setattr(app.state.sessions, "items", lambda: [])
    monkeypatch.setattr(runtime, "retry", lambda rid, source="", **kw: seen.update(kw))
    r = client.post("/api/runs/r1/retry", headers=HEAD)
    assert r.json()["can_confirm"] is False
    assert seen["confirmer"] is None          # the engine denies every card


def test_refusal_gives_the_engine_reason(app_client, monkeypatch):
    client, _app, _ = app_client

    def refuse(*a, **k):
        raise runtime.RetryRefused("This interruption is already being retried.")

    monkeypatch.setattr(runtime, "retry", refuse)
    r = client.post("/api/runs/r1/retry", headers=HEAD)
    assert r.status_code == 409
    assert r.json() == {"ok": False, "detail": "This interruption is already being retried."}


def test_unknown_and_foreign_retry_are_both_404(app_client):
    client, _app, _ = app_client
    a = client.post("/api/runs/r2/retry", headers=HEAD)      # real engine check, not a fake
    b = client.post("/api/runs/nope/retry", headers=HEAD)
    assert a.status_code == b.status_code == 404 and a.json() == b.json()


def test_a_crash_starting_the_retry_is_a_clean_500(app_client, monkeypatch):
    client, _app, _ = app_client

    def boom(*a, **k):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(runtime, "retry", boom)
    r = client.post("/api/runs/r1/retry", headers=HEAD)
    assert r.status_code == 500 and "secret" not in r.text
