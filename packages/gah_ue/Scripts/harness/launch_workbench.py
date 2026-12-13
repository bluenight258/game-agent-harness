"""UE5 Agent Harness 桌面工作台一键启动器（HTTP + MCP + 8765 复用 + Qt 桌面壳）。"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import sys
import threading
from typing import Any

import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
CORE_SRC_DIR = REPO_ROOT.parent / "gah_core" / "src"
for _p in (CORE_SRC_DIR, SRC_DIR):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from ue_harness.config import ALLOWED_LOOPBACK_HOST  # noqa: E402
from ue_harness.installation import find_editor_exe  # noqa: E402
from ue_harness.workbench import (  # noqa: E402
    WorkbenchChatEngine,
    WorkbenchRuntime,
    WorkbenchServer,
    ensure_system_tools_server,
)
from ue_harness.workbench.ue_window import manage_ue5_window  # noqa: E402
from gah_core.readback import parse_readback_level  # noqa: E402


def _run_http_self_check(
    *,
    ui_url: str,
    mcp_url: str,
    timeout_s: float = 5.0,
) -> dict[str, Any]:
    """使用 trust_env=False 探测工作台状态接口与 MCP 协议握手/工具列表。"""
    state_ok = False
    state_status: int | None = None
    init_ok = False
    list_ok = False
    meta_tools: list[str] = []
    mcp_session_id: str | None = None
    errors: list[str] = []

    with requests.Session() as sess:
        sess.trust_env = False
        try:
            state_resp = sess.get(f"{ui_url}api/workbench/state", timeout=timeout_s)
            state_status = state_resp.status_code
            state_json = state_resp.json()
            state_ok = state_resp.status_code == 200 and bool(state_json.get("ok") is True)
            if not state_ok:
                errors.append(f"state probe failed: status={state_status}, body={state_json}")
        except (requests.RequestException, ValueError) as exc:
            errors.append(f"state probe error: {exc}")

        try:
            init_resp = sess.post(
                mcp_url,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-11-25"},
                },
                timeout=timeout_s,
            )
            init_json = init_resp.json()
            mcp_session_id = init_resp.headers.get("Mcp-Session-Id")
            init_ok = (
                init_resp.status_code == 200
                and isinstance(init_json, dict)
                and isinstance(init_json.get("result"), dict)
                and bool(init_json["result"].get("protocolVersion"))
            )
            if not init_ok:
                errors.append(f"mcp initialize failed: status={init_resp.status_code}, body={init_json}")
        except (requests.RequestException, ValueError) as exc:
            errors.append(f"mcp initialize error: {exc}")

        try:
            headers = {"Mcp-Session-Id": mcp_session_id} if mcp_session_id else {}
            list_resp = sess.post(
                mcp_url,
                headers=headers,
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                timeout=timeout_s,
            )
            list_json = list_resp.json()
            tools = (
                list_json.get("result", {}).get("tools", [])
                if isinstance(list_json, dict)
                else []
            )
            meta_tools = [
                str(t.get("name"))
                for t in tools
                if isinstance(t, dict) and isinstance(t.get("name"), str)
            ]
            list_ok = list_resp.status_code == 200 and len(meta_tools) == 4
            if not list_ok:
                errors.append(f"mcp tools/list failed: status={list_resp.status_code}, tools={meta_tools}")
        except (requests.RequestException, ValueError) as exc:
            errors.append(f"mcp tools/list error: {exc}")

    return {
        "ok": bool(state_ok and init_ok and list_ok),
        "state_ok": state_ok,
        "state_status": state_status,
        "mcp_initialize_ok": init_ok,
        "mcp_tools_list_ok": list_ok,
        "mcp_session_id": mcp_session_id,
        "meta_tools": meta_tools,
        "errors": errors,
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Launch UE5 Agent Harness Desktop AI Workbench (strict 127.0.0.1 loopback)."
    )
    parser.add_argument(
        "--host",
        default=ALLOWED_LOOPBACK_HOST,
        help="Strict loopback bind host (only 127.0.0.1 is allowed).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8766,
        help="Workbench HTTP/MCP port (default: 8766, 0 for ephemeral).",
    )
    parser.add_argument(
        "--system-port",
        type=int,
        default=8765,
        help="Hidden system-tools HTTP port (default: 8765, 0 for ephemeral).",
    )
    parser.add_argument(
        "--backend",
        choices=("sim", "ue5_live"),
        action="append",
        help="Initial UE5 engine adapter backend (default: sim).",
    )
    parser.add_argument("--sim", dest="backend", action="append_const", const="sim",
                        help="Use Sim without starting UE, including in the one-click launcher.")
    parser.add_argument("--with-editor", action="store_true",
                        help="Open the browser and start or reuse UE 5.8 if available.")
    parser.add_argument(
        "--headless-server",
        action="store_true",
        help="Run HTTP/MCP services in headless mode without opening Qt window.",
    )
    parser.add_argument(
        "--open-browser",
        action="store_true",
        help="Automatically open the default browser AFTER the HTTP server is listening (prevents ERR_CONNECTION_REFUSED).",
    )
    parser.add_argument(
        "--no-system-server",
        action="store_true",
        help="Skip probing/starting the 8765 hidden system-tools HTTP server.",
    )
    parser.add_argument(
        "--self-check",
        action="store_true",
        help="Start services, probe /api/workbench/state and /mcp, print JSON, and exit.",
    )
    args = parser.parse_args(argv)

    if args.host != ALLOWED_LOOPBACK_HOST:
        parser.error(
            f"--host must be strictly '{ALLOWED_LOOPBACK_HOST}', got {args.host!r}."
        )
    if not (0 <= args.port <= 65535):
        parser.error(f"--port must be in 0..65535, got {args.port!r}.")
    if not (0 <= args.system_port <= 65535):
        parser.error(f"--system-port must be in 0..65535, got {args.system_port!r}.")
    if len(set(args.backend or ())) > 1:
        parser.error("Conflicting backends. Choose sim or ue5_live.")
    args.backend = args.backend[0] if args.backend else None
    return args


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    editor = None
    project = REPO_ROOT / "ue5_project/HarnessSandbox/HarnessSandbox.uproject"
    if args.with_editor and not args.self_check:
        args.headless_server = args.open_browser = True
        if args.backend != "sim":
            editor = find_editor_exe() if project.is_file() else None
            if editor:
                args.backend = "ue5_live"
            elif args.backend is None:
                print("未找到匹配的 UE5 编辑器或工程，使用 Sim 仿真。可设置 GAH_UE_ROOT。", file=sys.stderr)
    args.backend = args.backend or "sim"

    embedded_sys_srv: Any = None
    runtime: WorkbenchRuntime | None = None
    server: WorkbenchServer | None = None

    cleanup_lock = threading.Lock()
    cleaned_up = False

    def cleanup() -> None:
        nonlocal cleaned_up
        with cleanup_lock:
            if cleaned_up:
                return
            cleaned_up = True
        if server is not None:
            try:
                server.stop()
            except Exception:
                pass
        # 仅关闭本进程自启的嵌入式 8765 服务，绝不关闭外部已复用的系统通道进程
        if embedded_sys_srv is not None:
            try:
                embedded_sys_srv.stop()
            except Exception:
                pass
        if runtime is not None:
            try:
                runtime.close()
            except Exception:
                pass

    try:
        resolved_readback_level = parse_readback_level(
            os.environ.get("GAH_READBACK_LEVEL"),
            default="diff",
        )
        if args.no_system_server:
            actual_sys_port = 0
            system_tools_reused = False
            system_tools_url: str | None = None
        else:
            embedded_sys_srv, sys_info = ensure_system_tools_server(
                REPO_ROOT, port=args.system_port, host=args.host
            )
            actual_sys_port = int(sys_info["port"])
            system_tools_reused = bool(sys_info.get("reused", False))
            system_tools_url = str(sys_info["endpoint"])

        runtime = WorkbenchRuntime(
            REPO_ROOT,
            initial_backend=args.backend,
            system_tools_port=actual_sys_port,
            workbench_port=args.port,
            readback_level=resolved_readback_level,
        )
        chat_engine = WorkbenchChatEngine(runtime)
        server = WorkbenchServer(
            host=args.host,
            port=args.port,
            runtime=runtime,
            chat_engine=chat_engine,
        )
        server.start()

        actual_wb_port = int(server.port)
        ui_url = f"http://{args.host}:{actual_wb_port}/"
        mcp_url = f"http://{args.host}:{actual_wb_port}/mcp"

        if args.self_check:
            probe = _run_http_self_check(ui_url=ui_url, mcp_url=mcp_url)
            summary = {
                "ok": probe["ok"],
                "host": args.host,
                "workbench_port": actual_wb_port,
                "system_tools_port": actual_sys_port,
                "system_tools_reused": system_tools_reused,
                "ui_url": ui_url,
                "mcp_url": mcp_url,
                "system_tools_url": system_tools_url,
                "backend": args.backend,
                "checks": probe,
            }
            print(json.dumps(summary, ensure_ascii=False), flush=True)
            return 0 if probe["ok"] else 1

        # Bind first so a second click cannot spawn UE while the old workbench owns the port.
        # Use the same window, Remote Control and launch cooldown checks as the browser UI.
        if editor:
            result = manage_ue5_window(
                action="launch", workspace_root=REPO_ROOT,
                editor_exe_override=str(editor), uproject_override=str(project),
            )
            if not result["ok"] and not result.get("ue_window_found"):
                raise RuntimeError(result.get("error") or "启动 UE5 编辑器失败。")
            print(result["message"], file=sys.stderr)

        startup_event = {
            "event": "workbench_started",
            "ok": True,
            "host": args.host,
            "workbench_port": actual_wb_port,
            "system_tools_port": actual_sys_port,
            "system_tools_reused": system_tools_reused,
            "ui_url": ui_url,
            "mcp_url": mcp_url,
            "system_tools_url": system_tools_url,
            "backend": args.backend,
        }
        print(json.dumps(startup_event, ensure_ascii=False), flush=True)

        if args.open_browser:
            try:
                import webbrowser

                webbrowser.open(ui_url)
            except Exception:
                pass

        if args.headless_server:
            stop_event = threading.Event()

            def _handle_signal(_signum: int, _frame: Any) -> None:
                stop_event.set()

            prev_sigint = signal.getsignal(signal.SIGINT)
            prev_sigterm = signal.getsignal(signal.SIGTERM)
            signal.signal(signal.SIGINT, _handle_signal)
            signal.signal(signal.SIGTERM, _handle_signal)
            try:
                while not stop_event.wait(timeout=0.5):
                    pass
            except KeyboardInterrupt:
                stop_event.set()
            finally:
                signal.signal(signal.SIGINT, prev_sigint)
                signal.signal(signal.SIGTERM, prev_sigterm)
            return 0

        try:
            from ue_harness.workbench.desktop_shell import launch_desktop_shell

            return launch_desktop_shell(ui_url, on_close=cleanup)
        except (ImportError, RuntimeError, OSError) as exc:
            print(
                f"无法初始化 PySide6 桌面图形界面（{exc}）。如需无头运行请改用 --headless-server。",
                file=sys.stderr,
                flush=True,
            )
            return 1
    finally:
        cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
