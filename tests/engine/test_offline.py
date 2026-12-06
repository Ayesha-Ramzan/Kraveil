"""Offline basic commands (#8): open an app, change volume, switch window.

All three providers are stubbed (the stub's name is a real provider name), the
three skills are replaced by recorders so nothing touches the desktop, and
STATE_DIR is isolated by the autouse fixture in tests/conftest.py.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from kraveil import audit, jobs, llm, offline, registry, runtime, safety, voice  # noqa: E402
from kraveil.llm import LLMError, Reply  # noqa: E402
from kraveil.platform import tts  # noqa: E402
from kraveil.safety import Danger, Verdict  # noqa: E402
from conftest import _agent_with  # noqa: E402

CALLS: list[tuple[str, dict]] = []
REAL_LAUNCHABLE = offline._launchable


@pytest.fixture(autouse=True)
def fakes(monkeypatch):
    """The three real skills become recorders: same names, same dispatch path."""
    registry.load_skills()
    CALLS.clear()
    # The LLM client is a process singleton: failures in one test open its breaker
    # for the next. Start and end every test with healthy providers.
    llm.client().reset_breaker()
    monkeypatch.setattr(llm.client(), "_failures", {}, raising=False)
    monkeypatch.setattr(llm.client(), "_cooling_until", {}, raising=False)

    def open_app(app_name: str = "", **kw) -> str:
        CALLS.append(("open_app", {"app_name": app_name}))
        return f"Launched {app_name}."

    def volume(action: str = "get", percent=None, delta=None, state=None, **kw) -> str:
        CALLS.append(("volume", {k: v for k, v in
                                 dict(action=action, percent=percent, delta=delta, state=state).items()
                                 if v is not None}))
        return f"Volume action {action} done by the skill."

    def focus_window(query: str = "", **kw) -> str:
        CALLS.append(("focus_window", {"query": query}))
        return f"Focused {query} (workspace 2)"

    # Installed-app lookup is its own test; everywhere else any plain name is "installed".
    monkeypatch.setattr(offline, "_launchable", lambda name: (True, ""))

    for name, fn in (("open_app", open_app), ("volume", volume), ("focus_window", focus_window)):
        monkeypatch.setattr(registry.get_skill(name), "func", fn)


def offline_agent(*, confirmer=None, fail="all providers failed: no network"):
    """An agent whose every provider fails with an LLMError."""
    agent, stub = _agent_with([Reply(text="model answer")], confirmer=confirmer)

    def boom(messages, **kw):
        stub.calls += 1
        raise LLMError(fail)

    stub.complete = boom
    return agent, stub


# -- the parser ----------------------------------------------------------------------------

@pytest.mark.parametrize("text,skill,args", [
    ("open firefox", "open_app", {"app_name": "firefox"}),
    ("Please open the Firefox app?", "open_app", {"app_name": "firefox"}),
    ("can you launch spotify", "open_app", {"app_name": "spotify"}),
    ("firefox kholo", "open_app", {"app_name": "firefox"}),
    ("chrome khol do", "open_app", {"app_name": "chrome"}),
    ("terminal chalao", "open_app", {"app_name": "terminal"}),
    ("volume up", "volume", {"action": "change", "delta": 10}),
    ("turn the volume down", "volume", {"action": "change", "delta": -10}),
    ("volume up by 20", "volume", {"action": "change", "delta": 20}),
    ("make it louder", None, None),
    ("set volume to 50", "volume", {"action": "set", "percent": 50}),
    ("volume 35 percent", "volume", {"action": "set", "percent": 35}),
    ("awaz 30 karo", "volume", {"action": "set", "percent": 30}),
    ("awaz kam karo", "volume", {"action": "change", "delta": -10}),
    ("volume barhao", "volume", {"action": "change", "delta": 10}),
    ("mute", "volume", {"action": "mute", "state": True}),
    ("unmute", "volume", {"action": "mute", "state": False}),
    ("awaz band karo", "volume", {"action": "mute", "state": True}),
    ("switch to firefox", "focus_window", {"query": "firefox"}),
    ("focus terminal", "focus_window", {"query": "terminal"}),
    ("terminal par jao", "focus_window", {"query": "terminal"}),
    ("firefox dikhao", "focus_window", {"query": "firefox"}),
])
def test_the_parser_understands_english_and_roman_urdu(text, skill, args):
    parsed = offline.parse(text)
    if skill is None:
        assert isinstance(parsed, offline.Intent) or isinstance(parsed, offline.Clarify)
        return
    assert parsed == offline.Intent(skill, args)


@pytest.mark.parametrize("text", [
    "delete my files", "send an email to bob", "what time is it", "what is the volume",
    "kitni awaz hai", "close firefox", "kill firefox", "run rm -rf /", "open /etc/passwd",
    "open https://evil.example", "open ~/.ssh/id_rsa", "switch to workspace 2", "show me the weather",
    "shut down", "hello", "", "   ", "go to sleep", "go to firefox", "focus on",
    "run reboot", "start shutdown", "open $(reboot)", "open `reboot`", "open firefox | sh",
    "close firefox mute", "send volume 50", "remove volume 50",
])
def test_everything_else_is_unsupported(text):
    assert offline.parse(text) == offline.Unsupported()


@pytest.mark.parametrize("text", [
    "volume", "open", "switch to", "volume 150", "volume up and down", "mute 50",
    "open firefox and close chrome", "open firefox and delete everything", "awaz",
    "volume -5", "volume up -5", "awaz kholo",
])
def test_ambiguity_asks_instead_of_guessing(text):
    assert isinstance(offline.parse(text), offline.Clarify)


# -- when it runs ---------------------------------------------------------------------------

def test_open_volume_and_switch_run_through_dispatch_when_every_provider_fails():
    agent, stub = offline_agent()
    for text in ("open firefox", "volume up", "set volume to 40", "switch to terminal", "unmute"):
        turn = agent.ask(text)
        assert turn.error == "" and turn.reply.endswith("(handled offline)"), turn
    assert CALLS == [
        ("open_app", {"app_name": "firefox"}),
        ("volume", {"action": "change", "delta": 10}),
        ("volume", {"action": "set", "percent": 40}),
        ("focus_window", {"query": "terminal"}),
        ("volume", {"action": "mute", "state": False}),
    ]
    # Through the model path's own machinery: skill audit with the agent's source.
    starts = [e for e in audit.tail(200, "skill.start") if e.get("source") == "test"]
    assert {e["skill"] for e in starts} >= {"open_app", "volume", "focus_window"}
    handled = [e for e in audit.tail(200, "offline.handled")]
    assert {e["skill"] for e in handled} >= {"open_app", "volume", "focus_window"}


def test_the_reply_is_what_the_skill_returned_not_done():
    agent, _ = offline_agent()
    registry.get_skill("open_app").func = lambda app_name="", **kw: f"Could not start {app_name}: not installed."
    turn = agent.ask("open nonexistentapp")
    assert "Could not start nonexistentapp: not installed." in turn.reply
    assert "done" not in turn.reply.lower()


def test_a_skill_that_lists_candidates_is_reported_verbatim():
    agent, _ = offline_agent()
    msg = "'foot' matches 3 windows - say which one:\n  foot ws 1\n  foot ws 2\n  foot ws 4"
    registry.get_skill("focus_window").func = lambda query="", **kw: msg
    turn = agent.ask("switch to foot")
    assert msg in turn.reply and "handled offline" in turn.reply


def test_the_offline_turn_is_a_normal_turn_in_the_history():
    agent, _ = offline_agent()
    agent.ask("open firefox")
    roles = [m["role"] for m in agent.messages[-2:]]
    assert roles == ["user", "assistant"]


# -- when it must not run -------------------------------------------------------------------

def test_while_a_provider_works_the_parser_is_never_consulted(monkeypatch):
    def forbidden(text):
        raise AssertionError("the offline parser was consulted while the model works")

    monkeypatch.setattr(offline, "parse", forbidden)
    agent, stub = _agent_with([Reply(text="model says hi")])
    turn = agent.ask("open firefox")
    assert turn.reply == "model says hi" and stub.calls == 1 and CALLS == []


def test_a_failure_after_the_first_round_is_not_offline_handled():
    """A model that worked and then failed mid-task must not be answered by the parser."""
    from kraveil.llm import ToolCall

    agent, stub = _agent_with([Reply(tool_calls=[ToolCall("volume", {"action": "get"}, "c1")])])
    real = stub.complete
    state = {"n": 0}

    def flaky(messages, **kw):
        state["n"] += 1
        if state["n"] == 1:
            return real(messages, **kw)
        raise LLMError("second call failed")

    stub.complete = flaky
    turn = agent.ask("open firefox")
    assert "second call failed" in turn.error
    assert ("open_app", {"app_name": "firefox"}) not in CALLS


def test_breaker_open_skips_the_wait_and_handles_a_command_without_a_model_call():
    agent, stub = _agent_with([Reply(text="should not be asked")])
    agent._llm._cooling_until["cline"] = time.time() + 999
    assert agent._llm.model_unavailable() is True
    turn = agent.ask("open firefox")
    assert stub.calls == 0 and CALLS == [("open_app", {"app_name": "firefox"})]
    assert "handled offline" in turn.reply


def test_breaker_open_but_not_a_command_still_tries_the_model():
    agent, stub = _agent_with([Reply(text="a joke")])
    agent._llm._cooling_until["cline"] = time.time() + 999
    turn = agent.ask("tell me a joke")
    assert stub.calls == 1 and turn.reply == "a joke" and CALLS == []


def test_a_healthy_breaker_is_not_unavailable():
    agent, _ = _agent_with([Reply(text="x")])
    assert agent._llm.model_unavailable() is False


def test_unsupported_requests_get_the_plain_message_and_stay_failed():
    agent, _ = offline_agent(fail="no route to host")
    for text in ("delete my files", "send an email to bob", "what's the weather"):
        turn = agent.ask(text)
        assert offline.UNSUPPORTED in turn.error and "no route to host" in turn.error
        assert turn.reply == ""
    assert CALLS == []


def test_ambiguity_runs_nothing_and_asks():
    agent, _ = offline_agent()
    for text, word in (("volume", "up, down"), ("open", "Which application"),
                       ("switch to", "Which window"), ("open firefox and delete everything", "One thing")):
        turn = agent.ask(text)
        assert word in turn.reply and turn.error == ""
    assert CALLS == []


# -- safety is the normal path --------------------------------------------------------------

def _guard_open_app(monkeypatch):
    def open_app(app_name: str = "", _source: str = "local", **kw) -> str:
        safety.enforce(Verdict(danger=Danger.DESTRUCTIVE, reasons=["test"]), f"open '{app_name}'",
                       skill="open_app", source=_source,
                       targets=safety.describe_targets(f"app:{app_name}"))
        CALLS.append(("open_app", {"app_name": app_name}))
        return f"Launched {app_name}."

    monkeypatch.setattr(registry.get_skill("open_app"), "func", open_app)


def test_a_destructive_card_still_needs_a_yes_and_denies_without_a_confirmer(monkeypatch):
    _guard_open_app(monkeypatch)
    agent, _ = offline_agent(confirmer=None)
    turn = agent.ask("open firefox")
    assert CALLS == [] and "handled offline" in turn.reply       # the refusal text, not a launch


def test_a_declined_card_runs_nothing(monkeypatch):
    _guard_open_app(monkeypatch)
    asked = []
    agent, _ = offline_agent(confirmer=lambda a, d, danger: asked.append(a) or False)
    agent.ask("open firefox")
    assert len(asked) == 1 and "firefox" in asked[0] and CALLS == []


def test_an_approved_card_runs_it(monkeypatch):
    _guard_open_app(monkeypatch)
    agent, _ = offline_agent(confirmer=lambda *a: True)
    turn = agent.ask("open firefox")
    assert CALLS == [("open_app", {"app_name": "firefox"})] and "Launched firefox." in turn.reply


def test_the_profiles_allowed_set_still_applies():
    agent, _ = offline_agent()
    agent._allowed = frozenset({"focus_window"})
    turn = agent.ask("open firefox")
    assert CALLS == [] and turn.error == ""


# -- never retried later --------------------------------------------------------------------

def test_nothing_is_queued_or_retried_when_the_network_returns(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "STORE", tmp_path / "jobs.json")
    monkeypatch.setattr(jobs, "LOCK", tmp_path / "jobs.lock")
    agent, stub = offline_agent()
    turn = runtime.ask(agent, "open firefox", trigger="chat")
    assert turn.status == "done" and CALLS == [("open_app", {"app_name": "firefox"})]
    runtime.fail_orphans()
    runtime.sweep()
    assert jobs.load()["jobs"] == []
    calls_before = stub.calls
    stub.complete = lambda *a, **k: Reply(text="back online")       # the network returns
    runtime.fail_orphans()
    runtime.sweep()
    assert CALLS == [("open_app", {"app_name": "firefox"})] and stub.calls == calls_before


def test_the_run_is_recorded_and_can_be_told_apart_in_the_audit():
    agent, _ = offline_agent()
    runtime.ask(agent, "volume down", trigger="chat")
    assert [e for e in audit.tail(100, "agent.answer") if e.get("offline")]


# -- voice ----------------------------------------------------------------------------------

def _session(monkeypatch):
    events = []
    spoken = []
    monkeypatch.setattr(tts, "speak", lambda text, blocking=True: spoken.append(text) or "")
    session = voice.VoiceSession(agent=offline_agent()[0],
                                 observer=lambda kind, text, data=None: events.append((kind, text)),
                                 settings=voice.VoiceConfig(speak_replies=True))
    return session, events, spoken


def test_voice_without_local_recognition_says_so_and_how_to_install(monkeypatch):
    session, events, spoken = _session(monkeypatch)
    monkeypatch.setattr(llm.client(), "model_unavailable", lambda *a, **k: True)
    monkeypatch.setattr(voice.stt, "backend_name", lambda: "")
    monkeypatch.setattr(voice, "readiness", lambda: (True, []))
    assert session.run() == 0                                   # no crash, no listening
    assert any("faster-whisper" in text for kind, text in events if kind == "error")
    assert spoken and "faster-whisper" in spoken[0]


def test_voice_says_it_even_when_there_is_no_voice_to_speak_with(monkeypatch):
    session, events, _ = _session(monkeypatch)
    monkeypatch.setattr(llm.client(), "model_unavailable", lambda *a, **k: True)
    monkeypatch.setattr(voice.stt, "backend_name", lambda: "")
    monkeypatch.setattr(voice, "readiness", lambda: (False, ["No text-to-speech available."]))

    def broken(text, blocking=True):
        raise RuntimeError("no audio device")

    monkeypatch.setattr(tts, "speak", broken)
    assert session.run() == 0
    assert any("faster-whisper" in text for kind, text in events if kind == "error")


def test_voice_with_local_recognition_keeps_its_normal_flow(monkeypatch):
    session, events, spoken = _session(monkeypatch)
    monkeypatch.setattr(llm.client(), "model_unavailable", lambda *a, **k: True)
    monkeypatch.setattr(voice.stt, "backend_name", lambda: "faster-whisper")
    assert session._deaf_offline() is False
    # A network-only recogniser (Gemini) may still work: not blocked either.
    monkeypatch.setattr(voice.stt, "backend_name", lambda: "gemini")
    assert session._deaf_offline() is False
    # And the model being reachable never triggers the notice.
    monkeypatch.setattr(llm.client(), "model_unavailable", lambda *a, **k: False)
    monkeypatch.setattr(voice.stt, "backend_name", lambda: "")
    assert session._deaf_offline() is False and spoken == []


def test_a_local_transcript_goes_through_the_same_parser(monkeypatch):
    """The local pipeline hands the transcript to runtime.ask -> the agent."""
    session, events, spoken = _session(monkeypatch)
    turn = runtime.ask(session.agent, "firefox kholo", trigger="voice")
    assert CALLS == [("open_app", {"app_name": "firefox"})] and "handled offline" in turn.reply


def test_stt_detection_ignores_the_network_recogniser(monkeypatch):
    from kraveil.platform import stt

    monkeypatch.setattr(stt, "backend_name", lambda: "gemini")
    assert offline.local_stt_installed() is False
    monkeypatch.setattr(stt, "backend_name", lambda: "faster-whisper")
    assert offline.local_stt_installed() is True


# -- review round: desktop apps only, attended top level only, cancel, roles ---------------------

def test_offline_only_opens_installed_desktop_apps_never_a_path_binary(monkeypatch):
    monkeypatch.setattr(offline, "_launchable", REAL_LAUNCHABLE)
    from kraveil.platform import appreg
    from kraveil.platform import apps as apps_platform

    monkeypatch.setattr(appreg, "lookup", lambda name: None)
    monkeypatch.setattr(apps_platform, "resolve",
                        lambda q: (None, f"No application called '{q}'.") if q == "reboot"
                        else (object(), ""))
    agent, _ = offline_agent()
    refused = agent.ask("open reboot")
    assert "No application called 'reboot'" in refused.reply and CALLS == []
    assert "Launched firefox." in agent.ask("open firefox").reply
    assert CALLS == [("open_app", {"app_name": "firefox"})]


def test_launchable_rules(monkeypatch):
    from kraveil.platform import appreg
    from kraveil.platform import apps as apps_platform

    monkeypatch.setattr(apps_platform, "resolve", lambda q: (None, f"No application called '{q}'."))
    monkeypatch.setattr(appreg, "lookup",
                        lambda n: {"kind": "desktop"} if n == "browser" else {"kind": "cli"})
    assert REAL_LAUNCHABLE("browser") == (True, "")            # a learned desktop alias
    ok, why = REAL_LAUNCHABLE("htop")                          # a learned CLI is not an app
    assert ok is False and "htop" in why
    monkeypatch.setattr(apps_platform, "resolve",
                        lambda q: (None, "'x' matches several applications: a, b. Say which one."))
    assert REAL_LAUNCHABLE("x")[0] is True                     # the skill lists the candidates
    monkeypatch.setattr(apps_platform, "resolve", lambda q: (_ for _ in ()).throw(OSError("no dirs")))
    assert REAL_LAUNCHABLE("x")[0] is False                    # a failed check never launches


def test_an_unattended_or_delegated_agent_is_never_answered_offline():
    from kraveil.runtime import Parker

    agent, _ = offline_agent()
    agent.confirmer = Parker()
    turn = agent.ask("open firefox")
    assert CALLS == [] and offline.UNSUPPORTED not in turn.error and "no network" in turn.error
    child, _ = offline_agent()
    child.depth = 1
    turn = child.ask("open firefox")
    assert CALLS == [] and "no network" in turn.error


def test_a_stopped_request_is_not_answered_offline():
    import threading

    agent, stub = offline_agent()
    stop = threading.Event()

    def stopped_then_fail(messages, **kw):
        stop.set()                                              # Stop pressed during the failing call
        raise LLMError("no network")

    stub.complete = stopped_then_fail
    turn = agent.ask("open firefox", stop)
    assert CALLS == [] and "no network" in turn.error


def test_model_unavailable_follows_the_role_chain_and_profile_model(monkeypatch):
    agent, _ = _agent_with([Reply(text="x")])
    llm_client = agent._llm
    seen = []
    monkeypatch.setattr(llm_client, "_plan", lambda role, prefer: seen.append((role, prefer)) or [])
    assert llm_client.model_unavailable("utility", "zen:foo") is True
    assert seen == [("utility", "zen:foo")]


def test_bring_up_a_window_by_name():
    assert offline.parse("bring up the volume window") == offline.Intent("focus_window", {"query": "volume"})
