"""Layer 2A — 风险权限分级、res:// 源码写锁、DESTRUCTIVE_ASK 门禁与 Playtest 防写盘禁令。"""

from __future__ import annotations

from collections.abc import Mapping
import posixpath
import re
from typing import Any, Callable
import unicodedata

from godot_harness.config import (
    DESTRUCTIVE_ASSET_COUNT_THRESHOLD,
    DESTRUCTIVE_CONFIG_EXTENSIONS,
    DESTRUCTIVE_CONFIG_FILES,
    DESTRUCTIVE_INTERNAL_DIRS,
    PROTECTED_HARNESS_ADDON_PREFIX,
    SOURCE_CODE_EXTENSIONS,
)
from godot_harness.models import (
    DestructiveApprovalRequiredError,
    EngineRuntimeState,
    PlaytestPersistenceBlockedError,
    RiskGateError,
    RiskTier,
    SourceLockError,
    ToolCallRequest,
)

READ_TOOLS: frozenset[str] = frozenset(
    {
        "get_state",
        "get_scene_tree",
        "find_resources",
        "validate_res_path",
        "raycast_3d",
        "raycast_2d",
        "eval_gdscript_expr",
        "validate_gdscript_syntax",
        "eval_python_expr",
        "query_playtest_state",
        "capture_viewport_png",
        "capture_orbit_turntable",
        "inspect_frame_luma",
        "probe_godot_scene",
        "compute_sync_diff",
        "run_godot_headless_check",
        "audit_scene_conventions",
        "run_godot_tests",
        "query_editor_logs",
        "get_script_diagnostics",
        "probe_endpoint",
        "get_godot_capabilities",
        "read_property",
        "query_node_lock",
        "connect",
    }
)

READ_PREFIXES: tuple[str, ...] = (
    "get_",
    "read_",
    "list_",
    "describe_",
    "query_",
    "find_",
    "search_",
    "inspect_",
    "audit_",
    "validate_",
)

EXTERNAL_WRITE_TOOLS: frozenset[str] = frozenset(
    {
        "save_scene",
        "save_all_scenes",
        "save_resource",
        "save_resources",
        "save_project_settings",
        "write_gdscript",
        "edit_gdscript",
        "write_source_file",
        "write_external_file",
        "git_commit",
    }
)

DESTRUCTIVE_ASSET_TOOLS: frozenset[str] = frozenset(
    {"delete_resources", "delete_nodes"}
)

DESTRUCTIVE_CONFIG_TOOLS: frozenset[str] = frozenset(
    {"edit_project_godot", "edit_export_presets", "modify_config"}
)

DESTRUCTIVE_ENGINE_TOOLS: frozenset[str] = frozenset(
    {
        "rebuild_scene_destructive",
        "reset_project_settings",
    }
)

SOURCE_WRITE_TOOLS: frozenset[str] = frozenset(
    {
        "write_gdscript",
        "edit_gdscript",
        "write_source_file",
        "write_file",
    }
)

PLAYTEST_PERSISTENCE_TOOLS: frozenset[str] = frozenset(
    {
        "save_scene",
        "save_all_scenes",
        "save_resource",
        "save_resources",
        "save_project_settings",
        "write_gdscript",
        "edit_gdscript",
        "write_source_file",
    }
)

TRANSACTIONAL_WRITE_TOOLS: frozenset[str] = frozenset(
    {
        "set_node_property",
        "set_node_3d_transform",
        "set_node_2d_transform",
        "set_material_parameter",
        "set_light_3d",
        "set_light_2d",
        "spawn_node_3d",
        "spawn_node_2d",
        "create_csg_node",
        "build_csg_boolean",
        "create_polygon_2d",
        "set_tilemap_cells",
        "apply_semantic_blockout_colors",
        "delete_resources",
        "delete_nodes",
        "write_gdscript",
        "edit_gdscript",
        "write_source_file",
    }
)

