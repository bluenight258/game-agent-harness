"""分包独立运行 core、ir、evals、ue、godot 的 pytest 测试并与 v0.5 基线自动比对。"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.record_baseline import SUMMARY_KEYS, parse_pytest_summary  # noqa: E402

PACKAGE_ORDER: tuple[str, ...] = ("core", "ir", "evals", "ue", "godot")
PACKAGE_REL_DIRS: dict[str, str] = {
    "core": "packages/gah_core",
    "ir": "packages/gah_ir",
    "evals": "packages/gah_evals",
    "ue": "packages/gah_ue",
    "godot": "packages/gah_godot",
}
DEFAULT_CORE_BASELINE: dict[str, int] = {"passed": 1}
OPTIONAL_BASELINE_PACKAGES: tuple[str, ...] = ("core", "ir", "evals")
REQUIRED_BASELINE_PACKAGES: tuple[str, ...] = ("ue", "godot")
DEFAULT_BASELINE_REL_PATH = "docs/baseline/baseline_v0.5.json"
PYTEST_ARGS: tuple[str, ...] = ("-q", "-p", "no:cacheprovider")


@dataclass(frozen=True)
class PackageRunResult:
    """单个包的 pytest 运行汇总与基线判定结果。"""

    package: str
    summary: dict[str, int]
    baseline_passed: int
    duration_s: float
    returncode: int
    issues: list[str]
    raw_output: str

    @property
    def ok(self) -> bool:
        """当前包是否通过全部基线与零失败校验。"""
        return len(self.issues) == 0


def compare_with_baseline(
    current: dict[str, int],
    baseline: dict[str, int],
) -> list[str]:
    """将当前 pytest 汇总计数与基线对比，返回中文问题描述列表（空列表表示合格）。"""
    issues: list[str] = []

    cur_passed = int(current.get("passed", 0))
    base_passed = int(baseline.get("passed", 0))
    if cur_passed < base_passed:
        issues.append(f"通过数少于基线：当前 {cur_passed}，基线要求至少 {base_passed}")

    cur_failed = int(current.get("failed", 0))
    if cur_failed > 0:
        issues.append(f"存在失败用例：failed={cur_failed}")

    cur_errors = int(current.get("errors", 0))
    if cur_errors > 0:
        issues.append(f"存在收集或执行错误：errors={cur_errors}")

    return issues


def load_package_baselines(baseline_path: Path) -> dict[str, dict[str, int]]:
    """读取基线 JSON 文件并返回 core、ir、evals、ue、godot 各自的基线 summary 字典。"""
    payload: dict[str, Any] = {}
    if baseline_path.is_file():
        payload = json.loads(baseline_path.read_text(encoding="utf-8"))
    elif baseline_path.exists():
        raise RuntimeError(f"基线路径不是有效文件：{baseline_path}")
    else:
        raise FileNotFoundError(f"未找到基线文件：{baseline_path}")

    baselines: dict[str, dict[str, int]] = {}
    for pkg in OPTIONAL_BASELINE_PACKAGES:
        entry = payload.get(pkg)
        if isinstance(entry, dict) and isinstance(entry.get("summary"), dict):
            baselines[pkg] = {k: int(v) for k, v in entry["summary"].items()}
        else:
            baselines[pkg] = dict(DEFAULT_CORE_BASELINE)

    for engine in REQUIRED_BASELINE_PACKAGES:
        engine_entry = payload.get(engine)
        if not isinstance(engine_entry, dict) or not isinstance(engine_entry.get("summary"), dict):
            raise ValueError(f"基线文件 {baseline_path} 缺少 {engine}.summary 字段。")
        baselines[engine] = {k: int(v) for k, v in engine_entry["summary"].items()}

    return baselines


def run_single_package(
    *,
    package: str,
    pkg_dir: Path,
    baseline: dict[str, int],
    python_exe: str,
) -> PackageRunResult:
    """在指定子包目录下独立运行 pytest 并与基线对比。"""
    empty_summary: dict[str, int] = {key: 0 for key in SUMMARY_KEYS}
    base_passed = int(baseline.get("passed", 0))

    if not pkg_dir.is_dir():
        return PackageRunResult(
            package=package,
            summary=empty_summary,
            baseline_passed=base_passed,
            duration_s=0.0,
            returncode=1,
            issues=[f"包目录不存在：{pkg_dir}"],
            raw_output="",
        )

    cmd = [python_exe, "-m", "pytest", *PYTEST_ARGS]
    t0 = time.perf_counter()
    proc = subprocess.run(
        cmd,
        cwd=str(pkg_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    elapsed = round(time.perf_counter() - t0, 2)
    combined_output = f"{proc.stdout}\n{proc.stderr}".strip()

    try:
        summary = parse_pytest_summary(combined_output)
    except ValueError:
        return PackageRunResult(
            package=package,
            summary=empty_summary,
            baseline_passed=base_passed,
            duration_s=elapsed,
            returncode=proc.returncode,
            issues=[f"无法从子进程输出解析 pytest 汇总行（exit={proc.returncode}）"],
            raw_output=combined_output,
        )

    issues = compare_with_baseline(summary, baseline)
    if proc.returncode != 0 and not issues:
        issues.append(f"pytest 子进程退出码非零（exit={proc.returncode}）")

    return PackageRunResult(
        package=package,
        summary=summary,
        baseline_passed=base_passed,
        duration_s=elapsed,
        returncode=proc.returncode,
        issues=issues,
        raw_output=combined_output,
    )


def format_summary_table(results: list[PackageRunResult]) -> str:
    """将各包测试运行与基线对比结果格式化为可读汇总表。"""
    sep_heavy = "=" * 82
    sep_light = "-" * 82
    lines: list[str] = [
        sep_heavy,
        f"{'包名':<8}{'通过':>8}{'失败':>8}{'跳过':>8}{'错误':>8}{'基线通过':>10}{'耗时(s)':>10}  {'判定状态'}",
        sep_light,
    ]

    for res in results:
        status_label = "PASS (合格)" if res.ok else "FAIL (不合格)"
        lines.append(
            f"{res.package:<10}"
            f"{res.summary.get('passed', 0):>8}"
            f"{res.summary.get('failed', 0):>8}"
            f"{res.summary.get('skipped', 0):>8}"
            f"{res.summary.get('errors', 0):>8}"
            f"{res.baseline_passed:>12}"
            f"{res.duration_s:>10.2f}  "
            f"{status_label}"
        )

    lines.append(sep_heavy)
    passed_pkgs = sum(1 for r in results if r.ok)
    lines.append(f"汇总判定：{passed_pkgs}/{len(results)} 个包合格。")

    failed_results = [r for r in results if not r.ok]
    if failed_results:
        lines.append("")
        lines.append("问题详情：")
        for res in failed_results:
            for issue in res.issues:
                lines.append(f"  - [{res.package}] {issue}")
            if res.raw_output:
                tail_lines = res.raw_output.splitlines()[-30:]
                lines.append(f"  --- [{res.package}] pytest 输出末尾 ---")
                for tail_line in tail_lines:
                    lines.append(f"    {tail_line}")

    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    """构建分包测试汇总脚本命令行解析器。"""
    parser = argparse.ArgumentParser(
        description="依次在 core、ir、evals、ue、godot 子包目录独立运行 pytest 并校验 v0.5 基线。"
    )
    parser.add_argument(
        "--only",
        choices=PACKAGE_ORDER,
        default=None,
        help="仅运行指定的单个包（可选值：core | ir | evals | ue | godot）。",
    )
    parser.add_argument(
        "--repo-root",
        default=str(REPO_ROOT),
        help="game_agent_harness 仓库根目录路径。",
    )
    parser.add_argument(
        "--baseline",
        default=None,
        help="基线 JSON 文件路径（默认：<repo-root>/docs/baseline/baseline_v0.5.json）。",
    )
    parser.add_argument(
        "--python",
        default=sys.executable,
        help="用于运行子进程 pytest 的 Python 解释器路径。",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """命令行主入口：按序执行分包测试、打印汇总表并返回退出码（0 合格，1 有问题）。"""
    args = build_parser().parse_args(argv)
    repo_root = Path(args.repo_root).resolve()
    baseline_path = (
        Path(args.baseline).resolve()
        if args.baseline is not None
        else repo_root / DEFAULT_BASELINE_REL_PATH
    )

    try:
        baselines = load_package_baselines(baseline_path)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"加载基线文件失败：{exc}", file=sys.stderr)
        return 1

    target_packages: tuple[str, ...] = (args.only,) if args.only is not None else PACKAGE_ORDER
    results: list[PackageRunResult] = []
    for pkg in target_packages:
        pkg_dir = repo_root / PACKAGE_REL_DIRS[pkg]
        result = run_single_package(
            package=pkg,
            pkg_dir=pkg_dir,
            baseline=baselines[pkg],
            python_exe=str(args.python),
        )
        results.append(result)

    print(format_summary_table(results))
    return 0 if all(r.ok for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
