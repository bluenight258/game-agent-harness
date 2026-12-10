"""串行调度器（serial_dispatcher）与预算熔断器（budget）迁入 gah_core 的参数化与子类兼容测试。"""

from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

PACKAGES_DIR = Path(__file__).resolve().parents[2]
for _engine_src in (
    PACKAGES_DIR / "gah_ue" / "src",
    PACKAGES_DIR / "gah_godot" / "src",
):
    _src_str = str(_engine_src)
    if _src_str not in sys.path:
        sys.path.insert(0, _src_str)


def _collect_top_level_ast_symbols(py_path: Path) -> set[str]:
    """按 PaperConsistencyChecker 同口径收集模块顶层 AST 可见符号。"""
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name):
                    names.add(tgt.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                assert alias.name != "*", f"{py_path} 严禁使用 import *"
                names.add(alias.asname or alias.name)
    return names


def test_max_concurrency_is_one_in_both_engines() -> None:
    """验证双引擎 SerialDispatcher 均为 gah_core.scheduler.serial_dispatcher.SerialDispatcher 子类且严格保持并发度为 1。"""
    from gah_core.models import ToolCallRequest
    from gah_core.scheduler import (
        DispatchResult as CorePkgDispatchResult,
        SerialDispatcher as CorePkgDispatcher,
    )
    from gah_core.scheduler.serial_dispatcher import (
        DispatchResult as CoreDispatchResult,
        SerialDispatcher as Core,
    )
    import godot_harness
    from godot_harness.scheduler import (
        DispatchResult as GDPkgDispatchResult,
        SerialDispatcher as GDPkgDispatcher,
    )
    from godot_harness.scheduler.serial_dispatcher import SerialDispatcher as GD
    import ue_harness
    from ue_harness.scheduler import (
        DispatchResult as UEPkgDispatchResult,
        SerialDispatcher as UEPkgDispatcher,
    )
    from ue_harness.scheduler.serial_dispatcher import SerialDispatcher as UE

    assert issubclass(UE, Core) and issubclass(GD, Core)
    assert UE is not GD
    assert CorePkgDispatcher is Core
    assert UEPkgDispatcher is UE and ue_harness.SerialDispatcher is UE
    assert GDPkgDispatcher is GD and godot_harness.SerialDispatcher is GD
    assert (
        CorePkgDispatchResult is CoreDispatchResult
        and UEPkgDispatchResult is CoreDispatchResult
        and GDPkgDispatchResult is CoreDispatchResult
        and ue_harness.DispatchResult is CoreDispatchResult
        and godot_harness.DispatchResult is CoreDispatchResult
    )

    for cls in (Core, UE, GD):
        with cls(collision_policy="SERIALIZE") as disp:
            assert isinstance(disp, Core)
            lock = threading.Lock()
            active = 0
            max_active = 0

            def _work(idx: int) -> int:
                nonlocal active, max_active
                with lock:
                    active += 1
                    max_active = max(max_active, active)
                time.sleep(0.015)
                with lock:
                    active -= 1
                return idx

            with ThreadPoolExecutor(max_workers=6) as pool:
                futs = [
                    pool.submit(
                        disp.dispatch,
                        ToolCallRequest(
                            call_id=f"c-{idx}",
                            tool_name=f"tool_{idx}",
                            toolset="scene",
                        ),
                        lambda v=idx: _work(v),
                    )
                    for idx in range(6)
                ]
                results = [f.result() for f in futs]

            assert len(results) == 6
            assert max_active == 1
            assert disp.max_concurrent_executions == 1
            assert disp.shielded_concurrent_count >= 1
            assert disp.executed_sequence == [1, 2, 3, 4, 5, 6]


def test_budget_defaults_unchanged() -> None:
    """验证 BudgetConfig 默认预算不变，且双引擎 BudgetGuard 均为核心 BudgetGuard 子类。"""
    from gah_core.gateway import BudgetGuard as CorePkgGuard
    from gah_core.gateway.budget import BudgetGuard as CoreGuard
    from gah_core.models import BudgetConfig
    import godot_harness
    from godot_harness.gateway import BudgetGuard as GDPkgGuard
    from godot_harness.gateway.budget import BudgetGuard as GDGuard
    import ue_harness
    from ue_harness.gateway import BudgetGuard as UEPkgGuard
    from ue_harness.gateway.budget import BudgetGuard as UEGuard

    b = BudgetConfig()
    assert (b.max_steps, b.max_tokens, b.max_consecutive_failures) == (30, 120000, 3)
    assert (b.default_timeout_s, b.heavy_timeout_s, b.max_cost_usd) == (30.0, 120.0, 5.0)

    assert issubclass(UEGuard, CoreGuard) and issubclass(GDGuard, CoreGuard)
    assert UEGuard is not GDGuard
    assert CorePkgGuard is CoreGuard
    assert UEPkgGuard is UEGuard and ue_harness.BudgetGuard is UEGuard
    assert GDPkgGuard is GDGuard and godot_harness.BudgetGuard is GDGuard


def test_serial_dispatcher_parameterized_differences_and_batch_threshold() -> None:
    """验证 SerialDispatcher 的 4 处引擎差异参数化（线程名、免批处理集合、列表键、提示与拒绝文案）及核心批处理阈值。"""
    from gah_core.config import BATCH_HOMOGENEOUS_THRESHOLD
    from gah_core.models import ConcurrentCallViolationError, ToolCallRequest
    from gah_core.scheduler.serial_dispatcher import SerialDispatcher as CoreDispatcher
    from godot_harness.scheduler.serial_dispatcher import SerialDispatcher as GDDispatcher
    from ue_harness.scheduler.serial_dispatcher import SerialDispatcher as UEDispatcher

    assert BATCH_HOMOGENEOUS_THRESHOLD == 5

    # 1. 工作线程名称与默认阈值核验
    with (
        CoreDispatcher() as core_disp,
        UEDispatcher() as ue_disp,
        GDDispatcher() as gd_disp,
        CoreDispatcher(worker_thread_name="custom-serial-worker") as custom_disp,
    ):
        assert core_disp.batch_threshold == BATCH_HOMOGENEOUS_THRESHOLD
        assert ue_disp.batch_threshold == BATCH_HOMOGENEOUS_THRESHOLD
        assert gd_disp.batch_threshold == BATCH_HOMOGENEOUS_THRESHOLD
        assert core_disp._worker.name == "ue-game-thread-dispatcher"
        assert ue_disp._worker.name == "ue-game-thread-dispatcher"
        assert gd_disp._worker.name == "godot-main-thread-dispatcher"
        assert custom_disp._worker.name == "custom-serial-worker"

    # 2. UE 批处理免提示重置、列表键（actors）与文案验证
    with UEDispatcher() as ue_disp:
        for i in range(4):
            r = ue_disp.dispatch(
                ToolCallRequest(call_id=f"u-{i}", tool_name="spawn_actor", toolset="level_actors"),
                lambda: "ok",
            )
            assert r.advisories == []
        # execute_python 免提示且重置连续同类计数
        r_exempt = ue_disp.dispatch(
            ToolCallRequest(call_id="u-py", tool_name="execute_python", toolset="python"),
            lambda: "ok",
        )
        assert r_exempt.advisories == []
        r_after = ue_disp.dispatch(
            ToolCallRequest(call_id="u-after", tool_name="spawn_actor", toolset="level_actors"),
            lambda: "ok",
        )
        assert r_after.advisories == []

        # 显式 actors 列表键达到阈值 5 时触发 UE 专属批处理建议
        r_actors = ue_disp.dispatch(
            ToolCallRequest(
                call_id="u-list",
                tool_name="move_actor",
                toolset="level_actors",
                batch_count=5,
                is_homogeneous=False,
                arguments={"actors": ["a1", "a2", "a3", "a4", "a5"]},
            ),
            lambda: "ok",
        )
        assert len(r_actors.advisories) == 1
        assert r_actors.advisories[0] == (
            "BATCH_USE_EXECUTE_PYTHON: Detected 5 homogeneous 'move_actor' operations (>= 5); "
            "consolidate into a single 'execute_python' batch script."
        )

    # 3. Godot 批处理免提示集合、列表键（nodes / cells）与文案验证
    for exempt_tool in ("execute_gdscript", "batch_spawn_nodes_3d", "batch_spawn_nodes_2d"):
        with GDDispatcher() as gd_exempt_disp:
            for i in range(4):
                r = gd_exempt_disp.dispatch(
                    ToolCallRequest(call_id=f"g-{exempt_tool}-{i}", tool_name="spawn_node_3d", toolset="scene_3d"),
                    lambda: "ok",
                )
                assert r.advisories == []
            r_ex = gd_exempt_disp.dispatch(
                ToolCallRequest(call_id=f"g-ex-{exempt_tool}", tool_name=exempt_tool, toolset="scene_3d"),
                lambda: "ok",
            )
            assert r_ex.advisories == []
            r_next = gd_exempt_disp.dispatch(
                ToolCallRequest(call_id=f"g-nx-{exempt_tool}", tool_name="spawn_node_3d", toolset="scene_3d"),
                lambda: "ok",
            )
            assert r_next.advisories == []

    with GDDispatcher() as gd_disp:
        # UE 专属键 actors 在 Godot is_homogeneous=False 时不误判为显式批量列表
        r_non_gd_key = gd_disp.dispatch(
            ToolCallRequest(
                call_id="g-actors",
                tool_name="set_node_property",
                toolset="scene_3d",
                batch_count=5,
                is_homogeneous=False,
                arguments={"actors": [1, 2, 3, 4, 5]},
            ),
            lambda: "ok",
        )
        assert r_non_gd_key.advisories == []

        # Godot 专属键 cells 达到阈值 5 时触发 BATCH_USE_GDSCRIPT_BATCH
        r_cells = gd_disp.dispatch(
            ToolCallRequest(
                call_id="g-cells",
                tool_name="set_tile_cell",
                toolset="scene_2d",
                batch_count=5,
                is_homogeneous=False,
                arguments={"cells": [1, 2, 3, 4, 5]},
            ),
            lambda: "ok",
        )
        assert len(r_cells.advisories) == 1
        assert r_cells.advisories[0] == (
            "BATCH_USE_GDSCRIPT_BATCH: Detected 5 homogeneous 'set_tile_cell' operations (>= 5); "
            "consolidate into a batch tool or single 'execute_gdscript' script."
        )

    # 4. REJECT 并发碰撞文案在双引擎保持各自原有主线程名称
    for disp_cls, expected_phrase in (
        (UEDispatcher, "Concurrent Game Thread call 'c-2' rejected while 'c-1' is active."),
        (GDDispatcher, "Concurrent Godot main-thread call 'c-2' rejected while 'c-1' is active."),
    ):
        with disp_cls(collision_policy="REJECT") as rej_disp:
            started = threading.Event()
            release = threading.Event()

            def _hold(s: threading.Event = started, r: threading.Event = release) -> str:
                s.set()
                r.wait(timeout=2.0)
                return "done"

            t = threading.Thread(
                target=lambda: rej_disp.dispatch(
                    ToolCallRequest(call_id="c-1", tool_name="op", toolset="scene"),
                    _hold,
                )
            )
            t.start()
            assert started.wait(timeout=1.0)
            with pytest.raises(ConcurrentCallViolationError) as exc_info:
                rej_disp.dispatch(
                    ToolCallRequest(call_id="c-2", tool_name="op", toolset="scene"),
                    lambda: "x",
                )
            assert str(exc_info.value) == expected_phrase
            release.set()
            t.join(timeout=2.0)


def test_budget_guard_heavy_op_tools_engine_isolation_and_circuit_breaker() -> None:
    """验证 BudgetGuard 参数化 heavy_op_tools 在 UE、Godot 与自定义核心实例之间严格隔离且熔断逻辑一致。"""
    from gah_core.gateway.budget import (
        HEAVY_OP_TOOLS as CORE_HEAVY_TOOLS,
        BudgetGuard as CoreBudgetGuard,
    )
    from gah_core.models import BudgetConfig, CircuitBreakerOpenError, ToolCallRequest
    from godot_harness.gateway.budget import (
        HEAVY_OP_TOOLS as GD_HEAVY_TOOLS,
        BudgetGuard as GDBudgetGuard,
    )
    from ue_harness.gateway.budget import (
        HEAVY_OP_TOOLS as UE_HEAVY_TOOLS,
        BudgetGuard as UEBudgetGuard,
    )

    assert CORE_HEAVY_TOOLS == UE_HEAVY_TOOLS
    assert len(UE_HEAVY_TOOLS) == 7
    assert len(GD_HEAVY_TOOLS) == 5
    assert UE_HEAVY_TOOLS.isdisjoint(GD_HEAVY_TOOLS)

    ue_guard = UEBudgetGuard()
    gd_guard = GDBudgetGuard()
    custom_guard = CoreBudgetGuard(heavy_op_tools={"custom_lightmap_bake"})
    empty_guard = CoreBudgetGuard(heavy_op_tools=())

    assert isinstance(ue_guard, CoreBudgetGuard)
    assert isinstance(gd_guard, CoreBudgetGuard)

    # UE 重型工具在 UE 抬升至 120s，在 Godot 仅按常规工具抬升至 30s
    ue_t1, ue_adv1 = ue_guard.resolve_timeout("compile_live_coding", 10.0)
    gd_t1, _ = gd_guard.resolve_timeout("compile_live_coding", 10.0)
    assert ue_t1 == 120.0 and any("120.0s" in a for a in ue_adv1)
    assert gd_t1 == 30.0

    # Godot 重型工具在 Godot 抬升至 120s，在 UE 仅按常规工具抬升至 30s
    gd_t2, gd_adv2 = gd_guard.resolve_timeout("run_godot_tests", 10.0)
    ue_t2, _ = ue_guard.resolve_timeout("run_godot_tests", 10.0)
    assert gd_t2 == 120.0 and any("120.0s" in a for a in gd_adv2)
    assert ue_t2 == 30.0

    # 自定义核心实例与空集合实例严格按传入的 heavy_op_tools 判定
    assert custom_guard.resolve_timeout("  CUSTOM_LIGHTMAP_BAKE ", 15.0)[0] == 120.0
    assert custom_guard.resolve_timeout("compile_live_coding", 15.0)[0] == 30.0
    assert empty_guard.resolve_timeout("compile_live_coding", 15.0)[0] == 30.0
    assert empty_guard.resolve_timeout("compile_live_coding", 15.0, is_heavy=True)[0] == 120.0

    # 预留槽位与 >3 次连续失败熔断验证
    cb_guard = GDBudgetGuard(BudgetConfig(max_steps=5, max_consecutive_failures=3))
    eff_timeout, _ = cb_guard.reserve_execution(
        ToolCallRequest(
            call_id="r-1",
            tool_name="bake_navigation_mesh",
            toolset="navigation",
            arguments={"timeout_s": 20.0},
        )
    )
    assert eff_timeout == 120.0
    assert cb_guard.in_flight_steps == 1
    cb_guard.release_reservation()
    assert cb_guard.in_flight_steps == 0

    for idx in range(3):
        cb_guard.record_outcome(f"f-{idx}", "spawn_node_3d", success=False, error_code="ERR")
        assert not cb_guard.circuit_open
    with pytest.raises(CircuitBreakerOpenError):
        cb_guard.record_outcome("f-3", "spawn_node_3d", success=False, error_code="ERR")
    assert cb_guard.circuit_open is True
    cb_guard.reset_circuit_breaker()
    assert cb_guard.circuit_open is False


def test_no_module_level_monkeypatch_on_serial_dispatcher_or_budget_in_engine_tests() -> None:
    """自动化静态扫描守卫：确认双引擎测试套件未对 serial_dispatcher 或 budget 做模块级 monkeypatch.setattr。"""
    target_modules = {
        "ue_harness.scheduler.serial_dispatcher",
        "godot_harness.scheduler.serial_dispatcher",
        "ue_harness.gateway.budget",
        "godot_harness.gateway.budget",
    }
    target_submodules = {
        ("ue_harness.scheduler", "serial_dispatcher"),
        ("godot_harness.scheduler", "serial_dispatcher"),
        ("ue_harness.gateway", "budget"),
        ("godot_harness.gateway", "budget"),
    }

    violations: list[str] = []
    scanned_files = 0
    for pkg in ("gah_ue", "gah_godot"):
        tests_root = PACKAGES_DIR / pkg / "tests"
        for py_file in sorted(tests_root.rglob("*.py")):
            scanned_files += 1
            source = py_file.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(py_file))

            module_aliases: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name in target_modules:
                            module_aliases.add(
                                alias.asname if alias.asname else alias.name
                            )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    for alias in node.names:
                        if (node.module, alias.name) in target_submodules:
                            module_aliases.add(alias.asname or alias.name)

            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "setattr"
                    and node.args
                ):
                    target_arg = node.args[0]
                    if isinstance(target_arg, ast.Constant) and isinstance(
                        target_arg.value, str
                    ):
                        if any(
                            target_arg.value == mod
                            or target_arg.value.startswith(f"{mod}.")
                            for mod in target_modules
                        ):
                            violations.append(
                                f"{py_file.relative_to(PACKAGES_DIR)}:{node.lineno}: {target_arg.value}"
                            )
                    else:
                        expr = ast.unparse(target_arg)
                        if (
                            expr in target_modules
                            or expr in module_aliases
                            or expr.endswith(".serial_dispatcher")
                            or expr.endswith(".budget")
                        ):
                            violations.append(
                                f"{py_file.relative_to(PACKAGES_DIR)}:{node.lineno}: {expr}"
                            )

    assert scanned_files > 0
    assert violations == [], f"检测到对子类兼容模块的模块级 monkeypatch.setattr：{violations}"


