"""Voice conversation.

Two modes, because the original's mechanism needs a key the user may not have:

``local`` (default)
    mic → faster-whisper → the normal agent loop → edge-tts.
    Works with any LLM backend, including the Cline CLI, and needs no key.

``live``
    The original Kraveil pipeline: a single Gemini Live websocket doing
    speech-in, reasoning and speech-out (``response_modalities=["AUDIO"]``,
    voice ``voice.live_voice``). Restores the original behaviour, but requires a
    Gemini key with native-audio access.

Local mode speaks through edge-tts. :func:`synthesize` gives other surfaces
(typed questions in the web UI) the same Gemini voice Live uses.
"""

from __future__ import annotations

import io
import re
import threading
import time
import wave
from dataclasses import dataclass, field
from typing import Callable

from . import audit, config, runtime, wake
from .agent import Agent, _normalize_observer, make_agent
from .platform import mic, stt, tts
from .safety import Confirmer

# (kind, text) — kind is: listening, heard, thinking, speaking, error, info
VoiceObserver = Callable[..., None]   # (kind, text) or (kind, text, data)

# Things the user can say to end the session.
STOP_PHRASES = (
    "stop listening", "exit voice", "quit voice", "stop voice",
    "voice off", "goodbye kraveil", "that's all", "thats all",
)

# Said before a destructive action when there is no terminal to prompt in.
CONFIRM_ASK = "That is a destructive action. Say yes to continue, or no to cancel."
YES_WORDS = ("yes", "yeah", "yep", "go ahead", "do it", "confirm", "affirmative", "sure")
NO_WORDS = ("no", "nope", "cancel", "stop", "don't", "dont", "negative")


@dataclass
class VoiceConfig:
    """Tunables for a voice session."""

    speak_replies: bool = True
    silence_seconds: float = 1.2
    max_utterance_seconds: float = 30.0
    start_timeout: float = 300.0
    wake_word: str = ""
    confirm_by_voice: bool = True
    max_reply_chars: int = 700
    # 0 means calibrate against the room; set it to override a bad auto value.
    silence_threshold: float = 0.0

    @classmethod
    def from_settings(cls) -> "VoiceConfig":
        return cls(
            speak_replies=bool(config.get("voice.speak_replies", True)),
            silence_seconds=float(config.get("voice.silence_seconds", 1.2)),
            max_utterance_seconds=float(config.get("voice.max_utterance_seconds", 30.0)),
            start_timeout=float(config.get("voice.start_timeout", 300.0)),
            wake_word=str(config.get("voice.wake_word", "") or ""),
            confirm_by_voice=bool(config.get("voice.confirm_by_voice", True)),
            max_reply_chars=int(config.get("voice.max_reply_chars", 700)),
            silence_threshold=float(config.get("voice.silence_threshold", 0.0) or 0.0),
        )


def readiness() -> tuple[bool, list[str]]:
    """Can we run a voice session? Returns (ok, problems)."""
    problems: list[str] = []

    if not mic.backend_name():
        problems.append(mic.status())
    if not stt.backend_name():
        problems.append(stt.status())
    if not tts.available():
        problems.append("No text-to-speech available. Install:  sudo pacman -S mpv")

    return (not problems), problems


def _mode_line() -> str:
    """The configured preference *and* what it currently resolves to.

    Printing the setting alone was misleading once "auto" existed — it says
    what you asked for, not what would actually start.
    """
    preference = str(config.get("voice.mode", "auto") or "auto")
    resolved, problem = resolve_mode()
    if not resolved:
        return f"{preference} — cannot start: {problem.splitlines()[0]}"
    return preference if resolved == preference else f"{preference} → {resolved}"


def status() -> str:
    """Human-readable voice readiness report."""
    lines = [
        f"Mode      : {_mode_line()}",
        f"Microphone: {mic.status()}",
        f"Recognition: {stt.status()}",
        f"Speech    : {'ready' if tts.available() else 'unavailable'} "
        f"(voice {config.get('voice.tts_voice', 'en-US-GuyNeural')})",
    ]
    ok, problems = readiness()
    if ok:
        lines.append("Voice mode is ready.")
    else:
        lines.append("Not ready:")
        lines += [f"  - {p}" for p in problems]
    return "\n".join(lines)


