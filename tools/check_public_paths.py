"""发布前检查 Git 跟踪文件，命中时只输出相对路径和规则名。

python tools/check_public_paths.py                检查工作区的跟踪文件
python tools/check_public_paths.py --staged       检查完整暂存区快照
python tools/check_public_paths.py --ref HEAD     检查指定提交或标签的快照

退出码 0 表示未命中，1 表示命中，2 表示检查未完成。每次只检查一个快照。
文本支持 UTF-8 和带 BOM 的 UTF-16。二进制只检查文件路径。
"""

from __future__ import annotations

import argparse
from collections.abc import Iterator
import json
import os
from pathlib import Path
import re
import subprocess
import sys


_ESCAPE = re.compile(r"\\(?:u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|x[0-9a-fA-F]{2})")
_USER = re.compile(r"(?<![a-z0-9_])[a-z]:/users/(?![<%$*{])[^/\s\"'\x60]+", re.I)
_PROJECT = re.compile(
    r"(?<![a-z0-9_])[a-z]:/(?!users/)(?:[^/\r\n\"'\x60<>|]+/){0,30}"
    r"(?:[\w.-]*agent[-_]harness\b|[^/\s\"'\x60]*[\u3400-\u9fff][^/\s\"'\x60]*/)", re.I,
)
_TRANSCRIPT = re.compile(
    r"\.(?:gemini/antigravity/brain|codex/(?:archived_)?sessions|claude/projects)/"
    r"|/\.system_generated/logs/transcript(?:_full)?\.jsonl\b", re.I,
)


def _unescape(match: re.Match[str]) -> str:
    value = int(match[0][2:], 16)
    return chr(value) if value <= 0x10FFFF else match[0]


def check_path(name: str, data: bytes) -> list[str]:
    hits = []
    if re.search(r"(?:^|/)Saved/Logs/", name, re.I):
        hits.append("ue-saved-log")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = data.decode("utf-16", errors="replace")
    elif b"\0" in data[:8192]:
        return hits
    else:
        text = data.decode("utf-8", errors="replace")
    text = re.sub(r"[\\/]+", "/", _ESCAPE.sub(_unescape, text))
    if "tests" in name.split("/"):
        # Keep the synthetic traversal and agent-output fixtures under tests usable.
        text = re.sub(r"(?i)\b[a-z]:/users/alice/\.\./", "../", text)
        text = re.sub(r"[.]gemini/antigravity/brain/abc/\.system_generated/steps/", "", text)
    if _USER.search(text):
        hits.append("windows-user-dir")
    if _PROJECT.search(text):
        hits.append("local-project")
    if _TRANSCRIPT.search(text):
        hits.append("agent-transcript")
    return hits


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.check_output(
        ["git", *args], cwd=repo, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def _tracked(repo: Path) -> Iterator[tuple[str, bytes]]:
    for raw in _git(repo, "ls-files", "-z").split(b"\0"):
        if not raw:
            continue
        name = os.fsdecode(raw)
        path = repo / name
        if path.is_symlink():
            yield name, os.fsencode(os.readlink(path))
        elif path.is_file():
            yield name, path.read_bytes()


def _snapshot(repo: Path, ref: str | None) -> Iterator[tuple[str, bytes]]:
    if ref is None:
        entries = _git(repo, "ls-files", "--stage", "-z")
    else:
        tree = _git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{tree}").strip()
        entries = _git(repo, "ls-tree", "-rz", tree.decode("ascii"))
    with subprocess.Popen(["git", "cat-file", "--batch"], cwd=repo, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        assert proc.stdin and proc.stdout
        for entry in entries.split(b"\0"):
            if not entry:
                continue
            header, raw = entry.split(b"\t", 1)
            mode, second, third = header.split()
            if ref is None and third != b"0":
                raise ValueError("Unmerged index")
            if mode == b"160000":  # Git submodule
                continue
            oid = second if ref is None else third
            proc.stdin.write(oid + b"\n")
            proc.stdin.flush()
            _, kind, size = proc.stdout.readline().split()
            data = proc.stdout.read(int(size))
            if kind != b"blob" or len(data) != int(size) or proc.stdout.read(1) != b"\n":
                raise ValueError("Incomplete object")
            yield os.fsdecode(raw), data
        proc.stdin.close()
        if proc.wait():
            raise OSError("Cannot read Git objects")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1], help="仓库根目录")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--staged", action="store_true", help="完整暂存区快照")
    mode.add_argument("--ref", help="提交、标签或树对象")
    args = parser.parse_args(argv)
    try:
        files = (_snapshot(args.repo, args.ref) if args.staged or args.ref is not None
                 else _tracked(args.repo))
        status = 0
        for name, data in files:
            for rule in check_path(name, data):
                print(json.dumps(name, ensure_ascii=False), rule, sep="\t")
                status = 1
        return status
    except (OSError, subprocess.CalledProcessError, ValueError):
        print("发布路径检查未完成，请检查 Git 引用和文件是否可读。", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
