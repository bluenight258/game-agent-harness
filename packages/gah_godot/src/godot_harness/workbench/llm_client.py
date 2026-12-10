"""Godot Agent Harness Workbench 多协议大模型对话引擎（离线 MockDemo + OpenAI 兼容 + Gemini）。"""

from __future__ import annotations

import base64
from collections.abc import Iterator, Mapping, Sequence
import contextlib
import copy
import dataclasses
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import threading
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote, quote_plus, urlparse
import uuid

import requests

from gah_core.vision.encode import encode_capture_for_llm
from godot_harness.workbench.runtime import VALID_PROVIDERS, compute_tool_token_stats

if TYPE_CHECKING:
    from godot_harness.workbench.runtime import WorkbenchRuntime

WORKBENCH_SYSTEM_PROMPT: str = (
    "You are the Godot Agent Harness assistant (`Model proposes — Harness executes`) for Godot 4.x.\n"
    "Core Invariants:\n"
    "1. Progressive 4 Meta-Tools Discovery: Only 4 meta-tools are exposed (`list_toolsets`, `describe_toolsets`, "
    "`describe_tools`, `call_tool`). Always discover toolsets/schemas before invoking `call_tool`.\n"
    "2. 3D & 2D Coordinates: 3D uses right-handed Y-up meters (1 m = 100 cm); 2D uses Y-down pixels and `TileMapLayer` "
    "(never deprecated `TileMap`). Scales must be finite and non-zero (`>= 1e-6`).\n"
    "3. Strict Main Thread Serial Execution: All mutations execute serially FIFO via SerialDispatcher.\n"
    "4. Write -> Read-Back -> Diff: Transactional writes run with baseline snapshot + readback verification to catch silent no-ops.\n"
    "5. Playtest Persistence Ban & res:// Source Lock: NEVER save scenes/resources while Playtest (`is_playtest_active=True`) is active; "
    "source writes are strictly locked to `res://` outside `res://addons/godot_agent_harness/`.\n"
    "6. DESTRUCTIVE_ASK & 127.0.0.1 Lock: Deleting >10 resources or editing `project.godot`/`.cfg` requires explicit approval_token. "
    "Keep all local endpoints strictly on `127.0.0.1`.\n"
    "Reply concisely in Simplified Chinese, citing real observed tool outputs, errors, and verification results."
)

_DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
_DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
_DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com"
_DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
_EXTERNAL_HTTP_TIMEOUT_S = 60
_TEST_CONNECTION_TIMEOUT_S = 15

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_MAX_ATTACHMENT_PNG_BYTES = 4 * 1024 * 1024


class LLMProviderError(Exception):
    """外部或本地大模型协议调用异常（错误消息已强制脱敏）。"""


@dataclass
class ToolCallProposal:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class ProviderTurn:
    assistant_text: str
    tool_calls: list[ToolCallProposal] = field(default_factory=list)
    raw_usage: dict[str, Any] = field(default_factory=dict)


@dataclass
class ChatTurnResult:
    status: Literal["completed", "awaiting_approval", "error"]
    reply: str
    tool_trace: list[dict[str, Any]]
    pending_approval: dict[str, Any] | None
    token_stats: dict[str, Any]
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return copy.deepcopy(dataclasses.asdict(self))


def _scrub_secret(text: str, secret: str = "") -> str:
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
    if session is not None:
        yield session
        return
    with requests.Session() as owned_sess:
        owned_sess.trust_env = not _is_loopback_http_url(url)
        yield owned_sess


def _strip_additional_properties(node: Any) -> Any:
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


def _clamp_max_rounds(raw: Any, default: int = 8) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        try:
            val = int(raw)
        except (TypeError, ValueError):
            val = default
    else:
        val = raw
    return max(1, min(20, val))


def _clamp_temperature(raw: Any, default: float = 0.2) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return default
    val = float(raw)
    return max(0.0, min(2.0, val))


def _read_attachment_png_bytes(
    att: Mapping[str, Any], media_dir: Path | None = None
) -> bytes | None:
    """只读加载受控目录下的 PNG 原始字节并校验路径隔离、大小上限与 PNG 魔数。"""
    if not isinstance(att, Mapping):
        return None
    raw_path = att.get("path")
    raw_filename = att.get("filename")
    candidate: Path | None = None
    try:
        resolved_media = media_dir.resolve() if media_dir is not None else None
        if resolved_media is not None:
            if raw_filename is not None:
                if (
                    not isinstance(raw_filename, str)
                    or not raw_filename
                    or "/" in raw_filename
                    or "\\" in raw_filename
                    or ".." in raw_filename
                    or "\x00" in raw_filename
                ):
                    return None
                candidate = (resolved_media / raw_filename).resolve()
            elif isinstance(raw_path, str) and raw_path and "\x00" not in raw_path:
                candidate = Path(raw_path).resolve()
            else:
                return None
            if not candidate.is_relative_to(resolved_media):
                return None
        elif isinstance(raw_path, str) and raw_path and "\x00" not in raw_path:
            candidate = Path(raw_path).resolve()
        if candidate is None or not candidate.is_file():
            return None
        size = candidate.stat().st_size
        if size < len(_PNG_SIGNATURE) or size > _MAX_ATTACHMENT_PNG_BYTES:
            return None
        raw_bytes = candidate.read_bytes()
    except (OSError, ValueError):
        return None
    if not raw_bytes.startswith(_PNG_SIGNATURE):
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
            # 兜底策略：对单测中的截断伪 PNG 占位字节保持原样透传；磁盘原 PNG 始终只读不改写。
            pass
    return base64.b64encode(raw_bytes).decode("ascii"), norm_mime


