"""Three desktop commands that still work when no model can answer (#8).

When every provider has failed (or is breaker-open) a request used to end in a
bare error. This module is a small deterministic parser - no model - for
exactly three things, in English and Roman Urdu:

* open / launch an app          -> ``open_app``
* volume up / down / mute / unmute / set to N -> ``volume``
* switch to / focus a window    -> ``focus_window``

It is a fallback, never a shortcut: the agent consults it only after the model
path is unavailable, and it **executes through the agent's own tool path**
(``Agent._run_tool`` -> ``registry.dispatch``), so the source, the confirmer
scope, the profile's allowed set, ``safety.enforce`` and the audit trail are
exactly those of a model-driven call. Nothing here approves anything, spawns a
process, or stores a command to retry later.

Guessing is the bug (see hard-won-desktop): an ambiguous request - a volume with
no direction, a missing target, two commands in one - asks a short question and
runs nothing. App/window ambiguity is refused by the skills themselves, which
list the candidates; their text is what the owner reads, never "done".
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from . import audit

UNSUPPORTED = "I'm offline, so I can only open apps, change volume and switch windows."
HANDLED_TAG = "(handled offline)"


@dataclass(frozen=True)
class Intent:
    skill: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Clarify:
    question: str


@dataclass(frozen=True)
class Unsupported:
    pass


Parsed = Intent | Clarify | Unsupported


# ---------------------------------------------------------------------------
# Normalising
# ---------------------------------------------------------------------------

_LEAD = (
    "hey kraveil", "hi kraveil", "ok kraveil", "okay kraveil", "kraveil", "hey", "hi", "ok", "okay",
    "please", "plz", "pls", "zara", "zra", "mehrbani karke", "meherbani karke",
    "can you", "could you", "would you", "will you", "can u", "kya aap", "kya tum", "kya app",
    "mujhe", "mere liye", "i want you to", "i want to", "i need to", "lets", "let's", "go ahead and",
)
_TRAIL = (
    "please", "plz", "pls", "for me", "right now", "now", "abhi", "jaldi", "mere liye", "zara",
    "thanks", "thank you", "shukriya", "yaar", "bhai", "na", "ji",
)


def _normalise(text: str) -> str:
    t = (text or "").lower().replace("’", "'")
    t = re.sub(r"[^\w\s%./:~'\-]", " ", t)          # keep what the path/URL guard needs to see
    t = re.sub(r"\s+", " ", t).strip()
    changed = True
    while changed and t:
        changed = False
        for phrase in _LEAD:
            if t == phrase:
                return ""
            if t.startswith(phrase + " "):
                t, changed = t[len(phrase) + 1:], True
        for phrase in _TRAIL:
            if t.endswith(" " + phrase):
                t, changed = t[: -len(phrase) - 1], True
    return t


_CONJUNCTION = re.compile(r"(?:\b(?:and|then|also|aur|phir|fir)\b|;|&)")


# ---------------------------------------------------------------------------
# Targets (app / window names)
# ---------------------------------------------------------------------------

_STOPWORDS = {"on", "up", "to", "the", "a", "an", "it", "this", "that", "me", "ko", "par", "pe", "per",
              "mein", "me", "app", "window", "sleep", "bed"}
# Text that would be silently "cleaned" into a command if we let it (`open $(reboot)`):
# refuse it instead. A shell, a pipe or a redirect is never an app name.
_SHELLISH = re.compile(r"[$`|<>\\(){}\[\]]")

_NAME_OK = re.compile(r"^[\w][\w .+\-]{0,38}$")


def _target(raw: str) -> str | None:
    """A plain app or window name, or None. Paths and URLs are not names:
    offline we open apps by name, nothing else."""
    name = re.sub(r"^(?:up\s+)?(?:the|my|app|application|program)\s+", "", raw.strip())
    name = re.sub(r"\s+(?:app|application|program|window)$", "", name).strip()
    if not name or "/" in name or "://" in name or name.startswith(("~", "-", ".")):
        return None
    if not _NAME_OK.match(name) or len(name.split()) > 4 or len(name) < 2:
        return None
    if set(name.split()) <= _STOPWORDS:
        return None
    return name


# ---------------------------------------------------------------------------
# The three grammars
# ---------------------------------------------------------------------------

_OPEN_EN = re.compile(r"^(?:open|launch)(?:\s+(?:up\s+)?(.*))?$")
_OPEN_UR = re.compile(
    r"^(.+?)\s+(?:ko\s+)?(?:kholo|khol\s+do|khol\s+dein|khol\s+den|kholein|chalao|chala\s+do|"
    r"chalu\s+karo|chalu\s+kar\s+do|(?:start|launch|open)\s+(?:karo|kar\s+do))$")

_SWITCH_EN = re.compile(r"^switch\s+(?:over\s+)?(?:back\s+)?to(?:\s+(.*))?$")
_FOCUS_EN = re.compile(r"^(?:focus|raise)(?:\s+(?:on\s+)?(.*))?$")
_BRING_EN = re.compile(r"^(?:show|bring\s+up|bring)\s+(?:me\s+)?(.+?)\s+(?:window|to\s+(?:the\s+)?front)$")
_SWITCH_UR = re.compile(
    r"^(.+?)\s+(?:window\s+)?(?:par|pe|per|ko|mein|me)\s+(?:switch\s+karo|switch\s+kar\s+do|jao|jaao|"
    r"chalo|focus\s+karo|focus\s+kar\s+do|le\s+jao)$")
_SHOW_UR = re.compile(r"^(.+?)\s+(?:window\s+)?(?:dikhao|dikha\s+do|samne\s+lao|samne\s+karo|aage\s+lao)$")

_VOL_NOUN = re.compile(r"\b(?:volume|sound|awaz|awaaz|aawaz|avaz|speakers?|audio)\b")
_UP = {"up", "increase", "raise", "louder", "higher", "boost", "bump", "zyada", "jyada", "ziada",
       "barhao", "barha", "barhado", "badhao", "badha", "badhado", "tez", "oonchi", "unchi"}
_DOWN = {"down", "decrease", "lower", "reduce", "quieter", "softer", "kam", "kum", "ghatao", "ghata",
         "dheemi", "dhimi", "halki", "halka", "neeche", "niche"}
_UNMUTE = re.compile(r"\bunmute\b|\b(?:volume|sound|awaz|awaaz|aawaz|avaz)\s+(?:on|chalu|wapas)\b")
_MUTE = re.compile(r"\bmute\b|\bsilence\b|\bkhamosh\b|\bchup\b|"
                   r"\b(?:volume|sound|awaz|awaaz|aawaz|avaz)\s+(?:band|off)\b")
_FOREIGN_VERBS = {"close", "kill", "delete", "remove", "send", "open", "launch", "start", "run",
                  "stop", "shutdown", "shut", "reboot", "restart", "erase", "install", "uninstall",
                  "write", "create", "copy", "move", "download", "rename", "format", "lock"}
_QUESTION = {"what", "whats", "what's", "how", "why", "which", "where", "kya", "kitni", "kitna",
             "kaun", "kab", "kyun", "kahan"}
_NUMBER = re.compile(r"\b(\d{1,3})\s*(?:%|percent|prasent|fisad)?(?!\d)")


def _volume(t: str) -> Parsed | None:
    words = set(t.split())
    has_noun = bool(_VOL_NOUN.search(t)) or bool(words & {"louder", "quieter", "softer", "mute", "unmute"})
    if not (has_noun or _MUTE.search(t) or _UNMUTE.search(t)):
        return None
    if words & _FOREIGN_VERBS:
        return None                       # "close firefox mute" is not a volume command
    if re.search(r"-\s*\d", t):
        return Clarify("Volume goes from 0 to 100. Which number?")
    ask = Clarify("Volume: up, down, mute, unmute, or set to a number from 0 to 100?")
    up, down = bool(words & _UP), bool(words & _DOWN)
    unmute, mute = bool(_UNMUTE.search(t)), bool(_MUTE.search(t))
    number = _NUMBER.search(t)
    if words & _QUESTION and not (up or down or unmute or mute or number):
        return None                       # "what is the volume?" is a question, not a command
    if sum((up or down, unmute or mute, bool(number) and not (up or down))) > 1:
        return ask
    if unmute:
        return Intent("volume", {"action": "mute", "state": False})
    if mute:
        return Intent("volume", {"action": "mute", "state": True})
    if up and down:
        return ask
    if up or down:
        size = int(number.group(1)) if number else 10
        if not 1 <= size <= 100:
            return Clarify("By how much, from 1 to 100?")
        return Intent("volume", {"action": "change", "delta": size if up else -size})
    if number:
        value = int(number.group(1))
        if not 0 <= value <= 100:
            return Clarify("Volume goes from 0 to 100. Which number?")
        return Intent("volume", {"action": "set", "percent": value})
    return ask


def _single(t: str) -> Parsed:
    """Parse one command (no conjunctions)."""
    if not t:
        return Unsupported()

    m = _OPEN_EN.match(t) or _OPEN_UR.match(t)
    if m:
        raw = m.group(1) or ""
        if not raw.strip():
            return Clarify("Which application should I open?")
        name = _target(raw)
        if name is None:
            return Unsupported()
        if _VOL_NOUN.search(name):
            return Clarify("Volume: up, down, mute, unmute, or set to a number from 0 to 100?")
        return Intent("open_app", {"app_name": name})

    m = (_SWITCH_EN.match(t) or _FOCUS_EN.match(t) or _BRING_EN.match(t)
         or _SWITCH_UR.match(t) or _SHOW_UR.match(t))
    if m:
        raw = m.group(1) or ""
        if not raw.strip():
            return Clarify("Which window or app should I switch to?")
        name = _target(raw)
        if name is None or name.split()[0] in {"workspace", "desktop", "tab", "next", "previous"}:
            return Unsupported()
        return Intent("focus_window", {"query": name})

    vol = _volume(t)
    return vol if vol is not None else Unsupported()


def parse(text: str) -> Parsed:
    """The intent in ``text``, a question to ask, or Unsupported. Pure: no I/O."""
    if _SHELLISH.search(text or ""):
        return Unsupported()
    t = _normalise(text)
    if _CONJUNCTION.search(text.lower() if text else "") or _CONJUNCTION.search(t):
        parts = [p for p in re.split(r"\s+(?:and|then|also|aur|phir|fir)\s+|[;&]", t) if p.strip()]
        if any(isinstance(_single(_normalise(p)), Intent) for p in parts):
            return Clarify("One thing at a time offline, please: open an app, change the volume, "
                           "or switch to a window. Which first?")
        return Unsupported()
    return _single(t)


# ---------------------------------------------------------------------------
# Running (the agent calls these)
# ---------------------------------------------------------------------------

def respond(agent: Any, text: str, *, round_allowed: Any, reason: str = "",
            strict: bool = False) -> tuple[str, bool, str] | None:
    """Answer ``text`` without a model: ``(reply, handled, skill)`` or None.

    ``strict`` (the pre-check, before any model call was even tried): act only
    when the text is one of the three commands or a question about one - for
    anything else return None so the normal model attempt still happens.
    ``handled`` False means "could not help" (the reply is the plain message
    and the caller keeps the turn an error).
    """
    parsed = parse(text)
    if isinstance(parsed, Unsupported):
        if strict:
            return None
        audit.record("offline.unsupported", source=agent.source)
        tail = f"\n({reason})" if reason else ""
        return UNSUPPORTED + tail, False, ""
    if isinstance(parsed, Clarify):
        audit.record("offline.clarify", source=agent.source)
        return parsed.question, True, ""

    from .llm import ToolCall

    if parsed.skill == "open_app":
        # Offline we launch installed desktop applications, never a bare
        # executable that happens to be on PATH (`open_app` would spawn it
        # without a card). The skill still does the launch, through dispatch.
        ok, problem = _launchable(parsed.args["app_name"])
        if not ok:
            audit.record("offline.refused", source=agent.source, skill="open_app")
            return f"{problem} {HANDLED_TAG}", True, ""
    audit.record("offline.handled", source=agent.source, skill=parsed.skill)
    agent._round_allowed = round_allowed
    result = agent._run_tool(ToolCall(parsed.skill, dict(parsed.args), f"offline-{parsed.skill}"))
    return f"{result} {HANDLED_TAG}", True, parsed.skill


def _launchable(name: str) -> tuple[bool, str]:
    """(True, "") when ``name`` is an installed desktop app (or an ambiguous
    name the skill will list candidates for); else (False, why). Read-only."""
    try:
        from .platform import appreg
        from .platform import apps as apps_platform

        record = appreg.lookup(name)
        if record is not None and record.get("kind") == "desktop":
            return True, ""
        entry, problem = apps_platform.resolve(name)
    except Exception:
        return False, "I could not check which applications are installed."
    if entry is not None or "matches several" in problem:
        return True, ""
    return False, problem or f"No application called '{name}'."


def local_stt_installed() -> bool:
    """A recogniser that works without the network (Gemini STT does not)."""
    from .platform import stt

    return stt.backend_name() in {"faster-whisper", "whisper.cpp", "vosk"}


SPEECH_MISSING = (
    "I'm offline and I have no local speech recognition, so I can't hear you. "
    "Install it with: .venv/bin/pip install faster-whisper. You can still type "
    "open, volume or switch commands."
)
