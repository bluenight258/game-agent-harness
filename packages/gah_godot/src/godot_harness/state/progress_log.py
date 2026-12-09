"""只追加 JSON Lines 会话交接日志与冷重置恢复快照构建器。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
from typing import Any, Literal
import weakref

from godot_harness.models import ProgressLogCorruptedError, ProgressLogError
from godot_harness.state.task_store import TaskStore

VALID_PROGRESS_EVENTS: tuple[str, ...] = (
    "session_start",
    "step",
    "milestone",
    "error",
    "escalation",
    "handoff",
    "cold_reset",
)

_LOCK_REGISTRY_GUARD = threading.Lock()
_PROGRESS_LOG_LOCKS: weakref.WeakValueDictionary[Path, threading.RLock] = (
    weakref.WeakValueDictionary()
)


def _get_progress_log_lock(state_dir: Path) -> threading.RLock:
    resolved = state_dir.resolve()
    with _LOCK_REGISTRY_GUARD:
        lock = _PROGRESS_LOG_LOCKS.get(resolved)
        if lock is None:
            lock = threading.RLock()
            _PROGRESS_LOG_LOCKS[resolved] = lock
        return lock


@dataclass(frozen=True)
class ProgressLogEntry:
    """单条结构化进度交接事件。"""

    seq: int
    timestamp: str
    session_id: str
    event_type: Literal[
        "session_start",
        "step",
        "milestone",
        "error",
        "escalation",
        "handoff",
        "cold_reset",
    ]
    milestone: str
    summary: str
    task_id: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "timestamp": self.timestamp,
            "session_id": self.session_id,
            "event_type": self.event_type,
            "milestone": self.milestone,
            "summary": self.summary,
            "task_id": self.task_id,
            "details": dict(self.details),
        }


class ProgressLog:
    """`.harness/state/progress.log` 只追加单调事件日志与冷重置摘要引擎。"""

    def __init__(self, state_dir: Path | str) -> None:
        self.state_dir = Path(state_dir)
        self._lock = _get_progress_log_lock(self.state_dir)

    @property
    def log_path(self) -> Path:
        return self.state_dir / "progress.log"

    def read_all(self) -> list[ProgressLogEntry]:
        """解析全部日志行并严格校验 JSON 格式与 seq 连续递增（1..N）。"""
        with self._lock:
            if not self.log_path.exists():
                return []

            raw_text = self.log_path.read_text(encoding="utf-8")
            if not raw_text:
                return []

            raw_lines = (
                raw_text[:-1].split("\n")
                if raw_text.endswith("\n")
                else raw_text.split("\n")
            )
            lines = [line[:-1] if line.endswith("\r") else line for line in raw_lines]
            entries: list[ProgressLogEntry] = []

            for expected_seq, line in enumerate(lines, start=1):
                if not line.strip():
                    raise ProgressLogCorruptedError(
                        f"Blank/corrupted line at record {expected_seq} in progress.log."
                    )
                try:
                    obj = json.loads(line)
                except Exception as exc:
                    raise ProgressLogCorruptedError(
                        f"Invalid JSON at line {expected_seq} in progress.log: {exc}"
                    ) from exc

                if not isinstance(obj, dict):
                    raise ProgressLogCorruptedError(
                        f"Line {expected_seq} in progress.log must be a JSON object."
                    )

                seq_val = obj.get("seq")
                if (
                    isinstance(seq_val, bool)
                    or not isinstance(seq_val, int)
                    or seq_val != expected_seq
                ):
                    raise ProgressLogCorruptedError(
                        f"Sequence gap/mismatch at line {expected_seq}: expected seq={expected_seq}, got {seq_val!r}."
                    )

                event_type = obj.get("event_type")
                if event_type not in VALID_PROGRESS_EVENTS:
                    raise ProgressLogCorruptedError(
                        f"Invalid event_type {event_type!r} at seq={expected_seq}."
                    )

                summary = obj.get("summary")
                if not isinstance(summary, str) or not summary.strip():
                    raise ProgressLogCorruptedError(
                        f"Empty summary at seq={expected_seq}."
                    )

                session_id = obj.get("session_id")
                milestone = obj.get("milestone")
                timestamp = obj.get("timestamp")
                if not all(
                    isinstance(v, str) and v for v in (session_id, milestone, timestamp)
                ):
                    raise ProgressLogCorruptedError(
                        f"Missing required metadata strings at seq={expected_seq}."
                    )

                details = obj.get("details", {})
                if not isinstance(details, dict):
                    raise ProgressLogCorruptedError(
                        f"Invalid details dict at seq={expected_seq}."
                    )

                entries.append(
                    ProgressLogEntry(
                        seq=expected_seq,
                        timestamp=timestamp,
                        session_id=session_id,
                        event_type=event_type,
                        milestone=milestone,
                        summary=summary,
                        task_id=obj.get("task_id"),
                        details=dict(details),
                    )
                )

            return entries

    def append(
        self,
        session_id: str,
        event_type: Literal[
            "session_start",
            "step",
            "milestone",
            "error",
            "escalation",
            "handoff",
            "cold_reset",
        ],
        milestone: str,
        summary: str,
        task_id: str | None = None,
        details: dict[str, Any] | None = None,
        timestamp: str | None = None,
    ) -> ProgressLogEntry:
        """只追加一条日志记录并 fsync 落盘。"""
        with self._lock:
            if event_type not in VALID_PROGRESS_EVENTS:
                raise ProgressLogError(
                    f"Invalid event_type '{event_type}'; expected one of {VALID_PROGRESS_EVENTS}."
                )
            if not isinstance(summary, str) or not summary.strip():
                raise ProgressLogError("ProgressLogEntry summary must be non-empty.")
            if not isinstance(session_id, str) or not session_id.strip():
                raise ProgressLogError("ProgressLogEntry session_id must be non-empty.")
            if not isinstance(milestone, str) or not milestone.strip():
                raise ProgressLogError("ProgressLogEntry milestone must be non-empty.")

            existing = self.read_all()
            next_seq = len(existing) + 1
            ts = timestamp or datetime.now(timezone.utc).isoformat()
            entry = ProgressLogEntry(
                seq=next_seq,
                timestamp=ts,
                session_id=session_id,
                event_type=event_type,
                milestone=milestone,
                summary=summary,
                task_id=task_id,
                details=dict(details or {}),
            )

            self.state_dir.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry.to_dict(), ensure_ascii=False))
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())

            return entry

    def tail(self, n: int = 10) -> list[ProgressLogEntry]:
        if isinstance(n, bool) or not isinstance(n, int):
            raise ValueError(
                f"tail 'n' must be an integer, got {n!r} ({type(n).__name__})."
            )
        with self._lock:
            if n <= 0:
                return []
            entries = self.read_all()
            return entries[-n:]

    def latest_handoff(self) -> ProgressLogEntry | None:
        with self._lock:
            entries = self.read_all()
            for entry in reversed(entries):
                if entry.event_type == "handoff":
                    return entry
            return None

    def build_recovery_snapshot(
        self, task_store: TaskStore | None = None, recent_limit: int = 5
    ) -> dict[str, Any]:
        """构建跨会话冷重置所需的压缩恢复快照。"""
        if isinstance(recent_limit, bool) or not isinstance(recent_limit, int):
            raise ValueError(
                f"recent_limit must be an integer, got {recent_limit!r} ({type(recent_limit).__name__})."
            )
        with self._lock:
            entries = self.read_all()
            last_entry = entries[-1].to_dict() if entries else None
            last_handoff = self.latest_handoff()
            recent = (
                [e.to_dict() for e in entries[-recent_limit:]]
                if recent_limit > 0
                else []
            )

            tasks_summary: dict[str, Any] | None = None
            if task_store is not None:
                tasks = task_store.load()
                by_status: dict[str, int] = {
                    "pending": 0,
                    "in_progress": 0,
                    "done": 0,
                    "blocked": 0,
                }
                next_pending_id: str | None = None
                for task in tasks:
                    by_status[task.status] = by_status.get(task.status, 0) + 1
                    if next_pending_id is None and task.status in (
                        "pending",
                        "in_progress",
                    ):
                        next_pending_id = task.id
                tasks_summary = {
                    "total": len(tasks),
                    "by_status": by_status,
                    "next_pending_id": next_pending_id,
                }

            return {
                "log_count": len(entries),
                "last_entry": last_entry,
                "last_handoff": last_handoff.to_dict() if last_handoff else None,
                "recent_entries": recent,
                "tasks_summary": tasks_summary,
            }
