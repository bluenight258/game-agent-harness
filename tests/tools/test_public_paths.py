"""验证发布前路径检查、Git 快照隔离和输出脱敏。"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from tools import check_public_paths as checker


@pytest.mark.parametrize("sep", ["/", "\\", "\\\\", r"\u005c", r"\u002F"])
def test_user_paths(sep: str) -> None:
    home = sep.join(("Z:", "uSeRs", "示例", "documents"))
    for data in (home.encode(), home.encode("utf-16"), json.dumps(home).encode()):
        assert checker.check_path("report.txt", data) == ["windows-user-dir"]


def test_unicode_project_paths() -> None:
    home = "\\".join(("Y:", "开发区", "实验集", "sample.json"))
    for text in (home, json.dumps(home), "/".join(("R:", "local code", "sample_agent_harness"))):
        assert checker.check_path("data.json", text.encode()) == ["local-project"]
    escaped = "".join(f"\\u{ord(char):04x}" for char in home)
    assert checker.check_path("data.json", escaped.encode()) == ["local-project"]


@pytest.mark.parametrize("components", [
    (".gemini", "antigravity", "brain", "sample"),
    (".codex", "sessions", "sample.jsonl"),
    (".claude", "projects", "sample.jsonl"),
    ("sample", ".system_generated", "logs", "transcript_full.jsonl"),
    ("Q:", ".system_generated", "logs", "transcript.jsonl"),
])
def test_agent_paths(components: tuple[str, ...]) -> None:
    assert checker.check_path("src.py", "\\\\".join(components).encode()) == ["agent-transcript"]


def test_log_names_checked_even_for_binary_content() -> None:
    log = "/".join(("Game", "Saved", "Logs", "output.bin"))
    assert checker.check_path(log, b"\0") == ["ue-saved-log"]
    assert checker.check_path("docs/logs.txt", log.encode()) == []


def test_fixture_exceptions_remain_narrow() -> None:
    traversal = "/".join(("F:", "Users", "Alice", "..", "output.txt"))
    agent = "/".join((".gemini", "antigravity", "brain", "abc", ".system_generated", "steps", "3"))
    data = (traversal + "\n" + agent).encode()
    expected = ["windows-user-dir", "agent-transcript"]
    assert checker.check_path("pkg/tests/example.py", data) == []
    assert checker.check_path("pkg/runner.py", data) == expected
    changed = data.replace(b"Alice", b"another-name").replace(b"abc", b"other-session")
    assert checker.check_path("pkg/tests/example.py", changed) == expected


def test_portable_examples_and_check_sources_are_clean() -> None:
    portable = b"%USERPROFILE%/docs\nQ:/engine/bin\nres://assets\npackages/gah_ue/src"
    assert checker.check_path("docs/usage.md", portable) == []
    for path in (Path(checker.__file__), Path(__file__)):
        assert checker.check_path(path.name, path.read_bytes()) == []


def test_worktree_index_and_ref_are_independent(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-c", "core.autocrlf=false", *args], cwd=tmp_path).decode().strip()

    git("init", "-q")
    args = ["--repo", str(tmp_path)]
    file = tmp_path / "示例 report.txt"
    private = "\\".join(("Z:", "Users", "private-marker", "file"))
    file.write_text(private, encoding="utf-8")
    git("add", "-f", "--", file.name)
    tree = git("write-tree")
    file.write_text("clean", encoding="utf-8")
    (tmp_path / "untracked.txt").write_text(private, encoding="utf-8")
    assert checker.main(args) == 0
    assert capsys.readouterr().out == ""
    assert checker.main([*args, "--staged"]) == 1
    expected = f'"{file.name}"\twindows-user-dir\n'
    assert capsys.readouterr().out == expected
    git("add", "--", file.name)
    assert checker.main([*args, "--staged"]) == 0
    assert checker.main([*args, "--ref", tree]) == 1
    assert capsys.readouterr().out == expected
    file.write_text(private, encoding="utf-8")
    assert checker.main(args) == 1
    assert capsys.readouterr().out == expected
    assert checker.main([*args, "--ref", "missing-private-marker"]) == 2
    error = capsys.readouterr()
    assert error.out == "" and "private-marker" not in error.err
