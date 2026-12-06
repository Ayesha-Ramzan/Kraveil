"""One brain: every run starts here (#247, v3 phase 2a).

``Runtime.submit(Run(...))`` is the only way a request becomes a run, and
``new_agent`` is the only place an :class:`~kraveil.agent.Agent` is built (a
test fails on any other ``Agent(`` in the code). The web server, the CLI, the
daemon, jobs, the daily review, delegated sub-agents and approved proposals
all come through here.

Every run is a row in ``agents.db`` ``runs``: who started it, how, and how it
ended, decided by code (never by reading the model's words).

**Unattended runs park instead of failing.** A run with nobody to ask (a job,
the daemon, the review) gets a :class:`Parker` as its confirmer. A grant still
answers first (owner ruling D4). Any card that reaches the Parker is recorded
exactly (skill, arguments, action text, danger, time); the Parker says NO, the
run stops, and the action appears in the owner's proposals queue as kind
``approval``. Nothing unattended ever approves anything.

**Resume, exactly once.** When the owner approves, :func:`resume` claims the
run with one conditional UPDATE (a second approval, a duplicate request or a
restart cannot claim it again), replays the parked skill with its exact
arguments, and continues the run. The replay goes through ``safety`` again:
a hard refusal, a changed target or a different card refuses. The replay
confirmer approves only the card the owner saw, never a CRITICAL, secret-read
or owner-only card on their behalf; those go to the owner's live confirmer or
park again. Declined or expired approvals end the run ``declined``. A run that
was mid-tool when its process died ends ``failed``: it is never re-run.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import secrets
import threading
import time
from contextlib import closing
from dataclasses import dataclass, field
from typing import Any, Callable

from . import audit, config, safety

STATUSES = ("queued", "running", "waiting_approval", "done", "partial", "failed",
            "declined", "cancelled")
UNATTENDED_PROFILE = "orchestrator-unattended"
STEP_LOG_MAX = 40
CONTINUE_PROMPT = (
    "[context] The owner approved the action that was waiting ({action}). It has been run; its "
    "result is in the transcript. Continue the original task from there and finish it."
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id            TEXT PRIMARY KEY,
    source        TEXT NOT NULL,
    principal     TEXT NOT NULL DEFAULT '',
    grant_owner   TEXT NOT NULL DEFAULT '',
    profile       TEXT NOT NULL DEFAULT '',
    profile_spec  TEXT,
    attended      INTEGER NOT NULL,
    trigger       TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL,
    pid           INTEGER,
    created       REAL NOT NULL,
    started       REAL,
    ended         REAL,
    text          TEXT NOT NULL DEFAULT '',
    taint         TEXT NOT NULL DEFAULT '[]',
    steps         TEXT NOT NULL DEFAULT '[]',
    result        TEXT NOT NULL DEFAULT '',
    error         TEXT NOT NULL DEFAULT '',
    parked        TEXT,
    transcript    TEXT,
    proposal      TEXT NOT NULL DEFAULT '',
    executed_key  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS runs_status ON runs (status);
"""

# Columns added after the first release (#5). NULL journal = a run recorded
# before step journals existed: nothing is known about what it did.
_MIGRATIONS = {
    "journal": "TEXT",
    "interrupted": "INTEGER NOT NULL DEFAULT 0",
    "retried_by": "TEXT NOT NULL DEFAULT ''",
    "retried_from": "TEXT NOT NULL DEFAULT ''",
    # The per-run tool restriction (Run.allowed) as a JSON list; NULL = none.
    # A retry must not run with more tools than the run it retries.
    "allowed": "TEXT",
}
JOURNAL_MAX = 200
ARGS_DESC_MAX = 160


@dataclass
class Run:
    """One request to run. ``agent`` = a session's long-lived agent (web, CLI,
    daemon session); without it the Runtime builds a fresh one."""

    source: str
    text: str
    principal: str = ""
    profile: Any = None                 # a profile name, an AgentProfile, or None
    attended: bool = True
    trigger: str = ""
    thread_id: str | None = None
    confirmer: Any = None
    observer: Any = None
    stop: Any = None
    agent: Any = None
    allowed: frozenset[str] | None = None
    grant_principal: str = ""           # a job's creator (D4)
    taint: tuple[str, ...] = ()         # carried in from the job's creating run
    retried_from: str = ""              # the interrupted run this one retries (#5)
    request_text: str = ""              # what to store as the request; "" = `text`


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------

