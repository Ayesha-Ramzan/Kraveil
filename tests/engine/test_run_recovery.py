"""Interrupted-run recovery view and safe retry (#5).

A run is "killed" the way a real crash does it: a skill raises a BaseException
that nothing in the loop catches, the row stays `running`, its pid is then
pointed at a dead process and `fail_orphans` marks it interrupted.
"""

from __future__ import annotations

import json
import sqlite3
import time

import pytest

from kraveil import audit, llm, registry, runtime, safety
from kraveil.agents import AgentProfile, proposals
from kraveil.llm import Reply, ToolCall
from kraveil.registry import skill
from kraveil.safety import Danger, Verdict

RAN: list[tuple[str, dict]] = []
WORLD = {"die": True}
PROFILE = AgentProfile(name="rec-test", purpose="p",
                       tools=("zz_read", "zz_read_die", "zz_wipe", "zz_wipe_die", "zz_send"))


class Killed(BaseException):
    """The process dying: not an Exception, so nothing in the stack handles it."""


@pytest.fixture(autouse=True)
def world():
    RAN.clear()
    WORLD["die"] = True
    made = []

    def reg(fn, **kw):
        skill(**kw)(fn)
        made.append(kw["name"])

    def zz_read(what: str = "x") -> str:
        """Read.

        Args:
            what: What.
        """
        RAN.append(("zz_read", {"what": what}))
        return f"read {what}"

    def zz_read_die(what: str = "x") -> str:
        """Read, then the process dies.

        Args:
            what: What.
        """
        RAN.append(("zz_read_die", {"what": what}))
        if WORLD["die"]:
            raise Killed()
        return "read ok"

    def zz_wipe(target: str, password: str = "", _source: str = "local") -> str:
        """Wipe.

        Args:
            target: What.
            password: A secret.
        """
        safety.enforce(Verdict(danger=Danger.DESTRUCTIVE, reasons=["deletes"]), f"wipe '{target}'",
                       skill="zz_wipe", source=_source,
                       targets=safety.describe_targets(f"wipe:{target}"))
        RAN.append(("zz_wipe", {"target": target}))
        return f"wiped {target}"

    def zz_wipe_die(target: str, _source: str = "local") -> str:
        """Wipe, and the process dies right after it happened.

        Args:
            target: What.
        """
        safety.enforce(Verdict(danger=Danger.DESTRUCTIVE, reasons=["deletes"]), f"wipe '{target}'",
                       skill="zz_wipe_die", source=_source,
                       targets=safety.describe_targets(f"wipe:{target}"))
        RAN.append(("zz_wipe_die", {"target": target}))
        if WORLD["die"]:
            raise Killed()
        return "wiped"

    def zz_send(channel: str, _source: str = "local") -> str:
        """Send.

        Args:
            channel: Where.
        """
        safety.enforce(Verdict(danger=Danger.GUARDED, reasons=["sends"]), f"send to '{channel}'",
                       skill="zz_send", source=_source,
                       targets=safety.describe_targets(f"channel:{channel}"))
        RAN.append(("zz_send", {"channel": channel}))
        return "sent"

    reg(zz_read, name="zz_read")
    reg(zz_read_die, name="zz_read_die")
    reg(zz_wipe, name="zz_wipe", danger=Danger.DESTRUCTIVE)
    reg(zz_wipe_die, name="zz_wipe_die", danger=Danger.DESTRUCTIVE)
    reg(zz_send, name="zz_send", danger=Danger.GUARDED, scope=("channel",), outward=True)
    yield
    for name in made:
        registry._registry.pop(name, None)


@pytest.fixture
def model(monkeypatch):
    class Script(list):
        calls: list = []

    script = Script()
    script.calls = []

    def complete(messages, **kw):
        script.calls.append(json.loads(json.dumps(messages, default=str)))
        return script.pop(0) if script else Reply(text="done")

    monkeypatch.setattr(llm.client(), "complete", complete)
    return script


def tool(name, **args):
    return Reply(tool_calls=[ToolCall(name, args, f"c-{name}")])


def die_in(text, *, attended=True, confirmer=lambda *a: True):
    """Run `text` until a skill kills the process; return the interrupted run id."""
    with pytest.raises(Killed):
        runtime.submit(runtime.Run(source="web", text=text, principal="p1", attended=attended,
                                   profile=PROFILE, confirmer=confirmer if attended else None,
                                   trigger="chat"))
    with runtime.closing(runtime._connect()) as conn:
        rid = conn.execute("SELECT id FROM runs ORDER BY created DESC LIMIT 1").fetchone()["id"]
    runtime._update(rid, pid=999999999)
    runtime.fail_orphans()
    return rid


