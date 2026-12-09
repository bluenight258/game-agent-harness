"""跨引擎共享数据模型（gah_core.models）与安全阈值常量（gah_core.config）单元测试。"""

from __future__ import annotations

import ast
from pathlib import Path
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

EXPECTED_SHARED_MODELS: tuple[str, ...] = (
    "RiskTier",
    "ToolCallRequest",
    "BudgetConfig",
    "TaskEntry",
    "HealthStatus",
    "AdapterResult",
    "SaveResult",
    "StructuredError",
    "GatewayResponse",
    "HarnessError",
    "SchemaValidationError",
    "RiskGateError",
    "SourceLockError",
    "DestructiveApprovalRequiredError",
    "BudgetError",
    "BudgetExceededError",
    "CircuitBreakerOpenError",
    "InvalidTimeoutError",
    "SerialSchedulerError",
    "ConcurrentCallViolationError",
    "TransactionError",
    "TransactionWriteError",
    "PersistenceError",
    "StateIntegrityError",
    "TaskStoreError",
    "TaskNotFoundError",
    "TaskValidationError",
    "TaskTamperError",
    "InvalidTaskTransitionError",
    "ProgressLogError",
    "ProgressLogCorruptedError",
)

EXPECTED_SHARED_CONSTANTS: tuple[str, ...] = (
    "ALLOWED_LOOPBACK_HOST",
    "BANNED_LOCAL_HOSTS",
    "DEFAULT_TIMEOUT_FLOOR_S",
    "HEAVY_TIMEOUT_FLOOR_S",
    "CIRCUIT_BREAKER_FAILURE_THRESHOLD",
    "BATCH_HOMOGENEOUS_THRESHOLD",
    "DESTRUCTIVE_ASSET_COUNT_THRESHOLD",
)

EXPECTED_DIFFERENT_MODELS: tuple[str, ...] = (
    "WriteVerificationResult",
    "EngineRuntimeState",
    "SilentNoOpError",
)

EXPECTED_ONLY_UE_MODELS: tuple[str, ...] = (
    "CompileDiagnostic",
    "SourceControlState",
    "CheckoutResult",
    "PiePersistenceBlockedError",
    "SourceControlLockError",
    "SourceControlCheckoutError",
    "PiePathMismatchError",
    "ModifyObjectError",
)

EXPECTED_ONLY_GODOT_MODELS: tuple[str, ...] = (
    "ScriptDiagnostic",
    "PlaytestPersistenceBlockedError",
    "NodeLockError",
    "AdapterError",
    "HeadlessRenderingUnavailableError",
)


def test_shared_classes_are_identical_objects() -> None:
    """验证全部 31 个共享模型、枚举与异常在 core、ue、godot 三处指向同一对象。"""
    import gah_core.models as core
    import godot_harness.models as gd
    import ue_harness.models as ue

    assert len(EXPECTED_SHARED_MODELS) == 31
    for name in ("RiskTier", "ToolCallRequest", "BudgetConfig"):
        assert getattr(ue, name) is getattr(core, name) is getattr(gd, name)

    for name in EXPECTED_SHARED_MODELS:
        core_obj = getattr(core, name)
        assert getattr(ue, name) is core_obj, f"UE 模型符号 {name} 未指向 gah_core.models.{name}"
        assert getattr(gd, name) is core_obj, f"Godot 模型符号 {name} 未指向 gah_core.models.{name}"


def test_engine_package_root_reexports_preserve_core_identity() -> None:
    """验证 ue_harness 与 godot_harness 顶层包导出的共享符号同样保持对象身份一致。"""
    import gah_core.models as core
    import godot_harness
    import ue_harness

    for name in EXPECTED_SHARED_MODELS:
        core_obj = getattr(core, name)
        assert getattr(ue_harness, name) is core_obj
        assert getattr(godot_harness, name) is core_obj


def test_different_and_engine_only_models_stay_in_engine_packages() -> None:
    """验证差异模型与各引擎独有模型留在引擎层，且引擎独有异常仍继承核心异常体系。"""
    import gah_core.models as core
    import godot_harness.models as gd
    import ue_harness.models as ue

    for name in EXPECTED_DIFFERENT_MODELS:
        assert not hasattr(core, name), f"差异模型 {name} 不应出现在 gah_core.models 运行时命名空间"
        assert hasattr(ue, name) and hasattr(gd, name)
        assert getattr(ue, name) is not getattr(gd, name)

    assert issubclass(ue.SilentNoOpError, core.TransactionError)
    assert issubclass(gd.SilentNoOpError, core.TransactionError)

    for name in EXPECTED_ONLY_UE_MODELS:
        assert not hasattr(core, name)
        obj = getattr(ue, name)
        if isinstance(obj, type) and issubclass(obj, Exception):
            assert issubclass(obj, core.HarnessError)

    for name in EXPECTED_ONLY_GODOT_MODELS:
        assert not hasattr(core, name)
        obj = getattr(gd, name)
        if isinstance(obj, type) and issubclass(obj, Exception):
            assert issubclass(obj, core.HarnessError)


