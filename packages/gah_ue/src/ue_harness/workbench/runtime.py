"""UE5 Agent Harness Desktop AI Workbench 核心运行时、一次性审批令牌与后端管理。"""

from __future__ import annotations

import base64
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
import re
import secrets
import socket
import tempfile
import threading
import time
from typing import Any, Literal
import uuid

import requests

from gah_core.readback import ReadbackLevel, parse_readback_level
from ue_harness.adapters.base import UEEngineAdapter
from ue_harness.adapters.sim_adapter import SimUEAdapter
from ue_harness.adapters.ue5_live_bridge import UE5LiveBridgeAdapter
from ue_harness.config import ALLOWED_LOOPBACK_HOST, HarnessConfig
from ue_harness.evals.ablation_runner import run_ablation
from ue_harness.evals.consistency_checker import verify_paper_consistency
from ue_harness.gateway.orchestrator import HarnessOrchestrator
from ue_harness.gateway.risk_gate import RiskGate
from ue_harness.mcp_host.tool_search import (
    CANONICAL_TOOLSETS,
    META_TOOLS,
    ToolSearchHost,
)
from ue_harness.models import BudgetConfig, HealthStatus, ToolCallRequest
from ue_harness.skill_validator.validator import AAIFValidator
from ue_harness.transactions.tx_middleware import TransactionMiddleware
from ue_harness.workbench.studio import StudioStore, StudioValidationError
from ue_harness.workbench.tool_zh_catalog import (
    annotate_meta_tool,
    annotate_toolset,
)

VALID_PROVIDERS: tuple[str, ...] = ("mock_demo", "openai_compat", "gemini")
VALID_BACKENDS: tuple[str, ...] = ("sim", "ue5_live")