# -- the recovery view --------------------------------------------------------------------

def test_killed_mid_read_only_step(model):
    model.extend([tool("zz_read", what="a"), tool("zz_read_die", what="b")])
    rid = die_in("look at things")
    run = runtime.get(rid)
    view = run["recovery"]
    assert run["status"] == "failed" and run["interrupted"] is True
    assert [s["name"] for s in view["completed"]] == ["zz_read"]
    assert view["stopped_at"]["name"] == "zz_read_die" and "what='b'" in view["stopped_at"]["args"]
    assert view["unknown"] is None                      # read-only: safe to do again
    assert view["can_retry"] is True and view["tracked"] is True


def test_killed_mid_destructive_step_is_unknown(model):
    model.extend([tool("zz_read"), tool("zz_wipe_die", target="tmp")])
    rid = die_in("clean up")
    view = runtime.get(rid)["recovery"]
    assert view["unknown"]["name"] == "zz_wipe_die" and view["unknown"]["danger"] == "DESTRUCTIVE"
    assert view["stopped_at"] == view["in_flight"][-1]
    assert [s["name"] for s in view["completed"]] == ["zz_read"]
    assert RAN[-1][0] == "zz_wipe_die"                  # it really did run


def test_a_card_waiting_when_killed_is_also_unknown(model):
    """Killed while the card was open: it did not run, but we cannot tell - so unknown."""
    model.append(tool("zz_wipe", target="tmp"))

    def dies_on_card(*a):
        raise Killed()

    rid = die_in("clean up", confirmer=dies_on_card)
    assert RAN == []
    assert runtime.get(rid)["recovery"]["unknown"]["name"] == "zz_wipe"


def test_ordinary_failures_are_not_interrupted(model, monkeypatch):
    def broken(messages, **kw):
        raise RuntimeError("provider down")

    monkeypatch.setattr(llm.client(), "complete", broken)
    turn = runtime.submit(runtime.Run(source="web", text="hi", confirmer=lambda *a: True))
    run = runtime.get(turn.run_id)
    assert run["status"] == "failed" and run["interrupted"] is False
    assert run["recovery"]["can_retry"] is False
    with pytest.raises(runtime.RetryRefused, match="not interrupted"):
        runtime.retry(turn.run_id)


def test_journal_redacts_secret_arguments(model):
    model.extend([tool("zz_wipe", target="tmp", password="hunter2"), tool("zz_read_die")])
    rid = die_in("do it")
    blob = json.dumps(runtime.get(rid))
    assert "hunter2" not in blob and "redacted" in blob


def test_a_run_from_before_journals_is_untracked_but_interrupted():
    with runtime._lock(), runtime.closing(runtime._connect()) as conn:
        conn.execute("INSERT INTO runs (id, source, attended, status, created, text, error) VALUES "
                     "(?,?,?,?,?,?,?)", ("rold", "web", 1, "failed", time.time(), "old request",
                                         "interrupted: Kraveil stopped while this run was in progress"))
        conn.commit()
    view = runtime.get("rold")["recovery"]
    assert view["interrupted"] and view["tracked"] is False and view["can_retry"]
    assert "no record of what the interrupted run did" in runtime._retry_text(
        runtime.get("rold"), view)


def test_old_databases_get_the_new_columns(tmp_path, monkeypatch):
    from kraveil.agents import history

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE runs (id TEXT PRIMARY KEY, source TEXT NOT NULL, attended INTEGER "
                 "NOT NULL, status TEXT NOT NULL, created REAL NOT NULL)")
    conn.execute("INSERT INTO runs VALUES ('r1','web',1,'done',1.0)")
    conn.commit()
    conn.close()
    monkeypatch.setattr(history, "_connect", lambda: sqlite3.connect(path))
    with runtime.closing(runtime._connect()) as c:
        cols = {r[1] for r in c.execute("PRAGMA table_info(runs)")}
    assert {"journal", "interrupted", "retried_by", "retried_from"} <= cols


# -- retry ---------------------------------------------------------------------------------

def test_retry_makes_a_new_run_and_leaves_the_old_one_alone(model):
    model.extend([tool("zz_read", what="a"), tool("zz_wipe_die", target="tmp")])
    rid = die_in("clean up tmp")
    before = runtime.get(rid)
    ran_before = list(RAN)
    WORLD["die"] = False
    model.extend([Reply(text="checked, nothing to do")])
    turn = runtime.retry(rid, "web", confirmer=lambda *a: True)

    assert RAN == ran_before                             # nothing was replayed or re-run
    assert turn.run_id != rid and turn.status == "done"
    new = runtime.get(turn.run_id)
    assert new["retried_from"] == rid and new["trigger"] == "retry"
    assert new["text"] == "clean up tmp"                 # the stored request is the original
    old = runtime.get(rid)
    assert old["retried_by"] == turn.run_id
    for key in ("status", "error", "steps", "journal", "text", "result", "interrupted"):
        assert old[key] == before[key]
    sent = json.dumps(model.calls[-1])
    assert "MAY ALREADY HAVE HAPPENED" in sent and "zz_wipe_die" in sent
    assert "Steps that finished" in sent and "zz_read" in sent


