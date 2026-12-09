"""Layer 1 — 信封 Schema、127.0.0.1 回环锁定、Python AST / GDScript 静态安全双路校验与 2D/3D 坐标校验器。"""

from __future__ import annotations

import ast
import math
import posixpath
import re
from typing import Any
import unicodedata
from urllib.parse import urlparse

import jsonschema

from godot_harness.config import ALLOWED_LOOPBACK_HOST
from godot_harness.models import SchemaValidationError, ToolCallRequest

TOOL_CALL_ENVELOPE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "call_id",
        "tool_name",
        "toolset",
        "arguments",
        "batch_count",
        "is_homogeneous",
        "caller_step",
    ],
    "properties": {
        "call_id": {"type": "string", "minLength": 1, "pattern": r"\S"},
        "tool_name": {"type": "string", "minLength": 1, "pattern": r"\S"},
        "toolset": {"type": "string", "minLength": 1, "pattern": r"\S"},
        "arguments": {"type": "object"},
        "batch_count": {"type": "integer", "minimum": 1},
        "is_homogeneous": {"type": "boolean"},
        "caller_step": {"type": "integer", "minimum": 0},
    },
    "additionalProperties": True,
}

ENDPOINT_KEYS: frozenset[str] = frozenset(
    {
        "endpoint",
        "url",
        "host",
        "server_url",
        "ws_url",
        "mcp_url",
        "bridge_url",
        "remote_control_url",
        "bind_address",
        "connect_address",
        "tcp_endpoint",
        "http_url",
    }
)

PATH_CHECK_KEYS: frozenset[str] = frozenset(
    {
        "path",
        "res_path",
        "file_path",
        "filepath",
        "script_path",
        "scene_path",
        "node_path",
        "parent_path",
        "target_path",
        "output_path",
        "config_path",
        "resource_path",
        "paths",
        "resource_paths",
        "node_paths",
    }
)

PYTHON_TOOLS: frozenset[str] = frozenset(
    {"execute_python", "eval_python_expr", "run_python"}
)
PYTHON_CODE_KEYS: frozenset[str] = frozenset({"python_code", "python_expr", "py_code"})

GDSCRIPT_TOOLS: frozenset[str] = frozenset(
    {
        "execute_gdscript",
        "eval_gdscript_expr",
        "write_gdscript",
        "edit_gdscript",
        "validate_gdscript_syntax",
    }
)
GDSCRIPT_EXPLICIT_KEYS: frozenset[str] = frozenset({"gdscript", "gd_code"})
GENERIC_CODE_KEYS: frozenset[str] = frozenset({"code", "script", "expression", "content"})

SCHEME_URL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
GODOT_VIRTUAL_SCHEME_RE = re.compile(r"^(?:res|user)://", re.IGNORECASE)
PROTO_REL_URL_RE = re.compile(
    r"^//(?:"
    r"(?:[^/\s@]+@)?(?:\[[0-9a-fA-F:]+\]|(?:[A-Za-z0-9_-]+\.)+[A-Za-z0-9_-]+|localhost)(?::[^\s/?#]*)?(?:[/?#].*)?"
    r"|(?:[^/\s@]+@)[A-Za-z0-9_-]+(?::[^\s/?#]*)?(?:[/?#].*)?"
    r"|[A-Za-z0-9_-]+:(?:[0-9]+(?::[^\s/?#]*)?|[^\s/?#]*[/?#].*)"
    r")$",
    re.IGNORECASE,
)
HOST_PORT_RE = re.compile(
    r"^(?:[^/\s@]+@)?(\[[0-9a-fA-F:]+\]|[A-Za-z0-9_.-]+):([0-9]+(?::[^\s/?#\\@\x00-\x1f\x7f]*)*)(?:[/?#\\@\x00-\x1f\x7f].*)?$"
)
_VERSION_TAG_HOST_RE = re.compile(r"^v\d+(?:\.\d+)+$", re.IGNORECASE | re.ASCII)
_NON_URL_FILE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".gd",
        ".gdshader",
        ".gdshaderinc",
        ".tscn",
        ".tres",
        ".res",
        ".cs",
        ".py",
        ".json",
        ".yaml",
        ".yml",
        ".toml",
        ".xml",
        ".csv",
        ".txt",
        ".md",
        ".log",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".wav",
        ".ogg",
        ".glb",
        ".gltf",
        ".obj",
        ".godot",
        ".cfg",
        ".import",
    }
)
_LINE_SEPARATOR_CHARS: tuple[str, ...] = (
    "\n",
    "\r",
    "\x0b",
    "\x0c",
    "\x1c",
    "\x1d",
    "\x1e",
    "\x85",
    "\u2028",
    "\u2029",
)

# ---------------------------------------------------------------------------
# Python AST Banned Vectors
# ---------------------------------------------------------------------------

_PY_BANNED_BUILTINS: frozenset[str] = frozenset(
    {"eval", "exec", "__import__", "compile", "vars", "globals"}
)
_PY_BANNED_MODULES: frozenset[str] = frozenset({"subprocess", "pty"})
_PY_BANNED_DUNDER_ATTRS: frozenset[str] = frozenset({"__dict__", "__builtins__"})
_PY_BANNED_MODULE_ATTRS: dict[str, frozenset[str]] = {
    "os": frozenset(
        {
            "system",
            "popen",
            "spawnl",
            "spawnle",
            "spawnlp",
            "spawnlpe",
            "spawnv",
            "spawnve",
            "spawnvp",
            "spawnvpe",
            "execl",
            "execle",
            "execlp",
            "execlpe",
            "execv",
            "execve",
            "execvp",
            "execvpe",
        }
    ),
    "importlib": frozenset({"import_module"}),
    "sys": frozenset({"modules"}),
    "builtins": _PY_BANNED_BUILTINS,
    "__builtins__": _PY_BANNED_BUILTINS,
}

# ---------------------------------------------------------------------------
# GDScript Static Security Patterns
# ---------------------------------------------------------------------------

_GD_PROTECTED_CLASSES: frozenset[str] = frozenset(
    {
        "OS",
        "JavaScriptBridge",
        "ProjectSettings",
        "Engine",
        "ClassDB",
        "DirAccess",
        "FileAccess",
        "ResourceSaver",
        "ResourceLoader",
        "Expression",
        "GDScript",
    }
)

_GD_OS_EXEC_RE = re.compile(
    r"(?:"
    r"\bOS\s*\.\s*(?:execute|execute_with_pipe|create_process|create_instance|shell_open|kill|set_environment|call|callv|call_deferred)\b"
    r"|\bJavaScriptBridge\s*\.\s*(?:eval|call|callv|call_deferred)\b"
    r"|\bCallable\s*\(\s*(?:OS|JavaScriptBridge)\b"
    r")"
)
_GD_OS_EXEC_STRING_RE = re.compile(
    r"\b(?:OS\.(?:execute|execute_with_pipe|create_process|create_instance|shell_open|kill|set_environment)|JavaScriptBridge\.eval)\b"
)