def _connect():
    import sqlite3

    from .agents import history

    conn = history._connect()
    conn.executescript(_SCHEMA)
    have = {r[1] for r in conn.execute("PRAGMA table_info(runs)")}
    for column, decl in _MIGRATIONS.items():
        if column not in have:
            try:
                conn.execute(f"ALTER TABLE runs ADD COLUMN {column} {decl}")
                conn.commit()
            except sqlite3.OperationalError:
                pass                      # another process added it first
    conn.row_factory = sqlite3.Row
    return conn


def _lock():
    from .agents import history

    return history._write_lock


def _update(rid: str, **fields: Any) -> None:
    sets = ",".join(f"{k}=?" for k in fields)
    with _lock(), closing(_connect()) as conn:
        conn.execute(f"UPDATE runs SET {sets} WHERE id=?", (*fields.values(), rid))
        conn.commit()


def get(rid: str) -> dict[str, Any] | None:
    with closing(_connect()) as conn:
        row = conn.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
    if row is None:
        return None
    out = {k: row[k] for k in row.keys()}
    for key in ("taint", "steps", "parked"):
        out[key] = json.loads(out[key]) if out.get(key) else ([] if key != "parked" else None)
    out["journal"] = json.loads(out["journal"]) if out.get("journal") else (
        [] if out.get("journal") is not None else None)
    # Runs failed by an earlier build carry only the error text.
    out["interrupted"] = bool(out.get("interrupted")) or str(out.get("error", "")).startswith(
        "interrupted:")
    out.pop("transcript", None)
    out["recovery"] = recovery(out)
    return out


def listing(status: str = "", limit: int = 50) -> list[dict[str, Any]]:
    with closing(_connect()) as conn:
        sql, args = "SELECT id FROM runs", []
        if status:
            sql, args = sql + " WHERE status=?", [status]
        ids = [r["id"] for r in conn.execute(sql + " ORDER BY created DESC LIMIT ?", (*args, limit))]
    return [r for r in (get(i) for i in ids) if r]


def _pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    if pid == os.getpid():
        return True
    try:
        os.kill(pid, 0)
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            return b"kraveil" in fh.read()
    except (OSError, ProcessLookupError):
        return False


def fail_orphans() -> int:
    """A run left ``running`` by a process that is gone ended mid-step: mark it
    ``failed``. It is never re-run (a side effect may already have happened).
    Pid-checked, so one process never fails another live process's runs."""
    with closing(_connect()) as conn:
        rows = conn.execute("SELECT id, pid FROM runs WHERE status IN ('running','queued')").fetchall()
    dead = [r["id"] for r in rows if not _pid_alive(r["pid"])]
    for rid in dead:
        with _lock(), closing(_connect()) as conn:
            conn.execute("UPDATE runs SET status='failed', interrupted=1, ended=?, error=? "
                         "WHERE id=? AND status IN ('running','queued')",
                         (time.time(), "interrupted: Kraveil stopped while this run was in progress",
                          rid))
            conn.commit()
        audit.record("run.orphaned", run=rid)
    return len(dead)


def _ttl() -> float:
    return max(60.0, float(config.get("agents.approval_ttl_hours", 24) or 24) * 3600.0)


def sweep() -> int:
    """Parked runs whose approval was declined, expired, or is too old -> declined."""
    from .agents import proposals

    proposals.sweep_expired()
    now = time.time()
    with closing(_connect()) as conn:
        rows = conn.execute("SELECT id, proposal, parked FROM runs WHERE status='waiting_approval'").fetchall()
    ended = 0
    for row in rows:
        parked = json.loads(row["parked"] or "{}")
        p = proposals.get(row["proposal"]) if row["proposal"] else None
        too_old = now - float(parked.get("requested_at") or 0) > _ttl()
        if p is None or p.get("status") in ("declined", "expired") or too_old:
            if too_old and p is not None and p.get("status") == "pending":
                proposals._transition(p["id"], ("pending",), "expired", decided_at=now)
                proposals.announce(p["id"])
            why = "approval expired" if too_old or (p or {}).get("status") == "expired" else "declined"
            if _claim(row["id"], "waiting_approval", "declined", ended=now, result=why):
                audit.record("run.declined", run=row["id"], reason=why)
                ended += 1
    return ended


def _claim(rid: str, frm: str, to: str, **fields: Any) -> bool:
    sets = ",".join(f"{k}=?" for k in ("status", *fields))
    with _lock(), closing(_connect()) as conn:
        cur = conn.execute(f"UPDATE runs SET {sets} WHERE id=? AND status=?",
                           (to, *fields.values(), rid, frm))
        conn.commit()
        return cur.rowcount == 1


