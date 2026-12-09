"""比较两个 Python 模块的顶层定义（剥离文档字符串并归一化包名与适配器别名后比对 AST）。"""

from __future__ import annotations

import argparse
import ast
from collections.abc import Mapping
import copy
import json
from pathlib import Path
import sys

DEFAULT_ALIASES: dict[str, str] = {
    "ue_harness": "PKG",
    "godot_harness": "PKG",
    "UEEngineAdapter": "EngineAdapter",
    "GodotEngineAdapter": "EngineAdapter",
}

RESULT_KEYS: tuple[str, ...] = ("identical", "different", "only_a", "only_b")


def _strip_leading_docstring(
    body: list[ast.stmt],
    *,
    pad_pass_if_empty: bool,
) -> list[ast.stmt]:
    """剥离语句块首条字符串常量文档字符串；类或函数体为空时补入 Pass 节点。"""
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    if pad_pass_if_empty and not body:
        return [ast.Pass()]
    return body


def _is_named_subscript(node: ast.Subscript, target_names: frozenset[str]) -> bool:
    """判断下标类型表达式的基类型是否为指定名称（如 Literal 或 Annotated）。"""
    base = node.value
    if isinstance(base, ast.Name):
        return base.id in target_names
    if isinstance(base, ast.Attribute):
        return base.attr in target_names
    return False


class _NormalizeAstTransformer(ast.NodeTransformer):
    """递归剥离全部文档字符串并将别名表中的标识符与导入路径统一替换。"""

    def __init__(self, aliases: Mapping[str, str]) -> None:
        self._aliases = dict(aliases)

    def _map_ident(self, name: str) -> str:
        """按别名映射单个标识符。"""
        return self._aliases.get(name, name)

    def _map_dotted(self, dotted: str) -> str:
        """按点号分段映射模块导入路径中的每一段标识符。"""
        return ".".join(self._aliases.get(seg, seg) for seg in dotted.split("."))

    def _normalize_annotation_strings(self, expr: ast.expr | None) -> None:
        """审慎归一化类型注解位置中的前向引用字符串（跳过 Literal 值与 Annotated 元数据）。"""
        if expr is None or not self._aliases:
            return
        if isinstance(expr, ast.Subscript):
            if _is_named_subscript(expr, frozenset({"Literal"})):
                return
            if _is_named_subscript(expr, frozenset({"Annotated"})):
                if isinstance(expr.slice, ast.Tuple) and expr.slice.elts:
                    self._normalize_annotation_strings(expr.slice.elts[0])
                return

        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            try:
                parsed = ast.parse(expr.value, mode="eval")
            except SyntaxError:
                return
            before_dump = ast.dump(parsed, include_attributes=False)
            transformed = self.visit(copy.deepcopy(parsed))
            after_dump = ast.dump(transformed, include_attributes=False)
            if after_dump != before_dump:
                expr.value = ast.unparse(transformed)
            return

        for child in ast.iter_child_nodes(expr):
            if isinstance(child, ast.expr):
                self._normalize_annotation_strings(child)

    def visit_Module(self, node: ast.Module) -> ast.Module:
        node.body = _strip_leading_docstring(node.body, pad_pass_if_empty=False)
        self.generic_visit(node)
        return node

    def visit_ClassDef(self, node: ast.ClassDef) -> ast.ClassDef:
        node.name = self._map_ident(node.name)
        node.body = _strip_leading_docstring(node.body, pad_pass_if_empty=True)
        self.generic_visit(node)
        return node

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.FunctionDef:
        node.name = self._map_ident(node.name)
        node.body = _strip_leading_docstring(node.body, pad_pass_if_empty=True)
        self._normalize_annotation_strings(node.returns)
        self.generic_visit(node)
        return node

    def visit_AsyncFunctionDef(
        self, node: ast.AsyncFunctionDef
    ) -> ast.AsyncFunctionDef:
        node.name = self._map_ident(node.name)
        node.body = _strip_leading_docstring(node.body, pad_pass_if_empty=True)
        self._normalize_annotation_strings(node.returns)
        self.generic_visit(node)
        return node

    def visit_AnnAssign(self, node: ast.AnnAssign) -> ast.AnnAssign:
        self._normalize_annotation_strings(node.annotation)
        self.generic_visit(node)
        return node

    def visit_arg(self, node: ast.arg) -> ast.arg:
        node.arg = self._map_ident(node.arg)
        self._normalize_annotation_strings(node.annotation)
        self.generic_visit(node)
        return node

    def visit_Name(self, node: ast.Name) -> ast.Name:
        node.id = self._map_ident(node.id)
        self.generic_visit(node)
        return node

    def visit_Attribute(self, node: ast.Attribute) -> ast.Attribute:
        node.attr = self._map_ident(node.attr)
        self.generic_visit(node)
        return node

    def visit_ImportFrom(self, node: ast.ImportFrom) -> ast.ImportFrom:
        if node.module is not None:
            node.module = self._map_dotted(node.module)
        self.generic_visit(node)
        return node

    def visit_alias(self, node: ast.alias) -> ast.alias:
        node.name = self._map_dotted(node.name)
        if node.asname is not None:
            node.asname = self._map_ident(node.asname)
        self.generic_visit(node)
        return node

    def visit_keyword(self, node: ast.keyword) -> ast.keyword:
        if node.arg is not None:
            node.arg = self._map_ident(node.arg)
        self.generic_visit(node)
        return node

    def visit_Global(self, node: ast.Global) -> ast.Global:
        node.names = [self._map_ident(name) for name in node.names]
        return node

    def visit_Nonlocal(self, node: ast.Nonlocal) -> ast.Nonlocal:
        node.names = [self._map_ident(name) for name in node.names]
        return node

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> ast.ExceptHandler:
        if node.name is not None:
            node.name = self._map_ident(node.name)
        self.generic_visit(node)
        return node

    def visit_TypeVar(self, node: ast.TypeVar) -> ast.TypeVar:
        node.name = self._map_ident(node.name)
        self.generic_visit(node)
        return node

    def visit_ParamSpec(self, node: ast.ParamSpec) -> ast.ParamSpec:
        node.name = self._map_ident(node.name)
        self.generic_visit(node)
        return node

    def visit_TypeVarTuple(self, node: ast.TypeVarTuple) -> ast.TypeVarTuple:
        node.name = self._map_ident(node.name)
        self.generic_visit(node)
        return node

    def visit_MatchAs(self, node: ast.MatchAs) -> ast.MatchAs:
        if node.name is not None:
            node.name = self._map_ident(node.name)
        self.generic_visit(node)
        return node

    def visit_MatchStar(self, node: ast.MatchStar) -> ast.MatchStar:
        if node.name is not None:
            node.name = self._map_ident(node.name)
        return node

    def visit_MatchMapping(self, node: ast.MatchMapping) -> ast.MatchMapping:
        if node.rest is not None:
            node.rest = self._map_ident(node.rest)
        self.generic_visit(node)
        return node