def self_test(observer: VoiceObserver | None = None) -> str:
    """Exercise the whole chain once and report each stage on its own.

    Microphone, recognition and speech output are checked independently: a
    machine with no microphone used to stop at the first stage, so a broken TTS
    (edge-tts 403) stayed hidden behind it. Live capture is the only part that
    needs someone actually speaking, and it runs only when mic and recognition
    both came up.
    """
    def say(kind: str, text: str) -> None:
        if observer:
            observer(kind, text)

    lines: list[str] = []
    verdict: dict[str, str] = {}

    # 1. Input device health.
    mic_ok = False
    if not mic.backend_name():
        lines.append(f"--- microphone ---\nUnavailable: {mic.status()}")
        verdict["microphone"] = "FAILED"
    else:
        say("info", "checking the microphone (stay quiet for 3 seconds)…")
        try:
            report = mic.health(3.0)
            lines.append("--- microphone ---")
            lines.append(report.report())
            mic_ok = True
            verdict["microphone"] = "ok"
        except mic.MicError as exc:
            lines.append(f"--- microphone ---\nMicrophone check failed: {exc}")
            verdict["microphone"] = "FAILED"

    # 2. Speech recognition model.
    stt_ok = False
    if not stt.backend_name():
        lines.append(f"\n--- recognition ---\nUnavailable: {stt.status()}")
        verdict["recognition"] = "FAILED"
    else:
        say("info", "loading the speech model…")
        try:
            stt.preload()
            lines.append(f"\n--- recognition ---\n{stt.status()}")
            stt_ok = True
            verdict["recognition"] = "ok"
        except stt.STTError as exc:
            lines.append(f"\n--- recognition ---\nRecognition FAILED: {exc}")
            verdict["recognition"] = "FAILED"

    # 3. Speech output - always reached, whatever happened above.
    lines.append("\n--- speech output ---")
    if not tts.available():
        lines.append("No text-to-speech available. Install:  sudo pacman -S mpv")
        verdict["speech output"] = "FAILED"
    else:
        say("info", "testing speech output…")
        prompt = "Say a short sentence now." if (mic_ok and stt_ok) else "Voice test."
        spoken = tts.speak(prompt, blocking=True)
        lines.append(spoken)
        problem = tts_problem(spoken)
        if problem:
            lines.append(f"Speech output problem: {problem}")
            lines.append(
                "Fix: upgrade edge-tts (pip install -U 'edge-tts>=7.3.1'; 7.2.x gets "
                "HTTP 403 from Microsoft) or install an offline voice "
                "(sudo pacman -S espeak-ng)."
            )
            verdict["speech output"] = "FAILED"
        else:
            verdict["speech output"] = "ok"

    # 4. Real capture and transcription, only when both inputs are usable.
    if mic_ok and stt_ok:
        lines.append(_live_capture_stage(say, verdict))
    else:
        lines.append("\n--- live capture ---\nSkipped: needs a working microphone and recognition.")
        verdict["live capture"] = "skipped"

    lines.append("\n--- summary ---")
    lines += [f"{name:14}: {state}" for name, state in verdict.items()]
    if all(v == "ok" for v in verdict.values()):
        lines.append("All four stages worked. Voice mode is good to go.")
    return "\n".join(lines)


def _live_capture_stage(say, verdict: dict[str, str]) -> str:
    """Record one utterance, transcribe it. Returns its report section."""
    verdict["live capture"] = "FAILED"
    out = ["\n--- live capture ---"]
    say("info", "say a short sentence now…")
    result = mic.listen(
        silence_threshold=float(config.get("voice.silence_threshold", 0.0) or 0.0),
        silence_seconds=1.2,
        max_seconds=15.0,
        start_timeout=20.0,
    )
    if not result.ok:
        out.append(f"Captured nothing ({result.reason}).")
        out.append(
            "If you did speak, the threshold is too high for this input. Set it "
            'by hand:  {"voice": {"silence_threshold": 0.35}}'
        )
        return "\n".join(out)

    out.append(f"Captured {result.seconds:.1f}s of audio.")
    try:
        heard = stt.transcribe(result.path)
    except stt.STTError as exc:
        out.append(f"Transcription FAILED: {exc}")
        return "\n".join(out)
    finally:
        try:
            result.path.unlink(missing_ok=True)
        except OSError:
            pass

    out.append(f"Transcribed: {heard!r}")
    if not heard.strip():
        out.append("Audio was captured but no words were recognised.")
        return "\n".join(out)
    say("heard", heard)
    verdict["live capture"] = "ok"
    return "\n".join(out)


