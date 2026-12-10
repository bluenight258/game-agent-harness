"""黄金任务在 Sim 后端上的确定性返回体 Token 测量单元测试。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from gah_evals.perf.golden_io import estimate_json_tokens, measure_golden_io


def test_full_level_is_deterministic() -> None:
    """Godot 引擎在 full 档下连续两次测量结果必须完全相等且 18 题全部通过。"""
    a = measure_golden_io("godot", readback_level="full")
    b = measure_golden_io("godot", readback_level="full")
    assert a == b and a["all_passed"]
    assert a["engine"] == "godot"
    assert a["readback_level"] == "full"
    assert len(a["tasks"]) == 18
    assert a["total_response_tokens"] > 0
    assert sum(t["response_tokens"] for t in a["tasks"].values()) == a["total_response_tokens"]
    assert all(t["calls"] >= 1 and t["response_tokens"] > 0 and t["passed"] for t in a["tasks"].values())


def test_ue_full_level_runs_all_golden_tasks() -> None:
    """UE 引擎在 full 档下必须跑满 18 道黄金任务、全部通过且连续两次完全确定性相等。"""
    r = measure_golden_io("ue", readback_level="full")
    r2 = measure_golden_io("ue", readback_level="full")
    assert len(r["tasks"]) == 18 and r["total_response_tokens"] > 0 and r["all_passed"]
    assert r == r2
    assert r["engine"] == "ue"
    assert r["readback_level"] == "full"
    assert sum(t["response_tokens"] for t in r["tasks"].values()) == r["total_response_tokens"]
    assert all(t["calls"] >= 1 and t["response_tokens"] > 0 and t["passed"] for t in r["tasks"].values())


def test_estimate_json_tokens_formula() -> None:
    """JSON Token 估算公式必须严格等于 ceil(len(json.dumps(obj, sort_keys=True, ensure_ascii=False)) / 4)。"""
    assert estimate_json_tokens({"a": 1}) == 2  # len('{"a": 1}') == 8 -> ceil(8/4) == 2
    assert estimate_json_tokens({"b": 2, "a": 1}) == estimate_json_tokens({"a": 1, "b": 2})
    assert estimate_json_tokens({"中文": "测试"}) == 3  # len('{"中文": "测试"}') == 12 -> ceil(12/4) == 3
    assert estimate_json_tokens({"中文": "测试!"}) == 4  # len('{"中文": "测试!"}') == 13 -> ceil(13/4) == 4


@pytest.mark.parametrize("engine", ["godot", "ue"])
@pytest.mark.parametrize("level", ["compact", "diff"])
def test_compact_and_diff_levels_pass_and_reduce_response_tokens(
    engine: str,
    level: str,
) -> None:
    """双引擎在 compact 与 diff 档下均必须 18 题全过、确定性相等，且返回体总 Token 小于 full 档。"""
    full_res = measure_golden_io(engine, readback_level="full")  # type: ignore[arg-type]
    first_res = measure_golden_io(engine, readback_level=level)  # type: ignore[arg-type]
    second_res = measure_golden_io(engine, readback_level=level)  # type: ignore[arg-type]

    assert first_res["all_passed"] is True
    assert len(first_res["tasks"]) == 18
    assert first_res == second_res
    assert first_res["readback_level"] == level
    assert first_res["total_response_tokens"] < full_res["total_response_tokens"]


def test_invalid_engine_or_readback_level_raises_value_error() -> None:
    """非法引擎标识或非法回读档位名称必须抛出 ValueError。"""
    with pytest.raises(ValueError):
        measure_golden_io("unity", readback_level="full")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        measure_golden_io("godot", readback_level="tiny")  # type: ignore[arg-type]


def test_cli_runs_without_import_warning_or_workspace_pollution() -> None:
    """命令行模块入口必须无重复导入警告地输出确定性 JSON，且不产生临时目录残留。"""
    pkg_dir = Path(__file__).parents[1]
    repo_root = pkg_dir.parents[1]
    harness_dir = repo_root / ".harness"
    existed_before = harness_dir.exists()

    env = dict(os.environ)
    py_paths = [
        str(pkg_dir / "src"),
        str(repo_root / "packages" / "gah_core" / "src"),
        str(repo_root / "packages" / "gah_ir" / "src"),
        str(repo_root / "packages" / "gah_ue" / "src"),
        str(repo_root / "packages" / "gah_godot" / "src"),
    ]
    env["PYTHONPATH"] = os.pathsep.join(py_paths)

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "gah_evals.perf.golden_io",
            "--engine",
            "both",
            "--level",
            "full",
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
    payload = json.loads(proc.stdout)
    assert payload["godot"]["all_passed"] is True
    assert payload["ue"]["all_passed"] is True
    assert len(payload["godot"]["tasks"]) == 18
    assert len(payload["ue"]["tasks"]) == 18
    if not existed_before:
        assert not harness_dir.exists()


def test_io_profile_baseline_doc_contains_deterministic_section() -> None:
    """基线剖析文档必须包含双引擎确定性基线小节、纯 LF、无 BOM 且零裸半角波浪号。"""
    repo_root = Path(__file__).parents[3]
    doc_path = repo_root / "docs" / "perf" / "io_profile_baseline.md"
    assert doc_path.is_file()
    raw = doc_path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert b"\r" not in raw
    text = raw.decode("utf-8")
    assert "~" not in text
    assert "确定性基线" in text
    assert "`godot`" in text and "`ue`" in text
    assert "`GT-18`" in text

