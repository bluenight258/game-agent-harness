"""状态引擎（task_store 与 progress_log）迁入 gah_core 后的模块别名与防篡改行为测试。"""

from __future__ import annotations

import ast
import os
from pathlib import Path
import subprocess
import sys

import pytest

PACKAGES_DIR = Path(__file__).resolve().parents[2]
for _engine_src in (
    PACKAGES_DIR / "gah_ue" / "src",
    PACKAGES_DIR / "gah_godot" / "src",
):
    _src_str = str(_engine_src)
    if _src_str not in sys.path:
        sys.path.insert(0, _src_str)


def test_old_paths_resolve_to_core_module_objects() -> None:
    """验证 ue_harness 与 godot_harness 旧状态子模块路径均指向同一个 gah_core 模块对象。"""
    import gah_core.state.task_store as core_ts
    import godot_harness.state.task_store as gd_ts
    import ue_harness.state.task_store as ue_ts

    assert ue_ts is core_ts and gd_ts is core_ts

    import gah_core.state.progress_log as core_pl
    import godot_harness.state.progress_log as gd_pl
    import ue_harness.state.progress_log as ue_pl

    assert ue_pl is core_pl and gd_pl is core_pl


def test_monkeypatch_through_old_path_affects_core(monkeypatch: pytest.MonkeyPatch) -> None:
    """验证通过任一旧引擎路径对状态模块执行 monkeypatch.setattr 可直接穿透至核心模块。"""
    import gah_core.state.progress_log as core_pl
    import godot_harness.state.progress_log as gd_pl
    import ue_harness.state.progress_log as ue_pl

    sentinel_ue = object()
    monkeypatch.setattr(ue_pl, "_TEST_SENTINEL", sentinel_ue, raising=False)
    assert core_pl._TEST_SENTINEL is sentinel_ue
    assert gd_pl._TEST_SENTINEL is sentinel_ue

    sentinel_gd = object()
    monkeypatch.setattr(gd_pl, "_TEST_SENTINEL_GD", sentinel_gd, raising=False)
    assert core_pl._TEST_SENTINEL_GD is sentinel_gd
    assert ue_pl._TEST_SENTINEL_GD is sentinel_gd

    import gah_core.state.task_store as core_ts
    import godot_harness.state.task_store as gd_ts
    import ue_harness.state.task_store as ue_ts

    sentinel_ts = object()
    monkeypatch.setattr(gd_ts, "_TEST_TS_SENTINEL", sentinel_ts, raising=False)
    assert core_ts._TEST_TS_SENTINEL is sentinel_ts
    assert ue_ts._TEST_TS_SENTINEL is sentinel_ts


def test_state_package_imports_and_symbol_reexports_identity() -> None:
    """验证 from <pkg>.state import task_store, progress_log 及包级重导出符号身份完全一致。"""
    from gah_core import state as core_state
    from gah_core.state import progress_log as core_pl, task_store as core_ts
    import godot_harness
    from godot_harness import state as gd_state
    from godot_harness.state import progress_log as gd_pl, task_store as gd_ts
    import ue_harness
    from ue_harness import state as ue_state
    from ue_harness.state import progress_log as ue_pl, task_store as ue_ts

    assert ue_ts is core_ts and gd_ts is core_ts
    assert ue_pl is core_pl and gd_pl is core_pl

    for sym in (
        "VALID_STATUSES",
        "VALID_PROGRESS_EVENTS",
        "TaskStore",
        "ProgressLog",
        "ProgressLogEntry",
    ):
        core_obj = getattr(core_state, sym)
        assert getattr(ue_state, sym) is core_obj
        assert getattr(gd_state, sym) is core_obj

    for root_sym in ("TaskStore", "ProgressLog", "ProgressLogEntry"):
        core_obj = getattr(core_state, root_sym)
        assert getattr(ue_harness, root_sym) is core_obj
        assert getattr(godot_harness, root_sym) is core_obj


def test_compat_layers_expose_explicit_named_imports_for_ast_scanners() -> None:
    """验证四个引擎兼容层文件显式列出原顶层公开符号（无 import *）并通过 sys.modules 绑定别名。"""
    expected_cases = (
        (
            PACKAGES_DIR / "gah_ue" / "src" / "ue_harness" / "state" / "task_store.py",
            "gah_core.state.task_store",
            {"VALID_STATUSES", "TaskStore"},
        ),
        (
            PACKAGES_DIR / "gah_godot" / "src" / "godot_harness" / "state" / "task_store.py",
            "gah_core.state.task_store",
            {"VALID_STATUSES", "TaskStore"},
        ),
        (
            PACKAGES_DIR / "gah_ue" / "src" / "ue_harness" / "state" / "progress_log.py",
            "gah_core.state.progress_log",
            {"VALID_PROGRESS_EVENTS", "ProgressLog", "ProgressLogEntry"},
        ),
        (
            PACKAGES_DIR / "gah_godot" / "src" / "godot_harness" / "state" / "progress_log.py",
            "gah_core.state.progress_log",
            {"VALID_PROGRESS_EVENTS", "ProgressLog", "ProgressLogEntry"},
        ),
    )

    for py_path, target_core_mod, expected_public_symbols in expected_cases:
        source = py_path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_path))
        imported_symbols: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    assert alias.name != "*", f"{py_path} 严禁使用 import *"
                    if node.module == target_core_mod:
                        imported_symbols.add(alias.asname or alias.name)
        assert expected_public_symbols.issubset(imported_symbols), (
            f"{py_path} 缺少静态 AST 扫描所需的显式导入符号："
            f"{expected_public_symbols - imported_symbols}"
        )
        assert "sys.modules[__name__]" in source, f"{py_path} 必须设置 sys.modules[__name__] 别名"


