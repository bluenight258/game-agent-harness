"""M5 单元测试：GoldenSuite、AblationRunner、ReportGenerator、CLI 与 PaperConsistencyChecker。"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

from ue_harness.evals import (
    AblationRunner,
    GoldenEvalSuite,
    GoldenSuite,
    PaperConsistencyChecker,
    generate_ablation_reports,
    load_golden_tasks,
    run_ablation,
    verify_paper_consistency,
)
from ue_harness.evals.__main__ import main as evals_cli_main
from ue_harness.evals.report_generator import verify_paper_consistency as reexported_verify

REPO_ROOT = Path(__file__).resolve().parents[2]
HOST_PYTHON = r".\.venv\Scripts\python.exe"


def _make_task(idx: int, task_id: str | None = None) -> dict:
    return {
        "id": task_id or f"UT-{idx:02d}",
        "title": f"Unit Task {idx}",
        "domain": "level" if idx % 2 == 0 else "blueprint",
        "toolset": "level_actors",
        "action": "set_actor_location",
        "inject_silent_noop": idx % 3 == 0,
        "expected_success": True,
    }


def _seed_paper_ws(ws: Path) -> Path:
    (ws / "src" / "ue_harness").mkdir(parents=True, exist_ok=True)
    (ws / "src" / "ue_harness" / "config.py").write_text(
        'UE_ROOT = r"C:\\UE58"\nALLOWED_LOOPBACK_HOST = "127.0.0.1"\n',
        encoding="utf-8",
    )
    (ws / "evals" / "results").mkdir(parents=True, exist_ok=True)
    (ws / "evals" / "run_reproducible_evals.py").write_text("# cli\n", encoding="utf-8")
    (ws / "evals" / "results" / "ablation_results.json").write_text(
        json.dumps(
            {
                "task_count": 18,
                "modes": {
                    "Unprotected Baseline": {"success_rate": 0.1667},
                    "Serial+Readback": {"success_rate": 0.3889},
                    "Full Harness+ToolSearch": {"success_rate": 1.0},
                },
            }
        ),
        encoding="utf-8",
    )
    (ws / "docs" / "pitfalls").mkdir(parents=True, exist_ok=True)
    (ws / "docs" / "pitfalls" / "ue5-known-gotchas.md").write_text("# Gotchas\n", encoding="utf-8")

    paper = ws / "docs" / "paper"
    paper.mkdir(parents=True, exist_ok=True)
    (paper / "methodology.md").write_text(
        "# 方法论\n\n"
        "参考 `src/ue_harness/config.py` 与 `evals/run_reproducible_evals.py`。\n"
        "UE 5.8.4 (`C:\\UE58`) 回环 `127.0.0.1` 端口 `8000`, `30010`, `30020`, `6776`, `8765`。\n"
        "消融实验（18 条任务）：Unprotected Baseline 16.7%，Serial+Readback 38.9%，Full Harness+ToolSearch 100.0%。\n"
        "详见 [Gotchas](../pitfalls/ue5-known-gotchas.md)。\n\n"
        "```powershell\n"
        ".\\.venv\\Scripts\\python.exe evals/run_reproducible_evals.py --seed 42\n"
        "```\n",
        encoding="utf-8",
    )
    (paper / "adr.md").write_text(
        "# ADR-01: 架构决策\n\n"
        "## 背景\n需要可控实验平台。\n\n"
        "## 决策\n采用分层调度。\n\n"
        "## 备选方案\n纯 C++ 插件。\n\n"
        "## 权衡与后果\n兼顾确定性复现与真实引擎验证。\n",
        encoding="utf-8",
    )
    (paper / "troubleshooting.md").write_text(
        "# 排障演进\n\n记录真实排障过程。\n",
        encoding="utf-8",
    )
    return ws


def test_golden_suite_loads_repo_tasks_and_domains() -> None:
    assert GoldenSuite is GoldenEvalSuite
    tasks = GoldenSuite().load(REPO_ROOT / "evals" / "golden_tasks.json")
    assert len(tasks) >= 16
    assert len({t.id for t in tasks}) == len(tasks)
    dumped = json.dumps([t.to_dict() for t in tasks], ensure_ascii=False).lower()
    for kw in ("level", "blueprint", "cpp", "source_control", "tool_search"):
        assert kw in dumped


def test_golden_suite_rejects_under_15_and_duplicate_ids(tmp_path: Path) -> None:
    p14 = tmp_path / "t14.json"
    p14.write_text(json.dumps({"tasks": [_make_task(i) for i in range(14)]}), encoding="utf-8")
    with pytest.raises(ValueError, match=">= 15"):
        GoldenSuite(path=p14).validate()

    p_dup = tmp_path / "tdup.json"
    p_dup.write_text(
        json.dumps([_make_task(i) for i in range(14)] + [_make_task(99, task_id="UT-00")]),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Duplicate"):
        load_golden_tasks(tasks_path=p_dup)

    p15 = tmp_path / "t15.json"
    p15.write_text(json.dumps([_make_task(i) for i in range(15)]), encoding="utf-8")
    loaded = GoldenSuite().load(tasks_path=p15)
    assert len(loaded) == 15


def test_ablation_runner_three_modes_determinism_and_superiority(tmp_path: Path) -> None:
    r1 = run_ablation(output_dir=tmp_path / "r1", workspace_root=REPO_ROOT, seed=42)
    r2 = run_ablation(output_dir=tmp_path / "r2", workspace_root=REPO_ROOT, seed=42)
    assert r1["modes"] == r2["modes"]
    assert r1["task_count"] >= 16

    base = r1["modes"]["Unprotected Baseline"]
    serial = r1["modes"]["Serial+Readback"]
    full = r1["modes"]["Full Harness+ToolSearch"]
    assert full["success_rate"] > serial["success_rate"] > base["success_rate"]
    assert full["silent_failure_catch_rate"] == pytest.approx(1.0)
    assert base["silent_failure_catch_rate"] < 1.0
    assert full["schema_tokens"] < base["schema_tokens"]


def test_ablation_runner_limit_zero_and_unknown_mode(tmp_path: Path) -> None:
    res_zero = run_ablation(output_dir=tmp_path / "zero", workspace_root=REPO_ROOT, limit=0)
    assert res_zero["task_count"] == 0
    for mode_data in res_zero["modes"].values():
        assert mode_data["success_rate"] == 0.0

    with pytest.raises(ValueError, match="Unknown ablation mode"):
        run_ablation(output_dir=tmp_path / "bad_mode", workspace_root=REPO_ROOT, mode="NonExistent")


def test_ablation_runner_persistent_failure_trips_breaker_cleanly(tmp_path: Path) -> None:
    tasks = [_make_task(i) for i in range(15)]
    tasks[0]["force_persistent_failure"] = True
    tasks[0]["expected_success"] = False
    report = AblationRunner(tasks=tasks, output_dir=tmp_path, seed=42).run()
    assert report["task_count"] == 15
    full_t0 = report["modes"]["Full Harness+ToolSearch"]["task_results"][0]
    assert full_t0["passed"] is True
    assert full_t0["outcome"] == "circuit_breaker_tripped"


def test_ablation_runner_workspace_root_fallback(tmp_path: Path) -> None:
    empty_ws = tmp_path / "empty_ws"
    empty_ws.mkdir()
    report = run_ablation(output_dir=tmp_path / "out", workspace_root=empty_ws, limit=3)
    assert report["task_count"] == 3


def test_report_generator_rejects_nan_and_writes_uniform_table(tmp_path: Path) -> None:
    bad = {"task_count": 1, "seed": 42, "modes": {"Full Harness+ToolSearch": {"success_rate": float("nan")}}}
    with pytest.raises(ValueError):
        generate_ablation_reports(bad, tmp_path / "nan_out")

    good = run_ablation(output_dir=tmp_path / "good_out", workspace_root=REPO_ROOT, limit=4)
    md_text = (tmp_path / "good_out" / "ablation_report.md").read_text(encoding="utf-8")
    assert "run_reproducible_evals.py" in md_text
    table_lines = [ln.strip() for ln in md_text.splitlines() if ln.strip().startswith("|")]
    assert len(table_lines) >= 3
    assert len({ln.count("|") for ln in table_lines}) == 1


def test_run_reproducible_evals_cli_errors_and_isolation(tmp_path: Path) -> None:
    script = REPO_ROOT / "evals" / "run_reproducible_evals.py"
    bad_out = tmp_path / "bad_out"
    proc_missing = subprocess.run(
        [HOST_PYTHON, str(script), "--tasks-file", str(tmp_path / "missing.json"), "--output-dir", str(bad_out)],
        cwd=REPO_ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30.0,
    )
    assert proc_missing.returncode != 0
    assert not (bad_out.exists() and list(bad_out.glob("*.json")))

    sub_out = tmp_path / "sub_out"
    proc_sub = subprocess.run(
        [HOST_PYTHON, str(script), "--output-dir", str(sub_out), "--mode", "full", "--limit", "5", "--seed", "42"],
        cwd=REPO_ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60.0,
    )
    assert proc_sub.returncode == 0, proc_sub.stderr
    parsed = json.loads((sub_out / "ablation_results.json").read_text(encoding="utf-8"))
    assert parsed["task_count"] == 5
    assert list(parsed["modes"].keys()) == ["Full Harness+ToolSearch"]


def test_consistency_checker_positive_and_empty_dir(tmp_path: Path) -> None:
    assert reexported_verify is verify_paper_consistency

    empty_paper = tmp_path / "empty_paper"
    empty_paper.mkdir()
    empty_res = verify_paper_consistency(root=tmp_path, paper_dir=empty_paper)
    assert empty_res.passed is False
    assert empty_res.errors

    ws = _seed_paper_ws(tmp_path / "valid_ws")
    ok_res = PaperConsistencyChecker(ws).verify()
    assert ok_res.passed is True, ok_res.errors

    real_res = verify_paper_consistency(root=REPO_ROOT)
    assert real_res.passed is True, real_res.errors


def test_consistency_checker_rejects_all_defect_classes(tmp_path: Path) -> None:
    # 1. Dead repo path
    ws1 = _seed_paper_ws(tmp_path / "ws1")
    m1 = ws1 / "docs" / "paper" / "methodology.md"
    m1.write_text(m1.read_text(encoding="utf-8") + "\n`src/ue_harness/not_real.py`\n", encoding="utf-8")
    assert verify_paper_consistency(ws1).passed is False

    # 2. Broken relative link
    ws2 = _seed_paper_ws(tmp_path / "ws2")
    m2 = ws2 / "docs" / "paper" / "methodology.md"
    m2.write_text(m2.read_text(encoding="utf-8").replace("ue5-known-gotchas.md", "missing.md"), encoding="utf-8")
    assert verify_paper_consistency(ws2).passed is False

    # 3. Placeholder marker
    ws3 = _seed_paper_ws(tmp_path / "ws3")
    (ws3 / "docs" / "paper" / "troubleshooting.md").write_text("# 排障\n\nTBD: add logs\n", encoding="utf-8")
    assert verify_paper_consistency(ws3).passed is False

    # 4. Bare python command in code fence
    ws4 = _seed_paper_ws(tmp_path / "ws4")
    m4 = ws4 / "docs" / "paper" / "methodology.md"
    m4.write_text(
        m4.read_text(encoding="utf-8").replace(
            ".\\.venv\\Scripts\\python.exe evals/run_reproducible_evals.py",
            "python evals/run_reproducible_evals.py",
        ),
        encoding="utf-8",
    )
    assert verify_paper_consistency(ws4).passed is False

    # 5. ADR missing Alternatives/Trade-offs
    ws5 = _seed_paper_ws(tmp_path / "ws5")
    (ws5 / "docs" / "paper" / "adr.md").write_text("# ADR-01\n\n## 决策\n单轨。\n", encoding="utf-8")
    assert verify_paper_consistency(ws5).passed is False

    # 6. Numeric drift vs JSON
    ws6 = _seed_paper_ws(tmp_path / "ws6")
    m6 = ws6 / "docs" / "paper" / "methodology.md"
    m6.write_text(m6.read_text(encoding="utf-8").replace("100.0%", "77.7%"), encoding="utf-8")
    assert verify_paper_consistency(ws6).passed is False

    # 7. AST nonexistent ue_harness symbol
    ws7 = _seed_paper_ws(tmp_path / "ws7")
    m7 = ws7 / "docs" / "paper" / "methodology.md"
    m7.write_text(m7.read_text(encoding="utf-8") + "\nSymbol `ue_harness.config.NO_SUCH_SYMBOL`.\n", encoding="utf-8")
    assert verify_paper_consistency(ws7).passed is False

    # 8. Unit test count drift when tests/unit exists
    ws8 = _seed_paper_ws(tmp_path / "ws8")
    (ws8 / "tests" / "unit").mkdir(parents=True, exist_ok=True)
    (ws8 / "tests" / "unit" / "test_sample.py").write_text("def test_one():\n    assert True\n", encoding="utf-8")
    m8 = ws8 / "docs" / "paper" / "methodology.md"
    m8.write_text(m8.read_text(encoding="utf-8") + "\n全量单元测试 999 条全部通过。\n", encoding="utf-8")
    assert verify_paper_consistency(ws8).passed is False


def test_evals_cli_check_paper_subcommand(capsys: pytest.CaptureFixture[str]) -> None:
    rc = evals_cli_main(["check-paper", "--root", str(REPO_ROOT), "--format", "json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["passed"] is True


def test_consistency_checker_rejects_english_and_long_chinese_unit_count_drift(tmp_path: Path) -> None:
    # 1. English drift probe ("Total unit tests: 999 passed.")
    ws_en = _seed_paper_ws(tmp_path / "ws_en")
    (ws_en / "tests" / "unit").mkdir(parents=True, exist_ok=True)
    (ws_en / "tests" / "unit" / "test_a.py").write_text(
        "def test_one():\n    assert True\n\ndef test_two():\n    assert True\n",
        encoding="utf-8",
    )
    m_en = ws_en / "docs" / "paper" / "methodology.md"
    base_md = m_en.read_text(encoding="utf-8")
    m_en.write_text(base_md + "\nTotal unit tests: 999 passed.\n", encoding="utf-8")
    res_en = verify_paper_consistency(ws_en)
    assert res_en.passed is False
    assert any("999" in err for err in res_en.errors)

    # 2. Long Chinese phrasing (>12 chars between 单元测试 and number)
    m_en.write_text(base_md + "\n本次全量单元测试在沙盒与宿主机双环境共运行了 999 项全部通过。\n", encoding="utf-8")
    res_cn_long = verify_paper_consistency(ws_en)
    assert res_cn_long.passed is False
    assert any("999" in err for err in res_cn_long.errors)

    # 3. Valid AST vs parameterized pytest count distinction
    ws_param = _seed_paper_ws(tmp_path / "ws_param")
    (ws_param / "tests" / "unit").mkdir(parents=True, exist_ok=True)
    (ws_param / "tests" / "unit" / "test_p.py").write_text(
        "import pytest\n\n"
        "def test_plain():\n    assert True\n\n"
        "@pytest.mark.parametrize('v', [1, 2, 3])\n"
        "def test_param(v):\n    assert v > 0\n",
        encoding="utf-8",
    )
    m_param = ws_param / "docs" / "paper" / "methodology.md"
    param_base = m_param.read_text(encoding="utf-8")
    m_param.write_text(
        param_base + "\n全量单元测试（AST 共 2 个 def test_* 函数，经 pytest 参数化展开后共 4 条实测用例）全部通过。\n",
        encoding="utf-8",
    )
    res_param_ok = verify_paper_consistency(ws_param)
    assert res_param_ok.passed is True, res_param_ok.errors

    # Swapping AST and pytest parameterized labels must fail
    m_param.write_text(
        param_base + "\n全量单元测试（AST 共 4 个 def test_* 函数，经 pytest 参数化展开后共 2 条实测用例）全部通过。\n",
        encoding="utf-8",
    )
    res_param_bad = verify_paper_consistency(ws_param)
    assert res_param_bad.passed is False


def test_consistency_checker_rejects_chained_bare_python_and_bare_py(tmp_path: Path) -> None:
    ws1 = _seed_paper_ws(tmp_path / "ws_chain_py")
    m1 = ws1 / "docs" / "paper" / "methodology.md"
    orig = m1.read_text(encoding="utf-8")
    m1.write_text(
        orig.replace(
            ".\\.venv\\Scripts\\python.exe evals/run_reproducible_evals.py --seed 42",
            ".\\.venv\\Scripts\\python.exe -V && python -c \"print(1)\"",
        ),
        encoding="utf-8",
    )
    res1 = verify_paper_consistency(ws1)
    assert res1.passed is False
    assert any("Bare `python`" in err for err in res1.errors)

    ws2 = _seed_paper_ws(tmp_path / "ws_chain_py_alias")
    m2 = ws2 / "docs" / "paper" / "methodology.md"
    m2.write_text(
        orig.replace(
            ".\\.venv\\Scripts\\python.exe evals/run_reproducible_evals.py --seed 42",
            ".\\.venv\\Scripts\\python.exe -V; py -3 -V",
        ),
        encoding="utf-8",
    )
    res2 = verify_paper_consistency(ws2)
    assert res2.passed is False
    assert any("Bare `python`" in err for err in res2.errors)


def test_consistency_checker_rejects_swapped_mode_pcts_and_token_line_drift_and_prefers_ablation_json(
    tmp_path: Path,
) -> None:
    # 1. Swapped mode percentages on the same summary line
    ws_swap = _seed_paper_ws(tmp_path / "ws_swap")
    m_swap = ws_swap / "docs" / "paper" / "methodology.md"
    orig = m_swap.read_text(encoding="utf-8")
    m_swap.write_text(
        orig.replace(
            "Unprotected Baseline 16.7%，Serial+Readback 38.9%，Full Harness+ToolSearch 100.0%。",
            "Unprotected Baseline 100.0%, Serial+Readback 16.7%, Full Harness+ToolSearch 38.9%.",
        ),
        encoding="utf-8",
    )
    res_swap = verify_paper_consistency(ws_swap)
    assert res_swap.passed is False
    assert any("Metric drift" in err for err in res_swap.errors)

    # 2. Same-line token reduction mention must not exempt a drifted success_rate
    ws_tok = _seed_paper_ws(tmp_path / "ws_tok")
    m_tok = ws_tok / "docs" / "paper" / "methodology.md"
    m_tok.write_text(
        orig + "\nFull Harness+ToolSearch 77.7% and token reduced 91.9%.\n",
        encoding="utf-8",
    )
    res_tok = verify_paper_consistency(ws_tok)
    assert res_tok.passed is False
    assert any("77.7%" in err for err in res_tok.errors)

    # 3. Pure token-reduction line remains valid
    ws_tok_ok = _seed_paper_ws(tmp_path / "ws_tok_ok")
    m_tok_ok = ws_tok_ok / "docs" / "paper" / "methodology.md"
    m_tok_ok.write_text(
        orig + "\nFull Harness+ToolSearch token reduced 91.9%.\n",
        encoding="utf-8",
    )
    res_tok_ok = verify_paper_consistency(ws_tok_ok)
    assert res_tok_ok.passed is True, res_tok_ok.errors

    # 4. Prefer ablation_results.json over lexicographically earlier JSON under evals/results/
    (ws_tok_ok / "evals" / "results" / "a_smoke.json").write_text(
        json.dumps({"task_count": 999, "modes": {"FakeMode": {"success_rate": 0.5}}}),
        encoding="utf-8",
    )
    res_pref = verify_paper_consistency(ws_tok_ok)
    assert res_pref.passed is True, res_pref.errors
    assert res_pref.metrics_checked["task_count"] == 18


def test_ablation_runner_rejects_duplicate_task_ids_and_handles_unexpected_silent_noop(
    tmp_path: Path,
) -> None:
    dup_tasks = [_make_task(0, task_id="DUP-1"), _make_task(1, task_id="DUP-1")]
    with pytest.raises(ValueError, match="Duplicate golden task ID detected: 'DUP-1'"):
        AblationRunner(tasks=dup_tasks, output_dir=tmp_path)

    # _eval_normal_authoring in Serial+Readback catches unexpected SilentNoOpError cleanly
    from ue_harness.adapters.sim_adapter import SimUEAdapter
    from ue_harness.evals.golden_suite import GoldenTask
    from ue_harness.scheduler.serial_dispatcher import SerialDispatcher
    from ue_harness.transactions.tx_middleware import TransactionMiddleware

    runner = AblationRunner(workspace_root=REPO_ROOT, seed=42)
    sim = SimUEAdapter(seed=42)
    sim.connect()
    actor = "/Game/Maps/Main.Main:PersistentLevel.EvalActor_Noop"
    sim.spawn_actor(actor, location=[0.0, 0.0, 0.0])
    sim.inject_silent_noop(actor, "RelativeLocation", enabled=True)
    dispatcher = SerialDispatcher(collision_policy="SERIALIZE")
    tx_mw = TransactionMiddleware(sim)
    try:
        task = GoldenTask(
            id="NORM-NOOP",
            title="Normal Task Hit Unexpected Noop",
            domain="level",
            toolset="level_actors",
            action="set_actor_location",
            arguments={"actor_path": actor, "location": [10.0, 20.0, 30.0]},
        )
        res = runner._eval_normal_authoring(
            "serial",
            task,
            sim,
            actor,
            "RelativeLocation",
            [10.0, 20.0, 30.0],
            dispatcher,
            tx_mw,
            None,
            10,
        )
        assert res["passed"] is False
        assert res["outcome"] == "unexpected_silent_noop"
    finally:
        dispatcher.close()