# ---------------------------------------------------------------------------
# Confirmers for runs nobody watches
# ---------------------------------------------------------------------------

class Parker:
    """The confirmer of an unattended run: records the first card and says no.

    Never approves anything. ``attended()`` is False, so auto-approve and the
    #199 rules never answer for it; a GUARDED grant is checked before any
    confirmer, so D4 still holds.
    """

    def __init__(self) -> None:
        self.parked: dict[str, Any] | None = None

    def attended(self) -> bool:
        return False

    def __call__(self, action: str, detail: str, danger: Any) -> bool:
        ctx = safety.current_call()
        card = safety.current_card() or {}
        if self.parked is None and ctx is not None:
            self.parked = {
                "skill": ctx.tool, "args": ctx.args, "action": action, "detail": detail,
                "danger": safety.Danger(danger).name, "no_auto": bool(card.get("no_auto")),
                "targets": list(card.get("targets") or []), "requested_at": time.time(),
            }
            audit.record("run.parked_action", skill=ctx.tool, action=action[:300],
                         danger=self.parked["danger"])
        return False


class ResumeConfirmer:
    """Approves exactly one card: the one the owner approved in the queue.

    Same tool, same arguments, same action text, same danger, and never a
    CRITICAL, secret-read or owner-only card (those always reach a live click).
    Anything else goes to ``fallback``: the owner's live confirmer, or a new
    :class:`Parker` (the run parks again).
    """

    def __init__(self, parked: dict[str, Any], fallback: Any) -> None:
        self.parked = parked
        self.fallback = fallback
        self.used = False

    def attended(self) -> bool:
        check = getattr(self.fallback, "attended", None)
        return bool(check()) if callable(check) else self.fallback is not None

    def __call__(self, action: str, detail: str, danger: Any) -> Any:
        ctx = safety.current_call()
        card = safety.current_card() or {}
        p = self.parked
        # Targets too, not just the text: two windows can share a title, and an
        # implicit target (the focused window) can change while the text stays.
        same = (not self.used and ctx is not None and ctx.tool == p["skill"]
                and ctx.args == p["args"] and action == p["action"]
                and safety.Danger(danger).name == p["danger"]
                and sorted(card.get("targets") or []) == sorted(p.get("targets") or []))
        if same and safety.Danger(danger) < safety.Danger.CRITICAL and not card.get("no_auto"):
            self.used = True
            audit.record("run.resume_approved", skill=p["skill"], action=action[:300])
            return True
        if same:
            audit.record("run.resume_needs_owner", skill=p["skill"], danger=p["danger"])
        return self.fallback(action, detail, danger) if self.fallback is not None else False


# ---------------------------------------------------------------------------
# Agents
# ---------------------------------------------------------------------------

def new_agent(**kwargs: Any):
    """The only ``Agent`` constructor (a test greps for others)."""
    from .agent import Agent

    return Agent(**kwargs)


def session_agent(*, source: str, thread_id: str | None = None, **kwargs: Any):
    """The Agent for a transport the owner talks to (web, voice, CLI).

    ``agents.orchestrator`` (default off) makes it the Orchestrator profile;
    off, exactly ``Agent(source=...)``. A broken profile falls back to the
    all-tools agent rather than taking the assistant down.
    """
    from .agent import ORCHESTRATOR
    from .agents import ProfileError

    if config.get("agents.orchestrator", False):
        try:
            return new_agent(source=source, thread_id=thread_id, profile=ORCHESTRATOR, **kwargs)
        except ProfileError as exc:
            audit.record("agent.orchestrator_unavailable", error=str(exc))
    return new_agent(source=source, thread_id=thread_id, **kwargs)


def voice_agent(*, observer: Any, thread_id: str | None):
    """The Orchestrator context a Live voice session runs as, or ``None``."""
    from .agent import ORCHESTRATOR

    if not config.get("agents.orchestrator", False):
        return None
    try:
        return new_agent(source="voice-live", observer=observer, thread_id=thread_id,
                         profile=ORCHESTRATOR)
    except Exception as exc:                  # voice must still start, as before
        audit.record("agent.orchestrator_unavailable", error=str(exc), at="voice")
        return None


