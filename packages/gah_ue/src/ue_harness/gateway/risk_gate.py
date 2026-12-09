"""Layer 2A — 风险权限分级、/Source/ 源码写锁、DESTRUCTIVE_ASK 门禁与 PIE 持久化禁令。"""

from __future__ import annotations

from collections.abc import Mapping
import posixpath
from typing import Any, Callable
import unicodedata

from ue_harness.config import (
    DESTRUCTIVE_ASSET_COUNT_THRESHOLD,
    DESTRUCTIVE_CONFIG_EXTENSIONS,
    SOURCE_CODE_EXTENSIONS,
)
from ue_harness.models import (
    DestructiveApprovalRequiredError,
    EngineRuntimeState,
    PiePersistenceBlockedError,
    RiskGateError,
    RiskTier,
    SourceLockError,
    ToolCallRequest,
)

READ_TOOLS: frozenset[str] = frozenset(
    {
        "get_state",
        "connect",
        "read_property",
        "remote_get_property",
        "query_source_control",
        "serialize_blueprint",
        "list_toolsets",
        "describe_toolsets",
        "describe_tools",
        "run_data_validation",
        "run_automation_tests",
        "capture_screenshot",
        "git_diff",
        "log_tail",
        "eval_python_expr",
        "probe_endpoint",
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
)

EXTERNAL_WRITE_TOOLS: frozenset[str] = frozenset(
    {
        "save_assets",
        "save_current_level",
        "save_package",
        "save_dirty_packages",
        "save_all",
        "save_dirty_assets",
        "checkout_or_add",
        "p4_submit",
        "git_commit",
        "ubt_build",
        "clean_ubt_rebuild",
        "compile_live_coding",
        "generate_project_files",
        "write_external_file",
    }
)

DESTRUCTIVE_ASSET_TOOLS: frozenset[str] = frozenset(
    {"delete_assets", "delete_uassets", "fix_up_redirectors"}
)

DESTRUCTIVE_CONFIG_TOOLS: frozenset[str] = frozenset(
    {"edit_ini", "edit_uproject", "modify_config"}
)

DESTRUCTIVE_ENGINE_TOOLS: frozenset[str] = frozenset(
    {
        "reshape_terrain_destructive",
        "modify_replication_architecture",
        "change_net_authority",
    }
)

SOURCE_WRITE_TOOLS: frozenset[str] = frozenset(
    {
        "edit_source_file",
        "write_source_file",
        "create_cpp_class",
        "delete_source_file",
        "modify_source_file",
        "write_file",
    }
)

PIE_PERSISTENCE_TOOLS: frozenset[str] = frozenset(
    {
        "save_assets",
        "save_current_level",
        "save_level",
        "save_package",
        "save_dirty_packages",
        "save_all",
        "save_dirty_assets",
    }
)

TRANSACTIONAL_WRITE_TOOLS: frozenset[str] = frozenset(
    {
        "set_property",
        "write_property",
        "modify_and_write",
        "transactional_write",
        "set_actor_property",
        "set_material_parameter",
        "set_light_intensity",
    }
)

ALLOWED_TX_ACTION_OVERRIDES: frozenset[str] = TRANSACTIONAL_WRITE_TOOLS | frozenset(
    {
        "set_actor_location",
        "set_actor_rotation",
        "set_actor_scale",
    }
)

LEGACY_BATCH_ACTION_COMPAT_TOOLS: frozenset[str] = frozenset(
    {
        "set_actor_property",
        "set_property",
        "write_property",
        "modify_and_write",
        "transactional_write",
    }
)

PATH_ARGUMENT_KEYS: tuple[str, ...] = (
    "file_path",
    "filepath",
    "filename",
    "file",
    "output_path",
    "script_path",
    "uproject_path",
    "uproject",
    "ini_path",
    "ini_file",
    "config_path",
    "path",
    "target_path",
    "target_file",
    "target",
    "config_file",
    "paths",
    "asset_path",
    "asset_paths",
    "ofpa_paths",
    "files",
    "targets",
    "items",
    "actors",
    "operations",
    "source_path",
    "destination_path",
    "dest",
    "destination",
    "object_path",
    "actor_path",
    "package_path",
    "sequence_path",
    "root_path",
    "object_paths",
    "actor_paths",
    "package_paths",
    "uassets",
    "assets",
)

DESTRUCTIVE_BATCH_PATH_KEYS: frozenset[str] = frozenset(
    {
        "asset_paths",
        "paths",
        "files",
        "targets",
        "items",
        "actors",
        "operations",
        "uassets",
        "assets",
        "package_paths",
        "object_paths",
        "actor_paths",
    }
)


def _normalize_tool_name(tool_name: str) -> str:
    return tool_name.strip().lower() if isinstance(tool_name, str) else ""


def validate_and_resolve_tx_action(
    tool_name: str,
    arguments: Mapping[str, Any],
) -> str:
    """
    校验事务性写工具的 `arguments['action']`（含嵌套 `params['action']`）是否属于合法事务写动作白名单。
    返回规范化后允许下发给 `adapter.execute_serial` 的动作名；非法覆写抛出 ValueError。
    """
    tool_lower = _normalize_tool_name(tool_name)
    raw_params = arguments.get("params")
    params_map = raw_params if isinstance(raw_params, Mapping) else None
    sources: tuple[Mapping[str, Any], ...] = (
        (arguments, params_map) if params_map is not None else (arguments,)
    )
    has_batch_count_arg = "count" in arguments or (
        params_map is not None and "count" in params_map
    )
    has_explicit_prop = any(
        isinstance(src.get(k), str) and bool(src[k].strip())
        for src in sources
        for k in ("property_name", "property")
    )

    def _check_single_action(
        raw_val: Any, *, allow_legacy_batch_compat: bool
    ) -> str | None:
        if raw_val is None:
            return None
        if not isinstance(raw_val, str):
            raise ValueError(
                f"Invalid 'action' override of type {type(raw_val).__name__}; expected a string."
            )
        if any(unicodedata.category(ch) in {"Cf", "Cc"} for ch in raw_val):
            raise ValueError(
                f"Action override {raw_val!r} contains forbidden control or format characters."
            )
        stripped = raw_val.strip().lower()
        if not stripped:
            return None
        if stripped in ALLOWED_TX_ACTION_OVERRIDES:
            return stripped
        if (
            allow_legacy_batch_compat
            and stripped == "batch_spawn_static_meshes"
            and tool_lower in LEGACY_BATCH_ACTION_COMPAT_TOOLS
            and not has_batch_count_arg
            and has_explicit_prop
        ):
            return tool_lower
        raise ValueError(
            f"Action override '{raw_val.strip()}' is not permitted for transactional tool '{tool_name}'; "
            f"allowed actions: {sorted(ALLOWED_TX_ACTION_OVERRIDES)}."
        )

    top_resolved = _check_single_action(
        arguments.get("action"), allow_legacy_batch_compat=True
    )
    nested_resolved = (
        _check_single_action(
            params_map.get("action"), allow_legacy_batch_compat=False
        )
        if params_map is not None
        else None
    )
    if (
        top_resolved is not None
        and nested_resolved is not None
        and top_resolved != nested_resolved
    ):
        raise ValueError(
            f"Conflicting 'action' values between top-level arguments ({top_resolved!r}) "
            f"and nested 'params' ({nested_resolved!r})."
        )
    return top_resolved or nested_resolved or tool_lower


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
        self._validate_transactional_action_override(request)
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
        """分类并执行 /Source/ 写锁、PIE 落盘禁令与 DESTRUCTIVE_ASK 审批门禁。"""
        self._validate_no_nul_bytes_in_paths(request)
        self._validate_transactional_action_override(request)
        tier = self.classify(request)
        self._enforce_source_lock(request)
        self._enforce_pie_persistence_block(request, runtime_state)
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
            max_asset_count = 0
            all_project_flag = False
            for d in arg_dicts:
                raw_ac = d.get("asset_count", 0)
                if isinstance(raw_ac, int) and not isinstance(raw_ac, bool):
                    max_asset_count = max(max_asset_count, raw_ac)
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
                max_asset_count,
            )
            if count > self.destructive_asset_threshold:
                return True
            if tool == "fix_up_redirectors" and all_project_flag:
                return True

        if tool in DESTRUCTIVE_CONFIG_TOOLS:
            return True

        if tool not in READ_TOOLS and not tool.startswith(READ_PREFIXES):
            for p in self._extract_candidate_paths(args):
                lower_p = self._clean_path_for_match(p)
                if any(lower_p.endswith(ext) for ext in DESTRUCTIVE_CONFIG_EXTENSIONS):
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
                    f"Path '{raw_path!r}' contains forbidden NUL byte and violates /Source/ write lock.",
                    code="SOURCE_OUTSIDE_LOCK",
                    details={
                        "path": raw_path,
                        "reason": "nul_byte_in_path",
                        "required_root": "/Source/",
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

        # 如果是通用 write_file 且写向 .ini/.uproject（已归类 DESTRUCTIVE_ASK），不误当成源码锁死
        if is_source_tool and tool == "write_file" and not has_source_ext:
            if all(
                self._clean_path_for_match(p).endswith(tuple(DESTRUCTIVE_CONFIG_EXTENSIONS))
                for p in candidate_paths
            ) and candidate_paths:
                return

        if not candidate_paths:
            raise SourceLockError(
                f"Source write tool '{request.tool_name}' requires an explicit path under /Source/.",
                code="SOURCE_OUTSIDE_LOCK",
                details={"tool_name": request.tool_name, "required_root": "/Source/"},
            )

        for raw_path in candidate_paths:
            if not self._is_valid_project_source_path(raw_path):
                raise SourceLockError(
                    f"Source edit path '{raw_path}' violates /Source/ write lock.",
                    code="SOURCE_OUTSIDE_LOCK",
                    details={"path": raw_path, "required_root": "/Source/"},
                )

    @staticmethod
    def _is_valid_project_source_path(raw_path: str) -> bool:
        if any(unicodedata.category(ch) in {"Cf", "Cc"} for ch in raw_path):
            return False
        unix_path = raw_path.strip().replace("\\", "/")
        if not unix_path or "\x00" in unix_path:
            return False
        if unix_path.endswith(("/", "/.", "/..")):
            return False
        if unix_path.startswith("//") or ":" in unix_path:
            return False

        raw_parts = [p for p in unix_path.split("/") if p]
        if not raw_parts or ".." in raw_parts or raw_parts[-1] == ".":
            return False

        normalized = posixpath.normpath(unix_path)
        parts = [p for p in normalized.split("/") if p and p != "."]
        if len(parts) < 2:
            return False

        dir_parts = parts[:-1]
        if "Source" not in dir_parts:
            return False

        source_idx = dir_parts.index("Source")
        forbidden_prefixes = {
            "engine",
            "content",
            "config",
            "saved",
            "intermediate",
            "binaries",
            "build",
            "deriveddatacache",
            "script",
            "resources",
        }
        # Whitelist only project-root Source/... (/Source/...) or Plugins/<plugin>/Source/... (/Plugins/<plugin>/Source/...)
        is_root_source = source_idx == 0
        is_plugin_source = (
            source_idx == 2
            and dir_parts[0].lower().rstrip(". ") == "plugins"
            and dir_parts[1].lower().rstrip(". ") not in forbidden_prefixes
        )
        if not (is_root_source or is_plugin_source):
            return False

        if any(p.lower().rstrip(". ") in forbidden_prefixes for p in dir_parts[:source_idx]):
            return False
        if any(p.startswith((".", "?")) for p in dir_parts):
            return False
        if parts[-1].startswith((".", "?")) or parts[-1] in {".", ".."}:
            return False

        return True

    @classmethod
    def _is_action_override_guarded_tool(cls, request: ToolCallRequest) -> bool:
        tool = _normalize_tool_name(request.tool_name)
        if tool in READ_TOOLS or tool.startswith(READ_PREFIXES):
            return False
        return tool in ALLOWED_TX_ACTION_OVERRIDES or cls._is_transactional_tool(request)

    def _validate_transactional_action_override(self, request: ToolCallRequest) -> None:
        if not self._is_action_override_guarded_tool(request):
            return
        try:
            validate_and_resolve_tx_action(request.tool_name, request.arguments)
        except ValueError as exc:
            raise RiskGateError(
                str(exc),
                code="UNSAFE_ACTION_OVERRIDE",
                details={
                    "tool_name": request.tool_name,
                    "action": request.arguments.get("action"),
                },
            ) from exc

    @staticmethod
    def _is_transactional_tool(request: ToolCallRequest) -> bool:
        tool = _normalize_tool_name(request.tool_name)
        if tool in READ_TOOLS or tool.startswith(READ_PREFIXES):
            return False
        args = request.arguments
        if args.get("use_transaction") is False:
            return False
        raw_params = args.get("params")
        param_sources = (args, raw_params) if isinstance(raw_params, dict) else (args,)
        has_target = any(
            (isinstance(src.get("object_path"), str) and bool(src["object_path"].strip()))
            or (isinstance(src.get("actor_path"), str) and bool(src["actor_path"].strip()))
            for src in param_sources
        )
        if tool in {
            "set_actor_location",
            "set_actor_rotation",
            "set_actor_scale",
            "set_light_intensity",
        }:
            return has_target
        if tool in TRANSACTIONAL_WRITE_TOOLS:
            return True
        has_prop = any(
            (isinstance(src.get("property_name"), str) and bool(src["property_name"].strip()))
            or (isinstance(src.get("property"), str) and bool(src["property"].strip()))
            for src in param_sources
        )
        return has_target and has_prop

    @classmethod
    def _enforce_pie_persistence_block(
        cls,
        request: ToolCallRequest,
        runtime_state: EngineRuntimeState | None,
    ) -> None:
        if runtime_state is None or not runtime_state.is_pie_active:
            return

        tool = _normalize_tool_name(request.tool_name)
        if tool in PIE_PERSISTENCE_TOOLS:
            raise PiePersistenceBlockedError(
                f"Persistence tool '{request.tool_name}' is strictly forbidden while PIE is active.",
                code="PIE_PERSISTENCE_BLOCKED",
                details={"is_pie_active": True, "tool_name": request.tool_name},
            )

        args = request.arguments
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
            and args.get("pie_save_behavior") == "skip"
        )
        if not can_skip_via_tx:
            raise PiePersistenceBlockedError(
                f"Persistence operation '{request.tool_name}' is strictly forbidden while PIE is active.",
                code="PIE_PERSISTENCE_BLOCKED",
                details={"is_pie_active": True, "tool_name": request.tool_name},
            )
