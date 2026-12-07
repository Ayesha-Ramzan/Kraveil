"""Wake by sound (#15): detector, listener, hand-off, suppression, privacy.

Synthetic stand-ins only. What they cannot prove (thresholds on a real
microphone in a real room) is listed in the PR for the owner to try.
"""

import array
import math
import random
import re
import threading
import time
import types
from pathlib import Path

import pytest

from kraveil import audit, config, voice, wake

SR = 16000


# ---------------------------------------------------------------------------
# Synthetic sounds
# ---------------------------------------------------------------------------

def quiet(rng, sec, amp=0.002):
    return [rng.gauss(0, amp) for _ in range(int(sec * SR))]


def burst(rng, amp, tau, length, lp=0.0, hp=False):
    out, y, prev = [], 0.0, 0.0
    for i in range(int(length * SR)):
        x = rng.gauss(0, 1)
        if hp:
            x, prev = (x - prev) / 1.4, x
        if lp:
            y = lp * y + (1 - lp) * x
            x = y * 2.2
        out.append(amp * x * math.exp(-(i / SR) / tau))
    return out


def clap(rng, amp=0.5):                      # broadband with some body
    return burst(rng, amp, 0.020, 0.15, lp=0.45)


def snap(rng, amp=0.5):                      # short and bright
    return burst(rng, amp, 0.0025, 0.05, hp=True)


def bump(rng, amp=0.7):                      # a single low thump
    return [amp * math.sin(2 * math.pi * 90 * i / SR) * math.exp(-(i / SR) / 0.05)
            for i in range(int(0.4 * SR))]


def slam(rng, amp=0.8):                      # door: low-passed, long decay
    return burst(rng, amp, 0.15, 0.8, lp=0.93)


def speech(rng, sec=2.0, amp=0.15):
    out = []
    for i in range(int(sec * SR)):
        t = i / SR
        env = abs(math.sin(2 * math.pi * 3.5 * t)) ** 0.7
        s = sum(math.sin(2 * math.pi * 120 * k * t) / k for k in range(1, 12))
        out.append(amp * min(1.0, t / 0.05) * env * s / 3 + rng.gauss(0, 0.002))
    return out


def steady(rng, sec=4.0, amp=0.05):
    return [rng.gauss(0, amp) for _ in range(int(sec * SR))]


def tone(rng, sec=3.0, amp=0.2):
    return [amp * (math.sin(2 * math.pi * 440 * i / SR)
                   + 0.5 * math.sin(2 * math.pi * 660 * i / SR)) / 1.5
            for i in range(int(sec * SR))]


def typing(rng, clicks=12, amp=0.25):
    out = []
    for _ in range(clicks):
        out += burst(rng, amp, 0.003, 0.03, hp=True) + quiet(rng, rng.uniform(0.09, 0.22))
    return out


def hihat(rng, beats=8, spacing=0.5, amp=0.3):
    out = []
    for _ in range(beats):
        c = burst(rng, amp, 0.004, 0.06, hp=True)
        out += c + [0.0] * (int(spacing * SR) - len(c))
    return out


def tv(rng, sec=4.0):
    return [a + b + c for a, b, c in zip(speech(rng, sec, 0.12), tone(rng, sec, 0.08),
                                         steady(rng, sec, 0.02))]


def seq(*parts):
    out = []
    for part in parts:
        out += part
    return out


def pcm(samples) -> bytes:
    return array.array("h", [max(-32768, min(32767, int(v * 32767))) for v in samples]).tobytes()


def detect(samples, **kw):
    detector = wake.Detector(**kw)
    data, out = pcm(samples), []
    for i in range(0, len(data), 2048):
        out += detector.feed(data[i:i + 2048])
    return out


@pytest.fixture
def rng():
    return random.Random(7)


def double_clap(rng):
    return seq(quiet(rng, 1), clap(rng), quiet(rng, 0.35), clap(rng), quiet(rng, 1.6))