_L1_ERROR_CODES: frozenset[str] = frozenset(
    {
        "INVALID_TOOL_NAME",
        "INVALID_PARAMS",
        "HIDDEN_SYSTEM_TOOL_FORBIDDEN",
        "UNKNOWN_TOOL",
        "UNKNOWN_META_TOOL",
        "INVALID_SCHEMA",
        "NON_LOOPBACK_ENDPOINT",
        "BANNED_API_EDITOR_LEVEL_LIBRARY",
        "LEFT_HAND_COORDINATE_VIOLATION",
        "NON_FINITE_NUMBER",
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
        "PIE_PERSISTENCE_BLOCKED",
        "UNSAFE_ACTION_OVERRIDE",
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


def _sha256_file(path: Path) -> str | None:
    if not path.is_file():
        return None
    return _sha256_bytes(path.read_bytes())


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
                _make_layer_entry("L3", "L3 Serial", "passed", "Executed serially"),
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
        _make_layer_entry("L3", "L3 Serial", "passed", "FIFO Game Thread"),
        _make_layer_entry("L4", "L4 Tx/Readback", "failed", detail, code=code),
    ]


def _derive_guardrail_layers(meta_name: str, result: Mapping[str, Any]) -> list[dict[str, Any]]:
    """根据 ToolSearchHost 返回结果推导五层安全护栏追踪轨迹。"""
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
            _make_layer_entry("L1", "L1 Schema", "passed", "Envelope & safety checks passed"),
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
    """按论文与 AblationRunner 同源口径计算扁平 50 工具与 Tool Search 4 元工具的 Token 对比。"""
    flat_tools: list[dict[str, Any]] = []
    for ts_name, ts_info in CANONICAL_TOOLSETS.items():
        for tool_def in ts_info["tools"]:
            flat_tools.append(
                {
                    "name": tool_def["name"],
                    "description": f"[{ts_name}] {tool_def['description']}",
                    "inputSchema": dict(tool_def["inputSchema"]),
                    "toolset": ts_name,
                }
            )
    flat_payload = {"tools": flat_tools}
    meta_payload = {"tools": [dict(t) for t in META_TOOLS]}

    flat_chars = len(json.dumps(flat_payload, ensure_ascii=False, sort_keys=True))
    meta_chars = len(json.dumps(meta_payload, ensure_ascii=False, sort_keys=True))
    flat_tokens = max(1, math.ceil(flat_chars / 4))
    meta_tokens = max(1, math.ceil(meta_chars / 4))
    savings_tokens = flat_tokens - meta_tokens
    savings_pct = round((savings_tokens / flat_tokens) * 100.0, 2) if flat_tokens > 0 else 0.0
    return {
        "flat_tool_count": len(flat_tools),
        "flat_schema_tokens": flat_tokens,
        "flat_raw_schema_chars": flat_chars,
        "meta_tool_count": len(META_TOOLS),
        "meta_schema_tokens": meta_tokens,
        "meta_raw_schema_chars": meta_chars,
        "savings_tokens": savings_tokens,
        "savings_percent": savings_pct,
    }


def resolve_settings_key(base: Mapping[str, Any], patch: Mapping[str, Any]) -> str:
    """An omitted key may only be reused by the same provider and endpoint."""
    if patch.get("api_key") is not None:
        return patch["api_key"]
    for field in ("provider", "base_url"):
        if patch.get(field) is not None and str(patch[field]).strip() != base[field]:
            return ""
    return base["api_key"]


@dataclass
class WorkbenchSettings:
    """Workbench 大模型与运行时配置（对外序列化严禁回显明文 api_key）。"""

    provider: Literal["mock_demo", "openai_compat", "gemini"] = "mock_demo"
    base_url: str = ""
    api_key: str = ""
    model: str = "mock-ue5-harness"
    temperature: float = 0.2
    # 0 表示不限制单轮工具调用次数；正整数则按指定轮次上限拦截
    max_tool_rounds: int = 0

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
            or self.max_tool_rounds < 0
        ):
            raise ValueError(
                f"max_tool_rounds must be an integer >= 0 (0 = unlimited), got {self.max_tool_rounds!r}."
            )

    def mask_api_key(self) -> str:
        """脱敏回显 API Key：空串返回空串，长度<=8返回***，其余保留前3后4位。"""
        key = self.api_key.strip()
        if not key:
            return ""
        if len(key) <= 8:
            return "***"
        return f"{key[:3]}...{key[-4:]}"

    def to_public_dict(self) -> dict[str, Any]:
        """返回安全脱敏后的公开字典（绝不包含明文 api_key）。"""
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
        """返回用于本地 `.harness/state/` 落盘的完整配置字典。"""
        return {
            "provider": self.provider,
            "base_url": self.base_url,
            "api_key": self.api_key,
            "model": self.model,
            "temperature": self.temperature,
            "max_tool_rounds": self.max_tool_rounds,
        }


class PendingApprovalStore:
    """线程安全的一次性、工具+参数指纹绑定的 DESTRUCTIVE_ASK 审批存储。"""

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
        """计算 `(tool_name.strip().lower(), sorted_args_without_approval_token)` 的确定性 SHA-256。"""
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
        """创建一条待人工审批的高危操作请求并返回脱敏公开记录。"""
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
        """按 approval_id 查询审批记录（自动触发过期状态刷新）。"""
        with self._lock:
            record = self._records.get(approval_id)
            if record is None:
                return None
            self._refresh_expiry_locked(record)
            return self._to_public_record(record)

    def approve(
        self, approval_id: str, *, ttl_s: float | None = None
    ) -> tuple[dict[str, Any], str]:
        """批准待审批请求并签发一次性 `wb-ask-*` 令牌；缺失抛 KeyError，过期/已决策抛 ValueError。"""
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
        """拒绝待审批请求；缺失抛 KeyError，过期/已决策抛 ValueError。"""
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
        """线程安全校验令牌存在性、状态、TTL 及工具/参数指纹；仅在完全匹配时消费一次。"""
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
                # 指纹不匹配时拒绝放行，且不破坏原本合法目标的待消费状态
                return False

            record["status"] = "consumed"
            record["consumed"] = True
            record["consumed_at_utc"] = _utc_now_iso()
            record["_token"] = None
            self._token_to_id.pop(clean_token, None)
            return True

    def list_pending(self) -> list[dict[str, Any]]:
        """返回当前仍有效的待审批请求列表（自动清理并标记过期条目）。"""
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
        """写入一条事件并返回深拷贝副本。"""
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
        """返回 `id > last_id` 的增量事件（最多 `limit` 条）。"""
        if limit <= 0:
            return []
        with self._lock:
            matched = [e for e in self._buffer if e["id"] > last_id][:limit]
            return [copy.deepcopy(e) for e in matched]


