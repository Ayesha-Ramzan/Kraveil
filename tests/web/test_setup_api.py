"""First-run setup wizard, server side (#10): the read-only checks snapshot and
the first-run condition. No key ever appears in a response."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from kraveil import config, llm
from kraveil.platform import detect
from kraveil.server import create_app

TOKEN = "t" * 32
HEAD = {"Authorization": f"Bearer {TOKEN}"}
SECRET = "sk-super-secret-value"


class FakeFacade:
    def __init__(self, usable):
        self.usable = usable

    def providers(self):
        return list(self.usable)

    def status(self):
        return ("No LLM provider is configured.\n  more" if not self.usable
                else f"active: {', '.join(self.usable)}")


@pytest.fixture
def setup(monkeypatch):
    state = {"completed": False, "usable": []}
    real_get = config.get

    def get(key, default=None):
        if key == "setup.completed":
            return state["completed"]
        return real_get(key, default)

    monkeypatch.setattr(config, "get", get)
    monkeypatch.setattr(llm, "client", lambda: FakeFacade(state["usable"]))
    monkeypatch.setattr(detect, "missing_report",
                        lambda: [("screenshots", "grim or grimblast", "grim")])
    monkeypatch.setattr(config, "api_keys", lambda: {"gemini_api_key": SECRET})
    client = TestClient(create_app(TOKEN), base_url="http://127.0.0.1:8787")
    return client, state


def test_checks_need_a_token(setup):
    client, _ = setup
    assert client.get("/api/setup/checks").status_code == 401


def test_checks_shape_and_install_hint(setup):
    client, _ = setup
    body = client.get("/api/setup/checks", headers=HEAD).json()
    assert {"completed", "first_run", "providers", "desktop", "voice", "phones"} <= set(body)
    assert body["desktop"]["missing"] == [
        {"capability": "screenshots", "tool": "grim or grimblast", "hint": "sudo pacman -S grim"}]
    assert body["providers"]["usable"] == []


def test_first_run_only_when_never_completed_and_nothing_works(setup):
    client, state = setup
    get = lambda: client.get("/api/setup/checks", headers=HEAD).json()["first_run"]
    assert get() is True
    state["usable"] = ["gemini"]                 # an existing working setup
    assert get() is False
    state["usable"], state["completed"] = [], True   # finished or dismissed once
    assert get() is False


def test_no_key_in_the_response(setup):
    client, state = setup
    state["usable"] = ["gemini"]
    assert SECRET not in client.get("/api/setup/checks", headers=HEAD).text


def test_one_broken_probe_does_not_sink_the_snapshot(setup, monkeypatch):
    client, _ = setup

    def boom():
        raise RuntimeError(SECRET)

    monkeypatch.setattr(detect, "environment", boom)
    r = client.get("/api/setup/checks", headers=HEAD)
    assert r.status_code == 200
    body = r.json()
    assert body["desktop"]["error"] == "RuntimeError" and SECRET not in r.text
    assert "providers" in body and "voice" in body