def one_snap(rng):
    return seq(quiet(rng, 1), snap(rng), quiet(rng, 1.2))


# ---------------------------------------------------------------------------
# Detector
# ---------------------------------------------------------------------------

def test_two_claps_fire_once(rng):
    assert detect(double_clap(rng)) == ["double_clap"]


def test_one_clap_does_nothing(rng):
    assert detect(seq(quiet(rng, 1), clap(rng), quiet(rng, 1.6))) == []


def test_one_snap_fires(rng):
    assert detect(one_snap(rng)) == ["finger_snap"]


def test_two_snaps_are_not_a_snap(rng):
    # A snap must be isolated; two close together are something else.
    assert detect(seq(quiet(rng, 1), snap(rng), quiet(rng, 0.35), snap(rng), quiet(rng, 1.2))) == []


def test_claps_too_far_apart_do_nothing(rng):
    assert detect(seq(quiet(rng, 1), clap(rng), quiet(rng, 1.2), clap(rng), quiet(rng, 1.6))) == []


def test_three_claps_do_nothing(rng):
    claps = seq(quiet(rng, 1), clap(rng), quiet(rng, 0.35), clap(rng), quiet(rng, 0.35),
                clap(rng), quiet(rng, 1.6))
    assert detect(claps) == []


@pytest.mark.parametrize("name,make", [
    ("speech", lambda r: seq(quiet(r, 1), speech(r), quiet(r, 1))),
    ("steady noise", lambda r: steady(r)),
    ("single bump", lambda r: seq(quiet(r, 1), bump(r), quiet(r, 1.2))),
    ("two bumps", lambda r: seq(quiet(r, 1), bump(r), quiet(r, 0.35), bump(r), quiet(r, 1.2))),
    ("door slam", lambda r: seq(quiet(r, 1), slam(r), quiet(r, 1.2))),
    ("keyboard typing", lambda r: seq(quiet(r, 1), typing(r), quiet(r, 1.2))),
    ("music-like tone", lambda r: seq(quiet(r, 1), tone(r), quiet(r, 1))),
    ("periodic hi-hat music", lambda r: seq(quiet(r, 1), hihat(r), quiet(r, 1))),
    ("tv mix", lambda r: seq(quiet(r, 1), tv(r), quiet(r, 1))),
])
def test_background_sounds_never_trigger(name, make, rng):
    assert detect(make(rng)) == [], name


def test_each_trigger_is_independent(rng):
    assert detect(double_clap(rng), double_clap=False) == []
    assert detect(one_snap(rng), finger_snap=False) == []
    assert detect(double_clap(rng), finger_snap=False) == ["double_clap"]
    assert detect(one_snap(rng), double_clap=False) == ["finger_snap"]


def test_sensitivity_moves_the_threshold(rng):
    soft = seq(quiet(rng, 1), clap(rng, 0.07), quiet(rng, 0.35), clap(rng, 0.07), quiet(rng, 1.6))
    assert detect(soft, sensitivity=1.0) == ["double_clap"]
    assert detect(soft, sensitivity=0.0) == []


def test_gap_window_is_configurable(rng):
    wide = seq(quiet(rng, 1), clap(rng), quiet(rng, 1.2), clap(rng), quiet(rng, 1.6))
    assert detect(wide, gap_max=2.0) == ["double_clap"]


def test_detector_is_deterministic(rng):
    audio = double_clap(rng)
    assert detect(audio) == detect(audio)


def test_feed_accepts_bytes_in_any_chunking(rng):
    data = pcm(double_clap(rng))
    detector, out = wake.Detector(), []
    for i in range(0, len(data), 333):          # odd chunk sizes, odd byte counts
        out += detector.feed(data[i:i + 333])
    assert out == ["double_clap"]


