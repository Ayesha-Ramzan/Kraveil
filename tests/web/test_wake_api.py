"""Wake by sound in the web UI (#21): REST, owner-only control, persistence, the
startup/shutdown rules, and the callback going through the one voice start path.

The listener itself is faked (`wake.start/stop/status`): detection and the
microphone are engine #20's and need real hardware. What is proven here is
everything around it, including that a wake carries no text and runs no skill.
"""

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from kraveil import config, registry, runtime, voice, wake
from kraveil import server as server_mod
from kraveil import webauth
from kraveil.server import create_app

REAL_VOICE_SESSION = voice.VoiceSession      # `voice_path` swaps in a fake for the transport tests
TOKEN = "t" * 32
HEAD = {"Authorization": f"Bearer {TOKEN}"}
WS_HEADERS = {"Host": "127.0.0.1:8787"}


@pytest.fixture
def listener(monkeypatch, tmp_path):
    """Isolated settings plus a fake listener that records what was asked of it."""
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "_settings_cache", None)
    state = SimpleNamespace(running=False, calls=[], start_ok=True, callback="unset")

    def start(source=None):
        state.calls.append("start")
        state.running = state.start_ok
        return state.start_ok

    def stop():
        state.calls.append("stop")
        state.running = False

    def status():
        return {"running": state.running, "state": "listening" if state.running else "off",
                "triggers": [], "sensitivity": 0.5, "last_error": "",
                "message": "wake sound on" if state.running else "wake sound off: microphone busy"}

    monkeypatch.setattr(wake, "start", start)
    monkeypatch.setattr(wake, "stop", stop)
    monkeypatch.setattr(wake, "status", status)
    monkeypatch.setattr(wake, "set_callback", lambda fn: setattr(state, "callback", fn))
    return state


def _client(app=None, peer="127.0.0.1"):
    return TestClient(app or create_app(TOKEN), base_url="http://127.0.0.1:8787",
                      client=(peer, 50000))


def _phone_head():
    token, _e, _t = webauth.issue_ui_token("phone-1")
    return {"Authorization": f"Bearer {token}"}


def _set(client, voice_patch, headers=HEAD):
    return client.post("/api/settings", headers=headers, json={"voice": voice_patch})


def _turn_on(client, **triggers):
    triggers = triggers or {"double_clap": True}
    assert _set(client, {"wake_triggers": triggers}).status_code == 200


# -- REST shape, auth, defaults ------------------------------------------------

def test_wake_needs_a_token(listener):
    c = _client()
    assert c.get("/api/wake").status_code == 401
    assert c.post("/api/wake", json={"action": "start"}).status_code == 401


def test_everything_is_off_by_default(listener):
    body = _client().get("/api/wake", headers=HEAD).json()
    assert body["settings"] == {"double_clap": False, "finger_snap": False, "sensitivity": 0.5,
                                "default_sensitivity": 0.5, "listen": False}
    assert body["status"]["running"] is False and body["can_control"] is True
    assert body["mic"] == "laptop" and body["note"] == ""
    assert listener.calls == []


def test_a_paired_phone_can_read_but_not_control(listener):
    c = _client()
    body = c.get("/api/wake", headers=_phone_head()).json()
    assert body["can_control"] is False


# -- settings: persist, clamp, owner only ----------------------------------------

def test_enabling_a_trigger_persists_and_sensitivity_is_clamped(listener):
    c = _client()
    _turn_on(c, double_clap=True, finger_snap=False, sensitivity=5.0)
    s = c.get("/api/wake", headers=HEAD).json()["settings"]
    assert s["double_clap"] is True and s["finger_snap"] is False and s["sensitivity"] == 1.0
    _set(c, {"wake_triggers": {"sensitivity": "loud"}})
    assert c.get("/api/wake", headers=HEAD).json()["settings"]["sensitivity"] == 0.5
    config.load_settings(reload=True)                      # really on disk
    assert config.get("voice.wake_triggers.double_clap") is True
    assert listener.calls == []                            # settings alone never start it


def test_a_phone_cannot_change_the_wake_settings(listener):
    c = _client()
    for patch in ({"wake_triggers": {"double_clap": True}}, {"wake_listen": True}):
        r = _set(c, patch, headers=_phone_head())
        assert r.status_code == 403 and "paired phone" in r.json()["detail"]
    assert c.get("/api/wake", headers=HEAD).json()["settings"]["double_clap"] is False
    # an unrelated setting is still the phone's to change, as before
    assert _set(c, {"mode": "auto"}, headers=_phone_head()).status_code == 200
    assert listener.calls == []


