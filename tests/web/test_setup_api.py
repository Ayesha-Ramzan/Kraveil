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
    role_chain = None

    def __init__(self, usable, named=None):
        self.usable = usable
        self.named = named or {}

    def endpoints(self):
        return []

    def _named(self):
        return self.named

    def providers(self):
        return list(self.usable)

    def provider(self, name):
        if name in self.named:
            return self.named[name]
        return SimpleNamespace(available=lambda: True) if name in self.usable else None

    def resolve_role(self, role):
        return "", self.role_chain

    def reset_breaker(self):
        return ""

    def status(self):
        return ("No LLM provider is configured.\n  more" if not self.usable
                else f"active: {', '.join(self.usable)}")


@pytest.fixture
def setup(monkeypatch):
    state = {"completed": False, "usable": [], "named": {}}
    real_get = config.get

    def get(key, default=None):
        if key == "setup.completed":
            return state["completed"]
        return real_get(key, default)

    monkeypatch.setattr(config, "get", get)
    monkeypatch.setattr(llm, "client", lambda: FakeFacade(state["usable"], state["named"]))
    monkeypatch.setattr(detect, "missing_report",
                        lambda: [("screenshots", "grim or grimblast", "grim")])
    monkeypatch.setattr(config, "api_keys", lambda: {"gemini_api_key": SECRET})
    # The peer is loopback by default, like a browser on the laptop itself.
    client = TestClient(create_app(TOKEN), base_url="http://127.0.0.1:8787",
                        client=("127.0.0.1", 50000))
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


# ---------------------------------------------------------------------------
# Saving a key and testing a provider
# ---------------------------------------------------------------------------

import json  # noqa: E402
import os  # noqa: E402
import stat  # noqa: E402

from kraveil import audit  # noqa: E402

KEY = "AIza-test-key-0123456789"


