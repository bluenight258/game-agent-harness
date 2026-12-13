"""样例目录 SHA-256 哈希清单构建与一致性校验单元测试。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import pytest

from gah_evals.hash_manifest import (
    MANIFEST_FILENAME,
    build_manifest,
    main as manifest_cli_main,
    verify_manifest,
    write_manifest,
)


def test_manifest_detects_change(tmp_path: Path) -> None:
    """修改已记录文件内容后，校验应返回恰好 1 条哈希不一致说明。"""
    (tmp_path / "a.txt").write_text("1", encoding="utf-8")
    m = build_manifest(tmp_path)
    assert list(m) == ["a.txt"]
    (tmp_path / "a.txt").write_text("2", encoding="utf-8")
    issues = verify_manifest(tmp_path, m)
    assert len(issues) == 1
    assert "a.txt" in issues[0]


def test_manifest_detects_missing_and_extra_files(tmp_path: Path) -> None:
    """磁盘缺失文件与多出未登记文件时，校验应分别报告中文差异说明。"""
    (tmp_path / "keep.txt").write_text("keep", encoding="utf-8")
    (tmp_path / "removed.txt").write_text("gone", encoding="utf-8")
    manifest = build_manifest(tmp_path)

    (tmp_path / "removed.txt").unlink()
    (tmp_path / "unexpected.txt").write_text("extra", encoding="utf-8")

    issues = verify_manifest(tmp_path, manifest)
    assert len(issues) == 2
    assert any("缺失" in item and "removed.txt" in item for item in issues)
    assert any("多出" in item and "unexpected.txt" in item for item in issues)


def test_manifest_posix_paths_sorted_and_skips_self(tmp_path: Path) -> None:
    """子目录路径统一使用正斜杠按字典序排列，且自动跳过顶层清单文件自身。"""
    (tmp_path / "z_dir").mkdir()
    (tmp_path / "a_dir" / "sub").mkdir(parents=True)
    (tmp_path / "z_dir" / "b.bin").write_bytes(b"beta")
    (tmp_path / "a_dir" / "sub" / "c.bin").write_bytes(b"charlie")
    (tmp_path / "a_dir" / "a.bin").write_bytes(b"alpha")
    (tmp_path / "MANIFEST.sha256.json").write_text("{}", encoding="utf-8")

    manifest = build_manifest(tmp_path)
    assert list(manifest.keys()) == [
        "a_dir/a.bin",
        "a_dir/sub/c.bin",
        "z_dir/b.bin",
    ]
    assert manifest["a_dir/a.bin"] == hashlib.sha256(b"alpha").hexdigest()
    assert verify_manifest(tmp_path, manifest) == []


def test_committed_fixtures_match_manifest() -> None:
    """已提交的 Godot 实验样例目录必须与 MANIFEST.sha256.json 完全一致。"""
    root = Path(__file__).parents[1] / "fixtures" / "godot_modality"
    manifest = json.loads((root / "MANIFEST.sha256.json").read_text(encoding="utf-8"))
    manifest.pop("MANIFEST.sha256.json", None)
    assert len(manifest) == 255
    assert not any(".godot/" in k or "/addons/" in k or k.startswith("addons/") for k in manifest)
    assert verify_manifest(root, manifest) == []


def test_published_fixtures_and_legacy_sources_use_portable_paths() -> None:
    """Detect local paths without echoing a private username in assertion output."""
    package = Path(__file__).parents[1]
    local_path = re.compile(r"(?i)(?<![\w])[a-z]:[\\/]|/(?:home|Users)/[^/]+/")
    matches = []
    for folder in ("fixtures", "legacy_judges"):
        for path in (package / folder).rglob("*"):
            if path.suffix in {".json", ".md", ".py", ".gd", ".tscn", ".godot"} and path.is_file():
                if local_path.search(path.read_text(encoding="utf-8-sig")):
                    matches.append(path.relative_to(package).as_posix())
    assert not matches


def test_write_manifest_and_cli_round_trip(tmp_path: Path) -> None:
    """write_manifest 与命令行入口应能生成 UTF-8 LF 清单并检出篡改。"""
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "sample.json").write_bytes(b'{"ok": true}\n')

    out = write_manifest(tmp_path)
    assert out == tmp_path / MANIFEST_FILENAME
    assert b"\r" not in out.read_bytes()
    assert manifest_cli_main([str(tmp_path), "--verify"]) == 0

    (tmp_path / "sub" / "sample.json").write_bytes(b'{"ok": false}\n')
    assert manifest_cli_main([str(tmp_path), "--verify"]) == 1


def test_build_manifest_rejects_missing_or_file_root(tmp_path: Path) -> None:
    """当传入路径不存在或不是目录时应抛出明确异常。"""
    with pytest.raises(FileNotFoundError):
        build_manifest(tmp_path / "nonexistent")

    regular_file = tmp_path / "only_file.txt"
    regular_file.write_text("x", encoding="utf-8")
    with pytest.raises(NotADirectoryError):
        build_manifest(regular_file)