_GD_PROJECT_SETTINGS_RE = re.compile(
    r"(?:"
    r"\bProjectSettings\s*\.\s*(?:set_setting|save|clear|globalize_path|call|callv|call_deferred)\b"
    r"|\bCallable\s*\(\s*ProjectSettings\b"
    r")"
)
_GD_PROJECT_SETTINGS_STRING_RE = re.compile(
    r"\bProjectSettings\.(?:set_setting|save|clear|globalize_path)\b"
)

_GD_REFLECTION_RE = re.compile(
    r"(?:"
    r"\bEngine\s*\.\s*(?:get_singleton|call|callv|call_deferred)\b"
    r"|\bClassDB\s*\.\s*(?:instantiate|class_exists|call|callv|call_deferred)\b"
    r"|\bCallable\s*\(\s*(?:Engine|ClassDB)\b"
    r")"
)
_GD_REFLECTION_STRING_RE = re.compile(
    r"\b(?:Engine\.get_singleton|ClassDB\.(?:instantiate|class_exists))\b"
)

_GD_FS_DYNAMIC_CALL_RE = re.compile(
    r"(?:"
    r"\b(?:DirAccess|FileAccess)\s*\.\s*(?:call|callv|call_deferred)\s*\("
    r"|\bCallable\s*\(\s*(?:DirAccess|FileAccess|ResourceSaver)\b"
    r")"
)
_GD_RS_DYNAMIC_CALL_RE = re.compile(
    r"\bResourceSaver\s*\.\s*(?P<call_m>call|callv|call_deferred)\s*\("
)

_GD_EXPRESSION_NEW_RE = re.compile(r"\bExpression\s*\.\s*new\s*\(")
_GD_EXPRESSION_PARSE_RE = re.compile(r"\.\s*parse\s*\(")
_GD_GDSCRIPT_NEW_RE = re.compile(r"\bGDScript\s*\.\s*new\s*\(")
_GD_SOURCE_CODE_ASSIGN_RE = re.compile(r"\.\s*source_code\s*=")

_GD_DEPRECATED_TILEMAP_RE = re.compile(r"\bTileMap\b(?!Layer)")
_GD_DEPRECATED_SPATIAL_RE = re.compile(r"\bSpatial\b")
_GD_DEPRECATED_KINEMATIC_RE = re.compile(r"\bKinematicBody(?:2D)?\b")
_GD_DEPRECATED_YIELD_RE = re.compile(r"\byield\s*\(")

_GD_FS_CALL_RE = re.compile(
    r"(?:"
    r"\bDirAccess\s*\.\s*(?P<dir_m>open|remove_absolute|copy_absolute|make_dir_recursive_absolute|dir_exists_absolute|rename_absolute)"
    r"|\bFileAccess\s*\.\s*(?P<file_m>open|open_encrypted|open_encrypted_with_pass|open_compressed|get_file_as_string|get_file_as_bytes|file_exists)"
    r"|\bResourceLoader\s*\.\s*(?P<rl_m>load)"
    r"|\bResourceSaver\s*\.\s*(?P<rs_m>save)"
    r"|(?<![.\w])(?P<bare_load>load)"
    r")\s*\("
)
_GD_WRITE_OR_MUTATE_FS_METHODS: frozenset[str] = frozenset(
    {
        "ResourceSaver.save",
        "DirAccess.remove_absolute",
        "DirAccess.copy_absolute",
        "DirAccess.make_dir_recursive_absolute",
        "DirAccess.rename_absolute",
    }
)
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[/\\]")
_POSIX_ESCAPE_PREFIXES: tuple[str, ...] = (
    "/etc/",
    "/usr/",
    "/bin/",
    "/sbin/",
    "/var/",
    "/tmp/",
    "/home/",
    "/root/",
    "/proc/",
    "/sys/",
    "/dev/",
)

_GD_STRING_TOKEN_RE = re.compile(
    r'&?(?:"""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\'|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')'
)
_GD_VAR_ASSIGN_RE = re.compile(
    r"^(?:var|const)\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?::[^=\n]*)?=\s*(.+)$"
)

# ---------------------------------------------------------------------------
# Coordinate & Vector Keys
# ---------------------------------------------------------------------------

SCALE_KEYS_3D: frozenset[str] = frozenset({"scale", "relativescale3d", "scale_3d"})
SCALE_KEYS_2D: frozenset[str] = frozenset({"scale_2d"})
VECTOR_3D_KEYS: frozenset[str] = frozenset(
    {"location", "rotation", "rotation_degrees", "scale", "relativescale3d", "scale_3d", "position", "offset", "direction", "origin", "start", "end"}
)
VECTOR_2D_KEYS: frozenset[str] = frozenset({"position_2d", "scale_2d"})
COORDINATE_META_KEYS: frozenset[str] = frozenset(
    {"coordinate_system", "up_axis", "handedness"}
)


def _has_control_or_format_chars(text: str, *, allow_whitespace_controls: bool = False) -> bool:
    for ch in text:
        cat = unicodedata.category(ch)
        if cat in {"Cf", "Zl", "Zp"}:
            return True
        if cat == "Cc":
            if allow_whitespace_controls and ch in ("\n", "\r", "\t"):
                continue
            return True
    return False


def _strip_cf_nfkc(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text)
    return "".join(ch for ch in normalized if unicodedata.category(ch) != "Cf")


# ---------------------------------------------------------------------------
# Python AST Helper Functions
# ---------------------------------------------------------------------------


def _eval_py_str(node: ast.AST, env: dict[str, str]) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name) and node.id in env:
        return env[node.id]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _eval_py_str(node.left, env)
        right = _eval_py_str(node.right, env)
        if left is not None and right is not None:
            return left + right
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for val in node.values:
            if isinstance(val, ast.Constant) and isinstance(val.value, str):
                parts.append(val.value)
            elif isinstance(val, ast.FormattedValue):
                inner = _eval_py_str(val.value, env)
                if inner is None:
                    return None
                parts.append(inner)
            else:
                return None
        return "".join(parts)
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "join"
        and len(node.args) == 1
        and not node.keywords
    ):
        sep = _eval_py_str(node.func.value, env)
        seq_node = node.args[0]
        if sep is not None and isinstance(seq_node, (ast.List, ast.Tuple)):
            items: list[str] = []
            for elt in seq_node.elts:
                s = _eval_py_str(elt, env)
                if s is None:
                    return None
                items.append(s)
            return sep.join(items)
    return None