def unattended_agent(*, source: str, profile: Any = None, **kwargs: Any):
    """An agent for a run nobody watches: the read-mostly unattended profile
    (unless a caller passes its own narrower one) and no confirmer."""
    return new_agent(source=source, profile=profile or UNATTENDED_PROFILE, confirmer=None, **kwargs)


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Step journal and recovery (#5)
# ---------------------------------------------------------------------------

def _describe_args(args: Any) -> str:
    """A short, redacted one-line description of a call's arguments."""
    if not isinstance(args, dict):
        return ""
    clean = audit._redact(args)
    text = ", ".join(f"{k}={_scrub(str(v))[:60]!r}" for k, v in list(clean.items())[:4])
    return text[:ARGS_DESC_MAX]


# A secret can sit inside a value (a header in a curl command), where the
# key-name redaction of the audit log cannot see it. The journal is shown to the
# owner and fed back to the model in a retry, so scrub the common shapes.
_SECRET_VALUE = re.compile(
    r"(?i)(bearer\s+\S+|\b(?:sk|pk|ghp|gho|xox[a-z])[-_][A-Za-z0-9_\-]{8,}|AIza[\w\-]{10,}"
    r"|\b(?:token|key|secret|passw(?:or)?d|authorization)\s*[=:]\s*\S+|\b[A-Fa-f0-9]{32,}\b"
    r"|\b[A-Za-z0-9+/_\-]{40,}={0,2})")


def _scrub(text: str) -> str:
    return _SECRET_VALUE.sub("***", text)


def _danger_label(name: str) -> str:
    """The skill's danger when it was called; UNKNOWN when it cannot be told
    (a plugin that is not loaded): recovery treats UNKNOWN as "may have acted"."""
    from . import registry

    entry = registry.get_skill(name)
    return entry.danger.name if entry is not None else "UNKNOWN"


def _journal_of(rid: str) -> list[dict[str, Any]]:
    with closing(_connect()) as conn:
        row = conn.execute("SELECT journal FROM runs WHERE id=?", (rid,)).fetchone()
    try:
        data = json.loads(row["journal"]) if row and row["journal"] else []
    except ValueError:
        data = []
    return data if isinstance(data, list) else []


class _Journal:
    """Writes each tool start and finish to the run row as it happens."""

    def __init__(self, rid: str, existing: list[dict[str, Any]]) -> None:
        self.rid = rid
        self.entries = list(existing)
        self._lock = threading.Lock()

    def start(self, name: str, args: Any, call_id: str, agent: str = "") -> None:
        entry = {"id": call_id or name, "name": name, "args": _describe_args(args),
                 "danger": _danger_label(name), "state": "started", "t": round(time.time(), 3)}
        if agent:
            entry["agent"] = agent
        with self._lock:
            self.entries.append(entry)
            self._persist()

    def finish(self, call_id: str, name: str = "", agent: str = "") -> None:
        # (id, agent): a sub-agent's call may share an id with its parent's
        # `delegate` call (a provider that falls back to the tool name).
        with self._lock:
            for entry in reversed(self.entries):
                if (entry["state"] == "started" and entry["id"] == (call_id or name)
                        and entry.get("agent", "") == agent):
                    entry["state"] = "done"
                    break
            self._persist()

    def _persist(self) -> None:
        del self.entries[:-JOURNAL_MAX]
        try:
            _update(self.rid, journal=json.dumps(self.entries))
        except Exception:                    # never let bookkeeping stop a run
            pass

    def tee(self, previous: Any) -> Callable[[str, str, dict], None]:
        def observer(kind: str, text: str, data: dict) -> None:
            try:
                if kind == "tool":
                    self.start(data.get("name", ""), data.get("args"), data.get("call_id", ""),
                               str(data.get("agent", "") or ""))
                elif kind == "tool_result":
                    self.finish(data.get("call_id", ""), data.get("name", ""),
                                str(data.get("agent", "") or ""))
            except Exception:
                pass
            if previous is not None:
                previous(kind, text, data)
        return observer


def recovery(run: dict[str, Any]) -> dict[str, Any]:
    """What an interrupted run did, derived from its step journal.

    ``completed``: steps whose result was recorded. ``in_flight``: steps that
    started and never finished; ``stopped_at`` is the last of them. ``unknown``:
    the last in-flight step that is not a SAFE (read-only) skill - or whose skill
    could not be classified: it MAY HAVE HAPPENED, and is never assumed not to.
    ``tracked`` is False for a run recorded before journals existed: nothing is
    known, so a retry must treat everything as possibly done.
    """
    journal = run.get("journal")
    tracked = journal is not None
    entries = journal or []
    view = lambda e: {k: e.get(k, "") for k in ("name", "args", "danger")} | (
        {"agent": e["agent"]} if e.get("agent") else {})
    completed = [view(e) for e in entries if e.get("state") == "done"]
    in_flight = [view(e) for e in entries if e.get("state") != "done"]
    unknown = next((e for e in reversed(in_flight) if e["danger"] != "SAFE"), None)
    interrupted = bool(run.get("interrupted"))
    reason = ""
    if not interrupted:
        reason = "this run was not interrupted"
    elif not str(run.get("text") or "").strip():
        reason = "this run has no request text to retry"
    elif run.get("retried_by"):
        reason = f"this interruption was already retried (run {run['retried_by']})"
    return {
        "interrupted": interrupted, "tracked": tracked, "completed": completed,
        "stopped_at": in_flight[-1] if in_flight else None, "in_flight": in_flight,
        "unknown": unknown, "can_retry": not reason, "retry_refused": reason,
    }


class RetryRefused(ValueError):
    """The run cannot be retried (the message says why, in plain words)."""


def _retry_text(run: dict[str, Any], view: dict[str, Any]) -> str:
    def line(e: dict[str, Any]) -> str:
        return f"- {e['name']}({e['args']})" if e.get("args") else f"- {e['name']}()"

    parts = [
        f"[retry] This request was interrupted when Kraveil stopped (run {run['id']}). "
        "Original request:", run["text"], "",
    ]
    if not view["tracked"]:
        parts.append("There is no record of what the interrupted run did. Anything it was asked "
                     "to do MAY ALREADY HAVE HAPPENED: read the real state first, and only do "
                     "what is still missing.")
    else:
        if view["completed"]:
            parts += ["Steps that finished before it stopped (their results were recorded):"]
            parts += [line(e) for e in view["completed"][-20:]]
        else:
            parts.append("No step had finished before it stopped.")
        risky = [e for e in view["in_flight"] if e["danger"] != "SAFE"]
        if risky:
            parts += ["", "These steps were IN PROGRESS when it stopped; their outcome is UNKNOWN "
                      "and they MAY ALREADY HAVE HAPPENED:"]
            parts += [line(e) for e in risky]
            parts.append("Before doing any of them again, check the real state (read it) and "
                         "confirm it did not happen. Never repeat one blindly.")
        elif view["in_flight"]:
            parts += ["", "A read-only step was in progress; it is safe to do again."]
    parts += ["", "Continue the request from the current real state. Every action that needs "
              "approval will ask again."]
    return "\n".join(parts)


def retry(run_id: str, source: str = "", *, agent: Any = None, confirmer: Any = None,
          observer: Any = None, stop: Any = None, principal: str | None = None):
    """Start a NEW run for an interrupted one; return its Turn.

    The old run is never changed (beyond remembering that it was retried), no
    recorded call is replayed, and the new run goes through the normal agent
    loop: every card appears again. One retry per interruption, claimed with a
    single conditional UPDATE so two callers cannot both start one. Nothing in
    the code calls this by itself.

    ``principal`` is the caller's identity: a transport that serves several
    owners MUST pass it, and another principal's run is refused (``None`` =
    the local owner, CLI/daemon). The run keeps its own principal, grant owner,
    profile, taint and tool restriction: a retry never has more than the run had.
    """
    run = get(run_id)
    if run is None or (principal is not None and (run["principal"] or "") != principal):
        raise RetryRefused("no such run")           # not yours looks the same as absent
    if run["status"] == "waiting_approval":
        raise RetryRefused("this run is waiting for an approval; approve or decline it instead")
    view = run["recovery"]
    if not view["can_retry"]:
        raise RetryRefused(view["retry_refused"].capitalize() + ".")
    with _lock(), closing(_connect()) as conn:
        won = conn.execute("UPDATE runs SET retried_by='pending' WHERE id=? AND retried_by=''",
                           (run_id,)).rowcount
        conn.commit()
    if not won:
        raise RetryRefused("This interruption is already being retried.")
    try:
        from .agents import AgentProfile

        spec = json.loads(run.get("profile_spec") or "null")
        profile = None
        if isinstance(spec, dict):
            spec["tools"] = tuple(spec.get("tools") or ())
            profile = AgentProfile(**spec)
        new = Run(source=source or run["source"], text=_retry_text(run, view),
                  request_text=run["text"], principal=run["principal"],
                  profile=profile if profile is not None else (run["profile"] or None),
                  attended=bool(run["attended"]), trigger="retry", confirmer=confirmer,
                  observer=observer, stop=stop, agent=agent, grant_principal=run["grant_owner"],
                  taint=tuple(run["taint"]), retried_from=run_id,
                  allowed=frozenset(json.loads(run["allowed"])) if run.get("allowed") else None)
        turn = submit(new)
    except BaseException:
        # Release the claim only if no retry run was ever created: a retry that
        # started and was killed is itself an interrupted run, and the one
        # retry of this interruption has been spent.
        with closing(_connect()) as conn:
            child = conn.execute("SELECT id FROM runs WHERE retried_from=? LIMIT 1",
                                 (run_id,)).fetchone()
        _update(run_id, retried_by=child["id"] if child else "")
        raise
    _update(run_id, retried_by=turn.run_id)
    audit.record("run.retried", run=run_id, new=turn.run_id)
    return turn


# ---------------------------------------------------------------------------

def _profile_name(agent: Any, run: Run) -> str:
    prof = getattr(agent, "profile", None)
    if prof is not None:
        return str(getattr(prof, "name", "") or "")
    return run.profile if isinstance(run.profile, str) else ""


def _status(turn: Any, parker: Parker | None) -> str:
    from .agent import DECLINED_REPLY

    if parker is not None and parker.parked is not None:
        return "waiting_approval"
    if turn.cancelled:
        return "cancelled"
    if turn.error:
        return "failed"
    if turn.reply == DECLINED_REPLY:
        return "declined"
    if turn.budget_exhausted:
        return "partial"
    return "done"


def submit(run: Run):
    """Start ``run`` and return its :class:`~kraveil.agent.Turn` with ``run_id``
    and ``status`` set. Blocks until the run ends or parks."""
    from .agent import Turn

    if not run.attended:
        sweep()
    rid = "r" + secrets.token_hex(5)
    now = time.time()
    agent = run.agent
    if agent is None:
        if run.attended:
            agent = new_agent(source=run.source, profile=run.profile, thread_id=run.thread_id,
                              observer=run.observer, confirmer=run.confirmer)
        else:
            agent = unattended_agent(source=run.source, profile=run.profile,
                                     thread_id=run.thread_id, observer=run.observer)
    if run.principal and not getattr(agent, "principal", ""):
        agent.principal = run.principal
    if run.grant_principal:
        agent.grant_principal = run.grant_principal
    if run.taint:
        agent.initial_taint = frozenset(run.taint)
    # The exact profile the run had (the review narrows the Orchestrator's
    # tools): a resume rebuilds THIS, never a profile looked up by name, which
    # could carry more tools than the run was given.
    prof = getattr(agent, "profile", None)
    spec = json.dumps(dataclasses.asdict(prof)) if prof is not None else None
    with _lock(), closing(_connect()) as conn:
        conn.execute(
            "INSERT INTO runs (id, source, principal, grant_owner, profile, profile_spec, attended, "
            "trigger, status, pid, created, started, text, taint, journal, retried_from, allowed) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid, run.source, run.principal, run.grant_principal, _profile_name(agent, run), spec,
             int(bool(run.attended)), run.trigger, "running", os.getpid(), now, now,
             (run.request_text or run.text)[:4000], json.dumps(sorted(run.taint)), "[]",
             run.retried_from,
             json.dumps(sorted(run.allowed)) if run.allowed is not None else None))
        conn.commit()
    audit.record("run.started", run=rid, source=run.source, attended=bool(run.attended),
                 trigger=run.trigger)
    return _execute(rid, agent, run.text, run, stop=run.stop, allowed=run.allowed)


