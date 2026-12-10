"""Godot Agent Harness 桌面工作台核心运行时、审批令牌管理、事件环与 Studio 编排。"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
import copy
import dataclasses
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import secrets
import socket
import tempfile
import threading
import time
from typing import Any, Literal
import uuid

import requests

from gah_core.readback import ReadbackLevel, parse_readback_level
from godot_harness.adapters.base import GodotEngineAdapter
from godot_harness.adapters.godot_live_bridge import GodotLiveBridgeAdapter
from godot_harness.adapters.godot_probe import GodotProbeResult, probe_godot_binary
from godot_harness.adapters.sim_adapter import SimGodotAdapter
from godot_harness.config import ALLOWED_LOOPBACK_HOST, HarnessConfig
from godot_harness.gateway.orchestrator import HarnessOrchestrator
from godot_harness.gateway.risk_gate import RiskGate
from godot_harness.mcp_host.tool_search import (
    CANONICAL_TOOLSETS,
    META_TOOLS,
    ToolSearchHost,
    compute_token_compression_stats,
)
from godot_harness.models import (
    HeadlessRenderingUnavailableError,
    HealthStatus,
    TaskStoreError,
    ToolCallRequest,
)
from godot_harness.state.task_store import TaskStore
from godot_harness.studio.level_sync import apply_sync_merge, sync_from_godot
from godot_harness.studio.models import (
    STUDIO_LIMITS,
    StudioValidationError,
    clean_single_line_text,
    normalize_sketch_document,
    require_safe_id,
)
from godot_harness.studio.orbit_capture import (
    ORBIT_PRESET_LABELS,
    bounds_cm_to_bounds_m,
    capture_orbit_turntable,
)
from godot_harness.studio.recipes import RECIPE_BY_ID, RECIPE_DEFINITIONS
from godot_harness.studio.studio_core import (
    BLOCK_CATEGORIES,
    BUILTIN_PROMPT_BLOCKS,
    PALETTE_2D,
    PALETTE_3D,
    PRESET_SCENES,
    SAMPLE_SKETCHES,
    SketchStore,
    compile_studio_bundle,
    execute_studio_compile,
)
from godot_harness.studio.viewport_capture import (
    capture_viewport_png,
    compute_camera_pose_2d,
    compute_camera_pose_3d,
    render_offline_2d_preview_png,
    render_offline_3d_preview_png,
    validate_viewport_png,
)
from godot_harness.transactions.tx_middleware import TransactionMiddleware
from godot_harness.workbench.tool_zh_catalog import (
    ERROR_CODES_ZH,
    annotate_error,
    annotate_meta_tool,
    annotate_toolset,
)

VALID_PROVIDERS: tuple[str, ...] = ("mock_demo", "openai_compat", "gemini")
VALID_BACKEND_MODES: tuple[str, ...] = ("sim", "live", "auto")


def _parse_strict_int(
    raw: Any,
    field_name: str,
    default: int,
    *,
    min_value: int | None = None,
    max_value: int | None = None,
) -> int:
    if raw is None:
        val = default
    elif isinstance(raw, bool):
        raise StudioValidationError(
            f"参数 '{field_name}' 必须为整数，不能为布尔值。",
            code="INVALID_PARAMS",
            details={"field": field_name, "value": raw},
        )
    elif isinstance(raw, int):
        val = raw
    elif isinstance(raw, str):
        s = raw.strip()
        if not s:
            raise StudioValidationError(
                f"参数 '{field_name}' 不能为空，必须为整数。",
                code="INVALID_PARAMS",
                details={"field": field_name, "value": raw},
            )
        try:
            val = int(s)
        except ValueError as exc:
            raise StudioValidationError(
                f"参数 '{field_name}' 必须为有效整数，收到 {raw!r}。",
                code="INVALID_PARAMS",
                details={"field": field_name, "value": raw},
            ) from exc
    else:
        raise StudioValidationError(
            f"参数 '{field_name}' 必须为整数，收到 {type(raw).__name__}。",
            code="INVALID_PARAMS",
            details={"field": field_name, "value": repr(raw)},
        )
    if min_value is not None and val < min_value:
        raise StudioValidationError(
            f"参数 '{field_name}' 不可小于 {min_value}，收到 {val}。",
            code="INVALID_PARAMS",
            details={"field": field_name, "value": val, "min": min_value},
        )
    if max_value is not None and val > max_value:
        raise StudioValidationError(
            f"参数 '{field_name}' 不可大于 {max_value}，收到 {val}。",
            code="INVALID_PARAMS",
            details={"field": field_name, "value": val, "max": max_value},
        )
    return val


def _parse_strict_float(
    raw: Any,
    field_name: str,
    default: float,
    *,
    min_value: float | None = None,
    max_value: float | None = None,
    exclusive_min: float | None = None,
) -> float:
    if raw is None:
        val = default
    elif isinstance(raw, bool):
        raise StudioValidationError(
            f"参数 '{field_name}' 必须为有限数字，不能为布尔值。",
            code="INVALID_PARAMS",
            details={"field": field_name, "value": raw},
        )
    elif isinstance(raw, (int, float)):
        val = float(raw)
    elif isinstance(raw, str):
        s = raw.strip()
        if not s:
            raise StudioValidationError(
                f"参数 '{field_name}' 不能为空，必须为有限数字。",
                code="INVALID_PARAMS",
                details={"field": field_name, "value": raw},
            )
        try:
            val = float(s)
        except ValueError as exc:
            raise StudioValidationError(
                f"参数 '{field_name}' 必须为有限数字，收到 {raw!r}。",
                code="INVALID_PARAMS",
                details={"field": field_name, "value": raw},
            ) from exc
    else:
        raise StudioValidationError(
            f"参数 '{field_name}' 必须为有限数字，收到 {type(raw).__name__}。",
            code="INVALID_PARAMS",
            details={"field": field_name, "value": repr(raw)},
        )
    if not math.isfinite(val):
        raise StudioValidationError(
            f"参数 '{field_name}' 必须为有限数值，收到 {raw!r}。",
            code="INVALID_PARAMS",
            details={"field": field_name, "value": repr(raw)},
        )
    if exclusive_min is not None and val <= exclusive_min:
        raise StudioValidationError(
            f"参数 '{field_name}' 必须大于 {exclusive_min}，收到 {val}。",
            code="INVALID_PARAMS",
            details={"field": field_name, "value": val, "exclusive_min": exclusive_min},
        )
    if min_value is not None and val < min_value:
        raise StudioValidationError(
            f"参数 '{field_name}' 不可小于 {min_value}，收到 {val}。",
            code="INVALID_PARAMS",
            details={"field": field_name, "value": val, "min": min_value},
        )
    if max_value is not None and val > max_value:
        raise StudioValidationError(
            f"参数 '{field_name}' 不可大于 {max_value}，收到 {val}。",
            code="INVALID_PARAMS",
            details={"field": field_name, "value": val, "max": max_value},
        )
    return val

_L1_ERROR_CODES: frozenset[str] = frozenset(
    {
        "INVALID_TOOL_NAME",
        "INVALID_PARAMS",
        "HIDDEN_SYSTEM_TOOL_FORBIDDEN",
        "UNKNOWN_TOOL",
        "UNKNOWN_META_TOOL",
        "INVALID_SCHEMA",
        "NON_LOOPBACK_ENDPOINT",
        "BANNED_API_OS_EXEC",
        "BANNED_PATH_ESCAPE_RES",
        "BANNED_API_PROJECT_SETTINGS",
        "BANNED_API_REFLECTION",
        "BANNED_API_DYNAMIC_EVAL",
        "DEPRECATED_GODOT3_API",
        "NON_FINITE_NUMBER",
        "GODOT_COORDINATE_VIOLATION",
    }
)
_L2B_ERROR_CODES: frozenset[str] = frozenset(
    {
        "MAX_STEPS_EXCEEDED",
        "MAX_TOKENS_EXCEEDED",
        "MAX_COST_EXCEEDED",
        "CIRCUIT_BREAKER_OPEN",
        "INVALID_TIMEOUT",
    }
)
_L2A_ERROR_CODES: frozenset[str] = frozenset(
    {
        "RISK_GATE_BLOCKED",
        "SOURCE_OUTSIDE_LOCK",
        "DESTRUCTIVE_APPROVAL_REQUIRED",
        "PLAYTEST_PERSISTENCE_BLOCKED",
        "INVALID_PATH_NUL_BYTE",
        "INVALID_PATH_CONTROL_CHAR",
    }
)
_L3_ERROR_CODES: frozenset[str] = frozenset(
    {"CONCURRENT_CALL_VIOLATION", "SERIAL_SCHEDULER_ERROR"}
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _validate_port(port: Any, label: str) -> int:
    if isinstance(port, bool) or not isinstance(port, int) or not (0 <= port <= 65535):
        raise ValueError(f"{label} must be an integer in 0..65535, got {port!r}.")
    return port


def _strip_approval_token(arguments: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(arguments, Mapping):
        return {}
    return {k: copy.deepcopy(v) for k, v in arguments.items() if k != "approval_token"}


def _compute_tool_fingerprint(
    tool_name: str, arguments: Mapping[str, Any] | None
) -> tuple[str, str]:
    norm_tool = tool_name.strip().lower() if isinstance(tool_name, str) else ""
    sanitized_args = _strip_approval_token(arguments)
    canonical_payload = json.dumps(
        {"tool_name": norm_tool, "arguments": sanitized_args},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return norm_tool, _sha256_bytes(canonical_payload)


def _make_layer_entry(
    layer_id: str,
    label: str,
    status: Literal["passed", "failed", "skipped"],
    detail: str = "",
    **extra: Any,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": layer_id,
        "label": label,
        "status": status,
        "detail": detail,
    }
    for k, v in extra.items():
        if v is not None:
            entry[k] = v
    return entry


def _derive_error_layers(
    failed_id: str,
    *,
    code: str | None = None,
    message: str | None = None,
    risk_tier: str | None = None,
    post_exec_breaker: bool = False,
) -> list[dict[str, Any]]:
    detail = f"{code}: {message}" if code and message else (code or message or "Failed")
    if failed_id == "L1":
        return [
            _make_layer_entry("L1", "L1 Schema", "failed", detail, code=code),
            _make_layer_entry("L2A", "L2A Risk", "skipped", "Blocked at L1"),
            _make_layer_entry("L2B", "L2B Budget", "skipped", "Blocked at L1"),
            _make_layer_entry("L3", "L3 Serial", "skipped", "Blocked at L1"),
            _make_layer_entry("L4", "L4 Tx/Readback", "skipped", "Blocked at L1"),
        ]
    if failed_id == "L2B":
        if post_exec_breaker:
            return [
                _make_layer_entry("L1", "L1 Schema", "passed", "Validated"),
                _make_layer_entry("L2A", "L2A Risk", "passed", f"Tier={risk_tier}", tier=risk_tier),
                _make_layer_entry("L2B", "L2B Budget", "failed", detail, code=code),
                _make_layer_entry("L3", "L3 Serial", "passed", "FIFO Main Thread"),
                _make_layer_entry("L4", "L4 Tx/Readback", "failed", "Failure tripped breaker", code=code),
            ]
        return [
            _make_layer_entry("L1", "L1 Schema", "passed", "Validated"),
            _make_layer_entry("L2A", "L2A Risk", "skipped", "Blocked at pre-exec L2B"),
            _make_layer_entry("L2B", "L2B Budget", "failed", detail, code=code),
            _make_layer_entry("L3", "L3 Serial", "skipped", "Blocked at L2B"),
            _make_layer_entry("L4", "L4 Tx/Readback", "skipped", "Blocked at L2B"),
        ]
    if failed_id == "L2A":
        return [
            _make_layer_entry("L1", "L1 Schema", "passed", "Validated"),
            _make_layer_entry("L2A", "L2A Risk", "failed", detail, code=code, tier=risk_tier),
            _make_layer_entry("L2B", "L2B Budget", "passed", "Pre-exec budget ok"),
            _make_layer_entry("L3", "L3 Serial", "skipped", "Blocked at L2A"),
            _make_layer_entry("L4", "L4 Tx/Readback", "skipped", "Blocked at L2A"),
        ]
    if failed_id == "L3":
        return [
            _make_layer_entry("L1", "L1 Schema", "passed", "Validated"),
            _make_layer_entry("L2A", "L2A Risk", "passed", f"Tier={risk_tier}", tier=risk_tier),
            _make_layer_entry("L2B", "L2B Budget", "passed", "Budget reserved"),
            _make_layer_entry("L3", "L3 Serial", "failed", detail, code=code),
            _make_layer_entry("L4", "L4 Tx/Readback", "skipped", "Blocked at L3"),
        ]
    return [
        _make_layer_entry("L1", "L1 Schema", "passed", "Validated"),
        _make_layer_entry("L2A", "L2A Risk", "passed", f"Tier={risk_tier}", tier=risk_tier),
        _make_layer_entry("L2B", "L2B Budget", "passed", "Budget checked"),
        _make_layer_entry("L3", "L3 Serial", "passed", "FIFO Main Thread"),
        _make_layer_entry("L4", "L4 Tx/Readback", "failed", detail, code=code),
    ]


def _derive_guardrail_layers(meta_name: str, result: Mapping[str, Any]) -> list[dict[str, Any]]:
    """根据 ToolSearchHost 返回结果推导五层安全护栏轨迹。"""
    success = bool(result.get("success", False))
    error = result.get("error")
    err_dict = error if isinstance(error, Mapping) else {}
    err_layer = err_dict.get("layer")
    err_code = err_dict.get("code")
    err_msg = err_dict.get("message") or (str(error) if isinstance(error, str) else None)
    risk_tier = result.get("risk_tier")
    if risk_tier is None and isinstance(err_dict.get("details"), Mapping):
        risk_tier = err_dict["details"].get("risk_tier")
    if risk_tier is not None and not isinstance(risk_tier, str):
        risk_tier = str(risk_tier)

    is_discovery = meta_name in ("list_toolsets", "describe_toolsets", "describe_tools")
    if is_discovery:
        if success:
            return [
                _make_layer_entry("L1", "L1 Schema", "passed", f"Meta-tool '{meta_name}' validated"),
                _make_layer_entry("L2A", "L2A Risk", "passed", "Tier=READ", tier="READ"),
                _make_layer_entry("L2B", "L2B Budget", "skipped", "0 execution steps for discovery"),
                _make_layer_entry("L3", "L3 Serial", "skipped", "Read-only catalog lookup"),
                _make_layer_entry("L4", "L4 Tx/Readback", "skipped", "No engine mutation"),
            ]
        return _derive_error_layers(
            "L1",
            code=str(err_code or "INVALID_PARAMS"),
            message=err_msg,
        )

    if success:
        advisories = result.get("advisories") or []
        verification = result.get("verification")
        step_index = result.get("step_index")
        timeout_s = result.get("effective_timeout_s")
        l4_mode = "tx_verified" if verification is not None else (
            "read_only_passthrough" if risk_tier == "READ" else "serial_exec"
        )
        l4_detail = (
            f"Verified ({verification.get('transaction_label', 'tx')})"
            if isinstance(verification, Mapping)
            else ("Read-only passthrough" if risk_tier == "READ" else "Adapter serial execution")
        )
        return [
            _make_layer_entry("L1", "L1 Schema", "passed", "Envelope & static checks passed"),
            _make_layer_entry("L2A", "L2A Risk", "passed", f"Tier={risk_tier}", tier=risk_tier),
            _make_layer_entry(
                "L2B",
                "L2B Budget",
                "passed",
                f"step={step_index}, timeout={timeout_s}s",
                step_index=step_index,
                effective_timeout_s=timeout_s,
            ),
            _make_layer_entry(
                "L3",
                "L3 Serial",
                "passed",
                f"FIFO serial ({len(advisories)} advisory)" if advisories else "FIFO serial",
                advisories=list(advisories),
            ),
            _make_layer_entry("L4", "L4 Tx/Readback", "passed", l4_detail, mode=l4_mode),
        ]

    if err_layer == "SchemaValidator" or err_code in _L1_ERROR_CODES:
        return _derive_error_layers("L1", code=err_code, message=err_msg)
    if err_layer == "BudgetGuard" or err_code in _L2B_ERROR_CODES:
        return _derive_error_layers(
            "L2B",
            code=err_code,
            message=err_msg,
            risk_tier=risk_tier,
            post_exec_breaker=(risk_tier is not None),
        )
    if err_layer == "RiskGate" or err_code in _L2A_ERROR_CODES:
        return _derive_error_layers("L2A", code=err_code, message=err_msg, risk_tier=risk_tier)
    if err_layer == "SerialDispatcher" or err_code in _L3_ERROR_CODES:
        return _derive_error_layers("L3", code=err_code, message=err_msg, risk_tier=risk_tier)
    return _derive_error_layers("L4", code=err_code, message=err_msg, risk_tier=risk_tier)


def compute_tool_token_stats() -> dict[str, Any]:
    """统一口径统计 4 元工具 vs 58 工具扁平 Schema 的 Token 压缩率。"""
    stats = compute_token_compression_stats()
    return {
        "flat_tool_count": stats["flat_tool_count"],
        "flat_schema_tokens": stats["flat_tokens"],
        "meta_tool_count": stats["meta_tool_count"],
        "meta_schema_tokens": stats["meta_tokens"],
        "toolset_count": stats["toolset_count"],
        "savings_tokens": stats["saved_tokens"],
        "savings_ratio": stats["savings_ratio"],
        "savings_percent": stats["savings_percent"],
    }


@dataclass
class WorkbenchSettings:
    """工作台 LLM 与运行配置（对外序列化严禁回显明文 api_key）。"""

    provider: Literal["mock_demo", "openai_compat", "gemini"] = "mock_demo"
    base_url: str = ""
    api_key: str = ""
    model: str = "mock-godot-harness"
    temperature: float = 0.2
    max_tool_rounds: int = 8

    def __post_init__(self) -> None:
        if self.provider not in VALID_PROVIDERS:
            raise ValueError(
                f"Unsupported provider {self.provider!r}; expected one of {VALID_PROVIDERS}."
            )
        if not isinstance(self.base_url, str):
            raise ValueError("base_url must be a string.")
        self.base_url = self.base_url.strip()
        if not isinstance(self.api_key, str):
            raise ValueError("api_key must be a string.")
        if not isinstance(self.model, str):
            raise ValueError("model must be a string.")
        self.model = self.model.strip()

        if isinstance(self.temperature, bool) or not isinstance(self.temperature, (int, float)):
            raise ValueError(f"temperature must be a number in [0.0, 2.0], got {self.temperature!r}.")
        temp_f = float(self.temperature)
        if not math.isfinite(temp_f) or not (0.0 <= temp_f <= 2.0):
            raise ValueError(f"temperature must be finite in [0.0, 2.0], got {self.temperature!r}.")
        self.temperature = temp_f

        if (
            isinstance(self.max_tool_rounds, bool)
            or not isinstance(self.max_tool_rounds, int)
            or self.max_tool_rounds < 1
        ):
            raise ValueError(
                f"max_tool_rounds must be an integer >= 1, got {self.max_tool_rounds!r}."
            )

    def mask_api_key(self) -> str:
        key = self.api_key.strip()
        if not key:
            return ""
        if len(key) <= 8:
            return "***"
        return f"{key[:3]}...{key[-4:]}"

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "base_url": self.base_url,
            "model": self.model,
            "temperature": self.temperature,
            "max_tool_rounds": self.max_tool_rounds,
            "api_key_masked": self.mask_api_key(),
            "has_api_key": bool(self.api_key.strip()),
        }

    def to_storage_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "base_url": self.base_url,
            "api_key": self.api_key,
            "model": self.model,
            "temperature": self.temperature,
            "max_tool_rounds": self.max_tool_rounds,
        }


class PendingApprovalStore:
    """线程安全、一次性、工具+参数指纹绑定的 DESTRUCTIVE_ASK 审批存储。"""

    def __init__(self, default_ttl_s: float = 600.0) -> None:
        if isinstance(default_ttl_s, bool) or not isinstance(default_ttl_s, (int, float)):
            raise ValueError(f"default_ttl_s must be a finite number >= 0, got {default_ttl_s!r}.")
        ttl_f = float(default_ttl_s)
        if not math.isfinite(ttl_f) or ttl_f < 0.0:
            raise ValueError(f"default_ttl_s must be >= 0, got {default_ttl_s!r}.")
        self.default_ttl_s = ttl_f
        self._lock = threading.RLock()
        self._records: dict[str, dict[str, Any]] = {}
        self._token_to_id: dict[str, str] = {}

    @staticmethod
    def compute_fingerprint(
        tool_name: str, arguments: Mapping[str, Any] | None
    ) -> tuple[str, str]:
        return _compute_tool_fingerprint(tool_name, arguments)

    @staticmethod
    def _validate_ttl(ttl_s: float | None, fallback: float) -> float:
        if ttl_s is None:
            return fallback
        if isinstance(ttl_s, bool) or not isinstance(ttl_s, (int, float)):
            raise ValueError(f"ttl_s must be a finite number >= 0, got {ttl_s!r}.")
        ttl_f = float(ttl_s)
        if not math.isfinite(ttl_f) or ttl_f < 0.0:
            raise ValueError(f"ttl_s must be >= 0, got {ttl_s!r}.")
        return ttl_f

    @staticmethod
    def _to_public_record(record: Mapping[str, Any]) -> dict[str, Any]:
        return {
            k: copy.deepcopy(v)
            for k, v in record.items()
            if not k.startswith("_")
        }

    def _refresh_expiry_locked(self, record: dict[str, Any], now: float | None = None) -> bool:
        if record["status"] not in ("pending", "approved"):
            return record["status"] == "expired"
        curr = time.perf_counter() if now is None else now
        if curr >= record["_expires_mono"]:
            record["status"] = "expired"
            record["expired_at_utc"] = _utc_now_iso()
            token = record.pop("_token", None)
            if isinstance(token, str):
                self._token_to_id.pop(token, None)
            return True
        return False

    def create(
        self,
        *,
        tool_name: str,
        arguments: dict[str, Any],
        toolset: str | None = None,
        batch_count: int = 1,
        is_homogeneous: bool = False,
        reason: str = "",
        source: str = "workbench_chat",
        chat_context: dict[str, Any] | None = None,
        ttl_s: float | None = None,
    ) -> dict[str, Any]:
        if not isinstance(tool_name, str) or not tool_name.strip():
            raise ValueError("tool_name must be a non-empty string.")
        if not isinstance(arguments, dict):
            raise ValueError("arguments must be a dict.")

        eff_ttl = self._validate_ttl(ttl_s, self.default_ttl_s)
        norm_tool, fingerprint = self.compute_fingerprint(tool_name, arguments)
        sanitized_args = _strip_approval_token(arguments)
        now_mono = time.perf_counter()
        now_wall = time.time()
        approval_id = f"apr-{uuid.uuid4().hex[:12]}"

        record: dict[str, Any] = {
            "approval_id": approval_id,
            "tool_name": tool_name.strip(),
            "tool_name_normalized": norm_tool,
            "toolset": toolset,
            "arguments": sanitized_args,
            "args_fingerprint": fingerprint,
            "batch_count": int(batch_count),
            "is_homogeneous": bool(is_homogeneous),
            "reason": str(reason),
            "source": str(source),
            "chat_context": copy.deepcopy(chat_context) if chat_context is not None else None,
            "status": "pending",
            "consumed": False,
            "ttl_s": eff_ttl,
            "created_at_utc": datetime.fromtimestamp(now_wall, tz=timezone.utc).isoformat(),
            "expires_at_utc": datetime.fromtimestamp(now_wall + eff_ttl, tz=timezone.utc).isoformat(),
            "decided_at_utc": None,
            "consumed_at_utc": None,
            "expired_at_utc": None,
            "_expires_mono": now_mono + eff_ttl,
            "_token": None,
        }
        with self._lock:
            self._records[approval_id] = record
            self._refresh_expiry_locked(record, now_mono)
            return self._to_public_record(record)

    def get(self, approval_id: str) -> dict[str, Any] | None:
        with self._lock:
            record = self._records.get(approval_id)
            if record is None:
                return None
            self._refresh_expiry_locked(record)
            return self._to_public_record(record)

    def approve(
        self, approval_id: str, *, ttl_s: float | None = None
    ) -> tuple[dict[str, Any], str]:
        with self._lock:
            record = self._records.get(approval_id)
            if record is None:
                raise KeyError(f"Unknown approval_id: {approval_id}")
            if self._refresh_expiry_locked(record):
                raise ValueError(f"Approval request '{approval_id}' has expired.")
            if record["status"] != "pending":
                raise ValueError(
                    f"Approval request '{approval_id}' already decided with status={record['status']!r}."
                )

            now_mono = time.perf_counter()
            if ttl_s is not None:
                eff_ttl = self._validate_ttl(ttl_s, record["ttl_s"])
                record["ttl_s"] = eff_ttl
                record["_expires_mono"] = now_mono + eff_ttl
                record["expires_at_utc"] = datetime.fromtimestamp(
                    time.time() + eff_ttl, tz=timezone.utc
                ).isoformat()

            token = f"wb-ask-{secrets.token_urlsafe(24)}"
            record["status"] = "approved"
            record["decided_at_utc"] = _utc_now_iso()
            record["_token"] = token
            self._token_to_id[token] = approval_id
            return self._to_public_record(record), token

    def reject(self, approval_id: str) -> dict[str, Any]:
        with self._lock:
            record = self._records.get(approval_id)
            if record is None:
                raise KeyError(f"Unknown approval_id: {approval_id}")
            if self._refresh_expiry_locked(record):
                raise ValueError(f"Approval request '{approval_id}' has expired.")
            if record["status"] != "pending":
                raise ValueError(
                    f"Approval request '{approval_id}' already decided with status={record['status']!r}."
                )
            record["status"] = "rejected"
            record["decided_at_utc"] = _utc_now_iso()
            return self._to_public_record(record)

    def verify_and_consume(
        self, token: str | None, request: ToolCallRequest
    ) -> bool:
        if not isinstance(token, str) or not token.strip():
            return False
        clean_token = token.strip()
        req_tool, req_fp = self.compute_fingerprint(request.tool_name, request.arguments)

        with self._lock:
            approval_id = self._token_to_id.get(clean_token)
            if approval_id is None:
                return False
            record = self._records.get(approval_id)
            if record is None:
                return False
            if self._refresh_expiry_locked(record):
                return False
            if record["status"] != "approved" or record["consumed"]:
                return False
            stored_token = record.get("_token")
            if not isinstance(stored_token, str) or not hmac.compare_digest(
                stored_token, clean_token
            ):
                return False
            if (
                record["tool_name_normalized"] != req_tool
                or not hmac.compare_digest(record["args_fingerprint"], req_fp)
            ):
                return False

            record["status"] = "consumed"
            record["consumed"] = True
            record["consumed_at_utc"] = _utc_now_iso()
            record["_token"] = None
            self._token_to_id.pop(clean_token, None)
            return True

    def list_pending(self) -> list[dict[str, Any]]:
        with self._lock:
            now_mono = time.perf_counter()
            pending: list[dict[str, Any]] = []
            for record in self._records.values():
                self._refresh_expiry_locked(record, now_mono)
                if record["status"] == "pending":
                    pending.append(self._to_public_record(record))
            return pending


class EventRingBuffer:
    """线程安全的定长审计事件环形缓冲区（ID 从 1 起单调递增）。"""

    def __init__(self, maxlen: int = 500) -> None:
        if isinstance(maxlen, bool) or not isinstance(maxlen, int) or maxlen < 1:
            raise ValueError(f"maxlen must be an integer >= 1, got {maxlen!r}.")
        self.maxlen = maxlen
        self._lock = threading.RLock()
        self._buffer: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self._next_id = 1

    @property
    def cursor(self) -> int:
        with self._lock:
            return self._next_id - 1

    def emit(
        self, kind: str, source: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        with self._lock:
            event_id = self._next_id
            self._next_id += 1
            entry: dict[str, Any] = {
                "id": event_id,
                "timestamp_utc": _utc_now_iso(),
                "kind": str(kind),
                "source": str(source),
                "payload": copy.deepcopy(payload) if payload is not None else {},
            }
            self._buffer.append(entry)
            return copy.deepcopy(entry)

    def since(self, last_id: int = 0, limit: int = 100) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        with self._lock:
            matched = [e for e in self._buffer if e["id"] > last_id][:limit]
            return [copy.deepcopy(e) for e in matched]


class PresetStore:
    """线程安全的 Studio 创作预设持久化存储（JSON 原子写入，上限 100 个）。"""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _read_all_locked(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                return [item for item in raw if isinstance(item, dict) and item.get("id")]
            if isinstance(raw, dict) and isinstance(raw.get("presets"), list):
                return [item for item in raw["presets"] if isinstance(item, dict) and item.get("id")]
        except Exception:
            return []
        return []

    def _write_all_locked(self, items: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".tmp_presets_", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"presets": items}, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def list_presets(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._read_all_locked())

    def save_preset(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(raw, Mapping):
            raise StudioValidationError("预设必须为 JSON 对象。", code="INVALID_PRESET")
        name = clean_single_line_text(raw.get("name") or "未命名预设", field_name="name", max_len=64)
        if not name:
            raise StudioValidationError("预设名称不能为空。", code="INVALID_PRESET")
        recipe_id = str(raw.get("recipe_id") or "sketch_blockout").strip()
        if recipe_id not in RECIPE_BY_ID:
            raise StudioValidationError(f"未知配方 '{recipe_id}'。", code="UNKNOWN_RECIPE")

        raw_id = raw.get("id")
        pid = require_safe_id(raw_id, field_name="preset_id") if isinstance(raw_id, str) and raw_id.strip() else f"preset_{uuid.uuid4().hex[:8]}"

        sketch_norm = None
        if raw.get("sketch") is not None:
            sketch_norm, _ = normalize_sketch_document(raw["sketch"])

        record = {
            "id": pid,
            "name": name,
            "recipe_id": recipe_id,
            "params": copy.deepcopy(dict(raw.get("params") or {})),
            "intent_text": clean_single_line_text(raw.get("intent_text") or "", field_name="intent_text", max_len=300),
            "enabled_block_ids": [str(x) for x in (raw.get("enabled_block_ids") or []) if isinstance(x, str)],
            "sketch": sketch_norm,
            "updated_at": _utc_now_iso(),
        }
        with self._lock:
            items = self._read_all_locked()
            items = [it for it in items if it.get("id") != pid]
            items.insert(0, record)
            items = items[: STUDIO_LIMITS["max_presets"]]
            self._write_all_locked(items)
        return copy.deepcopy(record)

    def delete_preset(self, preset_id: str) -> bool:
        pid = require_safe_id(preset_id, field_name="preset_id")
        with self._lock:
            items = self._read_all_locked()
            kept = [it for it in items if it.get("id") != pid]
            if len(kept) == len(items):
                return False
            self._write_all_locked(kept)
            return True


def _render_gdscript_preview(compiled: Mapping[str, Any]) -> str:
    """为前端脚本预览选项卡生成结构化可读 GDScript 4.x 参考代码（零写盘、不含危险 API）。"""
    recipe_id = str(compiled.get("recipe_id") or "sketch_blockout")
    prefix = str(compiled.get("prefix") or "Arena")
    dim = str(compiled.get("dimension") or "3d")
    parent_path = str(compiled.get("parent_path") or ("/root/Main2D" if dim == "2d" else "/root/Main"))
    cmds = list(compiled.get("commands") or [])
    lines: list[str] = [
        "@tool",
        f"# Godot 4.x Studio 编译预览 | 配方: {recipe_id} | 前缀: {prefix} | 维度: {dim.upper()}",
        f"# 目标父节点: {parent_path} | 指令数: {len(cmds)} | 磁盘写入: 0 (纯内存构造)",
        "",
        "func apply_studio_blockout(root: Node) -> void:",
        f'\tvar parent := root.get_node_or_null("{parent_path}")',
        "\tif parent == null:",
        "\t\tparent = root",
    ]
    preview_limit = 32
    for idx, cmd in enumerate(cmds[:preview_limit]):
        tname = str(cmd.get("tool_name") or "spawn")
        args = cmd.get("arguments") or {}
        if tname in ("spawn_node_3d", "create_csg_node"):
            nname = args.get("node_name", f"Node_{idx}")
            ntype = args.get("node_type") or args.get("csg_type") or "Node3D"
            pos = args.get("position", [0, 0, 0])
            lines.append(f'\tvar n_{idx} := {ntype}.new()')
            lines.append(f'\tn_{idx}.name = "{nname}"')
            lines.append(f'\tn_{idx}.position = Vector3({pos[0]}, {pos[1]}, {pos[2]})')
            if "size" in args and isinstance(args["size"], list) and len(args["size"]) == 3:
                sz = args["size"]
                lines.append(f'\tn_{idx}.size = Vector3({sz[0]}, {sz[1]}, {sz[2]})')
            lines.append(f'\tparent.add_child(n_{idx})')
        elif tname == "build_csg_boolean":
            cname = args.get("combiner_name", f"CSG_{idx}")
            ops = args.get("operations") or []
            lines.append(f'\tvar csg_{idx} := CSGCombiner3D.new()')
            lines.append(f'\tcsg_{idx}.name = "{cname}"')
            lines.append(f'\tcsg_{idx}.use_collision = true # {len(ops)} boolean ops')
            lines.append(f'\tparent.add_child(csg_{idx})')
        elif tname == "spawn_node_2d":
            nname = args.get("node_name", f"Node2D_{idx}")
            ntype = args.get("node_type", "Node2D")
            pos2 = args.get("position_2d", [0, 0])
            lines.append(f'\tvar n2_{idx} := {ntype}.new()')
            lines.append(f'\tn2_{idx}.name = "{nname}"')
            lines.append(f'\tn2_{idx}.position = Vector2({pos2[0]}, {pos2[1]})')
            lines.append(f'\tparent.add_child(n2_{idx})')
        elif tname == "set_tilemap_cells":
            np = args.get("node_path", "")
            cells = args.get("cells") or []
            lines.append(f'\t# TileMapLayer 内存 TileSet 写入 ({len(cells)} cells) -> {np}')
        elif tname == "apply_semantic_blockout_colors":
            targets = args.get("targets") or []
            lines.append(f'\t# 内存态 StandardMaterial3D material_override 着色 ({len(targets)} 节点, 0 写盘)')
        else:
            lines.append(f'\t# {tname}: {json.dumps(args, ensure_ascii=False)[:120]}')

    if len(cmds) > preview_limit:
        lines.append(f"\t# ... 其余 {len(cmds) - preview_limit} 条指令已省略")
    return "\n".join(lines)


def _render_prompt_preview(
    compiled: Mapping[str, Any],
    *,
    intent_text: str = "",
    enabled_block_ids: list[str] | None = None,
    output_lang: str = "zh_godot",
) -> str:
    """为前端提示词预览选项卡生成结构化 Prompt 文本。"""
    recipe_id = str(compiled.get("recipe_id") or "sketch_blockout")
    dim = str(compiled.get("dimension") or "3d").upper()
    mode = str(compiled.get("mode") or ("scene_2d" if dim == "2D" else "topdown_xy"))
    prefix = str(compiled.get("prefix") or "Arena")
    nodes = list(compiled.get("nodes") or [])
    csg_cnt = len(compiled.get("csg_assemblies") or [])
    cmd_cnt = len(compiled.get("commands") or [])

    sections: list[str] = [
        f"## Godot 4.x 创作工坊编译指令 ({dim} · {mode})",
        f"- 目标配方：`{recipe_id}` | 幂等前缀：`{prefix}` | 预计节点：{len(nodes)} | CSG 布尔组合：{csg_cnt} | 执行指令：{cmd_cnt}",
    ]
    if intent_text.strip():
        sections.append(f"- 创作意图：{intent_text.strip()}")

    block_map = {b["id"]: b for b in BUILTIN_PROMPT_BLOCKS}
    active_ids = enabled_block_ids if enabled_block_ids is not None else [b["id"] for b in BUILTIN_PROMPT_BLOCKS if b.get("default_enabled")]
    block_lines = [
        f"  - [{block_map[bid]['title']}] {block_map[bid]['template']}"
        for bid in active_ids
        if bid in block_map
    ]
    if block_lines:
        sections.append("### 护栏与规范约束积木\n" + "\n".join(block_lines))

    if compiled.get("bounds_m"):
        bm = compiled["bounds_m"]
        sections.append(f"### 3D 米制包围盒 (Y-up)\n- min={bm['min']} m, max={bm['max']} m")
    elif compiled.get("bounds_2d_px"):
        b2 = compiled["bounds_2d_px"]
        sections.append(f"### 2D 像素包围盒 (Y-down)\n- min={b2['min']} px, max={b2['max']} px")

    if output_lang == "bilingual":
        sections.append(
            "### Bilingual Execution Note\n"
            "Execute serially on Godot main thread via 4 meta-tools (`list_toolsets`, `describe_toolsets`, `describe_tools`, `call_tool`). "
            "Keep `resources_written == 0` with in-memory materials/TileSet and preserve `harness_lock == 'locked'` nodes."
        )
    return "\n\n".join(sections)


class WorkbenchRuntime:
    """Godot Agent Harness 桌面工作台核心运行时。"""

    def __init__(
        self,
        workspace_root: Path | str,
        *,
        initial_backend: Literal["sim", "live", "auto"] = "sim",
        settings_path: Path | None = None,
        system_tools_port: int = 8775,
        workbench_port: int = 8776,
        godot_http_port: int = 19090,
        godot_ws_port: int = 19091,
        readback_level: ReadbackLevel | None = None,
    ) -> None:
        if initial_backend not in VALID_BACKEND_MODES:
            raise ValueError(
                f"Unsupported initial_backend {initial_backend!r}; expected one of {VALID_BACKEND_MODES}."
            )
        raw_readback_level = (
            os.environ.get("GAH_READBACK_LEVEL")
            if readback_level is None
            else readback_level
        )
        self.readback_level: ReadbackLevel = parse_readback_level(
            raw_readback_level,
            default="diff",
        )
        self.workspace_root: Path = Path(workspace_root).resolve()
        self.system_tools_port: int = _validate_port(system_tools_port, "system_tools_port")
        self.workbench_port: int = _validate_port(workbench_port, "workbench_port")
        self.godot_http_port: int = _validate_port(godot_http_port, "godot_http_port")
        self.godot_ws_port: int = _validate_port(godot_ws_port, "godot_ws_port")

        self.settings_path: Path = (
            Path(settings_path).resolve()
            if settings_path is not None
            else (self.workspace_root / ".harness" / "state" / "workbench_settings.json")
        )

        self._lock = threading.RLock()
        self.approvals = PendingApprovalStore()
        self.events = EventRingBuffer(maxlen=500)
        self.studio_store = SketchStore(self.workspace_root / ".harness" / "studio")
        self.preset_store = PresetStore(self.workspace_root / ".harness" / "studio" / "presets.json")
        self._settings = self._load_settings()

        self.godot_probe: GodotProbeResult = self._safe_probe_godot()
        self.requested_mode: str = initial_backend

        resolved_mode: Literal["sim", "live"]
        if initial_backend == "auto":
            resolved_mode = "live" if self._is_godot_live_reachable() else "sim"
        else:
            resolved_mode = initial_backend  # type: ignore[assignment]

        adapter, orch, host, _health = self._build_stack(resolved_mode)
        self.backend_mode: Literal["sim", "live"] = resolved_mode
        self._adapter: GodotEngineAdapter = adapter
        self.orchestrator: HarnessOrchestrator = orch
        self.tool_host: ToolSearchHost = host

        self.events.emit(
            "runtime_ready",
            "workbench_runtime",
            {
                "requested_mode": initial_backend,
                "backend_mode": self.backend_mode,
                "godot_probe_status": self.godot_probe.status,
                "godot_version": self.godot_probe.version,
            },
        )

    def __enter__(self) -> WorkbenchRuntime:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def _safe_probe_godot(self) -> GodotProbeResult:
        try:
            return probe_godot_binary()
        except Exception as exc:
            return GodotProbeResult(status="not_found", error=str(exc))

    def _is_godot_live_reachable(self) -> bool:
        url = f"http://{ALLOWED_LOOPBACK_HOST}:{self.godot_http_port}/health"
        try:
            with requests.Session() as sess:
                sess.trust_env = False
                resp = sess.get(url, timeout=0.6)
                if resp.status_code == 200:
                    body = resp.json()
                    return isinstance(body, dict) and bool(body.get("ok", False))
        except Exception:
            pass
        return False

    def _close_adapter_resources(self, adapter: GodotEngineAdapter | None) -> None:
        if adapter is None:
            return
        sess = getattr(adapter, "_session", None)
        if sess is not None and callable(getattr(sess, "close", None)):
            sess.close()

    def close(self) -> None:
        with self._lock:
            self.orchestrator.close()
            self._close_adapter_resources(self._adapter)

    def _build_stack(
        self, mode: Literal["sim", "live"], *, connect_sim: bool = True
    ) -> tuple[GodotEngineAdapter, HarnessOrchestrator, ToolSearchHost, HealthStatus | None]:
        adapter: GodotEngineAdapter
        health: HealthStatus | None = None
        if mode == "sim":
            godot_dir = self.workspace_root / "godot_project" / "HarnessSandbox"
            sim = SimGodotAdapter(
                seed=42,
                project_dir=godot_dir if godot_dir.is_dir() else self.workspace_root,
            )
            if connect_sim:
                health = sim.connect()
            adapter = sim
        else:
            live = GodotLiveBridgeAdapter(
                http_port=self.godot_http_port,
                ws_port=self.godot_ws_port,
            )
            adapter = live

        config = HarnessConfig(
            project_root=str(self.workspace_root),
            godot_http_port=self.godot_http_port,
            godot_ws_port=self.godot_ws_port,
            system_tools_port=self.system_tools_port,
            workbench_port=self.workbench_port,
        )
        risk_gate = RiskGate(
            destructive_asset_threshold=config.destructive_asset_threshold,
            approval_verifier=self.approvals.verify_and_consume,
        )
        orchestrator = HarnessOrchestrator(
            adapter=adapter,
            config=config,
            risk_gate=risk_gate,
            tx_middleware=TransactionMiddleware(adapter),
        )
        tool_host = ToolSearchHost(
            orchestrator=orchestrator,
            bEnableToolSearch=True,
            readback_level=self.readback_level,
        )
        return adapter, orchestrator, tool_host, health

    def _load_settings(self) -> WorkbenchSettings:
        if not self.settings_path.is_file():
            return WorkbenchSettings()
        try:
            raw = json.loads(self.settings_path.read_text(encoding="utf-8"))
        except Exception:
            return WorkbenchSettings()
        if not isinstance(raw, dict):
            return WorkbenchSettings()
        return WorkbenchSettings(
            provider=raw.get("provider", "mock_demo"),
            base_url=raw.get("base_url", ""),
            api_key=raw.get("api_key", ""),
            model=raw.get("model", "mock-godot-harness"),
            temperature=raw.get("temperature", 0.2),
            max_tool_rounds=raw.get("max_tool_rounds", 8),
        )

    def _persist_settings(self, settings: WorkbenchSettings) -> None:
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.settings_path.with_suffix(".tmp")
        tmp_path.write_text(
            json.dumps(settings.to_storage_dict(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp_path, self.settings_path)

    @staticmethod
    def _build_tool_event_payload(
        meta_name: str,
        result: Mapping[str, Any],
        effective_tool: Any,
        *,
        rpc_id: Any = None,
        rpc_method: str | None = None,
    ) -> dict[str, Any]:
        err_obj = copy.deepcopy(result.get("error"))
        err_code = err_obj.get("code") if isinstance(err_obj, Mapping) else None
        payload: dict[str, Any] = {
            "meta_tool": meta_name,
            "tool_name": result.get("tool_name", effective_tool),
            "toolset": result.get("toolset"),
            "call_id": result.get("call_id"),
            "success": bool(result.get("success", False)),
            "risk_tier": result.get("risk_tier"),
            "step_index": result.get("step_index"),
            "duration_ms": result.get("duration_ms"),
            "advisories": list(result.get("advisories") or []),
            "error": err_obj,
            "error_guide": annotate_error(err_code) if err_code else None,
            "layers": _derive_guardrail_layers(meta_name, result),
        }
        if rpc_method is not None:
            payload["rpc_id"] = rpc_id
            payload["rpc_method"] = rpc_method
        return payload

    def call_meta_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        *,
        source: str = "workbench_manual",
    ) -> dict[str, Any]:
        effective_tool = (
            arguments.get("name", name)
            if name == "call_tool" and isinstance(arguments, Mapping)
            else name
        )
        event_kind = (
            "meta_tool"
            if name in ("list_toolsets", "describe_toolsets", "describe_tools")
            else "tool_call"
        )
        with self._lock:
            result = self.tool_host.call_meta_tool(name, arguments)
            self.events.emit(
                event_kind,
                source,
                self._build_tool_event_payload(name, result, effective_tool),
            )
        return result

    def handle_mcp_rpc(
        self,
        payload: dict[str, Any],
        *,
        source: str = "external_mcp",
    ) -> dict[str, Any]:
        with self._lock:
            rpc_resp = self.tool_host.handle_request(payload)

            if not isinstance(payload, Mapping):
                self.events.emit(
                    "mcp_rpc",
                    source,
                    {
                        "rpc_id": None,
                        "rpc_method": None,
                        "success": False,
                        "error": copy.deepcopy(rpc_resp.get("error")),
                    },
                )
                return rpc_resp

            rpc_id = payload.get("id")
            method = payload.get("method")
            if method == "tools/call":
                params = payload.get("params") if isinstance(payload.get("params"), Mapping) else {}
                meta_name = str(params.get("name") or "")
                meta_args = (
                    params.get("arguments")
                    if isinstance(params.get("arguments"), Mapping)
                    else {}
                )
                effective_tool = (
                    meta_args.get("name", meta_name) if meta_name == "call_tool" else meta_name
                )
                if "result" in rpc_resp and isinstance(rpc_resp["result"], Mapping):
                    ev_payload = self._build_tool_event_payload(
                        meta_name,
                        rpc_resp["result"],
                        effective_tool,
                        rpc_id=rpc_id,
                        rpc_method="tools/call",
                    )
                else:
                    err_obj = rpc_resp.get("error")
                    err_msg = (
                        err_obj.get("message")
                        if isinstance(err_obj, Mapping)
                        else str(err_obj)
                    )
                    ev_payload = {
                        "rpc_id": rpc_id,
                        "rpc_method": "tools/call",
                        "meta_tool": meta_name,
                        "tool_name": effective_tool,
                        "success": False,
                        "error": copy.deepcopy(err_obj),
                        "layers": _derive_error_layers("L1", code="INVALID_PARAMS", message=err_msg),
                    }
                self.events.emit("tool_call", source, ev_payload)
            else:
                self.events.emit(
                    "mcp_rpc",
                    source,
                    {
                        "rpc_id": rpc_id,
                        "rpc_method": method,
                        "success": "error" not in rpc_resp,
                        "error": copy.deepcopy(rpc_resp.get("error")),
                    },
                )
            return rpc_resp

    def switch_backend(
        self, mode: Literal["sim", "live", "auto"], *, force: bool = False
    ) -> dict[str, Any]:
        if mode not in VALID_BACKEND_MODES:
            raise ValueError(
                f"Unsupported backend mode {mode!r}; expected one of {VALID_BACKEND_MODES}."
            )

        target_mode: Literal["sim", "live"]
        if mode == "auto":
            self.godot_probe = self._safe_probe_godot()
            target_mode = "live" if self._is_godot_live_reachable() else "sim"
        else:
            target_mode = mode  # type: ignore[assignment]

        new_adapter, new_orch, new_host, sim_health = self._build_stack(target_mode)
        committed = False
        try:
            health: HealthStatus
            if target_mode == "live":
                health = new_adapter.connect()
                if not health.healthy and not force:
                    with self._lock:
                        current_mode = self.backend_mode
                    return {
                        "success": False,
                        "ok": False,
                        "switched": False,
                        "backend_mode": current_mode,
                        "requested_mode": mode,
                        "error": {
                            "code": "GODOT_LIVE_UNREACHABLE",
                            "message": health.error
                            or f"Godot Live EditorPlugin is not reachable on {ALLOWED_LOOPBACK_HOST}:{self.godot_http_port}.",
                            "details": {
                                "endpoint": health.endpoint,
                                "details": copy.deepcopy(health.details),
                            },
                        },
                        "health": dataclasses.asdict(health),
                    }
            else:
                assert sim_health is not None
                health = sim_health

            with self._lock:
                previous_mode = self.backend_mode
                old_orch = self.orchestrator
                old_adapter = self._adapter
                self.requested_mode = mode
                self.backend_mode = target_mode
                self._adapter = new_adapter
                self.orchestrator = new_orch
                self.tool_host = new_host
                committed = True
                old_orch.close()
                self._close_adapter_resources(old_adapter)
                self.events.emit(
                    "backend_switched",
                    "workbench_runtime",
                    {
                        "from": previous_mode,
                        "to": target_mode,
                        "requested_mode": mode,
                        "forced": bool(force),
                        "healthy": bool(health.healthy),
                    },
                )
        finally:
            if not committed:
                new_orch.close()
                self._close_adapter_resources(new_adapter)

        return {
            "success": True,
            "ok": True,
            "switched": True,
            "previous_mode": previous_mode,
            "requested_mode": mode,
            "backend_mode": target_mode,
            "forced": bool(force),
            "health": dataclasses.asdict(health),
        }

    def _probe_single_port(
        self, name: str, port: int, protocol: str, http_url: str | None
    ) -> tuple[str, dict[str, Any]]:
        if port <= 0:
            return name, {
                "host": ALLOWED_LOOPBACK_HOST,
                "port": port,
                "protocol": protocol,
                "reachable": False,
                "http_status": None,
                "latency_ms": 0.0,
                "detail": "Disabled",
            }
        t0 = time.perf_counter()
        reachable = False
        http_status: int | None = None
        detail = ""
        try:
            with socket.create_connection((ALLOWED_LOOPBACK_HOST, port), timeout=0.45):
                reachable = True
        except OSError as exc:
            detail = str(exc)

        if reachable and http_url is not None:
            try:
                with requests.Session() as sess:
                    sess.trust_env = False
                    if name == "system_tools":
                        resp = sess.post(http_url, json={"action": "health"}, timeout=0.45)
                    else:
                        resp = sess.get(http_url, timeout=0.45)
                    http_status = resp.status_code
            except requests.RequestException as exc:
                detail = str(exc)

        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return name, {
            "host": ALLOWED_LOOPBACK_HOST,
            "port": port,
            "protocol": protocol,
            "reachable": reachable,
            "http_status": http_status,
            "latency_ms": latency_ms,
            "detail": detail,
        }

    def probe_ports(self) -> dict[str, Any]:
        """并发探测 127.0.0.1 上 8775/8776/19090/19091 四个本地端点。"""
        targets = (
            (
                "system_tools",
                self.system_tools_port,
                "http",
                f"http://{ALLOWED_LOOPBACK_HOST}:{self.system_tools_port}/api/system-tools/",
            ),
            (
                "workbench",
                self.workbench_port,
                "http",
                None,
            ),
            (
                "godot_http",
                self.godot_http_port,
                "http",
                f"http://{ALLOWED_LOOPBACK_HOST}:{self.godot_http_port}/health",
            ),
            (
                "godot_ws",
                self.godot_ws_port,
                "ws",
                None,
            ),
        )
        with ThreadPoolExecutor(max_workers=len(targets)) as pool:
            results = dict(
                pool.map(lambda item: self._probe_single_port(*item), targets)
            )
        any_live = bool(
            results["godot_http"]["reachable"] or results["godot_ws"]["reachable"]
        )
        return {
            "host": ALLOWED_LOOPBACK_HOST,
            "checked_at_utc": _utc_now_iso(),
            "ports": results,
            "any_godot_live_reachable": any_live,
        }

    def _load_tasks_snapshot(self) -> list[dict[str, Any]]:
        state_dir = self.workspace_root / ".harness" / "state"
        if not (state_dir / "tasks.json").is_file():
            return []
        try:
            entries = TaskStore(state_dir).load()
            return [dataclasses.asdict(e) for e in entries]
        except TaskStoreError:
            return []

    def get_status_snapshot(self) -> dict[str, Any]:
        with self._lock:
            backend_mode = self.backend_mode
            requested_mode = self.requested_mode
            budget = self.orchestrator.budget_guard
            budget_snap = {
                "steps_used": budget.steps_used,
                "max_steps": budget.config.max_steps,
                "in_flight_steps": budget.in_flight_steps,
                "tokens_used": budget.tokens_used,
                "max_tokens": budget.config.max_tokens,
                "cost_usd_used": budget.cost_usd_used,
                "max_cost_usd": budget.config.max_cost_usd,
                "consecutive_failures": budget.consecutive_failures,
                "max_consecutive_failures": budget.config.max_consecutive_failures,
                "circuit_open": budget.circuit_open,
            }
            settings_pub = self._settings.to_public_dict()
            engine_state = dataclasses.asdict(self._adapter.get_state())
            probe_dict = dataclasses.asdict(self.godot_probe)

        return {
            "backend_mode": backend_mode,
            "requested_mode": requested_mode,
            "workbench_port": self.workbench_port,
            "system_tools_port": self.system_tools_port,
            "godot_http_port": self.godot_http_port,
            "godot_ws_port": self.godot_ws_port,
            "godot_probe": probe_dict,
            "engine_state": engine_state,
            "ports": self.probe_ports(),
            "budget": budget_snap,
            "token_stats": compute_tool_token_stats(),
            "pending_approval_count": len(self.approvals.list_pending()),
            "event_cursor": self.events.cursor,
            "settings": settings_pub,
            "tasks": self._load_tasks_snapshot(),
        }

    def get_catalog_summary(self) -> dict[str, Any]:
        toolsets: list[dict[str, Any]] = []
        total_tools = 0
        for ts_name, ts_info in CANONICAL_TOOLSETS.items():
            annotated = annotate_toolset(ts_name, ts_info["description"], ts_info["tools"])
            total_tools += annotated["tool_count"]
            toolsets.append(annotated)
        return {
            "toolset_count": len(toolsets),
            "total_tool_count": total_tools,
            "meta_tools": [annotate_meta_tool(t) for t in META_TOOLS],
            "toolsets": toolsets,
            "error_codes": copy.deepcopy(ERROR_CODES_ZH),
            "token_comparison": compute_tool_token_stats(),
        }

    def get_settings(self, masked: bool = True) -> dict[str, Any]:
        with self._lock:
            if masked:
                return self._settings.to_public_dict()
            return {
                **self._settings.to_public_dict(),
                "api_key": self._settings.api_key,
            }

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(patch, dict):
            raise ValueError("Settings patch must be a dict.")

        with self._lock:
            cur = self._settings
            new_api_key = (
                patch["api_key"]
                if "api_key" in patch and patch["api_key"] is not None
                else cur.api_key
            )
            updated = WorkbenchSettings(
                provider=patch.get("provider", cur.provider),
                base_url=patch.get("base_url", cur.base_url),
                api_key=new_api_key,
                model=patch.get("model", cur.model),
                temperature=patch.get("temperature", cur.temperature),
                max_tool_rounds=patch.get("max_tool_rounds", cur.max_tool_rounds),
            )
            self._persist_settings(updated)
            self._settings = updated
            public_dict = updated.to_public_dict()
            self.events.emit("settings_updated", "workbench_runtime", public_dict)
            return public_dict

    def reset_circuit_breaker(self) -> dict[str, Any]:
        with self._lock:
            self.orchestrator.budget_guard.reset_circuit_breaker()
            self.events.emit("circuit_breaker_reset", "workbench_runtime", {})
            return {"ok": True, "circuit_open": False}

    # ------------------------------------------------------------------
    # Prompt & Sketch Studio（2D & 3D 创作工坊 + 视觉 QA + 双向同步）
    # ------------------------------------------------------------------

    def get_studio_catalog(self) -> dict[str, Any]:
        return {
            "recipes": copy.deepcopy(list(RECIPE_DEFINITIONS)),
            "blocks": copy.deepcopy(list(BUILTIN_PROMPT_BLOCKS)),
            "categories": copy.deepcopy(list(BLOCK_CATEGORIES)),
            "sample_sketches": copy.deepcopy(list(SAMPLE_SKETCHES)),
            "presets": self.preset_store.list_presets(),
            "sketches": self.studio_store.list_sketches(),
            "palette_3d": copy.deepcopy(list(PALETTE_3D)),
            "palette_2d": copy.deepcopy(list(PALETTE_2D)),
            "orbit_presets": copy.deepcopy(ORBIT_PRESET_LABELS),
            "limits": copy.deepcopy(STUDIO_LIMITS),
        }

    def compile_studio(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise StudioValidationError("编译请求必须为 JSON 对象。", code="INVALID_STUDIO_INPUT")
        recipe_id = str(payload.get("recipe_id") or "sketch_blockout").strip()
        params = payload.get("params") if isinstance(payload.get("params"), Mapping) else {}
        sketch = payload.get("sketch") if isinstance(payload.get("sketch"), Mapping) else None
        if sketch is None and recipe_id == "sketch_blockout":
            sketch = copy.deepcopy(PRESET_SCENES["arena_3d_range"])

        parent_path = payload.get("parent_path")
        force_fallback = bool(payload.get("force_static_fallback", False))

        compiled = compile_studio_bundle(
            recipe_id,
            params,
            sketch=sketch,
            parent_path=str(parent_path) if isinstance(parent_path, str) and parent_path.strip() else None,
            force_static_fallback=force_fallback,
        )
        intent_text = str(payload.get("intent_text") or "")
        enabled_blocks = (
            [str(x) for x in payload.get("enabled_block_ids", []) if isinstance(x, str)]
            if isinstance(payload.get("enabled_block_ids"), list)
            else None
        )
        output_lang = str(payload.get("output_lang") or "zh_godot")
        compiled["gdscript_preview"] = _render_gdscript_preview(compiled)
        compiled["prompt_preview"] = _render_prompt_preview(
            compiled,
            intent_text=intent_text,
            enabled_block_ids=enabled_blocks,
            output_lang=output_lang,
        )
        compiled["estimated_tokens"] = max(1, math.ceil(len(compiled["prompt_preview"]) / 4))
        return compiled

    def execute_studio(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        # 始终在服务端重新编译，禁止直传未校验代码
        clean_payload = {k: v for k, v in payload.items() if k not in ("code", "script")}
        raw_parent = clean_payload.get("parent_path")
        if (not isinstance(raw_parent, str) or not raw_parent.strip()) and self.backend_mode == "sim":
            sim_root = getattr(self._adapter, "_root_path", None)
            if isinstance(sim_root, str) and sim_root.strip():
                clean_payload["parent_path"] = sim_root.strip()
        compiled = self.compile_studio(clean_payload)
        with self._lock:
            exec_res = execute_studio_compile(self._adapter, compiled)
            self.events.emit(
                "studio_execute",
                "workbench_studio",
                {
                    "recipe_id": compiled.get("recipe_id"),
                    "dimension": compiled.get("dimension"),
                    "prefix": compiled.get("prefix"),
                    "ok": exec_res.get("ok"),
                    "executed_commands": exec_res.get("executed_commands", 0),
                    "removed_count": exec_res.get("removed_count", 0),
                    "preserved_locked_ids": exec_res.get("preserved_locked_ids", []),
                    "preserved_protected_ids": exec_res.get("preserved_protected_ids", []),
                    "resources_written": exec_res.get("resources_written", 0),
                },
            )
        return {
            "ok": bool(exec_res.get("ok", False)),
            "backend_mode": self.backend_mode,
            "compiled": compiled,
            "execution": exec_res,
        }

    def _resolve_capture_context(
        self, payload: Mapping[str, Any]
    ) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None, list[dict[str, Any]]]:
        """解析待截图/环拍的维度、bounds_m、bounds_2d_px 与编译节点列表。"""
        compiled = None
        if isinstance(payload.get("sketch"), Mapping) or payload.get("recipe_id"):
            compiled = self.compile_studio(
                {
                    "recipe_id": payload.get("recipe_id") or "sketch_blockout",
                    "params": payload.get("params") or {},
                    "sketch": payload.get("sketch"),
                }
            )
        raw_dim = str(payload.get("dimension") or (compiled.get("dimension") if compiled else "3d")).lower()
        dim = "2d" if raw_dim == "2d" else "3d"
        bounds_m = payload.get("bounds_m") if isinstance(payload.get("bounds_m"), Mapping) else (compiled.get("bounds_m") if compiled else None)
        if bounds_m is None and isinstance(payload.get("bounds_cm"), Mapping):
            bounds_m = bounds_cm_to_bounds_m(payload["bounds_cm"])
        bounds_2d = compiled.get("bounds_2d_px") if compiled else None
        nodes = list(compiled.get("nodes") or []) if compiled else []
        return dim, dict(bounds_m) if bounds_m else None, dict(bounds_2d) if bounds_2d else None, nodes

    def capture_studio_viewport(self, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if payload is not None and not isinstance(payload, Mapping):
            raise StudioValidationError("视口截图请求必须为 JSON 对象。", code="INVALID_STUDIO_INPUT")
        body = dict(payload or {})
        dim, bounds_m, bounds_2d, nodes = self._resolve_capture_context(body)
        raw_w = _parse_strict_int(body.get("width"), "width", 960, min_value=1, max_value=4096)
        raw_h = _parse_strict_int(body.get("height"), "height", 540, min_value=1, max_value=4096)
        width = max(320, min(1920, raw_w))
        height = max(200, min(1080, raw_h))
        angle = str(body.get("angle") or "iso_overview")
        camera_pose = body.get("camera_pose") if isinstance(body.get("camera_pose"), Mapping) else None
        use_offline = bool(body.get("offline_preview", False))

        if use_offline or (self.backend_mode == "sim" and nodes):
            eff_pose = (
                dict(camera_pose)
                if camera_pose is not None
                else (compute_camera_pose_3d(bounds_m, angle) if dim == "3d" else compute_camera_pose_2d(bounds_2d))
            )
            if dim == "2d":
                png_bytes = render_offline_2d_preview_png(
                    nodes,
                    width=width,
                    height=height,
                    title=str(body.get("title") or "GODOT 2D STUDIO"),
                )
            else:
                png_bytes = render_offline_3d_preview_png(
                    nodes,
                    bounds_m,
                    camera_pose=eff_pose,
                    width=width,
                    height=height,
                    title=str(body.get("title") or "GODOT 3D STUDIO"),
                )
            qa = validate_viewport_png(png_bytes, strict=True)
            cap = {
                "ok": True,
                "dimension": dim,
                "angle": angle,
                "camera_pose": eff_pose,
                "png_bytes": png_bytes,
                "width": qa["width"],
                "height": qa["height"],
                "luma_mean": qa["luma_mean"],
                "luma_std": qa["luma_std"],
                "bytes": len(png_bytes),
                "resources_written": 0,
            }
        else:
            with self._lock:
                cap = capture_viewport_png(
                    self._adapter,
                    dimension=dim,  # type: ignore[arg-type]
                    camera_pose=camera_pose,
                    bounds_m=bounds_m,
                    angle=angle,
                    width=width,
                    height=height,
                )

        stored = self.studio_store.save_media_artifact(
            cap["png_bytes"],
            ext="png",
            prefix="capture",
            label=f"{dim.upper()} 视口截图 ({angle})",
            extra={"dimension": dim, "luma_mean": cap["luma_mean"], "luma_std": cap["luma_std"]},
        )
        self.events.emit(
            "studio_capture",
            "workbench_studio",
            {
                "dimension": dim,
                "angle": angle,
                "width": cap["width"],
                "height": cap["height"],
                "luma_mean": cap["luma_mean"],
                "luma_std": cap["luma_std"],
                "filename": stored["filename"],
            },
        )
        return {
            "ok": True,
            "dimension": dim,
            "angle": angle,
            "camera_pose": cap["camera_pose"],
            "width": cap["width"],
            "height": cap["height"],
            "luma_mean": cap["luma_mean"],
            "luma_std": cap["luma_std"],
            "bytes": cap["bytes"],
            "filename": stored["filename"],
            "path": stored["path"],
            "url": f"/api/workbench/studio/media/{stored['filename']}",
            "resources_written": 0,
        }

    def capture_studio_orbit(self, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if payload is not None and not isinstance(payload, Mapping):
            raise StudioValidationError("360° 环拍请求必须为 JSON 对象。", code="INVALID_STUDIO_INPUT")
        body = dict(payload or {})
        _dim, bounds_m, _bounds_2d, nodes = self._resolve_capture_context(body)
        preset = str(body.get("preset") or "turntable_360")
        frames = _parse_strict_int(body.get("frames"), "frames", 8, min_value=1, max_value=64)
        width = _parse_strict_int(body.get("width"), "width", 640, min_value=1, max_value=4096)
        height = _parse_strict_int(body.get("height"), "height", 360, min_value=1, max_value=4096)
        elevation_deg = _parse_strict_float(
            body.get("elevation_deg"),
            "elevation_deg",
            32.0,
            min_value=-89.0,
            max_value=89.0,
        )
        frame_duration_ms = 280
        if "fps" in body and body.get("fps") is not None:
            fps_val = _parse_strict_float(body.get("fps"), "fps", 3.5, exclusive_min=0.0, max_value=60.0)
            frame_duration_ms = max(100, min(1500, int(round(1000.0 / fps_val))))
        elif "frame_duration_ms" in body and body.get("frame_duration_ms") is not None:
            frame_duration_ms = max(
                100,
                min(1500, _parse_strict_int(body.get("frame_duration_ms"), "frame_duration_ms", 280, min_value=1, max_value=10000)),
            )
        mode_badge = "LIVE 3D" if self.backend_mode == "live" else "SIM 3D"

        class _OfflineOrbitAdapter:
            def capture_viewport(
                self,
                *,
                dimension: str = "3d",
                camera_pose: dict[str, Any] | None = None,
                width: int = 640,
                height: int = 360,
            ) -> bytes:
                del dimension
                return render_offline_3d_preview_png(
                    nodes,
                    bounds_m,
                    camera_pose=camera_pose,
                    width=width,
                    height=height,
                    title="GODOT 3D ORBIT",
                )

        if self.backend_mode == "sim" and nodes:
            target_adapter: Any = _OfflineOrbitAdapter()
        else:
            target_adapter = self._adapter

        with self._lock:
            orbit = capture_orbit_turntable(
                target_adapter,
                bounds_m=bounds_m,
                preset=preset,
                frames=frames,
                width=width,
                height=height,
                elevation_deg=elevation_deg,
                frame_duration_ms=frame_duration_ms,
                mode_badge=mode_badge,
                store=self.studio_store,
            )

        quad_info = orbit["stored_quad"]
        gif_info = orbit["stored_gif"]
        self.events.emit(
            "studio_orbit",
            "workbench_studio",
            {
                "preset": orbit["preset"],
                "captured_frames": orbit["captured_frames"],
                "quad_filename": quad_info["filename"] if quad_info else None,
                "gif_filename": gif_info["filename"] if gif_info else None,
            },
        )
        return {
            "ok": True,
            "preset": orbit["preset"],
            "requested_frames": orbit["requested_frames"],
            "captured_frames": orbit["captured_frames"],
            "duration_ms": orbit["duration_ms"],
            "bounds_m": orbit["bounds_m"],
            "quad_size": orbit["quad_size"],
            "quad_qa": orbit["quad_qa"],
            "gif_qa": orbit["gif_qa"],
            "quad_filename": quad_info["filename"] if quad_info else None,
            "quad_url": f"/api/workbench/studio/media/{quad_info['filename']}" if quad_info else None,
            "gif_filename": gif_info["filename"] if gif_info else None,
            "gif_url": f"/api/workbench/studio/media/{gif_info['filename']}" if gif_info else None,
            "frames": orbit["frames"],
            "resources_written": 0,
        }

    def sync_studio_from_godot(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise StudioValidationError("同步请求必须为 JSON 对象。", code="INVALID_STUDIO_INPUT")
        prefix = str(payload.get("prefix") or "Arena")
        mode = str(payload.get("mode") or "topdown_xy")
        include_untagged = bool(payload.get("include_untagged", False))
        max_nodes = _parse_strict_int(
            payload.get("max_nodes"),
            "max_nodes",
            240,
            min_value=1,
            max_value=5000,
        )
        current_sketch = payload.get("current_sketch")
        if current_sketch is None:
            current_sketch = payload.get("sketch")
        if current_sketch is not None and not isinstance(current_sketch, Mapping):
            raise StudioValidationError("current_sketch 必须为草图对象。", code="INVALID_SKETCH")

        with self._lock:
            res = sync_from_godot(
                self._adapter,
                prefix=prefix,
                mode=mode,
                current_sketch=current_sketch,
                include_untagged=include_untagged,
                max_nodes=max_nodes,
            )
            self.events.emit(
                "studio_sync_probe",
                "workbench_studio",
                {
                    "prefix": res["prefix"],
                    "mode": res["mode"],
                    "matched_node_count": res["matched_node_count"],
                    "folded_child_count": res["folded_child_count"],
                    "summary": res["diff"]["summary"],
                },
            )
        return res

    def apply_studio_sync(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise StudioValidationError("合入请求必须为 JSON 对象。", code="INVALID_STUDIO_INPUT")
        sketch = payload.get("sketch") or payload.get("current_sketch")
        if not isinstance(sketch, Mapping):
            raise StudioValidationError("sketch 必须为对象。", code="INVALID_PARAMS")

        diff_items = payload.get("diff_items")
        if not isinstance(diff_items, list):
            raise StudioValidationError("diff_items 必须为数组。", code="INVALID_PARAMS")

        selected_ids = payload.get("selected_ids")
        if selected_ids is not None and (
            not isinstance(selected_ids, list) or not all(isinstance(s, str) for s in selected_ids)
        ):
            raise StudioValidationError("selected_ids 必须为字符串列表。", code="INVALID_PARAMS")

        merge_mode = str(payload.get("merge_mode") or "merge")
        res = apply_sync_merge(
            sketch,
            diff_items,
            selected_ids=selected_ids,
            merge_mode=merge_mode,
        )
        self.events.emit(
            "studio_sync_apply",
            "workbench_studio",
            {
                "merge_mode": res["merge_mode"],
                "applied": res["applied"],
                "blocked_locked_ids": res["blocked_locked_ids"],
            },
        )
        return res

    def resolve_media_path(self, filename: str) -> Path | None:
        if (
            not isinstance(filename, str)
            or not filename
            or "\x00" in filename
            or "/" in filename
            or "\\" in filename
            or ".." in filename
        ):
            return None
        candidate = (self.studio_store.media_dir / filename).resolve()
        root = self.studio_store.media_dir.resolve()
        if not candidate.is_relative_to(root) or not candidate.is_file():
            return None
        return candidate
