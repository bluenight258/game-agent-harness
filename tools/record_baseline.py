"""只读采集 UE5 与 Godot 两个旧仓库的测试、Token 与消融实验基线并输出 JSON。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from typing import Any

REPO_PARENT = Path(__file__).resolve().parents[2]
DEFAULT_UE_REPO = str(REPO_PARENT / "ue5_agent_harness")
DEFAULT_UE_TAG = "v0.5.0"
DEFAULT_GODOT_REPO = str(REPO_PARENT / "godot_agent_harness")
DEFAULT_GODOT_TAG = "v0.5.1-modality-multirun"
DEFAULT_OUT_PATH = "docs/baseline/baseline_v0.5.json"

PYTEST_ARGS: list[str] = ["-q", "-p", "no:cacheprovider"]

SUMMARY_KEYS: tuple[str, ...] = (
    "passed",
    "failed",
    "skipped",
    "deselected",
    "xfailed",
    "xpassed",
    "errors",
)

_LABEL_TO_KEY: dict[str, str] = {
    "passed": "passed",
    "failed": "failed",
    "skipped": "skipped",
    "deselected": "deselected",
    "xfailed": "xfailed",
    "xpassed": "xpassed",
    "error": "errors",
    "errors": "errors",
}

_IGNORED_LABELS: frozenset[str] = frozenset(
    {
        "warning",
        "warnings",
        "rerun",
        "reruns",
        "subtest passed",
        "subtests passed",
        "subtest failed",
        "subtests failed",
        "subtest skipped",
        "subtests skipped",
    }
)

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_SUMMARY_LINE_RE = re.compile(
    r"^\s*(?:=+\s+)?(.+?)\s+in\s+(\d+(?:\.\d+)?)s(?:\s*\(\d+:\d{2}:\d{2}\))?(?:\s+=+)?\s*$"
)
_COUNT_SEGMENT_RE = re.compile(r"^(\d+)\s+([A-Za-z][A-Za-z _-]*)$")
_COLLECTED_ITEMS_RE = re.compile(r"\bcollected\s+(\d+)\s+items?\b", re.IGNORECASE)
_COLLECTED_QUIET_FRACTION_RE = re.compile(
    r"\b(\d+)\s*/\s*(\d+)\s+tests?\s+collected\b", re.IGNORECASE
)
_COLLECTED_QUIET_RE = re.compile(r"\b(\d+)\s+tests?\s+collected\b", re.IGNORECASE)


def _strip_ansi(text: str) -> str:
    """移除终端输出中的 ANSI 控制转义序列。"""
    return _ANSI_ESCAPE_RE.sub("", text)


def _parse_last_summary_with_duration(text: str) -> tuple[dict[str, int], float]:
    """从 pytest 输出中自底向上解析最后一条合法汇总行及其耗时秒数。"""
    cleaned = _strip_ansi(text)
    for raw_line in reversed(cleaned.splitlines()):
        line = raw_line.strip()
        if not line:
            continue
        match = _SUMMARY_LINE_RE.match(line)
        if match is None:
            continue

        counts_part, duration_str = match.group(1), match.group(2)
        result: dict[str, int] = {key: 0 for key in SUMMARY_KEYS}
        has_recognized_outcome = False
        valid_segments = True

        for segment in counts_part.split(","):
            seg_match = _COUNT_SEGMENT_RE.match(segment.strip())
            if seg_match is None:
                valid_segments = False
                break
            count = int(seg_match.group(1))
            label = " ".join(seg_match.group(2).lower().split())
            if label in _LABEL_TO_KEY:
                key = _LABEL_TO_KEY[label]
                result[key] += count
                has_recognized_outcome = True
            elif label in _IGNORED_LABELS:
                continue
            else:
                valid_segments = False
                break

        if valid_segments and has_recognized_outcome:
            return result, float(duration_str)

    raise ValueError("未在文本中找到合法的 pytest 汇总行。")


def parse_pytest_summary(text: str) -> dict[str, int]:
    """解析 pytest 最后一行汇总，返回固定七个计数键的字典；无合法汇总行时抛出 ValueError。"""
    summary, _ = _parse_last_summary_with_duration(text)
    return summary


def parse_pytest_collected(text: str) -> int:
    """从 pytest --collect-only 输出中解析收集到的测试总项数。"""
    cleaned = _strip_ansi(text)
    for raw_line in reversed(cleaned.splitlines()):
        line = raw_line.strip()
        if not line:
            continue
        frac_match = _COLLECTED_QUIET_FRACTION_RE.search(line)
        if frac_match is not None:
            return int(frac_match.group(2))
        quiet_match = _COLLECTED_QUIET_RE.search(line)
        if quiet_match is not None:
            return int(quiet_match.group(1))
        items_match = _COLLECTED_ITEMS_RE.search(line)
        if items_match is not None:
            return int(items_match.group(1))
    raise ValueError("未在 pytest --collect-only 输出中找到收集总数。")


def _readonly_python_env() -> dict[str, str]:
    """构造禁止写入字节码文件的子进程环境变量。"""
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _assert_repo_clean(repo: Path, stage: str) -> None:
    """校验只读旧仓库的 git status --short 为空，若出现任何改动立即中止。"""
    proc = subprocess.run(
        ["git", "-C", str(repo), "status", "--short"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    dirty = proc.stdout.strip()
    if dirty:
        raise RuntimeError(f"旧仓库 {repo} 在 {stage} 阶段检测到工作区非干净状态:\n{dirty}")


def _resolve_tag_commit(repo: Path, tag: str) -> str:
    """解析旧仓库指定 tag 对应的完整提交 SHA。"""
    proc = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", f"{tag}^{{commit}}"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    commit = proc.stdout.strip()
    if not commit:
        raise RuntimeError(f"无法解析仓库 {repo} 中 tag {tag!r} 的提交哈希。")
    return commit


def _collect_repo_pytest_baseline(
    *,
    repo: Path,
    tag: str,
    python_exe: str,
) -> dict[str, Any]:
    """在只读旧仓库中运行 pytest 收集与全量测试，返回基线记录字典。"""
    _assert_repo_clean(repo, "pytest 执行前")
    commit = _resolve_tag_commit(repo, tag)
    env = _readonly_python_env()

    collect_proc = subprocess.run(
        [python_exe, "-B", "-m", "pytest", "--collect-only", *PYTEST_ARGS],
        cwd=str(repo),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    collect_output = f"{collect_proc.stdout}\n{collect_proc.stderr}"
    if collect_proc.returncode != 0:
        _assert_repo_clean(repo, "pytest --collect-only 失败后")
        raise RuntimeError(
            f"仓库 {repo} 执行 pytest --collect-only 失败 (exit={collect_proc.returncode}):\n"
            f"{collect_output}"
        )
    collected = parse_pytest_collected(collect_output)

    t0 = time.perf_counter()
    run_proc = subprocess.run(
        [python_exe, "-B", "-m", "pytest", *PYTEST_ARGS],
        cwd=str(repo),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    wall_elapsed = time.perf_counter() - t0
    run_output = f"{run_proc.stdout}\n{run_proc.stderr}"

    _assert_repo_clean(repo, "pytest 执行后")

    summary, parsed_duration = _parse_last_summary_with_duration(run_output)
    if summary["errors"] == 0:
        outcome_total = (
            summary["passed"]
            + summary["failed"]
            + summary["skipped"]
            + summary["deselected"]
            + summary["xfailed"]
            + summary["xpassed"]
        )
        if outcome_total != collected:
            raise RuntimeError(
                f"仓库 {repo} 收集数 ({collected}) 与汇总计数之和 ({outcome_total}) 不一致。"
            )

    duration_s = round(parsed_duration if parsed_duration > 0 else wall_elapsed, 2)
    return {
        "repo": repo.name,
        "tag": tag,
        "commit": commit,
        "collected": collected,
        "summary": summary,
        "duration_s": duration_s,
        "pytest_args": list(PYTEST_ARGS),
    }


def _collect_repo_ablation_and_tokens(
    *,
    engine: str,
    repo: Path,
    python_exe: str,
) -> tuple[dict[str, str], int]:
    """在外部临时目录运行旧仓库可复现消融脚本，返回 (消融基线记录, 四元工具 Schema Token 数)。"""
    _assert_repo_clean(repo, "消融运行前")
    env = _readonly_python_env()

    with tempfile.TemporaryDirectory(prefix=f"gah_baseline_ablation_{engine}_") as tmp_dir:
        out_dir = Path(tmp_dir) / "results"
        cmd = [
            python_exe,
            "-B",
            "evals/run_reproducible_evals.py",
            "--seed",
            "42",
            "--output-dir",
            str(out_dir),
        ]
        proc = subprocess.run(
            cmd,
            cwd=str(repo),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        _assert_repo_clean(repo, "消融运行后")
        if proc.returncode != 0:
            raise RuntimeError(
                f"仓库 {repo} 消融脚本执行失败 (exit={proc.returncode}):\n"
                f"{proc.stdout}\n{proc.stderr}"
            )

        results_json_path = out_dir / "ablation_results.json"
        if not results_json_path.is_file():
            raise RuntimeError(f"消融脚本未生成预期结果文件: {results_json_path}")

        raw_bytes = results_json_path.read_bytes()
        results_sha256 = hashlib.sha256(raw_bytes).hexdigest()
        payload = json.loads(raw_bytes.decode("utf-8"))
        full_mode = payload.get("modes", {}).get("Full Harness+ToolSearch", {})
        if "schema_tokens" not in full_mode:
            raise RuntimeError(
                f"仓库 {repo} 的 ablation_results.json 缺少 Full Harness+ToolSearch.schema_tokens 字段。"
            )
        schema_tokens = int(full_mode["schema_tokens"])

    canonical_cmd = "python -B evals/run_reproducible_evals.py --seed 42 --output-dir <external_temp_dir>"
    return (
        {
            "command": canonical_cmd,
            "results_sha256": results_sha256,
        },
        schema_tokens,
    )


def record_all_baselines(
    *,
    ue_repo: Path,
    ue_tag: str,
    godot_repo: Path,
    godot_tag: str,
    python_exe: str,
) -> dict[str, Any]:
    """依次收集 UE 与 Godot 旧仓库的测试、四元工具 Token 与消融基线。"""
    ue_pytest = _collect_repo_pytest_baseline(
        repo=ue_repo,
        tag=ue_tag,
        python_exe=python_exe,
    )
    godot_pytest = _collect_repo_pytest_baseline(
        repo=godot_repo,
        tag=godot_tag,
        python_exe=python_exe,
    )

    ue_ablation, ue_tokens = _collect_repo_ablation_and_tokens(
        engine="ue",
        repo=ue_repo,
        python_exe=python_exe,
    )
    godot_ablation, godot_tokens = _collect_repo_ablation_and_tokens(
        engine="godot",
        repo=godot_repo,
        python_exe=python_exe,
    )

    return {
        "ue": ue_pytest,
        "godot": godot_pytest,
        "token_baseline": {
            "ue": ue_tokens,
            "godot": godot_tokens,
        },
        "ablation": {
            "ue": ue_ablation,
            "godot": godot_ablation,
        },
    }


def build_parser() -> argparse.ArgumentParser:
    """构建命令行参数解析器。"""
    parser = argparse.ArgumentParser(
        description="只读记录 UE v0.5.0 与 Godot v0.5.1-modality-multirun 的测试、Token 与消融基线。"
    )
    parser.add_argument(
        "--out",
        default=DEFAULT_OUT_PATH,
        help="基线 JSON 输出路径（默认：docs/baseline/baseline_v0.5.json）。",
    )
    parser.add_argument(
        "--ue-repo",
        default=DEFAULT_UE_REPO,
        help="只读 UE5 旧仓库根目录路径。",
    )
    parser.add_argument(
        "--ue-tag",
        default=DEFAULT_UE_TAG,
        help="UE5 旧仓库基线 tag 名称。",
    )
    parser.add_argument(
        "--godot-repo",
        default=DEFAULT_GODOT_REPO,
        help="只读 Godot 旧仓库根目录路径。",
    )
    parser.add_argument(
        "--godot-tag",
        default=DEFAULT_GODOT_TAG,
        help="Godot 旧仓库基线 tag 名称。",
    )
    parser.add_argument(
        "--python",
        default=sys.executable,
        help="用于执行子进程 pytest 与消融的 Python 解释器路径。",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """命令行主入口：采集基线并原子写入输出 JSON 文件。"""
    args = build_parser().parse_args(argv)
    out_path = Path(args.out)

    baseline = record_all_baselines(
        ue_repo=Path(args.ue_repo),
        ue_tag=str(args.ue_tag),
        godot_repo=Path(args.godot_repo),
        godot_tag=str(args.godot_tag),
        python_exe=str(args.python),
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    json_text = json.dumps(baseline, indent=2, ensure_ascii=False) + "\n"
    out_path.write_text(json_text, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