# -- start / stop ------------------------------------------------------------------

def test_start_is_refused_when_no_trigger_is_on(listener):
    r = _client().post("/api/wake", headers=HEAD, json={"action": "start"})
    assert r.status_code == 409 and "Double Clap or Finger Snap" in r.json()["detail"]
    assert listener.calls == [] and config.get("voice.wake_listen") in (None, False)


def test_start_and_stop_by_the_owner(listener):
    c = _client()
    _turn_on(c)
    r = c.post("/api/wake", headers=HEAD, json={"action": "start"})
    assert r.status_code == 200 and r.json()["status"]["running"] is True
    assert r.json()["settings"]["listen"] is True and listener.calls == ["start"]
    r = c.post("/api/wake", headers=HEAD, json={"action": "stop"})
    assert r.status_code == 200 and r.json()["status"]["running"] is False
    assert r.json()["settings"]["listen"] is False and listener.calls == ["start", "stop"]


def test_a_phone_cannot_start_or_stop_the_listener(listener):
    c = _client()
    _turn_on(c)
    for action in ("start", "stop"):
        r = c.post("/api/wake", headers=_phone_head(), json={"action": action})
        assert r.status_code == 403
    assert listener.calls == [] and c.get("/api/wake", headers=HEAD).json()["settings"]["listen"] is False


def test_bad_requests_are_answered(listener):
    c = _client()
    assert c.post("/api/wake", headers=HEAD, json={"action": "explode"}).status_code == 400
    assert c.post("/api/wake", headers=HEAD, content=b"[1]").status_code == 400
    assert c.post("/api/wake", headers=HEAD, content=b"not json").status_code == 400


def test_a_listener_that_cannot_start_says_why_and_is_not_left_persisted(listener):
    c = _client()
    _turn_on(c)
    listener.start_ok = False
    r = c.post("/api/wake", headers=HEAD, json={"action": "start"})
    assert r.status_code == 409 and "microphone busy" in r.json()["detail"]
    assert c.get("/api/wake", headers=HEAD).json()["settings"]["listen"] is False


def test_changing_a_trigger_restarts_a_running_listener_and_both_off_stops_it(listener):
    c = _client()
    _turn_on(c)
    c.post("/api/wake", headers=HEAD, json={"action": "start"})
    _set(c, {"wake_triggers": {"sensitivity": 0.9}})
    assert listener.calls == ["start", "stop", "start"] and listener.running
    _set(c, {"wake_triggers": {"double_clap": False, "finger_snap": False}})
    assert listener.calls[-1] == "stop" and not listener.running      # nothing to listen for


# -- startup and shutdown ------------------------------------------------------------

def test_the_listener_never_starts_by_itself_on_a_fresh_install(listener):
    with _client():
        pass
    assert "start" not in listener.calls
    assert callable(listener.callback) is False       # cleared again on shutdown


def test_it_starts_on_server_start_only_with_listen_on_and_a_trigger(listener):
    c = _client()
    _turn_on(c)
    with _client():                                    # trigger on, listen off
        pass
    assert "start" not in listener.calls
    c.post("/api/wake", headers=HEAD, json={"action": "start"})
    listener.calls.clear()
    listener.running = False
    with _client():                                    # both on: starts, and stops at shutdown
        assert listener.calls == ["start"] and callable(listener.callback)
    assert listener.calls == ["start", "stop"] and listener.callback is None


def test_listen_on_with_every_trigger_off_does_not_start(listener):
    config.update_settings(lambda cur: {**cur, "voice": {**cur.get("voice", {}), "wake_listen": True}})
    with _client():
        pass
    assert "start" not in listener.calls


# -- the callback: one voice start path, no text, no skill -------------------------------

class FakeVoice:
    made = 0

    def __init__(self, observer=None, confirmer=None):
        FakeVoice.made += 1

    def run(self, *a, **k):
        return 0


@pytest.fixture
def voice_path(monkeypatch):
    FakeVoice.made = 0
    monkeypatch.setattr(voice, "resolve_mode", lambda requested="": ("local", ""))
    monkeypatch.setattr(voice, "VoiceSession", FakeVoice)
    ran = []
    monkeypatch.setattr(registry, "dispatch", lambda *a, **k: ran.append(("dispatch", a)))
    monkeypatch.setattr(runtime, "ask", lambda *a, **k: ran.append(("ask", a)))
    return ran


