"""隐藏系统工具服务（mcp_host/system_tools_server）迁入 gah_core 的参数化与双引擎兼容测试。"""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import subprocess
import sys
import urllib.error
import urllib.request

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
    """按 PaperConsistencyChecker 同口径收集模块顶层 AST 可见符号，并断言无 import *。"""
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


def _post_json_no_proxy(url: str, payload: dict[str, object]) -> tuple[int, dict[str, object]]:
    """绕过环境变量代理向 127.0.0.1 回环服务发送 POST JSON 请求。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with opener.open(req, timeout=3.0) as resp:
            return int(resp.status), json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return int(exc.code), json.loads(exc.read().decode("utf-8"))


def test_engine_ports_preserved() -> None:
    """验证双引擎兼容层与核心包各自保持预设默认系统工具端口（UE 8765 / Godot 8775）。"""
    import gah_core.mcp_host.system_tools_server as core
    import godot_harness.mcp_host.system_tools_server as gd
    import ue_harness.mcp_host.system_tools_server as ue

    assert ue.DEFAULT_SYSTEM_TOOLS_PORT == 8765
    assert gd.DEFAULT_SYSTEM_TOOLS_PORT == 8775
    assert core.DEFAULT_SYSTEM_TOOLS_PORT == 8765

    assert ue.SystemToolsServer().port == 8765
    assert gd.SystemToolsServer().port == 8775
    assert core.SystemToolsServer().port == 8765


def test_rejects_non_loopback_host() -> None:
    """验证 validate_bind_host 与各层服务构造器严格只允许绑定 127.0.0.1。"""
    from gah_core.mcp_host.system_tools_server import (
        SystemToolsServer as CoreServer,
        create_system_tools_app as core_create_app,
        validate_bind_host,
    )
    import godot_harness.mcp_host.system_tools_server as gd
    import ue_harness.mcp_host.system_tools_server as ue

    for bad in (
        "0.0.0.0",
        "localhost",
        "::1",
        "[::1]",
        "192.168.1.5",
        "127.0.0.2",
        " 127.0.0.1 ",
        "",
    ):
        with pytest.raises(ValueError):
            validate_bind_host(bad)
        for cls in (CoreServer, ue.SystemToolsServer, gd.SystemToolsServer):
            with pytest.raises(ValueError):
                cls(host=bad, port=0)
        for factory in (
            core_create_app,
            ue.create_system_tools_app,
            gd.create_system_tools_app,
        ):
            with pytest.raises(ValueError):
                factory(host=bad, port=0)

    for non_str in (None, 127, ["127.0.0.1"]):
        with pytest.raises(ValueError):
            validate_bind_host(non_str)  # type: ignore[arg-type]

    assert validate_bind_host("127.0.0.1") == "127.0.0.1"
    assert ue.validate_bind_host is validate_bind_host
    assert gd.validate_bind_host is validate_bind_host

    srv = CoreServer(host="127.0.0.1", port=0)
    srv.host = "0.0.0.0"
    with pytest.raises(ValueError):
        srv.start()


def test_inheritance_aliases_and_app_lease_parameterization() -> None:
    """验证子类继承关系、HiddenSystemToolsServer 重绑定、Flask 应用名与租约提示文案参数化。"""
    from gah_core.mcp_host import (
        HiddenSystemToolsServer as CorePkgHidden,
        SystemToolsServer as CorePkgServer,
        create_system_tools_app as core_pkg_create_app,
        validate_bind_host as core_pkg_validate,
    )
    import gah_core.mcp_host.system_tools_server as core
    import godot_harness.mcp_host as gd_pkg
    import godot_harness.mcp_host.system_tools_server as gd
    import ue_harness.mcp_host as ue_pkg
    import ue_harness.mcp_host.system_tools_server as ue

    assert issubclass(ue.SystemToolsServer, core.SystemToolsServer)
    assert issubclass(gd.SystemToolsServer, core.SystemToolsServer)
    assert ue.SystemToolsServer is not gd.SystemToolsServer

    assert core.HiddenSystemToolsServer is core.SystemToolsServer
    assert ue.HiddenSystemToolsServer is ue.SystemToolsServer
    assert gd.HiddenSystemToolsServer is gd.SystemToolsServer

    assert CorePkgServer is core.SystemToolsServer
    assert CorePkgHidden is core.SystemToolsServer
    assert core_pkg_create_app is core.create_system_tools_app
    assert core_pkg_validate is core.validate_bind_host

    assert ue_pkg.SystemToolsServer is ue.SystemToolsServer
    assert ue_pkg.HiddenSystemToolsServer is ue.SystemToolsServer
    assert ue_pkg.create_system_tools_app is ue.create_system_tools_app
    assert gd_pkg.SystemToolsServer is gd.SystemToolsServer
    assert gd_pkg.HiddenSystemToolsServer is gd.SystemToolsServer
    assert gd_pkg.create_system_tools_app is gd.create_system_tools_app

    ue_srv = ue.SystemToolsServer(port=0)
    gd_srv = gd.SystemToolsServer(port=0)
    custom_srv = core.SystemToolsServer(
        port=0,
        app_name="custom_engine.system_tools",
        lease_label="GPU lease",
    )

    assert ue_srv.app.name == "ue_harness.system_tools"
    assert ue.create_system_tools_app(port=0).name == "ue_harness.system_tools"
    assert gd_srv.app.name == "godot_harness.system_tools"
    assert gd.create_system_tools_app(port=0).name == "godot_harness.system_tools"
    assert custom_srv.app.name == "custom_engine.system_tools"

    for srv, expected_not_held, expected_held in (
        (
            ue_srv,
            "No build lease is currently held.",
            "Build lease currently held by 'agent-a'.",
        ),
        (
            gd_srv,
            "No lease is currently held.",
            "Lease currently held by 'agent-a'.",
        ),
        (
            custom_srv,
            "No GPU lease is currently held.",
            "GPU lease currently held by 'agent-a'.",
        ),
    ):
        client = srv.app.test_client()
        r_not_held = client.post(
            "/api/system-tools/",
            json={"action": "release_lease", "payload": {"owner": "agent-a"}},
        )
        assert r_not_held.status_code == 409
        body_not_held = r_not_held.get_json()
        assert body_not_held["code"] == "LEASE_NOT_HELD"
        assert body_not_held["error"] == expected_not_held

        r_acq = client.post(
            "/api/system-tools/",
            json={"action": "acquire_lease", "payload": {"owner": "agent-a"}},
        )
        assert r_acq.status_code == 200
        assert r_acq.get_json()["acquired"] is True

        r_held = client.post(
            "/api/system-tools/",
            json={"action": "acquire_lease", "payload": {"owner": "agent-b"}},
        )
        assert r_held.status_code == 409
        body_held = r_held.get_json()
        assert body_held["code"] == "LEASE_HELD_BY_OTHER"
        assert body_held["error"] == expected_held


def test_allowed_actions_and_protected_path_prefixes_isolation() -> None:
    """验证隐藏系统动作白名单参数化与双引擎受保护路径前缀隔离（含路径穿越防护）。"""
    import gah_core.mcp_host.system_tools_server as core
    from godot_harness.config import PROTECTED_HARNESS_ADDON_PREFIX
    import godot_harness.mcp_host.system_tools_server as gd
    import ue_harness.mcp_host.system_tools_server as ue

    # 1. 动作白名单缩减、空集与未知自定义动作兜底验证
    restricted_srv = core.SystemToolsServer(port=0, allowed_actions={"health"})
    restricted_client = restricted_srv.app.test_client()
    assert (
        restricted_client.post("/api/system-tools/", json={"action": "health"}).status_code
        == 200
    )
    r_disallowed = restricted_client.post(
        "/api/system-tools/",
        json={"action": "log_tail", "payload": {"lines": 5}},
    )
    assert r_disallowed.status_code == 400
    assert r_disallowed.get_json()["code"] == "UNKNOWN_SYSTEM_ACTION"

    empty_srv = core.SystemToolsServer(port=0, allowed_actions=())
    r_empty = empty_srv.app.test_client().post(
        "/api/system-tools/", json={"action": "health"}
    )
    assert r_empty.status_code == 400
    assert r_empty.get_json()["code"] == "UNKNOWN_SYSTEM_ACTION"

    unimplemented_srv = core.SystemToolsServer(port=0, allowed_actions={"custom_noop"})
    r_unimpl = unimplemented_srv.app.test_client().post(
        "/api/system-tools/", json={"action": "custom_noop"}
    )
    assert r_unimpl.status_code == 400
    assert r_unimpl.get_json()["code"] == "UNKNOWN_SYSTEM_ACTION"

    # 2. 双引擎受保护路径前缀隔离与 HTTP 拦截验证
    ue_srv = ue.SystemToolsServer(port=0)
    gd_srv = gd.SystemToolsServer(port=0)

    assert ue_srv.protected_path_prefixes == ()
    assert gd_srv.protected_path_prefixes == (PROTECTED_HARNESS_ADDON_PREFIX,)

    addon_file = "res://addons/godot_agent_harness/plugin.cfg"
    traversal_file = "res://scenes/../addons/godot_agent_harness/bridge.gd"
    sibling_dir_file = "res://addons/godot_agent_harness_extra/helper.gd"
    normal_scene = "res://scenes/main.tscn"

    assert ue_srv.is_protected_path(addon_file) is False
    assert gd_srv.is_protected_path(addon_file) is True
    assert gd_srv.is_protected_path(traversal_file) is True
    assert gd_srv.is_protected_path(sibling_dir_file) is False
    assert gd_srv.is_protected_path(normal_scene) is False

    gd_client = gd_srv.app.test_client()
    ue_client = ue_srv.app.test_client()

    r_gd_blocked = gd_client.post(
        "/api/system-tools/",
        json={
            "action": "health",
            "payload": {"path": traversal_file},
        },
    )
    assert r_gd_blocked.status_code == 403
    assert r_gd_blocked.get_json()["code"] == "PROTECTED_PATH_FORBIDDEN"

    r_gd_allowed = gd_client.post(
        "/api/system-tools/",
        json={
            "action": "health",
            "payload": {"path": normal_scene},
        },
    )
    assert r_gd_allowed.status_code == 200

    r_ue_allowed = ue_client.post(
        "/api/system-tools/",
        json={
            "action": "health",
            "payload": {"path": addon_file},
        },
    )
    assert r_ue_allowed.status_code == 200


def test_loopback_http_lifecycle_tasks_snapshot_and_log_tail(tmp_path: Path) -> None:
    """验证真实 127.0.0.1 回环套接字启动、健康探针、租约协调、任务快照与日志缓冲裁剪。"""
    from gah_core.mcp_host.system_tools_server import SystemToolsServer
    from gah_core.models import TaskEntry
    from gah_core.state.task_store import TaskStore

    state_dir = tmp_path / ".harness" / "state"
    TaskStore(state_dir).initialize(
        [
            TaskEntry(
                id="T-CORE-9",
                title="Verify core system tools server",
                milestone="P1",
                status="in_progress",
                acceptance_criteria=["binds 127.0.0.1"],
            )
        ]
    )

    srv = SystemToolsServer(
        host="127.0.0.1",
        port=0,
        state_dir=state_dir,
        log_lines=["line-1", "line-2"],
    )
    srv.start()
    try:
        assert srv.host == "127.0.0.1"
        assert srv.server_address[0] == "127.0.0.1"
        assert srv.port > 0
        url = f"http://127.0.0.1:{srv.port}/api/system-tools/"

        code_h, body_h = _post_json_no_proxy(url, {"action": "health"})
        assert code_h == 200 and body_h["healthy"] is True and body_h["port"] == srv.port

        code_a, body_a = _post_json_no_proxy(
            url, {"action": "acquire_lease", "payload": {"owner": "worker-1"}}
        )
        assert code_a == 200 and body_a["acquired"] is True

        code_r, body_r = _post_json_no_proxy(
            url, {"action": "release_lease", "payload": {"owner": "worker-1"}}
        )
        assert code_r == 200 and body_r["released"] is True

        code_t, body_t = _post_json_no_proxy(url, {"action": "tasks_snapshot"})
        assert code_t == 200 and body_t["count"] == 1
        tasks = body_t["tasks"]
        assert isinstance(tasks, list) and tasks[0]["id"] == "T-CORE-9"

        srv.push_log("line-3")
        code_l, body_l = _post_json_no_proxy(
            url, {"action": "log_tail", "payload": {"lines": 2}}
        )
        assert code_l == 200 and body_l["lines"] == ["line-2", "line-3"]
    finally:
        srv.stop()


def test_no_engine_imports_no_star_imports_no_monkeypatch_and_isolated_subprocess() -> None:
    """静态 AST 守卫与子进程隔离验证：核心包零引擎耦合、兼容层零 import *、测试集零模块级打桩。"""
    import inspect

    import godot_harness.mcp_host.system_tools_server as gd
    import ue_harness.mcp_host.system_tools_server as ue

    # 1. gah_core 全包零引擎导入与零引擎分支扫描
    forbidden_engines = {"ue_harness", "godot_harness"}
    forbidden_branch_literals = {"ue", "ue5", "unreal", "godot"}
    core_src_root = PACKAGES_DIR / "gah_core" / "src" / "gah_core"
    for py_file in sorted(core_src_root.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    assert top not in forbidden_engines, f"{py_file} 违规导入 {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".", 1)[0]
                assert top not in forbidden_engines, f"{py_file} 违规导入 {node.module}"
            elif isinstance(node, ast.Compare):
                comparators = [node.left, *node.comparators]
                for comp in comparators:
                    if isinstance(comp, ast.Constant) and isinstance(comp.value, str):
                        assert comp.value.strip().lower() not in forbidden_branch_literals, (
                            f"{py_file}:{node.lineno} 出现疑似引擎名分支判断 {comp.value!r}"
                        )

    # 2. 双引擎兼容层零 import *、静态 AST 符号完备性与显式具名参数签名（零 **kwargs）
    required_symbols = {
        "ALLOWED_LOOPBACK_HOST",
        "DEFAULT_SYSTEM_TOOLS_PORT",
        "HIDDEN_SYSTEM_ACTIONS",
        "MAX_LOG_TAIL_LINES",
        "SystemToolsServer",
        "HiddenSystemToolsServer",
        "create_system_tools_app",
        "validate_bind_host",
    }
    for shim_path in (
        PACKAGES_DIR / "gah_ue" / "src" / "ue_harness" / "mcp_host" / "system_tools_server.py",
        PACKAGES_DIR / "gah_godot" / "src" / "godot_harness" / "mcp_host" / "system_tools_server.py",
    ):
        symbols = _collect_top_level_ast_symbols(shim_path)
        assert required_symbols.issubset(symbols), (
            f"{shim_path} 缺少静态 AST 符号：{required_symbols - symbols}"
        )

    for target_callable in (
        ue.SystemToolsServer.__init__,
        gd.SystemToolsServer.__init__,
        ue.create_system_tools_app,
        gd.create_system_tools_app,
    ):
        sig = inspect.signature(target_callable)
        assert not any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        ), f"{target_callable} 不得使用 **kwargs 模糊签名"

    # 3. 双引擎测试套件零模块级 monkeypatch.setattr / mock.patch 静态扫描守卫
    target_modules = {
        "ue_harness.mcp_host.system_tools_server",
        "godot_harness.mcp_host.system_tools_server",
    }
    target_submodules = {
        ("ue_harness.mcp_host", "system_tools_server"),
        ("godot_harness.mcp_host", "system_tools_server"),
    }
    violations: list[str] = []
    scanned_files = 0
    for pkg in ("gah_ue", "gah_godot"):
        tests_root = PACKAGES_DIR / pkg / "tests"
        for py_file in sorted(tests_root.rglob("*.py")):
            scanned_files += 1
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            module_aliases: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name in target_modules:
                            module_aliases.add(alias.asname or alias.name)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    for alias in node.names:
                        if (node.module, alias.name) in target_submodules:
                            module_aliases.add(alias.asname or alias.name)

            for node in ast.walk(tree):
                if not isinstance(node, ast.Call) or not node.args:
                    continue
                is_setattr = (
                    isinstance(node.func, ast.Attribute) and node.func.attr == "setattr"
                )
                is_patch = (
                    isinstance(node.func, ast.Name) and node.func.id == "patch"
                ) or (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr in {"patch", "object"}
                )
                if not (is_setattr or is_patch):
                    continue
                target_arg = node.args[0]
                if isinstance(target_arg, ast.Constant) and isinstance(
                    target_arg.value, str
                ):
                    if any(
                        target_arg.value == mod or target_arg.value.startswith(f"{mod}.")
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
                        or expr.endswith(".system_tools_server")
                    ):
                        violations.append(
                            f"{py_file.relative_to(PACKAGES_DIR)}:{node.lineno}: {expr}"
                        )

    assert scanned_files > 0
    assert violations == [], f"检测到对 system_tools_server 的模块级打桩：{violations}"

    # 4. 单引擎 PYTHONPATH 子进程独立导入验证
    for pkg_name, import_pkg, expected_port, expected_app in (
        ("gah_ue", "ue_harness", 8765, "ue_harness.system_tools"),
        ("gah_godot", "godot_harness", 8775, "godot_harness.system_tools"),
    ):
        env = {k: v for k, v in os.environ.items() if k.upper() != "PYTHONPATH"}
        env["PYTHONPATH"] = str(PACKAGES_DIR / pkg_name / "src")
        probe = "\n".join(
            [
                f"import {import_pkg}.mcp_host.system_tools_server as m",
                "from gah_core.mcp_host.system_tools_server import SystemToolsServer as CoreSTS, validate_bind_host",
                f"assert m.DEFAULT_SYSTEM_TOOLS_PORT == {expected_port}",
                "assert issubclass(m.SystemToolsServer, CoreSTS)",
                "assert m.HiddenSystemToolsServer is m.SystemToolsServer",
                "assert m.validate_bind_host is validate_bind_host",
                "srv = m.SystemToolsServer()",
                f"assert srv.port == {expected_port}",
                f"assert srv.app.name == {expected_app!r}",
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