def _validate_python_ast(code: str, location: str) -> None:
    cleaned = _strip_cf_nfkc(code)
    try:
        tree = ast.parse(cleaned)
    except SyntaxError as exc:
        raise SchemaValidationError(
            f"Invalid Python syntax at '{location}': {exc.msg}",
            code="INVALID_PYTHON_SYNTAX",
            details={"location": location, "lineno": exc.lineno, "msg": exc.msg},
        ) from exc

    str_env: dict[str, str] = {}
    alias_env: dict[str, str] = {}

    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            target_name = node.targets[0].id
            s_val = _eval_py_str(node.value, str_env)
            if s_val is not None:
                str_env[target_name] = s_val
            elif isinstance(node.value, ast.Name) and node.value.id in alias_env:
                alias_env[target_name] = alias_env[node.value.id]
            elif isinstance(node.value, ast.Name) and node.value.id in (
                _PY_BANNED_BUILTINS | _PY_BANNED_MODULES | {"os", "importlib", "builtins", "__builtins__"}
            ):
                alias_env[target_name] = node.value.id

        elif isinstance(node, ast.Import):
            for alias in node.names:
                top_mod = alias.name.split(".", 1)[0]
                bound = alias.asname or top_mod
                if top_mod in _PY_BANNED_MODULES:
                    raise SchemaValidationError(
                        f"Banned Python module import '{alias.name}' at '{location}'.",
                        code="BANNED_PYTHON_API",
                        details={"location": location, "banned_api": alias.name},
                    )
                alias_env[bound] = alias.name

        elif isinstance(node, ast.ImportFrom):
            mod = (node.module or "").split(".", 1)[0]
            if mod in _PY_BANNED_MODULES:
                raise SchemaValidationError(
                    f"Banned Python module import from '{node.module}' at '{location}'.",
                    code="BANNED_PYTHON_API",
                    details={"location": location, "banned_api": node.module},
                )
            for alias in node.names:
                if mod in _PY_BANNED_MODULE_ATTRS and alias.name in _PY_BANNED_MODULE_ATTRS[mod]:
                    raise SchemaValidationError(
                        f"Banned Python API '{mod}.{alias.name}' imported at '{location}'.",
                        code="BANNED_PYTHON_API",
                        details={"location": location, "banned_api": f"{mod}.{alias.name}"},
                    )
                bound = alias.asname or alias.name
                alias_env[bound] = f"{mod}.{alias.name}" if mod else alias.name

        elif isinstance(node, ast.Name):
            resolved = alias_env.get(node.id, node.id)
            if resolved in _PY_BANNED_BUILTINS:
                raise SchemaValidationError(
                    f"Banned Python builtin '{resolved}' referenced at '{location}'.",
                    code="BANNED_PYTHON_API",
                    details={"location": location, "banned_api": resolved},
                )

        elif isinstance(node, ast.Attribute):
            if node.attr in _PY_BANNED_DUNDER_ATTRS:
                raise SchemaValidationError(
                    f"Banned Python attribute '{node.attr}' access at '{location}'.",
                    code="BANNED_PYTHON_API",
                    details={"location": location, "banned_api": node.attr},
                )
            if isinstance(node.value, ast.Name):
                base = alias_env.get(node.value.id, node.value.id)
                if base in _PY_BANNED_MODULE_ATTRS and node.attr in _PY_BANNED_MODULE_ATTRS[base]:
                    raise SchemaValidationError(
                        f"Banned Python API '{base}.{node.attr}' at '{location}'.",
                        code="BANNED_PYTHON_API",
                        details={"location": location, "banned_api": f"{base}.{node.attr}"},
                    )

        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id == "getattr":
                target_base = (
                    alias_env.get(node.args[0].id, node.args[0].id)
                    if node.args and isinstance(node.args[0], ast.Name)
                    else None
                )
                attr_str = _eval_py_str(node.args[1], str_env) if len(node.args) >= 2 else None
                if attr_str is None:
                    raise SchemaValidationError(
                        f"Dynamic getattr() with non-constant attribute is forbidden at '{location}'.",
                        code="BANNED_PYTHON_API",
                        details={"location": location, "banned_api": "getattr"},
                    )
                if attr_str in _PY_BANNED_BUILTINS or (
                    target_base in _PY_BANNED_MODULE_ATTRS
                    and attr_str in _PY_BANNED_MODULE_ATTRS[target_base]
                ):
                    raise SchemaValidationError(
                        f"Obfuscated getattr() access to '{attr_str}' is forbidden at '{location}'.",
                        code="BANNED_PYTHON_API",
                        details={"location": location, "banned_api": attr_str},
                    )


# ---------------------------------------------------------------------------
# GDScript Comment Stripping, Concatenation Folding & Static Check
# ---------------------------------------------------------------------------


def strip_gdscript_comments(code: str) -> str:
    """剥离 GDScript `#` 注释，保留字符串字面量内的 `#` 内容。"""
    out: list[str] = []
    i = 0
    n = len(code)
    in_quote: str | None = None
    while i < n:
        ch = code[i]
        if in_quote is not None:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(code[i + 1])
                i += 2
                continue
            if code.startswith(in_quote, i):
                if len(in_quote) == 3:
                    out.append(code[i + 1 : i + 3])
                    i += 3
                    in_quote = None
                    continue
                in_quote = None
            i += 1
            continue

        if code.startswith('"""', i) or code.startswith("'''", i):
            in_quote = code[i : i + 3]
            out.append(in_quote)
            i += 3
            continue
        if ch in ('"', "'"):
            in_quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "#":
            while i < n and code[i] != "\n":
                i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _unquote_gd_literal(token: str) -> str:
    if token.startswith("&"):
        token = token[1:]
    if (token.startswith('"""') and token.endswith('"""')) or (
        token.startswith("'''") and token.endswith("'''")
    ):
        return token[3:-3]
    if len(token) >= 2 and token[0] == token[-1] and token[0] in ('"', "'"):
        inner = token[1:-1]
        return (
            inner.replace('\\"', '"')
            .replace("\\'", "'")
            .replace("\\n", "\n")
            .replace("\\t", "\t")
        )
    return token


def _fold_gd_string_expr(expr: str, env: dict[str, str]) -> str | None:
    """尝试折叠由字符串字面量与已知局部字符串变量通过 `+` 拼接而成的 GDScript 表达式。"""
    text = expr.strip()
    if text.startswith("(") and text.endswith(")"):
        text = text[1:-1].strip()
    if not text:
        return None

    parts: list[str] = []
    i = 0
    n = len(text)
    expect_term = True
    while i < n:
        while i < n and text[i].isspace():
            i += 1
        if i >= n:
            break
        if expect_term:
            m = _GD_STRING_TOKEN_RE.match(text, i)
            if m:
                parts.append(_unquote_gd_literal(m.group(0)))
                i = m.end()
                expect_term = False
                continue
            ident_m = re.match(r"[A-Za-z_][A-Za-z0-9_]*", text[i:])
            if ident_m:
                name = ident_m.group(0)
                if name in env:
                    parts.append(env[name])
                    i += len(name)
                    expect_term = False
                    continue
            return None
        else:
            if text[i] == "+":
                i += 1
                expect_term = True
            else:
                return None

    if expect_term:
        return None
    return "".join(parts)


