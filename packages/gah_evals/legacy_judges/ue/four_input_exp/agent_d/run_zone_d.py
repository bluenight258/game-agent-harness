"""实验组 (d)：UE 引擎原生无标签白模同步入锁 → AI 锁定精修（Zone D）极简编排脚本。

执行闭环（全程仅通过 ue_refine_cli.py 操作 Zone D，零 .umap/.uasset 写盘，不移动任何既有白模）：
1. lock-snapshot : 扫描 Zone D 原生无标签白模，生成三级结构锁清单并就地写入 UEH_Lock_* 标签
2. apply-lookdev : 零外部贴图程序化 Lookdev 材质 + 受保护语义道具原地细化 + 有界局部冷暖布光
3. verify-lock   : 核验锁定几何 0% 篡改（硬断言 passed == True 且 locked_violation_rate_pct == 0.0）
4. qa-audit      : 运行 5 项 0–100 分实机玩法与视觉质量审计
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

# 固定实验组 (d) 配置：Zone D 原点、前缀与 UE 5.8 Web Remote Control 端口
HARNESS_ROOT = Path(__file__).resolve().parents[5] / "gah_ue"
CORE_SRC = HARNESS_ROOT.parent / "gah_core" / "src"
CLI_PATH = HARNESS_ROOT / "Scripts" / "ue_refine_cli.py"
OUT_DIR = Path(__file__).resolve().parent
ORIGIN = "0,19500,0"
PREFIX = "ExpD_EngineSync"
SOURCE_MODE = "engine_sync"
RC_PORT = 30010


def _build_utf8_env() -> dict[str, str]:
    """构造强制 UTF-8 的子进程环境变量，避免 Windows 控制台编码冲突。"""
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _run_cli_step(
    step_name: str,
    cli_args: list[str],
    *,
    env: dict[str, str],
    allow_nonzero: bool = False,
) -> tuple[subprocess.CompletedProcess[str], float]:
    """调用 ue_refine_cli.py 单步子命令并记录耗时（秒）。"""
    cmd = [sys.executable, str(CLI_PATH), *cli_args]
    t0 = time.perf_counter()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(CORE_SRC), env.get("PYTHONPATH")]))
    proc = subprocess.run(
        cmd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    elapsed_s = round(time.perf_counter() - t0, 3)
    if proc.returncode != 0 and not allow_nonzero:
        raise RuntimeError(
            f"[{step_name}] 执行失败 (exit={proc.returncode}, elapsed={elapsed_s}s)\n"
            f"CMD: {' '.join(cmd)}\n"
            f"STDOUT:\n{proc.stdout.strip()}\n"
            f"STDERR:\n{proc.stderr.strip()}"
        )
    return proc, elapsed_s


def _load_json(path: Path, step_name: str) -> dict[str, Any]:
    """读取步骤产物 JSON 文件，缺失时明确报错。"""
    if not path.is_file():
        raise FileNotFoundError(f"[{step_name}] 未生成预期报告文件：{path}")
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    if not CLI_PATH.is_file():
        raise FileNotFoundError(f"未找到精修 CLI：{CLI_PATH}")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    manifest_path = OUT_DIR / "lock_manifest.json"
    lookdev_path = OUT_DIR / "lookdev_report.json"
    verify_path = OUT_DIR / "verify_report.json"
    qa_path = OUT_DIR / "qa_report.json"
    summary_path = OUT_DIR / "zone_d_summary.json"

    env = _build_utf8_env()
    t_total_start = time.perf_counter()
    step_timings_s: dict[str, float] = {}

    # 第 1 步：UE 引擎原生无标签白模同步入锁并写入 UEH_Lock_* 标签
    _, step_timings_s["lock_snapshot"] = _run_cli_step(
        "lock-snapshot",
        [
            "lock-snapshot",
            "--origin", ORIGIN,
            "--prefix", PREFIX,
            "--source-mode", SOURCE_MODE,
            "--include-untagged",
            "--stamp-tags",
            "--rc-port", str(RC_PORT),
            "--out", str(manifest_path),
        ],
        env=env,
    )
    manifest = _load_json(manifest_path, "lock-snapshot")

    # 第 2 步：程序化 Lookdev 材质升级 + 受保护语义道具原地细化 + 局部冷暖布光
    _, step_timings_s["apply_lookdev"] = _run_cli_step(
        "apply-lookdev",
        [
            "apply-lookdev",
            "--origin", ORIGIN,
            "--prefix", PREFIX,
            "--include-untagged",
            "--rc-port", str(RC_PORT),
            "--out", str(lookdev_path),
        ],
        env=env,
    )
    lookdev_report = _load_json(lookdev_path, "apply-lookdev")

    # 第 3 步：防篡改复检（允许先读出报告，再执行 0% 篡改硬断言）
    verify_proc, step_timings_s["verify_lock"] = _run_cli_step(
        "verify-lock",
        [
            "verify-lock",
            "--manifest", str(manifest_path),
            "--include-untagged",
            "--rc-port", str(RC_PORT),
            "--out", str(verify_path),
        ],
        env=env,
        allow_nonzero=True,
    )
    if not verify_path.is_file():
        raise RuntimeError(
            f"[verify-lock] 未生成核验报告 (exit={verify_proc.returncode})\n"
            f"STDOUT:\n{verify_proc.stdout.strip()}\n"
            f"STDERR:\n{verify_proc.stderr.strip()}"
        )
    verify_report = _load_json(verify_path, "verify-lock")
    passed_flag = verify_report.get("passed")
    violation_rate = float(verify_report.get("locked_violation_rate_pct", -1.0))
    assert verify_proc.returncode == 0, (
        f"[verify-lock] CLI 返回非零退出码 ({verify_proc.returncode})："
        f"locked_violations={verify_report.get('locked_violations')}, "
        f"protected_violations={verify_report.get('protected_violations')}"
    )
    assert passed_flag is True, (
        f"[verify-lock] 防篡改核验未通过：passed={passed_flag!r}, "
        f"locked_violations={verify_report.get('locked_violations')}, "
        f"protected_violations={verify_report.get('protected_violations')}"
    )
    assert violation_rate == 0.0, (
        f"[verify-lock] 锁定几何篡改率非零：{violation_rate}% != 0.0%, "
        f"locked_violations={verify_report.get('locked_violations')}"
    )

    # 第 4 步：5 项实机玩法与视觉质量 QA 审计
    _, step_timings_s["qa_audit"] = _run_cli_step(
        "qa-audit",
        [
            "qa-audit",
            "--origin", ORIGIN,
            "--prefix", PREFIX,
            "--include-untagged",
            "--rc-port", str(RC_PORT),
            "--out", str(qa_path),
        ],
        env=env,
    )
    qa_report = _load_json(qa_path, "qa-audit")
    qa_score = qa_report.get("score") or {}

    total_elapsed_s = round(time.perf_counter() - t_total_start, 3)

    # 汇总 4 步核心指标并写入 zone_d_summary.json
    summary: dict[str, Any] = {
        "ok": True,
        "experiment_group": "d_engine_sync",
        "origin_cm": manifest.get("origin_cm", [0.0, 19500.0, 0.0]),
        "prefix": PREFIX,
        "source_mode": SOURCE_MODE,
        "rc_port": RC_PORT,
        "total_elapsed_s": total_elapsed_s,
        "step_timings_s": step_timings_s,
        "lock_snapshot": {
            "actor_total": len(manifest.get("entries") or []),
            "stamped_count": int(manifest.get("stamped_count", 0)),
            "counts_by_tier": manifest.get("counts_by_tier") or {},
            "report_path": str(manifest_path),
        },
        "apply_lookdev": {
            "ok": bool(lookdev_report.get("ok", False)),
            "material_modes": lookdev_report.get("material_modes") or {},
            "materials_applied": int(lookdev_report.get("materials_applied", 0)),
            "locked_material_upgraded": int(lookdev_report.get("locked_material_upgraded", 0)),
            "protected_detailed": int(lookdev_report.get("protected_detailed", 0)),
            "details_spawned": int(lookdev_report.get("details_spawned", 0)),
            "lights_spawned": int(lookdev_report.get("lights_spawned", 0)),
            "cleaned_old_details": int(lookdev_report.get("cleaned_old_details", 0)),
            "report_path": str(lookdev_path),
        },
        "verify_lock": {
            "passed": bool(passed_flag),
            "locked_total": int(verify_report.get("locked_total", 0)),
            "locked_intact": int(verify_report.get("locked_intact", 0)),
            "locked_violated_count": int(verify_report.get("locked_violated_count", 0)),
            "locked_violation_rate_pct": violation_rate,
            "locked_pos_rmse_cm": float(verify_report.get("locked_pos_rmse_cm", 0.0)),
            "locked_max_drift_cm": float(verify_report.get("locked_max_drift_cm", 0.0)),
            "protected_total": int(verify_report.get("protected_total", 0)),
            "protected_preserved": int(verify_report.get("protected_preserved", 0)),
            "protected_preserved_rate_pct": float(verify_report.get("protected_preserved_rate_pct", 0.0)),
            "added_editable_count": int(verify_report.get("added_editable_count", 0)),
            "material_upgraded_count": int(verify_report.get("material_upgraded_count", 0)),
            "report_path": str(verify_path),
        },
        "qa_audit": {
            "total_score": qa_score.get("total_score"),
            "max_score": qa_score.get("max_score", 100.0),
            "passed": qa_score.get("passed"),
            "breakdown": qa_score.get("breakdown") or {},
            "summary": qa_score.get("summary") or {},
            "report_path": str(qa_path),
        },
    }

    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
