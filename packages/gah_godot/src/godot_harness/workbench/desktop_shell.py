"""Godot Agent Harness PySide6 + QWebEngineView 原生桌面壳（严格 127.0.0.1 回环锁定）。"""

from __future__ import annotations

from collections.abc import Callable
import ctypes
import os
from pathlib import Path
import re
import shlex
import sys
import threading
from typing import Any, Literal
import unicodedata
from urllib.parse import urlsplit

from godot_harness.config import ALLOWED_LOOPBACK_HOST

DEFAULT_WINDOW_TITLE = "Godot Agent Harness — 桌面 AI 工作台"
_WINDOW_BG_HEX = "#050811"
_STATIC_ICON_PATH = Path(__file__).resolve().parent / "static" / "workbench_icon.png"
_INVALID_WIN_FILENAME_RE = re.compile(r'[<>:"/\\|?*]')
_MAX_DOWNLOAD_FILENAME_LEN = 120

_DARK_CHROME_QSS = """
QMainWindow {
    background-color: #050811;
}
QMenuBar {
    background-color: #060a14;
    color: #9fb4cf;
    border-bottom: 1px solid #182336;
    font-family: "Segoe UI", "Microsoft YaHei UI", sans-serif;
    font-size: 12px;
    padding: 2px 6px;
}
QMenuBar::item {
    background: transparent;
    padding: 4px 10px;
    border-radius: 5px;
}
QMenuBar::item:selected {
    background-color: #162238;
    color: #eef4fc;
}
QMenu {
    background-color: #0b111e;
    color: #e8eff8;
    border: 1px solid #283a56;
    border-radius: 8px;
    padding: 5px;
}
QMenu::item {
    padding: 6px 22px 6px 14px;
    border-radius: 5px;
}
QMenu::item:selected {
    background-color: #19314f;
    color: #7dd3fc;
}
QMenu::separator {
    height: 1px;
    background-color: #1f2f48;
    margin: 4px 8px;
}
"""


def check_pyside6_webengine_available() -> dict[str, Any]:
    """检测本机 PySide6 与 QtWebEngineWidgets 可用性，支持无头测试优雅降级。"""
    try:
        import importlib.metadata
        import importlib.util

        required = (
            "PySide6",
            "PySide6.QtWidgets",
            "PySide6.QtWebEngineCore",
            "PySide6.QtWebEngineWidgets",
        )
        missing = []
        for mod_name in required:
            spec = importlib.util.find_spec(mod_name)
            if spec is None or (spec.origin and not Path(spec.origin).exists()):
                missing.append(mod_name)
        if missing:
            return {
                "available": False,
                "pyside6_version": None,
                "error": f"Missing PySide6 modules: {', '.join(missing)}",
            }
        try:
            ver = importlib.metadata.version("PySide6")
        except importlib.metadata.PackageNotFoundError:
            import PySide6  # type: ignore

            ver = getattr(PySide6, "__version__", "unknown")

        return {
            "available": True,
            "pyside6_version": ver,
            "error": None,
        }
    except Exception as exc:
        return {
            "available": False,
            "pyside6_version": None,
            "error": str(exc),
        }


def _apply_windows_dark_titlebar(hwnd: int) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    try:
        dwmapi = ctypes.windll.dwmapi  # type: ignore[attr-defined]
        set_attr = dwmapi.DwmSetWindowAttribute
        set_attr.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_uint,
        ]
        set_attr.restype = ctypes.c_long

        dark_flag = ctypes.c_int(1)
        for attr_id in (20, 19):
            res = set_attr(
                ctypes.c_void_p(hwnd),
                attr_id,
                ctypes.byref(dark_flag),
                ctypes.sizeof(dark_flag),
            )
            if res == 0:
                break

        corner_round = ctypes.c_int(2)
        set_attr(ctypes.c_void_p(hwnd), 33, ctypes.byref(corner_round), ctypes.sizeof(corner_round))
        border_bgr = ctypes.c_uint(0x00452D1E)
        set_attr(ctypes.c_void_p(hwnd), 34, ctypes.byref(border_bgr), ctypes.sizeof(border_bgr))
        caption_bgr = ctypes.c_uint(0x00140A06)
        set_attr(ctypes.c_void_p(hwnd), 35, ctypes.byref(caption_bgr), ctypes.sizeof(caption_bgr))
    except Exception:
        pass