class WorkbenchRuntime:
    """UE5 Agent Harness 桌面工作台核心运行时（复用五层编排器、审批存储与审计事件环）。"""

    def __init__(
        self,
        workspace_root: Path | str,
        *,
        initial_backend: Literal["sim", "ue5_live"] = "sim",
        settings_path: Path | None = None,
        system_tools_port: int = 8765,
        workbench_port: int = 8766,
        readback_level: ReadbackLevel | None = None,
    ) -> None:
        if initial_backend not in VALID_BACKENDS:
            raise ValueError(
                f"Unsupported initial_backend {initial_backend!r}; expected one of {VALID_BACKENDS}."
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
        self.settings_path: Path = (
            Path(settings_path).resolve()
            if settings_path is not None
            else (self.workspace_root / ".harness" / "state" / "workbench_settings.json")
        )

        self._lock = threading.RLock()
        self.approvals = PendingApprovalStore()
        self.events = EventRingBuffer(maxlen=500)
        self.studio_store = StudioStore(self.workspace_root / ".harness" / "studio")
        self._sim_scene_path = self.studio_store.root_dir / "sim_world" / "v1.json"
        self._sim_studio_actors = self._load_sim_scene()
        self._sim_camera_pose: dict[str, list[float]] | None = None
        self._settings = self._load_settings()

        adapter, orch, host, _health = self._build_stack(initial_backend)
        self.backend_mode: Literal["sim", "ue5_live"] = initial_backend
        self._adapter: UEEngineAdapter = adapter
        self.orchestrator: HarnessOrchestrator = orch
        self.tool_host: ToolSearchHost = host

    def __enter__(self) -> WorkbenchRuntime:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def _close_adapter_resources(self, adapter: UEEngineAdapter | None) -> None:
        if adapter is None:
            return
        sess = getattr(adapter, "_session", None)
        if sess is not None and callable(getattr(sess, "close", None)):
            sess.close()

    def close(self) -> None:
        """释放编排器调度线程及适配器 HTTP 会话资源。"""
        with self._lock:
            self.orchestrator.close()
            self._close_adapter_resources(self._adapter)

    def _build_stack(
        self, mode: Literal["sim", "ue5_live"], *, connect_sim: bool = True
    ) -> tuple[UEEngineAdapter, HarnessOrchestrator, ToolSearchHost, HealthStatus | None]:
        adapter: UEEngineAdapter
        health: HealthStatus | None = None
        if mode == "sim":
            sim = SimUEAdapter(seed=42, workspace_root=self.workspace_root)
            if connect_sim:
                health = sim.connect()
            adapter = sim
        else:
            live = UE5LiveBridgeAdapter(enable_rc_python_fallback=True)
            live._session.trust_env = False
            adapter = live

        # 工作台交互创作模式解除默认 30 步预算卡死，避免复杂关卡/小游戏生成中途被硬截断
        # （核心 gah_core.models.BudgetConfig 默认值仍保持不变以兼容核心护栏测试与消融基线）
        workbench_budget = BudgetConfig(
            max_steps=1_000_000,
            max_tokens=100_000_000,
            max_cost_usd=1_000_000.0,
            max_consecutive_failures=10,
        )
        config = HarnessConfig(project_root=str(self.workspace_root), budget=workbench_budget)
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
        raw = json.loads(self.settings_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return WorkbenchSettings()
        return WorkbenchSettings(
            provider=raw.get("provider", "mock_demo"),
            base_url=raw.get("base_url", ""),
            api_key=raw.get("api_key", ""),
            model=raw.get("model", "mock-ue5-harness"),
            temperature=raw.get("temperature", 0.2),
            max_tool_rounds=raw.get("max_tool_rounds", 0),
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
            "error": copy.deepcopy(result.get("error")),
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
        """调用 ToolSearchHost 元工具，推导五层护栏轨迹并写入事件流（保持原生返回值契约）。"""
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

    def execute_internal_viewport_python(
        self,
        code: str,
        *,
        timeout_s: float = 20.0,
        prefer_rc_direct: bool = False,
    ) -> dict[str, Any]:
        """受 L1 AST 校验与串行锁保护的内部只读视口截屏/相机聚焦/实时回传通道（零 Agent 步数预算、不被熔断阻断）。

        当 `prefer_rc_direct=True` 且当前适配器为启用 RC 回退的 `UE5LiveBridgeAdapter` 且尚未建立
        8000 MCP 会话时，直连 30010 Remote Control 通道跳过 8000 端口超时试探，显著降低高频轮询延迟。
        """
        from ue_harness.gateway.schema_validator import SchemaValidator
        from ue_harness.models import ToolCallRequest

        SchemaValidator(strict_registry=False).validate(
            ToolCallRequest(
                call_id="internal_viewport_py",
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": code},
            )
        )
        with self._lock:
            if (
                prefer_rc_direct
                and isinstance(self._adapter, UE5LiveBridgeAdapter)
                and self._adapter.enable_rc_python_fallback
                and self._adapter._mcp_session_id is None
            ):
                try:
                    rc_res = self._adapter._rc_exec_action(
                        "execute_python", {"code": code}, float(timeout_s)
                    )
                    if isinstance(rc_res, dict):
                        inner_res = rc_res.get("result")
                        inner_ok = (
                            bool(inner_res.get("ok", True))
                            if isinstance(inner_res, Mapping)
                            else True
                        )
                        ok_flag = bool(rc_res.get("ok", True)) and bool(rc_res.get("success", True)) and inner_ok
                        err_val = rc_res.get("error") or (
                            inner_res.get("error") if isinstance(inner_res, Mapping) else None
                        )
                        return {
                            "ok": ok_flag,
                            "success": ok_flag,
                            "data": rc_res,
                            "error": None if ok_flag else err_val,
                        }
                except Exception as exc:
                    # 8000 MCP 未建立会话时，30010 直连超时/异常直接返回失败，避免再次重打 30010 造成双倍队头阻塞
                    return {
                        "ok": False,
                        "success": False,
                        "data": None,
                        "error": f"UE5 30010 直连通道执行异常：{exc}",
                    }
            res = self._adapter.execute_serial("execute_python", {"code": code}, float(timeout_s))
        return {
            "ok": bool(getattr(res, "success", False)),
            "success": bool(getattr(res, "success", False)),
            "data": getattr(res, "data", None),
            "error": getattr(res, "error", None),
        }

    def handle_mcp_rpc(
        self,
        payload: dict[str, Any],
        *,
        source: str = "external_mcp",
    ) -> dict[str, Any]:
        """在运行时串行锁保护下处理外部 JSON-RPC 2.0 请求并记录审计轨迹。"""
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
        self, mode: Literal["sim", "ue5_live"], *, force: bool = False
    ) -> dict[str, Any]:
        """校验并切换仿真/在线 UE5 后端，保留现有审批存储、事件环与配置。"""
        if mode not in VALID_BACKENDS:
            raise ValueError(
                f"Unsupported backend mode {mode!r}; expected one of {VALID_BACKENDS}."
            )

        new_adapter, new_orch, new_host, sim_health = self._build_stack(mode)
        committed = False
        try:
            health: HealthStatus
            if mode == "ue5_live":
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
                            "code": "UE5_LIVE_UNREACHABLE",
                            "message": health.error
                            or "UE5 live editor is not reachable on 127.0.0.1.",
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
                self.backend_mode = mode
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
                        "to": mode,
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
            "backend_mode": mode,
            "forced": bool(force),
            "health": dataclasses.asdict(health),
        }

    def _probe_single_port(
        self, name: str, port: int, protocol: str, http_url: str | None
    ) -> tuple[str, dict[str, Any]]:
        t0 = time.perf_counter()
        reachable = False
        http_status: int | None = None
        detail = ""
        try:
            with socket.create_connection((ALLOWED_LOOPBACK_HOST, port), timeout=0.5):
                reachable = True
        except OSError as exc:
            detail = str(exc)

        if reachable and http_url is not None:
            try:
                with requests.Session() as sess:
                    sess.trust_env = False
                    if name == "system_tools":
                        resp = sess.post(http_url, json={"action": "health"}, timeout=0.5)
                    else:
                        resp = sess.get(http_url, timeout=0.5)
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

    def probe_ports(self, *, force: bool = False) -> dict[str, Any]:
        """并发探测 127.0.0.1 上 8765/30010/30020/8000 四个本地端点（带 1.8s TTL 缓存，防高频轮询创建大量线程池）。"""
        now_ts = time.monotonic()
        cached = getattr(self, "_port_probe_cache", None)
        if not force and cached is not None and (now_ts - cached[0]) < 1.8:
            return copy.deepcopy(cached[1])
        targets = (
            (
                "system_tools",
                self.system_tools_port,
                "http",
                f"http://{ALLOWED_LOOPBACK_HOST}:{self.system_tools_port}/api/system-tools/",
            ),
            (
                "remote_control_http",
                30010,
                "http",
                f"http://{ALLOWED_LOOPBACK_HOST}:30010/remote/info",
            ),
            ("remote_control_ws", 30020, "ws", None),
            ("ue5_mcp", 8000, "http", f"http://{ALLOWED_LOOPBACK_HOST}:8000/mcp"),
        )
        with ThreadPoolExecutor(max_workers=len(targets)) as pool:
            results = dict(
                pool.map(lambda item: self._probe_single_port(*item), targets)
            )
        any_live = any(
            results[k]["reachable"]
            for k in ("remote_control_http", "remote_control_ws", "ue5_mcp")
        )
        snap = {
            "host": ALLOWED_LOOPBACK_HOST,
            "checked_at_utc": _utc_now_iso(),
            "ports": results,
            "any_ue5_live_reachable": any_live,
        }
        self._port_probe_cache = (now_ts, snap)
        return copy.deepcopy(snap)

    def get_status_snapshot(self) -> dict[str, Any]:
        """返回后端模式、端口探测、预算状态、Token 对比、待审批数与事件游标快照。"""
        with self._lock:
            backend_mode = self.backend_mode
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

        return {
            "backend_mode": backend_mode,
            "workbench_port": self.workbench_port,
            "system_tools_port": self.system_tools_port,
            "ports": self.probe_ports(),
            "budget": budget_snap,
            "token_stats": compute_tool_token_stats(),
            "pending_approval_count": len(self.approvals.list_pending()),
            "event_cursor": self.events.cursor,
            "settings": settings_pub,
        }

    def get_catalog_summary(self) -> dict[str, Any]:
        """返回 16 个语义工具集、全部 50 个工具 Schema（附中文注释）以及扁平与元工具的 Token 对比。"""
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
            "token_comparison": compute_tool_token_stats(),
        }

    def get_settings(self, masked: bool = True) -> dict[str, Any]:
        """读取当前工作台配置；默认脱敏回显，绝不暴露明文 api_key。"""
        with self._lock:
            if masked:
                return self._settings.to_public_dict()
            return {
                **self._settings.to_public_dict(),
                "api_key": self._settings.api_key,
            }

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        """校验并原子落盘更新配置到 `.harness/state/workbench_settings.json`，返回脱敏结果。"""
        if not isinstance(patch, dict):
            raise ValueError("Settings patch must be a dict.")

        with self._lock:
            cur = self._settings
            updated = WorkbenchSettings(
                provider=patch.get("provider", cur.provider),
                base_url=patch.get("base_url", cur.base_url),
                api_key=resolve_settings_key(cur.to_storage_dict(), patch),
                model=patch.get("model", cur.model),
                temperature=patch.get("temperature", cur.temperature),
                max_tool_rounds=patch.get("max_tool_rounds", cur.max_tool_rounds),
            )
            self._persist_settings(updated)
            self._settings = updated
            public_dict = updated.to_public_dict()
            self.events.emit("settings_updated", "workbench_runtime", public_dict)
            return public_dict

    def get_ablation_summary(self) -> dict[str, Any]:
        """只读加载仓库基线 `evals/results/ablation_results.json` 及文件 SHA-256。"""
        results_dir = self.workspace_root / "evals" / "results"
        json_path = results_dir / "ablation_results.json"
        md_path = results_dir / "ablation_report.md"
        json_sha = _sha256_file(json_path)
        md_sha = _sha256_file(md_path)
        if json_sha is None:
            return {
                "exists": False,
                "path": str(json_path),
                "sha256": None,
                "report_md_sha256": md_sha,
                "task_count": 0,
                "seed": None,
                "determinism_verified": False,
                "modes": {},
            }

        data = json.loads(json_path.read_text(encoding="utf-8"))
        return {
            "exists": True,
            "path": str(json_path),
            "sha256": json_sha,
            "report_md_sha256": md_sha,
            "task_count": data.get("task_count", 0),
            "seed": data.get("seed", 42),
            "determinism_verified": bool(data.get("determinism_verified", False)),
            "modes": data.get("modes", {}),
        }

    def run_reproducible_ablation(self, seed: int = 42) -> dict[str, Any]:
        """在隔离临时目录运行可复现消融并与仓库基线进行 SHA-256 逐字节比对（绝不覆盖基线）。"""
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise ValueError(f"seed must be an integer, got {seed!r}.")

        results_dir = self.workspace_root / "evals" / "results"
        base_json_sha = _sha256_file(results_dir / "ablation_results.json")
        base_md_sha = _sha256_file(results_dir / "ablation_report.md")

        with tempfile.TemporaryDirectory(prefix="ue_wb_ablation_") as tmp_dir_str:
            tmp_dir = Path(tmp_dir_str)
            report = run_ablation(
                output_dir=tmp_dir,
                workspace_root=self.workspace_root,
                seed=seed,
                write_reports=True,
            )
            gen_json_sha = _sha256_file(tmp_dir / "ablation_results.json")
            gen_md_sha = _sha256_file(tmp_dir / "ablation_report.md")

        json_match = (
            base_json_sha is not None
            and gen_json_sha is not None
            and hmac.compare_digest(base_json_sha, gen_json_sha)
        )
        md_match = (
            base_md_sha is not None
            and gen_md_sha is not None
            and hmac.compare_digest(base_md_sha, gen_md_sha)
        )
        baseline_match = json_match and md_match
        determinism_verified = bool(report.get("determinism_verified", False))

        self.events.emit(
            "ablation_run",
            "workbench_runtime",
            {
                "seed": seed,
                "task_count": report.get("task_count", 0),
                "determinism_verified": determinism_verified,
                "baseline_sha256_match": baseline_match,
            },
        )
        return {
            "success": True,
            "ok": True,
            "seed": seed,
            "task_count": report.get("task_count", 0),
            "determinism_verified": determinism_verified,
            "baseline_sha256_match": baseline_match,
            "json_sha256_match": json_match,
            "markdown_sha256_match": md_match,
            "generated_sha256": {
                "ablation_results.json": gen_json_sha,
                "ablation_report.md": gen_md_sha,
            },
            "baseline_sha256": {
                "ablation_results.json": base_json_sha,
                "ablation_report.md": base_md_sha,
            },
            "modes": report.get("modes", {}),
            "report": report,
        }

    def run_self_checks(self) -> dict[str, Any]:
        """执行论文一致性与 AAIF 技能规范自检，返回聚合 JSON 报告。"""
        paper_report = verify_paper_consistency(root=self.workspace_root)
        skills_report = AAIFValidator(self.workspace_root).validate()
        paper_dict = paper_report.to_dict()
        skills_dict = skills_report.to_dict()
        passed = bool(paper_report.passed and skills_report.passed)

        self.events.emit(
            "self_check",
            "workbench_runtime",
            {
                "passed": passed,
                "paper_passed": bool(paper_report.passed),
                "skills_passed": bool(skills_report.passed),
                "paper_error_count": len(paper_report.errors),
                "skills_error_count": len(skills_report.errors),
            },
        )
        return {
            "passed": passed,
            "ok": passed,
            "checked_at_utc": _utc_now_iso(),
            "paper": paper_dict,
            "skills": skills_dict,
        }

    # ------------------------------------------------------------------
    # Sim 世界与增量基准独立保存，重启后仍能辨识尚未同步的场景修改。
    # ------------------------------------------------------------------

    def _load_sim_scene(self) -> list[dict[str, Any]] | None:
        try:
            actors = json.loads(self._sim_scene_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError):
            return None
        if not isinstance(actors, list) or not all(isinstance(a, dict) for a in actors):
            return None
        return actors

    def _sim_scene(self) -> list[dict[str, Any]]:
        if self._sim_studio_actors is None:
            # An unreadable world must not be mistaken for an empty one.
            raise StudioValidationError("Sim 场景快照读取失败。", code="INCOMPLETE_PROBE")
        return self._sim_studio_actors

    def _save_sim_scene(self, actors: list[dict[str, Any]]) -> int:
        self.studio_store._atomic_write_json(self._sim_scene_path, actors)
        self._sim_studio_actors = actors
        return len(actors)

    def record_sim_incremental_execution(self, script: str) -> int:
        """Mirror the server-compiled batch after execute_python succeeds. Never eval the script."""
        from .level_sync import build_sim_scene_actors_from_compiled
        from .semantic_fusion import valid_entity_uid

        match = re.search(r'^_CFG = json\.loads\(base64\.b64decode\("([A-Za-z0-9+/=]+)"\)', script, re.M)
        try:
            cfg = json.loads(base64.b64decode(match[1], validate=True)) if match else None
        except ValueError:
            cfg = None
        if (not isinstance(cfg, dict) or cfg.get("recipe_id") != "sketch_blockout"
                or cfg.get("clean_previous") is not False or not cfg.get("prefix")
                or not re.fullmatch(r"[0-9a-f]{64}", str(cfg.get("scope_hash")))
                or not isinstance(cfg.get("delete_uids"), list)
                or any(not valid_entity_uid(uid) for uid in cfg["delete_uids"])):
            raise StudioValidationError("无效的 Sim 增量批次。", code="INVALID_SCOPE")

        prefix = cfg["prefix"]
        required = {"UEH_Studio", "UEH_Studio_" + prefix, "UEH_Recipe_sketch_blockout",
                    "UEH_Scope_" + cfg["scope_hash"]}
        if cfg.get("clean_floor_tag"):
            required.add(cfg["clean_floor_tag"])
        wanted = {"UEH_EntityUid_" + uid for uid in cfg["delete_uids"]}
        spawned = build_sim_scene_actors_from_compiled({"spawn_cfg": cfg}, prefix=prefix)

        def selected(actor: dict[str, Any], seen: set[tuple[str, str]]) -> bool:
            tags = [str(t) for t in actor.get("tags") or []]
            if not required.issubset(tags) or not wanted.intersection(tags):
                return False
            ids = [t for t in tags if t.startswith("UEH_EntityUid_")]
            roles = [t for t in tags if t.startswith("UEH_Role_")]
            scopes = [t for t in tags if t.startswith("UEH_Scope_")]
            if (len(ids) != 1 or len(roles) != 1 or len(scopes) != 1
                    or roles[0] == "UEH_Role_" or (ids[0], roles[0]) in seen):
                raise StudioValidationError("Sim Actor 身份不明确。", code="INCOMPLETE_PROBE")
            if roles[0].startswith("UEH_Role_kit_"):
                parts = [t for t in tags if t.startswith("UEH_Part_")]
                pid = roles[0].removeprefix("UEH_Role_kit_")
                if not pid or parts != ["UEH_Part_" + pid] or actor.get("part_id") != pid:
                    raise StudioValidationError("Sim Kit 零件身份不匹配。", code="INCOMPLETE_PROBE")
            seen.add((ids[0], roles[0]))
            return True

        with self._lock:
            seen: set[tuple[str, str]] = set()
            kept = [a for a in self._sim_scene() if not selected(a, seen)]
            seen.clear()
            if not all(selected(a, seen) for a in spawned):
                raise StudioValidationError("Sim 增量对象超出作用域。", code="INCOMPLETE_PROBE")
            return self._save_sim_scene(kept + spawned)

    def record_sim_studio_execution(
        self,
        prefix: str,
        actors: list[dict[str, Any]],
        *,
        clean_previous: bool = True,
        clean_floor_tag: str = "",
    ) -> int:
        """在 Sim 模式下按与 UE5 一致的双重/三重标签锁记录 Studio 直出场景快照。"""
        studio_tag = f"UEH_Studio_{prefix}"
        with self._lock:
            existing_scene = self._sim_scene()
            if clean_previous:
                kept: list[dict[str, Any]] = []
                for existing in existing_scene:
                    etags = set(str(t) for t in (existing.get("tags") or []))
                    is_target = (
                        "UEH_Studio" in etags
                        and studio_tag in etags
                        and (not clean_floor_tag or clean_floor_tag in etags)
                    )
                    if not is_target:
                        kept.append(existing)
                existing_scene = kept
            return self._save_sim_scene(existing_scene + copy.deepcopy(actors))

    def get_sim_studio_actors(
        self,
        prefix: str,
        *,
        include_untagged: bool = False,
    ) -> list[dict[str, Any]]:
        """按与 UE5 实机探针一致的标签规则过滤返回 Sim 场景快照副本。"""
        studio_tag = f"UEH_Studio_{prefix}"
        with self._lock:
            studio_matched: list[dict[str, Any]] = []
            ext_matched: list[dict[str, Any]] = []
            for item in self._sim_scene():
                tags = set(str(t) for t in (item.get("tags") or []))
                if "UEH_TransientCaptureActor" in tags:
                    continue
                if "UEH_Studio" in tags and studio_tag in tags:
                    rec = copy.deepcopy(item)
                    rec["is_studio"] = True
                    studio_matched.append(rec)
                elif include_untagged and "UEH_Studio" not in tags:
                    rec = copy.deepcopy(item)
                    rec["is_studio"] = False
                    ext_matched.append(rec)
            return studio_matched + ext_matched

    def mutate_sim_studio_actors(self, fn: Any) -> list[dict[str, Any]]:
        """在锁保护下对 Sim 场景快照执行原地变更（用于单测或仿真演练）。"""
        with self._lock:
            scene = copy.deepcopy(self._sim_scene())
            updated = fn(scene)
            self._save_sim_scene(updated if isinstance(updated, list) else scene)
            return copy.deepcopy(self._sim_scene())

    def set_sim_camera_pose(self, pose: Mapping[str, Any] | None) -> None:
        """在 Sim 模式下记录虚拟编辑器视口相机位姿（供聚焦与实时雷达闭环测试）。"""
        with self._lock:
            if pose is None:
                self._sim_camera_pose = None
            else:
                self._sim_camera_pose = {
                    "location": [float(v) for v in (pose.get("location") or [0.0, 0.0, 400.0])[:3]],
                    "rotation": [float(v) for v in (pose.get("rotation") or [-30.0, 45.0, 0.0])[:3]],
                }

    def get_sim_camera_pose(self) -> dict[str, list[float]] | None:
        """读取 Sim 模式虚拟视口相机位姿副本。"""
        with self._lock:
            return copy.deepcopy(self._sim_camera_pose) if self._sim_camera_pose is not None else None