def _execute(rid: str, agent: Any, text: str, run: Run, *, stop: Any = None,
             allowed: frozenset[str] | None = None, parker: Parker | None = None,
             keep_confirmer: bool = False):
    """Run one ``ask`` for run ``rid`` and record how it ended.

    An unattended run gets a fresh :class:`Parker` unless the caller already
    chose its confirmer (``resume`` continuing under the owner's)."""
    from .agent import Turn

    if not run.attended and parker is None and not keep_confirmer:
        parker = Parker()
        agent.confirmer = parker
    elif parker is not None:
        agent.confirmer = parker
    previous_check = getattr(agent, "end_turn_check", None)
    if parker is not None:
        # Stop the moment something parks: the run waits for the owner, it
        # does not try the next thing.
        agent.end_turn_check = (lambda: parker.parked is not None or (
            previous_check is not None and bool(previous_check())))
    # Record every step as it starts and finishes (#5): the run's final `steps`
    # only exist if the process survives, and a killed run is exactly the one
    # that needs to say what it was doing.
    journal = _Journal(rid, _journal_of(rid))
    previous_observer = getattr(agent, "observer", None)
    agent.observer = journal.tee(previous_observer)
    try:
        turn = agent.ask(text, stop, allowed=allowed) if allowed is not None else agent.ask(text, stop)
    except Exception as exc:                         # a run always ends with a status
        turn = Turn(error=f"{type(exc).__name__}: {exc}")
    finally:
        agent.observer = previous_observer
        if parker is not None:
            agent.end_turn_check = previous_check
    status = _status(turn, parker)
    steps = list(turn.tool_calls)[-STEP_LOG_MAX:]
    fields: dict[str, Any] = {"steps": json.dumps(steps), "result": (turn.reply or "")[:2000],
                              "error": (turn.error or "")[:500]}
    if status == "waiting_approval":
        status, fields = _park(rid, agent, run, parker.parked, fields)
    else:
        fields["ended"] = time.time()
    _update(rid, status=status, **fields)
    audit.record("run.ended", run=rid, status=status)
    turn.run_id, turn.status = rid, status
    if status == "waiting_approval":
        turn.parked = parker.parked
    return turn