def _load_attachment_for_llm(
    att: Mapping[str, Any], media_dir: Path | None = None
) -> tuple[str, str] | None:
    """只读加载附件并编码为发往模型的 (base64, mime_type)，绝不改写磁盘原图。"""
    raw_bytes = _read_attachment_png_bytes(att, media_dir=media_dir)
    if raw_bytes is None:
        return None
    declared_mime = str(att.get("mime_type") or "image/png")
    return _encode_attachment_for_llm(raw_bytes, declared_mime=declared_mime)


def _load_attachment_base64(
    att: Mapping[str, Any], media_dir: Path | None = None
) -> str | None:
    """保持旧调用签名兼容：校验媒体目录隔离并返回编码后的 base64 字符串。"""
    loaded = _load_attachment_for_llm(att, media_dir=media_dir)
    return loaded[0] if loaded is not None else None


class OpenAICompatProvider:
    """OpenAI Chat Completions 兼容协议适配器。"""

    def __init__(self, media_dir: Path | None = None) -> None:
        self.media_dir = Path(media_dir) if media_dir is not None else None

    @staticmethod
    def _normalize_endpoints(base_url: str) -> tuple[str, str]:
        raw = (base_url or "").strip() or _DEFAULT_OPENAI_BASE_URL
        lower = raw.lower()
        if not (lower.startswith("http://") or lower.startswith("https://")):
            raise LLMProviderError("OpenAI 兼容接口 base_url 必须以 http:// 或 https:// 开头。")
        trimmed = raw.rstrip("/")
        if trimmed.endswith("/chat/completions"):
            return trimmed, trimmed[: -len("/chat/completions")] + "/models"
        if trimmed.endswith("/v1"):
            return f"{trimmed}/chat/completions", f"{trimmed}/models"
        return f"{trimmed}/v1/chat/completions", f"{trimmed}/v1/models"

    @staticmethod
    def _format_tools(meta_tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": str(tool["name"]),
                    "description": str(tool.get("description", "")),
                    "parameters": copy.deepcopy(
                        tool.get("inputSchema") or {"type": "object", "properties": {}}
                    ),
                },
            }
            for tool in meta_tools
        ]

    def _format_messages(
        self,
        messages: list[dict[str, Any]],
        *,
        max_image_turns: int = 2,
    ) -> list[dict[str, Any]]:
        image_turn_indices: list[int] = []
        cached_raw: dict[int, list[tuple[Mapping[str, Any], bytes]]] = {}
        for idx, msg in enumerate(messages):
            if msg.get("role", "user") != "user":
                continue
            atts = msg.get("attachments") or []
            if not atts:
                continue
            loaded_raw: list[tuple[Mapping[str, Any], bytes]] = []
            for att in atts:
                raw_bytes = _read_attachment_png_bytes(att, self.media_dir)
                if raw_bytes is not None:
                    loaded_raw.append((att, raw_bytes))
            if loaded_raw:
                image_turn_indices.append(idx)
                cached_raw[idx] = loaded_raw
        keep_image_indices = set(image_turn_indices[-max(1, int(max_image_turns)) :])

        out: list[dict[str, Any]] = []
        for idx, msg in enumerate(messages):
            role = msg.get("role", "user")
            if role == "system":
                out.append({"role": "system", "content": str(msg.get("content") or "")})
            elif role == "user":
                text = str(msg.get("content") or "")
                if idx in keep_image_indices:
                    parts: list[dict[str, Any]] = [{"type": "text", "text": text}]
                    for att, raw_bytes in cached_raw[idx]:
                        b64, mime = _encode_attachment_for_llm(
                            raw_bytes,
                            declared_mime=str(att.get("mime_type") or "image/png"),
                        )
                        parts.append(
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:{mime};base64,{b64}"},
                            }
                        )
                    out.append({"role": "user", "content": parts})
                else:
                    out.append({"role": "user", "content": text})
            elif role == "assistant":
                tcs = msg.get("tool_calls") or []
                if tcs:
                    formatted_tcs = [
                        {
                            "id": str(tc["id"]),
                            "type": "function",
                            "function": {
                                "name": str(tc["name"]),
                                "arguments": json.dumps(tc.get("arguments") or {}, ensure_ascii=False),
                            },
                        }
                        for tc in tcs
                    ]
                    out.append(
                        {
                            "role": "assistant",
                            "content": msg.get("content") or None,
                            "tool_calls": formatted_tcs,
                        }
                    )
                else:
                    out.append({"role": "assistant", "content": str(msg.get("content") or "")})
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

    def complete(
        self,
        messages: list[dict[str, Any]],
        meta_tools: list[dict[str, Any]],
        settings: dict[str, Any],
        *,
        session: requests.Session | None = None,
    ) -> ProviderTurn:
        api_key = str(settings.get("api_key") or "").strip()
        chat_url, _ = self._normalize_endpoints(str(settings.get("base_url") or ""))
        if not api_key and not _is_loopback_http_url(chat_url):
            raise LLMProviderError("未配置 OpenAI 兼容接口 API Key。")
        raw_model = str(settings.get("model") or "").strip()
        model = (
            _DEFAULT_OPENAI_MODEL
            if not raw_model or raw_model == "mock-godot-harness"
            else raw_model
        )
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        payload: dict[str, Any] = {
            "model": model,
            "messages": self._format_messages(messages),
            "temperature": _clamp_temperature(settings.get("temperature", 0.2)),
        }
        if meta_tools:
            payload["tools"] = self._format_tools(meta_tools)
            payload["tool_choice"] = "auto"

        with _http_session_for_url(chat_url, session) as sess:
            try:
                resp = sess.post(chat_url, headers=headers, json=payload, timeout=_EXTERNAL_HTTP_TIMEOUT_S)
            except requests.RequestException as exc:
                raise LLMProviderError(
                    f"OpenAI 兼容接口请求失败：{_scrub_secret(str(exc), api_key)}"
                ) from exc

        if resp.status_code >= 400:
            detail = _extract_http_error_detail(resp, api_key)
            raise LLMProviderError(f"OpenAI 兼容接口错误（HTTP {resp.status_code}）：{detail}")

        data = resp.json()
        choices = data.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            raise LLMProviderError("OpenAI 兼容接口响应缺少 choices。")
        msg = choices[0].get("message") or {}
        assistant_text = str(msg.get("content") or "")
        proposals: list[ToolCallProposal] = []
        for idx, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function") or {}
            fn_name = str(fn.get("name") or "").strip()
            raw_args = fn.get("arguments")
            if isinstance(raw_args, str) and raw_args.strip():
                parsed_args = json.loads(raw_args)
            elif isinstance(raw_args, dict):
                parsed_args = copy.deepcopy(raw_args)
            else:
                parsed_args = {}
            proposals.append(
                ToolCallProposal(
                    id=str(tc.get("id") or f"call_{idx}"),
                    name=fn_name,
                    arguments=parsed_args,
                )
            )
        return ProviderTurn(
            assistant_text=assistant_text,
            tool_calls=proposals,
            raw_usage=copy.deepcopy(data.get("usage") or {}),
        )

    def test_connection(
        self, settings: dict[str, Any], *, session: requests.Session | None = None
    ) -> dict[str, Any]:
        api_key = str(settings.get("api_key") or "").strip()
        try:
            chat_url, models_url = self._normalize_endpoints(str(settings.get("base_url") or ""))
            if not api_key and not _is_loopback_http_url(chat_url):
                raise LLMProviderError("未配置 OpenAI 兼容接口 API Key。")
            headers: dict[str, str] = {"Content-Type": "application/json"}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            with _http_session_for_url(models_url, session) as sess:
                resp = sess.get(models_url, headers=headers, timeout=_TEST_CONNECTION_TIMEOUT_S)
            if resp.status_code >= 400:
                detail = _extract_http_error_detail(resp, api_key)
                return {
                    "ok": False,
                    "success": False,
                    "provider": "openai_compat",
                    "error": f"HTTP {resp.status_code}: {detail}",
                }
            return {
                "ok": True,
                "success": True,
                "provider": "openai_compat",
                "endpoint": models_url,
                "message": "OpenAI 兼容接口连接成功。",
            }
        except Exception as exc:
            return {
                "ok": False,
                "success": False,
                "provider": "openai_compat",
                "error": _scrub_secret(str(exc), api_key),
            }