def test_a_read_only_stop_does_not_warn(model):
    model.extend([tool("zz_read_die")])
    rid = die_in("look")
    WORLD["die"] = False
    runtime.retry(rid, "web", confirmer=lambda *a: True)
    sent = json.dumps(model.calls[-1])
    assert "MAY ALREADY HAVE HAPPENED" not in sent and "safe to do again" in sent


def test_a_second_retry_is_refused(model):
    model.extend([tool("zz_read_die")])
    rid = die_in("look")
    WORLD["die"] = False
    first = runtime.retry(rid, "web", confirmer=lambda *a: True)
    with pytest.raises(runtime.RetryRefused, match="already"):
        runtime.retry(rid, "web", confirmer=lambda *a: True)
    assert runtime.get(rid)["retried_by"] == first.run_id
    assert runtime.get(rid)["recovery"]["can_retry"] is False


def test_two_callers_cannot_both_start_a_retry(model):
    model.extend([tool("zz_read_die")])
    rid = die_in("look")
    with runtime._lock(), runtime.closing(runtime._connect()) as conn:
        conn.execute("UPDATE runs SET retried_by='pending' WHERE id=?", (rid,))   # the other caller won
        conn.commit()
    with pytest.raises(runtime.RetryRefused):
        runtime.retry(rid, "web", confirmer=lambda *a: True)


def test_a_failed_start_releases_the_claim(model, monkeypatch):
    model.extend([tool("zz_read_die")])
    rid = die_in("look")

    def boom(run):
        raise OSError("db locked")

    monkeypatch.setattr(runtime, "submit", boom)
    with pytest.raises(OSError):
        runtime.retry(rid, "web")
    assert runtime.get(rid)["retried_by"] == "" and runtime.get(rid)["recovery"]["can_retry"]


def test_refused_cases(model):
    with pytest.raises(runtime.RetryRefused, match="no such run"):
        runtime.retry("rnope")
    with runtime._lock(), runtime.closing(runtime._connect()) as conn:
        conn.execute("INSERT INTO runs (id, source, attended, status, created, text, interrupted, "
                     "journal) VALUES ('rempty','web',1,'failed',1.0,'  ',1,'[]')")
        conn.commit()
    with pytest.raises(runtime.RetryRefused, match="no request text"):
        runtime.retry("rempty")


def test_the_retry_asks_again_and_a_decline_runs_nothing(model):
    model.extend([tool("zz_read"), tool("zz_wipe_die", target="tmp")])
    rid = die_in("clean up tmp")
    ran_before = list(RAN)
    model.extend([tool("zz_wipe", target="tmp")])
    asked = []

    def decline(action, detail, danger):
        asked.append((action, danger))
        return False

    turn = runtime.retry(rid, "web", confirmer=decline)
    assert len(asked) == 1 and "wipe 'tmp'" in asked[0][0]       # the card appears again
    assert RAN == ran_before and turn.status in ("declined", "done")


def test_no_confirmer_denies_in_the_retry(model):
    model.extend([tool("zz_wipe_die", target="tmp")])
    rid = die_in("clean up tmp")
    ran_before = list(RAN)
    model.extend([tool("zz_wipe", target="tmp")])
    turn = runtime.retry(rid, "web")                             # attended, nobody to ask
    assert RAN == ran_before and turn.status in ("declined", "done", "partial")
    assert ("zz_wipe", {"target": "tmp"}) not in RAN


def test_an_unattended_retry_parks_instead_of_acting(model):
    model.extend([tool("zz_read_die")])
    rid = die_in("send the report", attended=False)
    WORLD["die"] = False
    model.extend([tool("zz_send", channel="general")])
    turn = runtime.retry(rid, "schedule:j1")
    assert turn.status == "waiting_approval" and ("zz_send", {"channel": "general"}) not in RAN
    assert runtime.get(turn.run_id)["attended"] == 0