def test_detector_keeps_no_audio(rng):
    detector = wake.Detector()
    detector.feed(pcm(double_clap(rng)))
    assert len(detector._pending) < detector._hop                    # less than 5 ms
    assert detector._window is None or len(detector._window) <= wake.WINDOW_HOPS
    # The only bytes it may hold: the odd half of a split 16-bit sample.
    held = [v for v in vars(detector).values() if isinstance(v, (bytes, bytearray)) and len(v) > 1]
    assert held == []


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

def test_defaults_are_all_off():
    defaults = config.DEFAULT_SETTINGS["voice"]["wake_triggers"]
    assert defaults["double_clap"] is False and defaults["finger_snap"] is False
    assert defaults["sensitivity"] == 0.5 and defaults["cooldown_seconds"] == 3.0


def test_settings_are_validated_and_clamped(monkeypatch):
    def with_(value):
        monkeypatch.setattr(config, "get", lambda key, default=None: value)
        return wake.triggers_config()

    assert with_({"sensitivity": 7})["sensitivity"] == 1.0
    assert with_({"sensitivity": -3})["sensitivity"] == 0.0
    assert with_({"sensitivity": "high"})["sensitivity"] == 0.5
    assert with_({"sensitivity": float("nan")})["sensitivity"] == 0.5
    assert with_({"cooldown_seconds": -5})["cooldown_seconds"] == 0.0
    assert with_({"double_clap": "yes"})["double_clap"] is True
    assert with_({"double_clap": 0})["double_clap"] is False
    assert with_("junk") ["double_clap"] is False
    cfg = with_({"clap_gap_min_seconds": 1.0, "clap_gap_max_seconds": 0.2})
    assert cfg["clap_gap_max_seconds"] > cfg["clap_gap_min_seconds"]


def test_nothing_runs_at_import():
    assert wake._listener._thread is None
    assert wake.status()["running"] is False


# ---------------------------------------------------------------------------
# Listener with a fake device
# ---------------------------------------------------------------------------

class FakeMic:
    """A microphone that fails on a double open and serves a script per open."""

    def __init__(self, scripts, fail=None):
        self.scripts = list(scripts)
        self.fail = fail
        self.opens = 0
        self.open_now = 0
        self.double_open = False
        self.drained = threading.Event()
        self.times: list[float] = []

    async def capture(self, put, astop, on_ready):
        import asyncio

        if self.fail is not None:
            self.opens += 1
            self.times.append(time.monotonic())
            raise self.fail
        if self.open_now:
            self.double_open = True
            raise RuntimeError("device busy: opened twice")
        self.open_now += 1
        self.opens += 1
        self.times.append(time.monotonic())
        try:
            on_ready()
            script = self.scripts.pop(0) if self.scripts else []
            data = pcm(script)
            for i in range(0, len(data), 2048):
                put(data[i:i + 2048])
                if i % 16384 == 0:
                    await asyncio.sleep(0)
            self.drained.set()
            await astop.wait()
        finally:
            self.open_now -= 1


class Events:
    def __init__(self):
        self.items: list[tuple[str, dict]] = []

    def __call__(self, event, **fields):
        self.items.append((event, fields))

    def names(self):
        return [name for name, _ in self.items]

    def of(self, name):
        return [fields for event, fields in self.items if event == name]


@pytest.fixture
def events(monkeypatch):
    recorded = Events()
    monkeypatch.setattr(audit, "record", recorded)
    return recorded


@pytest.fixture
def listener(monkeypatch, events):
    """A fresh listener with fast timings and both triggers on."""
    cfg = {"double_clap": True, "finger_snap": True, "sensitivity": 0.5,
           "cooldown_seconds": 0.3, "guard_seconds": 0.0,
           "clap_gap_min_seconds": 0.15, "clap_gap_max_seconds": 0.8}
    monkeypatch.setattr(wake, "triggers_config", lambda: dict(cfg))
    monkeypatch.setattr(wake, "BACKOFF_MAX", 0.01)
    monkeypatch.setattr(wake, "JOIN_TIMEOUT", 1.0)
    monkeypatch.setattr(wake, "HANDOFF_SECONDS", 0.3)
    inst = wake.Listener()
    inst._cfg = dict(cfg)
    inst.cfg = cfg
    yield inst
    inst.stop()