def _park(rid: str, agent: Any, run: Run, parked: dict[str, Any],
          fields: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Store the transcript and the action; file the owner's approval."""
    from .agents import history, proposals

    # The tool message that was refused: its result is replaced at resume.
    for m in reversed(agent.messages):
        if m.get("role") == "tool" and m.get("name") == parked["skill"]:
            parked["tool_call_id"] = m.get("tool_call_id") or ""
            break
    parked["idem_key"] = f"{rid}:{parked.get('tool_call_id') or 'x'}:{int(parked['requested_at'])}"
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(parked["requested_at"]))
    try:
        p = proposals.create(
            title=f"Approve: {parked['action']}"[:200],
            reasons=[parked["detail"] or parked["danger"].lower(),
                     f"requested {when} by {run.source} (run {rid}, waiting for you)"],
            kind="approval", task=rid, risk="major", created_by=run.source,
        )
    except ValueError as exc:
        # Could not reach the owner (queue full, duplicate): an honest failure.
        audit.record("run.park_failed", run=rid, error=str(exc))
        fields.update(ended=time.time(), error=f"needed your approval but could not ask: {exc}")
        return "failed", fields
    fields.update(parked=json.dumps(parked), proposal=p["id"],
                  transcript=json.dumps(agent.messages, ensure_ascii=False, default=history._encode))
    audit.record("run.parked", run=rid, proposal=p["id"], skill=parked["skill"])
    return "waiting_approval", fields