def test_shared_constants() -> None:
    """验证 7 个跨引擎安全与护栏阈值常量值正确且在双引擎 config 中一致导出。"""
    from gah_core import config as c
    import godot_harness.config as gd_c
    import ue_harness.config as ue_c

    assert c.ALLOWED_LOOPBACK_HOST == "127.0.0.1"
    assert c.BANNED_LOCAL_HOSTS == frozenset({"localhost", "::1", "[::1]", "0.0.0.0"})
    assert "localhost" in c.BANNED_LOCAL_HOSTS
    assert c.DEFAULT_TIMEOUT_FLOOR_S == 30.0
    assert c.HEAVY_TIMEOUT_FLOOR_S == 120.0
    assert c.CIRCUIT_BREAKER_FAILURE_THRESHOLD == 3
    assert c.BATCH_HOMOGENEOUS_THRESHOLD == 5
    assert c.DESTRUCTIVE_ASSET_COUNT_THRESHOLD == 10

    assert len(EXPECTED_SHARED_CONSTANTS) == 7
    for name in EXPECTED_SHARED_CONSTANTS:
        assert getattr(ue_c, name) == getattr(c, name) == getattr(gd_c, name)

    # HarnessConfig 与本机路径常量留在各引擎包，不放入 gah_core.config
    assert not hasattr(c, "HarnessConfig")
    assert not hasattr(c, "HOST_PYTHON_EXE")
    assert hasattr(ue_c, "HarnessConfig") and hasattr(gd_c, "HarnessConfig")
    assert ue_c.HarnessConfig is not gd_c.HarnessConfig


def test_engine_modules_use_explicit_named_imports_without_wildcard() -> None:
    """验证两个引擎包的 models.py 与 config.py 均采用显式列名导入，严禁 import *。"""
    cases = (
        (
            PACKAGES_DIR / "gah_ue" / "src" / "ue_harness" / "models.py",
            "gah_core.models",
            set(EXPECTED_SHARED_MODELS),
        ),
        (
            PACKAGES_DIR / "gah_godot" / "src" / "godot_harness" / "models.py",
            "gah_core.models",
            set(EXPECTED_SHARED_MODELS),
        ),
        (
            PACKAGES_DIR / "gah_ue" / "src" / "ue_harness" / "config.py",
            "gah_core.config",
            set(EXPECTED_SHARED_CONSTANTS),
        ),
        (
            PACKAGES_DIR / "gah_godot" / "src" / "godot_harness" / "config.py",
            "gah_core.config",
            set(EXPECTED_SHARED_CONSTANTS),
        ),
    )

    for py_path, target_core_mod, expected_names in cases:
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
        imported_from_core: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    assert alias.name != "*", f"{py_path} 严禁使用通配导入 import *"
                    if node.module == target_core_mod:
                        imported_from_core.add(alias.asname or alias.name)
        assert imported_from_core == expected_names, (
            f"{py_path} 从 {target_core_mod} 显式导入的符号集合不匹配："
            f"差集={imported_from_core ^ expected_names}"
        )


def test_core_models_validation_and_error_serialization() -> None:
    """验证 BudgetConfig 边界校验与 HarnessError.to_structured_error() 行为不退化。"""
    from gah_core.models import BudgetConfig, GatewayResponse, RiskGateError, StructuredError

    cfg = BudgetConfig()
    assert (cfg.max_steps, cfg.max_tokens, cfg.max_consecutive_failures) == (30, 120000, 3)

    with pytest.raises(ValueError):
        BudgetConfig(max_steps=0)
    with pytest.raises(ValueError):
        BudgetConfig(default_timeout_s=10.0)
    with pytest.raises(ValueError):
        BudgetConfig(heavy_timeout_s=60.0)

    err = RiskGateError("blocked", details={"tool": "delete_all"})
    structured = err.to_structured_error()
    assert isinstance(structured, StructuredError)
    assert structured.code == "RISK_GATE_BLOCKED"
    assert structured.layer == "RiskGate"
    assert structured.details == {"tool": "delete_all"}

    resp = GatewayResponse(success=True, call_id="c-1")
    assert resp.verification is None


def test_isolated_subprocess_imports_engine_without_gah_core_in_pythonpath() -> None:
    """验证仅把引擎包 src 放入 PYTHONPATH 的独立 CLI 子进程仍能定位并共享 gah_core。"""
    import os
    import subprocess

    for pkg_name, import_pkg in (("gah_ue", "ue_harness"), ("gah_godot", "godot_harness")):
        engine_src = PACKAGES_DIR / pkg_name / "src"
        env = {k: v for k, v in os.environ.items() if k.upper() != "PYTHONPATH"}
        env["PYTHONPATH"] = str(engine_src)
        code = (
            f"import {import_pkg}.models as m, gah_core.models as c; "
            "assert m.ToolCallRequest is c.ToolCallRequest; "
            "assert m.RiskTier is c.RiskTier; "
            "assert m.BudgetConfig is c.BudgetConfig"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(PACKAGES_DIR / pkg_name),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert proc.returncode == 0, f"{pkg_name} 子进程导入失败：{proc.stderr}"