_TTS_FAILURES = ("Text-to-speech is unavailable", "No audio player", "Could not play")


def tts_problem(result: str) -> str:
    """Return a human-readable problem if a ``tts.speak`` result means no sound.

    ``tts.speak`` reports failure as a plain string, and edge-tts 7.2.x gets a
    403 from Microsoft's endpoint (seen 2026-10-25, fixed by edge-tts>=7.3.1),
    so callers that ignored the result went mute without any sign of it. An
    espeak fallback is audible but is still worth flagging: edge-tts is down.
    """
    result = result or ""
    if result.startswith(_TTS_FAILURES):
        return result
    if "fallback" in result:
        return f"edge-tts failed, used the offline voice ({result})"
    return ""


def _shorten_for_speech(text: str, limit: int) -> str:
    """Trim a long reply so the assistant does not monologue."""
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text

    # Cut at a sentence boundary if there is one nearby.
    window = text[:limit]
    for stop in (". ", "! ", "? "):
        index = window.rfind(stop)
        if index > limit * 0.5:
            return window[: index + 1]
    return window.rstrip() + "…"


# ---------------------------------------------------------------------------
# Speech for text replies (#33)
# ---------------------------------------------------------------------------

# A hard bound on one synthesis: the caller is waiting to play it.
SYNTHESIS_TIMEOUT = 60.0      # a full 700-char reply measured 26s
_SAMPLE_RATE = 24000            # Gemini TTS returns 16-bit mono PCM at 24 kHz
# Without an instruction the TTS model may try to *answer* a question instead of
# reading it.
_READ_ALOUD = "Read aloud: "

_MARKDOWN = (
    (re.compile(r"(```|~~~).*?(\1|\Z)", re.S), " "),          # code is not speech
    (re.compile(r"!?\[([^\]]*)\]\([^)]*\)"), r"\1"),           # links and images
    (re.compile(r"<?https?://[^\s>)]+>?"), " link "),
    (re.compile(r"^[ \t]*\|?[ \t:|-]*-{3,}[ \t:|-]*$", re.M), " "),  # rules
    (re.compile(r"^[ \t]*(#{1,6}|>+|[-*+])[ \t]+", re.M), ""),  # heading, quote, bullet
    (re.compile(r"[*`]+|~~"), ""),
    (re.compile(r"(?<!\w)_+|_+(?!\w)"), ""),                   # keeps snake_case
    (re.compile(r"\|"), " "),
)


def _plain_for_speech(text: str) -> str:
    for pattern, replacement in _MARKDOWN:
        text = pattern.sub(replacement, text)
    return " ".join(text.split())


def _request_speech(text: str) -> bytes:
    """One Gemini TTS call, returning raw PCM."""
    from google import genai
    from google.genai import types

    client = genai.Client(
        api_key=config.gemini_api_key(),
        # v1beta: v1 rejects speech_config with a 400. Timeout is in ms.
        http_options={"api_version": "v1beta", "timeout": int(SYNTHESIS_TIMEOUT * 1000)},
    )
    response = client.models.generate_content(
        model=str(config.get("voice.synthesis_model", "gemini-3.1-flash-tts-preview")),
        contents=_READ_ALOUD + text,
        config=types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(
                    voice_name=str(config.get("voice.live_voice") or "Aoede")))),
        ),
    )
    return b"".join(
        part.inline_data.data
        for part in response.candidates[0].content.parts
        if part.inline_data and part.inline_data.data
    )


