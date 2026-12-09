"""F-11 共享构建互斥租约（SharedBuildLease）：原子锁、死 PID 回收与持有者校验。"""

from __future__ import annotations

import argparse
import ctypes
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any, Callable

from ue_harness.models import HarnessError

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_ERROR_ACCESS_DENIED = 5

_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.Lock] = {}


def _get_path_lock(lock_path: Path) -> threading.Lock:
    key = str(lock_path.resolve())
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PATH_LOCKS[key] = lock
        return lock


def is_pid_alive(pid: int) -> bool:
    """使用 Win32 API（无 psutil 依赖）或 POSIX kill(0) 检测 PID 是否存活。"""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False

    if sys.platform == "win32" or os.name == "nt":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            err = ctypes.get_last_error()
            return err == _ERROR_ACCESS_DENIED
        try:
            exit_code = ctypes.c_ulong()
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
            return bool(ok and exit_code.value == _STILL_ACTIVE)
        finally:
            kernel32.CloseHandle(handle)

    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


class LeaseConflictError(HarnessError):
    """构建租约已被存活持有者占用时抛出。"""

    default_code = "BUILD_LEASE_CONFLICT"
    default_layer = "BuildLease"


class LeaseOwnershipError(HarnessError):
    """非锁持有者尝试释放构建租约时抛出。"""

    default_code = "BUILD_LEASE_NOT_OWNER"
    default_layer = "BuildLease"


@dataclass
class LeaseHolderInfo:
    """当前持有构建租约的进程与所有者元信息。"""

    owner: str
    pid: int
    timestamp: float
    acquired_at_utc: str = ""
    lease_path: str = ""

    def __getitem__(self, key: str) -> Any:
        if key in ("owner", "pid", "timestamp", "acquired_at_utc", "lease_path"):
            return getattr(self, key)
        raise KeyError(key)

    def get(self, key: str, default: Any = None) -> Any:
        try:
            return self[key]
        except KeyError:
            return default

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class LeaseHandle:
    """支持直接布尔判定与 `with` 上下文管理的租约句柄。"""

    def __init__(self, lease: SharedBuildLease, info: LeaseHolderInfo) -> None:
        self._lease = lease
        self.info = info
        self._released = False

    @property
    def owner(self) -> str:
        return self.info.owner

    @property
    def pid(self) -> int:
        return self.info.pid

    @property
    def timestamp(self) -> float:
        return self.info.timestamp

    @property
    def acquired_at_utc(self) -> str:
        return self.info.acquired_at_utc

    @property
    def lease_path(self) -> str:
        return self.info.lease_path

    def __getitem__(self, key: str) -> Any:
        return self.info[key]

    def __bool__(self) -> bool:
        return True

    def __enter__(self) -> LeaseHolderInfo:
        return self.info

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.release()

    def release(self) -> bool:
        if self._released:
            return False
        self._released = True
        try:
            return self._lease.release(owner=self.info.owner)
        except LeaseOwnershipError:
            return False


