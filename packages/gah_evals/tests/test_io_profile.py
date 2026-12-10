"""旧 LLM 盲测会话输入输出开销剖析与样例清单完整性单元测试。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import pytest

from gah_evals.hash_manifest import MANIFEST_FILENAME, verify_manifest
from gah_evals.perf.io_profile import main as io_profile_cli_main, profile_sessions

FX = Path(__file__).parents[1] / "fixtures" / "llm_e2e_sessions"


def test_totals_match_session_fields() -> None:
    """各实验组汇总的累计 IO Token 必须等于组内各场会话顶层字段之和。"""
    r = profile_sessions(FX)
    for arm, a in r["arms"].items():
        expected = sum(
            json.loads(p.read_text(encoding="utf-8"))["cumulative_io_tokens"]
            for p in FX.glob(f"*__{arm}/session.json")
        )
        assert a["cumulative_io_tokens"] == expected


def test_both_arms_present_with_six_sessions() -> None:
    """必须同时包含 baseline 与 full_harness 两组且每组恰好 6 场会话。"""
    r = profile_sessions(FX)
    assert set(r["arms"]) == {"baseline", "full_harness"}
    assert all(a["sessions"] == 6 for a in r["arms"].values())


def test_by_tool_sums_to_trace_total() -> None:
    """按工具细分的 io_tokens 之和必须严格等于全部 tool_trace 的 io_tokens 之和。"""
    r = profile_sessions(FX)
    for arm, a in r["arms"].items():
        trace_sum = sum(
            t["io_tokens"]
            for p in FX.glob(f"*__{arm}/session.json")
            for t in json.loads(p.read_text(encoding="utf-8"))["tool_trace"]
        )
        assert sum(v["io_tokens"] for v in a["by_tool"].values()) == trace_sum


def test_llm_e2e_sessions_manifest_integrity() -> None:
    """12 场旧会话样例目录必须与 MANIFEST.sha256.json 完全一致且不含截图目录。"""
    manifest_file = FX / MANIFEST_FILENAME
    assert manifest_file.is_file()
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    assert len(manifest) == 12
    assert not any("captures/" in k or k.endswith(".png") for k in manifest)
    assert not list(FX.rglob("*.png"))
    assert verify_manifest(FX, manifest) == []


def test_discovery_io_tokens_and_adapter_state_bytes() -> None:
    """发现阶段 IO Token 与 adapter_state 平均 UTF-8 字节数必须与原始会话一致。"""
    r = profile_sessions(FX)
    assert r["arms"]["baseline"]["discovery_io_tokens"] == 0
    assert r["arms"]["full_harness"]["discovery_io_tokens"] > 0

    for arm, a in r["arms"].items():
        sessions = [
            json.loads(p.read_text(encoding="utf-8"))
            for p in sorted(FX.glob(f"*__{arm}/session.json"))
        ]
        expected_discovery = sum(
            t["io_tokens"]
            for s in sessions
            for t in s["tool_trace"]
            if t.get("is_discovery") is True
        )
        assert a["discovery_io_tokens"] == expected_discovery

        expected_state_mean = sum(
            len(json.dumps(s["adapter_state"], ensure_ascii=False).encode("utf-8"))
            for s in sessions
        ) / len(sessions)
        assert a["adapter_state_bytes_mean"] == pytest.approx(expected_state_mean)


def test_by_tool_stats_and_missing_inner_tool_fallback(tmp_path: Path) -> None:
    """合成会话应准确计算调用次数、均值、p95，并兼容缺失 inner_tool 的记录。"""
    s1 = tmp_path / "T-01__full_harness"
    s1.mkdir()
    samples = list(range(1, 22))  # 1..21 共 21 次调用，均值 11.0，inclusive p95 为 20.0
    trace = [
        {"tool": "call_tool", "inner_tool": "spawn_node", "io_tokens": v, "is_discovery": False}
        for v in samples
    ]
    trace.append({"tool": "search_tools", "inner_tool": None, "io_tokens": 50, "is_discovery": True})
    payload = {
        "arm": "full_harness",
        "cumulative_io_tokens": sum(samples) + 50,
        "tool_trace": trace,
        "adapter_state": {"节点": 1},
    }
    (s1 / "session.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    result = profile_sessions(tmp_path)
    arm_data = result["arms"]["full_harness"]
    assert arm_data["sessions"] == 1
    assert arm_data["discovery_io_tokens"] == 50

    spawn_stats = arm_data["by_tool"]["call_tool:spawn_node"]
    assert spawn_stats["calls"] == 21
    assert spawn_stats["io_tokens"] == sum(samples)
    assert spawn_stats["mean"] == pytest.approx(11.0)
    assert spawn_stats["p95"] == pytest.approx(20.0)

    fallback_stats = arm_data["by_tool"]["search_tools:-"]
    assert fallback_stats["calls"] == 1
    assert fallback_stats["io_tokens"] == 50
    assert fallback_stats["mean"] == pytest.approx(50.0)
    assert fallback_stats["p95"] == pytest.approx(50.0)


def test_cli_generates_utf8_lf_markdown_without_bare_tilde(tmp_path: Path) -> None:
    """命令行入口与模块执行均应无警告生成 UTF-8 LF 剖析报告且无裸半角波浪号。"""
    r = profile_sessions(FX)
    expected_arm_keys = {
        "sessions",
        "cumulative_io_tokens",
        "discovery_io_tokens",
        "by_tool",
        "adapter_state_bytes_mean",
    }
    for arm_data in r["arms"].values():
        assert set(arm_data.keys()) == expected_arm_keys
        for tool_stats in arm_data["by_tool"].values():
            assert set(tool_stats.keys()) == {"calls", "io_tokens", "mean", "p95"}

    out_md = tmp_path / "perf" / "io_profile_baseline.md"
    rc = io_profile_cli_main(["--root", str(FX), "--out", str(out_md)])
    assert rc == 0
    raw = out_md.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert b"\r" not in raw
    text = raw.decode("utf-8")
    assert "~" not in text
    assert "baseline" in text
    assert "full_harness" in text

    pkg_dir = Path(__file__).parents[1]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(pkg_dir / "src")
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "gah_evals.perf.io_profile",
            "--root",
            str(FX),
            "--out",
            str(tmp_path / "subproc_report.md"),
        ],
        cwd=str(pkg_dir),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0
    assert proc.stderr == ""

