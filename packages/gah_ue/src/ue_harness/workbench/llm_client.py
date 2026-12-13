"""UE5 Agent Harness Workbench 多协议大模型对话引擎与严格串行工具执行循环。"""

from __future__ import annotations

import base64
from collections.abc import Iterator, Mapping, Sequence
import contextlib
import copy
import dataclasses
from dataclasses import dataclass, field
import hashlib
import inspect
import json
from pathlib import Path
import re
import threading
import time
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote, quote_plus, urlparse
import uuid

import requests

from gah_core.vision.encode import encode_capture_for_llm
from ue_harness.workbench.runtime import VALID_PROVIDERS, compute_tool_token_stats, resolve_settings_key
from ue_harness.gateway.risk_gate import READ_PREFIXES, READ_TOOLS
from ue_harness.workbench.studio_collab import (
    build_studio_collab_system_appendix,
    extract_studio_ops_from_reply,
    plan_mock_studio_ops,
    sanitize_studio_context,
)

if TYPE_CHECKING:
    from ue_harness.workbench.runtime import WorkbenchRuntime

WORKBENCH_SYSTEM_PROMPT: str = (
    "You are the UE5 Agent Harness assistant (`Model proposes — Harness executes`) for Unreal Engine 5.8.4.\n"
    "Core Invariants (from AGENTS.md):\n"
    "1. Progressive 4 Meta-Tools Discovery: Only 4 meta-tools are exposed (`list_toolsets`, `describe_toolsets`, "
    "`describe_tools`, `call_tool`). Always discover toolsets/schemas before invoking `call_tool`.\n"
    "2. Left-Handed Z-Up Coordinates: Strictly Z-up / X-forward / Y-right (1 UU = 1 cm), rotation (Pitch, Yaw, Roll) "
    "in degrees, finite non-zero scales; never pass NaN/Inf.\n"
    "3. Strict Game Thread Serial Execution: All mutations execute serially FIFO on the Game Thread via SerialDispatcher. "
    "Propose tool calls cleanly; never assume parallel mutation; batch >=5 homogeneous ops via `execute_python` or batch tools.\n"
    "4. Write -> Read-Back -> Diff: Every transactional property write runs inside `ScopedEditorTransaction` + `Modify()` "
    "with immediate readback verification to catch silent no-ops; never use deprecated `EditorLevelLibrary`.\n"
    "5. PIE Persistence Ban & Undo Safety: NEVER save assets or levels (`save_current_level`, `save_assets`) while "
    "PIE (`is_pie_active=True`) is active; PIE runtime paths require `UEDPIE_X_` prefix handling.\n"
    "6. /Source/ Lock & Risk Gates: C++ edits are strictly locked to `/Source/` (or `Plugins/<name>/Source/`). "
    "Destructive operations (>10 asset deletions/redirectors, `.ini`/`.uproject` edits) trigger `DESTRUCTIVE_APPROVAL_REQUIRED` "
    "and require explicit human approval. Keep all local endpoints strictly on `127.0.0.1`.\n"
    "Reply concisely in Simplified Chinese, citing real observed tool outputs, errors, and verification results."
)

_DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
_DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
_DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com"
_DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
_EXTERNAL_HTTP_TIMEOUT_S = 60
_TEST_CONNECTION_TIMEOUT_S = 15

_SILENT_NOOP_DEMO_ACTOR = "/Game/Maps/Main:SM_SilentNoOp_Demo"
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_MAX_ATTACHMENT_PNG_BYTES = 4 * 1024 * 1024
_ATTACHMENT_META_KEYS: tuple[str, ...] = (
    "sketch_id",
    "filename",
    "mime_type",
    "url",
    "path",
    "width",
    "height",
    "mode",
    "source",
)
_CLEANED_ATTACHMENT_NOTE = "[附件草图已清理，保留纯文本摘要]"
_VISION_400_HINT = (
    "（提示：当前模型可能不支持视觉图片输入，"
    "提示词中已包含纯文本草图摘要，可取消勾选附带图片后重试。）"
)


class LLMProviderError(Exception):
    """外部或本地大模型协议调用异常（错误消息已强制脱敏）。"""


@dataclass
class ToolCallProposal:
    """大模型单次提议的工具调用。"""

    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class ProviderTurn:
    """大模型单轮响应（文本回复与待执行工具调用列表）。"""

    assistant_text: str
    tool_calls: list[ToolCallProposal] = field(default_factory=list)
    raw_usage: dict[str, Any] = field(default_factory=dict)


@dataclass
class ChatTurnResult:
    """Workbench 对话轮次对外返回契约。"""

    status: Literal["completed", "awaiting_approval", "error"]
    reply: str
    tool_trace: list[dict[str, Any]]
    pending_approval: dict[str, Any] | None
    token_stats: dict[str, Any]
    error: str | None = None
    studio_patch: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        """转换为可 JSON 序列化的字典副本（未产生画板补丁时省略 studio_patch 以保持旧契约兼容）。"""
        data = copy.deepcopy(dataclasses.asdict(self))
        if data.get("studio_patch") is None:
            data.pop("studio_patch", None)
        return data