def validate_loopback_ui_url(url: str) -> str:
    """校验桌面壳目标 URL，仅允许 http/https 且主机严格为 127.0.0.1。"""
    if not isinstance(url, str):
        raise ValueError(f"UI URL must be a string, got {type(url).__name__}.")
    cleaned = url.strip()
    if not cleaned or any(ch in cleaned for ch in ("\r", "\n", "\x00")):
        raise ValueError(f"Invalid UI URL: {url!r}.")

    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValueError(
            f"UI URL scheme must be 'http' or 'https', got {parsed.scheme!r}."
        )
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("UI URL must not contain embedded credentials.")
    _ = parsed.port
    if parsed.hostname != ALLOWED_LOOPBACK_HOST:
        raise ValueError(
            f"UI URL host must be strictly '{ALLOWED_LOOPBACK_HOST}', got {parsed.hostname!r}."
        )
    return cleaned


def is_allowed_loopback_navigation_url(url: str) -> bool:
    try:
        validate_loopback_ui_url(url)
    except ValueError:
        return False
    return True


def should_accept_loopback_download(url: str) -> bool:
    if not isinstance(url, str) or any(ord(ch) < 32 or ord(ch) == 127 for ch in url):
        return False
    return is_allowed_loopback_navigation_url(url)


def sanitize_download_filename(raw: str, default: str = "sketch.png") -> str:
    def _clean_stem(candidate: Any) -> str:
        if not isinstance(candidate, str):
            return ""
        no_ctrl = "".join(
            ch
            for ch in candidate
            if ord(ch) >= 32
            and ord(ch) != 127
            and unicodedata.category(ch) not in {"Cc", "Cf", "Zl", "Zp"}
        )
        leaf = no_ctrl.replace("\\", "/").rsplit("/", 1)[-1]
        cleaned = _INVALID_WIN_FILENAME_RE.sub("", leaf).rstrip(". \t")
        for ext in (".png", ".gif"):
            if cleaned.lower().endswith(ext):
                cleaned = cleaned[: -len(ext)]
                break
        while ".." in cleaned:
            cleaned = cleaned.replace("..", ".")
        return cleaned.strip(". \t")

    ext = ".gif" if isinstance(raw, str) and raw.strip().lower().endswith(".gif") else ".png"
    stem = _clean_stem(raw)
    if not stem:
        stem = _clean_stem(default) or "sketch"

    max_stem_len = _MAX_DOWNLOAD_FILENAME_LEN - len(ext)
    if len(stem) > max_stem_len:
        stem = stem[:max_stem_len].rstrip(". ")
        if not stem:
            stem = (_clean_stem(default) or "sketch")[:max_stem_len]

    return f"{stem}{ext}"


def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def merge_chromium_flags(
    existing: str,
    *,
    platform: str = sys.platform,
    software_render: bool = False,
    keep_dcomp: bool = False,
) -> str:
    raw = (existing or "").strip()
    try:
        tokens = shlex.split(raw, posix=False) if raw else []
    except ValueError:
        tokens = raw.split() if raw else []

    if (
        platform == "win32"
        and not keep_dcomp
        and "--disable-direct-composition" not in tokens
        and "--enable-direct-composition" not in tokens
    ):
        tokens.append("--disable-direct-composition")

    if software_render:
        for flag in ("--disable-gpu", "--disable-gpu-compositing"):
            if flag not in tokens:
                tokens.append(flag)

    return " ".join(tokens)


def ensure_qtwebengine_stability_flags() -> str:
    merged = merge_chromium_flags(
        os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", ""),
        platform=sys.platform,
        software_render=_env_truthy("GAH_QT_SOFTWARE_RENDER"),
        keep_dcomp=_env_truthy("GAH_QT_KEEP_DCOMP"),
    )
    if merged:
        os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = merged
    return merged