def resume(rid: str, *, owner_confirmer: Any = None, decided_by: str = ""):
    """Run the parked action of ``rid`` once and continue the run.

    Returns the continuation's Turn (``status`` set), or ``None`` when this
    caller did not win the claim (already resumed, declined, expired, unknown).
    """
    from .agents import history, proposals

    sweep()
    with closing(_connect()) as conn:
        row = conn.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
    # (exactly-once rests on the status claim below; `executed_key` records
    # which parked step a claim was for, for the audit and the run listing.)
    if row is None:
        return None
    # Only the owner's decision unlocks a park: the run's own approval must be
    # `approved`, whoever calls this (defence in depth for the one call that
    # lets an unattended action run).
    p = proposals.get(row["proposal"]) if row["proposal"] else None
    if p is None or p.get("status") != "approved":
        audit.record("run.resume_refused", run=rid, proposal=(p or {}).get("status", "none"))
        return None
    parked = json.loads(row["parked"] or "{}")
    if row["status"] != "waiting_approval" or not parked:
        # Approved but nothing can run (expired, declined, already resumed):
        # close the approval so the owner does not see "approved" forever.
        _finish_proposal(row["proposal"], False,
                         "Nothing ran: the waiting action had already been handled or expired.")
        return None
    # Exactly once: one conditional UPDATE wins; the key records what ran.
    if not _claim(rid, "waiting_approval", "running", pid=os.getpid(),
                  executed_key=parked["idem_key"], started=time.time()):
        audit.record("run.resume_lost_claim", run=rid)   # another caller runs it
        return None
    audit.record("run.resumed", run=rid, by=decided_by, skill=parked["skill"])
    # The approved action is about to really run: journal it first, so a crash
    # right here shows it as in flight (unknown), not as never started.
    resume_journal = _Journal(rid, _journal_of(rid))
    resume_call = f"resume-{parked.get('idem_key', '')}"[:80]
    try:
        resume_args = json.loads(parked.get("args") or "{}")
    except ValueError:
        resume_args = {}
    resume_journal.start(parked["skill"], resume_args, resume_call)
    run = Run(source=row["source"], text=row["text"], principal=row["principal"],
              profile=row["profile"] or None, attended=False, trigger=row["trigger"],
              grant_principal=row["grant_owner"], taint=tuple(json.loads(row["taint"] or "[]")))
    fallback = owner_confirmer if owner_confirmer is not None else Parker()
    replay = ResumeConfirmer(parked, fallback)
    try:
        from .agents import AgentProfile

        spec = json.loads(row["profile_spec"] or "null")
        if not isinstance(spec, dict):
            raise ValueError("the parked run has no stored profile")
        spec["tools"] = tuple(spec.get("tools") or ())
        agent = unattended_agent(source=run.source, profile=AgentProfile(**spec))
        messages = json.loads(row["transcript"] or "[]")
        for m in messages:
            history._restore_signatures(m)
        agent.messages = messages
        agent.grant_principal = run.grant_principal
        agent.initial_taint = frozenset(run.taint)
        agent.confirmer = replay
        from . import registry
        from .safety import TurnMemory, confirmer_scope

        # The replay carries the run's taint (its job, its transcript), so an
        # outward grant stays suspended exactly as it was when the run parked.
        memory = TurnMemory()
        memory.taint.update(agent._transcript_taint())
        with confirmer_scope(replay, memory, principal=run.principal or None,
                             grant_principal=run.grant_principal or None):
            result = registry.dispatch(parked["skill"], json.loads(parked["args"]),
                                       source=run.source, allowed=agent._allowed, context=agent)
    except Exception as exc:
        _update(rid, status="failed", ended=time.time(), error=f"resume failed: {type(exc).__name__}")
        audit.record("run.resume_failed", run=rid, error=type(exc).__name__)
        _finish_proposal(row["proposal"], False, "The resumed run failed.")
        return None
    resume_journal.finish(resume_call)
    for m in agent.messages:
        if m.get("role") == "tool" and parked.get("tool_call_id") and \
                m.get("tool_call_id") == parked["tool_call_id"]:
            m["content"] = agent._cap_result(parked["skill"], result)
    # Continue the run under the same rules: the owner's live confirmer for
    # anything else, or park again. The replay approval is spent.
    parker = fallback if isinstance(fallback, Parker) else None
    if parker is None:
        agent.confirmer = fallback
    turn = _execute(rid, agent, CONTINUE_PROMPT.format(action=parked["action"][:200]), run,
                    parker=parker, keep_confirmer=parker is None)
    _finish_proposal(row["proposal"], turn.status in ("done", "partial", "waiting_approval"),
                     turn.reply or turn.error or turn.status)
    return turn