def test_a_parked_approval_is_not_a_retry_and_still_resumes_once(model):
    model.extend([tool("zz_wipe", target="tmp")])
    turn = runtime.submit(runtime.Run(source="schedule:j1", text="clean", attended=False,
                                      profile=PROFILE, trigger="job:j1"))
    assert turn.status == "waiting_approval"
    with pytest.raises(runtime.RetryRefused, match="approval"):
        runtime.retry(turn.run_id)
    p = proposals.get(runtime.get(turn.run_id)["proposal"])
    proposals.decide(p["id"], "approve", source="web", by="web")
    assert runtime.resume(turn.run_id) is not None
    assert runtime.resume(turn.run_id) is None
    assert RAN.count(("zz_wipe", {"target": "tmp"})) == 1
    done = [e for e in runtime.get(turn.run_id)["journal"] if e["name"] == "zz_wipe"]
    assert done and all(e["state"] == "done" for e in done)


def test_retry_audit_carries_ids_only(model):
    model.extend([tool("zz_read_die")])
    rid = die_in("a very private request text")
    WORLD["die"] = False
    turn = runtime.retry(rid, "web", confirmer=lambda *a: True)
    events = [e for e in audit.tail(200) if e.get("event") == "run.retried" and e.get("run") == rid]
    assert len(events) == 1 and events[0]["new"] == turn.run_id
    assert "private" not in json.dumps(events)


def test_a_retry_that_is_itself_killed_spends_the_claim(model):
    model.extend([tool("zz_read_die")])
    rid = die_in("look")
    # WORLD["die"] stays True: the retry run is killed too, mid-step.
    model.extend([tool("zz_read_die")])
    with pytest.raises(Killed):
        runtime.retry(rid, "web", confirmer=lambda *a: True)
    row = runtime.get(rid)
    assert row["retried_by"].startswith("r") and row["retried_by"] != "pending"
    with pytest.raises(runtime.RetryRefused, match="already"):
        runtime.retry(rid, "web", confirmer=lambda *a: True)


def test_a_retry_keeps_the_runs_tool_restriction(model):
    model.extend([tool("zz_read_die")])
    with pytest.raises(Killed):
        runtime.submit(runtime.Run(source="web", text="only reads", attended=True, profile=PROFILE,
                                   confirmer=lambda *a: True,
                                   allowed=frozenset({"zz_read", "zz_read_die"})))
    with runtime.closing(runtime._connect()) as conn:
        rid = conn.execute("SELECT id FROM runs ORDER BY created DESC LIMIT 1").fetchone()["id"]
    runtime._update(rid, pid=999999999)
    runtime.fail_orphans()
    WORLD["die"] = False
    model.extend([tool("zz_wipe", target="tmp"), Reply(text="ok")])
    runtime.retry(rid, "web", confirmer=lambda *a: True)
    assert ("zz_wipe", {"target": "tmp"}) not in RAN            # not in the original's tool set


def test_secrets_inside_argument_values_are_scrubbed(model):
    cmd = "curl -H 'Authorization: Bearer sk-live-ABCDEF123456' https://x token=hunter2"
    model.extend([tool("zz_read", what=cmd), tool("zz_read_die")])
    rid = die_in("call the api")
    blob = json.dumps(runtime.get(rid))
    assert "sk-live-ABCDEF123456" not in blob and "hunter2" not in blob
    WORLD["die"] = False
    runtime.retry(rid, "web", confirmer=lambda *a: True)
    retry_call = json.dumps(model.calls[-1])                    # a fresh agent: only the retry text
    assert "[retry]" in retry_call
    assert "hunter2" not in retry_call and "ABCDEF123456" not in retry_call


def test_another_principals_run_cannot_be_retried(model):
    model.extend([tool("zz_read_die")])
    rid = die_in("look")                                         # principal p1
    with pytest.raises(runtime.RetryRefused, match="no such run"):
        runtime.retry(rid, "web", principal="someone-else")
    assert runtime.get(rid)["retried_by"] == ""
    WORLD["die"] = False
    runtime.retry(rid, "web", confirmer=lambda *a: True, principal="p1")


def test_a_sub_agents_result_does_not_close_the_parents_step():
    journal = runtime._Journal("rx", [])
    journal.entries = []
    journal.start("delegate", {}, "delegate")
    journal.start("zz_read", {}, "delegate", agent="helper")      # same id, from the sub-agent
    journal.finish("delegate", "zz_read", agent="helper")
    states = {(e["name"], e.get("agent", "")): e["state"] for e in journal.entries}
    assert states == {("delegate", ""): "started", ("zz_read", "helper"): "done"}


def test_nothing_retries_by_itself(model):
    model.extend([tool("zz_read_die")])
    rid = die_in("look")
    runtime.fail_orphans()
    runtime.sweep()
    assert runtime.get(rid)["retried_by"] == "" and len(runtime.listing()) == 1
