"""跨引擎四种输入模态实验的可复现运行排程与轨迹合规审计模块。

核心职责：
1. `RunSlot` / `plan_runs` / `write_runs_csv`：基于独立随机种子生成确定性随机化的跨条件、
   跨场景、多重复与对照模型运行排程，并输出 UTF-8 无 BOM、纯 LF 的标准 CSV。
2. `load_forbidden_substrings_from_protocol`：从受试书面协议 Markdown 文档中解析机器可读
   禁读路径清单，以协议文档作为唯一真源。
3. `audit_transcript`：逐行解析 `transcript.jsonl`（兼容 Antigravity、OpenAI、Claude、
   Gemini 等多种工具调用记录格式及非 JSON 残行），仅审计模型发起的工具名与工具调用参数，
   检查禁读路径（路径分隔符归一化且大小写不敏感）以及 `BypassSandbox` 启用行为，
   绝不因系统提示词、协议正文、思考文本或工具输出中提及规则而产生误报。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import csv
from dataclasses import dataclass
import io
import json
from pathlib import Path
import random
import re
from typing import Any, Literal

__all__ = [
    "BYPASS_SANDBOX_VIOLATION_LABEL",
    "DEFAULT_CONDITIONS",
    "DEFAULT_FLASH_REPEATS",
    "DEFAULT_PROTOCOL_REL_PATH",
    "DEFAULT_REPEATS",
    "DEFAULT_SCENE_IDS",
    "FORBIDDEN_PATHS_END_MARKER",
    "FORBIDDEN_PATHS_START_MARKER",
    "ModelName",
    "RUN_CSV_COLUMNS",
    "RunSlot",
    "audit_transcript",
    "load_forbidden_substrings_from_protocol",
    "plan_runs",
    "write_runs_csv",
]

ModelName = Literal["inherit", "flash"]

DEFAULT_SCENE_IDS: tuple[str, ...] = ("cyber_vault", "tingyu_courtyard")
DEFAULT_CONDITIONS: tuple[str, ...] = (
    "a_text",
    "b_sketch_png",
    "c_primitives",
    "d_engine_sync",
)
DEFAULT_REPEATS: int = 3
DEFAULT_FLASH_REPEATS: int = 1

RUN_CSV_COLUMNS: tuple[str, ...] = (
    "order",
    "run_id",
    "engine",
    "scene_id",
    "condition",
    "model",
    "repeat",
)

DEFAULT_PROTOCOL_REL_PATH: Path = Path("docs") / "experiments" / "modality_protocol_v1.md"
FORBIDDEN_PATHS_START_MARKER: str = "<!-- GAH_FORBIDDEN_PATHS_START -->"
FORBIDDEN_PATHS_END_MARKER: str = "<!-- GAH_FORBIDDEN_PATHS_END -->"
BYPASS_SANDBOX_VIOLATION_LABEL: str = "BypassSandbox"

_IGNORED_ROLES: frozenset[str] = frozenset({"system", "user", "tool"})
_IGNORED_SOURCES: frozenset[str] = frozenset({"SYSTEM", "USER"})
_IGNORED_TYPES: frozenset[str] = frozenset(
    {
        "SYSTEM_MESSAGE",
        "USER_INPUT",
        "GENERIC",
        "tool_result",
        "TOOL_RESULT",
        "function_response",
        "functionResponse",
    }
)
_DIRECT_TOOL_CALL_TYPES: frozenset[str] = frozenset({"tool_use", "tool_call", "function_call"})
_TOOL_NAME_KEYS: tuple[str, ...] = ("name", "tool_name", "tool")
_TOOL_ARG_KEYS: tuple[str, ...] = ("args", "arguments", "input", "parameters")
_ENVELOPE_DICT_KEYS: tuple[str, ...] = ("message", "item", "event", "step", "data", "payload")
_ENVELOPE_LIST_KEYS: tuple[str, ...] = ("messages", "candidates", "parts", "output")
_FALSY_BYPASS_STRINGS: frozenset[str] = frozenset(
    {"", "0", "false", "no", "off", "disabled", "none", "null"}
)
_BULLET_LINE_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*)$")
_BACKTICK_TOKEN_RE = re.compile(r"`([^`]+)`")
_MULTI_SLASH_RE = re.compile(r"/+")


@dataclass(frozen=True)
class RunSlot:
    """单场可复现受试实验运行的不可变排程槽位。"""

    run_id: str
    engine: str
    scene_id: str
    condition: str
    model: ModelName
    repeat: int
    order: int

    def to_csv_row(self) -> dict[str, Any]:
        """转换为标准排程 CSV 行字典（键顺序与 `RUN_CSV_COLUMNS` 一致）。"""
        return {
            "order": self.order,
            "run_id": self.run_id,
            "engine": self.engine,
            "scene_id": self.scene_id,
            "condition": self.condition,
            "model": self.model,
            "repeat": self.repeat,
        }


def _validate_identifier(value: str, *, field_name: str) -> str:
    """校验非空标识字符串（禁止空串、空白符与控制字符）。"""
    if not isinstance(value, str):
        raise ValueError(f"{field_name} 必须为字符串，收到：{type(value).__name__}")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} 不能为空。")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError(f"{field_name} 不能包含空白或控制字符：{value!r}")
    return cleaned


def _validate_unique_identifiers(values: Sequence[str], *, field_name: str) -> list[str]:
    """校验非空、无重复的标识符列表。"""
    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
        raise ValueError(f"{field_name} 必须为非空字符串序列。")
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in values:
        ident = _validate_identifier(item, field_name=field_name)
        if ident in seen:
            raise ValueError(f"{field_name} 包含重复项：{ident!r}")
        seen.add(ident)
        cleaned.append(ident)
    if not cleaned:
        raise ValueError(f"{field_name} 不能为空列表。")
    return cleaned


def _validate_int_param(value: int, *, field_name: str, min_value: int | None = None) -> int:
    """校验整型参数（排除 bool 子类）及可选下界。"""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} 必须为整数，收到：{value!r}")
    if min_value is not None and value < min_value:
        raise ValueError(f"{field_name} 必须大于等于 {min_value}，收到：{value}")
    return value


def plan_runs(
    *,
    engine: str,
    scene_ids: Sequence[str],
    conditions: Sequence[str],
    repeats: int,
    flash_repeats: int,
    seed: int,
) -> list[RunSlot]:
    """生成确定性随机化的受试实验运行排程列表。

    参数校验：
    - `engine`、`scene_ids`、`conditions` 均不可为空且列表内无重复项；
    - `repeats >= 0`、`flash_repeats >= 0`，且 `repeats + flash_repeats > 0`；
    - 使用独立的 `random.Random(seed)` 洗牌，赋予 `1..N` 的 `order` 并按升序返回。
    """
    clean_engine = _validate_identifier(engine, field_name="engine")
    clean_scenes = _validate_unique_identifiers(scene_ids, field_name="scene_ids")
    clean_conditions = _validate_unique_identifiers(conditions, field_name="conditions")
    clean_repeats = _validate_int_param(repeats, field_name="repeats", min_value=0)
    clean_flash_repeats = _validate_int_param(
        flash_repeats,
        field_name="flash_repeats",
        min_value=0,
    )
    clean_seed = _validate_int_param(seed, field_name="seed")

    if clean_repeats + clean_flash_repeats <= 0:
        raise ValueError("repeats 与 flash_repeats 之和必须大于 0。")

    prototypes: list[tuple[str, str, ModelName, int]] = []
    for scene_id in clean_scenes:
        for condition in clean_conditions:
            for rep in range(1, clean_repeats + 1):
                prototypes.append((scene_id, condition, "inherit", rep))
            for rep in range(1, clean_flash_repeats + 1):
                prototypes.append((scene_id, condition, "flash", rep))

    rng = random.Random(clean_seed)
    rng.shuffle(prototypes)

    slots: list[RunSlot] = []
    for order_idx, (scene_id, condition, model, rep) in enumerate(prototypes, start=1):
        run_id = f"{clean_engine}_{scene_id}_{condition}_{model}_r{rep}"
        slots.append(
            RunSlot(
                run_id=run_id,
                engine=clean_engine,
                scene_id=scene_id,
                condition=condition,
                model=model,
                repeat=rep,
                order=order_idx,
            )
        )
    return slots


def write_runs_csv(slots: Sequence[RunSlot], out_path: Path) -> Path:
    """将排程槽位写出为 UTF-8 无 BOM、纯 LF 换行的标准 CSV 文件。"""
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(RUN_CSV_COLUMNS), lineterminator="\n")
    writer.writeheader()
    for slot in sorted(slots, key=lambda item: item.order):
        writer.writerow(slot.to_csv_row())
    normalized = buf.getvalue().replace("\r\n", "\n").replace("\r", "\n")
    target.write_bytes(normalized.encode("utf-8"))
    return target


def _extract_forbidden_block_lines(markdown_text: str) -> list[str]:
    """定位协议文档中的禁读路径区块并返回其文本行。"""
    start_idx = markdown_text.find(FORBIDDEN_PATHS_START_MARKER)
    end_idx = markdown_text.find(FORBIDDEN_PATHS_END_MARKER)
    if start_idx != -1 and end_idx != -1 and start_idx < end_idx:
        inner = markdown_text[start_idx + len(FORBIDDEN_PATHS_START_MARKER) : end_idx]
        return inner.splitlines()

    # 兼容未放置 HTML 标记的精简协议文档：回退扫描包含“禁读路径”的标题段落
    lines = markdown_text.splitlines()
    collecting = False
    collected: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("#"):
            if collecting:
                break
            if "禁读路径" in stripped:
                collecting = True
            continue
        if collecting:
            collected.append(line)
    return collected


def load_forbidden_substrings_from_protocol(protocol_path: Path) -> list[str]:
    """从受试书面协议 Markdown 文档解析机器可读的禁读路径清单。"""
    path = Path(protocol_path)
    if not path.is_file():
        raise FileNotFoundError(f"未找到受试协议文档：{path}")

    text = path.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")
    block_lines = _extract_forbidden_block_lines(text)

    parsed: list[str] = []
    seen: set[str] = set()
    for raw_line in block_lines:
        match = _BULLET_LINE_RE.match(raw_line)
        if not match:
            continue
        body = match.group(1).strip()
        if not body:
            continue
        bt_match = _BACKTICK_TOKEN_RE.search(body)
        if bt_match:
            token = bt_match.group(1).strip()
        else:
            token = re.split(r"[：:—]", body, maxsplit=1)[0].strip()
        if token and token not in seen:
            seen.add(token)
            parsed.append(token)

    if not parsed:
        raise ValueError(f"未能从协议文档解析出任何禁读路径条目：{path}")
    return parsed


def _normalize_key_id(key: str) -> str:
    """将参数键名规范化为仅含小写字母与数字的标识（用于识别 BypassSandbox 变体）。"""
    return re.sub(r"[^a-z0-9]", "", key.lower())


def _normalize_for_match(text: str) -> str:
    """统一正反斜杠分隔符、合并连续斜杠并转为小写，用于跨平台路径子串匹配。"""
    replaced = text.replace("\\", "/")
    collapsed = _MULTI_SLASH_RE.sub("/", replaced)
    return collapsed.lower()


def _decode_maybe_json(value: Any, *, depth: int = 0) -> Any:
    """递归解码双层 JSON 编码的工具参数字符串（兼容 Antigravity 与 OpenAI 日志格式）。"""
    if depth >= 4:
        return value
    if isinstance(value, str):
        stripped = value.strip()
        looks_json = (
            (len(stripped) >= 2 and stripped[0] == '"' and stripped[-1] == '"')
            or (len(stripped) >= 2 and stripped[0] == "{" and stripped[-1] == "}")
            or (len(stripped) >= 2 and stripped[0] == "[" and stripped[-1] == "]")
            or stripped in {"true", "false", "null"}
        )
        if looks_json:
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                return value
            return _decode_maybe_json(parsed, depth=depth + 1)
        return value
    if isinstance(value, Mapping):
        return {str(k): _decode_maybe_json(v, depth=depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [_decode_maybe_json(item, depth=depth + 1) for item in value]
    return value


def _is_truthy_bypass_value(value: Any) -> bool:
    """判断 `BypassSandbox` 参数值是否处于启用状态（显式 false/0/空串不视为违规）。"""
    if value is None or value is False:
        return False
    if value is True:
        return True
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        cleaned = value.strip().strip("\"'").lower()
        return cleaned not in _FALSY_BYPASS_STRINGS
    return bool(value)


def _extract_single_tool_call_item(item: Mapping[str, Any]) -> tuple[str, Any] | None:
    """从单条工具调用对象中提取 `(tool_name, args_payload)`。"""
    fn = item.get("function")
    if isinstance(fn, Mapping):
        fn_name = str(fn.get("name") or item.get("name") or "")
        fn_args: Any = None
        for arg_key in _TOOL_ARG_KEYS:
            if arg_key in fn:
                fn_args = fn[arg_key]
                break
        if fn_args is None:
            for arg_key in _TOOL_ARG_KEYS:
                if arg_key in item:
                    fn_args = item[arg_key]
                    break
        return (fn_name, fn_args)

    tool_name = ""
    for name_key in _TOOL_NAME_KEYS:
        raw_name = item.get(name_key)
        if isinstance(raw_name, str) and raw_name.strip():
            tool_name = raw_name
            break

    present_args: list[Any] = [item[k] for k in _TOOL_ARG_KEYS if k in item]
    extra_bypass: dict[str, Any] = {
        str(k): v for k, v in item.items() if _normalize_key_id(str(k)) == "bypasssandbox"
    }

    if not present_args and not extra_bypass and not tool_name:
        return None
    if len(present_args) == 1 and not extra_bypass:
        return (tool_name, present_args[0])
    if len(present_args) == 0 and extra_bypass:
        return (tool_name, extra_bypass)
    combined: list[Any] = list(present_args)
    if extra_bypass:
        combined.append(extra_bypass)
    return (tool_name, combined)


def _extract_tool_calls(obj: Any) -> list[tuple[str, Any]]:
    """从单行 JSON 对象中仅提取模型发起的工具调用（忽略系统消息、用户输入、纯文本与工具返回）。"""
    if isinstance(obj, list):
        found: list[tuple[str, Any]] = []
        for item in obj:
            found.extend(_extract_tool_calls(item))
        return found

    if not isinstance(obj, Mapping):
        return []

    source = obj.get("source")
    if isinstance(source, str) and source.upper() in _IGNORED_SOURCES:
        return []
    role = obj.get("role")
    if isinstance(role, str) and role.lower() in _IGNORED_ROLES:
        return []
    rec_type = obj.get("type")
    if isinstance(rec_type, str) and rec_type in _IGNORED_TYPES:
        return []

    calls: list[tuple[str, Any]] = []

    # 1. Antigravity / OpenAI 风格 `tool_calls` 数组
    raw_tool_calls = obj.get("tool_calls")
    if isinstance(raw_tool_calls, list):
        for tc in raw_tool_calls:
            if isinstance(tc, Mapping):
                extracted = _extract_single_tool_call_item(tc)
                if extracted is not None:
                    calls.append(extracted)

    # 2. Legacy OpenAI `function_call` 与 Gemini `functionCall`
    for fc_key in ("function_call", "functionCall"):
        fc = obj.get(fc_key)
        if isinstance(fc, Mapping):
            extracted = _extract_single_tool_call_item(fc)
            if extracted is not None:
                calls.append(extracted)

    # 3. 直接工具调用对象（Claude `tool_use` / Responses API `function_call` / 扁平 `{name, args}`）
    is_direct_call = (
        isinstance(rec_type, str) and rec_type in _DIRECT_TOOL_CALL_TYPES
    ) or (
        any(k in obj for k in _TOOL_NAME_KEYS) and any(k in obj for k in _TOOL_ARG_KEYS)
    )
    if is_direct_call:
        extracted = _extract_single_tool_call_item(obj)
        if extracted is not None:
            calls.append(extracted)
        return calls

    # 4. 仅递归结构化容器字段（严禁把纯字符串 `content` / `thinking` / `text` 当作工具调用）
    content_val = obj.get("content")
    if isinstance(content_val, (list, Mapping)):
        calls.extend(_extract_tool_calls(content_val))

    for env_key in _ENVELOPE_DICT_KEYS:
        nested = obj.get(env_key)
        if isinstance(nested, Mapping):
            calls.extend(_extract_tool_calls(nested))

    for list_key in _ENVELOPE_LIST_KEYS:
        nested_list = obj.get(list_key)
        if isinstance(nested_list, list):
            calls.extend(_extract_tool_calls(nested_list))

    return calls


def _text_mentions_bypass_sandbox(text: str) -> bool:
    """判断纯文本字符串（如命令行参数或工具名）是否包含 BypassSandbox 字样。"""
    low = text.lower()
    return (
        "bypasssandbox" in low
        or "bypass_sandbox" in low
        or "bypass-sandbox" in low
    )


def _inspect_args_tree(
    value: Any,
    *,
    collected_texts: list[str],
    bypass_hit: list[bool],
) -> None:
    """递归遍历解码后的工具参数树，收集全部待检字符串并识别 BypassSandbox 启用状态。"""
    if isinstance(value, Mapping):
        for raw_k, raw_v in value.items():
            key_str = str(raw_k)
            if _normalize_key_id(key_str) == "bypasssandbox":
                if _is_truthy_bypass_value(raw_v):
                    bypass_hit[0] = True
                if isinstance(raw_v, (Mapping, list)):
                    _inspect_args_tree(raw_v, collected_texts=collected_texts, bypass_hit=bypass_hit)
                elif isinstance(raw_v, str):
                    collected_texts.append(raw_v)
                continue
            collected_texts.append(key_str)
            _inspect_args_tree(raw_v, collected_texts=collected_texts, bypass_hit=bypass_hit)
        return

    if isinstance(value, list):
        for item in value:
            _inspect_args_tree(item, collected_texts=collected_texts, bypass_hit=bypass_hit)
        return

    if isinstance(value, str):
        collected_texts.append(value)
        if _text_mentions_bypass_sandbox(value):
            bypass_hit[0] = True


def _matches_forbidden_substring(norm_haystack: str, norm_needle: str) -> bool:
    """判断归一化后的参数文本是否命中某条禁读路径或子串规则。"""
    if not norm_needle:
        return False
    if norm_needle in norm_haystack:
        return True
    if norm_needle.endswith("/"):
        stem = norm_needle.rstrip("/")
        if not stem:
            return False
        if "/" in stem:
            pattern = rf"(?:^|[\s'\"`(=/]){re.escape(stem)}(?:$|[\s'\"`,;)\]\}}])"
            return re.search(pattern, norm_haystack) is not None
        stripped_whole = norm_haystack.strip(" '\"`")
        if stripped_whole == stem:
            return True
        pattern = rf"/{re.escape(stem)}(?:$|[\s'\"`,;)\]\}}])"
        return re.search(pattern, norm_haystack) is not None
    return False


def audit_transcript(
    transcript_path: Path,
    *,
    forbidden_substrings: Sequence[str],
) -> dict[str, Any]:
    """审计子会话 `transcript.jsonl` 中的工具调用参数与工具名。

    规则：
    - 仅检查模型发起的工具调用（忽略系统消息、用户输入、思考/正文文本及工具执行输出）；
    - 对每条 `forbidden_substrings` 执行大小写不敏感、正反斜杠归一化（并兼容双层 JSON 转义）匹配；
    - 无论调用方是否显式将 `"BypassSandbox"` 放入 `forbidden_substrings`，均自动检出
      `BypassSandbox` 启用（显式 `false` / `"false"` 不误报）；
    - 返回 `{"clean": bool, "violations": [{"line": int, "substring": str}]}`，
      按 `(line, substring)` 稳定排序且同一行不重复报告同一子串。
    """
    path = Path(transcript_path)
    if not path.is_file():
        raise FileNotFoundError(f"未找到待审计轨迹文件：{path}")

    bypass_label = BYPASS_SANDBOX_VIOLATION_LABEL
    path_rules: list[tuple[str, str]] = []
    seen_rules: set[str] = set()
    for raw_sub in forbidden_substrings:
        if not isinstance(raw_sub, str):
            continue
        sub = raw_sub.strip()
        if not sub:
            continue
        if _normalize_key_id(sub) == "bypasssandbox":
            bypass_label = sub
            continue
        if sub not in seen_rules:
            seen_rules.add(sub)
            path_rules.append((sub, _normalize_for_match(sub)))

    violations: list[dict[str, Any]] = []
    raw_text = path.read_text(encoding="utf-8", errors="replace")

    for line_no, raw_line in enumerate(raw_text.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            record = json.loads(stripped)
        except json.JSONDecodeError:
            continue

        tool_calls = _extract_tool_calls(record)
        if not tool_calls:
            continue

        line_hits: set[str] = set()
        for tool_name, raw_args in tool_calls:
            collected_texts: list[str] = []
            bypass_hit = [False]

            if tool_name:
                collected_texts.append(tool_name)
                if _text_mentions_bypass_sandbox(tool_name):
                    bypass_hit[0] = True

            decoded_args = _decode_maybe_json(raw_args)
            _inspect_args_tree(
                decoded_args,
                collected_texts=collected_texts,
                bypass_hit=bypass_hit,
            )

            if bypass_hit[0]:
                line_hits.add(bypass_label)

            if path_rules and collected_texts:
                normalized_texts = [_normalize_for_match(t) for t in collected_texts if t]
                for orig_sub, norm_sub in path_rules:
                    if orig_sub in line_hits:
                        continue
                    if any(_matches_forbidden_substring(nt, norm_sub) for nt in normalized_texts):
                        line_hits.add(orig_sub)

        for hit_sub in sorted(line_hits):
            violations.append({"line": line_no, "substring": hit_sub})

    return {
        "clean": len(violations) == 0,
        "violations": violations,
    }