@pytest.fixture
def keystore(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "KRAVEIL_GEMINI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    # `setup` stubs api_keys; these tests need the real reader over the tmp store.
    monkeypatch.setattr(config, "api_keys", _real_api_keys)
    lines = []
    monkeypatch.setattr(audit, "record", lambda event, **kw: lines.append((event, kw)))
    return tmp_path, lines


_real_api_keys = config.api_keys


def test_save_key_writes_the_store_and_echoes_nothing(setup, keystore):
    client, _ = setup
    path, lines = keystore
    r = client.post("/api/setup/key", headers=HEAD, json={"provider": "gemini", "key": KEY})
    assert r.status_code == 200 and r.json() == {"ok": True, "saved": True, "shadowed": False}
    assert KEY not in r.text
    f = path / "api_keys.json"
    assert json.loads(f.read_text())["gemini_api_key"] == KEY
    assert stat.S_IMODE(os.stat(f).st_mode) == 0o600
    assert KEY not in json.dumps(lines)


def test_save_key_rejects_junk_without_quoting_it(setup, keystore):
    client, _ = setup
    path, lines = keystore
    for body in ({"provider": "nope", "key": KEY}, {"provider": "gemini", "key": ""},
                 {"provider": "gemini", "key": "bad\nkey"}, {"provider": "gemini", "key": 5},
                 {"provider": "gemini"}):
        r = client.post("/api/setup/key", headers=HEAD, json=body)
        assert r.status_code == 400, body
        assert KEY not in r.text and "bad\nkey" not in r.text
    assert client.post("/api/setup/key", headers=HEAD, content=b"[1]").status_code == 400
    assert not (path / "api_keys.json").exists()


def test_save_key_refuses_to_clobber_a_broken_store(setup, keystore):
    client, _ = setup
    path, _lines = keystore
    (path / "api_keys.json").write_text("{ not json")
    r = client.post("/api/setup/key", headers=HEAD, json={"provider": "gemini", "key": KEY})
    assert r.status_code == 409 and KEY not in r.text
    assert (path / "api_keys.json").read_text() == "{ not json"


def test_an_environment_key_shadows_the_stored_one(setup, keystore, monkeypatch):
    client, _ = setup
    monkeypatch.setenv("GEMINI_API_KEY", "env-key-wins")
    r = client.post("/api/setup/key", headers=HEAD, json={"provider": "gemini", "key": KEY})
    assert r.json()["shadowed"] is True and "env-key-wins" not in r.text


def test_key_routes_need_a_token(setup):
    client, _ = setup
    assert client.post("/api/setup/key", json={}).status_code == 401
    assert client.post("/api/setup/test-provider", json={}).status_code == 401


class Prov:
    def __init__(self, exc=None, available=True, delay=0.0):
        self.exc, self._available, self.delay, self.calls = exc, available, delay, 0

    def available(self):
        return self._available

    def complete(self, messages, **kw):
        import time as _t

        self.calls += 1
        _t.sleep(self.delay)
        if self.exc:
            raise self.exc
        return SimpleNamespace(text="ok")


def _test(client, state, prov, provider="gemini"):
    state["named"] = {provider: prov}
    return client.post("/api/setup/test-provider", headers=HEAD, json={"provider": provider})


@pytest.mark.parametrize("exc, category", [
    (None, "ok"),
    (llm.LLMError("Gemini rejected the API key " + KEY), "bad_key"),
    (llm.ProviderBlocked("OpenCode Zen returned 402: Insufficient account funds " + KEY, 1800), "no_credit"),
    (llm.LLMError("Zen unreachable: connection refused " + KEY), "network"),
    (llm.LLMError("returned 404: model not found " + KEY), "model"),
    (RuntimeError("something odd with " + KEY), "other"),
])
def test_provider_test_maps_each_failure_and_leaks_nothing(setup, keystore, exc, category):
    client, state = setup
    _path, lines = keystore
    r = _test(client, state, Prov(exc))
    body = r.json()
    assert r.status_code == 200 and body["category"] == category and body["ok"] == (category == "ok")
    assert body["message"] and KEY not in r.text
    assert KEY not in json.dumps(lines)           # audit: category only


def test_provider_test_without_a_key_makes_no_request(setup, keystore):
    client, state = setup
    prov = Prov(available=False)
    assert _test(client, state, prov).json()["category"] == "no_key"
    assert prov.calls == 0


def test_provider_test_unknown_provider_and_lost_answer(setup, keystore, monkeypatch):
    client, state = setup
    r = client.post("/api/setup/test-provider", headers=HEAD, json={"provider": "nope"})
    assert r.status_code == 400
    import kraveil.server as server

    monkeypatch.setattr(server, "SETUP_TEST_DEADLINE", 0.2)
    slow = Prov(delay=1.0)
    r = _test(client, state, slow)
    assert r.status_code == 200 and r.json()["category"] == "timeout"   # always a reply


def test_checks_list_the_providers_that_can_take_a_key(setup):
    client, _ = setup
    body = client.get("/api/setup/checks", headers=HEAD).json()
    ids = [c["id"] for c in body["providers"]["choices"]]
    assert "gemini" in ids and "zen" in ids
    assert all(set(c) == {"id", "label", "has_key"} for c in body["providers"]["choices"])


# ---------------------------------------------------------------------------
# Who may save a key, and from where (review of #18)
# ---------------------------------------------------------------------------

def _client(peer, base="http://127.0.0.1:8787"):
    return TestClient(create_app(TOKEN), base_url=base, client=(peer, 50000))


def _save(client, headers=HEAD):
    return client.post("/api/setup/key", headers=headers, json={"provider": "gemini", "key": KEY})


@pytest.mark.parametrize("peer", ["127.0.0.1", "::1", "127.0.0.5"])
def test_loopback_peer_may_save(setup, keystore, peer):
    r = _save(_client(peer))
    assert r.status_code == 200
    assert (keystore[0] / "api_keys.json").exists()


@pytest.mark.parametrize("peer", ["192.168.1.20", "10.0.0.7", "8.8.8.8", "testclient"])
def test_plain_http_from_the_network_is_refused_and_writes_nothing(setup, keystore, peer):
    path, lines = keystore
    r = _save(_client(peer))
    assert r.status_code == 403
    assert "clear text" in r.json()["detail"] and KEY not in r.text
    assert not (path / "api_keys.json").exists()
    assert KEY not in json.dumps(lines) and ("web.setup_key_refused", {}) in lines


def test_a_forwarded_header_cannot_make_a_remote_peer_loopback(setup, keystore):
    r = _client("192.168.1.20").post(
        "/api/setup/key", headers={**HEAD, "X-Forwarded-For": "127.0.0.1", "Forwarded": "for=127.0.0.1"},
        json={"provider": "gemini", "key": KEY})
    assert r.status_code == 403 and not (keystore[0] / "api_keys.json").exists()


def test_tls_from_the_network_is_allowed(setup, keystore):
    # `serve --lan` serves https; the Host stays the loopback name so the Host gate passes.
    r = _save(_client("192.168.1.20", base="https://127.0.0.1:8787"))
    assert r.status_code == 200 and (keystore[0] / "api_keys.json").exists()


def test_a_paired_phone_token_cannot_save_a_key(setup, keystore):
    from kraveil import webauth

    token, _exp, _ttl = webauth.issue_ui_token("phone-1")
    r = _save(_client("127.0.0.1"), headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403 and "paired phone" in r.json()["detail"]
    assert KEY not in r.text and not (keystore[0] / "api_keys.json").exists()


def test_checks_tell_the_ui_whether_key_entry_is_allowed(setup):
    ok = _client("127.0.0.1").get("/api/setup/checks", headers=HEAD).json()["key_entry"]
    assert ok == {"allowed": True, "reason": ""}
    lan = _client("192.168.1.20").get("/api/setup/checks", headers=HEAD).json()["key_entry"]
    assert lan["allowed"] is False and "127.0.0.1" in lan["reason"]
    from kraveil import webauth

    token, _e, _t = webauth.issue_ui_token("phone-2")
    ph = _client("127.0.0.1").get("/api/setup/checks",
                                  headers={"Authorization": f"Bearer {token}"}).json()["key_entry"]
    assert ph["allowed"] is False and "paired phone" in ph["reason"]


# -- the chat chain (#32) ----------------------------------------------------

@pytest.fixture
def chain(setup, keystore, monkeypatch):
    """The owner's case: gemini has a key but is not in provider_order."""
    client, state = setup
    monkeypatch.setattr(config, "_settings_cache", None)
    state["usable"] = ["zen", "gemini"]
    config.update_settings(lambda s: {**s, "llm": {
        **s["llm"], "provider": "zen", "provider_order": ["zen", "cline"]}})
    return client, state


def _chain(client):
    return client.get("/api/setup/checks", headers=HEAD).json()["providers"]["chain"]


def _primary(client, provider="gemini", headers=HEAD):
    return client.post("/api/setup/primary", json={"provider": provider}, headers=headers)


def test_chain_leaves_out_a_provider_not_in_the_order(chain):
    assert _chain(chain[0]) == ["zen"]


def test_make_primary_puts_it_first_and_keeps_the_fallbacks(chain):
    client, _ = chain
    assert _primary(client).json() == {"ok": True, "chain": ["gemini", "zen"]}
    assert config.get("llm.provider") == "gemini"
    assert config.get("llm.provider_order") == ["gemini", "zen", "cline"]


def test_make_primary_refuses_without_a_key_or_for_a_phone(chain):
    from kraveil import webauth

    client, state = chain
    state["usable"] = ["zen"]
    assert _primary(client).status_code == 409
    state["usable"] = ["zen", "gemini"]
    token, _e, _t = webauth.issue_ui_token("phone-3")
    assert _primary(client, headers={"Authorization": f"Bearer {token}"}).status_code == 403
    assert _primary(client, "nonsense").status_code == 400
    assert config.get("llm.provider") == "zen"


def test_a_role_chain_is_the_one_changed_and_its_refusal_is_shown(chain, monkeypatch):
    from kraveil import usage

    client, _ = chain
    monkeypatch.setattr(FakeFacade, "role_chain", [("zen", "m1")])
    monkeypatch.setattr(FakeFacade, "resolve_role", lambda self, r: ("orchestrator", self.role_chain))
    assert _chain(client) == ["zen"]
    saved = []
    monkeypatch.setattr(usage, "set_role_chain", lambda role, entries, f: saved.append((role, entries)))
    assert _primary(client).status_code == 200
    assert saved == [("orchestrator", ["gemini", "zen:m1"])]

    def refuse(*_):
        raise ValueError("gemini is untested for tool calling")

    monkeypatch.setattr(usage, "set_role_chain", refuse)
    r = _primary(client)
    assert r.status_code == 409 and "untested" in r.json()["detail"]
    assert config.get("llm.provider") == "zen"