def synthesize(text: str) -> bytes | None:
    """Speak ``text`` in the Live voice. Returns WAV bytes, or None.

    Blocking (call it off an event loop) and never raises. None means there is
    nothing to play: speech is off, no key, nothing speakable, or the request
    failed or missed its deadline. The audit gets sizes and the error class
    only: an exception message can echo the reply text or the key.
    """
    try:
        settings = VoiceConfig.from_settings()
        if not settings.speak_replies or not config.gemini_api_key():
            return None
        spoken = _plain_for_speech(text or "")
        spoken = _shorten_for_speech(spoken, max(1, settings.max_reply_chars))
        if not spoken:
            return None

        outcome: dict = {}

        def work() -> None:
            try:
                outcome["pcm"] = _request_speech(spoken)
            except BaseException as exc:
                outcome["error"] = type(exc).__name__
                outcome["code"] = getattr(exc, "code", None)

        # The HTTP timeout is per read, so a trickling reply could outlive it.
        worker = threading.Thread(target=work, name="kraveil-synthesize", daemon=True)
        worker.start()
        worker.join(SYNTHESIS_TIMEOUT)

        pcm = outcome.get("pcm")
        if not pcm:
            error = outcome.get("error") or ("Timeout" if worker.is_alive() else "NoAudio")
            audit.record("voice.synthesize_failed", chars=len(spoken),
                         error=error, code=outcome.get("code"))
            return None

        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(_SAMPLE_RATE)
            out.writeframes(pcm)
        audit.record("voice.synthesize", chars=len(spoken), bytes=len(pcm))
        return buffer.getvalue()
    except Exception as exc:
        try:
            audit.record("voice.synthesize_failed", error=type(exc).__name__)
        except Exception:
            pass
        return None


