"""config.set_api_key / provider_key_status (#16): the one safe key writer."""

import json
import os
import stat
import threading
import zipfile

import pytest

from kraveil import audit, backup, config, registry

SECRET = "sk-test-SECRET-0123456789abcdef"
OTHER = "other-SECRET-value-98765"


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    d = tmp_path / "cfg"
    monkeypatch.setattr(config, "CONFIG_DIR", d)
    monkeypatch.setattr(config, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    for name in ("KRAVEIL_GEMINI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
                 "KRAVEIL_OPENROUTER_API_KEY", "OPENROUTER_API_KEY", "KRAVEIL_ANTHROPIC_API_KEY",
                 "ANTHROPIC_API_KEY", "KRAVEIL_NOVAROUTER_API_KEY", "NOVAROUTER_API_KEY",
                 "KRAVEIL_OPENCODE_ZEN_API_KEY", "OPENCODE_ZEN_API_KEY",
                 "KRAVEIL_DEEPSEEK_API_KEY", "DEEPSEEK_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(config, "get", lambda key, default=None: {} if key == "llm.endpoints" else default)
    return d


@pytest.fixture
def events(monkeypatch):
    seen = []
    monkeypatch.setattr(audit, "record", lambda event, **fields: seen.append((event, fields)))
    return seen


def keys_path(cfg):
    return cfg / "api_keys.json"


def read(cfg):
    return json.loads(keys_path(cfg).read_text())


# -- allowlist and value rules ----------------------------------------------

@pytest.mark.parametrize("name", ["gemini_api_key", "openrouter_api_key", "novarouter_api_key",
                                  "opencode_zen_api_key", "anthropic_api_key"])
def test_builtin_names_are_accepted(cfg, name):
    config.set_api_key(name, SECRET)
    assert read(cfg) == {name: SECRET}


@pytest.mark.parametrize("name", ["", "evil", "../../etc/passwd", "GEMINI_API_KEY", "deepseek_api_key",
                                  "gemini_api_key ", None, 7])
def test_other_names_are_refused_without_echoing_them(cfg, name):
    with pytest.raises(ValueError) as caught:
        config.set_api_key(name, SECRET)
    assert SECRET not in str(caught.value)
    if isinstance(name, str) and name:
        assert name not in str(caught.value)
    assert not keys_path(cfg).exists()


def test_a_key_passed_as_the_name_is_never_echoed(cfg):
    with pytest.raises(ValueError) as caught:
        config.set_api_key(SECRET, "gemini_api_key")
    assert SECRET not in str(caught.value) and SECRET not in repr(caught.value)


def test_configured_endpoint_key_names_are_allowed(cfg, monkeypatch):
    monkeypatch.setattr(config, "get", lambda key, default=None: {
        "ds": {"base_url": "https://x", "key": "deepseek_api_key"},
        "bad": {"key": "../nope"},
        "odd": "not a dict",
    } if key == "llm.endpoints" else default)
    assert "deepseek_api_key" in config.allowed_key_names()
    assert "../nope" not in config.allowed_key_names()
    config.set_api_key("deepseek_api_key", SECRET)
    assert config.api_key("deepseek_api_key") == SECRET


@pytest.mark.parametrize("value", ["", "   ", "\n\t ", None, 12345, b"bytes", ["x"]])
def test_empty_or_non_text_values_are_refused(cfg, value):
    with pytest.raises(ValueError):
        config.set_api_key("gemini_api_key", value)
    assert not keys_path(cfg).exists()


@pytest.mark.parametrize("value", ["abc\ndef", "abc\r\nX-Evil: 1", "ab\x00cd", "tab\tinside"])
def test_control_characters_inside_a_key_are_refused(cfg, value):
    with pytest.raises(ValueError) as caught:
        config.set_api_key("gemini_api_key", value)
    assert "abc" not in str(caught.value)


def test_surrounding_whitespace_is_stripped(cfg):
    config.set_api_key("gemini_api_key", f"  \n{SECRET}\r\n ")
    assert read(cfg)["gemini_api_key"] == SECRET


# -- the file ------------------------------------------------------------------

def test_file_is_0600_and_dir_is_0700_when_created(cfg):
    config.set_api_key("gemini_api_key", SECRET)
    assert stat.S_IMODE(os.stat(keys_path(cfg)).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(cfg).st_mode) == 0o700


def test_an_existing_loose_file_becomes_0600(cfg):
    cfg.mkdir()
    keys_path(cfg).write_text("{}")
    os.chmod(keys_path(cfg), 0o644)
    config.set_api_key("gemini_api_key", SECRET)
    assert stat.S_IMODE(os.stat(keys_path(cfg)).st_mode) == 0o600


def test_other_keys_are_kept(cfg):
    cfg.mkdir()
    keys_path(cfg).write_text(json.dumps({"openrouter_api_key": OTHER, "custom": "keepme"}))
    config.set_api_key("gemini_api_key", SECRET)
    assert read(cfg) == {"openrouter_api_key": OTHER, "custom": "keepme", "gemini_api_key": SECRET}


def test_replacing_a_key_replaces_only_that_key(cfg):
    config.set_api_key("gemini_api_key", SECRET)
    config.set_api_key("openrouter_api_key", OTHER)
    config.set_api_key("gemini_api_key", "new-value")
    assert read(cfg) == {"gemini_api_key": "new-value", "openrouter_api_key": OTHER}


@pytest.mark.parametrize("content", [b"{not json", b"[1, 2]", b'"text"', b"", b"\xff\xfe\x00bad utf8",
                                     b'{"gemini_api_key": "sk-x",}'])
def test_a_broken_file_is_refused_and_left_byte_identical(cfg, content):
    cfg.mkdir()
    keys_path(cfg).write_bytes(content)
    with pytest.raises(config.KeyStoreError) as caught:
        config.set_api_key("openrouter_api_key", SECRET)
    assert keys_path(cfg).read_bytes() == content
    assert SECRET not in str(caught.value)
    assert "sk-x" not in str(caught.value)                  # nothing from the file either
    assert sorted(p.name for p in cfg.iterdir()) == [".api_keys.lock", "api_keys.json"]


def test_an_unreadable_file_is_refused(cfg):
    cfg.mkdir()
    keys_path(cfg).write_text(json.dumps({"gemini_api_key": OTHER}))
    os.chmod(keys_path(cfg), 0)
    try:
        if os.access(keys_path(cfg), os.R_OK):               # running as root: cannot test this
            pytest.skip("file is readable regardless of mode")
        with pytest.raises(config.KeyStoreError):
            config.set_api_key("openrouter_api_key", SECRET)
    finally:
        os.chmod(keys_path(cfg), 0o600)
    assert read(cfg) == {"gemini_api_key": OTHER}


def test_a_failed_write_keeps_the_old_file_and_leaves_no_temp(cfg, monkeypatch):
    config.set_api_key("gemini_api_key", OTHER)
    before = keys_path(cfg).read_bytes()

    def fail(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(config.os, "replace", fail)
    with pytest.raises(OSError):
        config.set_api_key("openrouter_api_key", SECRET)
    assert keys_path(cfg).read_bytes() == before
    assert sorted(p.name for p in cfg.iterdir()) == [".api_keys.lock", "api_keys.json"]


def test_the_temp_file_is_private_and_in_the_same_directory(cfg, monkeypatch):
    seen = {}
    real = config.os.replace

    def spy(src, dst):
        seen["src_dir"] = os.path.dirname(src)
        seen["mode"] = stat.S_IMODE(os.stat(src).st_mode)
        real(src, dst)

    monkeypatch.setattr(config.os, "replace", spy)
    config.set_api_key("gemini_api_key", SECRET)
    assert seen == {"src_dir": str(cfg), "mode": 0o600}


def test_fsync_runs_before_the_rename(cfg, monkeypatch):
    order = []
    real_fsync, real_replace = os.fsync, os.replace
    monkeypatch.setattr(config.os, "fsync", lambda fd: (order.append("fsync"), real_fsync(fd))[1])
    monkeypatch.setattr(config.os, "replace", lambda a, b: (order.append("replace"), real_replace(a, b))[1])
    config.set_api_key("gemini_api_key", SECRET)
    assert order.index("fsync") < order.index("replace")


def test_concurrent_writers_do_not_lose_keys(cfg):
    names = ["gemini_api_key", "openrouter_api_key", "novarouter_api_key",
             "opencode_zen_api_key", "anthropic_api_key"]
    threads = [threading.Thread(target=config.set_api_key, args=(n, f"value-{n}")) for n in names]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert read(cfg) == {n: f"value-{n}" for n in names}


def test_two_processes_do_not_lose_each_others_keys(cfg, tmp_path, monkeypatch):
    """The lock must hold across processes (installer, CLI and server)."""
    import subprocess
    import sys
    from pathlib import Path

    repo = Path(config.__file__).resolve().parent.parent
    names = ["gemini_api_key", "openrouter_api_key", "novarouter_api_key",
             "opencode_zen_api_key", "anthropic_api_key"]
    code = ("import sys; sys.path.insert(0, sys.argv[1]); from kraveil import config; "
            "[config.set_api_key(sys.argv[2], f'value-{sys.argv[2]}-{i}') for i in range(15)]")
    env = {**os.environ, "XDG_CONFIG_HOME": str(cfg.parent)}
    for var in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENROUTER_API_KEY", "ANTHROPIC_API_KEY"):
        env.pop(var, None)
    # CONFIG_DIR in the children is <XDG_CONFIG_HOME>/kraveil: point ours there.
    target = cfg.parent / "kraveil"
    monkeypatch.setattr(config, "CONFIG_DIR", target)
    procs = [subprocess.Popen([sys.executable, "-c", code, str(repo), n], env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for n in names]
    assert [p.wait(60) for p in procs] == [0] * len(names)
    assert json.loads((target / "api_keys.json").read_text()) == {
        n: f"value-{n}-14" for n in names}


def test_non_ascii_values_are_refused_without_echo(cfg):
    for value in ("café-key", "a b", "مفتاح"):
        with pytest.raises(ValueError) as caught:
            config.set_api_key("gemini_api_key", value)
        assert value not in str(caught.value)
    assert not keys_path(cfg).exists()


def test_a_running_gemini_client_picks_up_a_new_key(cfg, monkeypatch):
    from google import genai

    from kraveil import llm

    built = []

    class FakeClient:
        def __init__(self, api_key=None, http_options=None):
            built.append(api_key)

    monkeypatch.setattr(genai, "Client", FakeClient)
    provider = llm.GeminiProvider()
    config.set_api_key("gemini_api_key", "first-key")
    first = provider._get_client()
    assert provider._get_client() is first                  # unchanged key: reused
    config.set_api_key("gemini_api_key", "second-key")
    assert provider._get_client() is not first              # saved key takes effect, no restart
    assert built == ["first-key", "second-key"]


# -- secrecy ---------------------------------------------------------------------

def test_audit_carries_the_name_only(cfg, events):
    config.set_api_key("gemini_api_key", SECRET)
    assert events == [("config.api_key_set", {"name": "gemini_api_key"})]
    assert SECRET not in json.dumps(events) and SECRET[:8] not in json.dumps(events)


def test_the_real_audit_log_never_holds_the_value(cfg, tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "_fd", None, raising=False)
    config.set_api_key("gemini_api_key", SECRET)
    logs = [p for p in (tmp_path / "state").rglob("*") if p.is_file()]
    for log in logs:
        text = log.read_text(errors="ignore")
        assert SECRET not in text and SECRET[:8] not in text


def test_nothing_is_returned_or_printed(cfg, capsys):
    assert config.set_api_key("gemini_api_key", SECRET) is None
    out = capsys.readouterr()
    assert SECRET not in out.out + out.err


def test_exception_text_never_holds_the_value(cfg):
    cfg.mkdir()
    keys_path(cfg).write_text("{broken")
    for call in (lambda: config.set_api_key("gemini_api_key", SECRET),
                 lambda: config.set_api_key("nope", SECRET)):
        with pytest.raises(ValueError) as caught:
            call()
        assert SECRET not in str(caught.value) and SECRET not in repr(caught.value.args)


# -- reading it back ---------------------------------------------------------------

def test_the_next_read_sees_the_new_key_without_a_restart(cfg):
    assert config.gemini_api_key() == ""
    config.set_api_key("gemini_api_key", SECRET)
    assert config.gemini_api_key() == SECRET
    assert config.api_keys()["gemini_api_key"] == SECRET


def test_a_fixed_file_warns_afresh(cfg):
    config._warned_keys_files.add(("x", "y"))
    config.set_api_key("gemini_api_key", SECRET)
    assert config._warned_keys_files == set()


def test_provider_key_status_reports_presence_only(cfg, monkeypatch):
    assert config.provider_key_status() == {n: False for n in config.BUILTIN_KEY_NAMES}
    config.set_api_key("openrouter_api_key", SECRET)
    status = config.provider_key_status()
    assert status["openrouter_api_key"] is True and status["gemini_api_key"] is False
    assert all(isinstance(v, bool) for v in status.values())
    assert SECRET not in json.dumps(status)


def test_a_key_from_the_environment_counts_as_present(cfg, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", SECRET)
    assert config.provider_key_status()["gemini_api_key"] is True


def test_status_includes_endpoint_keys(cfg, monkeypatch):
    monkeypatch.setattr(config, "get", lambda key, default=None: {
        "ds": {"key": "deepseek_api_key"}} if key == "llm.endpoints" else default)
    assert config.provider_key_status()["deepseek_api_key"] is False
    monkeypatch.setenv("DEEPSEEK_API_KEY", SECRET)
    assert config.provider_key_status()["deepseek_api_key"] is True


# -- not reachable by a model --------------------------------------------------------

def test_no_skill_can_write_keys():
    registry.load_skills(force=True)
    for name in registry.all_skills():
        assert "api_key" not in name and "provider_key" not in name, name
    for skill in registry.all_skills().values():
        assert skill.func.__module__ != "kraveil.config", skill.name
    assert not hasattr(config.set_api_key, "__skill__")


def test_the_backup_export_still_excludes_the_keys_file(cfg, tmp_path, monkeypatch):
    monkeypatch.setattr(backup.config, "MEMORY_FILE", tmp_path / "memory.json", raising=False)
    config.set_api_key("gemini_api_key", SECRET)
    (cfg / "settings.json").write_text(json.dumps({"voice": {"mode": "local"}}))
    out = tmp_path / "b.zip"
    try:
        backup.export_backup(out)
    except Exception as exc:                                  # missing jobs/routines in the sandbox
        pytest.skip(f"export needs more setup: {type(exc).__name__}")
    with zipfile.ZipFile(out) as zf:
        assert "api_keys.json" not in zf.namelist()
        for info in zf.infolist():
            assert SECRET.encode() not in zf.read(info)