def _finish_proposal(pid: str, ok: bool, result: str) -> None:
    if not pid:
        return
    from .agents import proposals

    proposals.claim(pid)
    proposals.finish(pid, ok, result)


def proposal_decided(p: dict[str, Any]) -> None:
    """A decided ``approval`` proposal: a decline ends its run now."""
    if p.get("kind") != "approval" or not p.get("task"):
        return
    if p.get("status") in ("declined", "expired"):
        if _claim(p["task"], "waiting_approval", "declined", ended=time.time(),
                  result=f"the owner {p['status']} the action"):
            audit.record("run.declined", run=p["task"], reason=p["status"])


def ask(agent: Any, text: str, stop: Any = None, *, source: str = "", principal: str = "",
        allowed: frozenset[str] | None = None, attended: bool = True, trigger: str = "chat"):
    """``submit`` for a session's own agent: what the transports call per turn."""
    return submit(Run(source=source or getattr(agent, "source", "") or "session", text=text,
                      principal=principal or getattr(agent, "principal", "") or "",
                      attended=attended, trigger=trigger, agent=agent, stop=stop, allowed=allowed))


_started = False
_started_lock = threading.Lock()


def start() -> None:
    """Once per process that hosts runs (server, daemon): settle leftovers."""
    global _started
    with _started_lock:
        if _started:
            return
        _started = True
    try:
        fail_orphans()
        sweep()
    except Exception as exc:
        audit.record("run.start_failed", error=type(exc).__name__)