class VoiceSession:
    """One hands-free conversation."""

    def __init__(
        self,
        *,
        agent: Agent | None = None,
        settings: VoiceConfig | None = None,
        observer: VoiceObserver | None = None,
        confirmer: Confirmer | None = None,
    ):
        self.settings = settings or VoiceConfig.from_settings()
        self.observer = _normalize_observer(observer)
        self._turn_seq = 0
        self._stop = threading.Event()
        self._external_confirmer = confirmer

        self.agent = agent or make_agent(
            source="voice",
            confirmer=self._confirm,
        )
        # Reuse an injected agent but make it confirm through voice.
        if agent is not None and confirmer is None:
            self.agent.confirmer = self._confirm

        self.turns = 0

    # -- output ----------------------------------------------------------

    def _emit(self, kind: str, text: str, data: dict | None = None) -> None:
        if self.observer:
            try:
                self.observer(kind, text, data or {})
            except Exception:
                pass

    def say(self, text: str, *, blocking: bool = True) -> None:
        """Speak, if speaking is enabled."""
        if not text:
            return
        self._emit("speaking", text)
        if self.settings.speak_replies:
            # Our own voice must not wake us (#15): the clap detector ignores
            # sound while we speak and for a guard tail afterwards.
            if blocking:
                with wake.suppressed("speaking"):
                    result = tts.speak(text, blocking=True)
            else:
                # Playback is asynchronous: hold the suppression for an
                # estimate of its length; release() adds the guard tail.
                wake.suppress("speaking")
                timer = threading.Timer(max(2.0, len(text) * 0.08),
                                        lambda: wake.release("speaking"))
                timer.daemon = True
                timer.start()
                result = tts.speak(text, blocking=False)
            problem = tts_problem(result)
            if problem:
                audit.record("voice.tts_problem", problem=problem)
                self._emit("error", problem)

    # -- input -----------------------------------------------------------

    def listen_once(self, *, prompt_state: bool = True) -> str:
        """Capture one utterance and return its text ('' if nothing usable)."""
        if prompt_state:
            self._emit("listening", "")

        result = mic.listen(
            silence_threshold=self.settings.silence_threshold,
            silence_seconds=self.settings.silence_seconds,
            max_seconds=self.settings.max_utterance_seconds,
            start_timeout=self.settings.start_timeout,
            stop_event=self._stop,
        )

        if not result.ok:
            # A capture that reports 'stopped' means the session is ending;
            # treat it as a stop rather than looping on an empty microphone.
            if result.reason == "stopped":
                self._stop.set()
            elif result.reason:
                self._emit("info", result.reason)
            return ""

        try:
            text = stt.transcribe(result.path)
        except stt.STTError as exc:
            self._emit("error", str(exc))
            return ""
        finally:
            try:
                result.path.unlink(missing_ok=True)
            except OSError:
                pass

        text = (text or "").strip()
        if text:
            # Same contract as Live: heard frames name their turn.
            self._turn_seq += 1
            self._emit("heard", text, {"turn": f"vt{self._turn_seq}", "final": True})
        return text

    # -- confirmation ----------------------------------------------------

    def _confirm(self, action: str, detail: str, danger) -> bool:
        """Ask for approval out loud, since there is no prompt in voice mode."""
        if self._external_confirmer is not None:
            return self._external_confirmer(action, detail, danger)

        if not self.settings.confirm_by_voice:
            self._emit("info", f"refused (voice confirmation disabled): {action}")
            return False

        self._emit("info", f"confirm: {action}")
        # Block until spoken, so the question is not talked over by the mic.
        self.say(f"{action}. {CONFIRM_ASK}", blocking=True)

        for _ in range(2):
            answer = self.listen_once().lower().strip()
            if not answer:
                continue
            if any(word in answer for word in YES_WORDS):
                audit.record("voice.confirmed", action=action, heard=answer)
                return True
            if any(word in answer for word in NO_WORDS):
                audit.record("voice.declined", action=action, heard=answer)
                return False
            self.say("Sorry, was that a yes or a no?", blocking=True)

        audit.record("voice.confirm_timeout", action=action)
        self.say("I did not catch that, so I am cancelling.", blocking=True)
        return False

    # -- loop ------------------------------------------------------------

    def stop(self) -> None:
        self._stop.set()

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    def _wake_word_ok(self, text: str) -> tuple[bool, str]:
        """Apply the wake word, returning (should_handle, command_text)."""
        wake = self.settings.wake_word.strip().lower()
        if not wake:
            return True, text

        lowered = text.lower()
        if wake not in lowered:
            return False, ""

        # Strip the wake word so it does not confuse the model.
        index = lowered.find(wake)
        remainder = (text[:index] + text[index + len(wake):]).strip(" ,.!?")
        return True, remainder or text

    def _deaf_offline(self) -> bool:
        """True (after saying why) when no model is reachable and no offline-capable
        speech recognition is installed, so nothing the owner says can be heard."""
        from . import llm, offline

        try:
            down = bool(llm.client().model_unavailable())
        except Exception:
            down = False
        # Only when there is no recogniser at all: a Gemini-only one may still
        # work, and a failing transcription is reported by listen_once.
        if not down or stt.backend_name():
            return False
        audit.record("voice.offline_no_stt")
        self._emit("error", offline.SPEECH_MISSING)
        try:
            self.say(offline.SPEECH_MISSING, blocking=True)
        except Exception:
            pass                               # no voice available: the text above is the answer
        return True

    def run(self, greeting: str = "") -> int:
        """Run until stopped. Returns the number of exchanges handled.

        The whole session holds a hard wake suppression (#15): the sound
        listener gives the microphone up first and takes it back afterwards, so
        only one of them ever holds the device.
        """
        if not wake.suppress("voice session", hard=True):
            self._emit("error", "the wake-sound listener did not release the microphone")
        try:
            return self._run_session(greeting)
        finally:
            wake.release("voice session", hard=True)

    def _run_session(self, greeting: str = "") -> int:
        ok, problems = readiness()
        if not ok:
            for problem in problems:
                self._emit("error", problem)
        # Offline (#8) the typed commands still work and local speech would let
        # the owner speak them; without a local recogniser (Gemini STT needs the
        # network) say so plainly, aloud if there is a voice, instead of failing
        # silently. The wake/listen flow below is untouched.
        if self._deaf_offline():
            return 0
        if not ok:
            return 0

        audit.record("voice.session_start", mode="local")

        # Load the recogniser before the first utterance, otherwise the user
        # waits several extra seconds on their opening sentence.
        try:
            self._emit("info", "loading speech model…")
            stt.preload()
        except stt.STTError as exc:
            self._emit("error", str(exc))
            return 0

        if greeting:
            self.say(greeting, blocking=True)

        # A microphone that never produces anything usable must not spin the
        # loop; give up after a run of empty captures.
        empty_streak = 0
        max_empty = int(config.get("voice.max_empty_captures", 8))

        try:
            while not self._stop.is_set():
                text = self.listen_once()
                if self._stop.is_set():
                    break

                if not text:
                    empty_streak += 1
                    if empty_streak >= max_empty:
                        self._emit(
                            "error",
                            f"Heard nothing usable {empty_streak} times in a row — "
                            "leaving voice mode. Check your microphone.",
                        )
                        break
                    continue

                empty_streak = 0

                if any(phrase in text.lower() for phrase in STOP_PHRASES):
                    self.say("Stopping voice mode.", blocking=True)
                    break

                handle, command = self._wake_word_ok(text)
                if not handle:
                    continue

                self._emit("thinking", command)
                try:
                    turn = runtime.ask(self.agent, command, trigger="voice")
                except Exception as exc:
                    self._emit("error", str(exc))
                    self.say("Something went wrong handling that.", blocking=True)
                    continue

                self.turns += 1
                reply = turn.reply or turn.error or "I have nothing to say about that."
                self._emit("answer", reply)
                self.say(
                    _shorten_for_speech(reply, self.settings.max_reply_chars),
                    blocking=True,
                )
        except KeyboardInterrupt:
            self._emit("info", "interrupted")
        finally:
            tts.stop()
            audit.record("voice.session_stop", turns=self.turns)

        return self.turns


