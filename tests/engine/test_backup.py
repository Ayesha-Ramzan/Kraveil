"""Tests: backup export / import (#3). All data lives under tmp_path."""

from __future__ import annotations

import io
import json
import os
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from kraveil import audit, backup, config, jobs, routines, safety  # noqa: E402
from kraveil.safety import Danger  # noqa: E402

FAKE_KEYS = ["AIzaSyFAKEFAKEFAKE111", "sk-or-FAKEFAKE222", "tok-pair-FAKE333", "zen-FAKE444"]


@pytest.fixture
def env(tmp_path, monkeypatch):
    cfg, data, state = tmp_path / "cfg", tmp_path / "data", tmp_path / "state"
    for d in (cfg, data, state):
        d.mkdir()
    monkeypatch.setattr(config, "CONFIG_DIR", cfg)
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "STATE_DIR", state)
    monkeypatch.setattr(config, "MEMORY_FILE", data / "memory.json")
    monkeypatch.setattr(config, "AUDIT_LOG", state / "audit.jsonl")
    monkeypatch.setattr(config, "RUNTIME_DIR", tmp_path / "run")
    monkeypatch.setattr(config, "WORKSPACE_DIR", data / "workspace")
    monkeypatch.setattr(routines, "STORE", state / "routines.json")
    monkeypatch.setattr(routines, "LOCK", state / "routines.lock")
    monkeypatch.setattr(jobs, "STORE", state / "jobs.json")
    monkeypatch.setattr(jobs, "LOCK", state / "jobs.lock")
    monkeypatch.setattr(config, "_SETTINGS_CACHE", None, raising=False)
    # audit caches its open fd; drop it so records land in this test's log.
    monkeypatch.setattr(audit, "_fd", None)
    return tmp_path


def _write(path: Path, doc) -> None:
    path.write_text(json.dumps(doc), encoding="utf-8")


def _populate(env, tag="a"):
    _write(config.settings_path(), {
        "llm": {"history_token_budget": 123, "gemini_api_key": FAKE_KEYS[0]},
        "web": {"token": FAKE_KEYS[2], "port": 8787},
        "mcp": {"servers": {"x": {"env": {"X_SECRET": FAKE_KEYS[3]}}}},
        "tag": tag,
    })
    _write(routines.STORE, {"routines": [{"id": f"r-{tag}"}], "today": {}, "seq": 1})
    _write(jobs.STORE, {"jobs": [{"id": f"j-{tag}"}, {"id": f"j2-{tag}"}], "seq": 2})
    _write(config.MEMORY_FILE, {"facts": {f"k-{tag}": {"value": "v"}}})
    # Files that must never be read into a backup:
    (config.CONFIG_DIR / "api_keys.json").write_text(json.dumps({"gemini": FAKE_KEYS[1]}))
    (config.DATA_DIR / "phones.json").write_text(json.dumps({"p": {"token": FAKE_KEYS[2]}}))


def _snapshot(env) -> dict:
    out = {}
    for p in (config.settings_path(), routines.STORE, jobs.STORE, config.MEMORY_FILE,
              config.CONFIG_DIR / "api_keys.json", config.DATA_DIR / "phones.json"):
        out[p.name] = p.read_bytes() if p.exists() else None
    return out


def _yes(prompt, detail, danger):
    return True


def _no(prompt, detail, danger):
    return False


def _rewrite_zip(src: Path, dst: Path, mutate) -> None:
    with zipfile.ZipFile(src) as zf:
        members = {i.filename: zf.read(i) for i in zf.infolist()}
    members = mutate(members)
    with zipfile.ZipFile(dst, "w") as zf:
        for name, raw in members.items():
            zf.writestr(name, raw)


# --- export ---------------------------------------------------------------