PATH_ARGUMENT_KEYS: tuple[str, ...] = (
    "file_path",
    "filepath",
    "filename",
    "file",
    "output_path",
    "script_path",
    "res_path",
    "scene_path",
    "config_path",
    "path",
    "target_path",
    "target_file",
    "target",
    "config_file",
    "paths",
    "resource_path",
    "resource_paths",
    "files",
    "targets",
    "items",
    "nodes",
    "node_paths",
    "operations",
    "source_path",
    "destination_path",
    "dest",
    "destination",
    "root_path",
)

DESTRUCTIVE_BATCH_PATH_KEYS: frozenset[str] = frozenset(
    {
        "resource_paths",
        "node_paths",
        "paths",
        "files",
        "targets",
        "items",
        "nodes",
        "operations",
    }
)

_PLAYTEST_SAVE_CALL_RE = re.compile(
    r"(?:"
    r"\bResourceSaver\s*\.\s*(?:save|call|callv|call_deferred)\b"
    r"|\bEditorInterface\s*\.\s*(?:save_scene|save_all_scenes|call|callv|call_deferred)\b"
    r"|\bCallable\s*\(\s*(?:ResourceSaver|EditorInterface)\b"
    r")"
)
_QUOTE_CONCAT_RE = re.compile(r"""&?(['"])\s*\+\s*&?(['"])""")
_PLAYTEST_ALIAS_RE = re.compile(
    r"^(?:var|const)\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?::[^=\n]*)?=\s*(.+)$"
)
_PLAYTEST_CODE_KEYS: tuple[str, ...] = (
    "code",
    "script",
    "content",
    "expression",
    "gdscript",
    "gd_code",
)


def _normalize_tool_name(tool_name: str) -> str:
    return tool_name.strip().lower() if isinstance(tool_name, str) else ""


def _strip_gdscript_comments_simple(text: str) -> str:
    out: list[str] = []
    i = 0
    n = len(text)
    in_quote: str | None = None
    while i < n:
        ch = text[i]
        if in_quote is not None:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if text.startswith(in_quote, i):
                if len(in_quote) == 3:
                    out.append(text[i + 1 : i + 3])
                    i += 3
                    in_quote = None
                    continue
                in_quote = None
            i += 1
            continue

        if text.startswith('"""', i) or text.startswith("'''", i):
            in_quote = text[i : i + 3]
            out.append(in_quote)
            i += 3
            continue
        if ch in ('"', "'"):
            in_quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "#":
            while i < n and text[i] != "\n":
                i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _fold_gdscript_strings_simple(text: str) -> str:
    cleaned = "".join(
        ch for ch in unicodedata.normalize("NFKC", text) if unicodedata.category(ch) != "Cf"
    )
    cleaned = re.sub(r"((?:^|[^\\])(?:\\\\)*)\\\r?\n\s*", r"\1", cleaned)
    no_comments = _strip_gdscript_comments_simple(cleaned)
    folded = no_comments
    for _ in range(4):
        nxt = _QUOTE_CONCAT_RE.sub("", folded)
        if nxt == folded:
            break
        folded = nxt

    aliases: dict[str, str] = {}
    member_aliases: dict[str, str] = {}
    for raw_line in folded.splitlines():
        line = raw_line.strip()
        m = _PLAYTEST_ALIAS_RE.match(line)
        if not m:
            continue
        var_name, rhs = m.group(1), m.group(2).strip()
        if rhs in {"ResourceSaver", "EditorInterface"}:
            aliases[var_name] = rhs
        elif rhs in aliases:
            aliases[var_name] = aliases[rhs]
        else:
            mem_m = re.fullmatch(
                r"([A-Za-z_][A-Za-z0-9_]*)\s*\.\s*([A-Za-z_][A-Za-z0-9_]*)", rhs
            )
            if mem_m:
                base = aliases.get(mem_m.group(1), mem_m.group(1))
                if base in {"ResourceSaver", "EditorInterface"}:
                    member_aliases[var_name] = f"{base}.{mem_m.group(2)}"

    for alias_name, canon in aliases.items():
        folded = re.sub(rf"\b{re.escape(alias_name)}\s*\.", f"{canon}.", folded)
        folded = re.sub(
            rf"\bCallable\s*\(\s*{re.escape(alias_name)}\b",
            f"Callable({canon}",
            folded,
        )
    for fn_alias, canon_mem in member_aliases.items():
        folded = re.sub(
            rf"\b{re.escape(fn_alias)}\s*\.\s*(?:call|callv|call_deferred)\s*\(",
            f"{canon_mem}(",
            folded,
        )
    return folded