def wait_for(predicate, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_double_clap_calls_back_once_with_the_mic_already_released(listener, rng, events):
    mic = FakeMic([double_clap(rng)])
    seen = []

    def on_wake(trigger):
        seen.append((trigger, mic.open_now))          # the device must be closed here

    listener.set_callback(on_wake)
    assert listener.start(mic) is True
    assert wait_for(lambda: seen)
    assert seen == [("double_clap", 0)]
    assert events.of("wake.detected") == [{"trigger": "double_clap"}]


def test_one_clap_never_calls_back(listener, rng):
    mic = FakeMic([seq(quiet(rng, 1), clap(rng), quiet(rng, 1.6))])
    seen = []
    listener.set_callback(seen.append)
    listener.start(mic)
    assert mic.drained.wait(5)
    time.sleep(0.2)
    assert seen == []


def test_snap_calls_back(listener, rng):
    mic = FakeMic([one_snap(rng)])
    seen = []
    listener.set_callback(seen.append)
    listener.start(mic)
    assert wait_for(lambda: seen)
    assert seen == ["finger_snap"]


def test_only_enabled_triggers_listen(listener, rng, monkeypatch):
    monkeypatch.setattr(wake, "triggers_config", lambda: {**listener.cfg, "double_clap": False})
    mic = FakeMic([double_clap(rng)])
    seen = []
    listener.set_callback(seen.append)
    listener.start(mic)
    assert mic.drained.wait(5)
    time.sleep(0.2)
    assert seen == []


def test_start_with_everything_off_refuses_and_explains(listener, monkeypatch):
    monkeypatch.setattr(wake, "triggers_config",
                        lambda: {**listener.cfg, "double_clap": False, "finger_snap": False})
    mic = FakeMic([])
    assert listener.start(mic) is False
    assert mic.opens == 0
    status = listener.status()
    assert status["running"] is False and "no wake trigger" in status["last_error"]


def test_cooldown_keeps_the_mic_closed_and_ignores_a_second_pair(listener, rng):
    mic = FakeMic([double_clap(rng), double_clap(rng)])
    seen, woke_at = [], []

    def on_wake(trigger):
        seen.append(trigger)
        woke_at.append(time.monotonic())

    listener.set_callback(on_wake)
    listener.start(mic)
    assert wait_for(lambda: len(mic.times) >= 2)
    # The listener did not even reopen the device inside the cooldown.
    assert mic.times[1] - woke_at[0] >= listener.cfg["cooldown_seconds"] - 0.05
    assert mic.double_open is False


def test_a_pair_inside_the_cooldown_is_dropped_and_counted(listener, rng, events, monkeypatch):
    # Two double-claps in ONE stream, the second inside the cooldown window.
    stream = seq(double_clap(rng), double_clap(rng))
    monkeypatch.setattr(wake, "triggers_config", lambda: {**listener.cfg, "cooldown_seconds": 30.0})
    inst = wake.Listener()
    inst._cooldown_until = time.monotonic() + 30.0        # a wake just happened
    inst._resume_at = 0.0
    seen = []
    inst.set_callback(seen.append)
    mic = FakeMic([stream])
    inst.start(mic)
    assert mic.drained.wait(5)
    assert wait_for(lambda: inst._suppressed >= 1)         # the consumer has seen the pair
    inst.stop()
    assert seen == []
    assert events.of("wake.suppressed") and events.of("wake.suppressed")[0]["count"] >= 1


def test_no_detection_while_speaking(listener, rng, events):
    listener.suppress("speaking")
    mic = FakeMic([double_clap(rng)])
    seen = []
    listener.set_callback(seen.append)
    listener.start(mic)
    assert mic.drained.wait(5)
    time.sleep(0.2)
    assert seen == []
    assert listener.status()["state"] == "suppressed"
    listener.stop()
    assert events.of("wake.suppressed")[0]["count"] == 1


def test_speaking_guard_tail_after_release(listener, rng):
    listener.cfg["guard_seconds"] = 5.0
    listener._cfg = {**listener._cfg, "guard_seconds": 5.0}
    listener.suppress("speaking")
    listener.release("speaking")                           # starts a 5 s guard
    mic = FakeMic([double_clap(rng)])
    seen = []
    listener.set_callback(seen.append)
    listener.start(mic)
    assert mic.drained.wait(5)
    time.sleep(0.2)
    assert seen == []                                       # still inside the guard


def test_detection_resumes_after_release(listener, rng):
    listener.suppress("speaking")
    listener.release("speaking")                           # guard is 0 s
    mic = FakeMic([double_clap(rng)])
    seen = []
    listener.set_callback(seen.append)
    listener.start(mic)
    assert wait_for(lambda: seen)


def test_session_suppression_gives_the_mic_up_and_takes_it_back(listener, rng):
    mic = FakeMic([[], []])
    listener.start(mic)
    assert wait_for(lambda: listener.status()["state"] == "listening")
    assert listener.suppress("voice session", hard=True) is True
    assert mic.open_now == 0                                # released BEFORE suppress returned
    assert listener.status()["state"] == "paused"
    time.sleep(0.2)
    assert mic.opens == 1                                   # and not reopened while paused
    listener.release("voice session", hard=True)
    assert wait_for(lambda: mic.opens == 2)
    assert mic.double_open is False


def test_no_wake_during_a_session_even_if_a_clap_was_in_flight(listener, rng):
    mic = FakeMic([double_clap(rng)])
    seen = []
    listener.set_callback(seen.append)
    listener.suppress("voice session", hard=True)
    listener.start(mic)
    time.sleep(0.3)
    assert mic.opens == 0 and seen == []


def test_suppression_nests_by_reason(listener):
    listener.suppress("speaking")
    listener.suppress("speaking")
    listener.release("speaking")
    assert listener.status()["running"] is False
    assert listener._soft == {"speaking": 1}
    listener.release("speaking")
    assert listener._soft == {}
    listener.release("speaking")                            # an extra release is harmless
    assert listener._soft == {}


def test_suppressed_context_manager_releases_on_error(listener):
    with pytest.raises(RuntimeError):
        with listener.suppressed("speaking"):
            assert listener._soft
            raise RuntimeError("boom")
    assert listener._soft == {}


def test_callback_starts_the_voice_flow_and_passes_nothing_else(listener, rng):
    started = []

    def on_wake(*args, **kwargs):
        started.append((args, kwargs))

    listener.set_callback(on_wake)
    listener.start(FakeMic([double_clap(rng)]))
    assert wait_for(lambda: started)
    assert started == [(("double_clap",), {})]               # a trigger name, no text, no command


def test_a_late_session_start_does_not_race_the_listener_for_the_mic(listener, rng, monkeypatch):
    """The callback may start the session on another thread, seconds later."""
    monkeypatch.setattr(wake, "HANDOFF_SECONDS", 3.0)
    mic = FakeMic([double_clap(rng), []])
    claimed = threading.Event()
    results = {}

    def on_wake(trigger):
        def later():
            time.sleep(0.8)                             # slow start-up, longer than the cooldown
            results["claim"] = listener.suppress("voice session", hard=True)
            results["opens_at_claim"] = mic.opens
            claimed.set()
        threading.Thread(target=later, daemon=True).start()

    listener.set_callback(on_wake)
    listener.start(mic)
    assert claimed.wait(5)
    assert results == {"claim": True, "opens_at_claim": 1}      # not reopened in the gap
    listener.release("voice session", hard=True)
    assert wait_for(lambda: mic.opens == 2)                     # resumes once the session ends
    assert mic.double_open is False


def test_hard_suppression_right_after_start_never_leaks_the_device(listener):
    for _ in range(15):
        mic = FakeMic([[]])
        inst = wake.Listener()
        inst._cfg = dict(listener.cfg)
        inst.start(mic)
        assert inst.suppress("voice session", hard=True) is True
        assert mic.open_now == 0
        inst.release("voice session", hard=True)
        inst.stop()
        assert mic.open_now == 0 and mic.double_open is False


def test_stop_during_a_running_wake_action_then_start_is_refused(listener, rng, monkeypatch):
    monkeypatch.setattr(wake, "JOIN_TIMEOUT", 0.2)
    entered, release_cb = threading.Event(), threading.Event()

    def on_wake(trigger):
        entered.set()
        release_cb.wait(10)                             # a blocking voice session

    listener.set_callback(on_wake)
    mic = FakeMic([double_clap(rng)])
    listener.start(mic)
    assert entered.wait(5)
    listener.stop()                                     # the join times out: callback still running
    assert listener.start(FakeMic([])) is False
    assert "still stopping" in listener.status()["last_error"]
    release_cb.set()
    assert wait_for(lambda: not listener._thread.is_alive())
    assert listener.start(FakeMic([[]])) is True          # a clean restart afterwards


def test_listener_construction_reads_no_settings(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("settings read at construction")

    monkeypatch.setattr(config, "get", boom)
    wake.Listener()


# -- failure paths ----------------------------------------------------------

@pytest.mark.parametrize("error,message", [
    (RuntimeError("Device unavailable: busy"), "microphone busy"),
    (RuntimeError("Error querying device -1"), "no microphone found"),
    (ImportError("sounddevice"), "not installed"),
    (OSError("weird"), "microphone error"),
])
def test_capture_failure_is_one_clear_status_and_bounded_retries(listener, events, error, message,
                                                                 monkeypatch):
    monkeypatch.setattr(wake, "MAX_FAILURES", 3)
    mic = FakeMic([], fail=error)
    listener.start(mic)
    assert wait_for(lambda: listener.status()["state"] == "error")
    time.sleep(0.2)
    assert mic.opens == 3                                    # backoff, then it gives up: no storm
    status = listener.status()
    assert status["running"] is False
    assert message in status["last_error"]
    assert status["message"].startswith("wake sound off: ")
    errors = events.of("wake.error")
    assert errors and all("audio" not in str(e) for e in errors)
    assert errors[-1].get("fatal") is True


def test_a_stream_that_just_ends_is_a_failure_not_a_silent_exit(listener, monkeypatch):
    class Dies:
        async def capture(self, put, astop, on_ready):
            on_ready()

    monkeypatch.setattr(wake, "MAX_FAILURES", 2)
    listener.start(Dies())
    assert wait_for(lambda: listener.status()["state"] == "error")
    assert "stopped delivering" in listener.status()["last_error"]


def test_detector_exception_stops_cleanly_without_retrying(listener, rng, monkeypatch, events):
    def boom(self, data):
        raise ValueError("secret audio-derived detail")

    monkeypatch.setattr(wake.Detector, "feed", boom)
    mic = FakeMic([double_clap(rng)])
    listener.start(mic)
    assert wait_for(lambda: listener.status()["state"] == "error")
    time.sleep(0.2)
    assert mic.opens == 1 and mic.open_now == 0
    assert listener.status()["last_error"] == "detector failed (ValueError)"
    assert "secret" not in str(events.items)


def test_callback_exception_does_not_kill_the_listener(listener, rng, events):
    calls = []

    def bad(trigger):
        calls.append(trigger)
        raise RuntimeError("voice flow failed")

    listener.set_callback(bad)
    mic = FakeMic([double_clap(rng), double_clap(rng)])
    listener.start(mic)
    assert wait_for(lambda: len(calls) == 2)                 # it keeps listening afterwards
    assert any("wake action failed" in e.get("reason", "") for e in events.of("wake.error"))


def test_stop_releases_the_device_and_is_idempotent(listener, rng, events):
    mic = FakeMic([[]])
    listener.start(mic)
    assert wait_for(lambda: listener.status()["state"] == "listening")
    listener.stop()
    assert mic.open_now == 0
    assert listener.status()["running"] is False
    listener.stop()
    assert events.names().count("wake.started") == 1


def test_a_device_that_will_not_release_is_fatal_and_visible(listener, monkeypatch, events):
    stuck = threading.Event()

    class Stuck:
        async def capture(self, put, astop, on_ready):
            on_ready()
            import time as _t
            while not stuck.is_set():
                _t.sleep(0.05)                               # ignores astop: blocks the loop

    monkeypatch.setattr(wake, "JOIN_TIMEOUT", 0.2)
    listener.start(Stuck())
    assert wait_for(lambda: listener.status()["state"] == "listening")
    assert listener.suppress("voice session", hard=True) is False       # told the truth
    assert wait_for(lambda: listener.status()["state"] == "error")
    assert "did not release" in listener.status()["last_error"]
    assert events.of("wake.handoff_failed") == [{"reason": "voice session"}]
    assert not listener._device_closed.is_set()                          # still marked held
    listener.release("voice session", hard=True)
    assert listener.start(FakeMic([])) is False                          # never a second open
    assert "restart" in listener.status()["last_error"]
    stuck.set()


# -- privacy ---------------------------------------------------------------

ALLOWED_EVENTS = {"wake.started", "wake.stopped", "wake.detected", "wake.suppressed", "wake.error"}


def test_audit_carries_names_and_counts_only(listener, rng, events):
    listener.suppress("speaking")
    mic = FakeMic([double_clap(rng)])
    listener.start(mic)
    assert mic.drained.wait(5)
    listener.stop()
    assert set(events.names()) <= ALLOWED_EVENTS
    for _, fields in events.items:
        for value in fields.values():
            assert isinstance(value, (str, int, float, bool, list)) and not isinstance(value, bytes)
            assert not (isinstance(value, list) and any(not isinstance(v, str) for v in value))


def test_nothing_is_written_to_disk(listener, rng, tmp_path, monkeypatch):
    import builtins

    real_open = builtins.open
    writes = []

    def guarded(file, mode="r", *args, **kwargs):
        if any(flag in str(mode) for flag in "wax+"):
            writes.append(str(file))
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", guarded)
    monkeypatch.setattr(Path, "write_bytes", lambda *a, **k: writes.append("write_bytes"))
    monkeypatch.setattr(Path, "write_text", lambda *a, **k: writes.append("write_text"))
    monkeypatch.chdir(tmp_path)
    before = sorted(p.name for p in tmp_path.rglob("*"))
    seen = []
    listener.set_callback(seen.append)
    listener.start(FakeMic([double_clap(rng)]))
    assert wait_for(lambda: seen)
    listener.stop()
    assert writes == []
    assert sorted(p.name for p in tmp_path.rglob("*")) == before


def test_the_module_has_no_way_to_store_or_send_audio():
    source = Path(wake.__file__).read_text()
    code = re.sub(r'""".*?"""', "", source, flags=re.S)
    for forbidden in (r"\bopen\(", r"\.write", r"\bstt\b", r"\bllm\b", r"\bsocket\b", r"\burllib\b",
                      r"\brequests\b", r"\bhttpx\b", r"\bsubprocess\b", r"\bwave\b", r"\bpickle\b",
                      r"\bsounddevice\b.*\bimport\b"):
        assert not re.search(forbidden, code), forbidden


def test_the_capture_queue_is_bounded(listener, monkeypatch):
    """A stalled consumer drops audio; it never grows without limit."""
    release = threading.Event()
    sizes = []

    class Flood:
        async def capture(self, put, astop, on_ready):
            on_ready()
            for _ in range(wake.QUEUE_CHUNKS * 3):
                put(b"\0" * 2048)
            sizes.append("flooded")
            await astop.wait()

    monkeypatch.setattr(wake.Detector, "feed", lambda self, data: release.wait(1) and [])
    listener.start(Flood())
    assert wait_for(lambda: sizes)
    listener.stop()
    release.set()


# ---------------------------------------------------------------------------
# voice.py hook points
# ---------------------------------------------------------------------------

def _voice_session(monkeypatch):
    monkeypatch.setattr(voice.VoiceConfig, "from_settings",
                        classmethod(lambda cls: cls(speak_replies=True)), raising=False)
    return voice.VoiceSession(agent=types.SimpleNamespace(confirmer=None), settings=voice.VoiceConfig(speak_replies=True))


def test_voice_session_holds_a_hard_suppression_for_its_whole_run(monkeypatch):
    session = _voice_session(monkeypatch)
    inside = []
    monkeypatch.setattr(session, "_run_session",
                        lambda greeting="": inside.append(dict(wake._listener._hard)) or 3)
    assert session.run() == 3
    assert inside == [{"voice session": 1}]
    assert wake._listener._hard == {}


def test_voice_session_releases_the_mic_claim_even_when_it_crashes(monkeypatch):
    session = _voice_session(monkeypatch)

    def crash(greeting=""):
        raise RuntimeError("tts exploded")

    monkeypatch.setattr(session, "_run_session", crash)
    with pytest.raises(RuntimeError):
        session.run()
    assert wake._listener._hard == {}


def test_speaking_suppresses_the_listener_and_releases_after(monkeypatch):
    session = _voice_session(monkeypatch)
    seen = []

    def fake_speak(text, **kw):
        seen.append(dict(wake._listener._soft))
        return "ok"

    monkeypatch.setattr(voice.tts, "speak", fake_speak)
    session.say("hello there")
    assert seen == [{"speaking": 1}]
    assert wake._listener._soft == {}


def test_a_failing_tts_still_releases_the_suppression(monkeypatch):
    session = _voice_session(monkeypatch)

    def broken(text, **kw):
        raise OSError("no audio device")

    monkeypatch.setattr(voice.tts, "speak", broken)
    with pytest.raises(OSError):
        session.say("hello")
    assert wake._listener._soft == {}


@pytest.mark.parametrize("laptop", [True, False])
def test_live_session_hands_over_only_the_laptop_microphone(monkeypatch, laptop):
    from kraveil import live

    source = live.SoundDeviceSource() if laptop else live.NetworkAudio()
    session = live.LiveSession(source=source, sink=live.SoundDeviceSink())
    seen = []
    monkeypatch.setattr(session, "_run_models", lambda: seen.append(dict(wake._listener._hard)) or 0)
    session.run()
    assert seen == ([{"voice session": 1}] if laptop else [{}])
    assert wake._listener._hard == {}


def test_live_session_releases_the_claim_when_it_crashes(monkeypatch):
    from kraveil import live

    session = live.LiveSession(source=live.SoundDeviceSource(), sink=live.SoundDeviceSink())

    def crash():
        raise RuntimeError("connect failed")

    monkeypatch.setattr(session, "_run_models", crash)
    with pytest.raises(RuntimeError):
        session.run()
    assert wake._listener._hard == {}


def test_manual_and_spoken_wake_paths_work_with_the_listener_off(monkeypatch):
    # The listener is never started here: the spoken wake word is unchanged.
    monkeypatch.setattr(voice.VoiceConfig, "from_settings",
                        classmethod(lambda cls: cls(wake_word="kraveil")), raising=False)
    session = voice.VoiceSession(agent=types.SimpleNamespace(confirmer=None), settings=voice.VoiceConfig(wake_word="kraveil"))
    assert session._wake_word_ok("kraveil open firefox")[0] is True
    assert session._wake_word_ok("open firefox")[0] is False
    assert wake.status()["running"] is False