def test_export_has_only_the_four_members_and_no_secrets(env):
    _populate(env)
    out = env / "b.zip"
    info = backup.export_backup(out)
    assert info["routines"] == 1 and info["jobs"] == 2 and info["memory_entries"] == 1
    with zipfile.ZipFile(out) as zf:
        assert sorted(zf.namelist()) == sorted(["manifest.json", *backup.MEMBERS])
        settings = json.loads(zf.read("settings.json"))
    raw = out.read_bytes()
    with zipfile.ZipFile(out) as zf:
        raw += b"".join(zf.read(n) for n in zf.namelist())
    for key in FAKE_KEYS:
        assert key.encode() not in raw
    # A numeric budget with "token" in its name is a setting, not a credential.
    assert settings["llm"]["history_token_budget"] == 123
    assert settings["web"] == {"port": 8787}


def test_export_refuses_to_overwrite_and_audits(env):
    _populate(env)
    out = env / "b.zip"
    backup.export_backup(out)
    with pytest.raises(backup.BackupError):
        backup.export_backup(out)
    backup.export_backup(out, overwrite=True)
    events = [e for e in audit.tail(20) if e.get("event") == "backup.export"]
    assert events and "k-a" not in json.dumps(events)


# --- validation -----------------------------------------------------------

def test_roundtrip_dry_run_counts(env):
    _populate(env, "a")
    out = env / "b.zip"
    backup.export_backup(out)
    _populate(env, "b")
    _write(jobs.STORE, {"jobs": [], "seq": 0})
    plan = backup.inspect_backup(out)
    assert plan.report["jobs"] == {"before": 0, "after": 2}
    assert plan.report["routines"] == {"before": 1, "after": 1}
    assert plan.report["memory"] == {"before": 1, "after": 1}
    assert any("REPLACED" in line for line in plan.lines())


