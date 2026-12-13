"""Godot 4.x 可执行文件自动探测、四态权限分类与进程树清理工具。"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
import errno
import os
from pathlib import Path
import shutil
import subprocess
from typing import Any, Literal

ProbeStatus = Literal["available", "not_found", "permission_denied", "unhealthy"]

DEFAULT_PATH_NAMES: tuple[str, ...] = (
    "godot4",
    "godot4_console",
    "godot",
    "godot-mono",
    "Godot_v4.6.1-stable_mono_win64_console.exe",
    "Godot_v4.6.1-stable_mono_win64.exe",
)


def _windows_candidates(drive_root: Path) -> Iterator[Path]:
    """Check installed and portable Windows builds, preferring console binaries."""
    locations = []
    if base := os.environ.get("ProgramFiles"):
        locations.append(Path(base) / "Godot")
    if base := os.environ.get("LOCALAPPDATA"):
        locations.append(Path(base) / "Programs" / "Godot")
    locations.extend(drive_root.glob("Godot_v4.*-stable*"))
    for directory in locations:
        for pattern in ("Godot_v4.*_console.exe", "Godot_v4.*.exe", "Godot.exe"):
            yield from directory.glob(pattern)


_PERMISSION_ERRNOS: frozenset[int] = frozenset(
    code
    for code in (getattr(errno, "EACCES", None), getattr(errno, "EPERM", None))
    if code is not None
)


@dataclass(frozen=True)
class GodotProbeResult:
    """Godot 4.x 可执行文件探测结果。"""

    status: ProbeStatus
    binary_path: str | None = None
    version: str | None = None
    checked_candidates: tuple[str, ...] = ()
    error: str | None = None

    @property
    def available(self) -> bool:
        return self.status == "available"


def _is_permission_oserror(exc: BaseException) -> bool:
    if isinstance(exc, PermissionError):
        return True
    if isinstance(exc, OSError):
        if getattr(exc, "errno", None) in _PERMISSION_ERRNOS:
            return True
        if getattr(exc, "winerror", None) == 5:
            return True
        if "access is denied" in str(exc).lower() or "permission denied" in str(exc).lower():
            return True
    return False


def _probe_single_candidate(
    candidate: str,
    *,
    timeout_s: float = 5.0,
    runner: Callable[..., Any] | None = None,
) -> tuple[ProbeStatus, str | None, str | None]:
    path_obj = Path(candidate)
    try:
        exists = path_obj.is_file()
    except PermissionError as exc:
        return "permission_denied", None, f"Permission denied accessing '{candidate}': {exc}"
    except OSError as exc:
        if _is_permission_oserror(exc):
            return "permission_denied", None, f"Permission denied accessing '{candidate}': {exc}"
        return "not_found", None, f"OS error accessing '{candidate}': {exc}"

    if not exists:
        return "not_found", None, f"Binary not found: '{candidate}'"

    run_fn = runner or subprocess.run
    try:
        proc = run_fn(
            [candidate, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
        )
    except PermissionError as exc:
        return "permission_denied", None, f"Permission denied executing '{candidate}': {exc}"
    except OSError as exc:
        if _is_permission_oserror(exc):
            return "permission_denied", None, f"Permission denied executing '{candidate}': {exc}"
        return "unhealthy", None, f"Failed to start '{candidate}': {exc}"
    except subprocess.SubprocessError as exc:
        return "unhealthy", None, f"Subprocess error probing '{candidate}': {exc}"

    returncode = getattr(proc, "returncode", 1)
    stdout = (getattr(proc, "stdout", "") or "").strip()
    stderr = (getattr(proc, "stderr", "") or "").strip()
    if returncode != 0 or not stdout:
        detail = stderr or stdout or f"exit_code={returncode}"
        return "unhealthy", None, f"Godot '--version' failed for '{candidate}': {detail}"

    first_line = stdout.splitlines()[0].strip()
    if not first_line or not first_line[0].isdigit():
        return "unhealthy", None, f"Unexpected '--version' output from '{candidate}': {first_line!r}"
    return "available", first_line, None


def probe_godot_binary(
    explicit_bin: str | Path | None = None,
    *,
    extra_candidates: Sequence[str | Path] = (),
    timeout_s: float = 5.0,
    runner: Callable[..., Any] | None = None,
) -> GodotProbeResult:
    """
    自动探测本机 Godot 4.x 可执行文件，精确区分：
    `"available"` | `"not_found"` | `"permission_denied"` | `"unhealthy"`。
    """
    if explicit_bin is None:
        explicit_bin = os.environ.get("GAH_GODOT_EXE") or os.environ.get("GODOT_EXE") or None
    if explicit_bin is not None:
        raw_explicit = str(explicit_bin).strip().strip('"')
        if not raw_explicit:
            return GodotProbeResult(
                status="not_found",
                checked_candidates=(),
                error="Empty explicit Godot binary path.",
            )
        status, version, err = _probe_single_candidate(
            raw_explicit, timeout_s=timeout_s, runner=runner
        )
        return GodotProbeResult(
            status=status,
            binary_path=raw_explicit if status == "available" else None,
            version=version,
            checked_candidates=(raw_explicit,),
            error=err,
        )

    candidates: list[str] = []
    seen: set[str] = set()

    def _add(cand: str | Path | None) -> None:
        if cand is None:
            return
        s = str(cand).strip()
        if not s:
            return
        key = os.path.normcase(s)
        if key not in seen:
            seen.add(key)
            candidates.append(s)

    _add(os.environ.get("GODOT_BIN"))
    for name in DEFAULT_PATH_NAMES:
        try:
            resolved = shutil.which(name)
        except OSError:
            resolved = None
        if resolved:
            _add(resolved)
    if os.name == "nt":
        for win_cand in _windows_candidates(Path(Path(__file__).resolve().anchor)):
            _add(win_cand)
    for extra in extra_candidates:
        _add(extra)

    checked: list[str] = []
    statuses: list[tuple[ProbeStatus, str, str | None]] = []
    for cand in candidates:
        checked.append(cand)
        status, version, err = _probe_single_candidate(
            cand, timeout_s=timeout_s, runner=runner
        )
        if status == "available":
            return GodotProbeResult(
                status="available",
                binary_path=cand,
                version=version,
                checked_candidates=tuple(checked),
                error=None,
            )
        statuses.append((status, cand, err))

    for preferred in ("unhealthy", "permission_denied", "not_found"):
        for status, cand, err in statuses:
            if status == preferred:
                return GodotProbeResult(
                    status=preferred,
                    binary_path=None,
                    version=None,
                    checked_candidates=tuple(checked),
                    error=err,
                )

    return GodotProbeResult(
        status="not_found",
        checked_candidates=tuple(checked),
        error="No Godot 4.x binary candidates found.",
    )


def terminate_process_tree(
    proc: subprocess.Popen[Any] | None,
    *,
    wait_s: float = 3.0,
) -> None:
    """安全终止子进程及其衍生进程树（terminate -> wait -> kill / taskkill /T /F）。"""
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
    except Exception:
        return

    try:
        proc.terminate()
    except OSError:
        pass

    try:
        proc.wait(timeout=max(0.1, float(wait_s)))
        return
    except subprocess.TimeoutExpired:
        pass
    except OSError:
        pass

    if os.name == "nt" and getattr(proc, "pid", None):
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                timeout=3.0,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass

    try:
        proc.kill()
    except OSError:
        pass

    try:
        proc.wait(timeout=2.0)
    except (OSError, subprocess.SubprocessError):
        pass
