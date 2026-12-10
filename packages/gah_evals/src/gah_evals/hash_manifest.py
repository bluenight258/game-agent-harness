"""实验样例目录 SHA-256 哈希清单生成与完整性校验工具。"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

__all__ = [
    "MANIFEST_FILENAME",
    "build_manifest",
    "verify_manifest",
    "write_manifest",
]

MANIFEST_FILENAME = "MANIFEST.sha256.json"
_READ_CHUNK_BYTES = 65536


def _sha256_file(path: Path) -> str:
    """按固定块大小流式计算单个文件的 SHA-256 小写十六进制摘要。"""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_READ_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def build_manifest(root: Path) -> dict[str, str]:
    """递归扫描目录下所有常规文件，返回按正斜杠相对路径排序的 SHA-256 映射。

    顶层清单文件 ``MANIFEST.sha256.json`` 自身自动跳过，不计入返回字典。
    """
    root_path = Path(root)
    if not root_path.exists():
        raise FileNotFoundError(f"样例根目录不存在：{root_path}")
    if not root_path.is_dir():
        raise NotADirectoryError(f"样例根路径不是目录：{root_path}")

    entries: list[tuple[str, Path]] = []
    for candidate in root_path.rglob("*"):
        if not candidate.is_file():
            continue
        rel_posix = candidate.relative_to(root_path).as_posix()
        if rel_posix == MANIFEST_FILENAME:
            continue
        entries.append((rel_posix, candidate))

    entries.sort(key=lambda item: item[0])
    return {rel_posix: _sha256_file(file_path) for rel_posix, file_path in entries}


def verify_manifest(root: Path, manifest: dict[str, str]) -> list[str]:
    """对比磁盘目录与期望哈希清单，返回不一致的中文说明列表（空列表表示一致）。"""
    actual = build_manifest(root)
    expected = {k: v for k, v in manifest.items() if k != MANIFEST_FILENAME}

    issues: list[str] = []
    all_paths = sorted(set(expected) | set(actual))
    for rel_path in all_paths:
        if rel_path not in actual:
            issues.append(f"缺失文件：{rel_path}")
        elif rel_path not in expected:
            issues.append(f"多出文件：{rel_path}")
        elif actual[rel_path].lower() != expected[rel_path].lower():
            issues.append(
                f"哈希不同：{rel_path}（期望 {expected[rel_path]}，实际 {actual[rel_path]}）"
            )
    return issues


def write_manifest(root: Path, out_path: Path | None = None) -> Path:
    """构建目录哈希清单并以 UTF-8 LF 规范格式写入 JSON 文件（默认顶层 MANIFEST.sha256.json）。"""
    root_path = Path(root)
    manifest = build_manifest(root_path)
    target = Path(out_path) if out_path is not None else root_path / MANIFEST_FILENAME
    payload = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    target.write_bytes(payload.encode("utf-8"))
    return target


def _build_parser() -> argparse.ArgumentParser:
    """构建命令行参数解析器。"""
    parser = argparse.ArgumentParser(
        description="生成或校验实验样例目录的 MANIFEST.sha256.json 哈希清单。"
    )
    parser.add_argument("root", type=Path, help="待扫描或校验的样例根目录。")
    parser.add_argument(
        "--verify",
        action="store_true",
        help="仅校验现有 MANIFEST.sha256.json 是否与磁盘一致，不改写文件。",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """命令行入口：生成或校验指定目录的 MANIFEST.sha256.json。"""
    args = _build_parser().parse_args(argv)
    root_path = args.root.resolve()
    manifest_file = root_path / MANIFEST_FILENAME

    if args.verify:
        if not manifest_file.is_file():
            print(f"未找到清单文件：{manifest_file}", file=sys.stderr)
            return 1
        loaded = json.loads(manifest_file.read_text(encoding="utf-8"))
        issues = verify_manifest(root_path, loaded)
        if issues:
            for item in issues:
                print(item, file=sys.stderr)
            return 1
        print(f"校验通过：{len(loaded)} 个文件哈希完全一致。")
        return 0

    written = write_manifest(root_path)
    loaded = json.loads(written.read_text(encoding="utf-8"))
    print(f"已写入 {written}（共记录 {len(loaded)} 个文件）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