def _frames_until_stopped(ws):
    out = []
    for _ in range(12):
        frame = json.loads(ws.receive_text())
        out.append(frame)
        if frame.get("phase") == "stopped":
            return out
    raise AssertionError(f"voice never stopped: {out}")


def test_a_wake_starts_the_existing_voice_flow_with_no_text_and_runs_nothing(listener, voice_path):
    app = create_app(TOKEN)
    c = _client(app)
    with c.websocket_connect(f"/ws?token={TOKEN}", headers=WS_HEADERS) as ws:
        json.loads(ws.receive_text())                              # hello
        server_mod._on_wake(app, "double_clap")
        frames = _frames_until_stopped(ws)
    phases = [f["phase"] for f in frames if f["t"] == "voice_state"]
    assert phases == ["info", "started", "stopped"]                # the listening indicator's frames
    assert FakeVoice.made == 1
    assert voice_path == []                                        # nothing said: no skill, no request
    assert not any(f["t"] in ("tool", "answer", "confirm") for f in frames)


def test_a_second_wake_during_a_session_is_ignored_quietly(listener, voice_path, monkeypatch):
    import threading

    gate = threading.Event()

    class Slow(FakeVoice):
        def run(self, *a, **k):
            gate.wait(5)
            return 0

    monkeypatch.setattr(voice, "VoiceSession", Slow)
    app = create_app(TOKEN)
    with _client(app).websocket_connect(f"/ws?token={TOKEN}", headers=WS_HEADERS) as ws:
        json.loads(ws.receive_text())
        server_mod._on_wake(app, "double_clap")
        server_mod._on_wake(app, "finger_snap")                    # a session is already running
        gate.set()
        frames = _frames_until_stopped(ws)
    assert FakeVoice.made == 1
    assert not any(f.get("phase") == "error" for f in frames)      # ignored, not an error frame


def test_a_wake_with_no_browser_is_a_noop_with_a_note(listener, voice_path, monkeypatch):
    lines = []
    monkeypatch.setattr(server_mod.audit, "record", lambda event, **kw: lines.append(event))
    app = create_app(TOKEN)
    server_mod._on_wake(app, "double_clap")                         # nobody attached: must not raise
    assert FakeVoice.made == 0 and voice_path == []
    assert "web.wake_no_session" in lines
    assert "no browser is open" in _client(app).get("/api/wake", headers=HEAD).json()["note"]


def test_a_wake_never_reaches_a_phone_session(listener, voice_path):
    app = create_app(TOKEN)
    started = []
    phone_held = SimpleNamespace(principal="device:abc", client=object(),
                                 begin_voice=lambda *a, **k: started.append(a),
                                 session=SimpleNamespace(emit=lambda *a, **k: None))
    app.state.sessions.items = lambda: [phone_held]
    server_mod._on_wake(app, "double_clap")
    assert started == []


def test_the_manual_button_still_starts_voice_and_the_wake_word_path_is_untouched(listener, voice_path):
    app = create_app(TOKEN)
    with _client(app).websocket_connect(f"/ws?token={TOKEN}", headers=WS_HEADERS) as ws:
        json.loads(ws.receive_text())
        ws.send_text(json.dumps({"t": "voice_start", "mode": "local"}))
        phases = [f["phase"] for f in _frames_until_stopped(ws) if f["t"] == "voice_state"]
    assert phases == ["started", "stopped"] and FakeVoice.made == 1
    # The spoken wake word (`voice.wake_word`) is gated inside the voice session
    # and is independent of the sound listener, running or not.
    listener.running = True
    session = REAL_VOICE_SESSION(settings=voice.VoiceConfig(wake_word="kraveil"))
    assert session._wake_word_ok("kraveil what is the time")[0] is True
    assert session._wake_word_ok("what is the time")[0] is False


def test_manual_start_while_running_still_reports_the_error(listener, voice_path, monkeypatch):
    import threading

    gate = threading.Event()

    class Slow(FakeVoice):
        def run(self, *a, **k):
            gate.wait(5)
            return 0

    monkeypatch.setattr(voice, "VoiceSession", Slow)
    app = create_app(TOKEN)
    with _client(app).websocket_connect(f"/ws?token={TOKEN}", headers=WS_HEADERS) as ws:
        json.loads(ws.receive_text())
        ws.send_text(json.dumps({"t": "voice_start", "mode": "local"}))
        ws.send_text(json.dumps({"t": "voice_start", "mode": "local"}))
        seen = [json.loads(ws.receive_text()) for _ in range(3)]
        gate.set()
    assert any(f.get("phase") == "error" and "already running" in f.get("text", "") for f in seen)