# ---------------------------------------------------------------------------
# Gemini Live mode (the original pipeline)
# ---------------------------------------------------------------------------

def resolve_mode(requested: str = "") -> tuple[str, str]:
    """Decide which pipeline to run. Returns ``(mode, problem)``.

    One resolver for every surface — the REPL, the CLI and the web all end up
    here, so `voice.mode` in settings genuinely governs the default instead of
    each caller having its own idea of one. It used to be read nowhere at all:
    the CLI hardcoded local and the browser guessed from a readiness snapshot,
    which meant a machine with a Gemini key but no local speech model had voice
    disabled in the UI while `kraveil voice live` worked fine.

    An *explicit* request that cannot run is a refusal, not a downgrade —
    quietly starting a metered cloud pipeline because the free one was
    unavailable, or vice versa, is exactly the kind of surprise this should not
    produce. Only "auto" falls back.
    """
    choice = (requested or str(config.get("voice.mode", "auto") or "auto")).strip().lower()
    if choice not in {"auto", "live", "local"}:
        choice = "auto"

    live_ok, live_why = live_available()
    local_ok, local_problems = readiness()

    if choice == "live":
        return ("live", "") if live_ok else ("", live_why)
    if choice == "local":
        return ("local", "") if local_ok else ("", "; ".join(local_problems))

    if live_ok:
        return "live", ""
    if local_ok:
        return "local", ""
    return "", "; ".join([*local_problems, live_why.splitlines()[0] if live_why else ""]).strip("; ")


def live_available() -> tuple[bool, str]:
    """Can the original Gemini Live pipeline run?"""
    if not config.gemini_api_key():
        return False, (
            "Gemini Live needs a Gemini API key with native-audio access.\n"
            f"Add gemini_api_key to {config.CONFIG_DIR / 'api_keys.json'}, "
            "or use the default local voice mode."
        )
    import importlib.util

    if importlib.util.find_spec("sounddevice") is None:
        return False, "sounddevice is not installed. Run: .venv/bin/pip install sounddevice"
    if importlib.util.find_spec("google.genai") is None:
        return False, "google-genai is not installed."
    return True, ""


def run_live(observer: VoiceObserver | None = None) -> int:
    """Run the original Gemini Live voice session.

    Kept faithful to the Windows build: 16 kHz in, 24 kHz out, native audio
    responses in the ``voice.live_voice`` voice, with Kraveil's skills passed as tool
    declarations so the model can act mid-conversation.
    """
    ok, why = live_available()
    if not ok:
        if observer:
            observer("error", why)
        return 0

    from .agent import make_voice_agent
    from .agents.history import principal_thread_id
    from .live import LiveSession

    # The CLI's own thread; the Orchestrator context only when the switch is on.
    agent = make_voice_agent(observer=None, thread_id=principal_thread_id("cli", "local"))
    session = LiveSession(observer=observer, agent=agent)
    return session.run()          # LiveSession.run hands the laptop mic over (wake.suppress)
