"""F-12 500 行线程安全内存日志环（LogRing）与 UE 严重级别过滤查询。"""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import re
import threading
from typing import Any, Sequence

VALID_UE_SEVERITIES: frozenset[str] = frozenset(
    {
        "VeryVerbose",
        "Verbose",
        "Log",
        "Display",
        "Warning",
        "Error",
        "Fatal",
    }
)

_SEVERITY_LOOKUP: dict[str, str] = {s.lower(): s for s in VALID_UE_SEVERITIES}
_UE_LOG_LINE_RE = re.compile(
    r"^(?:\[(?P<ts>[^\]]+)\]\s*)?(?P<category>[A-Za-z0-9_.\-]+)\s*:\s*(?:(?P<severity>VeryVerbose|Verbose|Log|Display|Warning|Error|Fatal)\s*:\s*)?(?P<message>.*)$",
    re.IGNORECASE,
)


def _normalize_severity(raw: str, *, strict: bool = True) -> str:
    canonical = _SEVERITY_LOOKUP.get(str(raw).strip().lower())
    if canonical is None:
        if strict:
            raise ValueError(
                f"Invalid UE log severity {raw!r}; expected one of {sorted(VALID_UE_SEVERITIES)}."
            )
        return str(raw).strip() or "Display"
    return canonical


@dataclass(frozen=True, slots=True)
class LogEntry:
    """日志环中的单条结构化 UE 日志记录。"""

    seq: int
    timestamp: str
    category: str
    severity: str
    message: str

    @property
    def ts(self) -> str:
        return self.timestamp

    def __getitem__(self, key: str) -> Any:
        if key in ("seq", "timestamp", "ts", "category", "severity", "message"):
            return getattr(self, key)
        raise KeyError(key)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class LogRing:
    """线程安全、固定容量（默认 500 行）的 FIFO 内存日志环。"""

    def __init__(self, capacity: int = 500, *, max_lines: int | None = None) -> None:
        effective_cap = max_lines if max_lines is not None else capacity
        if isinstance(effective_cap, bool) or not isinstance(effective_cap, int) or effective_cap < 1:
            raise ValueError(f"LogRing capacity must be >= 1, got {effective_cap!r}")
        self.capacity: int = effective_cap
        self._lock = threading.RLock()
        self._entries: deque[LogEntry] = deque(maxlen=effective_cap)
        self._seq: int = 0

    def append(
        self,
        category: str = "LogGeneral",
        severity: str = "Display",
        message: str | bytes = "",
        *,
        timestamp: str | None = None,
    ) -> LogEntry:
        if isinstance(message, bytes):
            msg_text = message.decode("utf-8", errors="replace")
        else:
            msg_text = str(message)
        norm_sev = _normalize_severity(severity, strict=False)
        ts_val = timestamp or datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._seq += 1
            entry = LogEntry(
                seq=self._seq,
                timestamp=ts_val,
                category=str(category or "LogGeneral"),
                severity=norm_sev,
                message=msg_text,
            )
            self._entries.append(entry)
            return entry

    def push(
        self,
        category: str = "LogGeneral",
        severity: str = "Display",
        message: str | bytes = "",
        *,
        timestamp: str | None = None,
    ) -> LogEntry:
        return self.append(
            category=category,
            severity=severity,
            message=message,
            timestamp=timestamp,
        )

    def record(
        self,
        category: str = "LogGeneral",
        severity: str = "Display",
        message: str | bytes = "",
        *,
        timestamp: str | None = None,
    ) -> LogEntry:
        return self.append(
            category=category,
            severity=severity,
            message=message,
            timestamp=timestamp,
        )

    def append_raw(self, raw_line: bytes | str) -> LogEntry:
        if isinstance(raw_line, bytes):
            text = raw_line.decode("utf-8", errors="replace")
        else:
            text = str(raw_line)
        text = text.replace("\x00", "").rstrip("\r\n")

        # 剥离前导替换字符以识别真实 Category: Severity: 消息
        probe = text.lstrip("\ufffd ").strip()
        match = _UE_LOG_LINE_RE.match(probe)
        if match:
            category = match.group("category") or "LogGeneral"
            sev_raw = match.group("severity") or "Display"
            msg = match.group("message") or ""
            return self.append(category=category, severity=sev_raw, message=msg)

        return self.append(category="LogRaw", severity="Display", message=text)

    def query(
        self,
        *,
        category: str | None = None,
        severity: str | Sequence[str] | None = None,
        severities: Sequence[str] | None = None,
        limit: int | None = None,
    ) -> list[LogEntry]:
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int)):
            raise ValueError(f"LogRing query limit must be an int or None, got {limit!r}")
        allowed_severities: set[str] | None = None
        requested: list[str] = []
        if severity is not None:
            if isinstance(severity, str):
                requested.append(severity)
            else:
                requested.extend(str(s) for s in severity)
        if severities is not None:
            if isinstance(severities, str):
                requested.append(severities)
            else:
                requested.extend(str(s) for s in severities)

        if requested:
            allowed_severities = {
                _normalize_severity(item, strict=True) for item in requested
            }

        with self._lock:
            snapshot = list(self._entries)

        if category is not None:
            snapshot = [e for e in snapshot if e.category == category]
        if allowed_severities is not None:
            snapshot = [e for e in snapshot if e.severity in allowed_severities]
        if limit is not None:
            if limit <= 0:
                return []
            snapshot = snapshot[-limit:]
        return snapshot

    def filter(
        self,
        *,
        category: str | None = None,
        severity: str | Sequence[str] | None = None,
        severities: Sequence[str] | None = None,
        limit: int | None = None,
    ) -> list[LogEntry]:
        return self.query(
            category=category,
            severity=severity,
            severities=severities,
            limit=limit,
        )

    def get_entries(
        self,
        *,
        category: str | None = None,
        severity: str | Sequence[str] | None = None,
        severities: Sequence[str] | None = None,
        limit: int | None = None,
    ) -> list[LogEntry]:
        return self.query(
            category=category,
            severity=severity,
            severities=severities,
            limit=limit,
        )

    def tail(self, n: int = 50) -> list[LogEntry]:
        return self.query(limit=n)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


LogRingBuffer = LogRing
MemoryLogRing = LogRing