def test_import_order_independence_in_isolated_subprocesses() -> None:
    """验证在全新子进程中无论先导入引擎包还是先导入 gah_core.state，模块与类对象身份均一致。"""
    core_src = str(PACKAGES_DIR / "gah_core" / "src")
    for pkg_name, import_pkg in (("gah_ue", "ue_harness"), ("gah_godot", "godot_harness")):
        engine_src = str(PACKAGES_DIR / pkg_name / "src")

        # 场景 1：PYTHONPATH 仅含引擎包 src，且最先导入引擎子模块
        env_engine_only = {k: v for k, v in os.environ.items() if k.upper() != "PYTHONPATH"}
        env_engine_only["PYTHONPATH"] = engine_src
        code_engine_first = (
            f"import {import_pkg}.state.task_store as eng_ts; "
            f"import {import_pkg}.state.progress_log as eng_pl; "
            "import gah_core.state.task_store as core_ts; "
            "import gah_core.state.progress_log as core_pl; "
            f"from {import_pkg}.state import TaskStore as EngTS, ProgressLog as EngPL; "
            "from gah_core.state import TaskStore as CoreTS, ProgressLog as CorePL; "
            "assert eng_ts is core_ts; "
            "assert eng_pl is core_pl; "
            "assert EngTS is CoreTS; "
            "assert EngPL is CorePL"
        )
        proc1 = subprocess.run(
            [sys.executable, "-c", code_engine_first],
            cwd=str(PACKAGES_DIR / pkg_name),
            env=env_engine_only,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert proc1.returncode == 0, f"{pkg_name} 先导入引擎子模块失败：{proc1.stderr}"

        # 场景 2：最先导入 gah_core.state 子模块，再导入引擎包与子模块
        env_both = dict(env_engine_only)
        env_both["PYTHONPATH"] = os.pathsep.join([core_src, engine_src])
        code_core_first = (
            "import gah_core.state.progress_log as core_pl; "
            "import gah_core.state.task_store as core_ts; "
            f"from {import_pkg}.state import task_store as eng_ts, progress_log as eng_pl; "
            "assert eng_ts is core_ts; "
            "assert eng_pl is core_pl"
        )
        proc2 = subprocess.run(
            [sys.executable, "-c", code_core_first],
            cwd=str(PACKAGES_DIR / pkg_name),
            env=env_both,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert proc2.returncode == 0, f"{pkg_name} 先导入核心子模块失败：{proc2.stderr}"


def test_cross_path_state_persistence_and_lock_sharing(tmp_path: Path) -> None:
    """验证通过核心与旧引擎路径创建的 TaskStore / ProgressLog 共享目录锁并可无缝互读防篡改状态。"""
    from gah_core.models import TaskEntry, TaskTamperError
    from gah_core.state import ProgressLog as CoreProgressLog, TaskStore as CoreTaskStore
    from godot_harness.state import ProgressLog as GdProgressLog
    from ue_harness.state import TaskStore as UeTaskStore

    state_dir = tmp_path / ".harness" / "state"
    core_store = CoreTaskStore(state_dir)
    ue_store = UeTaskStore(state_dir)
    assert core_store._lock is ue_store._lock

    core_store.initialize(
        [
            TaskEntry(
                id="T-01",
                title="迁移 state 模块",
                milestone="P1",
                status="pending",
                acceptance_criteria=["模块别名一致", "全量测试通过"],
            )
        ]
    )
    ue_store.transition_status("T-01", "done", verified_evidence="pytest all green")

    core_log = CoreProgressLog(state_dir)
    gd_log = GdProgressLog(state_dir)
    assert core_log._lock is gd_log._lock

    core_log.append("sess-1", "session_start", "P1", "开始任务 7")
    gd_log.append("sess-1", "handoff", "P1", "完成任务 7 状态迁移", task_id="T-01")

    snap = core_log.build_recovery_snapshot(task_store=ue_store)
    assert snap["log_count"] == 2
    assert snap["tasks_summary"]["by_status"]["done"] == 1
    assert snap["tasks_summary"]["next_pending_id"] is None

    with pytest.raises(TaskTamperError):
        ue_store.delete_task("T-01")