def build_main_window(
    url: str,
    *,
    title: str = DEFAULT_WINDOW_TITLE,
    width: int = 1440,
    height: int = 900,
    on_close: Callable[[], None] | None = None,
) -> Any:
    """构建带防白屏暗色背景、导航白名单拦截与快捷键的 PySide6 主窗口。"""
    validated_url = validate_loopback_ui_url(url)
    if isinstance(width, bool) or not isinstance(width, int) or width <= 0:
        raise ValueError(f"width must be a positive integer, got {width!r}.")
    if isinstance(height, bool) or not isinstance(height, int) or height <= 0:
        raise ValueError(f"height must be a positive integer, got {height!r}.")

    ensure_qtwebengine_stability_flags()

    from PySide6.QtCore import Qt, QUrl
    from PySide6.QtGui import QAction, QColor, QIcon, QKeySequence, QPalette
    from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineSettings
    from PySide6.QtWebEngineWidgets import QWebEngineView
    from PySide6.QtWidgets import QFileDialog, QMainWindow

    class _LoopbackOnlyWebPage(QWebEnginePage):
        def acceptNavigationRequest(
            self,
            target_url: QUrl,
            nav_type: QWebEnginePage.NavigationType,
            is_main_frame: bool,
        ) -> bool:
            del nav_type, is_main_frame
            return is_allowed_loopback_navigation_url(target_url.toString())

        def createWindow(self, window_type: QWebEnginePage.WebWindowType) -> QWebEnginePage | None:
            del window_type
            return None

    class _WorkbenchMainWindow(QMainWindow):
        def __init__(self) -> None:
            super().__init__()
            self._close_lock = threading.Lock()
            self._close_invoked = False

            self.setWindowTitle(title)
            self.setMinimumSize(1100, 700)
            self.resize(width, height)

            bg_color = QColor(_WINDOW_BG_HEX)
            palette = self.palette()
            palette.setColor(QPalette.ColorRole.Window, bg_color)
            palette.setColor(QPalette.ColorRole.Base, bg_color)
            self.setPalette(palette)
            self.setStyleSheet(_DARK_CHROME_QSS)

            if _STATIC_ICON_PATH.is_file():
                self.setWindowIcon(QIcon(str(_STATIC_ICON_PATH)))

            self.web_view = QWebEngineView(self)
            self.web_page = _LoopbackOnlyWebPage(self.web_view)
            self.web_page.setBackgroundColor(bg_color)
            settings = self.web_page.settings()
            settings.setAttribute(QWebEngineSettings.WebAttribute.ScrollAnimatorEnabled, True)
            settings.setAttribute(QWebEngineSettings.WebAttribute.WebGLEnabled, True)
            settings.setAttribute(
                QWebEngineSettings.WebAttribute.Accelerated2dCanvasEnabled, True
            )
            self.web_view.setPage(self.web_page)
            profile = self.web_page.profile()
            if profile is not None:
                profile.downloadRequested.connect(self._on_download_requested)
            self.web_view.setUrl(QUrl(validated_url))
            self.setCentralWidget(self.web_view)

            self._setup_menu_and_shortcuts()
            self._dwm_applied = False

        def _on_download_requested(self, item: Any) -> None:
            if item is None:
                return
            url_str = item.url().toString() if hasattr(item, "url") else ""
            if not should_accept_loopback_download(url_str):
                item.cancel()
                return

            raw_name = item.downloadFileName() if hasattr(item, "downloadFileName") else ""
            safe_name = sanitize_download_filename(raw_name)
            raw_dir = item.downloadDirectory() if hasattr(item, "downloadDirectory") else ""
            base_dir = (
                Path(raw_dir)
                if isinstance(raw_dir, str) and raw_dir.strip()
                else Path.home()
            )
            if not base_dir.is_dir():
                base_dir = Path.home()
            default_path = base_dir / safe_name

            selected_path, _selected_filter = QFileDialog.getSaveFileName(
                self,
                "保存视觉 QA 图像",
                str(default_path),
                "图像文件 (*.png *.gif)",
            )
            if not selected_path:
                item.cancel()
                return

            chosen = Path(selected_path)
            final_name = sanitize_download_filename(chosen.name, default=safe_name)
            item.setDownloadDirectory(str(chosen.parent))
            item.setDownloadFileName(final_name)
            item.accept()

        def showEvent(self, event: Any) -> None:
            super().showEvent(event)
            if not self._dwm_applied:
                self._dwm_applied = True
                try:
                    _apply_windows_dark_titlebar(int(self.winId()))
                except Exception:
                    pass

        def _toggle_fullscreen(self) -> None:
            if self.isFullScreen():
                self.showNormal()
            else:
                self.showFullScreen()

        def _setup_menu_and_shortcuts(self) -> None:
            menu_bar = self.menuBar()
            view_menu = menu_bar.addMenu("工作台(&W)")

            reload_action = QAction("刷新页面(&R)", self)
            reload_action.setShortcuts([QKeySequence(Qt.Key.Key_F5), QKeySequence("Ctrl+R")])
            reload_action.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
            reload_action.triggered.connect(self.web_view.reload)
            view_menu.addAction(reload_action)

            fullscreen_action = QAction("切换全屏(&F)", self)
            fullscreen_action.setShortcut(QKeySequence(Qt.Key.Key_F11))
            fullscreen_action.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
            fullscreen_action.triggered.connect(self._toggle_fullscreen)
            view_menu.addAction(fullscreen_action)

            view_menu.addSeparator()

            quit_action = QAction("退出工作台(&Q)", self)
            quit_action.setShortcut(QKeySequence("Ctrl+Q"))
            quit_action.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
            quit_action.triggered.connect(self.close)
            view_menu.addAction(quit_action)

        def invoke_on_close_once(self) -> None:
            with self._close_lock:
                if self._close_invoked:
                    return
                self._close_invoked = True
            if on_close is not None:
                on_close()

        def closeEvent(self, event: Any) -> None:
            self.invoke_on_close_once()
            super().closeEvent(event)

    return _WorkbenchMainWindow()


