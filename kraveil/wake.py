"""Wake by sound: two quick claps, or one finger snap (#15).

Two halves, both opt-in (``voice.wake_triggers``, every trigger off by default):

* :class:`Detector` - pure and deterministic. It is fed PCM16 mono audio and
  returns the triggers it recognised. No I/O, no clock, no files: time is the
  number of samples it has been given, so a test can play a synthetic clap.
* :class:`Listener` - a control thread that reads the microphone through the
  existing :class:`kraveil.live.AudioSource` protocol, feeds the detector and
  calls ``on_wake(trigger)``. It starts only when the owner calls ``start()``,
  never at import.

What a wake does: **only** the callback runs, with the trigger name. It carries
no text and no command; whatever is said afterwards goes through the usual agent,
``safety.enforce()`` and approvals. A sound can never execute anything.

Privacy, in code (tests prove each): audio exists only in the current chunk and
a handful of per-5ms energies - never in a file, a log, an audit record, a
queue longer than ~2 s, STT, or a model. The audit log gets trigger names,
start/stop, error reasons and suppressed *counts*, nothing from the sound.

Hard-won points (see hard-won-voice.md):

* One holder of the microphone at a time. The listener always closes the device
  *before* it calls ``on_wake``, and ``suppress(hard=True)`` (a voice session)
  blocks until the device is released. Reopening happens only after ``release``.
* Kraveil's own voice must not wake it: while speaking (plus a tail), during a
  session and during the cooldown after a wake, detections are dropped and
  counted.
* A broken microphone is one audit line and a status text, then exponential
  backoff and a hard limit - never a crash loop or a restart storm.
"""

from __future__ import annotations

import array
import asyncio
import contextlib
import math
import queue
import sys
import threading
import time
from typing import Any, Callable

from . import audit, config

SAMPLE_RATE = 16000
HOP_SECONDS = 0.005                  # 5 ms analysis hops
WINDOW_HOPS = 20                     # 100 ms to classify a transient
WARMUP_SECONDS = 0.25                # let the noise floor settle before listening for onsets

TRIGGERS = ("double_clap", "finger_snap")

MAX_FAILURES = 5                     # consecutive capture failures before giving up
BACKOFF_MAX = 60.0
JOIN_TIMEOUT = 3.0
HANDOFF_SECONDS = 15.0               # how long a wake may take to claim the mic before we resume
QUEUE_CHUNKS = 128                   # ~8 s of 1024-sample chunks: the most audio ever buffered


# ---------------------------------------------------------------------------
# Settings (validated and clamped on every read)
# ---------------------------------------------------------------------------