def _default_approval_verifier(token: str | None, _request: ToolCallRequest) -> bool:
    return isinstance(token, str) and len(token.strip()) >= 4


class RiskGate:
    """Layer 2A 权限分级与不可绕过安全护栏。"""

    def __init__(
        self,
        destructive_asset_threshold: int = DESTRUCTIVE_ASSET_COUNT_THRESHOLD,
        approval_verifier: Callable[[str | None, ToolCallRequest], bool] | None = None,
    ) -> None:
        self.destructive_asset_threshold = destructive_asset_threshold
        self.approval_verifier = approval_verifier or _default_approval_verifier

    def classify(self, request: ToolCallRequest) -> RiskTier:
        """按严格优先级划分请求风险等级。"""
        self._validate_no_nul_bytes_in_paths(request)
        tool = _normalize_tool_name(request.tool_name)
        args = request.arguments

        if self._is_destructive_ask(tool, args, request.batch_count):
            return RiskTier.DESTRUCTIVE_ASK
        if tool in EXTERNAL_WRITE_TOOLS:
            return RiskTier.EXTERNAL_WRITE
        if tool in READ_TOOLS or tool.startswith(READ_PREFIXES):
            return RiskTier.READ
        return RiskTier.DRAFT

    def evaluate(
        self,
        request: ToolCallRequest,
        runtime_state: EngineRuntimeState | None = None,
    ) -> RiskTier:
        """分类并执行 res:// 源码写锁、Playtest 禁存盘与 DESTRUCTIVE_ASK 审批门禁。"""
        self._validate_no_nul_bytes_in_paths(request)
        tier = self.classify(request)
        self._enforce_source_lock(request)
        self._enforce_playtest_persistence_block(request, runtime_state)
        if tier == RiskTier.DESTRUCTIVE_ASK:
            token = request.approval_token
            if token is None:
                raw_arg_token = request.arguments.get("approval_token")
                token = raw_arg_token if isinstance(raw_arg_token, str) else None
            if not self.approval_verifier(token, request):
                raise DestructiveApprovalRequiredError(
                    f"Tool '{request.tool_name}' is classified as DESTRUCTIVE_ASK and requires a valid approval_token.",
                    code="DESTRUCTIVE_APPROVAL_REQUIRED",
                    details={
                        "tool_name": request.tool_name,
                        "risk_tier": RiskTier.DESTRUCTIVE_ASK.value,
                    },
                )
        self._validate_no_hidden_format_chars_in_paths(request)
        return tier

    @staticmethod
    def _clean_path_for_match(raw_path: str) -> str:
        cleaned = "".join(
            ch for ch in raw_path if unicodedata.category(ch) not in {"Cf", "Cc"}
        )
        cleaned = cleaned.replace("\\", "/")
        while True:
            prev = cleaned
            cleaned = cleaned.strip().rstrip("/")
            while cleaned.endswith("/."):
                cleaned = cleaned[:-2].rstrip("/")
            if cleaned and cleaned != ".":
                if cleaned.startswith("res://"):
                    rest = posixpath.normpath(cleaned[6:])
                    cleaned = f"res://{'' if rest == '.' else rest}"
                else:
                    normed = posixpath.normpath(cleaned)
                    if normed != ".":
                        cleaned = normed
            segments = cleaned.split("/")
            stripped_segments = [
                seg if seg in {"", ".", ".."} else seg.rstrip(". ")
                for seg in segments
            ]
            cleaned = "/".join(stripped_segments)
            if cleaned == prev:
                break
        return cleaned.lower()

    def _validate_no_hidden_format_chars_in_paths(self, request: ToolCallRequest) -> None:
        tool = _normalize_tool_name(request.tool_name)
        if tool in READ_TOOLS or tool.startswith(READ_PREFIXES):
            return
        for raw_path in self._extract_candidate_paths(request.arguments):
            if any(unicodedata.category(ch) in {"Cf", "Cc"} for ch in raw_path):
                raise RiskGateError(
                    f"Path '{raw_path!r}' contains forbidden invisible format/control characters.",
                    code="INVALID_PATH_CONTROL_CHAR",
                    details={
                        "path": raw_path,
                        "tool_name": request.tool_name,
                        "reason": "format_or_control_char_in_path",
                    },
                )

    def _is_destructive_ask(
        self, tool: str, args: dict[str, Any], batch_count: int
    ) -> bool:
        tool = _normalize_tool_name(tool)

        def _iter_param_dicts(root: dict[str, Any]) -> list[dict[str, Any]]:
            dicts: list[dict[str, Any]] = []
            stack: list[Any] = [root]
            seen: set[int] = set()
            while stack:
                cur = stack.pop()
                if isinstance(cur, dict):
                    obj_id = id(cur)
                    if obj_id in seen:
                        continue
                    seen.add(obj_id)
                    dicts.append(cur)
                    for v in cur.values():
                        if isinstance(v, (dict, list, tuple)):
                            stack.append(v)
                elif isinstance(cur, (list, tuple)):
                    for item in cur:
                        if isinstance(item, (dict, list, tuple)):
                            stack.append(item)
            return dicts

        arg_dicts = _iter_param_dicts(args)

        if tool in DESTRUCTIVE_ASSET_TOOLS:
            combined_paths: set[str] = set()
            non_path_dict_items = 0
            max_count_arg = 0
            all_project_flag = False
            for d in arg_dicts:
                for count_key in ("asset_count", "count", "resource_count", "node_count"):
                    raw_ac = d.get(count_key, 0)
                    if isinstance(raw_ac, int) and not isinstance(raw_ac, bool):
                        max_count_arg = max(max_count_arg, raw_ac)
                if d.get("all_project") is True:
                    all_project_flag = True
                for k, raw_list in d.items():
                    if str(k).lower() not in DESTRUCTIVE_BATCH_PATH_KEYS:
                        continue
                    if isinstance(raw_list, (list, tuple)):
                        for item in raw_list:
                            if isinstance(item, str):
                                norm = item.strip().replace("\\", "/")
                                if norm:
                                    combined_paths.add(norm)
                            elif isinstance(item, dict):
                                sub_paths = self._extract_candidate_paths(item)
                                if sub_paths:
                                    for sp in sub_paths:
                                        norm = sp.strip().replace("\\", "/")
                                        if norm:
                                            combined_paths.add(norm)
                                else:
                                    non_path_dict_items += 1
            count = max(
                batch_count,
                len(combined_paths) + non_path_dict_items,
                max_count_arg,
            )
            if count > self.destructive_asset_threshold or all_project_flag:
                return True

        if tool in DESTRUCTIVE_CONFIG_TOOLS:
            return True

        if tool not in READ_TOOLS and not tool.startswith(READ_PREFIXES):
            for p in self._extract_candidate_paths(args):
                lower_p = self._clean_path_for_match(p)
                base_name = lower_p.rsplit("/", 1)[-1]
                if base_name in DESTRUCTIVE_CONFIG_FILES:
                    return True
                if any(lower_p.endswith(ext) for ext in DESTRUCTIVE_CONFIG_EXTENSIONS):
                    return True
                segments = [s for s in lower_p.replace("res://", "").split("/") if s]
                if any(seg in DESTRUCTIVE_INTERNAL_DIRS for seg in segments):
                    return True

        if tool in DESTRUCTIVE_ENGINE_TOOLS or any(
            d.get("destructive") is True for d in arg_dicts
        ):
            return True

        return False

    @staticmethod
    def _extract_candidate_paths(args: dict[str, Any]) -> list[str]:
        collected: list[str] = []
        path_keys = frozenset(PATH_ARGUMENT_KEYS)

        def _collect_path_value(val: Any) -> None:
            if isinstance(val, str) and val.strip():
                collected.append(val)
            elif isinstance(val, (list, tuple)):
                for item in val:
                    _collect_path_value(item)
            elif isinstance(val, dict):
                _walk(val)

        def _walk(obj: Any) -> None:
            if isinstance(obj, dict):
                for k, v in obj.items():
                    if str(k).lower() in path_keys:
                        _collect_path_value(v)
                    else:
                        _walk(v)
            elif isinstance(obj, (list, tuple)):
                for item in obj:
                    _walk(item)

        _walk(args)
        return collected

    def _validate_no_nul_bytes_in_paths(self, request: ToolCallRequest) -> None:
        tool = _normalize_tool_name(request.tool_name)
        for raw_path in self._extract_candidate_paths(request.arguments):
            if "\x00" not in raw_path:
                continue
            segments = [
                seg.strip().lower() for seg in raw_path.split("\x00") if seg.strip()
            ]
            is_source_masked = tool in SOURCE_WRITE_TOOLS or any(
                seg.endswith(tuple(SOURCE_CODE_EXTENSIONS)) for seg in segments
            )
            if is_source_masked:
                raise SourceLockError(
                    f"Path '{raw_path!r}' contains forbidden NUL byte and violates res:// write lock.",
                    code="SOURCE_OUTSIDE_LOCK",
                    details={
                        "path": raw_path,
                        "reason": "nul_byte_in_path",
                        "required_root": "res://",
                    },
                )
            raise RiskGateError(
                f"Path '{raw_path!r}' contains forbidden NUL byte.",
                code="INVALID_PATH_NUL_BYTE",
                details={
                    "path": raw_path,
                    "tool_name": request.tool_name,
                    "reason": "nul_byte_in_path",
                },
            )

    def _enforce_source_lock(self, request: ToolCallRequest) -> None:
        tool = _normalize_tool_name(request.tool_name)
        if tool in READ_TOOLS or tool.startswith(READ_PREFIXES):
            return

        candidate_paths = self._extract_candidate_paths(request.arguments)
        has_source_ext = any(
            self._clean_path_for_match(p).endswith(tuple(SOURCE_CODE_EXTENSIONS))
            for p in candidate_paths
        )
        is_source_tool = tool in SOURCE_WRITE_TOOLS

        if not (is_source_tool or has_source_ext):
            return

        # 如果是通用 write_file 且写向破坏性配置文件（已在 classify 走 DESTRUCTIVE_ASK），不误报为源码锁死
        if is_source_tool and tool == "write_file" and not has_source_ext and candidate_paths:
            if all(
                self._clean_path_for_match(p).rsplit("/", 1)[-1] in DESTRUCTIVE_CONFIG_FILES
                or any(self._clean_path_for_match(p).endswith(ext) for ext in DESTRUCTIVE_CONFIG_EXTENSIONS)
                for p in candidate_paths
            ):
                return

        if not candidate_paths:
            raise SourceLockError(
                f"Source write tool '{request.tool_name}' requires an explicit path under res:// (outside {PROTECTED_HARNESS_ADDON_PREFIX}).",
                code="SOURCE_OUTSIDE_LOCK",
                details={"tool_name": request.tool_name, "required_root": "res://"},
            )

        for raw_path in candidate_paths:
            if not self._is_valid_godot_res_write_path(raw_path):
                raise SourceLockError(
                    f"Source edit path '{raw_path}' violates Godot res:// write lock or protected plugin boundary.",
                    code="SOURCE_OUTSIDE_LOCK",
                    details={
                        "path": raw_path,
                        "required_root": "res://",
                        "protected_prefix": PROTECTED_HARNESS_ADDON_PREFIX,
                    },
                )

    @staticmethod
    def _is_valid_godot_res_write_path(raw_path: str) -> bool:
        if any(unicodedata.category(ch) in {"Cf", "Cc"} for ch in raw_path):
            return False
        unix_path = raw_path.strip().replace("\\", "/")
        if not unix_path or "\x00" in unix_path:
            return False
        if not unix_path.startswith("res://"):
            return False
        rel = unix_path[len("res://") :]
        if not rel or rel.startswith("/") or ":" in rel:
            return False
        if unix_path.endswith(("/", "/.", "/..")):
            return False

        raw_parts = [p for p in rel.split("/") if p]
        if not raw_parts or ".." in raw_parts or raw_parts[-1] == ".":
            return False

        norm_rel = posixpath.normpath(rel)
        if norm_rel in {"", "."} or norm_rel.startswith(".."):
            return False
        parts = [p for p in norm_rel.split("/") if p and p != "."]
        if not parts:
            return False

        lower_norm = f"res://{norm_rel}".lower()
        protected = PROTECTED_HARNESS_ADDON_PREFIX.rstrip("/").lower()
        if lower_norm == protected or lower_norm.startswith(protected + "/"):
            return False

        if any(p.startswith((".", "?")) for p in parts):
            return False

        return True

    @staticmethod
    def _is_transactional_tool(request: ToolCallRequest) -> bool:
        tool = _normalize_tool_name(request.tool_name)
        if tool in READ_TOOLS or tool.startswith(READ_PREFIXES):
            return False
        if request.arguments.get("use_transaction") is False:
            return False
        return tool in TRANSACTIONAL_WRITE_TOOLS

    @classmethod
    def _enforce_playtest_persistence_block(
        cls,
        request: ToolCallRequest,
        runtime_state: EngineRuntimeState | None,
    ) -> None:
        if runtime_state is None or not runtime_state.is_playtest_active:
            return

        tool = _normalize_tool_name(request.tool_name)
        if tool in PLAYTEST_PERSISTENCE_TOOLS:
            raise PlaytestPersistenceBlockedError(
                f"Persistence tool '{request.tool_name}' is strictly forbidden while Godot Playtest is active.",
                code="PLAYTEST_PERSISTENCE_BLOCKED",
                details={"is_playtest_active": True, "tool_name": request.tool_name},
            )

        args = request.arguments
        if tool in {
            "execute_gdscript",
            "write_gdscript",
            "edit_gdscript",
            "write_source_file",
            "validate_gdscript_syntax",
        } or any(k in args for k in ("gdscript", "gd_code")):
            for key in _PLAYTEST_CODE_KEYS:
                raw_code = args.get(key)
                if isinstance(raw_code, str) and raw_code.strip():
                    folded = _fold_gdscript_strings_simple(raw_code)
                    if _PLAYTEST_SAVE_CALL_RE.search(folded):
                        raise PlaytestPersistenceBlockedError(
                            f"GDScript persistence call in '{request.tool_name}' is strictly forbidden while Godot Playtest is active.",
                            code="PLAYTEST_PERSISTENCE_BLOCKED",
                            details={
                                "is_playtest_active": True,
                                "tool_name": request.tool_name,
                                "field": key,
                            },
                        )

        save_policy = args.get("save_policy")
        requests_save = (
            args.get("save_after_write") is True
            or args.get("save") is True
            or (save_policy is not None and save_policy != "none")
        )
        if not requests_save:
            return

        can_skip_via_tx = (
            cls._is_transactional_tool(request)
            and args.get("playtest_save_behavior") == "skip"
        )
        if not can_skip_via_tx:
            raise PlaytestPersistenceBlockedError(
                f"Persistence operation '{request.tool_name}' is strictly forbidden while Godot Playtest is active.",
                code="PLAYTEST_PERSISTENCE_BLOCKED",
                details={"is_playtest_active": True, "tool_name": request.tool_name},
            )