def launch_desktop_shell(
    url: str,
    *,
    title: str = DEFAULT_WINDOW_TITLE,
    width: int = 1440,
    height: int = 900,
    on_close: Callable[[], None] | None = None,
) -> int:
    """初始化 QApplication、展示工作台主窗口并在退出时幂等执行清理回调。"""
    validated_url = validate_loopback_ui_url(url)

    close_lock = threading.Lock()
    closed = False

    def _cleanup_once() -> None:
        nonlocal closed
        with close_lock:
            if closed:
                return
            closed = True
        if on_close is not None:
            on_close()

    try:
        ensure_qtwebengine_stability_flags()
        from PySide6.QtGui import QColor, QIcon, QPalette
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is None:
            argv = sys.argv if sys.argv else ["godot-workbench"]
            app = QApplication(argv)
            app.setApplicationName("Godot Agent Harness")
            if _STATIC_ICON_PATH.is_file():
                app.setWindowIcon(QIcon(str(_STATIC_ICON_PATH)))
            palette = app.palette()
            bg_color = QColor(_WINDOW_BG_HEX)
            palette.setColor(QPalette.ColorRole.Window, bg_color)
            palette.setColor(QPalette.ColorRole.Base, bg_color)
            app.setPalette(palette)

        window = build_main_window(
            validated_url,
            title=title,
            width=width,
            height=height,
            on_close=_cleanup_once,
        )
        window.show()
        return int(app.exec())
    finally:
        _cleanup_once()


def run_embedded_desktop_app(
    workspace_root: Path | str,
    *,
    port: int = 8776,
    system_port: int = 8775,
    mode: Literal["sim", "live", "auto"] = "auto",
) -> int:
    """独立启动内嵌 Flask 线程 + PySide6 QWebEngineView 桌面壳（无外网、无实机也可运行）。"""
    import os
    from godot_harness.workbench.llm_client import WorkbenchChatEngine
    from godot_harness.workbench.runtime import WorkbenchRuntime
    from godot_harness.workbench.server import WorkbenchServer, ensure_system_tools_server
    from gah_core.readback import parse_readback_level

    resolved_readback_level = parse_readback_level(
        os.environ.get("GAH_READBACK_LEVEL"),
        default="diff",
    )
    sys_srv, sys_info = ensure_system_tools_server(workspace_root, port=system_port)
    runtime = WorkbenchRuntime(
        workspace_root,
        initial_backend=mode,
        system_tools_port=int(sys_info["port"]),
        workbench_port=port,
        readback_level=resolved_readback_level,
    )
    server = WorkbenchServer(
        port=port,
        runtime=runtime,
        chat_engine=WorkbenchChatEngine(runtime),
    )
    server.start()
    ui_url = f"http://{ALLOWED_LOOPBACK_HOST}:{server.port}/"

    def _cleanup() -> None:
        server.stop()
        if sys_srv is not None:
            sys_srv.stop()
        runtime.close()

    return launch_desktop_shell(ui_url, on_close=_cleanup)