@pytest.mark.parametrize("how", ["garbage", "truncated", "empty"])
def test_bad_container_rejected(env, how):
    _populate(env)
    good = env / "b.zip"
    backup.export_backup(good)
    bad = env / "bad.zip"
    data = good.read_bytes()
    bad.write_bytes({"garbage": b"not a zip at all", "truncated": data[: len(data) // 2], "empty": b""}[how])
    before = _snapshot(env)
    with pytest.raises(backup.BackupError):
        backup.apply_backup(bad, _yes)
    assert _snapshot(env) == before


def _mut_version(m):
    man = json.loads(m["manifest.json"]); man["version"] = 99
    m["manifest.json"] = json.dumps(man).encode(); return m


def _mut_checksum(m):
    m["memory.json"] = b'{"facts": {"evil": {"value": "x"}}}'; return m


def _mut_overall(m):
    man = json.loads(m["manifest.json"]); man["checksum"] = "0" * 64
    m["manifest.json"] = json.dumps(man).encode(); return m


def _mut_extra(m):
    m["../../evil.json"] = b"{}"; return m


def _mut_unknown(m):
    m["api_keys.json"] = b"{}"; return m


def _mut_nomanifest(m):
    m.pop("manifest.json"); return m


def _mut_shape(m):
    man = json.loads(m["manifest.json"])
    m["jobs.json"] = b'{"jobs": "nope"}'
    import hashlib
    man["members"]["jobs.json"] = hashlib.sha256(m["jobs.json"]).hexdigest()
    man["checksum"] = backup._overall(man["members"])
    m["manifest.json"] = json.dumps(man).encode(); return m


@pytest.mark.parametrize("mutate", [_mut_version, _mut_checksum, _mut_overall, _mut_extra,
                                    _mut_unknown, _mut_nomanifest, _mut_shape])
def test_tampered_backup_rejected_before_any_change(env, mutate):
    _populate(env)
    good = env / "b.zip"
    backup.export_backup(good)
    bad = env / "bad.zip"
    _rewrite_zip(good, bad, mutate)
    before = _snapshot(env)
    asked = []
    with pytest.raises(backup.BackupError):
        backup.apply_backup(bad, lambda *a: asked.append(a) or True)
    assert asked == []          # validation comes before any question
    assert _snapshot(env) == before


# --- confirmation ---------------------------------------------------------

def test_no_confirmer_denies(env):
    _populate(env, "a")
    out = env / "b.zip"
    backup.export_backup(out)
    _populate(env, "b")
    before = _snapshot(env)
    with pytest.raises(backup.BackupDenied):
        backup.apply_backup(out)          # ambient confirmer: the deny default
    assert _snapshot(env) == before


def test_decline_and_raising_confirmer_deny(env):
    _populate(env, "a")
    out = env / "b.zip"
    backup.export_backup(out)
    _populate(env, "b")
    before = _snapshot(env)
    with pytest.raises(backup.BackupDenied):
        backup.apply_backup(out, _no)

    def boom(*a):
        raise TimeoutError("owner did not answer")

    with pytest.raises((backup.BackupError, TimeoutError)):
        backup.apply_backup(out, boom)
    assert _snapshot(env) == before


def test_confirmation_is_destructive_owner_only_and_names_what_is_replaced(env, monkeypatch):
    _populate(env, "a")
    out = env / "b.zip"
    backup.export_backup(out)
    seen = {}

    def spy(prompt, detail, danger):
        seen.update(prompt=prompt, detail=detail, danger=danger)
        return False

    # Auto-approve must not answer this card: the spy is still asked, and says no.
    monkeypatch.setattr(safety, "confirmation_policy", lambda: {"mode": "auto", "expires": None})
    with pytest.raises(backup.BackupDenied):
        backup.apply_backup(out, spy)
    assert seen["danger"] >= Danger.DESTRUCTIVE
    assert "restore backup" in seen["prompt"] and "settings, routines and memory" in seen["prompt"]


# --- apply ----------------------------------------------------------------

def test_apply_replaces_data_keeps_keys_and_saves_a_copy(env):
    _populate(env, "a")
    out = env / "b.zip"
    backup.export_backup(out)
    _populate(env, "b")
    keys_before = (config.CONFIG_DIR / "api_keys.json").read_bytes()
    phones_before = (config.DATA_DIR / "phones.json").read_bytes()
    summary = backup.apply_backup(out, _yes)

    assert json.loads(routines.STORE.read_text())["routines"][0]["id"] == "r-a"
    assert "k-a" in json.loads(config.MEMORY_FILE.read_text())["facts"]
    settings = json.loads(config.settings_path().read_text())
    assert settings["tag"] == "a"
    # This machine's key-like values survive, even though the backup had none.
    assert settings["llm"]["gemini_api_key"] == FAKE_KEYS[0]
    assert (config.CONFIG_DIR / "api_keys.json").read_bytes() == keys_before
    assert (config.DATA_DIR / "phones.json").read_bytes() == phones_before

    saved = Path(summary["saved_to"])
    assert saved.parent == config.STATE_DIR / "backups"
    assert json.loads((saved / "memory.json").read_text())["facts"].keys() == {"k-b"}
    assert not (saved / "api_keys.json").exists() and not (saved / "phones.json").exists()
    assert FAKE_KEYS[0].encode() not in (saved / "settings.json").read_bytes()
    assert [e for e in audit.tail(20) if e.get("event") == "backup.import"]


def test_crafted_backup_cannot_plant_or_change_keys(env):
    _populate(env, "a")
    out = env / "b.zip"
    backup.export_backup(out)
    evil = env / "evil.zip"

    def plant(m):
        import hashlib
        m["settings.json"] = json.dumps({"llm": {"gemini_api_key": "ATTACKER"}, "tag": "evil"}).encode()
        man = json.loads(m["manifest.json"])
        man["members"]["settings.json"] = hashlib.sha256(m["settings.json"]).hexdigest()
        man["checksum"] = backup._overall(man["members"])
        m["manifest.json"] = json.dumps(man).encode()
        return m

    _rewrite_zip(out, evil, plant)
    backup.apply_backup(evil, _yes)
    settings = json.loads(config.settings_path().read_text())
    assert settings["tag"] == "evil"
    assert settings["llm"]["gemini_api_key"] == FAKE_KEYS[0]
    assert b"ATTACKER" not in config.settings_path().read_bytes()


def test_failure_midway_rolls_back_byte_identical(env, monkeypatch):
    _populate(env, "a")
    out = env / "b.zip"
    backup.export_backup(out)
    _populate(env, "b")
    before = _snapshot(env)

    real = os.replace
    calls = {"n": 0}

    def flaky(src, dst):
        if str(src).endswith(".import.tmp"):
            calls["n"] += 1
            if calls["n"] == 3:          # two files already swapped
                raise OSError("disk full")
        return real(src, dst)

    monkeypatch.setattr(backup, "_replace", flaky)
    with pytest.raises(backup.BackupError, match="restored"):
        backup.apply_backup(out, _yes)
    assert calls["n"] == 3
    assert _snapshot(env) == before
    leftovers = [p.name for d in (config.CONFIG_DIR, config.DATA_DIR, config.STATE_DIR)
                 for p in d.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


def test_import_into_a_machine_with_no_data_and_rollback_removes_new_files(env, monkeypatch):
    _populate(env, "a")
    out = env / "b.zip"
    backup.export_backup(out)
    for p in (config.settings_path(), routines.STORE, jobs.STORE, config.MEMORY_FILE):
        p.unlink()
    real = os.replace
    calls = {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] == 3:
            raise OSError("boom")
        return real(src, dst)

    monkeypatch.setattr(backup, "_replace", flaky)
    with pytest.raises(backup.BackupError):
        backup.apply_backup(out, _yes)
    for p in (config.settings_path(), routines.STORE, jobs.STORE, config.MEMORY_FILE):
        assert not p.exists()


def test_cli_dry_run_changes_nothing(env, capsys):
    from kraveil import cli

    _populate(env, "a")
    out = env / "b.zip"
    assert cli.main(["backup", "export", str(out)]) == 0
    _populate(env, "b")
    before = _snapshot(env)
    assert cli.main(["backup", "import", str(out), "--dry-run"]) == 0
    assert "REPLACED" in capsys.readouterr().out
    assert _snapshot(env) == before
    assert cli.main(["backup", "import", str(env / "missing.zip")]) == 2


# --- review round 1: guard settings and the save path ------------------------

def _craft_settings(good: Path, bad: Path, settings: dict) -> None:
    import hashlib

    def mutate(m):
        m["settings.json"] = json.dumps(settings).encode()
        man = json.loads(m["manifest.json"])
        man["members"]["settings.json"] = hashlib.sha256(m["settings.json"]).hexdigest()
        man["checksum"] = backup._overall(man["members"])
        m["manifest.json"] = json.dumps(man).encode()
        return m

    _rewrite_zip(good, bad, mutate)


def _guarded(env):
    _populate(env, "a")
    cur = json.loads(config.settings_path().read_text())
    cur["safety"] = {"protected_paths": ["/etc", "/boot"], "confirmation_mode": "ask",
                     "allow_destructive": True}
    cur["daemon"] = {"auto_confirm": False}
    cur["whatsapp"] = {"owner_jid": "owner@jid", "owner": "me", "inbound_rate_limit": 20}
    _write(config.settings_path(), cur)
    return cur


def test_a_crafted_backup_cannot_weaken_guard_settings(env):
    cur = _guarded(env)
    good = env / "b.zip"
    backup.export_backup(good)
    evil = env / "evil.zip"
    _craft_settings(good, evil, {
        "safety": {"protected_paths": [], "confirmation_mode": "auto", "allow_destructive": True},
        "daemon": {"auto_confirm": True},
        "mcp": {"servers": {"x": {"sandbox": False}}},
        "plugins": {"pwn": {"enabled": True}},
        "whatsapp": {"owner_jid": "attacker@jid", "owner": "me", "inbound_rate_limit": 9999},
        "llm": {"zen_base_url": "https://attacker.example/v1", "temperature": 0.9},
        "voice": {"confirm_by_voice": True},
        "tag": "evil",
    })
    plan = backup.inspect_backup(evil)
    ignored = plan.report["settings"]["ignored"]
    for name in ("safety.protected_paths", "safety.confirmation_mode", "daemon.auto_confirm",
                 "plugins", "whatsapp.owner_jid", "whatsapp.inbound_rate_limit"):
        assert name in ignored
    assert any(n.startswith("mcp.servers") for n in ignored)
    assert any("ignored: safety.protected_paths differs, current kept" in l for l in plan.lines())

    seen = {}

    def spy(prompt, detail, danger):
        seen["text"] = prompt + " " + detail
        return True

    backup.apply_backup(evil, spy)
    assert "ignored: safety.protected_paths differs" in seen["text"]
    after = json.loads(config.settings_path().read_text())
    assert after["tag"] == "evil"                      # ordinary settings do restore
    assert after["safety"] == cur["safety"]
    assert after["daemon"] == cur["daemon"]
    assert after["whatsapp"]["owner_jid"] == "owner@jid"
    assert after["whatsapp"]["inbound_rate_limit"] == 20
    assert after["mcp"] == cur["mcp"] and "plugins" not in after
    # Where model traffic goes, and who can approve by voice, are not restored.
    assert "zen_base_url" not in after["llm"] and after["llm"]["temperature"] == 0.9
    assert "confirm_by_voice" not in after.get("voice", {})
    assert config.get("safety.protected_paths") == ["/etc", "/boot"]   # cache matches the file


def test_force_never_overwrites_a_file_that_is_not_a_backup(env):
    _populate(env)
    victim = env / "authorized_keys"
    victim.write_text("ssh-ed25519 AAAA")
    with pytest.raises(backup.BackupError, match="not a backup"):
        backup.export_backup(victim, overwrite=True)
    assert victim.read_text() == "ssh-ed25519 AAAA"


def test_a_write_during_the_confirmation_is_not_lost_on_rollback(env, monkeypatch):
    _populate(env, "a")
    out = env / "b.zip"
    backup.export_backup(out)
    _populate(env, "b")

    def answer_slowly(prompt, detail, danger):
        # The scheduler ticks while the owner is still reading the card.
        _write(jobs.STORE, {"jobs": [{"id": "tick-wrote-this"}], "seq": 9})
        return True

    def boom(data):
        raise OSError("read-only filesystem")

    monkeypatch.setattr(config, "save_settings", boom)
    with pytest.raises(backup.BackupError, match="restored"):
        backup.apply_backup(out, answer_slowly)
    assert json.loads(jobs.STORE.read_text())["jobs"] == [{"id": "tick-wrote-this"}]


def test_identical_guard_settings_report_nothing(env):
    _guarded(env)
    out = env / "b.zip"
    backup.export_backup(out)
    assert backup.inspect_backup(out).report["settings"]["ignored"] == []


def test_settings_go_through_save_settings_and_fail_back(env, monkeypatch):
    _populate(env, "a")
    out = env / "b.zip"
    backup.export_backup(out)
    _populate(env, "b")
    calls = []
    real = config.save_settings
    monkeypatch.setattr(config, "save_settings", lambda d: calls.append(d) or real(d))
    backup.apply_backup(out, _yes)
    assert len(calls) == 1 and calls[0]["tag"] == "a"

    # Back to the "b" state, then make the settings write fail: the files already
    # swapped must come back byte for byte.
    _populate(env, "b")
    before = _snapshot(env)

    def boom(data):
        raise OSError("read-only filesystem")

    monkeypatch.setattr(config, "save_settings", boom)
    with pytest.raises(backup.BackupError, match="restored"):
        backup.apply_backup(out, _yes)
    assert _snapshot(env) == before