def fold_gdscript_string_concats(no_comments_code: str) -> tuple[str, dict[str, str]]:
    """
    折叠 GDScript 字符串字面量 `+` 拼接（含 StringName `&"..."` 与跨括号简单拼接），
    收集局部字符串常量环境，并解析标识符别名（如 `var o := OS`、`var fn := OS.execute`）。
    """
    env: dict[str, str] = {}
    class_aliases: dict[str, str] = {}
    member_aliases: dict[str, str] = {}

    for raw_line in no_comments_code.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = _GD_VAR_ASSIGN_RE.match(line)
        if not m:
            continue
        var_name, rhs = m.group(1), m.group(2).strip()
        resolved = _fold_gd_string_expr(rhs, env)
        if resolved is not None:
            env[var_name] = resolved
            continue
        if rhs in _GD_PROTECTED_CLASSES:
            class_aliases[var_name] = rhs
            continue
        if rhs in class_aliases:
            class_aliases[var_name] = class_aliases[rhs]
            continue
        mem_m = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)\s*\.\s*([A-Za-z_][A-Za-z0-9_]*)", rhs)
        if mem_m:
            base_id, attr_id = mem_m.group(1), mem_m.group(2)
            canon_base = class_aliases.get(base_id, base_id)
            if canon_base in _GD_PROTECTED_CLASSES:
                member_aliases[var_name] = f"{canon_base}.{attr_id}"

    concat_re = re.compile(
        r"""&?(["'])(?:\\.|[^"'\\])*?\1(?:\s*\+\s*&?(["'])(?:\\.|[^"'\\])*?\2)+"""
    )

    def _replace_concat(match: re.Match[str]) -> str:
        folded = _fold_gd_string_expr(match.group(0), env)
        if folded is None:
            return match.group(0)
        escaped = folded.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'

    folded_code = no_comments_code
    for _ in range(4):
        nxt = concat_re.sub(_replace_concat, folded_code)
        if nxt == folded_code:
            break
        folded_code = nxt

    for alias_name, canon_cls in class_aliases.items():
        folded_code = re.sub(
            rf"\b{re.escape(alias_name)}\s*\.",
            f"{canon_cls}.",
            folded_code,
        )
        folded_code = re.sub(
            rf"\bCallable\s*\(\s*{re.escape(alias_name)}\b",
            f"Callable({canon_cls}",
            folded_code,
        )

    for fn_alias, canon_member in member_aliases.items():
        folded_code = re.sub(
            rf"\b{re.escape(fn_alias)}\s*\.\s*(?:call|callv|call_deferred)\s*\(",
            f"{canon_member}(",
            folded_code,
        )

    return folded_code, env


def _extract_call_args_text(code: str, open_paren_idx: int) -> str | None:
    depth = 0
    in_quote: str | None = None
    i = open_paren_idx
    n = len(code)
    start = open_paren_idx + 1
    while i < n:
        ch = code[i]
        if in_quote is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if code.startswith(in_quote, i):
                if len(in_quote) == 3:
                    i += 3
                    in_quote = None
                    continue
                in_quote = None
            i += 1
            continue
        if code.startswith('"""', i) or code.startswith("'''", i):
            in_quote = code[i : i + 3]
            i += 3
            continue
        if ch in ('"', "'"):
            in_quote = ch
            i += 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return code[start:i]
        i += 1
    return None


