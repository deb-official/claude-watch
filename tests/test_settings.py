"""Tests for scripts/claude_settings.py: adding Claude Watch's hooks to Claude Code's settings, and taking them out again."""

import json
import stat

import pytest

import claude_settings as cs

HOOKS = json.loads(cs.HOOKS_FILE.read_text())
THEIRS = {"type": "command", "command": "$HOME/bin/notify.sh"}
THEIR_STATUS = {"type": "command", "command": "$HOME/bin/status.sh"}


def commands(settings, event):
    return [h["command"] for group in settings["hooks"][event] for h in group["hooks"]]


def backups(folder):
    return sorted(folder.glob("settings.json.bak-claude-watch-*"))


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setattr(cs, "INSTALL_DIR", cs.ROOT)  # this checkout stands in for ~/claude-watch
    return tmp_path / "settings.json"


def run(action, path):
    return cs.main([action, "--settings", str(path)])


def test_add_creates_the_file(settings):
    path = settings.parent / ".claude" / "settings.json"
    assert run("add", path) == 0
    after = json.loads(path.read_text())
    assert after == {"hooks": HOOKS["hooks"], "statusLine": cs.STATUS_LINE}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not backups(path.parent)  # there was nothing to keep


def test_add_keeps_everything_else(settings):
    before = {
        "model": "opus",
        "permissions": {"allow": ["Bash(ls:*)"]},
        "hooks": {"Stop": [{"hooks": [THEIRS]}], "PreCompact": [{"matcher": "auto", "hooks": [THEIRS]}]},
        "statusLine": THEIR_STATUS,
    }
    settings.write_text(json.dumps(before))
    assert run("add", settings) == 0
    after = json.loads(settings.read_text())
    assert after["model"] == "opus"
    assert after["permissions"] == before["permissions"]
    assert after["hooks"]["PreCompact"] == before["hooks"]["PreCompact"]
    assert commands(after, "Stop")[0] == THEIRS["command"]  # theirs first, then Claude Watch's
    assert commands(after, "Stop")[1:] == [h["command"] for g in HOOKS["hooks"]["Stop"] for h in g["hooks"]]
    assert after["statusLine"] == THEIR_STATUS  # a status line of their own is kept
    assert [json.loads(b.read_text()) for b in backups(settings.parent)] == [before]


def test_add_again_changes_nothing(settings):
    settings.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [THEIRS]}]}}))
    assert run("add", settings) == 0
    text = settings.read_text()
    assert run("add", settings) == 0
    assert settings.read_text() == text
    assert len(backups(settings.parent)) == 1


def test_add_replaces_hooks_of_an_older_version(settings):
    old = {
        "hooks": {
            "Stop": [{"hooks": [{"type": "command", "command": "$HOME/claude-watch/hook.sh"}, THEIRS]}],
            "Gone": [{"hooks": [{"type": "command", "command": "$HOME/claude-watch/gone.sh"}]}],
        }
    }
    settings.write_text(json.dumps(old))
    assert run("add", settings) == 0
    after = json.loads(settings.read_text())
    assert "Gone" not in after["hooks"]
    assert after["hooks"]["Stop"][0] == {"hooks": [THEIRS]}  # a shared group keeps the hooks that aren't ours
    assert after["hooks"]["Stop"][1:] == HOOKS["hooks"]["Stop"]


def test_remove_takes_back_exactly_what_add_put_in(settings):
    before = {"theme": "dark", "hooks": {"Stop": [{"hooks": [THEIRS]}]}}
    settings.write_text(json.dumps(before))
    assert run("add", settings) == 0
    assert run("remove", settings) == 0
    assert json.loads(settings.read_text()) == before
    assert len(backups(settings.parent)) == 2  # one before each change, never overwritten
    assert run("remove", settings) == 0  # nothing left to remove
    assert len(backups(settings.parent)) == 2


def test_a_linked_settings_file_stays_a_link(settings):
    real = settings.parent / "dotfiles" / "settings.json"
    real.parent.mkdir()
    real.write_text("{}")
    settings.symlink_to(real)
    assert run("add", settings) == 0
    assert settings.is_symlink()
    assert "hooks" in json.loads(real.read_text())


@pytest.mark.parametrize("text", ["{not json", "[1, 2]"])
def test_unreadable_settings_are_left_alone(settings, text, capsys):
    settings.write_text(text)
    assert run("add", settings) == 1
    assert settings.read_text() == text
    assert not backups(settings.parent)
    assert "Nothing was changed" in capsys.readouterr().err


def test_add_needs_the_folder_the_hooks_name(settings, monkeypatch, capsys):
    monkeypatch.setattr(cs, "INSTALL_DIR", settings.parent / "claude-watch")
    assert run("add", settings) == 1
    assert not settings.exists()
    assert "Move it there first" in capsys.readouterr().err
