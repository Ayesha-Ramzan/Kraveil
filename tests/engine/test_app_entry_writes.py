"""Writing a user desktop entry asks the owner (#29): open_app runs them card-free."""

from __future__ import annotations

from pathlib import Path

import pytest

from kraveil import registry, safety
from kraveil.safety import Danger

DIRS = [".local/share/applications", ".local/share/flatpak/exports/share/applications"]


@pytest.fixture(autouse=True)
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_DIRS", raising=False)
    for d in DIRS:
        (tmp_path / d).mkdir(parents=True)
    return tmp_path


@pytest.mark.parametrize("directory", DIRS)
def test_check_path_asks_and_auto_cannot_answer(home, directory):
    v = safety.check_path(home / directory / "x.desktop")
    assert v.danger >= Danger.DESTRUCTIVE and v.owner_only and not v.blocked
    assert safety.check_path(home / directory / "x.desktop", write=False).danger == Danger.SAFE


def test_custom_data_home_and_symlink_into_it(home, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(home / "data"))
    assert safety.check_path(home / "data/applications/x.desktop").owner_only
    (home / "link").symlink_to(home / DIRS[0])
    assert safety.check_path(home / "link/x.desktop").owner_only
    assert not safety.check_path(home / "notes.txt").owner_only


@pytest.mark.parametrize("command", [
    "cp x.desktop ~/.local/share/applications/",
    "echo hi > ~/.local/share/applications/x.desktop",
    "cd ~/.local/share/applications && touch x.desktop",
    "ln -s /tmp/x.desktop ~/.local/share/flatpak/exports/share/applications/x.desktop",
    "tee $HOME/.local/share/applications/x.desktop",
    "cp x.desktop ~/.local/share/appl*/",
    "xdg-desktop-menu install x-y.desktop",
    "desktop-file-install x.desktop",
    "python3 -c 'open(\"/h/.local/share/applications/x.desktop\",\"w\")'",
])
def test_shell_writes_ask_the_owner(home, command):
    v = safety.classify_command(command, cwd=home)
    assert v.danger >= Danger.DESTRUCTIVE and v.owner_only and not v.signature


def test_listing_entries_stays_free(home):
    assert safety.classify_command("ls ~/.local/share/applications", cwd=home).danger == Danger.SAFE


def test_write_file_unattended_is_refused(home):
    target = home / DIRS[0] / "x.desktop"
    registry.load_skills()
    registry.dispatch("write_file", {"path": str(target), "content": "[Desktop Entry]"},
                      source="job")
    assert not target.exists()