class SharedBuildLease:
    """基于原子 lock 文件与死 PID 回收的单机独占构建租约。"""

    def __init__(
        self,
        lease_dir: Path | str | None = None,
        lock_path: Path | str | None = None,
        lease_path: Path | str | None = None,
        workspace_root: Path | str | None = None,
        owner: str = "default",
        ttl_s: float | None = None,
        pid_checker: Callable[[int], bool] | None = None,
    ) -> None:
        if lock_path is not None:
            resolved = Path(lock_path)
        elif lease_path is not None:
            resolved = Path(lease_path)
        elif lease_dir is not None:
            resolved = Path(lease_dir) / "shared_build.lease.json"
        elif workspace_root is not None:
            resolved = Path(workspace_root) / ".harness" / "state" / "shared_build.lease.json"
        else:
            resolved = Path(".harness/state/shared_build.lease.json")

        self.lock_path: Path = resolved
        self.lease_path: Path = resolved
        self.lease_dir: Path = resolved.parent
        self.owner: str = owner
        if ttl_s is not None:
            if isinstance(ttl_s, bool) or not isinstance(ttl_s, (int, float)):
                raise ValueError(f"ttl_s must be a finite number > 0, got {ttl_s!r}")
            try:
                validated_ttl = float(ttl_s)
            except OverflowError as exc:
                raise ValueError(f"ttl_s overflows float, got {ttl_s!r}") from exc
            if not math.isfinite(validated_ttl) or validated_ttl <= 0.0:
                raise ValueError(f"ttl_s must be finite and > 0, got {validated_ttl!r}")
            self.ttl_s: float | None = validated_ttl
        else:
            self.ttl_s = None
        self._pid_checker: Callable[[int], bool] = pid_checker or is_pid_alive
        self._path_lock: threading.Lock = _get_path_lock(resolved)
        self._held_owner: str | None = None

    def _read_holder_unlocked(self) -> LeaseHolderInfo | None:
        if not self.lock_path.is_file():
            return None
        try:
            raw = self.lock_path.read_text(encoding="utf-8")
            if not raw.strip():
                return None
            data = json.loads(raw)
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(data, dict):
            return None
        pid_val = data.get("pid")
        if isinstance(pid_val, bool) or not isinstance(pid_val, int):
            return None
        raw_ts = data.get("timestamp", 0.0)
        if isinstance(raw_ts, bool):
            return None
        try:
            ts_val = float(raw_ts)
        except (ValueError, TypeError, OverflowError):
            return None
        if not math.isfinite(ts_val):
            return None
        return LeaseHolderInfo(
            owner=str(data.get("owner", "")),
            pid=pid_val,
            timestamp=ts_val,
            acquired_at_utc=str(data.get("acquired_at_utc", "")),
            lease_path=str(self.lock_path),
        )

    def _is_holder_stale(self, holder: LeaseHolderInfo | None) -> bool:
        if holder is None:
            return True
        if not self._pid_checker(holder.pid):
            return True
        if self.ttl_s is not None and (time.time() - holder.timestamp) > self.ttl_s:
            return True
        return False

    def current_holder(self) -> LeaseHolderInfo | None:
        with self._path_lock:
            return self._read_holder_unlocked()

    def is_locked(self) -> bool:
        with self._path_lock:
            holder = self._read_holder_unlocked()
            if holder is None:
                return False
            return not self._is_holder_stale(holder)

    def acquire(
        self,
        owner: str | None = None,
        pid: int | None = None,
        timeout_s: float = 30.0,
        non_blocking: bool = False,
    ) -> LeaseHandle:
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)):
            raise ValueError(f"timeout_s must be a finite number >= 0, got {timeout_s!r}")
        try:
            eff_timeout = float(timeout_s)
        except OverflowError as exc:
            raise ValueError(f"timeout_s overflows float, got {timeout_s!r}") from exc
        if not math.isfinite(eff_timeout) or eff_timeout < 0.0:
            raise ValueError(f"timeout_s must be finite and >= 0, got {eff_timeout!r}")

        eff_owner = owner if owner is not None else self.owner
        eff_pid = int(pid if pid is not None else os.getpid())
        deadline = time.monotonic() + (0.0 if non_blocking else eff_timeout)

        while True:
            holder_snapshot: LeaseHolderInfo | None = None
            with self._path_lock:
                self.lock_path.parent.mkdir(parents=True, exist_ok=True)
                now = time.time()
                utc_str = datetime.now(timezone.utc).isoformat()
                info = LeaseHolderInfo(
                    owner=eff_owner,
                    pid=eff_pid,
                    timestamp=now,
                    acquired_at_utc=utc_str,
                    lease_path=str(self.lock_path),
                )
                payload = json.dumps(
                    {
                        "owner": info.owner,
                        "pid": info.pid,
                        "timestamp": info.timestamp,
                        "acquired_at_utc": info.acquired_at_utc,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                try:
                    fd = os.open(
                        str(self.lock_path),
                        os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                    )
                except FileExistsError:
                    holder_snapshot = self._read_holder_unlocked()
                    if self._is_holder_stale(holder_snapshot):
                        try:
                            self.lock_path.unlink(missing_ok=True)
                            continue
                        except OSError:
                            pass
                else:
                    try:
                        os.write(fd, payload.encode("utf-8"))
                    finally:
                        os.close(fd)
                    self._held_owner = eff_owner
                    return LeaseHandle(self, info)

            remaining = deadline - time.monotonic()
            if non_blocking or remaining <= 0.0:
                holder_desc = (
                    f"owner={holder_snapshot.owner!r}, pid={holder_snapshot.pid}"
                    if holder_snapshot is not None
                    else "unknown active holder"
                )
                raise LeaseConflictError(
                    f"SharedBuildLease conflict at '{self.lock_path}': held by {holder_desc}.",
                    details={
                        "lease_path": str(self.lock_path),
                        "requested_owner": eff_owner,
                        "holder": holder_snapshot.to_dict() if holder_snapshot else None,
                    },
                )
            time.sleep(min(0.05, max(0.005, remaining)))

    def release(self, owner: str | None = None, force: bool = False) -> bool:
        with self._path_lock:
            if not self.lock_path.exists():
                self._held_owner = None
                return False

            holder = self._read_holder_unlocked()
            eff_owner = owner if owner is not None else self._held_owner
            if not force and holder is not None:
                if eff_owner is None or holder.owner != eff_owner:
                    raise LeaseOwnershipError(
                        f"Cannot release lease held by '{holder.owner}' as '{eff_owner}'.",
                        details={
                            "lease_path": str(self.lock_path),
                            "holder_owner": holder.owner,
                            "caller_owner": eff_owner,
                        },
                    )

            self.lock_path.unlink(missing_ok=True)
            if force or holder is None or self._held_owner == holder.owner:
                self._held_owner = None
            return True

    def __enter__(self) -> LeaseHolderInfo:
        handle = self.acquire(owner=self.owner)
        return handle.info

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        if self._held_owner is not None:
            try:
                self.release(owner=self._held_owner)
            except LeaseOwnershipError:
                pass


BuildLease = SharedBuildLease


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage UE5 SharedBuildLease.")
    sub = parser.add_subparsers(dest="command", required=True)

    for cmd_name in ("acquire", "release", "status"):
        sp = sub.add_parser(cmd_name)
        sp.add_argument("--lease-dir", default=None)
        sp.add_argument("--lock-path", default=None)
        sp.add_argument("--owner", default="cli")
        sp.add_argument("--pid", type=int, default=os.getpid())
        sp.add_argument("--timeout", type=float, default=30.0)
        sp.add_argument("--non-blocking", action="store_true")
        sp.add_argument("--force", action="store_true")

    args = parser.parse_args(argv)
    lease = SharedBuildLease(
        lease_dir=args.lease_dir,
        lock_path=args.lock_path,
        owner=args.owner,
    )

    if args.command == "acquire":
        try:
            handle = lease.acquire(
                owner=args.owner,
                pid=args.pid,
                timeout_s=args.timeout,
                non_blocking=args.non_blocking,
            )
            print(json.dumps({"acquired": True, "holder": handle.info.to_dict()}, ensure_ascii=False))
            return 0
        except LeaseConflictError as exc:
            print(json.dumps({"acquired": False, "error": str(exc)}, ensure_ascii=False))
            return 1

    if args.command == "release":
        try:
            released = lease.release(owner=args.owner, force=args.force)
            print(json.dumps({"released": released}, ensure_ascii=False))
            return 0 if released else 1
        except LeaseOwnershipError as exc:
            print(json.dumps({"released": False, "error": str(exc)}, ensure_ascii=False))
            return 2

    holder = lease.current_holder()
    print(
        json.dumps(
            {
                "locked": lease.is_locked(),
                "lease_path": str(lease.lock_path),
                "holder": holder.to_dict() if holder else None,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
