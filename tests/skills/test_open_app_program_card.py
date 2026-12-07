"""open_app: installed apps open directly, any other program asks first (#14)."""

from __future__ import annotations

import pytest

from kraveil import registry, safety
from kraveil.platform import appreg, apps, commands
from kraveil.skills import apps as skill_apps  # noqa: F401  (registers open_app)


@pytest.fixture
def machine(monkeypatch, tmp_path):
    """No desktop entries, one executable called `reboot`, nothing really runs."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    exe = bindir / "reboot"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(apps, "index", lambda: [])
    monkeypatch.setattr(commands, "process_running", lambda n: "pid 5")
    monkeypatch.setattr(apps.time, "sleep", lambda s: None)
    spawned: list[list[str]] = []
    monkeypatch.setattr(apps.shell, "spawn", lambda args, **k: spawned.append(list(args)))
    return str(exe), spawned


def _open(confirmer, name="reboot", source="cli"):
    with safety.confirmer_scope(confirmer):
        return str(registry.dispatch("open_app", {"app_name": name}, source=source))


def test_approved_card_names_the_binary_and_runs_exactly_it(machine):
    exe, spawned = machine
    cards = []
    out = _open(lambda action, detail, danger: cards.append((action, danger)) or True)
    assert spawned == [[exe]] and "verified" in out
    assert cards == [(f"run program {exe}", safety.Danger.DESTRUCTIVE)]


@pytest.mark.parametrize("answer", [False, None, "yes"])
def test_anything_but_approval_runs_nothing(machine, answer):
    _, spawned = machine
    _open(lambda *a: answer)
    assert spawned == []


def test_failing_card_denies(machine):
    _, spawned = machine

    def broken(*a):
        raise TimeoutError

    _open(broken)
    assert spawned == []


def test_unattended_never_runs_even_in_auto_mode(machine, monkeypatch):
    _, spawned = machine
    monkeypatch.setattr(safety, "confirmation_policy", lambda: {"mode": "auto"})
    monkeypatch.setattr(safety, "_auto_seconds_left", lambda: 3600)
    out = str(registry.dispatch("open_app", {"app_name": "reboot"}, source="job"))
    assert spawned == [] and "confirmation" in out


def test_auto_approve_does_not_answer_for_a_live_owner(machine, monkeypatch):
    _, spawned = machine
    monkeypatch.setattr(safety, "confirmation_policy", lambda: {"mode": "auto"})
    monkeypatch.setattr(safety, "_auto_seconds_left", lambda: 3600)
    asked = []
    _open(lambda *a: asked.append(a) and False)
    assert len(asked) == 1 and spawned == []


def test_learned_program_name_still_asks(machine):
    exe, spawned = machine
    appreg.learn(["restart box"], kind="cli", ident=exe, display="reboot")
    asked = []
    _open(lambda *a: asked.append(a) and False, name="restart box")
    assert len(asked) == 1 and spawned == []


def test_executable_path_asks_instead_of_going_to_the_default_handler(machine, monkeypatch, tmp_path):
    _, spawned = machine
    script = tmp_path / "tool.run"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(commands, "resolve_command", lambda n: commands.Resolution())
    monkeypatch.setattr(apps, "open_uri", lambda t: pytest.fail("opened without a card"))
    asked = []
    _open(lambda *a: asked.append(a) and False, name="tool.run")
    assert len(asked) == 1 and spawned == []


def test_installed_desktop_app_opens_without_a_card(machine, monkeypatch, tmp_path):
    entry = apps.DesktopEntry(name="Foot", exec_cmd="foot", path=tmp_path / "foot.desktop")
    monkeypatch.setattr(apps, "index", lambda: [entry])
    monkeypatch.setattr(apps, "_launch_verified", lambda e, q, **k: f"Launched {e.name}.")
    assert "Launched Foot" in _open(lambda *a: pytest.fail("asked"), name="foot")