def _num(value: Any, default: float, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number:                       # NaN
        return default
    return min(high, max(low, number))


def _flag(value: Any) -> bool:
    return value is True or (isinstance(value, str) and value.strip().lower() in {"1", "true", "yes", "on"})


def triggers_config() -> dict[str, Any]:
    """``voice.wake_triggers`` with every field coerced into its valid range."""
    raw = config.get("voice.wake_triggers") or {}
    if not isinstance(raw, dict):
        raw = {}
    gap_min = _num(raw.get("clap_gap_min_seconds"), 0.15, 0.05, 2.0)
    gap_max = max(gap_min + 0.05, _num(raw.get("clap_gap_max_seconds"), 0.8, 0.1, 3.0))
    return {
        "double_clap": _flag(raw.get("double_clap")),
        "finger_snap": _flag(raw.get("finger_snap")),
        "sensitivity": _num(raw.get("sensitivity"), 0.5, 0.0, 1.0),
        "cooldown_seconds": _num(raw.get("cooldown_seconds"), 3.0, 0.0, 60.0),
        "guard_seconds": _num(raw.get("guard_seconds"), 1.0, 0.0, 10.0),
        "clap_gap_min_seconds": gap_min,
        "clap_gap_max_seconds": gap_max,
    }


# ---------------------------------------------------------------------------
# The detector
# ---------------------------------------------------------------------------

class Detector:
    """Recognise a double clap and a finger snap in a PCM16 mono stream.

    Method, kept deliberately simple so it can be explained and tuned:

    1. 5 ms hops: RMS energy ``e`` and the energy of the second difference ``d2``
       (a cheap high-pass; ``d2 / 6e`` is ~1 for white noise and ~0 for a thump).
    2. An *onset* is a hop far above the slowly-adapting noise floor, above an
       absolute level, and much louder than the 20 ms before it. Speech, music
       and steady noise rise slowly or sit on the floor; a clap does not.
    3. 100 ms after an onset the transient is classified by how fast it decays
       and how high-frequency it is: a snap is very short and bright, a clap a
       little longer; a slam, a bump, speech or a long tone is neither.
    4. Patterns, in sample time: ``double_clap`` = two clap onsets
       ``gap_min..gap_max`` apart, preceded and followed by quiet; ``finger_snap``
       = one snap, isolated. The isolation rule is what rejects typing, periodic
       music and a run of bangs: anything else near the sound cancels it.
    """

    def __init__(self, *, double_clap: bool = True, finger_snap: bool = True,
                 sensitivity: float = 0.5, sample_rate: int = SAMPLE_RATE,
                 gap_min: float = 0.15, gap_max: float = 0.8,
                 settle_seconds: float = 0.7, snap_settle_seconds: float = 0.65,
                 quiet_before_seconds: float = 0.6) -> None:
        s = _num(sensitivity, 0.5, 0.0, 1.0)
        self.double_clap, self.finger_snap = bool(double_clap), bool(finger_snap)
        self.sample_rate = int(sample_rate)
        self._hop = max(8, int(self.sample_rate * HOP_SECONDS))
        # Higher sensitivity = easier to trigger.
        self._onset_ratio = 14.0 - 10.0 * s
        self._min_level = 0.09 - 0.07 * s
        self._rise_ratio = 4.0
        self._snap_hf = 0.50 - 0.20 * s
        self._clap_hf = 0.16 - 0.08 * s
        self._snap_decay_ms = 10.0
        self._clap_decay_ms = 80.0
        hops = lambda seconds: max(1, int(round(seconds / HOP_SECONDS)))   # noqa: E731
        self._gap_min, self._gap_max = hops(gap_min), hops(gap_max)
        self._settle, self._snap_settle = hops(settle_seconds), hops(snap_settle_seconds)
        self._quiet_before = hops(quiet_before_seconds)
        self._warmup = hops(WARMUP_SECONDS)
        self.reset()

    # -- state -----------------------------------------------------------

    def reset(self, keep_floor: bool = False) -> None:
        floor = getattr(self, "_floor", None) if keep_floor else None
        self._odd = b""                          # at most one byte of a split sample
        self._pending: list[float] = []          # < one hop of samples
        self._x1 = self._x2 = 0.0
        self._floor = floor
        self._recent = [0.0, 0.0, 0.0, 0.0]
        self._hops = 0 if floor is None else self._warmup
        self._window: list[tuple[float, float]] | None = None     # (energy, d2) per hop
        self._events: list[list] = []            # [onset_hop, class|None]

    # -- input -----------------------------------------------------------

    def feed(self, pcm: Any) -> list[str]:
        """Consume audio, return the triggers recognised in it (usually ``[]``)."""
        if isinstance(pcm, (bytes, bytearray, memoryview)):
            data = array.array("h")
            # A chunk may end mid-sample: carry the odd byte to the next feed,
            # or every later sample is shifted by one byte (noise, not audio).
            raw = self._odd + bytes(pcm)
            self._odd = raw[len(raw) // 2 * 2:]
            data.frombytes(raw[: len(raw) // 2 * 2])
            if sys.byteorder == "big":
                data.byteswap()
            samples: Any = data
        else:
            samples = pcm
        out: list[str] = []
        pending = self._pending
        hop = self._hop
        for value in samples:
            pending.append(float(value) / 32768.0)
            if len(pending) >= hop:
                fired = self._hop_done(pending)
                pending.clear()
                if fired:
                    out.append(fired)
        return out

    # -- one hop ---------------------------------------------------------

    def _hop_done(self, block: list[float]) -> str | None:
        n = len(block)
        e = d2 = 0.0
        x1, x2 = self._x1, self._x2
        for x in block:
            e += x * x
            d = x - 2.0 * x1 + x2
            d2 += d * d
            x2, x1 = x1, x
        self._x1, self._x2 = x1, x2
        rms = math.sqrt(e / n)
        d2 /= n
        self._hops += 1
        hop_no = self._hops

        if self._floor is None:
            self._floor = max(rms, 2e-4)
        prior = sum(self._recent) / 4.0
        self._recent = self._recent[1:] + [rms]

        if self._window is not None:
            self._window.append((rms * rms, d2))
            if len(self._window) >= WINDOW_HOPS:
                self._classify(hop_no)
        elif hop_no > self._warmup:
            floor = max(self._floor, 2e-4)
            if (rms >= self._onset_ratio * floor and rms >= self._min_level
                    and rms >= self._rise_ratio * max(prior, 1e-5)):
                self._window = [(rms * rms, d2)]
                self._events.append([hop_no, None])
        # The floor follows the room slowly upward and quickly downward; it
        # never follows a transient (those are inside a window or an onset).
        if self._window is None and not (self._events and hop_no - self._events[-1][0] < 3):
            rate = 0.05 if rms < self._floor else 0.005
            self._floor = max(2e-4, self._floor + rate * (rms - self._floor))
        return self._patterns(hop_no)

    def _classify(self, hop_no: int) -> None:
        window, self._window = self._window or [], None
        energies = [w[0] for w in window]
        peak_at = max(range(len(energies)), key=energies.__getitem__)
        peak = math.sqrt(energies[peak_at])
        decay_hops = next((i - peak_at for i in range(peak_at + 1, len(energies))
                           if math.sqrt(energies[i]) < 0.25 * peak), None)
        total_e = sum(energies) or 1e-12
        hf = sum(w[1] for w in window) / (6.0 * total_e)
        decay_ms = None if decay_hops is None else decay_hops * HOP_SECONDS * 1000.0
        cls = "other"
        if decay_ms is not None:
            if decay_ms <= self._snap_decay_ms and hf >= self._snap_hf:
                cls = "snap"
            elif decay_ms <= self._clap_decay_ms and hf >= self._clap_hf:
                cls = "clap"
        self._events[-1][1] = cls

    def _patterns(self, now: int) -> str | None:
        events = self._events
        if events and now - events[0][0] > 600:                    # ~3 s: nothing can still matter
            del events[0]
        if not events or self._window is not None:
            return None
        last = events[-1]
        before = events[-2] if len(events) >= 2 else None
        if (self.finger_snap and last[1] == "snap" and now - last[0] >= self._snap_settle
                and (before is None or last[0] - before[0] >= self._quiet_before)):
            # Keep the history (marked used): clearing it would hide the beat
            # before the next one, and a hi-hat pattern would fire on every hit.
            last[1] = "used"
            return "finger_snap"
        if self.double_clap and len(events) >= 2 and last[1] == "clap" and before[1] == "clap":
            first_before = events[-3] if len(events) >= 3 else None
            gap = last[0] - before[0]
            if (self._gap_min <= gap <= self._gap_max
                    and (first_before is None or before[0] - first_before[0] >= self._quiet_before)
                    and now - last[0] >= self._settle):
                last[1] = before[1] = "used"
                return "double_clap"
        return None


# ---------------------------------------------------------------------------
# The listener
# ---------------------------------------------------------------------------

class _CaptureFailed(Exception):
    """The microphone could not be opened or stopped delivering audio."""


def _explain(exc: BaseException) -> str:
    """A short, honest reason for a capture failure (never audio, never a path)."""
    if isinstance(exc, ImportError):
        return "microphone support (sounddevice) is not installed"
    text = str(exc).lower()
    if any(word in text for word in ("busy", "in use", "already", "exclusive")):
        return "microphone busy"
    if any(word in text for word in ("no default", "no input", "invalid device", "no device",
                                     "not found", "unavailable", "querying device")):
        return "no microphone found"
    return f"microphone error ({type(exc).__name__})"


class Listener:
    """Owns the capture thread, the detector and the hand-off rules."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.RLock()
        self._callback: Callable[[str], None] | None = None
        self._source_factory: Callable[[], Any] | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._wakeup = threading.Event()
        self._device_closed = threading.Event()
        self._device_closed.set()
        self._soft: dict[str, int] = {}
        self._hard: dict[str, int] = {}
        self._guard_until = 0.0
        self._cooldown_until = 0.0
        self._resume_at = 0.0
        self._backoff_until = 0.0
        self._failures = 0
        self._suppressed = 0
        self._last_error = ""
        self._state = "off"
        self._stuck = False
        # Static defaults: reading settings here would run at import time and
        # load the real settings.json into every test and every `import voice`.
        self._cfg: dict[str, Any] = {
            "double_clap": False, "finger_snap": False, "sensitivity": 0.5,
            "cooldown_seconds": 3.0, "guard_seconds": 1.0,
            "clap_gap_min_seconds": 0.15, "clap_gap_max_seconds": 0.8}

    # -- public API ------------------------------------------------------

    def set_callback(self, fn: Callable[[str], None] | None) -> None:
        self._callback = fn

    def start(self, source: Any = None) -> bool:
        """Start listening. False (with a reason in ``status()``) when nothing can run."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                if self._stop.is_set():
                    # Stopping while a wake action still runs: a second control
                    # thread would fight the first over the microphone.
                    self._last_error = "still stopping; try again in a moment"
                    return False
                return True
            if self._stuck:
                self._last_error = "microphone did not release; restart Kraveil"
                self._state = "error"
                return False
            cfg = triggers_config()
            enabled = [name for name in TRIGGERS if cfg[name]]
            if not enabled:
                self._cfg, self._state = cfg, "off"
                self._last_error = "no wake trigger is turned on"
                return False
            self._cfg = cfg
            self._source_factory = (lambda: source) if source is not None else _default_source
            self._stop = stop = threading.Event()       # one stop flag per run
            self._failures = 0
            self._last_error = ""
            self._resume_at = self._backoff_until = 0.0
            self._state = "starting"
            audit.record("wake.started", triggers=enabled, sensitivity=cfg["sensitivity"])
            self._thread = threading.Thread(target=self._run, args=(stop,),
                                            name="kraveil-wake", daemon=True)
            self._thread.start()
            return True

    def stop(self) -> None:
        thread = self._thread
        self._stop.set()
        self._wakeup.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(JOIN_TIMEOUT + 1.0)
        with self._lock:
            if thread is None or not thread.is_alive():
                self._thread = None
            self._flush_suppressed()
            if self._state != "error":
                self._state = "off"
        audit.record("wake.stopped")

    def suppress(self, reason: str, *, hard: bool = False) -> bool:
        """Ignore wake sounds until ``release``. ``hard`` also gives the microphone
        up: the call returns only once the device is closed (False on timeout), so
        the caller can open it safely."""
        with self._lock:
            book = self._hard if hard else self._soft
            book[reason] = book.get(reason, 0) + 1
        if not hard:
            return True
        self._wakeup.set()
        closed = self._device_closed.wait(JOIN_TIMEOUT + 1.0)
        if not closed:
            audit.record("wake.handoff_failed", reason=reason)
        return closed

    def release(self, reason: str, *, hard: bool = False) -> None:
        with self._lock:
            book = self._hard if hard else self._soft
            if book.get(reason, 0) <= 1:
                book.pop(reason, None)
            else:
                book[reason] -= 1
            # Our own voice and a session's tail must not wake us: guard a moment.
            until = self._clock() + self._cfg["guard_seconds"]
            self._guard_until = max(self._guard_until, until)
            if hard and not self._hard:
                # The session has claimed and ended the microphone: the
                # hand-off window set by a wake no longer applies.
                self._resume_at = max(self._cooldown_until, until)
        self._wakeup.set()

    @contextlib.contextmanager
    def suppressed(self, reason: str, *, hard: bool = False):
        self.suppress(reason, hard=hard)
        try:
            yield
        finally:
            self.release(reason, hard=hard)

    def status(self) -> dict[str, Any]:
        with self._lock:
            enabled = [name for name in TRIGGERS if self._cfg.get(name)]
            running = bool(self._thread and self._thread.is_alive())
            state = self._state if running or self._state == "error" else "off"
            if running and self._hard:
                state = "paused"
            elif running and self._soft:
                state = "suppressed"
            message = {
                "listening": "wake sound on",
                "starting": "wake sound starting",
                "paused": "wake sound paused: a voice session is active",
                "suppressed": "wake sound paused: Kraveil is speaking",
            }.get(state, "")
            if state in ("off", "error"):
                message = "wake sound off" + (f": {self._last_error}" if self._last_error else "")
            return {"running": running, "state": state, "triggers": enabled,
                    "sensitivity": self._cfg.get("sensitivity", 0.5),
                    "last_error": self._last_error, "message": message}

    # -- the control thread ---------------------------------------------

    def _blocked(self, now: float) -> bool:
        return bool(self._soft or self._hard or now < self._guard_until
                    or now < self._cooldown_until)

    def _flush_suppressed(self) -> None:
        if self._suppressed:
            audit.record("wake.suppressed", count=self._suppressed)
            self._suppressed = 0

    def _run(self, stop: threading.Event) -> None:
        cfg = self._cfg
        try:
            while not stop.is_set():
                with self._lock:
                    now = self._clock()
                    hold = bool(self._hard) or now < self._resume_at or now < self._backoff_until
                    if not hold:
                        self._device_closed.clear()        # claimed before anyone can look
                if hold:
                    if self._state not in ("error",):
                        self._state = "paused" if self._hard else "starting"
                    self._wakeup.wait(0.05)
                    self._wakeup.clear()
                    continue
                try:
                    outcome = self._session(cfg, stop)
                except _CaptureFailed as exc:
                    self._device_closed.set()
                    if not self._failed(str(exc)):
                        return
                    continue
                except Exception as exc:                   # the detector: never retry blindly
                    self._device_closed.set()
                    self._fatal(f"detector failed ({type(exc).__name__})")
                    return
                finally:
                    if not self._stuck:
                        self._device_closed.set()
                if outcome and outcome.startswith("trigger:"):
                    self._woke(outcome.split(":", 1)[1], cfg)
        finally:
            if not self._stuck:
                self._device_closed.set()

    def _failed(self, reason: str) -> bool:
        """Record a capture failure. True = try again after a backoff."""
        self._failures += 1
        self._last_error = reason
        audit.record("wake.error", reason=reason, failures=self._failures)
        if self._failures >= MAX_FAILURES:
            self._fatal(reason)
            return False
        self._backoff_until = self._clock() + min(BACKOFF_MAX, 2.0 ** self._failures)
        self._state = "starting"
        return True

    def _fatal(self, reason: str) -> None:
        self._last_error = reason
        self._state = "error"
        audit.record("wake.error", reason=reason, fatal=True)

    def _woke(self, trigger: str, cfg: dict[str, Any]) -> None:
        now = self._clock()
        self._cooldown_until = now + cfg["cooldown_seconds"]
        # The callback may start the voice session on another thread and take
        # seconds to claim the microphone. Do not reopen it in that window:
        # hold off for the hand-off period, or until the session claims and
        # releases it (release() then resumes after the cooldown/guard only).
        self._resume_at = max(self._resume_at, self._cooldown_until, now + HANDOFF_SECONDS)
        audit.record("wake.detected", trigger=trigger)
        callback = self._callback
        if callback is None:
            return
        try:
            callback(trigger)                  # the device is already closed here
        except Exception as exc:
            self._last_error = f"wake action failed ({type(exc).__name__})"
            audit.record("wake.error", reason=self._last_error)

    def _session(self, cfg: dict[str, Any], stop: threading.Event) -> str | None:
        """Hold the microphone until a trigger, a hard suppression or a stop.

        Returns ``"trigger:<name>"``, ``"hard"`` or ``"stop"``; raises
        ``_CaptureFailed``. The device is closed in every case before returning.
        """
        detector = Detector(
            double_clap=cfg["double_clap"], finger_snap=cfg["finger_snap"],
            sensitivity=cfg["sensitivity"], gap_min=cfg["clap_gap_min_seconds"],
            gap_max=cfg["clap_gap_max_seconds"])
        source = self._source_factory()
        chunks: queue.Queue = queue.Queue(maxsize=QUEUE_CHUNKS)
        ready, done = threading.Event(), threading.Event()
        holder: dict[str, Any] = {}
        errors: list[BaseException] = []
        abort = threading.Event()

        def put(chunk: bytes) -> None:
            try:
                chunks.put_nowait(chunk)
            except queue.Full:                  # a stalled consumer drops audio, it never grows
                with contextlib.suppress(queue.Empty):
                    chunks.get_nowait()
                with contextlib.suppress(queue.Full):
                    chunks.put_nowait(chunk)

        def capture() -> None:
            async def main() -> None:
                holder["loop"] = asyncio.get_running_loop()
                holder["astop"] = asyncio.Event()
                if abort.is_set():              # told to stop before we even opened: do not open
                    return
                await source.capture(put, holder["astop"], ready.set)

            try:
                asyncio.run(main())
            except BaseException as exc:        # noqa: BLE001 - reported to the control thread
                errors.append(exc)
            finally:
                done.set()

        worker = threading.Thread(target=capture, name="kraveil-wake-capture", daemon=True)
        worker.start()
        outcome: str | None = None
        try:
            while True:
                if stop.is_set():
                    outcome = "stop"
                    break
                if self._hard:
                    outcome = "hard"
                    break
                if done.is_set():
                    if errors:
                        raise _CaptureFailed(_explain(errors[0])) from None
                    raise _CaptureFailed("microphone stopped delivering audio")
                if ready.is_set() and self._state != "listening":
                    self._state = "listening"
                    self._failures = 0
                try:
                    chunk = chunks.get(timeout=0.1)
                except queue.Empty:
                    continue
                for trigger in detector.feed(chunk):
                    if self._blocked(self._clock()):
                        self._suppressed += 1
                        detector.reset(keep_floor=True)
                        continue
                    outcome = f"trigger:{trigger}"
                    break
                if outcome:
                    break
        finally:
            # Release the device FIRST, whatever happened. The capture thread
            # may still be starting (no loop yet): wait for it to publish its
            # stop event, or the open that follows would never be closed.
            abort.set()
            deadline = time.monotonic() + JOIN_TIMEOUT
            while "astop" not in holder and not done.is_set() and time.monotonic() < deadline:
                time.sleep(0.005)
            loop, astop = holder.get("loop"), holder.get("astop")
            if loop is not None and astop is not None:
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(astop.set)
            worker.join(JOIN_TIMEOUT)
            if worker.is_alive():
                self._stuck = True
                self._device_closed.clear()
                self._fatal("microphone did not release")
                stop.set()
            else:
                self._device_closed.set()
            self._flush_suppressed()
        return outcome


def _default_source() -> Any:
    from .live import SoundDeviceSource

    return SoundDeviceSource()


# ---------------------------------------------------------------------------
# Module API (one listener per process)
# ---------------------------------------------------------------------------

_listener = Listener()


def status() -> dict[str, Any]:
    return _listener.status()


def start(source: Any = None) -> bool:
    return _listener.start(source)


def stop() -> None:
    _listener.stop()


def set_callback(fn: Callable[[str], None] | None) -> None:
    _listener.set_callback(fn)


def suppress(reason: str, *, hard: bool = False) -> bool:
    return _listener.suppress(reason, hard=hard)


def release(reason: str, *, hard: bool = False) -> None:
    _listener.release(reason, hard=hard)


def suppressed(reason: str, *, hard: bool = False):
    return _listener.suppressed(reason, hard=hard)