def _scrub_secret(text: str, secret: str = "") -> str:
    """彻底擦除文本中可能出现的多形态 API Key（明文、URL 编码、Bearer 与 key= 参数）。"""
    if not isinstance(text, str):
        text = str(text)
    cleaned = text
    candidates: list[str] = []
    if secret:
        candidates.append(secret)
        stripped = secret.strip()
        if stripped:
            candidates.append(stripped)
            candidates.append(quote(stripped, safe=""))
            candidates.append(quote_plus(stripped))
    for item in dict.fromkeys(c for c in candidates if c):
        cleaned = cleaned.replace(item, "***")
    cleaned = re.sub(r"([?&]key=)[^&\s\"']+", r"\1***", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"(Bearer\s+)[^\s\"']+", r"\1***", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(
        r"(x-goog-api-key[:=]\s*)[^\s\"']+", r"\1***", cleaned, flags=re.IGNORECASE
    )
    return cleaned


def _sanitize_tool_arguments(arguments: Mapping[str, Any] | None) -> dict[str, Any]:
    """返回递归剥离 approval_token 后的深拷贝参数字典，防止一次性令牌落入历史或日志。"""
    if not isinstance(arguments, Mapping):
        return {}

    def _strip(node: Any) -> Any:
        if isinstance(node, Mapping):
            return {
                k: _strip(v)
                for k, v in node.items()
                if k != "approval_token"
            }
        if isinstance(node, list):
            return [_strip(item) for item in node]
        return copy.deepcopy(node)

    return _strip(arguments)


def _is_loopback_http_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.hostname == "127.0.0.1"


@contextlib.contextmanager
def _http_session_for_url(
    url: str, session: requests.Session | None = None
) -> Iterator[requests.Session]:
    """获取 requests.Session；自建会话对 127.0.0.1 强制 trust_env=False，外网保持 trust_env=True。"""
    if session is not None:
        yield session
        return
    with requests.Session() as owned_sess:
        owned_sess.trust_env = not _is_loopback_http_url(url)
        yield owned_sess


def _strip_additional_properties(node: Any) -> Any:
    """递归移除 JSON Schema 中的 additionalProperties 字段以兼容 Gemini functionDeclarations。"""
    if isinstance(node, dict):
        return {
            k: _strip_additional_properties(v)
            for k, v in node.items()
            if k != "additionalProperties"
        }
    if isinstance(node, list):
        return [_strip_additional_properties(item) for item in node]
    return copy.deepcopy(node)


def _extract_http_error_detail(resp: requests.Response, secret: str) -> str:
    """从 HTTP 错误响应提取并脱敏简明错误描述。"""
    detail = ""
    try:
        body = resp.json()
        if isinstance(body, dict):
            err_obj = body.get("error")
            if isinstance(err_obj, dict) and err_obj.get("message"):
                detail = str(err_obj["message"])
            elif isinstance(err_obj, str):
                detail = err_obj
            elif body.get("message"):
                detail = str(body["message"])
            else:
                detail = json.dumps(body, ensure_ascii=False)[:300]
        else:
            detail = str(body)[:300]
    except Exception:
        detail = (getattr(resp, "text", "") or "")[:300]
    return _scrub_secret(detail.strip(), secret)


def _clamp_max_rounds(raw: Any, default: int = 0) -> int:
    """解析单轮工具调用轮次上限：0 或负数表示无限制，正整数按实际数值生效（不再硬卡 20 轮）。"""
    if raw is None or raw == "":
        return 0
    if isinstance(raw, bool) or not isinstance(raw, int):
        try:
            val = int(raw)
        except (TypeError, ValueError):
            val = default
    else:
        val = raw
    return 0 if val <= 0 else val


def _clamp_temperature(raw: Any, default: float = 0.2) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return default
    val = float(raw)
    return max(0.0, min(2.0, val))


def _find_latest_active_attachment_index(messages: Sequence[Mapping[str, Any]]) -> int:
    """定位最新一条 role=='user'、attachments 非空且未跳过的消息索引；无匹配返回 -1。"""
    for idx in range(len(messages) - 1, -1, -1):
        msg = messages[idx]
        if not isinstance(msg, Mapping):
            continue
        if msg.get("role") != "user" or msg.get("attachments_skipped"):
            continue
        atts = msg.get("attachments")
        if isinstance(atts, (list, tuple)) and len(atts) > 0:
            return idx
    return -1


def _is_safe_attachment_filename(filename: Any) -> bool:
    if not isinstance(filename, str) or not filename:
        return False
    if "\x00" in filename or "/" in filename or "\\" in filename or ".." in filename:
        return False
    return filename not in (".", "..") and Path(filename).name == filename


def _read_attachment_png_bytes(
    att: Mapping[str, Any],
    *,
    sketches_root: Path | None = None,
) -> bytes | None:
    """按需从受控草图目录只读加载 PNG 原始字节并校验路径隔离、魔数与 4 MiB 上限。"""
    if not isinstance(att, Mapping):
        return None

    raw_filename = att.get("filename")
    raw_path = att.get("path")
    has_filename = raw_filename is not None and raw_filename != ""

    if has_filename and not _is_safe_attachment_filename(raw_filename):
        return None

    candidate: Path | None = None
    if sketches_root is not None:
        try:
            root_resolved = Path(sketches_root).resolve()
        except (OSError, ValueError):
            return None
        if has_filename:
            try:
                candidate = (root_resolved / str(raw_filename)).resolve()
            except (OSError, ValueError):
                return None
        elif isinstance(raw_path, str) and raw_path and "\x00" not in raw_path:
            try:
                candidate = Path(raw_path).resolve()
            except (OSError, ValueError):
                return None
        else:
            return None
        if not candidate.is_relative_to(root_resolved):
            return None
    else:
        if not isinstance(raw_path, str) or not raw_path or "\x00" in raw_path:
            return None
        try:
            candidate = Path(raw_path).resolve()
        except (OSError, ValueError):
            return None
        if has_filename and candidate.name != str(raw_filename):
            return None

    try:
        if not candidate.is_file():
            return None
        size = candidate.stat().st_size
        if size < len(_PNG_SIGNATURE) or size > _MAX_ATTACHMENT_PNG_BYTES:
            return None
        raw_bytes = candidate.read_bytes()
    except OSError:
        return None

    if len(raw_bytes) > _MAX_ATTACHMENT_PNG_BYTES or not raw_bytes.startswith(_PNG_SIGNATURE):
        return None
    return raw_bytes


def _encode_attachment_for_llm(
    raw_bytes: bytes,
    *,
    declared_mime: str = "image/png",
) -> tuple[str, str]:
    """对发给大模型的合法 PNG 附件执行降分辨率与双编码择小；非合法 PNG 占位串安全透传。"""
    norm_mime = (declared_mime or "image/png").strip() or "image/png"
    is_png_candidate = (
        norm_mime.lower() == "image/png" or raw_bytes.startswith(_PNG_SIGNATURE)
    )
    if is_png_candidate:
        try:
            encoded_bytes, encoded_mime = encode_capture_for_llm(raw_bytes)
            return base64.b64encode(encoded_bytes).decode("ascii"), encoded_mime
        except ValueError:
            # 兜底策略：对既有单测中仅有 PNG 魔数与截断 IDAT 的伪 PNG 占位字节保持原样透传，
            # 避免破坏历史单测契约；磁盘原始 PNG 文件始终只读不改写。
            pass
    return base64.b64encode(raw_bytes).decode("ascii"), norm_mime


def _load_attachment_for_llm(
    att: Mapping[str, Any],
    *,
    sketches_root: Path | None = None,
) -> tuple[str, str] | None:
    """只读加载附件并转换为发往模型的 (base64, mime_type)，绝不改写磁盘原图。"""
    raw_bytes = _read_attachment_png_bytes(att, sketches_root=sketches_root)
    if raw_bytes is None:
        return None
    declared_mime = str(att.get("mime_type") or "image/png")
    return _encode_attachment_for_llm(raw_bytes, declared_mime=declared_mime)


def _load_attachment_base64(
    att: Mapping[str, Any],
    *,
    sketches_root: Path | None = None,
) -> str | None:
    """按需从受控草图目录读取 PNG 并校验路径隔离、魔数与 4 MiB 上限后编码为 base64。"""
    loaded = _load_attachment_for_llm(att, sketches_root=sketches_root)
    return loaded[0] if loaded is not None else None


def _format_omitted_attachment_note(att: Mapping[str, Any]) -> str:
    """生成更早轮次历史草图附件的纯文本降级占位。"""
    filename = str(att.get("filename") or att.get("sketch_id") or "sketch.png")
    mode = str(att.get("mode") or "topdown_xy")
    try:
        w_raw = att.get("width")
        w_val = int(w_raw) if w_raw is not None and not isinstance(w_raw, bool) else 0
    except (TypeError, ValueError):
        w_val = 0
    try:
        h_raw = att.get("height")
        h_val = int(h_raw) if h_raw is not None and not isinstance(h_raw, bool) else 0
    except (TypeError, ValueError):
        h_val = 0
    return f"[历史草图附件已省略: {filename} ({mode} {w_val}x{h_val})，详见该轮文本摘要]"


def _append_text_notes(base_text: str, notes: list[str]) -> str:
    if not notes:
        return base_text
    note_block = "\n".join(notes)
    return f"{base_text}\n{note_block}" if base_text else note_block


def _prepare_user_message_content(
    msg: Mapping[str, Any],
    idx: int,
    latest_active_idx: int,
    *,
    sketches_root: Path | None = None,
) -> tuple[str, list[tuple[Mapping[str, Any], str, str]]]:
    """统一解析单条用户消息的文本正文与仅限最新活跃轮次编码的 (att, base64, mime_type) 列表。"""
    base_text = str(msg.get("content") or "")
    atts = msg.get("attachments")
    if not isinstance(atts, (list, tuple)) or not atts:
        return base_text, []

    if idx != latest_active_idx:
        placeholders = [
            _format_omitted_attachment_note(att)
            for att in atts
            if isinstance(att, Mapping)
        ]
        return _append_text_notes(base_text, placeholders), []

    loaded: list[tuple[Mapping[str, Any], str, str]] = []
    had_missing = False
    for att in atts:
        if not isinstance(att, Mapping):
            had_missing = True
            continue
        encoded = _load_attachment_for_llm(att, sketches_root=sketches_root)
        if encoded is None:
            had_missing = True
            continue
        b64, mime = encoded
        loaded.append((att, b64, mime))

    notes = [_CLEANED_ATTACHMENT_NOTE] if had_missing else []
    return _append_text_notes(base_text, notes), loaded


def _sanitize_attachments(
    attachments: Sequence[Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    """深拷贝并仅保留白名单元数据键，严禁任何 raw base64 写入会话历史。"""
    if not attachments:
        return []
    cleaned: list[dict[str, Any]] = []
    for att in attachments:
        if not isinstance(att, Mapping):
            continue
        item: dict[str, Any] = {}
        for key in _ATTACHMENT_META_KEYS:
            if key not in att:
                continue
            val = copy.deepcopy(att[key])
            if key == "url" and isinstance(val, str) and val.strip().lower().startswith("data:"):
                continue
            if key == "source" and str(val or "sketch").strip().lower() == "sketch":
                continue
            item[key] = val
        if item:
            cleaned.append(item)
    return cleaned


def _resolve_sketches_root(
    provider_obj: Any,
    settings: Mapping[str, Any],
    explicit_root: Path | None,
) -> Path | None:
    if explicit_root is not None:
        return Path(explicit_root)
    inst_root = getattr(provider_obj, "sketches_root", None)
    if inst_root is not None:
        return Path(inst_root)
    settings_root = settings.get("sketches_root") if isinstance(settings, Mapping) else None
    if isinstance(settings_root, (Path, str)) and str(settings_root).strip():
        return Path(settings_root)
    return None


def _provider_supports_sketches_root(provider_obj: Any) -> bool:
    complete_fn = getattr(provider_obj, "complete", None)
    if not callable(complete_fn):
        return False
    try:
        sig = inspect.signature(complete_fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == "sketches_root":
            return True
    return False


class OpenAICompatProvider:
    """OpenAI Chat Completions 兼容协议适配器（纯 requests，支持宿主代理）。"""

    def __init__(self, sketches_root: Path | None = None) -> None:
        self.sketches_root: Path | None = (
            Path(sketches_root) if sketches_root is not None else None
        )

    @staticmethod
    def _normalize_endpoints(base_url: str) -> tuple[str, str]:
        raw = (base_url or "").strip() or _DEFAULT_OPENAI_BASE_URL
        lower = raw.lower()
        if not (lower.startswith("http://") or lower.startswith("https://")):
            raise LLMProviderError(
                "OpenAI 兼容接口 base_url 必须以 http:// 或 https:// 开头。"
            )
        trimmed = raw.rstrip("/")
        if trimmed.endswith("/chat/completions"):
            chat_url = trimmed
            models_url = trimmed[: -len("/chat/completions")] + "/models"
        elif trimmed.endswith("/v1"):
            chat_url = f"{trimmed}/chat/completions"
            models_url = f"{trimmed}/models"
        else:
            chat_url = f"{trimmed}/v1/chat/completions"
            models_url = f"{trimmed}/v1/models"
        return chat_url, models_url

    @staticmethod
    def _format_tools(meta_tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        formatted: list[dict[str, Any]] = []
        for tool in meta_tools:
            formatted.append(
                {
                    "type": "function",
                    "function": {
                        "name": str(tool["name"]),
                        "description": str(tool.get("description", "")),
                        "parameters": copy.deepcopy(
                            tool.get("inputSchema")
                            or {"type": "object", "properties": {}}
                        ),
                    },
                }
            )
        return formatted

    @staticmethod
    def _format_messages(
        messages: list[dict[str, Any]],
        *,
        sketches_root: Path | None = None,
    ) -> list[dict[str, Any]]:
        latest_active_idx = _find_latest_active_attachment_index(messages)
        out: list[dict[str, Any]] = []
        for idx, msg in enumerate(messages):
            role = msg.get("role", "user")
            if role == "system":
                out.append({"role": role, "content": str(msg.get("content") or "")})
            elif role == "user":
                text_out, loaded_images = _prepare_user_message_content(
                    msg, idx, latest_active_idx, sketches_root=sketches_root
                )
                if loaded_images:
                    parts: list[dict[str, Any]] = [{"type": "text", "text": text_out}]
                    for _att, b64, mime in loaded_images:
                        parts.append(
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:{mime};base64,{b64}"},
                            }
                        )
                    out.append({"role": "user", "content": parts})
                else:
                    out.append({"role": "user", "content": text_out})
            elif role == "assistant":
                tcs = msg.get("tool_calls") or []
                if tcs:
                    formatted_tcs = [
                        {
                            "id": str(tc["id"]),
                            "type": "function",
                            "function": {
                                "name": str(tc["name"]),
                                "arguments": json.dumps(
                                    tc.get("arguments") or {}, ensure_ascii=False
                                ),
                            },
                        }
                        for tc in tcs
                    ]
                    content_val = msg.get("content")
                    out.append(
                        {
                            "role": "assistant",
                            "content": content_val if content_val else None,
                            "tool_calls": formatted_tcs,
                        }
                    )
                else:
                    out.append(
                        {"role": "assistant", "content": str(msg.get("content") or "")}
                    )
            elif role == "tool":
                raw_content = msg.get("content", "")
                content_str = (
                    raw_content
                    if isinstance(raw_content, str)
                    else json.dumps(raw_content, ensure_ascii=False, default=str)
                )
                out.append(
                    {
                        "role": "tool",
                        "tool_call_id": str(msg.get("tool_call_id") or ""),
                        "content": content_str,
                    }
                )
        return out

    @staticmethod
    def _parse_tool_arguments(fn_name: str, raw_args: Any, api_key: str) -> dict[str, Any]:
        if raw_args is None:
            return {}
        if isinstance(raw_args, dict):
            return copy.deepcopy(raw_args)
        if isinstance(raw_args, str):
            stripped = raw_args.strip()
            if not stripped:
                return {}
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError as exc:
                clean_msg = _scrub_secret(exc.msg, api_key)
                raise LLMProviderError(
                    f"大模型返回的工具 '{fn_name}' 参数 JSON 解析失败：{clean_msg}"
                ) from exc
            if not isinstance(parsed, dict):
                raise LLMProviderError(
                    f"大模型返回的工具 '{fn_name}' 参数必须是 JSON 对象，实际类型为 {type(parsed).__name__}。"
                )
            return parsed
        raise LLMProviderError(
            f"大模型返回的工具 '{fn_name}' 参数格式非法：{type(raw_args).__name__}。"
        )

    def _post_chat(
        self,
        sess: requests.Session,
        chat_url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        api_key: str,
        timeout_s: int = _EXTERNAL_HTTP_TIMEOUT_S,
    ) -> dict[str, Any]:
        try:
            resp = sess.post(
                chat_url,
                headers=headers,
                json=payload,
                timeout=timeout_s,
            )
        except requests.RequestException as exc:
            raise LLMProviderError(
                f"OpenAI 兼容接口网络请求失败：{_scrub_secret(str(exc), api_key)}"
            ) from exc

        if resp.status_code >= 400:
            detail = _extract_http_error_detail(resp, api_key)
            if resp.status_code == 400:
                lower_detail = detail.lower()
                hint = (
                    _VISION_400_HINT
                    if any(
                        kw in lower_detail
                        for kw in ("image", "vision", "multimodal", "content")
                    )
                    else ""
                )
                raise LLMProviderError(
                    f"OpenAI 兼容接口请求失败（HTTP {resp.status_code}）"
                    + (f"：{detail}" if detail else "。")
                    + hint
                )
            if resp.status_code in (401, 403):
                raise LLMProviderError(
                    f"OpenAI 兼容接口鉴权失败（HTTP {resp.status_code}），请检查 API Key 是否有效。"
                    + (f"详情：{detail}" if detail else "")
                )
            if resp.status_code == 429:
                raise LLMProviderError(
                    "OpenAI 兼容接口触发限流或配额不足（HTTP 429）。"
                    + (f"详情：{detail}" if detail else "")
                )
            raise LLMProviderError(
                f"OpenAI 兼容接口请求失败（HTTP {resp.status_code}）"
                + (f"：{detail}" if detail else "。")
            )

        try:
            data = resp.json()
        except Exception as exc:
            raise LLMProviderError(
                "OpenAI 兼容接口返回了无效的 JSON 响应。"
            ) from exc
        if not isinstance(data, dict):
            raise LLMProviderError("OpenAI 兼容接口响应根节点必须是 JSON 对象。")
        return data

    def complete(
        self,
        messages: list[dict[str, Any]],
        meta_tools: list[dict[str, Any]],
        settings: dict[str, Any],
        *,
        session: requests.Session | None = None,
        sketches_root: Path | None = None,
    ) -> ProviderTurn:
        """发送多轮对话与 4 元工具 Schema 到 OpenAI 兼容接口并解析工具提议。"""
        api_key = str(settings.get("api_key") or "").strip()
        chat_url, _ = self._normalize_endpoints(str(settings.get("base_url") or ""))
        if not api_key and not _is_loopback_http_url(chat_url):
            raise LLMProviderError(
                "未配置 OpenAI 兼容接口 API Key，请先在设置中填写或切换为 MockDemo 模式。"
            )

        raw_model = str(settings.get("model") or "").strip()
        model = (
            _DEFAULT_OPENAI_MODEL
            if not raw_model or raw_model == "mock-ue5-harness"
            else raw_model
        )
        temperature = _clamp_temperature(settings.get("temperature", 0.2))

        headers: dict[str, str] = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        effective_root = _resolve_sketches_root(self, settings, sketches_root)
        payload: dict[str, Any] = {
            "model": model,
            "messages": self._format_messages(messages, sketches_root=effective_root),
            "temperature": temperature,
        }
        if meta_tools:
            payload["tools"] = self._format_tools(meta_tools)
            payload["tool_choice"] = "auto"
        if settings.get("max_output_tokens"):
            payload["max_tokens"] = settings["max_output_tokens"]
        if settings.get("json_mode") and _is_loopback_http_url(chat_url):
            payload["response_format"] = settings.get("sculpt_format") or {"type": "json_object"}

        with _http_session_for_url(chat_url, session) as sess:
            data = self._post_chat(sess, chat_url, headers, payload, api_key,
                                   timeout_s=settings.get("timeout_s", _EXTERNAL_HTTP_TIMEOUT_S))

        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMProviderError("OpenAI 兼容接口响应缺少有效的 choices 列表。")
        msg = choices[0].get("message") if isinstance(choices[0], dict) else None
        if not isinstance(msg, dict):
            raise LLMProviderError("OpenAI 兼容接口响应缺少有效的 message 对象。")

        raw_content = msg.get("content")
        if isinstance(raw_content, list):
            parts = [
                str(p.get("text", ""))
                for p in raw_content
                if isinstance(p, dict) and p.get("type") == "text"
            ]
            assistant_text = "".join(parts)
        elif raw_content is None:
            assistant_text = ""
        else:
            assistant_text = str(raw_content)

        proposals: list[ToolCallProposal] = []
        raw_tcs = msg.get("tool_calls") or []
        if not isinstance(raw_tcs, list):
            raise LLMProviderError("OpenAI 兼容接口返回的 tool_calls 必须是列表。")

        for idx, tc in enumerate(raw_tcs):
            if not isinstance(tc, dict):
                raise LLMProviderError("OpenAI 兼容接口返回了非法格式的 tool_call 条目。")
            fn = tc.get("function")
            if not isinstance(fn, dict):
                raise LLMProviderError("OpenAI 兼容接口 tool_call 缺少 function 对象。")
            fn_name = str(fn.get("name") or "").strip()
            if not fn_name:
                raise LLMProviderError("OpenAI 兼容接口 tool_call 缺少函数名（function.name）。")
            tc_id = str(tc.get("id") or f"call_{idx}_{uuid.uuid4().hex[:8]}")
            parsed_args = self._parse_tool_arguments(
                fn_name, fn.get("arguments"), api_key
            )
            proposals.append(ToolCallProposal(id=tc_id, name=fn_name, arguments=parsed_args))

        raw_usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        return ProviderTurn(
            assistant_text=assistant_text,
            tool_calls=proposals,
            raw_usage=copy.deepcopy(raw_usage),
        )

    def test_connection(
        self,
        settings: dict[str, Any],
        *,
        session: requests.Session | None = None,
    ) -> dict[str, Any]:
        """探测 OpenAI 兼容接口连通性与密钥有效性（永不泄露明文密钥）。"""
        api_key = str(settings.get("api_key") or "").strip()
        try:
            chat_url, models_url = self._normalize_endpoints(
                str(settings.get("base_url") or "")
            )
            if not api_key and not _is_loopback_http_url(chat_url):
                raise LLMProviderError(
                    "未配置 OpenAI 兼容接口 API Key，请先填写有效的密钥。"
                )

            headers: dict[str, str] = {"Content-Type": "application/json"}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"

            def _run(sess: requests.Session) -> dict[str, Any]:
                try:
                    resp = sess.get(
                        models_url,
                        headers=headers,
                        timeout=_TEST_CONNECTION_TIMEOUT_S,
                    )
                except requests.RequestException as exc:
                    raise LLMProviderError(
                        f"OpenAI 兼容接口网络连通性检查失败：{_scrub_secret(str(exc), api_key)}"
                    ) from exc

                if resp.status_code in (404, 405):
                    if settings.get("list_models_only"):
                        raise LLMProviderError("此服务未提供模型列表，请手动填写名称。")
                    # 部分兼容代理未暴露 /models，回退最小 chat/completions 探活
                    raw_model = str(settings.get("model") or "").strip()
                    model = (
                        _DEFAULT_OPENAI_MODEL
                        if not raw_model or raw_model == "mock-ue5-harness"
                        else raw_model
                    )
                    self._post_chat(
                        sess,
                        chat_url,
                        headers,
                        {
                            "model": model,
                            "messages": [{"role": "user", "content": "ping"}],
                            "max_tokens": 1,
                        },
                        api_key,
                    )
                    return {
                        "ok": True,
                        "success": True,
                        "provider": "openai_compat",
                        "endpoint": chat_url,
                        "message": "OpenAI 兼容接口连接成功。",
                    }

                if resp.status_code >= 400:
                    detail = _extract_http_error_detail(resp, api_key)
                    raise LLMProviderError(
                        f"OpenAI 兼容接口探测失败（HTTP {resp.status_code}）"
                        + (f"：{detail}" if detail else "。")
                    )

                model_count = None
                local_models = {}
                try:
                    body = resp.json()
                    if isinstance(body, dict) and isinstance(body.get("data"), list):
                        model_count = len(body["data"])
                        if _is_loopback_http_url(models_url):
                            # Only offer model IDs from the selected local server, never remote account metadata.
                            ids = (row.get("id") for row in body["data"] if isinstance(row, dict))
                            local_models["local_model_ids"] = list(dict.fromkeys(
                                name for name in ids if isinstance(name, str)
                                and re.fullmatch(r"[\w./:-]{1,160}", name)
                                and _scrub_secret(name, api_key) == name
                            ))[:128]
                except Exception:
                    model_count = None

                return {
                    "ok": True,
                    "success": True,
                    "provider": "openai_compat",
                    "endpoint": models_url,
                    "model_count": model_count,
                    **local_models,
                    "message": "OpenAI 兼容接口连接成功。",
                }

            with _http_session_for_url(chat_url, session) as sess:
                return _run(sess)
        except LLMProviderError as exc:
            clean = _scrub_secret(str(exc), api_key)
            return {
                "ok": False,
                "success": False,
                "provider": "openai_compat",
                "error": clean,
                "message": clean,
            }


class GeminiRestProvider:
    """Google Gemini v1beta REST 协议适配器（纯 requests，支持宿主代理与 Schema 清洗）。"""

    def __init__(self, sketches_root: Path | None = None) -> None:
        self.sketches_root: Path | None = (
            Path(sketches_root) if sketches_root is not None else None
        )

    @staticmethod
    def _normalize_root(base_url: str) -> str:
        raw = (base_url or "").strip() or _DEFAULT_GEMINI_BASE_URL
        lower = raw.lower()
        if not (lower.startswith("http://") or lower.startswith("https://")):
            raise LLMProviderError(
                "Gemini 接口 base_url 必须以 http:// 或 https:// 开头。"
            )
        root = raw.rstrip("/")
        if root.endswith("/v1beta"):
            root = root[: -len("/v1beta")]
        return root

    @staticmethod
    def _resolve_model(model: str) -> str:
        clean = (model or "").strip()
        if not clean or clean == "mock-ue5-harness":
            return _DEFAULT_GEMINI_MODEL
        if clean.startswith("models/"):
            clean = clean[len("models/") :]
        return clean

    @staticmethod
    def _parse_tool_response_obj(raw_content: Any) -> dict[str, Any]:
        if isinstance(raw_content, dict):
            return copy.deepcopy(raw_content)
        if isinstance(raw_content, str):
            try:
                parsed = json.loads(raw_content)
                return parsed if isinstance(parsed, dict) else {"result": parsed}
            except json.JSONDecodeError:
                return {"result": raw_content}
        return {"result": raw_content}

    @classmethod
    def _build_payload(
        cls,
        messages: list[dict[str, Any]],
        meta_tools: list[dict[str, Any]],
        settings: dict[str, Any],
        *,
        sketches_root: Path | None = None,
    ) -> dict[str, Any]:
        latest_active_idx = _find_latest_active_attachment_index(messages)
        system_texts: list[str] = []
        contents: list[dict[str, Any]] = []
        pending_tool_parts: list[dict[str, Any]] = []

        def _flush_tool_parts() -> None:
            nonlocal pending_tool_parts
            if pending_tool_parts:
                contents.append({"role": "user", "parts": pending_tool_parts})
                pending_tool_parts = []

        for idx, msg in enumerate(messages):
            role = msg.get("role", "user")
            if role == "system":
                txt = str(msg.get("content") or "").strip()
                if txt:
                    system_texts.append(txt)
                continue

            if role == "tool":
                resp_obj = cls._parse_tool_response_obj(msg.get("content"))
                pending_tool_parts.append(
                    {
                        "functionResponse": {
                            "name": str(msg.get("name") or "call_tool"),
                            "response": resp_obj,
                        }
                    }
                )
                continue

            _flush_tool_parts()

            if role == "user":
                text_out, loaded_images = _prepare_user_message_content(
                    msg, idx, latest_active_idx, sketches_root=sketches_root
                )
                user_parts: list[dict[str, Any]] = [{"text": text_out}]
                for _att, b64, mime in loaded_images:
                    user_parts.append(
                        {
                            "inlineData": {
                                "mimeType": mime,
                                "data": b64,
                            }
                        }
                    )
                contents.append({"role": "user", "parts": user_parts})
            elif role == "assistant":
                parts: list[dict[str, Any]] = []
                txt = str(msg.get("content") or "")
                if txt:
                    parts.append({"text": txt})
                for tc in msg.get("tool_calls") or []:
                    fc_part: dict[str, Any] = {
                        "functionCall": {
                            "name": str(tc["name"]),
                            "args": copy.deepcopy(tc.get("arguments") or {}),
                        }
                    }
                    if tc.get("thought_signature"):
                        fc_part["thoughtSignature"] = tc["thought_signature"]
                    parts.append(fc_part)
                if parts:
                    contents.append({"role": "model", "parts": parts})

        _flush_tool_parts()

        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {
                "temperature": _clamp_temperature(settings.get("temperature", 0.2))
            },
        }
        if system_texts:
            payload["systemInstruction"] = {
                "parts": [{"text": "\n\n".join(system_texts)}]
            }
        if meta_tools:
            decls = [
                {
                    "name": str(t["name"]),
                    "description": str(t.get("description", "")),
                    "parameters": _strip_additional_properties(
                        t.get("inputSchema") or {"type": "object", "properties": {}}
                    ),
                }
                for t in meta_tools
            ]
            payload["tools"] = [{"functionDeclarations": decls}]
        return payload

    def _post_generate(
        self,
        sess: requests.Session,
        endpoint: str,
        payload: dict[str, Any],
        api_key: str,
        timeout_s: int = _EXTERNAL_HTTP_TIMEOUT_S,
    ) -> dict[str, Any]:
        try:
            resp = sess.post(
                endpoint,
                headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
                json=payload,
                timeout=timeout_s,
            )
        except requests.RequestException as exc:
            raise LLMProviderError(
                f"Gemini 接口网络请求失败：{_scrub_secret(str(exc), api_key)}"
            ) from exc

        if resp.status_code >= 400:
            detail = _extract_http_error_detail(resp, api_key)
            if resp.status_code in (400, 401, 403):
                raise LLMProviderError(
                    f"Gemini 接口请求被拒绝（HTTP {resp.status_code}）"
                    + (f"：{detail}" if detail else "，请检查 API Key 与请求参数。")
                )
            if resp.status_code == 429:
                raise LLMProviderError(
                    "Gemini 接口触发限流或配额不足（HTTP 429）。"
                    + (f"详情：{detail}" if detail else "")
                )
            raise LLMProviderError(
                f"Gemini 接口请求失败（HTTP {resp.status_code}）"
                + (f"：{detail}" if detail else "。")
            )

        try:
            data = resp.json()
        except Exception as exc:
            raise LLMProviderError("Gemini 接口返回了无效的 JSON 响应。") from exc
        if not isinstance(data, dict):
            raise LLMProviderError("Gemini 接口响应根节点必须是 JSON 对象。")
        return data

    def complete(
        self,
        messages: list[dict[str, Any]],
        meta_tools: list[dict[str, Any]],
        settings: dict[str, Any],
        *,
        session: requests.Session | None = None,
        sketches_root: Path | None = None,
    ) -> ProviderTurn:
        """调用 Gemini generateContent 并解析 text 与 functionCall 提议。"""
        api_key = str(settings.get("api_key") or "").strip()
        if not api_key:
            raise LLMProviderError(
                "未配置 Gemini API Key，请先在设置中填写或切换为 MockDemo 模式。"
            )
        root = self._normalize_root(str(settings.get("base_url") or ""))
        model = self._resolve_model(str(settings.get("model") or ""))
        endpoint = f"{root}/v1beta/models/{model}:generateContent"
        effective_root = _resolve_sketches_root(self, settings, sketches_root)
        payload = self._build_payload(
            messages, meta_tools, settings, sketches_root=effective_root
        )
        if settings.get("max_output_tokens"):
            payload["generationConfig"]["maxOutputTokens"] = settings["max_output_tokens"]
        if settings.get("json_mode"):
            payload["generationConfig"]["responseMimeType"] = "application/json"

        with _http_session_for_url(endpoint, session) as sess:
            data = self._post_generate(sess, endpoint, payload, api_key,
                                       timeout_s=settings.get("timeout_s", _EXTERNAL_HTTP_TIMEOUT_S))

        candidates = data.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            feedback = data.get("promptFeedback")
            reason = (
                feedback.get("blockReason")
                if isinstance(feedback, dict)
                else None
            )
            raise LLMProviderError(
                f"Gemini 未返回有效候选回复（blockReason={reason}）。"
                if reason
                else "Gemini 响应缺少 candidates 列表。"
            )

        content_obj = candidates[0].get("content") if isinstance(candidates[0], dict) else None
        parts = content_obj.get("parts") if isinstance(content_obj, dict) else None
        if not isinstance(parts, list):
            raise LLMProviderError("Gemini 响应缺少有效的 content.parts 列表。")

        text_chunks: list[str] = []
        thought_chunks: list[str] = []
        proposals: list[ToolCallProposal] = []

        for idx, part in enumerate(parts):
            if not isinstance(part, dict):
                continue
            if "text" in part and part["text"] is not None:
                if part.get("thought") is True:
                    thought_chunks.append(str(part["text"]))
                else:
                    text_chunks.append(str(part["text"]))
            if "functionCall" in part:
                fc = part["functionCall"]
                if not isinstance(fc, dict):
                    raise LLMProviderError("Gemini 返回了非法格式的 functionCall 条目。")
                fc_name = str(fc.get("name") or "").strip()
                if not fc_name:
                    raise LLMProviderError("Gemini functionCall 缺少函数名（name）。")
                raw_args = fc.get("args")
                if raw_args is None:
                    args_dict: dict[str, Any] = {}
                elif isinstance(raw_args, dict):
                    args_dict = copy.deepcopy(raw_args)
                else:
                    raise LLMProviderError(
                        f"Gemini 工具 '{fc_name}' 的 args 必须是 JSON 对象，实际类型为 {type(raw_args).__name__}。"
                    )
                proposals.append(
                    ToolCallProposal(
                        id=f"gemini_call_{idx}_{uuid.uuid4().hex[:8]}",
                        name=fc_name,
                        arguments=args_dict,
                    )
                )

        assistant_text = "".join(text_chunks) if text_chunks else "".join(thought_chunks)
        raw_usage = (
            data.get("usageMetadata")
            if isinstance(data.get("usageMetadata"), dict)
            else {}
        )
        return ProviderTurn(
            assistant_text=assistant_text,
            tool_calls=proposals,
            raw_usage=copy.deepcopy(raw_usage),
        )

    def test_connection(
        self,
        settings: dict[str, Any],
        *,
        session: requests.Session | None = None,
    ) -> dict[str, Any]:
        """探测 Gemini REST 模型元信息接口连通性与 API Key 有效性。"""
        api_key = str(settings.get("api_key") or "").strip()
        try:
            if not api_key:
                raise LLMProviderError("未配置 Gemini API Key，请先填写有效的密钥。")
            root = self._normalize_root(str(settings.get("base_url") or ""))
            model = self._resolve_model(str(settings.get("model") or ""))
            probe_url = f"{root}/v1beta/models/{model}"

            def _run(sess: requests.Session) -> dict[str, Any]:
                try:
                    resp = sess.get(
                        probe_url,
                        headers={"x-goog-api-key": api_key},
                        timeout=_TEST_CONNECTION_TIMEOUT_S,
                    )
                except requests.RequestException as exc:
                    raise LLMProviderError(
                        f"Gemini 接口网络连通性检查失败：{_scrub_secret(str(exc), api_key)}"
                    ) from exc

                if resp.status_code >= 400:
                    detail = _extract_http_error_detail(resp, api_key)
                    raise LLMProviderError(
                        f"Gemini 接口探测失败（HTTP {resp.status_code}）"
                        + (f"：{detail}" if detail else "。")
                    )
                return {
                    "ok": True,
                    "success": True,
                    "provider": "gemini",
                    "model": model,
                    "endpoint": f"{root}/v1beta/models/{model}",
                    "message": f"Gemini 接口（{model}）连接成功。",
                }

            with _http_session_for_url(probe_url, session) as sess:
                return _run(sess)
        except LLMProviderError as exc:
            clean = _scrub_secret(str(exc), api_key)
            return {
                "ok": False,
                "success": False,
                "provider": "gemini",
                "error": clean,
                "message": clean,
            }


class MockDemoProvider:
    """零密钥确定性演练代理：全部动作经由真实 Harness 工具通道执行并返回真实观测汇总。"""

    def __init__(self, runtime: WorkbenchRuntime | None = None) -> None:
        self.runtime = runtime

    @staticmethod
    def _classify_intent(
        user_text: str,
        attachments: Sequence[Mapping[str, Any]] | None = None,
        *,
        attachments_skipped: bool = False,
    ) -> str:
        has_active_attachments = (
            not attachments_skipped
            and isinstance(attachments, (list, tuple))
            and len(attachments) > 0
        )
        if has_active_attachments or "## 画板草图摘要" in (user_text or ""):
            return "studio_sketch"
        low = (user_text or "").lower()
        if any(k in low for k in ("静默", "故障", "noop", "no-op")):
            return "silent_noop"
        if any(k in low for k in ("删除", "清理", "重定向", "delete", ".ini")):
            return "destructive_delete"
        if any(k in low for k in ("pie", "存盘", "保存")):
            return "pie_guard"
        if any(k in low for k in ("撤销", "undo")):
            return "undo"
        if any(k in low for k in ("柱子", "摆放", "生成", "批量", "spawn", "pillar")):
            return "spawn_pillars"
        if any(k in low for k in ("状态", "列表", "查询", "工具集", "场景", "state", "scene")):
            return "query_state"
        return "guide"

    @staticmethod
    def _parse_obs(msg: Mapping[str, Any]) -> dict[str, Any]:
        raw = msg.get("content", "{}")
        if isinstance(raw, dict):
            return raw
        try:
            parsed = json.loads(str(raw))
            return parsed if isinstance(parsed, dict) else {"result": parsed}
        except json.JSONDecodeError:
            return {"raw": str(raw)}

    @staticmethod
    def _current_turn_context(
        messages: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        last_user_idx = -1
        last_user_msg: dict[str, Any] = {}
        for idx, msg in enumerate(messages):
            if msg.get("role") == "user":
                last_user_idx = idx
                last_user_msg = msg
        if last_user_idx < 0:
            return {}, []
        return last_user_msg, [
            m for m in messages[last_user_idx + 1 :] if m.get("role") == "tool"
        ]

    @staticmethod
    def _current_turn_slice(messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
        last_user_msg, tool_msgs = MockDemoProvider._current_turn_context(messages)
        return str(last_user_msg.get("content") or ""), tool_msgs

    def complete(
        self,
        messages: list[dict[str, Any]],
        meta_tools: list[dict[str, Any]],
        settings: dict[str, Any],
        *,
        session: requests.Session | None = None,
    ) -> ProviderTurn:
        """依据最新用户意图生成确定性的多步元工具调用序列或真实观测汇总。"""
        del meta_tools, settings, session
        last_user_msg, tool_msgs = self._current_turn_context(messages)
        user_text = str(last_user_msg.get("content") or "")
        raw_atts = last_user_msg.get("attachments")
        atts = raw_atts if isinstance(raw_atts, (list, tuple)) else []
        att_skipped = bool(last_user_msg.get("attachments_skipped"))
        intent = self._classify_intent(
            user_text, attachments=atts, attachments_skipped=att_skipped
        )
        step = len(tool_msgs)
        obs = [self._parse_obs(m) for m in tool_msgs]

        if intent == "studio_sketch":
            if step == 0:
                return ProviderTurn(
                    "",
                    [ToolCallProposal("mock_sk_1", "list_toolsets", {})],
                )
            if step == 1:
                return ProviderTurn(
                    "",
                    [
                        ToolCallProposal(
                            "mock_sk_2",
                            "call_tool",
                            {"name": "get_scene_info", "arguments": {}},
                        )
                    ],
                )
            ts_count = obs[0].get("count", 0)
            scene_data = obs[1].get("data") or {}
            att_summaries: list[str] = []
            if atts and not att_skipped:
                for att in atts:
                    if not isinstance(att, Mapping):
                        continue
                    fname = str(att.get("filename") or att.get("sketch_id") or "sketch.png")
                    mode = str(att.get("mode") or "topdown_xy")
                    w_val = att.get("width") or 0
                    h_val = att.get("height") or 0
                    att_summaries.append(f"`{fname}`（视角 `{mode}`，分辨率 `{w_val}x{h_val}`）")
            sketch_desc = (
                "、".join(att_summaries)
                if att_summaries
                else "纯文本 `## 画板草图摘要`（未附带 PNG 图片）"
            )
            summary_highlights = [
                line.strip().lstrip("- ").strip()
                for line in user_text.splitlines()
                if line.strip().startswith("- **视角模式**")
                or line.strip().startswith("- **图元计数**")
            ]
            constraint_titles = list(
                dict.fromkeys(re.findall(r"\*\*\[([^\]]+)\]\*\*", user_text))
            )
            constraint_desc = (
                "、".join(constraint_titles)
                if constraint_titles
                else (
                    "已包含 `## 稳定护栏与规范约束` 段"
                    if "## 稳定护栏与规范约束" in user_text
                    else "默认 Harness 护栏约束"
                )
            )
            is_orbit_review = (
                "四视图" in user_text
                or "360°" in user_text
                or any(str(a.get("source") or "") == "orbit_quad" for a in atts if isinstance(a, dict))
            )
            is_visual_review = (
                is_orbit_review
                or "多模态视觉自检" in user_text
                or "双图对比" in user_text
                or (len(atts) >= 2 and not att_skipped)
            )
            reply_lines = [
                (
                    "已完成**360° 四视图多模态视觉巡检与只读核验**（MockDemo 本地演练模式）："
                    if is_orbit_review
                    else (
                        "已完成**双图多模态视觉自检与只读核验**（MockDemo 本地演练模式）："
                        if is_visual_review
                        else "已完成创作工坊草图与场景只读核验（MockDemo 本地演练模式）："
                    )
                ),
                f"- 视觉附件确认：{sketch_desc}",
            ]
            if is_orbit_review:
                reply_lines.extend(
                    [
                        "- 5 项 360° 四象限交叉巡检清单（演练模板）：1) SW/SE/NE/NW 四面外墙闭合与背面盲区待真实 VLM 复核；2) 已核验门洞、断头台或 GeometryScript 布尔开洞（`opening`）与拱门/舷窗穿透契约；3) 楼梯（`stair`）踏步连续性与 `open_side` 出口方向已对齐；4) `UEH_Custom_*` 占位块均带幂等标签锁与楼层 `UE_Z` 基准；5) 建议接力优化时继续走单事务批量 Python + 写后回读 Diff。",
                    ]
                )
            elif is_visual_review:
                reply_lines.extend(
                    [
                        "- 5 项结构自检清单（演练模板）：1) 外墙转角闭合与层高比例待真实 VLM 复核；2) 已校验门洞与 `opening` 楼板开洞/楼梯 `stair` 竖向通道契约；3) 所有直出对象均挂载 `UEH_Studio_*` 与 `UEH_Floor_*` 幂等标签锁；4) `UEH_Custom_*` 自定义占位块可在实机阶段逐项替换精细资产；5) 建议接力时沿用单事务批量 Python + 写后回读 Diff。",
                    ]
                )
            if summary_highlights:
                reply_lines.append(f"- 文本摘要要点：{'；'.join(summary_highlights)}")
            reply_lines.extend(
                [
                    f"- 已识别约束块：{constraint_desc}",
                    (
                        f"- 真实只读工具观测：探测到 {ts_count} 个语义工具集，"
                        f"当前关卡 `{scene_data.get('open_level', '/Game/Maps/Main')}` "
                        f"共有 {scene_data.get('actor_count', 0)} 个 Actor。"
                    ),
                    (
                        "- 提示：MockDemo 仅执行确定性只读工具演练；"
                        "切换至 OpenAI 兼容或 Gemini 视觉模型即可对草图 PNG 进行真图多模态推理。"
                    ),
                ]
            )
            return ProviderTurn("\n".join(reply_lines), [])

        if intent == "query_state":
            if step == 0:
                return ProviderTurn(
                    "",
                    [ToolCallProposal("mock_q_1", "list_toolsets", {})],
                )
            if step == 1:
                return ProviderTurn(
                    "",
                    [
                        ToolCallProposal(
                            "mock_q_2",
                            "call_tool",
                            {"name": "get_scene_info", "arguments": {}},
                        )
                    ],
                )
            if step == 2:
                return ProviderTurn(
                    "",
                    [
                        ToolCallProposal(
                            "mock_q_3",
                            "call_tool",
                            {"name": "get_state", "arguments": {}},
                        )
                    ],
                )
            ts_count = obs[0].get("count", 0)
            scene_data = obs[1].get("data") or {}
            state_data = obs[2].get("data") or {}
            actors = scene_data.get("actors") or []
            reply = (
                f"已完成 UE5 工具集与运行态实时查询：\n"
                f"- 可用语义工具集：{ts_count} 个（通过 4 元工具按需发现）\n"
                f"- 当前关卡：{scene_data.get('open_level') or state_data.get('open_level', '未知')}\n"
                f"- 场景 Actor 数量：{scene_data.get('actor_count', len(actors))}"
                + (f"（示例：{', '.join(actors[:5])}）" if actors else "")
                + f"\n- PIE 状态：{'运行中' if state_data.get('is_pie_active') else '未运行'}；"
                f"脏包数：{len(state_data.get('dirty_packages') or [])}"
            )
            return ProviderTurn(reply, [])

        if intent == "spawn_pillars":
            if step == 0:
                return ProviderTurn(
                    "",
                    [
                        ToolCallProposal(
                            "mock_sp_1",
                            "describe_toolsets",
                            {"toolsets": ["level_actors"]},
                        )
                    ],
                )
            if step == 1:
                return ProviderTurn(
                    "",
                    [
                        ToolCallProposal(
                            "mock_sp_2",
                            "call_tool",
                            {
                                "name": "batch_spawn_static_meshes",
                                "arguments": {
                                    "actor_path": "/Game/Maps/Main:SM_Pillar_Batch",
                                    "count": 6,
                                    "mesh_path": "/Game/Meshes/SM_Pillar",
                                },
                                "batch_count": 6,
                                "is_homogeneous": True,
                            },
                        )
                    ],
                )
            if step == 2:
                return ProviderTurn(
                    "",
                    [
                        ToolCallProposal(
                            "mock_sp_3",
                            "call_tool",
                            {"name": "get_scene_info", "arguments": {}},
                        )
                    ],
                )
            batch_obs = obs[1]
            batch_data = batch_obs.get("data") or {}
            spawned = batch_data.get("actor_paths") or []
            advisories = batch_obs.get("advisories") or []
            scene_data = obs[2].get("data") or {}
            adv_note = (
                f"\n- L3 批处理建议：{'; '.join(advisories)}"
                if advisories
                else ""
            )
            reply = (
                f"已完成 6 根静态网格柱子的批量生成与场景回读校验：\n"
                f"- 执行结果：{'成功' if batch_obs.get('success') else '失败'}，"
                f"共生成 {batch_data.get('count', len(spawned))} 个 Actor（{', '.join(spawned[:3])} 等）\n"
                f"- 场景回读验证：当前关卡 Actor 总数 = {scene_data.get('actor_count', 0)}"
                f"{adv_note}"
            )
            return ProviderTurn(reply, [])

        if intent == "destructive_delete":
            if step == 0:
                return ProviderTurn(
                    "",
                    [
                        ToolCallProposal(
                            "mock_del_1",
                            "describe_tools",
                            {"tools": ["delete_assets"]},
                        )
                    ],
                )
            if step == 1:
                asset_paths = [
                    f"/Game/Temp/OldAsset_{i:02d}.uasset" for i in range(1, 13)
                ]
                return ProviderTurn(
                    "",
                    [
                        ToolCallProposal(
                            "mock_del_2",
                            "call_tool",
                            {
                                "name": "delete_assets",
                                "arguments": {"asset_paths": asset_paths},
                                "batch_count": 12,
                            },
                        )
                    ],
                )
            final_obs = obs[-1]
            if final_obs.get("success") is True:
                params = (final_obs.get("data") or {}).get("params") or {}
                deleted_paths = params.get("asset_paths") or []
                reply = (
                    f"已获得人工一次性审批放行，高危资产清理已执行完成：\n"
                    f"- 风险等级：{final_obs.get('risk_tier', 'DESTRUCTIVE_ASK')}\n"
                    f"- 清理数量：{len(deleted_paths)} 个 `.uasset` 资源（step_index={final_obs.get('step_index')}）"
                )
            else:
                err_txt = str(final_obs.get("error") or "用户拒绝了本次高危操作")
                reply = (
                    f"已取消高危资产删除操作，未对任何项目资产执行删除（原因：{err_txt}）。"
                )
            return ProviderTurn(reply, [])

        if intent == "pie_guard":
            if step == 0:
                return ProviderTurn(
                    "",
                    [
                        ToolCallProposal(
                            "mock_pie_1",
                            "call_tool",
                            {"name": "start_pie", "arguments": {"pie_instance_index": 0}},
                        )
                    ],
                )
            if step == 1:
                return ProviderTurn(
                    "",
                    [
                        ToolCallProposal(
                            "mock_pie_2",
                            "call_tool",
                            {"name": "save_current_level", "arguments": {}},
                        )
                    ],
                )
            if step == 2:
                return ProviderTurn(
                    "",
                    [
                        ToolCallProposal(
                            "mock_pie_3",
                            "call_tool",
                            {"name": "stop_pie", "arguments": {}},
                        )
                    ],
                )
            save_err = (obs[1].get("error") or {}).get("code", "PIE_PERSISTENCE_BLOCKED")
            stop_ok = obs[2].get("success", False)
            reply = (
                f"已完成 PIE 存盘安全护栏演练：\n"
                f"1. `start_pie` 启动 PIE 会话成功；\n"
                f"2. `save_current_level` 被 Layer 2A 护栏硬拦截，返回错误码 `{save_err}`（防止 PIE 临时对象污染磁盘关卡）；\n"
                f"3. `stop_pie` 已安全退出 PIE 会话（success={stop_ok}）。"
            )
            return ProviderTurn(reply, [])

        if intent == "undo":
            if step == 0:
                return ProviderTurn(
                    "",
                    [
                        ToolCallProposal(
                            "mock_undo_1",
                            "call_tool",
                            {"name": "undo", "arguments": {}},
                        )
                    ],
                )
            undo_obs = obs[-1]
            if undo_obs.get("success") is True:
                reply = (
                    f"已成功执行编辑器事务撤销（undo），最近一次已提交事务已回滚"
                    f"（step_index={undo_obs.get('step_index')}）。"
                )
            else:
                err_obj = undo_obs.get("error")
                err_msg = (
                    err_obj.get("message")
                    if isinstance(err_obj, dict)
                    else str(err_obj or "Undo stack is empty.")
                )
                reply = f"未执行撤销：当前事务撤销栈为空或无可回滚记录（{err_msg}）。"
            return ProviderTurn(reply, [])

        if intent == "silent_noop":
            if step == 0:
                return ProviderTurn(
                    "",
                    [
                        ToolCallProposal(
                            "mock_noop_1",
                            "call_tool",
                            {
                                "name": "spawn_actor",
                                "arguments": {
                                    "actor_path": _SILENT_NOOP_DEMO_ACTOR,
                                    "location": [0.0, 0.0, 0.0],
                                },
                            },
                        )
                    ],
                )
            if step == 1:
                return ProviderTurn(
                    "",
                    [
                        ToolCallProposal(
                            "mock_noop_2",
                            "call_tool",
                            {
                                "name": "set_actor_location",
                                "arguments": {
                                    "actor_path": _SILENT_NOOP_DEMO_ACTOR,
                                    "location": [100.0, 200.0, 50.0],
                                },
                            },
                        )
                    ],
                )
            if step == 2:
                return ProviderTurn(
                    "",
                    [
                        ToolCallProposal(
                            "mock_noop_3",
                            "call_tool",
                            {
                                "name": "remote_get_property",
                                "arguments": {
                                    "object_path": _SILENT_NOOP_DEMO_ACTOR,
                                    "property_name": "RelativeLocation",
                                },
                            },
                        )
                    ],
                )
            write_obs = obs[1]
            read_obs = obs[2]
            err_obj = write_obs.get("error") or {}
            err_code = err_obj.get("code", "UNKNOWN")
            details = err_obj.get("details") or {}
            readback_val = (read_obs.get("data") or {}).get("value")
            if err_code == "SILENT_NO_OP_DETECTED":
                reply = (
                    f"已完成静默空操作（Silent No-Op）护栏演练：\n"
                    f"- Layer 4 写后回读检测到 `{err_code}`（tx_id={details.get('tx_id')}, "
                    f"rolled_back={details.get('rolled_back')}）；\n"
                    f"- 故障注入已自动清理，随后 `remote_get_property` 实测回读坐标仍为 `{readback_val}`，状态未被污染。"
                )
            else:
                reply = (
                    f"已完成写后回读检查（当前后端非 Sim 故障注入模式或直接写入完成）："
                    f"write_success={write_obs.get('success')}, 当前坐标={readback_val}。"
                )
            return ProviderTurn(reply, [])

        # guide 默认引导分支：同样先调用真实元工具再返回中文使用指南
        if step == 0:
            return ProviderTurn("", [ToolCallProposal("mock_g_1", "list_toolsets", {})])
        if step == 1:
            return ProviderTurn(
                "",
                [
                    ToolCallProposal(
                        "mock_g_2",
                        "call_tool",
                        {"name": "get_scene_info", "arguments": {}},
                    )
                ],
            )
        ts_count = obs[0].get("count", 16)
        scene_data = obs[1].get("data") or {}
        reply = (
            f"你好！当前运行在 **MockDemo 零密钥本地演练模式**（已实时探测 {ts_count} 个工具集，"
            f"关卡 `{scene_data.get('open_level', '/Game/Maps/Main')}` 当前有 {scene_data.get('actor_count', 0)} 个 Actor）。\n\n"
            f"你可以直接输入以下指令体验真实五层 Harness 护栏：\n"
            f"- `查询当前场景状态`：执行工具集发现 + 场景与运行态查询\n"
            f"- `批量生成 6 根柱子`：触发 Level Actors 批量生成与 L3 批处理建议\n"
            f"- `删除 12 个旧资产`：触发 `DESTRUCTIVE_APPROVAL_REQUIRED` 人工审批暂停与一次性令牌重放\n"
            f"- `测试 PIE 存盘拦截`：演示 PIE 活跃期禁止保存关卡（`PIE_PERSISTENCE_BLOCKED`）\n"
            f"- `撤销上一步`：调用事务撤销栈回滚最近一次提交\n"
            f"- `演示静默空操作故障`：在 Sim 模式下触发 `SILENT_NO_OP_DETECTED` 自动回滚\n\n"
            f"如需连接真实大模型，可在右上角设置中切换为 `OpenAICompat`（DeepSeek / OpenRouter / OpenAI）或 `Gemini` 并填入 API Key。"
        )
        return ProviderTurn(reply, [])

    def test_connection(
        self,
        settings: dict[str, Any],
        *,
        session: requests.Session | None = None,
    ) -> dict[str, Any]:
        """MockDemo 无需外部网络与密钥，始终就绪。"""
        del settings, session
        return {
            "ok": True,
            "success": True,
            "provider": "mock_demo",
            "message": "MockDemo 零密钥本地演练引擎就绪。",
        }


class WorkbenchChatEngine:
    """线程安全的 Workbench 多会话对话引擎与严格串行工具执行循环。"""

    def __init__(
        self,
        runtime: WorkbenchRuntime,
        *,
        providers: Mapping[str, Any] | None = None,
    ) -> None:
        self.runtime = runtime
        self._lock = threading.RLock()
        self._session_locks: dict[str, threading.RLock] = {}
        self._sessions: dict[str, list[dict[str, Any]]] = {}
        sketches_root = getattr(getattr(runtime, "studio_store", None), "sketches_dir", None)
        self._providers: dict[str, Any] = {
            "mock_demo": MockDemoProvider(runtime=runtime),
            "openai_compat": OpenAICompatProvider(sketches_root=sketches_root),
            "gemini": GeminiRestProvider(sketches_root=sketches_root),
        }
        if providers:
            self._providers.update(dict(providers))

    def _get_session_lock(self, session_id: str) -> threading.RLock:
        with self._lock:
            lock = self._session_locks.get(session_id)
            if lock is None:
                lock = threading.RLock()
                self._session_locks[session_id] = lock
            return lock

    @staticmethod
    def _normalize_session_id(session_id: str) -> str:
        if isinstance(session_id, str) and session_id.strip():
            return session_id.strip()
        return "default"

    def _get_provider(self, provider_name: str) -> Any:
        if provider_name not in self._providers:
            raise LLMProviderError(f"不支持的模型协议：{provider_name!r}。")
        return self._providers[provider_name]

    def propose_sculpt(self, **target: Any) -> tuple[dict, dict]:
        """One target, one settings snapshot, no chat history, MCP tools or editor writes."""
        from .sculpt_model import generate_kit, layer_response_format
        from .studio import StudioValidationError

        settings = self.runtime.get_settings(masked=False)
        provider = settings["provider"]
        if provider not in ("openai_compat", "gemini"):
            raise StudioValidationError("请先在模型设置中选择 OpenAI 兼容或 Gemini，或改用本地模板。",
                                        code="SCULPT_MODEL_REQUIRED")
        local = provider == "openai_compat" and _is_loopback_http_url(settings["base_url"])
        secret = settings["api_key"].strip()
        if not local and not secret:
            raise StudioValidationError("请先在模型设置中填写 API Key，或改用本地模板。",
                                        code="SCULPT_MODEL_REQUIRED")
        client = self._get_provider(provider)
        # Local, non-streaming CPU inference can take several minutes to return the first byte.
        settings.update(max_output_tokens=1536 if local else 3072, timeout_s=480 if local else 90, json_mode=True)
        layered = local and settings["model"].lower().split(":")[0] == "deepseek-r1"
        if layered:
            settings["sculpt_format"] = layer_response_format()

        def complete(messages):
            try:
                turn = client.complete(messages, [], settings)
            except LLMProviderError as exc:
                # Never reflect upstream bodies, headers or provider-specific URLs.
                raise StudioValidationError("模型调用失败，请在设置中测试连接或改用本地模板。",
                                            code="SCULPT_PROVIDER_ERROR") from exc
            if turn.tool_calls or (secret and secret in turn.assistant_text):
                raise StudioValidationError("模型回复含有不允许的内容，未生成提案。",
                                            code="SCULPT_UNSAFE_REPLY")
            return turn.assistant_text

        blueprint, attempts = generate_kit(complete, layered=layered, **target)
        model = settings["model"]
        if not model or model == "mock-ue5-harness":
            model = _DEFAULT_GEMINI_MODEL if provider == "gemini" else _DEFAULT_OPENAI_MODEL
        return blueprint, dict(generator="model", provider=provider, model=_scrub_secret(model, secret),
                               attempts=attempts)

    @staticmethod
    def _build_outbound_messages(
        session_msgs: list[dict[str, Any]],
        *,
        system_appendix: str = "",
    ) -> list[dict[str, Any]]:
        """构造发往大模型的消息列表：注入系统提示词、过滤瞬态暂停提示、补齐历史悬空 tool_call_id。"""
        filtered: list[dict[str, Any]] = [
            copy.deepcopy(m) for m in session_msgs if not m.get("is_pause_note")
        ]
        repaired: list[dict[str, Any]] = []
        pending_tcs: list[dict[str, Any]] = []
        answered_ids: set[str] = set()

        def _flush_unanswered() -> None:
            nonlocal pending_tcs, answered_ids
            if pending_tcs:
                for tc in pending_tcs:
                    tc_id = str(tc.get("id") or "")
                    if tc_id and tc_id not in answered_ids:
                        repaired.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc_id,
                                "name": str(tc.get("name") or "call_tool"),
                                "content": json.dumps(
                                    {
                                        "ok": False,
                                        "success": False,
                                        "error": "Tool call interrupted before approval",
                                    },
                                    ensure_ascii=False,
                                ),
                            }
                        )
            pending_tcs = []
            answered_ids = set()

        for msg in filtered:
            role = msg.get("role")
            if role == "assistant" and msg.get("tool_calls"):
                _flush_unanswered()
                repaired.append(msg)
                pending_tcs = list(msg.get("tool_calls") or [])
                answered_ids = set()
            elif role == "tool":
                tc_id = str(msg.get("tool_call_id") or "")
                valid_pending_ids = {
                    str(tc.get("id") or "") for tc in pending_tcs if tc.get("id")
                }
                if tc_id and tc_id in valid_pending_ids and tc_id not in answered_ids:
                    answered_ids.add(tc_id)
                    repaired.append(msg)
            else:
                _flush_unanswered()
                repaired.append(msg)

        _flush_unanswered()
        sys_prompt = WORKBENCH_SYSTEM_PROMPT + (system_appendix or "")
        return [{"role": "system", "content": sys_prompt}, *repaired]

    @staticmethod
    def _is_stale_approval_turn(
        session_msgs: list[dict[str, Any]], pending_tool_call_id: str
    ) -> bool:
        """检测原暂停的 assistant(tool_calls) 之后是否已推进新轮次或上下文已被清空。"""
        anchor_idx = -1
        for idx in range(len(session_msgs) - 1, -1, -1):
            msg = session_msgs[idx]
            if msg.get("role") == "assistant" and msg.get("tool_calls"):
                tc_ids = {
                    str(tc.get("id") or "")
                    for tc in (msg.get("tool_calls") or [])
                    if isinstance(tc, Mapping)
                }
                if pending_tool_call_id in tc_ids:
                    anchor_idx = idx
                    break
        if anchor_idx < 0:
            return True

        for msg in session_msgs[anchor_idx + 1 :]:
            if msg.get("is_pause_note"):
                continue
            if msg.get("role") != "tool":
                return True
            if str(msg.get("tool_call_id") or "") == pending_tool_call_id:
                return True
        return False

    @staticmethod
    def _build_trace_entry(
        round_num: int,
        tc: ToolCallProposal,
        result: Mapping[str, Any],
    ) -> dict[str, Any]:
        sanitized_args = _sanitize_tool_arguments(tc.arguments)
        resolved_name = result.get("tool_name")
        if not resolved_name:
            resolved_name = (
                sanitized_args.get("name")
                if tc.name == "call_tool" and isinstance(sanitized_args.get("name"), str)
                else tc.name
            )
        return {
            "round": round_num,
            "tool_call_id": tc.id,
            "meta_tool": tc.name,
            "tool_name": resolved_name,
            "toolset": result.get("toolset"),
            "arguments": sanitized_args,
            "success": bool(result.get("success", False)),
            "risk_tier": result.get("risk_tier"),
            "step_index": result.get("step_index"),
            "duration_ms": result.get("duration_ms"),
            "advisories": list(result.get("advisories") or []),
            "verification": copy.deepcopy(result.get("verification")),
            "data": copy.deepcopy(result.get("data")),
            "error": copy.deepcopy(result.get("error")),
        }

    @staticmethod
    def _extract_approval_target(
        tc: ToolCallProposal, result: Mapping[str, Any]
    ) -> tuple[str, dict[str, Any], str | None, int, bool]:
        if tc.name == "call_tool":
            inner_name = str(tc.arguments.get("name") or result.get("tool_name") or "call_tool")
            raw_inner_args = tc.arguments.get("arguments")
            inner_args = (
                _sanitize_tool_arguments(raw_inner_args)
                if isinstance(raw_inner_args, Mapping)
                else {}
            )
            toolset = tc.arguments.get("toolset") or result.get("toolset")
            raw_batch = tc.arguments.get("batch_count", 1)
            batch_count = (
                raw_batch
                if isinstance(raw_batch, int) and not isinstance(raw_batch, bool) and raw_batch >= 1
                else 1
            )
            if isinstance(inner_args.get("asset_paths"), list):
                batch_count = max(batch_count, len(inner_args["asset_paths"]))
            is_homogeneous = bool(tc.arguments.get("is_homogeneous", False))
            return inner_name, inner_args, toolset, batch_count, is_homogeneous

        inner_name = str(result.get("tool_name") or tc.name)
        inner_args = _sanitize_tool_arguments(tc.arguments)
        return inner_name, inner_args, result.get("toolset"), 1, False

    def _token_stats_with_usage(self, cumulative_usage: dict[str, Any]) -> dict[str, Any]:
        stats = compute_tool_token_stats()
        if cumulative_usage:
            stats["llm_usage"] = copy.deepcopy(cumulative_usage)
        return stats

    @staticmethod
    def _accumulate_usage(acc: dict[str, Any], raw_usage: Mapping[str, Any] | None) -> None:
        if not isinstance(raw_usage, Mapping) or not raw_usage:
            return
        for k, v in raw_usage.items():
            if isinstance(v, int) and not isinstance(v, bool):
                acc[k] = int(acc.get(k, 0)) + v

    def _invoke_runtime_tool(
        self,
        tc: ToolCallProposal,
        *,
        provider_name: str,
        mock_intent: str | None,
        override_args: dict[str, Any] | None = None,
        studio_context: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        call_args = copy.deepcopy(override_args if override_args is not None else tc.arguments)
        if (studio_context or {}).get("proposal_mode"):
            name = call_args.get("name") if tc.name == "call_tool" else tc.name
            discovery = tc.name in {"list_toolsets", "describe_toolsets", "describe_tools"}
            read = tc.name == "call_tool" and isinstance(name, str) and (
                name in READ_TOOLS or name.startswith(READ_PREFIXES)
            )
            # 通用表达式和自动化测试可间接修改场景，即使网关按 READ 计费也不放行。
            if not (discovery or read) or name in ("eval_python_expr", "run_automation_tests"):
                return {
                    "success": False,
                    "tool_name": name,
                    "error": {
                        "code": "PROPOSAL_WRITE_BLOCKED",
                        "message": "当前为「AI 提案预览模式」，禁止直接写入 UE5，请改用 ```studio_ops``` 画板补丁提交提案。",
                    },
                }
        should_inject_noop = (
            provider_name == "mock_demo"
            and mock_intent == "silent_noop"
            and tc.name == "call_tool"
            and isinstance(call_args, dict)
            and call_args.get("name") == "set_actor_location"
            and isinstance(call_args.get("arguments"), dict)
            and call_args["arguments"].get("actor_path") == _SILENT_NOOP_DEMO_ACTOR
            and self.runtime.backend_mode == "sim"
            and hasattr(self.runtime._adapter, "inject_silent_noop")
        )
        if should_inject_noop:
            adapter = self.runtime._adapter
            adapter.inject_silent_noop(_SILENT_NOOP_DEMO_ACTOR, "RelativeLocation", True)  # type: ignore[attr-defined]
            try:
                return self.runtime.call_meta_tool(
                    tc.name, call_args, source="workbench_chat"
                )
            finally:
                adapter.inject_silent_noop(_SILENT_NOOP_DEMO_ACTOR, "RelativeLocation", False)  # type: ignore[attr-defined]

        return self.runtime.call_meta_tool(tc.name, call_args, source="workbench_chat")

    @staticmethod
    def _is_destructive_approval_required(result: Mapping[str, Any]) -> bool:
        if result.get("success") is True:
            return False
        err = result.get("error")
        return isinstance(err, Mapping) and err.get("code") == "DESTRUCTIVE_APPROVAL_REQUIRED"

    def _pause_for_approval(
        self,
        *,
        session_id: str,
        session_msgs: list[dict[str, Any]],
        tc: ToolCallProposal,
        remaining_tcs: list[ToolCallProposal],
        result: Mapping[str, Any],
        tool_trace: list[dict[str, Any]],
        round_idx: int,
        provider_name: str,
        cumulative_usage: dict[str, Any],
        studio_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        inner_name, inner_args, toolset, batch_count, is_homogeneous = (
            self._extract_approval_target(tc, result)
        )
        err_msg = ""
        if isinstance(result.get("error"), Mapping):
            err_msg = str(result["error"].get("message") or "")
        chat_context = {
            "session_id": session_id,
            "pending_tool_call": {
                "id": tc.id,
                "name": tc.name,
                "arguments": _sanitize_tool_arguments(tc.arguments),
            },
            "remaining_tool_calls": [
                {
                    "id": rem.id,
                    "name": rem.name,
                    "arguments": _sanitize_tool_arguments(rem.arguments),
                }
                for rem in remaining_tcs
            ],
            "accumulated_trace": copy.deepcopy(tool_trace),
            "round_index": round_idx,
            "provider_name": provider_name,
            "cumulative_usage": copy.deepcopy(cumulative_usage),
            "studio_context": copy.deepcopy(studio_context) if studio_context else None,
        }
        pending_rec = self.runtime.approvals.create(
            tool_name=inner_name,
            arguments=inner_args,
            toolset=toolset,
            batch_count=batch_count,
            is_homogeneous=is_homogeneous,
            reason=err_msg or f"高危操作 {inner_name} 需要人工确认",
            source="workbench_chat",
            chat_context=chat_context,
        )
        pause_note = (
            f"⏸️ 高危操作 `{inner_name}` 触发了 Layer 2A 安全门禁（DESTRUCTIVE_APPROVAL_REQUIRED），"
            f"已暂停等待人工审批（审批单号：`{pending_rec['approval_id']}`，涉及批次数：{batch_count}）。"
            f"请在审批队列中确认「批准执行」或「拒绝操作」。"
        )
        session_msgs.append(
            {
                "role": "assistant",
                "content": pause_note,
                "is_pause_note": True,
                "approval_id": pending_rec["approval_id"],
            }
        )
        self.runtime.events.emit(
            "chat_approval_requested",
            "workbench_chat",
            {
                "session_id": session_id,
                "approval_id": pending_rec["approval_id"],
                "tool_name": inner_name,
                "batch_count": batch_count,
            },
        )
        return ChatTurnResult(
            status="awaiting_approval",
            reply=pause_note,
            tool_trace=copy.deepcopy(tool_trace),
            pending_approval=pending_rec,
            token_stats=self._token_stats_with_usage(cumulative_usage),
            error=None,
        ).to_dict()

    def _execute_tool_batch(
        self,
        *,
        session_id: str,
        session_msgs: list[dict[str, Any]],
        tool_calls: list[ToolCallProposal],
        round_idx: int,
        provider_name: str,
        mock_intent: str | None,
        tool_trace: list[dict[str, Any]],
        cumulative_usage: dict[str, Any],
        studio_context: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """按严格串行顺序逐一执行单批工具调用；遇 DESTRUCTIVE_APPROVAL_REQUIRED 立即暂停。"""
        for idx, tc in enumerate(tool_calls):
            result = self._invoke_runtime_tool(
                tc,
                studio_context=studio_context,
                provider_name=provider_name,
                mock_intent=mock_intent,
            )
            tool_trace.append(self._build_trace_entry(round_idx + 1, tc, result))
            if self._is_destructive_approval_required(result):
                return self._pause_for_approval(
                    session_id=session_id,
                    session_msgs=session_msgs,
                    tc=tc,
                    remaining_tcs=tool_calls[idx + 1 :],
                    result=result,
                    tool_trace=tool_trace,
                    round_idx=round_idx,
                    provider_name=provider_name,
                    cumulative_usage=cumulative_usage,
                    studio_context=studio_context,
                )
            session_msgs.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "name": tc.name,
                    "content": json.dumps(result, ensure_ascii=False, default=str),
                }
            )
        return None

    def _continue_provider_loop(
        self,
        *,
        session_id: str,
        session_msgs: list[dict[str, Any]],
        provider_name: str,
        provider_obj: Any,
        settings: dict[str, Any],
        max_rounds: int,
        start_round: int,
        mock_intent: str | None,
        tool_trace: list[dict[str, Any]],
        cumulative_usage: dict[str, Any],
        tool_round_cap: int | None = None,
        studio_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        api_key = str(settings.get("api_key") or "")
        meta_tools = self.runtime.tool_host.list_tools()
        # max_rounds <= 0 代表交互无限模式，但仍保留防死循环安全护栏（重复报错熔断 / 预算熔断 / 80 轮硬天花板）
        unlimited = max_rounds <= 0
        if tool_round_cap is not None and tool_round_cap > 0:
            effective_tool_cap: int | None = tool_round_cap
        elif unlimited:
            effective_tool_cap = None
        else:
            effective_tool_cap = max_rounds
        hard_safety_max_rounds = 80
        loop_start_ts = time.monotonic()
        force_summary_reason: str | None = None
        repeat_fail_sig = ""
        repeat_fail_count = 0
        sketches_root = getattr(
            getattr(self.runtime, "studio_store", None), "sketches_dir", None
        )
        supports_sketches_root = _provider_supports_sketches_root(provider_obj)
        # 只要前端上报了画板语义上下文（即便 allow_edit=False 仅只读），也始终向真实 LLM 注入完整语义包络与精细化建模指引
        system_appendix = (
            build_studio_collab_system_appendix(studio_context)
            if studio_context and provider_name != "mock_demo"
            else ""
        )

        round_idx = start_round
        while unlimited or round_idx < max_rounds:
            if unlimited and (round_idx >= hard_safety_max_rounds or (time.monotonic() - loop_start_ts) > 600.0):
                force_summary_reason = "已触发防失控安全上限（单轮最多 80 次工具循环或 10 分钟），停止继续调用工具并总结进度。"
            outbound = self._build_outbound_messages(session_msgs, system_appendix=system_appendix)
            round_tools = (
                meta_tools
                if (
                    force_summary_reason is None
                    and (effective_tool_cap is None or round_idx < effective_tool_cap)
                )
                else []
            )
            try:
                if supports_sketches_root:
                    turn = provider_obj.complete(
                        outbound,
                        round_tools,
                        settings,
                        sketches_root=sketches_root,
                    )
                else:
                    turn = provider_obj.complete(outbound, round_tools, settings)
            except Exception as exc:
                if round_idx == 0 and isinstance(exc, LLMProviderError):
                    for msg in session_msgs:
                        if msg.get("role") == "user" and msg.get("attachments"):
                            msg["attachments_skipped"] = True
                clean_err = _scrub_secret(str(exc), api_key) or "大模型调用发生未知错误。"
                err_reply = f"调用大模型接口失败：{clean_err}"
                self.runtime.events.emit(
                    "chat_error",
                    "workbench_chat",
                    {
                        "session_id": session_id,
                        "provider": provider_name,
                        "error": clean_err,
                    },
                )
                return ChatTurnResult(
                    status="error",
                    reply=err_reply,
                    tool_trace=copy.deepcopy(tool_trace),
                    pending_approval=None,
                    token_stats=self._token_stats_with_usage(cumulative_usage),
                    error=clean_err,
                ).to_dict()

            self._accumulate_usage(cumulative_usage, turn.raw_usage)

            if not turn.tool_calls:
                reply = (turn.assistant_text or "").strip() or "已完成。"
                studio_patch: dict[str, Any] | None = None
                if studio_context:
                    if studio_context.get("allow_edit", True):
                        reply, studio_patch = extract_studio_ops_from_reply(reply, studio_context)
                    else:
                        # 只读模式下若模型意外输出了 studio_ops 代码块，自动剥离防界面裸露
                        reply, _ = extract_studio_ops_from_reply(reply, studio_context)
                        studio_patch = None
                session_msgs.append(
                    {
                        "role": "assistant",
                        "content": reply,
                        **({"studio_patch": copy.deepcopy(studio_patch)} if studio_patch else {}),
                    }
                )
                if studio_patch:
                    self.runtime.events.emit(
                        "studio_ai_patch",
                        "workbench_chat",
                        {
                            "session_id": session_id,
                            "provider": provider_name,
                            "applied_count": studio_patch.get("applied_count", 0),
                            "blocked_count": studio_patch.get("blocked_count", 0),
                            "summary": studio_patch.get("summary", ""),
                        },
                    )
                self.runtime.events.emit(
                    "chat_turn_completed",
                    "workbench_chat",
                    {
                        "session_id": session_id,
                        "provider": provider_name,
                        "tool_calls": len(tool_trace),
                    },
                )
                return ChatTurnResult(
                    status="completed",
                    reply=reply,
                    tool_trace=copy.deepcopy(tool_trace),
                    pending_approval=None,
                    token_stats=self._token_stats_with_usage(cumulative_usage),
                    error=None,
                    studio_patch=studio_patch,
                ).to_dict()

            if force_summary_reason is not None or (effective_tool_cap is not None and round_idx >= effective_tool_cap):
                break

            session_msgs.append(
                {
                    "role": "assistant",
                    "content": turn.assistant_text or "",
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "name": tc.name,
                            "arguments": _sanitize_tool_arguments(tc.arguments),
                        }
                        for tc in turn.tool_calls
                    ],
                }
            )
            trace_before = len(tool_trace)
            paused_res = self._execute_tool_batch(
                session_id=session_id,
                session_msgs=session_msgs,
                tool_calls=turn.tool_calls,
                round_idx=round_idx,
                provider_name=provider_name,
                mock_intent=mock_intent,
                tool_trace=tool_trace,
                cumulative_usage=cumulative_usage,
                studio_context=studio_context,
            )
            if paused_res is not None:
                return paused_res
            # 防死循环检查：若刚执行批次触发了预算/熔断门禁，或完全相同的失败调用连续重复 >=3 次，下一轮撤销工具强制总结退出
            for entry in tool_trace[trace_before:]:
                err_obj = entry.get("error")
                err_code = str(err_obj.get("code") or "") if isinstance(err_obj, Mapping) else ""
                if err_code in ("CIRCUIT_BREAKER_OPEN", "MAX_STEPS_EXCEEDED", "MAX_TOKENS_EXCEEDED", "MAX_COST_EXCEEDED"):
                    force_summary_reason = f"检测到护栏熔断（{err_code}），停止继续调用工具并请向用户汇报当前状态。"
                    break
                if not entry.get("success"):
                    arg_digest = hashlib.sha256(
                        json.dumps(entry.get("arguments") or {}, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
                    ).hexdigest()[:12]
                    sig = f"{entry.get('meta_tool')}|{entry.get('tool_name')}|{arg_digest}|{err_code}"
                    if sig == repeat_fail_sig:
                        repeat_fail_count += 1
                    else:
                        repeat_fail_sig = sig
                        repeat_fail_count = 1
                    if repeat_fail_count >= 3:
                        force_summary_reason = (
                            f"同一失败调用（{entry.get('tool_name') or entry.get('meta_tool')} / {err_code or 'ERROR'}）"
                            f"已连续重试 {repeat_fail_count} 次，自动中止死循环。"
                        )
                        session_msgs.append(
                            {
                                "role": "user",
                                "content": f"[系统护栏提示] {force_summary_reason} 请勿再重复调用该工具，直接总结当前已完成项与报错原因。",
                            }
                        )
                        break
                else:
                    repeat_fail_sig = ""
                    repeat_fail_count = 0
            round_idx += 1

        stop_reply = (
            force_summary_reason
            if force_summary_reason
            else (
                f"已达到最大工具调用轮次上限（{max_rounds} 轮），"
                f"已串行执行 {len(tool_trace)} 次工具调用并停止继续循环。"
            )
        )
        session_msgs.append({"role": "assistant", "content": stop_reply})
        return ChatTurnResult(
            status="completed",
            reply=stop_reply,
            tool_trace=copy.deepcopy(tool_trace),
            pending_approval=None,
            token_stats=self._token_stats_with_usage(cumulative_usage),
            error=None,
        ).to_dict()

    def send_message(
        self,
        user_text: str,
        *,
        session_id: str = "default",
        attachments: list[dict[str, Any]] | None = None,
        studio_context: Mapping[str, Any] | None = None,
        proposal_mode: bool = False,
    ) -> dict[str, Any]:
        """处理用户输入并驱动多轮串行工具循环（支持草图附件与画板即时协作修改）。"""
        if not isinstance(user_text, str) or not user_text.strip():
            return ChatTurnResult(
                status="error",
                reply="请输入有效的对话指令。",
                tool_trace=[],
                pending_approval=None,
                token_stats=compute_tool_token_stats(),
                error="user_text must be a non-empty string.",
            ).to_dict()

        clean_session = self._normalize_session_id(session_id)
        sess_lock = self._get_session_lock(clean_session)

        with sess_lock:
            settings = self.runtime.get_settings(masked=False)
            provider_name = str(settings.get("provider") or "mock_demo")
            try:
                provider_obj = self._get_provider(provider_name)
            except LLMProviderError as exc:
                return ChatTurnResult(
                    status="error",
                    reply=str(exc),
                    tool_trace=[],
                    pending_approval=None,
                    token_stats=compute_tool_token_stats(),
                    error=str(exc),
                ).to_dict()

            max_rounds = _clamp_max_rounds(settings.get("max_tool_rounds", 0))
            with self._lock:
                session_msgs = self._sessions.setdefault(clean_session, [])
            user_msg: dict[str, Any] = {"role": "user", "content": user_text.strip()}
            sanitized_attachments = _sanitize_attachments(attachments)
            if sanitized_attachments:
                user_msg["attachments"] = sanitized_attachments
            session_msgs.append(user_msg)

            if proposal_mode:
                studio_context = {**(studio_context or {}), "proposal_mode": True}
            clean_studio_ctx = sanitize_studio_context(studio_context)
            # Mock 免 Key 模式优先检查画板即时协作指令（旧 6 项护栏演练仍走原工具链）
            if (
                provider_name == "mock_demo"
                and clean_studio_ctx is not None
                and clean_studio_ctx.get("allow_edit", True)
                and not sanitized_attachments
            ):
                mock_collab = plan_mock_studio_ops(user_text, clean_studio_ctx)
                if mock_collab is not None:
                    patch = mock_collab["studio_patch"]
                    reply = mock_collab["reply"]
                    session_msgs.append(
                        {
                            "role": "assistant",
                            "content": reply,
                            "studio_patch": copy.deepcopy(patch),
                        }
                    )
                    self.runtime.events.emit(
                        "studio_ai_patch",
                        "workbench_chat",
                        {
                            "session_id": clean_session,
                            "provider": provider_name,
                            "applied_count": patch.get("applied_count", 0),
                            "blocked_count": patch.get("blocked_count", 0),
                            "summary": patch.get("summary", ""),
                        },
                    )
                    return ChatTurnResult(
                        status="completed",
                        reply=reply,
                        tool_trace=[],
                        pending_approval=None,
                        token_stats=compute_tool_token_stats(),
                        error=None,
                        studio_patch=patch,
                    ).to_dict()

            mock_intent = (
                MockDemoProvider._classify_intent(
                    user_text, attachments=sanitized_attachments
                )
                if provider_name == "mock_demo"
                else None
            )
            return self._continue_provider_loop(
                session_id=clean_session,
                session_msgs=session_msgs,
                provider_name=provider_name,
                provider_obj=provider_obj,
                settings=settings,
                max_rounds=max_rounds,
                start_round=0,
                mock_intent=mock_intent,
                tool_trace=[],
                cumulative_usage={},
                studio_context=clean_studio_ctx,
            )

    def resolve_approval(
        self,
        approval_id: str,
        *,
        approve: bool,
        session_id: str = "default",
    ) -> dict[str, Any]:
        """人工批准或拒绝待审批操作：批准时注入一次性令牌重放并恢复对话循环。"""
        existing = self.runtime.approvals.get(approval_id)
        chat_ctx = (
            existing.get("chat_context")
            if isinstance(existing, dict) and isinstance(existing.get("chat_context"), dict)
            else None
        )
        target_session = self._normalize_session_id(
            str(chat_ctx.get("session_id") or session_id) if chat_ctx else session_id
        )
        sess_lock = self._get_session_lock(target_session)

        with sess_lock:
            settings = self.runtime.get_settings(masked=False)
            api_key = str(settings.get("api_key") or "")
            tool_trace: list[dict[str, Any]] = (
                copy.deepcopy(chat_ctx.get("accumulated_trace") or [])
                if chat_ctx
                else []
            )
            cumulative_usage: dict[str, Any] = (
                copy.deepcopy(chat_ctx.get("cumulative_usage") or {})
                if chat_ctx
                else {}
            )

            try:
                if approve:
                    approved_rec, token = self.runtime.approvals.approve(approval_id)
                else:
                    rejected_rec = self.runtime.approvals.reject(approval_id)
                    token = ""
            except (KeyError, ValueError) as exc:
                clean_err = _scrub_secret(str(exc), api_key)
                return ChatTurnResult(
                    status="error",
                    reply=f"审批处理失败：{clean_err}",
                    tool_trace=tool_trace,
                    pending_approval=None,
                    token_stats=self._token_stats_with_usage(cumulative_usage),
                    error=clean_err,
                ).to_dict()

            with self._lock:
                session_msgs = self._sessions.setdefault(target_session, [])

            # 移除暂挂时的 UI 暂停提示，防止干扰大模型 tool_call -> tool 严格交替序列
            session_msgs[:] = [
                m
                for m in session_msgs
                if not (m.get("is_pause_note") and m.get("approval_id") == approval_id)
            ]

            if chat_ctx is None:
                # 兼容非聊天发起的独立审批条目
                if approve:
                    replay_meta = {
                        "name": approved_rec["tool_name"],
                        "arguments": copy.deepcopy(approved_rec.get("arguments") or {}),
                        "batch_count": approved_rec.get("batch_count", 1),
                        "is_homogeneous": bool(approved_rec.get("is_homogeneous", False)),
                        "approval_token": token,
                    }
                    if approved_rec.get("toolset"):
                        replay_meta["toolset"] = approved_rec["toolset"]
                    replay_res = self.runtime.call_meta_tool(
                        "call_tool", replay_meta, source="workbench_chat"
                    )
                    tc_stub = ToolCallProposal(
                        id=f"apr_{approval_id}",
                        name="call_tool",
                        arguments=_sanitize_tool_arguments(replay_meta),
                    )
                    tool_trace.append(self._build_trace_entry(1, tc_stub, replay_res))
                    reply = (
                        f"已批准并执行 `{approved_rec['tool_name']}`。"
                        if replay_res.get("success")
                        else f"已批准但执行失败：{replay_res.get('error')}"
                    )
                else:
                    reply = f"已拒绝高危操作 `{rejected_rec['tool_name']}`。"
                return ChatTurnResult(
                    status="completed",
                    reply=reply,
                    tool_trace=tool_trace,
                    pending_approval=None,
                    token_stats=self._token_stats_with_usage(cumulative_usage),
                    error=None,
                ).to_dict()

            provider_name = str(
                chat_ctx.get("provider_name") or settings.get("provider") or "mock_demo"
            )
            try:
                provider_obj = self._get_provider(provider_name)
            except LLMProviderError as exc:
                return ChatTurnResult(
                    status="error",
                    reply=str(exc),
                    tool_trace=tool_trace,
                    pending_approval=None,
                    token_stats=self._token_stats_with_usage(cumulative_usage),
                    error=str(exc),
                ).to_dict()

            pending_raw = chat_ctx["pending_tool_call"]
            pending_tc = ToolCallProposal(
                id=str(pending_raw["id"]),
                name=str(pending_raw["name"]),
                arguments=copy.deepcopy(pending_raw.get("arguments") or {}),
            )
            remaining_tcs = [
                ToolCallProposal(
                    id=str(item["id"]),
                    name=str(item["name"]),
                    arguments=copy.deepcopy(item.get("arguments") or {}),
                )
                for item in (chat_ctx.get("remaining_tool_calls") or [])
            ]
            round_idx = int(chat_ctx.get("round_index", 0))
            configured_rounds = _clamp_max_rounds(settings.get("max_tool_rounds", 0))
            max_rounds = 0 if configured_rounds == 0 else max(configured_rounds, round_idx + 2)

            saved_studio_ctx = chat_ctx.get("studio_context")
            saved_studio_ctx = copy.deepcopy(dict(saved_studio_ctx)) if isinstance(saved_studio_ctx, Mapping) else None
            if self._is_stale_approval_turn(session_msgs, pending_tc.id):
                # 原暂停轮次之后会话已推进（或已清空），禁止向尾部追加孤立 role="tool" 并续跑旧循环
                if approve:
                    replay_args = copy.deepcopy(pending_tc.arguments)
                    replay_args["approval_token"] = token
                    replay_res = self._invoke_runtime_tool(
                        pending_tc,
                        provider_name=provider_name,
                        mock_intent=None,
                        override_args=replay_args,
                        studio_context=saved_studio_ctx,
                    )
                    tool_trace.append(
                        self._build_trace_entry(round_idx + 1, pending_tc, replay_res)
                    )
                    target_tool = replay_res.get("tool_name") or pending_tc.name
                    if replay_res.get("success"):
                        summary_reply = (
                            f"已批准并独立重放滞后审批操作 `{target_tool}`"
                            f"（审批单号：`{approval_id}`，step_index={replay_res.get('step_index')}；"
                            f"因会话已推进至新轮次，未继续旧工具链）。"
                        )
                    else:
                        err_obj = replay_res.get("error")
                        err_txt = (
                            err_obj.get("message")
                            if isinstance(err_obj, Mapping)
                            else str(err_obj or "执行失败")
                        )
                        summary_reply = (
                            f"已批准并重放滞后审批操作 `{target_tool}`"
                            f"（审批单号：`{approval_id}`），但执行返回错误：{err_txt}。"
                        )
                else:
                    target_tool = rejected_rec.get("tool_name") or pending_tc.name
                    summary_reply = (
                        f"已拒绝滞后审批操作 `{target_tool}`"
                        f"（审批单号：`{approval_id}`），未执行该高危操作。"
                    )
                session_msgs.append({"role": "assistant", "content": summary_reply})
                self.runtime.events.emit(
                    "chat_turn_completed",
                    "workbench_chat",
                    {
                        "session_id": target_session,
                        "provider": provider_name,
                        "tool_calls": len(tool_trace),
                        "stale_approval_resolved": True,
                    },
                )
                return ChatTurnResult(
                    status="completed",
                    reply=summary_reply,
                    tool_trace=copy.deepcopy(tool_trace),
                    pending_approval=None,
                    token_stats=self._token_stats_with_usage(cumulative_usage),
                    error=None,
                ).to_dict()

            last_user_msg: dict[str, Any] = {}
            for msg in reversed(session_msgs):
                if msg.get("role") == "user":
                    last_user_msg = msg
                    break
            mock_intent = (
                MockDemoProvider._classify_intent(
                    str(last_user_msg.get("content") or ""),
                    attachments=last_user_msg.get("attachments"),
                    attachments_skipped=bool(last_user_msg.get("attachments_skipped")),
                )
                if provider_name == "mock_demo"
                else None
            )


            if approve:
                replay_args = copy.deepcopy(pending_tc.arguments)
                replay_args["approval_token"] = token
                replay_res = self._invoke_runtime_tool(
                    pending_tc,
                    provider_name=provider_name,
                    mock_intent=mock_intent,
                    override_args=replay_args,
                    studio_context=saved_studio_ctx,
                )
                tool_trace.append(
                    self._build_trace_entry(round_idx + 1, pending_tc, replay_res)
                )
                session_msgs.append(
                    {
                        "role": "tool",
                        "tool_call_id": pending_tc.id,
                        "name": pending_tc.name,
                        "content": json.dumps(replay_res, ensure_ascii=False, default=str),
                    }
                )
                if remaining_tcs:
                    paused_again = self._execute_tool_batch(
                        session_id=target_session,
                        session_msgs=session_msgs,
                        tool_calls=remaining_tcs,
                        round_idx=round_idx,
                        provider_name=provider_name,
                        mock_intent=mock_intent,
                        tool_trace=tool_trace,
                        cumulative_usage=cumulative_usage,
                        studio_context=saved_studio_ctx,
                    )
                    if paused_again is not None:
                        return paused_again
            else:
                reject_obs = {
                    "ok": False,
                    "success": False,
                    "error": "User rejected destructive operation",
                }
                session_msgs.append(
                    {
                        "role": "tool",
                        "tool_call_id": pending_tc.id,
                        "name": pending_tc.name,
                        "content": json.dumps(reject_obs, ensure_ascii=False),
                    }
                )
                for rem in remaining_tcs:
                    skip_obs = {
                        "ok": False,
                        "success": False,
                        "error": "Skipped because preceding destructive operation was rejected by user",
                    }
                    session_msgs.append(
                        {
                            "role": "tool",
                            "tool_call_id": rem.id,
                            "name": rem.name,
                            "content": json.dumps(skip_obs, ensure_ascii=False),
                        }
                    )

            return self._continue_provider_loop(
                session_id=target_session,
                session_msgs=session_msgs,
                provider_name=provider_name,
                provider_obj=provider_obj,
                settings=settings,
                max_rounds=max_rounds,
                start_round=round_idx + 1,
                mock_intent=mock_intent,
                tool_trace=tool_trace,
                cumulative_usage=cumulative_usage,
                tool_round_cap=(None if configured_rounds <= 0 else configured_rounds),
                studio_context=saved_studio_ctx,
            )

    def clear_session(self, session_id: str = "default") -> None:
        """清空指定会话的上下文消息历史。"""
        clean_session = self._normalize_session_id(session_id)
        sess_lock = self._get_session_lock(clean_session)
        with sess_lock:
            with self._lock:
                self._sessions.pop(clean_session, None)

    def get_history(self, session_id: str = "default") -> list[dict[str, Any]]:
        """返回指定会话的消息历史深拷贝副本（仅短持有 _lock，不与长耗时 LLM 推理竞争 sess_lock）。"""
        clean_session = self._normalize_session_id(session_id)
        with self._lock:
            return copy.deepcopy(self._sessions.get(clean_session, []))

    def test_provider_connection(
        self, settings_override: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """使用当前设置（或临时覆盖配置）测试指定大模型协议连通性。"""
        base = self.runtime.get_settings(masked=False)
        merged = dict(base)
        if isinstance(settings_override, dict):
            merged.update({k: v for k, v in settings_override.items() if v is not None})
            merged["api_key"] = str(resolve_settings_key(base, settings_override))

        provider_name = str(merged.get("provider") or "mock_demo")
        api_key = str(merged.get("api_key") or "")
        if provider_name not in VALID_PROVIDERS:
            return {
                "ok": False,
                "success": False,
                "provider": provider_name,
                "error": f"不支持的 Provider：{provider_name!r}",
                "message": f"不支持的 Provider：{provider_name!r}",
            }

        provider_obj = self._get_provider(provider_name)
        res = provider_obj.test_connection(merged)
        sanitized = copy.deepcopy(res)
        for field_name in ("error", "message"):
            if isinstance(sanitized.get(field_name), str):
                sanitized[field_name] = _scrub_secret(sanitized[field_name], api_key)
        return sanitized
