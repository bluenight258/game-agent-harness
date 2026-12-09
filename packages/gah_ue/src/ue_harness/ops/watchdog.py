"""F-12 外部进程看门狗（ProcessWatchdog）：127.0.0.1 健康探针、模态弹窗卡死超时、Saved/Logs 尾抓与重启风暴熔断。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import math
from pathlib import Path
import re
from typing import Any, Callable
import unicodedata
from urllib.parse import urlparse

import requests

from ue_harness.config import ALLOWED_LOOPBACK_HOST, BANNED_LOCAL_HOSTS, UE_CMD_EXE
from ue_harness.ops.lease import is_pid_alive
from ue_harness.ops.log_ring import LogRing


_LINKER_ERROR_RE = re.compile(
    r"\bLogLinker\b.*\b(?:Error|Fatal|Failed)\b", re.IGNORECASE
)
_STARTUP_MAP_FAIL_RE = re.compile(
    r"Failed to load startup map|BrokenStartup|\bLog(?:Load|Linker)\b.*\b(?:Error|Fatal|Failed)\b",
    re.IGNORECASE,
)


def _validate_loopback_health_url(health_url: str) -> str:
    if not isinstance(health_url, str):
        raise ValueError(f"health_url must be a string, got {type(health_url).__name__}.")
    if any(
        ord(ch) < 32
        or ord(ch) == 127
        or unicodedata.category(ch) in {"Cc", "Cf", "Zl", "Zp"}
        for ch in health_url
    ):
        raise ValueError(
            f"health_url contains forbidden control or format characters in {health_url!r}."
        )
    cleaned = health_url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(
            f"Invalid health_url scheme {parsed.scheme!r}; expected 'http' or 'https'."
        )
    if "\\" in parsed.netloc or "@" in parsed.netloc:
        raise ValueError(
            f"health_url contains forbidden authority userinfo or backslash in {health_url!r}."
        )
    host = (parsed.hostname or "").strip().lower()
    if host in BANNED_LOCAL_HOSTS or host != ALLOWED_LOOPBACK_HOST:
        raise ValueError(
            f"health_url host must be strictly '{ALLOWED_LOOPBACK_HOST}', got {parsed.hostname!r}."
        )
    netloc_hp = parsed.netloc
    if not netloc_hp.startswith("[") and netloc_hp.count(":") > 1:
        raise ValueError(
            f"health_url has malformed host:port authority in {health_url!r}."
        )
    raw_port: str | None = None
    if netloc_hp.startswith("["):
        if "]:" in netloc_hp:
            raw_port = netloc_hp.rsplit("]:", 1)[1]
    elif ":" in netloc_hp:
        raw_port = netloc_hp.rsplit(":", 1)[1]
    if raw_port is not None and (
        not raw_port.isascii()
        or not raw_port.isdigit()
        or not (1 <= int(raw_port) <= 65535)
    ):
        raise ValueError(
            f"health_url has invalid port {raw_port!r}; expected integer in 1..65535."
        )
    return cleaned


@dataclass
class WatchdogStatus:
    """看门狗单次探活或崩溃恢复状态结果。"""

    healthy: bool
    crashed: bool = False
    stalled: bool = False
    escalated: bool = False
    restart_storm_blocked: bool = False
    halted: bool = False
    returncode: int | None = None
    reason: str = ""
    diagnostic: str = ""
    log_tail: list[str] = field(default_factory=list)
    last_linker_error: str | None = None
    last_blueprint_error: str | None = None
    relaunch_command: list[str] | None = None
    restart_count: int = 0
    startup_map_failed: bool = False

    @property
    def alive(self) -> bool:
        return self.healthy

    @property
    def ok(self) -> bool:
        return self.healthy

    @property
    def crash_detected(self) -> bool:
        return self.crashed

    @property
    def tail(self) -> list[str]:
        return self.log_tail

    @property
    def command(self) -> list[str] | None:
        return self.relaunch_command

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ProcessWatchdog:
    """UE5 编辑器外部看门狗：健康探针、崩溃日志尾部捕获与重启风暴阈值保护。"""

    def __init__(
        self,
        *,
        workspace_root: Path | str | None = None,
        project_root: Path | str | None = None,
        uproject_path: Path | str | None = None,
        saved_logs_dir: Path | str | None = None,
        log_dir: Path | str | None = None,
        health_url: str = "http://127.0.0.1:8000/health",
        is_process_alive: Callable[[], bool] | None = None,
        exit_code_provider: Callable[[], int | None] | None = None,
        relaunch_fn: Callable[[list[str]], Any] | None = None,
        probe_timeout_s: float = 2.0,
        health_timeout_s: float | None = None,
        max_restarts: int = 3,
        unreal_editor_cmd: Path | str = UE_CMD_EXE,
        log_ring: LogRing | None = None,
        pid: int | None = None,
    ) -> None:
        self.health_url = _validate_loopback_health_url(health_url)
        root = Path(workspace_root or project_root or ".")
        self.workspace_root = root
        self.uproject_path = (
            Path(uproject_path)
            if uproject_path is not None
            else root / "HarnessSandbox.uproject"
        )
        if saved_logs_dir is not None:
            self.saved_logs_dir = Path(saved_logs_dir)
        elif log_dir is not None:
            self.saved_logs_dir = Path(log_dir)
        else:
            self.saved_logs_dir = root / "Saved" / "Logs"

        self.unreal_editor_cmd = str(unreal_editor_cmd)
        self.pid = pid
        if is_process_alive is not None:
            self._is_process_alive = is_process_alive
        elif pid is not None:
            self._is_process_alive = lambda: is_pid_alive(pid)
        else:
            self._is_process_alive = lambda: True

        self.exit_code_provider = exit_code_provider
        self.relaunch_fn = relaunch_fn
        raw_timeout = health_timeout_s if health_timeout_s is not None else probe_timeout_s
        if isinstance(raw_timeout, bool) or not isinstance(raw_timeout, (int, float)):
            raise ValueError(
                f"probe_timeout_s must be a finite number > 0, got {raw_timeout!r}"
            )
        try:
            self.probe_timeout_s = float(raw_timeout)
        except OverflowError as exc:
            raise ValueError(
                f"probe_timeout_s overflows float, got {raw_timeout!r}"
            ) from exc
        if not math.isfinite(self.probe_timeout_s) or self.probe_timeout_s <= 0.0:
            raise ValueError(
                f"probe_timeout_s must be finite and > 0, got {self.probe_timeout_s!r}"
            )
        if isinstance(max_restarts, bool) or not isinstance(max_restarts, int) or max_restarts < 0:
            raise ValueError(f"max_restarts must be >= 0, got {max_restarts!r}")
        if pid is not None and (isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0):
            raise ValueError(f"pid must be a positive integer or None, got {pid!r}")
        self.max_restarts = max_restarts
        self.log_ring = log_ring
        self._restart_count = 0

    def capture_log_tail(self, max_lines: int = 100) -> list[str]:
        if isinstance(max_lines, bool) or not isinstance(max_lines, int):
            raise ValueError(
                f"max_lines must be an integer, got {max_lines!r} ({type(max_lines).__name__})."
            )
        if max_lines <= 0 or not self.saved_logs_dir.is_dir():
            return []
        log_files = sorted(
            self.saved_logs_dir.glob("*.log"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if not log_files:
            return []
        latest = log_files[0]
        try:
            if latest.stat().st_size == 0:
                return []
            raw_bytes = latest.read_bytes()
        except OSError:
            return []
        if not raw_bytes:
            return []
        lines = raw_bytes.decode("utf-8", errors="replace").splitlines()
        tail = lines[-max_lines:]
        if self.log_ring is not None:
            for line in tail:
                self.log_ring.append_raw(line)
        return tail

    def build_recovery_command(
        self,
        *,
        startup_map_failed: bool = False,
        startup_crash: bool = False,
        noloadstartupmap: bool | None = None,
    ) -> list[str]:
        cmd = [
            self.unreal_editor_cmd,
            str(self.uproject_path),
            "-unattended",
            "-nopause",
            "-nosplash",
            "-log",
        ]
        use_noload = bool(
            startup_map_failed
            or startup_crash
            or (noloadstartupmap if noloadstartupmap is not None else False)
        )
        if use_noload:
            cmd.append("-noloadstartupmap")
        return cmd

    def build_launch_command(self, *, noloadstartupmap: bool = False) -> list[str]:
        return self.build_recovery_command(noloadstartupmap=noloadstartupmap)

    def check_health(self) -> WatchdogStatus:
        if not self._is_process_alive():
            return self.handle_crash(auto_recover=False)

        try:
            with requests.Session() as session:
                session.trust_env = False
                resp = session.get(self.health_url, timeout=self.probe_timeout_s)
        except requests.Timeout as exc:
            tail = self.capture_log_tail()
            msg = f"Health probe timeout after {self.probe_timeout_s}s (possible modal dialog stall): {exc}"
            return WatchdogStatus(
                healthy=False,
                stalled=True,
                reason=msg,
                diagnostic=msg,
                log_tail=tail,
                restart_count=self._restart_count,
            )
        except requests.RequestException as exc:
            tail = self.capture_log_tail()
            msg = f"Health probe connection error: {exc}"
            return WatchdogStatus(
                healthy=False,
                stalled=False,
                reason=msg,
                diagnostic=msg,
                log_tail=tail,
                restart_count=self._restart_count,
            )

        if resp.status_code >= 400:
            tail = self.capture_log_tail()
            msg = f"Health probe returned HTTP {resp.status_code}"
            return WatchdogStatus(
                healthy=False,
                stalled=False,
                reason=msg,
                diagnostic=msg,
                log_tail=tail,
                restart_count=self._restart_count,
            )

        return WatchdogStatus(
            healthy=True,
            reason="OK",
            diagnostic="OK",
            restart_count=self._restart_count,
        )

    def handle_crash(
        self,
        *,
        returncode: int | None = None,
        auto_recover: bool = True,
    ) -> WatchdogStatus:
        rc = (
            returncode
            if returncode is not None
            else (self.exit_code_provider() if self.exit_code_provider else None)
        )
        tail = self.capture_log_tail()

        last_linker_error = next(
            (line for line in reversed(tail) if _LINKER_ERROR_RE.search(line)),
            None,
        )
        last_blueprint_error = next(
            (line for line in reversed(tail) if "LogBlueprint" in line),
            None,
        )
        startup_map_failed = any(_STARTUP_MAP_FAIL_RE.search(line) for line in tail)
        cmd = self.build_recovery_command(startup_map_failed=startup_map_failed)

        if self._restart_count >= self.max_restarts:
            msg = (
                f"Restart storm cap reached ({self._restart_count}/{self.max_restarts}); "
                "halting relaunch and escalating to human."
            )
            return WatchdogStatus(
                healthy=False,
                crashed=True,
                escalated=True,
                restart_storm_blocked=True,
                halted=True,
                returncode=rc,
                reason=msg,
                diagnostic=msg,
                log_tail=tail,
                last_linker_error=last_linker_error,
                last_blueprint_error=last_blueprint_error,
                relaunch_command=cmd,
                restart_count=self._restart_count,
                startup_map_failed=startup_map_failed,
            )

        if auto_recover:
            self._restart_count += 1
            if self.relaunch_fn is not None:
                self.relaunch_fn(cmd)

        return WatchdogStatus(
            healthy=False,
            crashed=True,
            escalated=False,
            restart_storm_blocked=False,
            halted=False,
            returncode=rc,
            reason=f"Editor crash detected (returncode={rc})",
            diagnostic=last_linker_error or last_blueprint_error or f"returncode={rc}",
            log_tail=tail,
            last_linker_error=last_linker_error,
            last_blueprint_error=last_blueprint_error,
            relaunch_command=cmd,
            restart_count=self._restart_count,
            startup_map_failed=startup_map_failed,
        )

    def recover(self) -> WatchdogStatus:
        return self.handle_crash(auto_recover=True)

    def poll_once(self) -> WatchdogStatus:
        if not self._is_process_alive():
            return self.handle_crash(auto_recover=True)
        return self.check_health()

    def step(self) -> WatchdogStatus:
        return self.poll_once()


EditorWatchdog = ProcessWatchdog
Watchdog = ProcessWatchdog
