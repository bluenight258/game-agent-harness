"""Windows 原生 UE5 编辑器唤起、置顶与左右分屏控制模块（ue_window.py）。

设计原则与实现算法：
1. 零外部依赖：仅使用 Python 标准库 `ctypes` 调用 Win32 `user32` / `kernel32` API，
   不引入 `pywin32` 或 `psutil`，确保离线环境与便携 Python 环境开箱即用。
2. 进程名 + 窗口标题双锚点识别算法：
   - 枚举全部顶层可见窗口（`EnumWindows` + `IsWindowVisible`），通过
     `OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)` + `QueryFullProcessImageNameW`
     提取进程可执行文件名；
   - UE5 编辑器窗口必须命中 `UnrealEditor*.exe`（或标题含 `Unreal Editor` 且非工作台进程），
     彻底避免把标题中包含 "UE5 Agent Harness" 的浏览器/工作台窗口误判为 UE5 编辑器。
3. 工作区精准分屏算法：
   - 通过 `SystemParametersInfoW(SPI_GETWORKAREA)` 读取主屏扣除任务栏后的真实工作区；
   - 默认采用左工作台 48% / 右 UE5 视口 52% 黄金比例（支持 0.30 到 0.70 自定义），
     先调用 `ShowWindow(SW_RESTORE)` 解除最大化/最小化锁，再 `MoveWindow` 精准贴靠。
4. 安全启动边界：
   - 严禁 `shell=True`，仅允许启动已校验存在且后缀合法的本地 `.exe` 与 `.uproject`；
   - 若 UE5 窗口或 RC 30010 已在线，绝不重复拉起第二个编辑器实例。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Sequence

from ue_harness.config import ALLOWED_LOOPBACK_HOST

_LAUNCH_LOCK = threading.Lock()
_LAST_LAUNCH_TS: float = 0.0
_LAUNCH_COOLDOWN_S: float = 25.0

# Win32 常用常量（避免魔法数字）
_SW_RESTORE: int = 9
_SW_SHOW: int = 5
_SPI_GETWORKAREA: int = 0x0030
_PROCESS_QUERY_LIMITED_INFORMATION: int = 0x1000
_SWP_NOSIZE: int = 0x0001
_SWP_NOMOVE: int = 0x0002
_SWP_SHOWWINDOW: int = 0x0040
_HWND_TOP: int = 0

_DEFAULT_UE5_EXE_CANDIDATES: tuple[str, ...] = (
    r"C:\UE58\Engine\Binaries\Win64\UnrealEditor.exe",
    r"C:\Program Files\Epic Games\UE_5.8\Engine\Binaries\Win64\UnrealEditor.exe",
    r"D:\UE_5.8\Engine\Binaries\Win64\UnrealEditor.exe",
    r"D:\UnrealEngine\UE_5.8\Engine\Binaries\Win64\UnrealEditor.exe",
    r"C:\Program Files\Epic Games\UE_5.7\Engine\Binaries\Win64\UnrealEditor.exe",
    r"C:\Program Files\Epic Games\UE_5.6\Engine\Binaries\Win64\UnrealEditor.exe",
)

_UE_PROCESS_NAMES: frozenset[str] = frozenset(
    {
        "unrealeditor.exe",
        "unrealeditor-win64-debuggame.exe",
        "unrealeditor-win64-development.exe",
        "ue4editor.exe",
    }
)


@dataclass(frozen=True)
class WindowInfo:
    """桌面顶层可见窗口元数据快照。"""

    hwnd: int
    title: str
    pid: int
    process_name: str
    rect: tuple[int, int, int, int]  # (left, top, right, bottom)
    is_minimized: bool = False

    def to_dict(self) -> dict[str, Any]:
        left, top, right, bottom = self.rect
        return {
            "hwnd": int(self.hwnd),
            "title": self.title,
            "pid": int(self.pid),
            "process_name": self.process_name,
            "rect": {
                "x": int(left),
                "y": int(top),
                "width": max(0, int(right - left)),
                "height": max(0, int(bottom - top)),
            },
            "is_minimized": bool(self.is_minimized),
        }


def _probe_rc_online(rc_port: int = 30010, timeout_s: float = 0.25) -> bool:
    """快速探测本地 127.0.0.1 UE5 Remote Control 端口是否正在监听。"""
    try:
        with socket.create_connection((ALLOWED_LOOPBACK_HOST, int(rc_port)), timeout=float(timeout_s)):
            return True
    except OSError:
        return False


def _is_safe_local_path(raw: str | Path, expected_suffix: str) -> Path | None:
    """校验本地可执行文件或工程文件路径不含控制字符且真实存在。"""
    text = str(raw or "").strip()
    if not text or any(ord(ch) < 32 for ch in text):
        return None
    try:
        p = Path(text).expanduser().resolve()
    except OSError:
        return None
    if p.suffix.lower() != expected_suffix.lower():
        return None
    if not p.is_file():
        return None
    return p


def resolve_ue5_launch_paths(
    workspace_root: str | Path | None = None,
    *,
    editor_exe_override: str | None = None,
    uproject_override: str | None = None,
) -> dict[str, str | None]:
    """按优先级解析本地 UE5 编辑器可执行文件与 HarnessSandbox.uproject 工程路径。"""
    exe_candidates: list[str] = []
    if editor_exe_override:
        exe_candidates.append(editor_exe_override)
    for env_key in ("UE5_EDITOR_EXE", "UNREAL_EDITOR_EXE", "UE_EDITOR_EXE"):
        val = os.environ.get(env_key, "").strip()
        if val:
            exe_candidates.append(val)
    exe_candidates.extend(_DEFAULT_UE5_EXE_CANDIDATES)

    resolved_exe: Path | None = None
    for cand in exe_candidates:
        ok = _is_safe_local_path(cand, ".exe")
        if ok is not None:
            resolved_exe = ok
            break

    proj_candidates: list[str | Path] = []
    if uproject_override:
        proj_candidates.append(uproject_override)
    for env_key in ("UE5_PROJECT_PATH", "UE5_UPROJECT_PATH"):
        val = os.environ.get(env_key, "").strip()
        if val:
            proj_candidates.append(val)
    if workspace_root is not None:
        ws = Path(workspace_root).resolve()
        proj_candidates.extend(
            [
                ws / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject",
                ws / "packages" / "gah_ue" / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject",
            ]
        )
    # 兜底：基于当前模块位置反推 packages/gah_ue 根目录
    pkg_root = Path(__file__).resolve().parents[3]
    proj_candidates.append(pkg_root / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject")

    resolved_proj: Path | None = None
    for cand in proj_candidates:
        ok = _is_safe_local_path(cand, ".uproject")
        if ok is not None:
            resolved_proj = ok
            break

    return {
        "editor_exe": str(resolved_exe) if resolved_exe is not None else None,
        "uproject_path": str(resolved_proj) if resolved_proj is not None else None,
    }


def _is_windows_gui_available() -> bool:
    return sys.platform == "win32" and hasattr(ctypes, "windll")


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


_ENUM_WINDOWS_PROC = (
    ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    if sys.platform == "win32" and hasattr(ctypes, "WINFUNCTYPE")
    else None
)


def _configure_win32_apis() -> tuple[Any, Any]:
    """显式声明 64 位 Windows 下 user32 / kernel32 API 参数与返回类型，防止 HWND 指针截断。"""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.MoveWindow.argtypes = [
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.BOOL,
    ]
    user32.MoveWindow.restype = wintypes.BOOL
    user32.SystemParametersInfoW.argtypes = [
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.c_void_p,
        ctypes.c_uint,
    ]
    user32.SystemParametersInfoW.restype = wintypes.BOOL
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    if _ENUM_WINDOWS_PROC is not None:
        user32.EnumWindows.argtypes = [_ENUM_WINDOWS_PROC, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL

    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    return user32, kernel32


def _query_process_basename(pid: int) -> str:
    """在 Windows 下通过 QueryFullProcessImageNameW 获取进程文件名（如 UnrealEditor.exe）。"""
    if not _is_windows_gui_available() or pid <= 0:
        return ""
    _user32, kernel32 = _configure_win32_apis()
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return ""
    try:
        buf_len = wintypes.DWORD(512)
        buf = ctypes.create_unicode_buffer(buf_len.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len)):
            return os.path.basename(buf.value)
        return ""
    except Exception:
        return ""
    finally:
        kernel32.CloseHandle(handle)


def get_primary_work_area() -> tuple[int, int, int, int]:
    """返回主屏扣除任务栏后的可用工作区 `(x, y, width, height)`。"""
    if not _is_windows_gui_available():
        return (0, 0, 1920, 1040)
    user32, _kernel32 = _configure_win32_apis()
    rect = _RECT()
    if user32.SystemParametersInfoW(_SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
        w = max(640, int(rect.right - rect.left))
        h = max(480, int(rect.bottom - rect.top))
        return (int(rect.left), int(rect.top), w, h)
    # 兜底读取全屏分辨率
    sw = max(640, int(user32.GetSystemMetrics(0)))
    sh = max(480, int(user32.GetSystemMetrics(1)))
    return (0, 0, sw, max(480, sh - 40))


def enumerate_visible_windows() -> list[WindowInfo]:
    """枚举当前桌面全部带标题的可见顶层窗口。"""
    if not _is_windows_gui_available() or _ENUM_WINDOWS_PROC is None:
        return []
    user32, _kernel32 = _configure_win32_apis()
    windows: list[WindowInfo] = []

    def _callback(hwnd: int, _lparam: int) -> bool:
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            title_len = int(user32.GetWindowTextLengthW(hwnd))
            if title_len <= 0:
                return True
            buf = ctypes.create_unicode_buffer(title_len + 1)
            user32.GetWindowTextW(hwnd, buf, title_len + 1)
            title = buf.value.strip()
            if not title:
                return True

            pid_c = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_c))
            pid = int(pid_c.value)
            proc_name = _query_process_basename(pid)

            rect = _RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            is_min = bool(user32.IsIconic(hwnd))
            windows.append(
                WindowInfo(
                    hwnd=int(hwnd),
                    title=title,
                    pid=pid,
                    process_name=proc_name,
                    rect=(int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)),
                    is_minimized=is_min,
                )
            )
        except Exception:
            pass
        return True

    cb = _ENUM_WINDOWS_PROC(_callback)
    user32.EnumWindows(cb, 0)
    return windows


def _window_area(win: WindowInfo) -> int:
    left, top, right, bottom = win.rect
    return max(0, right - left) * max(0, bottom - top)


def find_ue5_editor_window(
    windows: Sequence[WindowInfo],
    *,
    project_name_hint: str = "HarnessSandbox",
) -> WindowInfo | None:
    """从窗口列表中识别主 UE5 编辑器窗口（进程名优先 + 窗口面积最大优先）。"""
    hint_low = str(project_name_hint or "").strip().lower()
    scored: list[tuple[int, int, WindowInfo]] = []
    for win in windows:
        proc_low = win.process_name.lower()
        title_low = win.title.lower()
        # 严格排除工作台自身窗口
        if "agent harness" in title_low and proc_low not in _UE_PROCESS_NAMES:
            continue
        score = 0
        if proc_low in _UE_PROCESS_NAMES:
            score += 100
        elif "unreal editor" in title_low:
            score += 60
        else:
            continue
        if hint_low and hint_low in title_low:
            score += 30
        # 排除小浮窗/消息对话框，优先主编辑器窗口
        area = _window_area(win)
        if area >= 640 * 360 or win.is_minimized:
            score += 15
        scored.append((score, area, win))
    if not scored:
        return None
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return scored[0][2]


def find_workbench_window(windows: Sequence[WindowInfo]) -> WindowInfo | None:
    """识别当前承载 UE5 Agent Harness 工作台的桌面壳或浏览器窗口。"""
    candidates: list[tuple[int, int, WindowInfo]] = []
    for win in windows:
        proc_low = win.process_name.lower()
        if proc_low in _UE_PROCESS_NAMES:
            continue
        title_low = win.title.lower()
        if (
            "ue5 agent harness" in title_low
            or "桌面 ai 工作台" in title_low
            or "127.0.0.1:8766" in title_low
        ):
            score = 100 if "ue5 agent harness" in title_low else 70
            candidates.append((score, _window_area(win), win))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return candidates[0][2]


def _win32_restore_and_focus(hwnd: int) -> bool:
    """解除最小化并将目标窗口置顶激活。"""
    if not _is_windows_gui_available() or not hwnd:
        return False
    user32, _kernel32 = _configure_win32_apis()
    try:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, _SW_RESTORE)
        else:
            user32.ShowWindow(hwnd, _SW_SHOW)
        user32.BringWindowToTop(hwnd)
        user32.SetWindowPos(hwnd, _HWND_TOP, 0, 0, 0, 0, _SWP_NOMOVE | _SWP_NOSIZE | _SWP_SHOWWINDOW)
        return bool(user32.SetForegroundWindow(hwnd))
    except Exception:
        return False


def _win32_move_window(hwnd: int, x: int, y: int, width: int, height: int) -> bool:
    """先解除最小化/最大化再精确移动与缩放窗口到指定工作区矩形。"""
    if not _is_windows_gui_available() or not hwnd:
        return False
    user32, _kernel32 = _configure_win32_apis()
    try:
        # 无论当前处于最小化还是最大化，先 SW_RESTORE 才能确保 MoveWindow 生效
        user32.ShowWindow(hwnd, _SW_RESTORE)
        ok = bool(user32.MoveWindow(hwnd, int(x), int(y), int(width), int(height), True))
        user32.BringWindowToTop(hwnd)
        return ok
    except Exception:
        return False


def compute_split_rects(
    work_area: tuple[int, int, int, int],
    *,
    left_ratio: float = 0.48,
) -> dict[str, tuple[int, int, int, int]]:
    """根据主屏可用工作区计算左工作台 / 右 UE5 编辑器分屏矩形 `(x, y, w, h)`。"""
    wa_x, wa_y, wa_w, wa_h = work_area
    clamped = max(0.30, min(0.70, float(left_ratio)))
    left_w = max(360, int(round(wa_w * clamped)))
    right_w = max(360, wa_w - left_w)
    return {
        "workbench": (wa_x, wa_y, left_w, wa_h),
        "ue5": (wa_x + left_w, wa_y, right_w, wa_h),
    }


def launch_ue5_editor_process(
    editor_exe: str,
    uproject_path: str,
    *,
    unattended: bool = False,
    popen_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """以安全参数列表（无 shell 拼接）在后台启动 UE 5.8 编辑器并启用 Remote Control。"""
    exe_p = _is_safe_local_path(editor_exe, ".exe")
    if exe_p is None:
        return {
            "ok": False,
            "code": "UE_EXE_NOT_FOUND",
            "error": f"未找到有效的 UE5 编辑器可执行文件：{editor_exe}",
        }
    proj_p = _is_safe_local_path(uproject_path, ".uproject")
    if proj_p is None:
        return {
            "ok": False,
            "code": "UE_PROJECT_NOT_FOUND",
            "error": f"未找到有效的 .uproject 工程文件：{uproject_path}",
        }

    argv = [
        str(exe_p),
        str(proj_p),
        "-NoSplash",
        "-RCWebControlEnable",
        "-RCWebInterfaceEnable",
    ]
    if unattended:
        argv.append("-Unattended")

    creationflags = 0
    if sys.platform == "win32":
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
            subprocess, "DETACHED_PROCESS", 0
        )

    runner = popen_fn or subprocess.Popen
    # 进程级启动锁 + 25 秒冷却期（仅对真实 subprocess.Popen 生效），防止加载窗口内误双击拉起双 UE5 进程
    global _LAST_LAUNCH_TS
    if popen_fn is None:
        with _LAUNCH_LOCK:
            now_m = time.monotonic()
            if _LAST_LAUNCH_TS > 0.0 and (now_m - _LAST_LAUNCH_TS) < _LAUNCH_COOLDOWN_S:
                remain = int(max(1.0, _LAUNCH_COOLDOWN_S - (now_m - _LAST_LAUNCH_TS)))
                return {
                    "ok": True,
                    "launched": False,
                    "message": f"UE5 编辑器刚刚已触发启动，正在加载关卡与 30010 通道（冷却剩余约 {remain} 秒），请勿重复拉起。",
                }
            _LAST_LAUNCH_TS = now_m
    try:
        proc = runner(
            argv,
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        return {
            "ok": True,
            "launched": True,
            "pid": int(getattr(proc, "pid", 0) or 0),
            "editor_exe": str(exe_p),
            "uproject_path": str(proj_p),
            "message": "已在后台拉起 UE5 编辑器（约需 10 到 25 秒加载关卡与 30010 通道）。",
        }
    except OSError as exc:
        return {
            "ok": False,
            "code": "UE_LAUNCH_FAILED",
            "error": f"启动 UE5 编辑器失败：{exc}",
        }


def manage_ue5_window(
    *,
    action: str = "status",
    workspace_root: str | Path | None = None,
    launch_if_missing: bool = False,
    left_ratio: float = 0.48,
    rc_port: int = 30010,
    editor_exe_override: str | None = None,
    uproject_override: str | None = None,
    _enum_windows_fn: Callable[[], list[WindowInfo]] | None = None,
    _work_area_fn: Callable[[], tuple[int, int, int, int]] | None = None,
    _focus_fn: Callable[[int], bool] | None = None,
    _move_fn: Callable[[int, int, int, int, int], bool] | None = None,
    _rc_probe_fn: Callable[[int], bool] | None = None,
    _popen_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """统一入口：查询 UE5 窗口状态、唤起/置顶 UE5、或将工作台与 UE5 左右分屏排布。"""
    norm_action = str(action or "status").strip().lower()
    if norm_action not in ("status", "focus", "split", "launch"):
        return {
            "ok": False,
            "code": "INVALID_ACTION",
            "error": f"不支持的窗口控制动作 '{action}'，仅支持 status / focus / split / launch。",
        }

    paths = resolve_ue5_launch_paths(
        workspace_root,
        editor_exe_override=editor_exe_override,
        uproject_override=uproject_override,
    )
    proj_hint = Path(paths["uproject_path"]).stem if paths["uproject_path"] else "HarnessSandbox"
    rc_online = (_rc_probe_fn or _probe_rc_online)(int(rc_port))

    gui_supported = _enum_windows_fn is not None or _is_windows_gui_available()
    windows = (_enum_windows_fn or enumerate_visible_windows)() if gui_supported else []
    work_area = (_work_area_fn or get_primary_work_area)()
    ue_win = find_ue5_editor_window(windows, project_name_hint=proj_hint)
    wb_win = find_workbench_window(windows)

    base_payload: dict[str, Any] = {
        "action": norm_action,
        "platform": sys.platform,
        "gui_supported": bool(gui_supported),
        "rc_online": bool(rc_online),
        "ue_window_found": ue_win is not None,
        "ue_window": ue_win.to_dict() if ue_win is not None else None,
        "workbench_window_found": wb_win is not None,
        "workbench_window": wb_win.to_dict() if wb_win is not None else None,
        "work_area": {
            "x": work_area[0],
            "y": work_area[1],
            "width": work_area[2],
            "height": work_area[3],
        },
        "paths": paths,
        "launched": False,
    }

    if norm_action == "status":
        return {"ok": True, "message": "UE5 窗口状态已刷新。", **base_payload}

    if not gui_supported and norm_action in ("focus", "split"):
        return {
            "ok": False,
            "code": "PLATFORM_UNSUPPORTED",
            "error": "当前运行环境非 Windows 桌面，无法执行原生窗口置顶或分屏排布。",
            **base_payload,
        }

    focus_impl = _focus_fn or _win32_restore_and_focus
    move_impl = _move_fn or _win32_move_window

    # 若未发现 UE5 窗口且允许自动启动（或显式 launch），则在 RC 未在线时安全拉起编辑器
    if ue_win is None:
        if rc_online:
            return {
                "ok": True,
                "split_applied": False,
                "focused": False,
                "message": (
                    "UE5 30010 通道已在线，但当前工作台服务运行在后台独立会话中无法操控交互桌面窗体；"
                    "请在本地桌面直接双击 启动_UE5与工作台.bat 启用一键左右分屏，或使用 Win+← / Win+→ 手动贴靠。"
                    if norm_action == "split"
                    else "UE5 30010 通道已在线（可能处于后台或独立桌面会话），无需重复启动。"
                ),
                **base_payload,
            }
        if norm_action == "launch" or launch_if_missing:
            if not paths["editor_exe"] or not paths["uproject_path"]:
                return {
                    "ok": False,
                    "code": "UE_PATH_MISSING",
                    "error": "未找到本地 UnrealEditor.exe 或 HarnessSandbox.uproject，请设置环境变量 UE5_EDITOR_EXE / UE5_PROJECT_PATH。",
                    **base_payload,
                }
            launch_res = launch_ue5_editor_process(
                paths["editor_exe"],
                paths["uproject_path"],
                popen_fn=_popen_fn,
            )
            if not launch_res.get("ok"):
                return {**base_payload, **launch_res}
            return {
                **base_payload,
                "ok": True,
                "launched": True,
                "launched_pid": launch_res.get("pid"),
                "message": launch_res.get("message")
                + (" 就绪后可再点击「左右分屏」一键贴靠。" if norm_action == "split" else ""),
            }
        return {
            "ok": False,
            "code": "UE_WINDOW_NOT_FOUND",
            "error": "当前未检测到已打开的 UE5 编辑器窗口；请勾选自动启动或点击「打开 UE5」拉起编辑器。",
            **base_payload,
        }

    # UE5 窗口已在线：执行 focus / launch(已存在直接前置) / split
    if norm_action in ("focus", "launch"):
        focused = bool(focus_impl(ue_win.hwnd))
        return {
            **base_payload,
            "ok": focused,
            "focused": focused,
            "message": "已将 UE5 编辑器窗口恢复并置顶显示。" if focused else "尝试前置 UE5 窗口未成功，请手动点击任务栏图标。",
        }

    # norm_action == "split": 左工作台 + 右 UE5 编辑器 50:50（默认 48:52）并排
    rects = compute_split_rects(work_area, left_ratio=left_ratio)
    ue_rect = rects["ue5"]
    wb_rect = rects["workbench"]

    wb_moved = False
    if wb_win is not None:
        wb_moved = bool(move_impl(wb_win.hwnd, wb_rect[0], wb_rect[1], wb_rect[2], wb_rect[3]))
    ue_moved = bool(move_impl(ue_win.hwnd, ue_rect[0], ue_rect[1], ue_rect[2], ue_rect[3]))
    if ue_moved:
        focus_impl(ue_win.hwnd)

    if ue_moved and wb_moved:
        msg = "已自动左右分屏：左侧为工作台画板，右侧为 UE5 实机视口。"
    elif ue_moved:
        msg = "已将 UE5 编辑器贴靠至屏幕右半区（浏览器窗口请按 Win+← 贴靠左侧）。"
    else:
        msg = "尝试分屏排布 UE5 窗口未成功，可能受到 Windows 权限隔离限制。"

    return {
        **base_payload,
        "ok": ue_moved,
        "split_applied": ue_moved,
        "workbench_moved": wb_moved,
        "ue_moved": ue_moved,
        "applied_rects": {
            "workbench": {"x": wb_rect[0], "y": wb_rect[1], "width": wb_rect[2], "height": wb_rect[3]},
            "ue5": {"x": ue_rect[0], "y": ue_rect[1], "width": ue_rect[2], "height": ue_rect[3]},
        },
        "message": msg,
    }
