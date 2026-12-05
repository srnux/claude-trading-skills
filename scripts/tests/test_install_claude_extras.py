"""Slash commands and agents ship in commands/ and agents/; Claude Code loads them only
from .claude/commands/ and .claude/agents/, which are git-ignored. The installer copies
them there without overwriting a copy the user changed."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import doctor
from scripts import install_claude_extras as inst


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "commands").mkdir()
    (tmp_path / "agents").mkdir()
    (tmp_path / "commands/swing.md").write_text("swing v1\n", encoding="utf-8")
    (tmp_path / "commands/regime.md").write_text("regime\n", encoding="utf-8")
    (tmp_path / "agents/swing-quant.md").write_text("quant\n", encoding="utf-8")
    (tmp_path / "agents/notes.txt").write_text("not an agent\n", encoding="utf-8")
    return tmp_path


def _states(items):
    return {f"{i['kind']}/{i['name']}": i["state"] for i in items}


def test_status_lists_missing_files(repo):
    items = inst.status(repo)
    assert _states(items) == {
        "commands/regime.md": "missing",
        "commands/swing.md": "missing",
        "agents/swing-quant.md": "missing",
    }


def test_install_copies_into_dot_claude(repo):
    result = inst.install(repo)
    assert (repo / ".claude/commands/swing.md").read_text(encoding="utf-8") == "swing v1\n"
    assert (repo / ".claude/agents/swing-quant.md").read_text(encoding="utf-8") == "quant\n"
    assert not (repo / ".claude/agents/notes.txt").exists()
    assert set(_states(result).values()) == {"installed"}
    assert set(_states(inst.status(repo)).values()) == {"up_to_date"}


def test_line_endings_do_not_count_as_a_change(repo):
    inst.install(repo)
    (repo / ".claude/commands/swing.md").write_bytes(b"swing v1\r\n")
    assert _states(inst.status(repo))["commands/swing.md"] == "up_to_date"


def test_changed_copy_is_kept_unless_forced(repo):
    inst.install(repo)
    mine = repo / ".claude/commands/swing.md"
    mine.write_text("my edits\n", encoding="utf-8")
    result = inst.install(repo)
    assert _states(result)["commands/swing.md"] == "differs"
    assert mine.read_text(encoding="utf-8") == "my edits\n"
    result = inst.install(repo, force=True)
    assert _states(result)["commands/swing.md"] == "replaced"
    assert mine.read_text(encoding="utf-8") == "swing v1\n"


def test_updated_source_is_reported_as_differs(repo):
    inst.install(repo)
    (repo / "commands/swing.md").write_text("swing v2\n", encoding="utf-8")
    assert _states(inst.status(repo))["commands/swing.md"] == "differs"


def test_check_mode_writes_nothing_and_fails_when_incomplete(repo, capsys):
    assert inst.main(["--root", str(repo), "--check"]) == 1
    assert not (repo / ".claude").exists()
    assert "missing" in capsys.readouterr().out
    assert inst.main(["--root", str(repo)]) == 0
    assert inst.main(["--root", str(repo), "--check"]) == 0


def test_install_reminds_to_restart(repo, capsys):
    inst.main(["--root", str(repo)])
    assert "restart Claude Code" in capsys.readouterr().out


def test_other_files_in_dot_claude_are_untouched(repo):
    (repo / ".claude").mkdir()
    (repo / ".claude/settings.local.json").write_text("{}", encoding="utf-8")
    (repo / ".claude/agents").mkdir()
    (repo / ".claude/agents/my-own.md").write_text("mine\n", encoding="utf-8")
    inst.install(repo, force=True)
    assert (repo / ".claude/settings.local.json").read_text(encoding="utf-8") == "{}"
    assert (repo / ".claude/agents/my-own.md").read_text(encoding="utf-8") == "mine\n"


def test_doctor_warns_when_agents_are_not_installed(repo):
    item = doctor.claude_extras_check(repo)
    assert item["status"] == "warning"
    assert "install_claude_extras.py" in item["hint"]
    inst.install(repo)
    assert doctor.claude_extras_check(repo)["status"] == "ok"


def test_repo_ships_the_swing_agents():
    root = Path(__file__).resolve().parents[2]
    names = {i["name"] for i in inst.status(root) if i["kind"] == "agents"}
    assert {"swing-quant.md", "swing-risk.md"} <= names