def _extract_assign_target_names(target: ast.expr) -> list[str]:
    """从赋值目标节点提取绑定的标识符名称列表（忽略属性与下标写入）。"""
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        names: list[str] = []
        for elt in target.elts:
            names.extend(_extract_assign_target_names(elt))
        return names
    if isinstance(target, ast.Starred):
        return _extract_assign_target_names(target.value)
    return []


def _extract_top_level_definitions(
    source_path: Path,
    aliases: Mapping[str, str],
) -> dict[str, list[str]]:
    """解析模块并提取归一化后的顶层定义名称到 AST dump 序列的有序映射。"""
    source_text = source_path.read_text(encoding="utf-8")
    tree = ast.parse(source_text, filename=str(source_path))
    normalized_tree = _NormalizeAstTransformer(aliases).visit(tree)

    definitions: dict[str, list[str]] = {}
    for stmt in normalized_tree.body:
        if isinstance(stmt, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            dump_text = ast.dump(stmt, include_attributes=False)
            definitions.setdefault(stmt.name, []).append(dump_text)
        elif isinstance(stmt, ast.TypeAlias):
            dump_text = ast.dump(stmt, include_attributes=False)
            definitions.setdefault(stmt.name.id, []).append(dump_text)
        elif isinstance(stmt, ast.AnnAssign):
            target_names = _extract_assign_target_names(stmt.target)
            if target_names:
                dump_text = ast.dump(stmt, include_attributes=False)
                for name in dict.fromkeys(target_names):
                    definitions.setdefault(name, []).append(dump_text)
        elif isinstance(stmt, ast.Assign):
            target_names: list[str] = []
            for target in stmt.targets:
                target_names.extend(_extract_assign_target_names(target))
            if target_names:
                dump_text = ast.dump(stmt, include_attributes=False)
                for name in dict.fromkeys(target_names):
                    definitions.setdefault(name, []).append(dump_text)

    return definitions


def compare_modules(
    path_a: Path,
    path_b: Path,
    *,
    aliases: Mapping[str, str] | None = None,
) -> dict[str, list[str]]:
    """比较两个模块的顶层定义，返回 identical、different、only_a、only_b 四组名称列表。"""
    active_aliases: Mapping[str, str] = (
        DEFAULT_ALIASES if aliases is None else aliases
    )
    defs_a = _extract_top_level_definitions(Path(path_a), active_aliases)
    defs_b = _extract_top_level_definitions(Path(path_b), active_aliases)

    identical: list[str] = []
    different: list[str] = []
    only_a: list[str] = []
    only_b: list[str] = []

    for name, dumps_a in defs_a.items():
        if name not in defs_b:
            only_a.append(name)
        elif dumps_a == defs_b[name]:
            identical.append(name)
        else:
            different.append(name)

    for name in defs_b:
        if name not in defs_a:
            only_b.append(name)

    return {
        "identical": identical,
        "different": different,
        "only_a": only_a,
        "only_b": only_b,
    }


def format_comparison(result: Mapping[str, list[str]]) -> str:
    """将模块顶层定义比较结果格式化为清晰的四行可读文本。"""
    lines: list[str] = []
    for key in RESULT_KEYS:
        items = result.get(key, [])
        joined = ", ".join(items) if items else "-"
        lines.append(f"{key} ({len(items)}): {joined}")
    return "\n".join(lines)


def _parse_alias_pairs(raw_pairs: list[str], parser: argparse.ArgumentParser) -> dict[str, str]:
    """解析命令行 --alias KEY=VALUE 参数列表。"""
    parsed: dict[str, str] = {}
    for item in raw_pairs:
        if "=" not in item:
            parser.error(f"--alias 参数格式必须为 KEY=VALUE，收到：{item!r}")
        key, value = item.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key or not value:
            parser.error(f"--alias 参数的键与值均不能为空，收到：{item!r}")
        parsed[key] = value
    return parsed


def build_parser() -> argparse.ArgumentParser:
    """构建模块顶层定义比较工具命令行解析器。"""
    parser = argparse.ArgumentParser(
        description="剥离文档字符串并按别名归一化标识符后，比较两个 Python 模块的顶层定义。"
    )
    parser.add_argument("path_a", help="第一个待比较 Python 模块路径（如 UE 模块）。")
    parser.add_argument("path_b", help="第二个待比较 Python 模块路径（如 Godot 模块）。")
    parser.add_argument(
        "--alias",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="追加或覆盖标识符别名映射（可多次传入，例如 --alias ue_harness=PKG）。",
    )
    parser.add_argument(
        "--no-default-aliases",
        action="store_true",
        help="禁用默认双引擎包名与适配器类名映射，仅使用 --alias 传入的映射。",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="以格式化 JSON 输出比较结果字典。",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """命令行主入口：解析参数、执行 AST 顶层定义比较并打印四个分类列表。"""
    parser = build_parser()
    args = parser.parse_args(argv)

    aliases: dict[str, str] = (
        {} if args.no_default_aliases else dict(DEFAULT_ALIASES)
    )
    aliases.update(_parse_alias_pairs(list(args.alias), parser))

    path_a = Path(args.path_a)
    path_b = Path(args.path_b)
    if not path_a.is_file():
        print(f"未找到模块文件 A：{path_a}", file=sys.stderr)
        return 1
    if not path_b.is_file():
        print(f"未找到模块文件 B：{path_b}", file=sys.stderr)
        return 1

    result = compare_modules(path_a, path_b, aliases=aliases)
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print(format_comparison(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
