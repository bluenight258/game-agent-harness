"""F-11 结构化编译与链接诊断解析器（MSVC / LNK / MSBuild / Clang / GCC / UHT）。"""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import re
import sys
from typing import Iterable

from ue_harness.models import CompileDiagnostic

# 预编译线性正则（避免回溯，安全处理 10,000+ 行日志）
_MSVC_COMPILE_RE = re.compile(
    r"^(?P<file>.+?)\((?P<line>\d+)(?:,\s*\d+)?\)\s*:\s*(?:fatal\s+)?(?P<severity>error|warning)(?:\s*:\s*|\s+)(?P<message>(?:[A-Za-z]+\d+\s*:\s*)?.+?)\s*$",
    re.IGNORECASE,
)
_MSVC_LINK_RE = re.compile(
    r"^(?P<file>.+?)\s*:\s*(?:fatal\s+)?(?P<severity>error|warning)\s+(?P<message>(?:LNK|MSB|[A-Za-z]+)\d+\s*:\s*.+?)\s*$",
    re.IGNORECASE,
)
_CLANG_GCC_RE = re.compile(
    r"^(?P<file>(?:[A-Za-z]:)?[^:\r\n]+):(?P<line>\d+)(?::\d+)?:\s*(?:fatal\s+)?(?P<severity>error|warning)\s*:\s*(?P<message>.+?)\s*$",
    re.IGNORECASE,
)
_UHT_GENERIC_RE = re.compile(
    r"^(?P<file>(?:[A-Za-z]:)?[^:\r\n]+?)\s*:\s*(?:fatal\s+)?(?P<severity>error|warning)\s*:\s*(?P<message>.+?)\s*$",
    re.IGNORECASE,
)

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_IGNORED_PREFIXES = frozenset({"info", "note", "log"})


def _normalize_input_lines(output: str | bytes | Iterable[str]) -> list[str]:
    if isinstance(output, bytes):
        text = output.decode("utf-8", errors="replace")
        return text.splitlines()
    if isinstance(output, str):
        return output.splitlines()
    lines: list[str] = []
    for item in output:
        if isinstance(item, bytes):
            lines.append(item.decode("utf-8", errors="replace"))
        else:
            lines.append(str(item))
    return lines


def _sanitize_line(line: str) -> str:
    return _CONTROL_CHAR_RE.sub("", line).strip()


def _parse_line(line: str) -> CompileDiagnostic | None:
    if not line:
        return None
    lowered = line.lower()
    if "error" not in lowered and "warning" not in lowered:
        return None
    if lowered.startswith("info:"):
        return None

    match = _MSVC_COMPILE_RE.match(line)
    if match:
        return CompileDiagnostic(
            file=match.group("file").strip(),
            line=int(match.group("line")),
            severity="error" if match.group("severity").lower() == "error" else "warning",
            message=match.group("message").strip(),
        )

    match = _MSVC_LINK_RE.match(line)
    if match:
        file_part = match.group("file").strip()
        if file_part.lower() not in _IGNORED_PREFIXES:
            return CompileDiagnostic(
                file=file_part,
                line=0,
                severity="error" if match.group("severity").lower() == "error" else "warning",
                message=match.group("message").strip(),
            )

    match = _CLANG_GCC_RE.match(line)
    if match:
        return CompileDiagnostic(
            file=match.group("file").strip(),
            line=int(match.group("line")),
            severity="error" if match.group("severity").lower() == "error" else "warning",
            message=match.group("message").strip(),
        )

    match = _UHT_GENERIC_RE.match(line)
    if match:
        file_part = match.group("file").strip()
        if file_part.lower() not in _IGNORED_PREFIXES and not file_part.lower().startswith("info "):
            return CompileDiagnostic(
                file=file_part,
                line=0,
                severity="error" if match.group("severity").lower() == "error" else "warning",
                message=match.group("message").strip(),
            )

    return None


class CompilerDiagnosticParser:
    """将 UBT / MSVC / Clang / UHT 原始构建日志解析为 CompileDiagnostic 列表。"""

    def parse(self, output: str | bytes | Iterable[str]) -> list[CompileDiagnostic]:
        if not output:
            return []
        diagnostics: list[CompileDiagnostic] = []
        for raw_line in _normalize_input_lines(output):
            cleaned = _sanitize_line(raw_line)
            diag = _parse_line(cleaned)
            if diag is not None:
                diagnostics.append(diag)
        return diagnostics

    def parse_output(self, output: str | bytes | Iterable[str]) -> list[CompileDiagnostic]:
        return self.parse(output)


_DEFAULT_PARSER = CompilerDiagnosticParser()


def parse_compiler_diagnostics(
    output: str | bytes | Iterable[str],
) -> list[CompileDiagnostic]:
    """解析编译输出并返回结构化 CompileDiagnostic 列表。"""
    return _DEFAULT_PARSER.parse(output)


def parse_compile_output(
    output: str | bytes | Iterable[str],
) -> list[CompileDiagnostic]:
    """`parse_compiler_diagnostics` 的标准导出别名。"""
    return _DEFAULT_PARSER.parse(output)


def parse_build_output(
    output: str | bytes | Iterable[str],
) -> list[CompileDiagnostic]:
    """`parse_compiler_diagnostics` 的构建输出解析别名。"""
    return _DEFAULT_PARSER.parse(output)


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Parse UE5/MSVC/UBT build output into structured CompileDiagnostic records."
    )
    parser.add_argument(
        "--input",
        default="-",
        help="Input log file path, or '-' to read from stdin (default: '-')",
    )
    parser.add_argument(
        "--format",
        choices=("json", "text"),
        default="json",
        help="Output format (default: json)",
    )
    args = parser.parse_args(argv)

    if args.input == "-":
        raw = sys.stdin.buffer.read()
    else:
        with open(args.input, "rb") as fh:
            raw = fh.read()

    diags = parse_compiler_diagnostics(raw)
    if args.format == "json":
        print(json.dumps([asdict(d) for d in diags], ensure_ascii=False, indent=2))
    else:
        for d in diags:
            print(f"{d.file}({d.line}): {d.severity}: {d.message}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