def _split_top_level_args(args_text: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    in_quote: str | None = None
    i = 0
    n = len(args_text)
    while i < n:
        ch = args_text[i]
        if in_quote is not None:
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                buf.append(args_text[i + 1])
                i += 2
                continue
            if args_text.startswith(in_quote, i):
                if len(in_quote) == 3:
                    buf.append(args_text[i + 1 : i + 3])
                    i += 3
                    in_quote = None
                    continue
                in_quote = None
            i += 1
            continue
        if args_text.startswith('"""', i) or args_text.startswith("'''", i):
            in_quote = args_text[i : i + 3]
            buf.append(in_quote)
            i += 3
            continue
        if ch in ('"', "'"):
            in_quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch in "([{":
            depth += 1
            buf.append(ch)
        elif ch in ")]}":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
            i += 1
            continue
        else:
            buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail or parts:
        parts.append(tail)
    return parts


def _is_safe_res_path_literal(path_val: str, *, allow_protected_addon: bool) -> bool:
    norm = path_val.strip().replace("\\", "/")
    if not norm:
        return False
    if _WINDOWS_DRIVE_RE.match(norm):
        return False
    low = norm.lower()
    if any(low.startswith(prefix) for prefix in _POSIX_ESCAPE_PREFIXES):
        return False
    if low.startswith("user://"):
        return False
    if not low.startswith("res://"):
        return False
    rel = norm[len("res://") :]
    if not rel or rel.startswith("/") or ":" in rel:
        return False
    if ".." in [seg for seg in rel.split("/") if seg]:
        return False
    norm_rel = posixpath.normpath(rel)
    if norm_rel in {"", "."} or norm_rel.startswith(".."):
        return False
    lower_norm = f"res://{norm_rel}".lower()
    if not allow_protected_addon:
        if lower_norm == "res://addons/godot_agent_harness" or lower_norm.startswith(
            "res://addons/godot_agent_harness/"
        ):
            return False
    return True


def _validate_gdscript_static(code: str, location: str) -> None:
    cleaned = _strip_cf_nfkc(code)
    cleaned = re.sub(r"((?:^|[^\\])(?:\\\\)*)\\\r?\n\s*", r"\1", cleaned)
    no_comments = strip_gdscript_comments(cleaned)
    folded_code, str_env = fold_gdscript_string_concats(no_comments)

    # 1. 高危 OS / 进程执行禁用
    if _GD_OS_EXEC_RE.search(folded_code):
        raise SchemaValidationError(
            f"Forbidden OS/process execution API detected in GDScript at '{location}'.",
            code="BANNED_API_OS_EXEC",
            details={"location": location},
        )
    for var_val in str_env.values():
        if _GD_OS_EXEC_STRING_RE.search(var_val):
            raise SchemaValidationError(
                f"Obfuscated OS execution reference '{var_val}' detected at '{location}'.",
                code="BANNED_API_OS_EXEC",
                details={"location": location, "banned_api": var_val},
            )
    for m in _GD_STRING_TOKEN_RE.finditer(folded_code):
        lit = _unquote_gd_literal(m.group(0))
        if _GD_OS_EXEC_STRING_RE.search(lit):
            raise SchemaValidationError(
                f"Obfuscated OS execution string '{lit}' detected at '{location}'.",
                code="BANNED_API_OS_EXEC",
                details={"location": location, "banned_api": lit},
            )

    # 2. ProjectSettings 篡改与 globalize_path 越权
    if _GD_PROJECT_SETTINGS_RE.search(folded_code):
        raise SchemaValidationError(
            f"Forbidden ProjectSettings mutation/globalize_path detected in GDScript at '{location}'.",
            code="BANNED_API_PROJECT_SETTINGS",
            details={"location": location},
        )
    for lit in [*str_env.values(), *(_unquote_gd_literal(m.group(0)) for m in _GD_STRING_TOKEN_RE.finditer(folded_code))]:
        if _GD_PROJECT_SETTINGS_STRING_RE.search(lit):
            raise SchemaValidationError(
                f"Obfuscated ProjectSettings API string '{lit}' detected at '{location}'.",
                code="BANNED_API_PROJECT_SETTINGS",
                details={"location": location, "banned_api": lit},
            )

    # 3. 反射绕过拦截 (Engine.get_singleton / ClassDB.instantiate / ClassDB.class_exists)
    if _GD_REFLECTION_RE.search(folded_code):
        raise SchemaValidationError(
            f"Forbidden reflection API (Engine.get_singleton / ClassDB) detected in GDScript at '{location}'.",
            code="BANNED_API_REFLECTION",
            details={"location": location},
        )
    for lit in [*str_env.values(), *(_unquote_gd_literal(m.group(0)) for m in _GD_STRING_TOKEN_RE.finditer(folded_code))]:
        if _GD_REFLECTION_STRING_RE.search(lit):
            raise SchemaValidationError(
                f"Obfuscated reflection API string '{lit}' detected at '{location}'.",
                code="BANNED_API_REFLECTION",
                details={"location": location, "banned_api": lit},
            )

    # 4. 动态求值与热编译注入 (Expression.new / .parse / GDScript.new + source_code =)
    if _GD_EXPRESSION_NEW_RE.search(folded_code) or (
        re.search(r"\bExpression\b", folded_code)
        and _GD_EXPRESSION_PARSE_RE.search(folded_code)
    ):
        raise SchemaValidationError(
            f"Forbidden dynamic Expression evaluation detected in GDScript at '{location}'.",
            code="BANNED_API_DYNAMIC_EVAL",
            details={"location": location, "banned_api": "Expression"},
        )
    if _GD_GDSCRIPT_NEW_RE.search(folded_code) or (
        re.search(r"\bGDScript\b", folded_code)
        and _GD_SOURCE_CODE_ASSIGN_RE.search(folded_code)
    ):
        raise SchemaValidationError(
            f"Forbidden dynamic GDScript.new() / source_code injection detected in GDScript at '{location}'.",
            code="BANNED_API_DYNAMIC_EVAL",
            details={"location": location, "banned_api": "GDScript.new"},
        )

    # 5. 文件系统逃逸与 res:// 边界锁定
    if _GD_FS_DYNAMIC_CALL_RE.search(folded_code):
        raise SchemaValidationError(
            f"Forbidden reflection/dynamic call on filesystem API at '{location}'.",
            code="BANNED_PATH_ESCAPE_RES",
            details={"location": location},
        )
    for m_rs in _GD_RS_DYNAMIC_CALL_RE.finditer(folded_code):
        args_text = _extract_call_args_text(folded_code, m_rs.end() - 1)
        arg_list = _split_top_level_args(args_text) if args_text is not None else []
        method_name = _fold_gd_string_expr(arg_list[0], str_env) if arg_list else None
        if method_name != "save" or m_rs.group("call_m") != "call" or len(arg_list) < 3:
            raise SchemaValidationError(
                f"Forbidden reflection/dynamic call on ResourceSaver at '{location}'.",
                code="BANNED_PATH_ESCAPE_RES",
                details={"location": location},
            )
        rs_path = _fold_gd_string_expr(arg_list[2], str_env)
        if rs_path is None or not _is_safe_res_path_literal(
            rs_path, allow_protected_addon=False
        ):
            raise SchemaValidationError(
                f"ResourceSaver.call('save', ...) targets invalid or protected path '{rs_path}' at '{location}'.",
                code="BANNED_PATH_ESCAPE_RES",
                details={"location": location, "path": rs_path},
            )

    for m in _GD_FS_CALL_RE.finditer(folded_code):
        open_paren = m.end() - 1
        args_text = _extract_call_args_text(folded_code, open_paren)
        if args_text is None:
            continue
        arg_list = _split_top_level_args(args_text)
        dir_m = m.group("dir_m")
        file_m = m.group("file_m")
        rl_m = m.group("rl_m")
        rs_m = m.group("rs_m")

        if dir_m:
            call_label = f"DirAccess.{dir_m}"
            path_arg_indices = [0, 1] if dir_m in {"copy_absolute", "rename_absolute"} else [0]
        elif file_m:
            call_label = f"FileAccess.{file_m}"
            path_arg_indices = [0]
        elif rs_m:
            call_label = "ResourceSaver.save"
            path_arg_indices = [1] if len(arg_list) >= 2 else [0]
        elif rl_m:
            call_label = "ResourceLoader.load"
            path_arg_indices = [0]
        else:
            call_label = "load"
            path_arg_indices = [0]

        if call_label in _GD_WRITE_OR_MUTATE_FS_METHODS:
            allow_protected_read = False
        elif call_label.startswith("FileAccess.open"):
            mode_arg = arg_list[1].strip() if len(arg_list) >= 2 else ""
            allow_protected_read = mode_arg in {"FileAccess.READ", "1"}
        else:
            allow_protected_read = True

        for idx in path_arg_indices:
            if idx >= len(arg_list):
                raise SchemaValidationError(
                    f"Missing required res:// path in '{call_label}()' at '{location}'.",
                    code="BANNED_PATH_ESCAPE_RES",
                    details={"location": location, "api": call_label},
                )
            raw_arg = arg_list[idx]
            resolved_path = _fold_gd_string_expr(raw_arg, str_env)
            if resolved_path is None:
                raise SchemaValidationError(
                    f"Unverified dynamic path in '{call_label}()' is forbidden outside res:// at '{location}'.",
                    code="BANNED_PATH_ESCAPE_RES",
                    details={"location": location, "api": call_label, "arg": raw_arg},
                )
            if not _is_safe_res_path_literal(
                resolved_path, allow_protected_addon=allow_protected_read
            ):
                raise SchemaValidationError(
                    f"Path '{resolved_path}' in '{call_label}()' escapes Godot res:// boundary or targets protected plugin directory.",
                    code="BANNED_PATH_ESCAPE_RES",
                    details={
                        "location": location,
                        "api": call_label,
                        "path": resolved_path,
                    },
                )

    # 6. Godot 3 废弃 API 边界校验（绝不误杀 TileMapLayer）
    for pat, label in (
        (_GD_DEPRECATED_TILEMAP_RE, "TileMap (use TileMapLayer in Godot 4.3+)"),
        (_GD_DEPRECATED_SPATIAL_RE, "Spatial (use Node3D in Godot 4)"),
        (_GD_DEPRECATED_KINEMATIC_RE, "KinematicBody/KinematicBody2D (use CharacterBody3D/2D)"),
        (_GD_DEPRECATED_YIELD_RE, "yield() (use await in Godot 4)"),
    ):
        if pat.search(no_comments):
            raise SchemaValidationError(
                f"Deprecated Godot 3 API '{label}' detected in GDScript at '{location}'.",
                code="DEPRECATED_GODOT3_API",
                details={"location": location, "deprecated_api": label},
            )


class SchemaValidator:
    """Layer 1 请求结构、127.0.0.1 回环锁定、Python AST/GDScript 静态校验与 2D/3D 坐标守门员。"""

    def __init__(
        self,
        tool_schemas: dict[str, dict[str, Any]] | None = None,
        strict_registry: bool = False,
    ) -> None:
        self.tool_schemas: dict[str, dict[str, Any]] = dict(tool_schemas or {})
        self.strict_registry = strict_registry

    def validate(self, request: ToolCallRequest) -> None:
        """依次校验信封、不可见字符、127.0.0.1 回环、Python/GDScript 双路禁用 API、Godot3 废弃节点与有限数值/坐标。"""
        self._validate_envelope_and_tool_schema(request)
        self._validate_paths_invisible_chars(request.arguments, path="arguments")
        self._validate_endpoints_recursive(
            request.arguments, path="arguments", key=None
        )
        self._validate_code_and_api_safety(request)
        self._validate_finite_numbers_recursive(request.arguments, path="arguments")
        self._validate_coordinates_recursive(request.arguments, path="arguments")

    def _lookup_tool_schema(self, tool_name: str) -> dict[str, Any] | None:
        if tool_name in self.tool_schemas:
            return self.tool_schemas[tool_name]
        norm = tool_name.strip().lower()
        if norm in self.tool_schemas:
            return self.tool_schemas[norm]
        for key, schema in self.tool_schemas.items():
            if isinstance(key, str) and key.strip().lower() == norm:
                return schema
        return None

    def _validate_envelope_and_tool_schema(self, request: ToolCallRequest) -> None:
        if not isinstance(request, ToolCallRequest):
            raise SchemaValidationError(
                "Request must be a ToolCallRequest instance.",
                code="INVALID_SCHEMA",
            )
        envelope = {
            "call_id": request.call_id,
            "tool_name": request.tool_name,
            "toolset": request.toolset,
            "arguments": request.arguments,
            "batch_count": request.batch_count,
            "is_homogeneous": request.is_homogeneous,
            "caller_step": request.caller_step,
        }
        try:
            jsonschema.validate(instance=envelope, schema=TOOL_CALL_ENVELOPE_SCHEMA)
        except jsonschema.ValidationError as exc:
            raise SchemaValidationError(
                f"Invalid ToolCallRequest schema: {exc.message}",
                code="INVALID_SCHEMA",
                details={"validator_path": list(exc.path), "message": exc.message},
            ) from exc

        for field_name in ("call_id", "tool_name", "toolset"):
            field_val = envelope[field_name]
            if _has_control_or_format_chars(field_val) or not any(
                not ch.isspace() and unicodedata.category(ch) not in {"Cf", "Cc"}
                for ch in field_val
            ):
                raise SchemaValidationError(
                    f"Field '{field_name}' must not contain control/format/line-separator characters or be blank.",
                    code="INVALID_SCHEMA",
                    details={"field": field_name},
                )

        tool_schema = self._lookup_tool_schema(request.tool_name)
        if self.strict_registry and tool_schema is None:
            raise SchemaValidationError(
                f"Unregistered tool '{request.tool_name}' in strict registry mode.",
                code="INVALID_SCHEMA",
                details={"tool_name": request.tool_name},
            )

        if tool_schema is not None:
            try:
                jsonschema.validate(
                    instance=request.arguments,
                    schema=tool_schema,
                )
            except jsonschema.ValidationError as exc:
                raise SchemaValidationError(
                    f"Invalid arguments for '{request.tool_name}': {exc.message}",
                    code="INVALID_SCHEMA",
                    details={
                        "tool_name": request.tool_name,
                        "validator_path": list(exc.path),
                        "message": exc.message,
                    },
                ) from exc

    def _validate_paths_invisible_chars(
        self, obj: Any, *, path: str, in_path_key: bool = False
    ) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                k_str = str(k)
                if _has_control_or_format_chars(k_str):
                    raise SchemaValidationError(
                        f"Key '{k_str}' at '{path}' contains forbidden invisible/control characters.",
                        code="INVALID_SCHEMA",
                        details={"path": path, "key": k_str},
                    )
                child_is_path = k_str.lower() in PATH_CHECK_KEYS or k_str.lower() in ENDPOINT_KEYS
                self._validate_paths_invisible_chars(
                    v, path=f"{path}.{k_str}", in_path_key=child_is_path
                )
        elif isinstance(obj, (list, tuple)):
            for idx, item in enumerate(obj):
                self._validate_paths_invisible_chars(
                    item, path=f"{path}[{idx}]", in_path_key=in_path_key
                )
        elif isinstance(obj, str) and in_path_key:
            if _has_control_or_format_chars(obj):
                raise SchemaValidationError(
                    f"Path or endpoint field at '{path}' contains forbidden control/format/line-separator characters.",
                    code="INVALID_SCHEMA",
                    details={"path": path, "value": repr(obj)},
                )

    def _validate_endpoints_recursive(
        self,
        obj: Any,
        *,
        path: str,
        key: str | None,
    ) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                self._validate_endpoints_recursive(
                    v, path=f"{path}.{k}", key=str(k)
                )
            return
        if isinstance(obj, (list, tuple)):
            for idx, item in enumerate(obj):
                self._validate_endpoints_recursive(
                    item, path=f"{path}[{idx}]", key=key
                )
            return
        if not isinstance(obj, str):
            return

        key_lower = key.lower() if key is not None else ""
        is_endpoint_key = key_lower in ENDPOINT_KEYS
        self._validate_endpoint_text(
            obj, path=path, is_endpoint_key=is_endpoint_key
        )
        if not is_endpoint_key and (
            len(obj.splitlines()) > 1
            or any(sep in obj for sep in _LINE_SEPARATOR_CHARS)
        ):
            for line_idx, line in enumerate(obj.splitlines()):
                self._validate_endpoint_text(
                    line,
                    path=f"{path}[line {line_idx + 1}]",
                    is_endpoint_key=False,
                )

    def _validate_endpoint_text(
        self,
        obj: str,
        *,
        path: str,
        is_endpoint_key: bool,
    ) -> None:
        val = obj.strip()
        if not val:
            return

        if not is_endpoint_key and GODOT_VIRTUAL_SCHEME_RE.match(val):
            return

        clean_val = "".join(
            ch
            for ch in obj
            if unicodedata.category(ch) != "Cf"
            and not (
                unicodedata.category(ch) == "Cc" and ch not in ("\n", "\r", "\t")
            )
        ).strip()

        if not is_endpoint_key and GODOT_VIRTUAL_SCHEME_RE.match(clean_val):
            return

        looks_like_url = bool(clean_val and SCHEME_URL_RE.match(clean_val))
        if not looks_like_url and clean_val and PROTO_REL_URL_RE.match(clean_val):
            rest = clean_val[2:]
            is_bare_file_comment = (
                not is_endpoint_key
                and "@" not in rest
                and "/" not in rest
                and ":" not in rest
                and "?" not in rest
                and "#" not in rest
                and any(rest.lower().endswith(ext) for ext in _NON_URL_FILE_EXTENSIONS)
            )
            if not is_bare_file_comment:
                looks_like_url = True

        hp_match = HOST_PORT_RE.match(clean_val) if clean_val else None
        looks_like_host_port = False
        if hp_match:
            raw_host, port_str = hp_match.group(1), hp_match.group(2)
            if is_endpoint_key:
                looks_like_host_port = True
            elif not raw_host.isdigit():
                has_url_delims = (
                    "@" in clean_val
                    or "/" in clean_val
                    or "?" in clean_val
                    or "#" in clean_val
                    or "\\" in clean_val
                )
                is_file_line_ref = not has_url_delims and any(
                    raw_host.lower().endswith(ext) for ext in _NON_URL_FILE_EXTENSIONS
                )
                is_version_tag = (
                    not has_url_delims
                    and bool(_VERSION_TAG_HOST_RE.fullmatch(raw_host))
                )
                if not is_file_line_ref and not is_version_tag:
                    has_net_hint = (
                        "." in raw_host
                        or raw_host.lower() == "localhost"
                        or raw_host.startswith("[")
                        or "@" in clean_val
                        or "\\" in clean_val
                    )
                    if len(port_str) >= 2 or has_net_hint:
                        looks_like_host_port = True

        if not (is_endpoint_key or looks_like_url or looks_like_host_port):
            return

        if _has_control_or_format_chars(obj):
            raise SchemaValidationError(
                f"Endpoint '{val}' at '{path}' contains forbidden control or format characters.",
                code="NON_LOOPBACK_ENDPOINT",
                details={
                    "path": path,
                    "value": obj,
                    "reason": "control_or_format_char_in_endpoint",
                    "required_host": ALLOWED_LOOPBACK_HOST,
                },
            )

        parsed_endpoint = None
        if SCHEME_URL_RE.match(val) or PROTO_REL_URL_RE.match(val):
            parsed_endpoint = urlparse(val)
        elif HOST_PORT_RE.match(val):
            parsed_endpoint = urlparse(f"tcp://{val}")

        if parsed_endpoint is not None and (
            "\\" in parsed_endpoint.netloc or "@" in parsed_endpoint.netloc
        ):
            raise SchemaValidationError(
                f"Endpoint '{val}' at '{path}' contains forbidden authority userinfo or backslash.",
                code="NON_LOOPBACK_ENDPOINT",
                details={
                    "path": path,
                    "value": val,
                    "rejected_authority": parsed_endpoint.netloc,
                    "required_host": ALLOWED_LOOPBACK_HOST,
                },
            )
        if parsed_endpoint is None and ("\\" in val or "@" in val):
            raise SchemaValidationError(
                f"Endpoint '{val}' at '{path}' contains forbidden authority userinfo or backslash.",
                code="NON_LOOPBACK_ENDPOINT",
                details={
                    "path": path,
                    "value": val,
                    "rejected_authority": val,
                    "required_host": ALLOWED_LOOPBACK_HOST,
                },
            )

        host = self._extract_host(val, allow_bare_host=is_endpoint_key)
        if host is None:
            return

        if host != ALLOWED_LOOPBACK_HOST:
            raise SchemaValidationError(
                f"Endpoint '{val}' at '{path}' must bind/connect strictly to '{ALLOWED_LOOPBACK_HOST}', got '{host}'.",
                code="NON_LOOPBACK_ENDPOINT",
                details={
                    "path": path,
                    "value": val,
                    "rejected_host": host,
                    "required_host": ALLOWED_LOOPBACK_HOST,
                },
            )

        if parsed_endpoint is not None:
            netloc_hp = parsed_endpoint.netloc.rsplit("@", 1)[-1]
            if not netloc_hp.startswith("[") and netloc_hp.count(":") > 1:
                raise SchemaValidationError(
                    f"Endpoint '{val}' at '{path}' has malformed host:port '{netloc_hp}'.",
                    code="NON_LOOPBACK_ENDPOINT",
                    details={
                        "path": path,
                        "value": val,
                        "rejected_authority": parsed_endpoint.netloc,
                        "required_host": ALLOWED_LOOPBACK_HOST,
                    },
                )
            raw_port: str | None = None
            if "]:" in netloc_hp:
                raw_port = netloc_hp.rsplit("]:", 1)[1]
            elif ":" in netloc_hp and not netloc_hp.startswith("["):
                raw_port = netloc_hp.rsplit(":", 1)[1]
            if raw_port is not None and (
                not raw_port.isascii()
                or not raw_port.isdigit()
                or not (1 <= int(raw_port) <= 65535)
            ):
                raise SchemaValidationError(
                    f"Endpoint '{val}' at '{path}' has invalid port '{raw_port}'.",
                    code="NON_LOOPBACK_ENDPOINT",
                    details={
                        "path": path,
                        "value": val,
                        "rejected_port": raw_port,
                        "required_host": ALLOWED_LOOPBACK_HOST,
                    },
                )

    @staticmethod
    def _extract_host(val: str, *, allow_bare_host: bool) -> str | None:
        if SCHEME_URL_RE.match(val) or PROTO_REL_URL_RE.match(val):
            parsed = urlparse(val)
            return (parsed.hostname or "").lower() or None
        if HOST_PORT_RE.match(val):
            parsed = urlparse(f"tcp://{val}")
            return (parsed.hostname or "").lower() or None
        if allow_bare_host:
            cleaned = val.strip()
            if cleaned.startswith("[") and cleaned.endswith("]"):
                cleaned = cleaned[1:-1]
            return cleaned.lower()
        return None

    def _validate_code_and_api_safety(self, request: ToolCallRequest) -> None:
        tool_lower = request.tool_name.strip().lower()
        is_python_tool = tool_lower in PYTHON_TOOLS
        is_gdscript_tool = tool_lower in GDSCRIPT_TOOLS

        def _scan(obj: Any, *, path: str) -> None:
            if isinstance(obj, dict):
                for k, v in obj.items():
                    k_str = str(k)
                    k_low = k_str.lower()
                    child_path = f"{path}.{k_str}"
                    if k_low in {"node_type", "class_name", "type"} and isinstance(v, str):
                        clean_t = _strip_cf_nfkc(v).strip()
                        for pat, label in (
                            (_GD_DEPRECATED_TILEMAP_RE, "TileMap (use TileMapLayer)"),
                            (_GD_DEPRECATED_SPATIAL_RE, "Spatial (use Node3D)"),
                            (_GD_DEPRECATED_KINEMATIC_RE, "KinematicBody/KinematicBody2D"),
                        ):
                            if pat.fullmatch(clean_t):
                                raise SchemaValidationError(
                                    f"Deprecated Godot 3 node type '{clean_t}' at '{child_path}'.",
                                    code="DEPRECATED_GODOT3_API",
                                    details={"location": child_path, "deprecated_api": label},
                                )

                    if isinstance(v, str) and v.strip():
                        if k_low in PYTHON_CODE_KEYS or (
                            is_python_tool and k_low in GENERIC_CODE_KEYS
                        ):
                            _validate_python_ast(v, child_path)
                            continue
                        if (
                            k_low in GDSCRIPT_EXPLICIT_KEYS
                            or (not is_python_tool and k_low in GENERIC_CODE_KEYS)
                            or (is_gdscript_tool and k_low in GENERIC_CODE_KEYS)
                        ):
                            _validate_gdscript_static(v, child_path)
                            continue
                    _scan(v, path=child_path)
            elif isinstance(obj, (list, tuple)):
                for idx, item in enumerate(obj):
                    _scan(item, path=f"{path}[{idx}]")

        _scan(request.arguments, path="arguments")

    @staticmethod
    def _is_finite_number(v: Any) -> bool:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return False
        try:
            fval = float(v)
        except OverflowError:
            return False
        return math.isfinite(fval)

    def _validate_finite_numbers_recursive(self, obj: Any, *, path: str) -> None:
        if isinstance(obj, bool):
            return
        if isinstance(obj, (int, float)):
            try:
                fval = float(obj)
            except OverflowError as exc:
                raise SchemaValidationError(
                    f"Numeric value {obj!r} overflows float at '{path}'.",
                    code="NON_FINITE_NUMBER",
                    details={"path": path, "value": repr(obj)},
                ) from exc
            if not math.isfinite(fval):
                raise SchemaValidationError(
                    f"Non-finite number {obj!r} is not allowed at '{path}'.",
                    code="NON_FINITE_NUMBER",
                    details={"path": path, "value": repr(obj)},
                )
            return
        if isinstance(obj, dict):
            for k, v in obj.items():
                self._validate_finite_numbers_recursive(v, path=f"{path}.{k}")
        elif isinstance(obj, (list, tuple)):
            for idx, item in enumerate(obj):
                self._validate_finite_numbers_recursive(item, path=f"{path}[{idx}]")

    def _validate_coordinates_recursive(
        self, obj: Any, *, path: str, is_2d_hint: bool = False
    ) -> None:
        if isinstance(obj, dict):
            local_2d = is_2d_hint or (
                str(obj.get("dimension", "")).lower() == "2d"
            )
            for k, v in obj.items():
                k_lower = str(k).lower()
                child_path = f"{path}.{k}"
                if k_lower in COORDINATE_META_KEYS:
                    self._check_coordinate_metadata(k_lower, v, child_path)
                elif k_lower in SCALE_KEYS_2D or (k_lower == "scale" and local_2d):
                    self._check_scale_vector(v, child_path, expected_dims=(2, 3))
                elif k_lower in SCALE_KEYS_3D:
                    self._check_scale_vector(v, child_path, expected_dims=(2, 3))
                elif k_lower in VECTOR_2D_KEYS:
                    self._check_vector_value(v, child_path, expected_dims=(2,))
                elif k_lower in VECTOR_3D_KEYS:
                    self._check_vector_value(v, child_path, expected_dims=(2, 3))
                self._validate_coordinates_recursive(
                    v, path=child_path, is_2d_hint=local_2d
                )
        elif isinstance(obj, (list, tuple)):
            for idx, item in enumerate(obj):
                self._validate_coordinates_recursive(
                    item, path=f"{path}[{idx}]", is_2d_hint=is_2d_hint
                )

    @staticmethod
    def _check_coordinate_metadata(key: str, val: Any, path: str) -> None:
        if not isinstance(val, str):
            raise SchemaValidationError(
                f"Coordinate metadata '{key}' at '{path}' must be a string.",
                code="GODOT_COORDINATE_VIOLATION",
                details={"path": path, "key": key, "value": val},
            )
        norm = val.strip().lower()
        if key == "handedness" and norm not in {"right", "right-handed", "right_handed", "rh"}:
            raise SchemaValidationError(
                f"Godot 3D requires right-handed coordinates, got '{val}' at '{path}'.",
                code="GODOT_COORDINATE_VIOLATION",
                details={"path": path, "expected": "right", "actual": val},
            )
        if key == "up_axis" and norm not in {"y", "+y"}:
            raise SchemaValidationError(
                f"Godot 3D requires Y-up coordinate axis, got '{val}' at '{path}'.",
                code="GODOT_COORDINATE_VIOLATION",
                details={"path": path, "expected": "Y", "actual": val},
            )

    def _extract_vector_components(
        self, val: Any, path: str, expected_dims: tuple[int, ...]
    ) -> list[float] | None:
        if isinstance(val, (list, tuple)):
            if len(val) not in expected_dims or not all(
                self._is_finite_number(x) for x in val
            ):
                raise SchemaValidationError(
                    f"Vector at '{path}' must have {expected_dims} finite numeric elements.",
                    code="GODOT_COORDINATE_VIOLATION",
                    details={"path": path, "value": val},
                )
            return [float(x) for x in val]
        if isinstance(val, dict):
            if len(val) not in expected_dims or not all(
                isinstance(k, str) for k in val.keys()
            ):
                raise SchemaValidationError(
                    f"Vector dict at '{path}' must contain {expected_dims} axis keys.",
                    code="GODOT_COORDINATE_VIOLATION",
                    details={"path": path, "value": val},
                )
            low = {k.lower(): v for k, v in val.items()}
            if len(low) == 2 and set(low.keys()) == {"x", "y"}:
                comps = [low["x"], low["y"]]
            elif len(low) == 3 and (
                set(low.keys()) == {"x", "y", "z"}
                or set(low.keys()) == {"pitch", "yaw", "roll"}
            ):
                comps = (
                    [low["x"], low["y"], low["z"]]
                    if "x" in low
                    else [low["pitch"], low["yaw"], low["roll"]]
                )
            else:
                raise SchemaValidationError(
                    f"Vector dict at '{path}' has invalid axis keys {sorted(val.keys())}.",
                    code="GODOT_COORDINATE_VIOLATION",
                    details={"path": path, "value": val},
                )
            if not all(self._is_finite_number(x) for x in comps):
                raise SchemaValidationError(
                    f"Vector dict at '{path}' must contain finite numeric components.",
                    code="NON_FINITE_NUMBER",
                    details={"path": path, "value": val},
                )
            return [float(x) for x in comps]
        return None

    def _check_vector_value(
        self, val: Any, path: str, expected_dims: tuple[int, ...]
    ) -> None:
        if isinstance(val, bool) or (
            isinstance(val, (int, float)) and not math.isfinite(float(val))
        ):
            raise SchemaValidationError(
                f"Coordinate/angle field at '{path}' must be a finite number or vector, got {val!r}.",
                code="GODOT_COORDINATE_VIOLATION",
                details={"path": path, "value": val},
            )
        if not isinstance(val, (list, tuple, dict)) and not (
            path.endswith("rotation_degrees") and self._is_finite_number(val)
        ):
            raise SchemaValidationError(
                f"Vector field at '{path}' has invalid type {type(val).__name__}.",
                code="GODOT_COORDINATE_VIOLATION",
                details={"path": path, "value": val},
            )
        self._extract_vector_components(val, path, expected_dims)

    def _check_scale_vector(
        self, val: Any, path: str, expected_dims: tuple[int, ...]
    ) -> None:
        if isinstance(val, bool):
            raise SchemaValidationError(
                f"Scale field at '{path}' must not be a boolean ({val!r}).",
                code="GODOT_COORDINATE_VIOLATION",
                details={"path": path, "value": val},
            )
        if isinstance(val, (int, float)):
            fval = float(val)
            if not math.isfinite(fval):
                raise SchemaValidationError(
                    f"Scale field at '{path}' must be finite.",
                    code="NON_FINITE_NUMBER",
                    details={"path": path, "value": val},
                )
            if abs(fval) < 1e-6:
                raise SchemaValidationError(
                    f"Scale at '{path}' must not be near-zero (< 1e-6): {fval}.",
                    code="GODOT_COORDINATE_VIOLATION",
                    details={"path": path, "value": val, "min_abs": 1e-6},
                )
            return
        comps = self._extract_vector_components(val, path, expected_dims)
        if comps is None:
            raise SchemaValidationError(
                f"Scale field at '{path}' has invalid type {type(val).__name__}.",
                code="GODOT_COORDINATE_VIOLATION",
                details={"path": path, "value": val},
            )
        if any(abs(c) < 1e-6 for c in comps):
            raise SchemaValidationError(
                f"Scale vector at '{path}' must not contain near-zero (< 1e-6) components: {comps}.",
                code="GODOT_COORDINATE_VIOLATION",
                details={"path": path, "value": val, "min_abs": 1e-6},
            )