def test_compat_shims_have_no_star_imports_and_work_in_isolated_subprocesses() -> None:
    """验证 4 个引擎兼容层无 import *、完整暴露静态 AST 符号，且在单引擎 PYTHONPATH 子进程中独立可导入。"""
    expected_ast_symbols = (
        (
            PACKAGES_DIR / "gah_ue" / "src" / "ue_harness" / "scheduler" / "serial_dispatcher.py",
            {"T", "DispatchResult", "_QueuedTask", "SerialDispatcher"},
        ),
        (
            PACKAGES_DIR / "gah_godot" / "src" / "godot_harness" / "scheduler" / "serial_dispatcher.py",
            {"T", "DispatchResult", "_QueuedTask", "SerialDispatcher"},
        ),
        (
            PACKAGES_DIR / "gah_ue" / "src" / "ue_harness" / "gateway" / "budget.py",
            {"HEAVY_OP_TOOLS", "BudgetGuard"},
        ),
        (
            PACKAGES_DIR / "gah_godot" / "src" / "godot_harness" / "gateway" / "budget.py",
            {"HEAVY_OP_TOOLS", "BudgetGuard"},
        ),
    )
    for py_path, required_symbols in expected_ast_symbols:
        symbols = _collect_top_level_ast_symbols(py_path)
        assert required_symbols.issubset(symbols), (
            f"{py_path} 缺少静态 AST 符号：{required_symbols - symbols}"
        )

    for pkg_name, import_pkg, expected_thread, heavy_tool in (
        ("gah_ue", "ue_harness", "ue-game-thread-dispatcher", "compile_live_coding"),
        ("gah_godot", "godot_harness", "godot-main-thread-dispatcher", "run_godot_tests"),
    ):
        env = {k: v for k, v in os.environ.items() if k.upper() != "PYTHONPATH"}
        env["PYTHONPATH"] = str(PACKAGES_DIR / pkg_name / "src")
        probe = "\n".join(
            [
                f"from {import_pkg}.scheduler.serial_dispatcher import SerialDispatcher as EngSD, DispatchResult as EngDR",
                f"from {import_pkg}.gateway.budget import BudgetGuard as EngBG, HEAVY_OP_TOOLS as EngHeavy",
                "from gah_core.scheduler.serial_dispatcher import SerialDispatcher as CoreSD, DispatchResult as CoreDR",
                "from gah_core.gateway.budget import BudgetGuard as CoreBG",
                "assert issubclass(EngSD, CoreSD)",
                "assert issubclass(EngBG, CoreBG)",
                "assert EngDR is CoreDR",
                f"assert {heavy_tool!r} in EngHeavy",
                "g = EngBG()",
                f"assert g.resolve_timeout({heavy_tool!r}, 10.0)[0] == 120.0",
                "with EngSD() as d:",
                f"    assert d._worker.name == {expected_thread!r}",
            ]
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(PACKAGES_DIR / pkg_name),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert proc.returncode == 0, f"{pkg_name} 子进程独立导入失败：{proc.stderr}"