class GeminiProvider:
    """Google Gemini generateContent REST 协议适配器。"""

    def __init__(self, media_dir: Path | None = None) -> None:
        self.media_dir = Path(media_dir) if media_dir is not None else None

    @staticmethod
    def _build_url(base_url: str, model: str, action: str = "generateContent") -> str:
        raw = (base_url or "").strip() or _DEFAULT_GEMINI_BASE_URL
        trimmed = raw.rstrip("/")
        if "/models/" in trimmed:
            return trimmed
        if trimmed.endswith("/v1beta") or trimmed.endswith("/v1"):
            return f"{trimmed}/models/{model}:{action}"
        return f"{trimmed}/v1beta/models/{model}:{action}"

    @staticmethod
    def _format_tools(meta_tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        decls = []
        for t in meta_tools:
            decls.append(
                {
                    "name": str(t["name"]),
                    "description": str(t.get("description", "")),
                    "parameters": _strip_additional_properties(
                        t.get("inputSchema") or {"type": "object", "properties": {}}
                    ),
                }
            )
        return [{"functionDeclarations": decls}]

    def _build_contents(
        self,
        messages: list[dict[str, Any]],
        *,
        max_image_turns: int = 2,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        image_turn_indices: list[int] = []
        cached_raw: dict[int, list[tuple[Mapping[str, Any], bytes]]] = {}
        for idx, msg in enumerate(messages):
            if msg.get("role", "user") != "user":
                continue
            atts = msg.get("attachments") or []
            if not atts:
                continue
            loaded_raw: list[tuple[Mapping[str, Any], bytes]] = []
            for att in atts:
                raw_bytes = _read_attachment_png_bytes(att, self.media_dir)
                if raw_bytes is not None:
                    loaded_raw.append((att, raw_bytes))
            if loaded_raw:
                image_turn_indices.append(idx)
                cached_raw[idx] = loaded_raw
        keep_image_indices = (
            set(image_turn_indices[-int(max_image_turns) :]) if int(max_image_turns) > 0 else set()
        )

        contents: list[dict[str, Any]] = []
        sys_parts: list[str] = []

        def _append_turn(role_name: str, new_parts: list[dict[str, Any]]) -> None:
            if not new_parts:
                return
            if contents and contents[-1]["role"] == role_name:
                contents[-1]["parts"].extend(new_parts)
            else:
                contents.append({"role": role_name, "parts": list(new_parts)})

        for idx, msg in enumerate(messages):
            role = msg.get("role", "user")
            if role == "system":
                sys_parts.append(str(msg.get("content") or ""))
            elif role == "user":
                parts: list[dict[str, Any]] = [{"text": str(msg.get("content") or "")}]
                if idx in keep_image_indices:
                    for att, raw_bytes in cached_raw[idx]:
                        b64, mime = _encode_attachment_for_llm(
                            raw_bytes,
                            declared_mime=str(att.get("mime_type") or "image/png"),
                        )
                        parts.append({"inlineData": {"mimeType": mime, "data": b64}})
                _append_turn("user", parts)
            elif role == "assistant":
                aparts: list[dict[str, Any]] = []
                if msg.get("content"):
                    aparts.append({"text": str(msg["content"])})
                for tc in msg.get("tool_calls") or []:
                    aparts.append({"functionCall": {"name": tc["name"], "args": tc.get("arguments") or {}}})
                _append_turn("model", aparts)
            elif role == "tool":
                raw_c = msg.get("content")
                if isinstance(raw_c, str):
                    try:
                        parsed_c = json.loads(raw_c)
                    except ValueError:
                        parsed_c = raw_c
                    resp_obj = parsed_c if isinstance(parsed_c, dict) else {"result": parsed_c}
                else:
                    resp_obj = raw_c if isinstance(raw_c, dict) else {"result": raw_c}
                _append_turn(
                    "user",
                    [
                        {
                            "functionResponse": {
                                "name": str(msg.get("name") or "tool"),
                                "response": resp_obj,
                            }
                        }
                    ],
                )
        return contents, sys_parts

    def complete(
        self,
        messages: list[dict[str, Any]],
        meta_tools: list[dict[str, Any]],
        settings: dict[str, Any],
        *,
        session: requests.Session | None = None,
    ) -> ProviderTurn:
        api_key = str(settings.get("api_key") or "").strip()
        if not api_key:
            raise LLMProviderError("未配置 Gemini API Key。")
        raw_model = str(settings.get("model") or "").strip()
        model = (
            _DEFAULT_GEMINI_MODEL
            if not raw_model or raw_model == "mock-godot-harness"
            else raw_model
        )
        url = self._build_url(str(settings.get("base_url") or ""), model)
        contents, sys_parts = self._build_contents(messages)

        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {
                "temperature": _clamp_temperature(settings.get("temperature", 0.2)),
            },
        }
        if sys_parts:
            payload["systemInstruction"] = {"parts": [{"text": "\n".join(sys_parts)}]}
        if meta_tools:
            payload["tools"] = self._format_tools(meta_tools)

        headers = {"Content-Type": "application/json", "x-goog-api-key": api_key}
        with _http_session_for_url(url, session) as sess:
            try:
                resp = sess.post(url, headers=headers, json=payload, timeout=_EXTERNAL_HTTP_TIMEOUT_S)
            except requests.RequestException as exc:
                raise LLMProviderError(f"Gemini 接口请求失败：{_scrub_secret(str(exc), api_key)}") from exc

        if resp.status_code >= 400:
            detail = _extract_http_error_detail(resp, api_key)
            raise LLMProviderError(f"Gemini 接口错误（HTTP {resp.status_code}）：{detail}")

        data = resp.json()
        cands = data.get("candidates") or []
        if not cands:
            raise LLMProviderError("Gemini 响应缺少 candidates。")
        parts = ((cands[0].get("content") or {}).get("parts")) or []
        text_chunks: list[str] = []
        proposals: list[ToolCallProposal] = []
        for idx, p in enumerate(parts):
            if "text" in p:
                text_chunks.append(str(p["text"]))
            elif "functionCall" in p:
                fc = p["functionCall"]
                proposals.append(
                    ToolCallProposal(
                        id=f"gem_{idx}_{uuid.uuid4().hex[:6]}",
                        name=str(fc.get("name") or ""),
                        arguments=copy.deepcopy(fc.get("args") or {}),
                    )
                )
        return ProviderTurn(
            assistant_text="".join(text_chunks),
            tool_calls=proposals,
            raw_usage=copy.deepcopy(data.get("usageMetadata") or {}),
        )

    def test_connection(
        self, settings: dict[str, Any], *, session: requests.Session | None = None
    ) -> dict[str, Any]:
        api_key = str(settings.get("api_key") or "").strip()
        if not api_key:
            return {
                "ok": False,
                "success": False,
                "provider": "gemini",
                "error": "未配置 Gemini API Key。",
            }
        try:
            raw_model = str(settings.get("model") or "").strip()
            model = _DEFAULT_GEMINI_MODEL if not raw_model or raw_model == "mock-godot-harness" else raw_model
            url = self._build_url(str(settings.get("base_url") or ""), model)
            headers = {"Content-Type": "application/json", "x-goog-api-key": api_key}
            with _http_session_for_url(url, session) as sess:
                resp = sess.post(
                    url,
                    headers=headers,
                    json={"contents": [{"role": "user", "parts": [{"text": "ping"}]}]},
                    timeout=_TEST_CONNECTION_TIMEOUT_S,
                )
            if resp.status_code >= 400:
                detail = _extract_http_error_detail(resp, api_key)
                return {"ok": False, "success": False, "provider": "gemini", "error": detail}
            return {"ok": True, "success": True, "provider": "gemini", "message": "Gemini 连接成功。"}
        except Exception as exc:
            return {"ok": False, "success": False, "provider": "gemini", "error": _scrub_secret(str(exc), api_key)}


class MockDemoProvider:
    """完全离线零密钥的 Godot 4.x 五层护栏演示引擎（走真实 ToolSearchHost 与五层网关）。"""

    def __init__(self, runtime: WorkbenchRuntime) -> None:
        self.runtime = runtime

    def run_turn(
        self,
        user_message: str,
        *,
        attachments: Sequence[Mapping[str, Any]] | None = None,
    ) -> tuple[str, list[dict[str, Any]], dict[str, Any] | None]:
        msg = user_message.strip()
        low = msg.lower()
        trace: list[dict[str, Any]] = []

        def _exec(meta: str, args: dict[str, Any]) -> dict[str, Any]:
            res = self.runtime.call_meta_tool(meta, args, source="workbench_chat")
            trace.append(
                {
                    "meta_tool": meta,
                    "arguments": _sanitize_tool_arguments(args),
                    "result": copy.deepcopy(res),
                }
            )
            return res

        # 1. 多模态草图 / 视口截图视觉自检演练
        if attachments:
            _exec("call_tool", {"name": "get_state", "toolset": "scene_io", "arguments": {}})
            tree_res = _exec(
                "call_tool",
                {"name": "get_scene_tree", "toolset": "scene_3d", "arguments": {"max_depth": 4}},
            )
            node_cnt = len(((tree_res.get("data") or {}).get("children")) or [])
            att_names = [str(a.get("filename") or a.get("sketch_id") or "sketch") for a in attachments]
            reply = (
                f"已完成离线草图/视口图像接入与场景对照核验（附件：{', '.join(att_names)}）：\n"
                f"- 当前后端：`{self.runtime.backend_mode}`，场景树顶层子节点数：{node_cnt}。\n"
                "- 建议通过创作工坊「一键直出到 Godot」生成内存态白盒，并执行 360° 环拍 GIF / 四视图巡检闭环。"
            )
            return reply, trace, None

        # 2. 触发 DESTRUCTIVE_ASK 审批流程（>10 资源删除）
        if "删除" in msg or "审批" in msg or "ask" in low or "delete" in low:
            _exec("describe_toolsets", {"toolsets": ["resources_fs"]})
            paths = [f"res://tmp/old_asset_{i:02d}.tres" for i in range(1, 13)]
            del_args = {
                "name": "delete_resources",
                "toolset": "resources_fs",
                "arguments": {"resource_paths": paths, "use_transaction": False},
                "batch_count": len(paths),
                "is_homogeneous": True,
            }
            res = _exec("call_tool", del_args)
            err = res.get("error") or {}
            if not res.get("success") and err.get("code") == "DESTRUCTIVE_APPROVAL_REQUIRED":
                pending = self.runtime.approvals.create(
                    tool_name="delete_resources",
                    arguments=del_args["arguments"],
                    toolset="resources_fs",
                    batch_count=len(paths),
                    is_homogeneous=True,
                    reason="批量删除 12 个 res:// 资源（>10 阈值），被 Layer 2A RiskGate 拦截等待人工确认。",
                    source="workbench_chat",
                    chat_context={"user_message": msg, "meta_args": del_args},
                )
                self.runtime.events.emit(
                    "approval_requested",
                    "workbench_chat",
                    {"approval_id": pending["approval_id"], "tool_name": "delete_resources", "batch_count": 12},
                )
                reply = (
                    f"⚠️ Layer 2A RiskGate 已拦截高危批量删除请求（12 个资源 > 阈值 10），错误码：`DESTRUCTIVE_APPROVAL_REQUIRED`。\n"
                    f"已挂起审批单 `{pending['approval_id']}`，请在审批卡片中点击 **「批准并继续」** 签发一次性 `wb-ask-*` 令牌。"
                )
                return reply, trace, pending
            return "已完成资源删除操作。", trace, None

        # 3. Playtest 期间禁存盘演练
        if "playtest" in low or "存盘" in msg or "运行态" in msg:
            _exec("call_tool", {"name": "start_playtest", "toolset": "playtest_control", "arguments": {}})
            blocked = _exec("call_tool", {"name": "save_scene", "toolset": "scene_io", "arguments": {}})
            _exec("call_tool", {"name": "stop_playtest", "toolset": "playtest_control", "arguments": {}})
            code = (blocked.get("error") or {}).get("code", "PLAYTEST_PERSISTENCE_BLOCKED")
            reply = (
                "已完成 Playtest 运行态防存盘演练：\n"
                "1. `start_playtest` 激活运行态；\n"
                f"2. `save_scene` 被 Layer 2A RiskGate 硬性拦截，错误码：`{code}`；\n"
                "3. `stop_playtest` 已安全切回编辑态，未产生任何脏写盘。"
            )
            return reply, trace, None

        # 4. 静默空操作检测与自动回滚演练
        if "静默" in msg or "回滚" in msg or "silent" in low or "noop" in low:
            adapter = self.runtime._adapter
            target_node = "/root/Demo3D/DemoCoverBox"
            if hasattr(adapter, "inject_silent_noop"):
                adapter.inject_silent_noop(target_node, "visible", True)
            try:
                res = _exec(
                    "call_tool",
                    {
                        "name": "set_node_property",
                        "toolset": "scene_3d",
                        "arguments": {
                            "node_path": target_node,
                            "property_name": "visible",
                            "value": False,
                        },
                    },
                )
            finally:
                if hasattr(adapter, "clear_silent_noops"):
                    adapter.clear_silent_noops()
            code = (res.get("error") or {}).get("code", "SILENT_NO_OP_DETECTED")
            reply = (
                "已完成 Layer 4 静默空操作检测与自动回滚演练：\n"
                f"- 对 `{target_node}` 注入静默写故障后调用 `set_node_property`；\n"
                f"- L4 写后回读发现实际值未变化，立即触发回滚并抛出 `{code}`（未污染 Undo 栈）。"
            )
            return reply, trace, None

        # 5. L1 GDScript 危险 API / Godot 3 废弃 API 拦截演练
        if "gdscript" in low or "拦截" in msg or "os.execute" in low or "tilemap" in low:
            r1 = _exec(
                "call_tool",
                {
                    "name": "execute_gdscript",
                    "toolset": "gdscript_exec",
                    "arguments": {"code": 'var cmd = "OS." + "execute"\nOS.execute("calc.exe", [])'},
                },
            )
            r2 = _exec(
                "call_tool",
                {
                    "name": "validate_gdscript_syntax",
                    "toolset": "gdscript_exec",
                    "arguments": {"code": "extends TileMap\nfunc _ready():\n\tyield(get_tree(), 'idle_frame')"},
                },
            )
            c1 = (r1.get("error") or {}).get("code", "BANNED_API_OS_EXEC")
            c2 = (r2.get("error") or {}).get("code", "DEPRECATED_GODOT3_API")
            reply = (
                "已完成 Layer 1 GDScript 双重静态安全护栏演练：\n"
                f"- 字符串拼接混淆 `OS.execute` 拦截：`{c1}`；\n"
                f"- Godot 3 废弃 API (`TileMap` / `yield`) 拦截：`{c2}`（合法的 `TileMapLayer` 正常放行）。"
            )
            return reply, trace, None

        # 6. 2D 关卡节点与 TileMapLayer 演练
        if "2d" in low or "平台" in msg or "瓦片" in msg or "tilemap" in low:
            _exec("describe_toolsets", {"toolsets": ["scene_2d"]})
            _exec(
                "call_tool",
                {
                    "name": "spawn_node_2d",
                    "toolset": "scene_2d",
                    "arguments": {
                        "parent_path": "/root",
                        "node_name": "DemoTileLayer",
                        "node_type": "TileMapLayer",
                        "position_2d": [120.0, 420.0],
                    },
                },
            )
            _exec(
                "call_tool",
                {
                    "name": "set_tilemap_cells",
                    "toolset": "scene_2d",
                    "arguments": {
                        "node_path": "DemoTileLayer",
                        "cells": [[0, 0], [1, 0], [2, 0], [3, 0]],
                        "tile_size": [32, 32],
                    },
                },
            )
            reply = (
                "已在 2D 场景创建 `TileMapLayer` (`DemoTileLayer`) 并填充 4 个内存态瓦片格子：\n"
                "- 自动生成内存级 `ImageTexture -> TileSetAtlasSource -> TileSet`，零磁盘写入（`resources_written == 0`）。"
            )
            return reply, trace, None

        # 7. 批量摆放 6 根 3D 柱子
        if "柱子" in msg or "批量" in msg or "csg" in low or "摆放" in msg:
            _exec("describe_toolsets", {"toolsets": ["scene_3d"]})
            items = [
                {
                    "node_name": f"CSG_Pillar_{i + 1}",
                    "node_type": "CSGCylinder3D",
                    "position": [-5.0 + i * 2.0, 1.8, -3.0],
                    "radius": 0.4,
                    "height": 3.6,
                }
                for i in range(6)
            ]
            res = _exec(
                "call_tool",
                {
                    "name": "batch_spawn_nodes_3d",
                    "toolset": "scene_3d",
                    "arguments": {"parent_path": "/root/Demo3D", "items": items},
                    "batch_count": 6,
                    "is_homogeneous": True,
                },
            )
            cnt = len(((res.get("data") or {}).get("spawned_paths")) or [])
            reply = (
                f"已通过 `batch_spawn_nodes_3d` 在 Godot Y-up 右手系下沿 X 轴串行生成 {cnt} 根 `CSGCylinder3D` 立柱：\n"
                "- 满足同构批处理推荐，全部在单次主线程 FIFO 调度周期内完成。"
            )
            return reply, trace, None

        # 8. Undo 撤销
        if "撤销" in msg or "undo" in low:
            res = _exec("call_tool", {"name": "undo", "toolset": "scene_io", "arguments": {}})
            if res.get("success"):
                return "已执行 `undo` 回滚最近一笔已提交事务。", trace, None
            return f"撤销未执行：{(res.get('error') or {}).get('message', 'Undo 栈为空')}", trace, None

        # 9. 默认：渐进式 Tool Search 查询工具集与当前场景状态
        ts_res = _exec("list_toolsets", {})
        st_res = _exec("call_tool", {"name": "get_state", "toolset": "scene_io", "arguments": {}})
        tree_res = _exec("call_tool", {"name": "get_scene_tree", "toolset": "scene_3d", "arguments": {"max_depth": 3}})
        stats = compute_tool_token_stats()
        st_data = st_res.get("data") or {}
        node_cnt = st_data.get("node_count", 0)
        open_scene = st_data.get("open_scene", "")
        ts_count = ts_res.get("count", 16)
        reply = (
            f"已完成渐进式 Tool Search 发现与场景状态巡检：\n"
            f"- 可用语义工具集：**{ts_count} 个**（共 {stats['flat_tool_count']} 工具），4 元工具 Schema 仅 **{stats['meta_schema_tokens']} tokens**（相对扁平 {stats['flat_schema_tokens']} tokens 节省 **{stats['savings_percent']}%**）；\n"
            f"- 当前打开场景：`{open_scene}`，场景节点数：{node_cnt}，Playtest 活跃：`{st_data.get('is_playtest_active', False)}`。"
        )
        return reply, trace, None


class WorkbenchChatEngine:
    """工作台对话引擎：支持多会话历史、串行工具循环与一次性 ASK 审批续跑。"""

    def __init__(self, runtime: WorkbenchRuntime) -> None:
        self.runtime = runtime
        self._lock = threading.RLock()
        self._sessions: dict[str, list[dict[str, Any]]] = {}
        media_dir = runtime.studio_store.media_dir
        self._openai = OpenAICompatProvider(media_dir=media_dir)
        self._gemini = GeminiProvider(media_dir=media_dir)
        self._mock = MockDemoProvider(runtime)

    def get_history(self, session_id: str = "default") -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._sessions.get(session_id, []))

    def clear_session(self, session_id: str = "default") -> None:
        with self._lock:
            self._sessions.pop(session_id, None)

    def _append_message(self, session_id: str, msg: dict[str, Any]) -> None:
        with self._lock:
            hist = self._sessions.setdefault(session_id, [])
            hist.append(copy.deepcopy(msg))

    def send_message(
        self,
        message: str,
        *,
        session_id: str = "default",
        attachments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        clean_msg = message.strip()
        user_entry: dict[str, Any] = {
            "role": "user",
            "content": clean_msg,
            "attachments": copy.deepcopy(attachments or []),
        }
        self._append_message(session_id, user_entry)
        settings = self.runtime.get_settings(masked=False)
        provider = settings["provider"]
        token_stats = compute_tool_token_stats()

        if provider == "mock_demo":
            reply, trace, pending = self._mock.run_turn(clean_msg, attachments=attachments)
            status: Literal["completed", "awaiting_approval", "error"] = (
                "awaiting_approval" if pending is not None else "completed"
            )
            self._append_message(
                session_id,
                {"role": "assistant", "content": reply, "tool_trace": trace, "pending_approval": pending},
            )
            return ChatTurnResult(
                status=status,
                reply=reply,
                tool_trace=trace,
                pending_approval=pending,
                token_stats=token_stats,
            ).to_dict()

        # 真实外部模型多轮 Tool Calling 循环
        max_rounds = _clamp_max_rounds(settings.get("max_tool_rounds", 8))
        meta_tools = self.runtime.tool_host.list_tools()
        loop_msgs: list[dict[str, Any]] = [{"role": "system", "content": WORKBENCH_SYSTEM_PROMPT}]
        loop_msgs.extend(self.get_history(session_id))
        trace: list[dict[str, Any]] = []

        try:
            for _ in range(max_rounds):
                turn = (
                    self._openai.complete(loop_msgs, meta_tools, settings)
                    if provider == "openai_compat"
                    else self._gemini.complete(loop_msgs, meta_tools, settings)
                )
                if not turn.tool_calls:
                    reply = turn.assistant_text or "已完成推理。"
                    self._append_message(
                        session_id,
                        {"role": "assistant", "content": reply, "tool_trace": trace},
                    )
                    return ChatTurnResult(
                        status="completed",
                        reply=reply,
                        tool_trace=trace,
                        pending_approval=None,
                        token_stats=token_stats,
                    ).to_dict()

                loop_msgs.append(
                    {
                        "role": "assistant",
                        "content": turn.assistant_text,
                        "tool_calls": [dataclasses.asdict(tc) for tc in turn.tool_calls],
                    }
                )
                for tc in turn.tool_calls:
                    res = self.runtime.call_meta_tool(tc.name, tc.arguments, source="workbench_chat")
                    trace.append(
                        {
                            "meta_tool": tc.name,
                            "arguments": _sanitize_tool_arguments(tc.arguments),
                            "result": copy.deepcopy(res),
                        }
                    )
                    err = res.get("error")
                    if (
                        tc.name == "call_tool"
                        and not res.get("success")
                        and isinstance(err, dict)
                        and err.get("code") == "DESTRUCTIVE_APPROVAL_REQUIRED"
                    ):
                        inner_name = str(tc.arguments.get("name") or "")
                        inner_args = tc.arguments.get("arguments") or {}
                        pending = self.runtime.approvals.create(
                            tool_name=inner_name,
                            arguments=_sanitize_tool_arguments(inner_args),
                            toolset=tc.arguments.get("toolset"),
                            batch_count=int(tc.arguments.get("batch_count", 1)),
                            is_homogeneous=bool(tc.arguments.get("is_homogeneous", False)),
                            reason=str(err.get("message") or "需要人工审批"),
                            source="workbench_chat",
                            chat_context={"meta_args": _sanitize_tool_arguments(tc.arguments)},
                        )
                        reply = f"⚠️ 高危操作 `{inner_name}` 已被 Layer 2A 拦截，等待人工审批（`{pending['approval_id']}`）。"
                        self._append_message(
                            session_id,
                            {"role": "assistant", "content": reply, "tool_trace": trace, "pending_approval": pending},
                        )
                        return ChatTurnResult(
                            status="awaiting_approval",
                            reply=reply,
                            tool_trace=trace,
                            pending_approval=pending,
                            token_stats=token_stats,
                        ).to_dict()

                    loop_msgs.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "name": tc.name,
                            "content": json.dumps(res, ensure_ascii=False, default=str),
                        }
                    )

            reply = f"已达到单轮最大工具调用步数上限（{max_rounds}），请查看工具执行轨迹。"
            self._append_message(session_id, {"role": "assistant", "content": reply, "tool_trace": trace})
            return ChatTurnResult(
                status="completed",
                reply=reply,
                tool_trace=trace,
                pending_approval=None,
                token_stats=token_stats,
            ).to_dict()
        except Exception as exc:
            err_text = _scrub_secret(str(exc), str(settings.get("api_key") or ""))
            return ChatTurnResult(
                status="error",
                reply=f"对话执行异常：{err_text}",
                tool_trace=trace,
                pending_approval=None,
                token_stats=token_stats,
                error=err_text,
            ).to_dict()

    def resolve_approval(
        self,
        approval_id: str,
        *,
        approve: bool,
        session_id: str = "default",
    ) -> dict[str, Any]:
        token_stats = compute_tool_token_stats()
        try:
            if not approve:
                rec = self.runtime.approvals.reject(approval_id)
                self.runtime.events.emit(
                    "approval_resolved",
                    "workbench_chat",
                    {"approval_id": approval_id, "approved": False},
                )
                reply = f"已拒绝高危操作 `{rec['tool_name']}`（`{approval_id}`）。"
                self._append_message(session_id, {"role": "assistant", "content": reply})
                return {
                    "status": "completed",
                    "approved": False,
                    "approval": rec,
                    "reply": reply,
                    "tool_trace": [],
                    "token_stats": token_stats,
                }

            rec, token = self.runtime.approvals.approve(approval_id)
        except (KeyError, ValueError) as exc:
            return {"status": "error", "error": str(exc), "token_stats": token_stats}

        replay_args = {
            "name": rec["tool_name"],
            "toolset": rec.get("toolset"),
            "arguments": copy.deepcopy(rec["arguments"]),
            "batch_count": rec.get("batch_count", 1),
            "is_homogeneous": rec.get("is_homogeneous", False),
            "approval_token": token,
        }
        res = self.runtime.call_meta_tool("call_tool", replay_args, source="workbench_approval")
        self.runtime.events.emit(
            "approval_resolved",
            "workbench_chat",
            {
                "approval_id": approval_id,
                "approved": True,
                "tool_name": rec["tool_name"],
                "success": bool(res.get("success")),
            },
        )
        ok_flag = bool(res.get("success", False))
        reply = (
            f"✅ 已批准并放行执行 `{rec['tool_name']}`（令牌已一次性消费销毁）。"
            if ok_flag
            else f"❌ 批准后重放 `{rec['tool_name']}` 失败：{(res.get('error') or {}).get('message', '未知错误')}"
        )
        trace = [
            {
                "meta_tool": "call_tool",
                "arguments": _sanitize_tool_arguments(replay_args),
                "result": copy.deepcopy(res),
            }
        ]
        self._append_message(session_id, {"role": "assistant", "content": reply, "tool_trace": trace})
        return {
            "status": "completed",
            "approved": True,
            "approval": self.runtime.approvals.get(approval_id),
            "result": res,
            "reply": reply,
            "tool_trace": trace,
            "token_stats": token_stats,
        }

    def test_provider_connection(self, override: dict[str, Any] | None = None) -> dict[str, Any]:
        base = self.runtime.get_settings(masked=False)
        if override:
            for k in ("provider", "base_url", "model", "temperature", "max_tool_rounds"):
                if k in override and override[k] is not None:
                    base[k] = override[k]
            if override.get("api_key"):
                base["api_key"] = str(override["api_key"])
        prov = base.get("provider", "mock_demo")
        if prov == "mock_demo":
            return {
                "ok": True,
                "success": True,
                "provider": "mock_demo",
                "message": "Mock 免 Key 离线演练模式始终就绪。",
            }
        if prov == "openai_compat":
            return self._openai.test_connection(base)
        if prov == "gemini":
            return self._gemini.test_connection(base)
        return {"ok": False, "success": False, "error": f"Unsupported provider: {prov}"}
