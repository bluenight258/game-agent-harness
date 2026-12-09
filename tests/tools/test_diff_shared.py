"""测试 tools.diff_shared 模块顶层定义 AST 比较工具。"""

from __future__ import annotations

import json
from pathlib import Path
import textwrap

import pytest

from tools.diff_shared import DEFAULT_ALIASES, compare_modules, main

FX = Path(__file__).parent / "fixtures"
ALIASES = {"ue_harness": "PKG", "godot_harness": "PKG"}


def test_docstring_and_package_name_differences_are_ignored() -> None:
    """验证文档字符串差异与已配置别名包名差异会被忽略。"""
    r = compare_modules(FX / "diff_a.py", FX / "diff_b.py", aliases=ALIASES)
    assert "Same" in r["identical"]


def test_real_difference_is_reported() -> None:
    """验证真实字段默认值差异及单侧独有定义会被准确归类。"""
    r = compare_modules(FX / "diff_a.py", FX / "diff_b.py", aliases=ALIASES)
    assert "Changed" in r["different"]
    assert r["only_a"] == ["OnlyA"] and r["only_b"] == ["OnlyB"]


def test_empty_aliases_detects_package_import_difference() -> None:
    """验证显式传入空别名映射时，不同包名的内部导入会被判定为差异。"""
    r = compare_modules(FX / "diff_a.py", FX / "diff_b.py", aliases={})
    assert "Same" in r["different"]


def test_functions_assignments_type_alias_and_docstring_only_bodies(
    tmp_path: Path,
) -> None:
    """验证顶层同步函数、异步函数、模块级赋值、TypeAlias、纯文档字符串空体补 Pass 与重复赋值去重。"""
    file_a = tmp_path / "mod_a.py"
    file_b = tmp_path / "mod_b.py"
    file_a.write_text(
        textwrap.dedent(
            '''
            """模块 A 说明。"""

            LIMIT = 30
            TYPED_FLAG: bool = True
            DUP_VAL = 1
            DUP_VAL = 2
            type Coord = tuple[float, float]


            def stub_fn() -> None:
                """仅有文档字符串的函数体。"""


            async def fetch_state(adapter: UEEngineAdapter) -> object:
                """UE 异步读取。"""
                import ue_harness.models as m

                return m, adapter
            '''
        ).lstrip(),
        encoding="utf-8",
    )
    file_b.write_text(
        textwrap.dedent(
            '''
            """模块 B 说明。"""

            LIMIT = 30
            TYPED_FLAG: bool = False
            DUP_VAL = 9
            DUP_VAL = 2
            type Coord = tuple[float, float]


            def stub_fn() -> None:
                pass


            async def fetch_state(adapter: GodotEngineAdapter) -> object:
                """Godot 异步读取。"""
                import godot_harness.models as m

                return m, adapter
            '''
        ).lstrip(),
        encoding="utf-8",
    )

    r = compare_modules(file_a, file_b, aliases=DEFAULT_ALIASES)
    assert r["identical"] == ["LIMIT", "Coord", "stub_fn", "fetch_state"]
    assert r["different"] == ["TYPED_FLAG", "DUP_VAL"]
    assert r["only_a"] == []
    assert r["only_b"] == []


def test_class_alias_pairing_and_business_string_preservation(
    tmp_path: Path,
) -> None:
    """验证类名别名可配对比较，且普通业务字符串常量不会被误替换。"""
    file_a = tmp_path / "adapter_a.py"
    file_b = tmp_path / "adapter_b.py"
    file_a.write_text(
        textwrap.dedent(
            '''
            APP_NAME = "ue_harness.system_tools"


            class UEEngineAdapter:
                """UE 适配器。"""

                def ping(self) -> bool:
                    return True
            '''
        ).lstrip(),
        encoding="utf-8",
    )
    file_b.write_text(
        textwrap.dedent(
            '''
            APP_NAME = "godot_harness.system_tools"


            class GodotEngineAdapter:
                """Godot 适配器。"""

                def ping(self) -> bool:
                    return True
            '''
        ).lstrip(),
        encoding="utf-8",
    )

    r = compare_modules(file_a, file_b, aliases=DEFAULT_ALIASES)
    assert "EngineAdapter" in r["identical"]
    assert "APP_NAME" in r["different"]


def test_string_forward_ref_annotations_normalized_but_literal_untouched(
    tmp_path: Path,
) -> None:
    """验证字符串前向引用类型注解按别名归一化，但 Literal 字面量值不被误合并。"""
    file_a = tmp_path / "ann_a.py"
    file_b = tmp_path / "ann_b.py"
    file_a.write_text(
        textwrap.dedent(
            '''
            from typing import Literal

            TagA = Literal["ue_harness"]


            def build(x: "UEEngineAdapter | None") -> "UEEngineAdapter":
                raise NotImplementedError
            '''
        ).lstrip(),
        encoding="utf-8",
    )
    file_b.write_text(
        textwrap.dedent(
            '''
            from typing import Literal

            TagA = Literal["godot_harness"]


            def build(x: "GodotEngineAdapter | None") -> "GodotEngineAdapter":
                raise NotImplementedError
            '''
        ).lstrip(),
        encoding="utf-8",
    )

    r = compare_modules(file_a, file_b, aliases=DEFAULT_ALIASES)
    assert "build" in r["identical"]
    assert "TagA" in r["different"]


def test_cli_text_and_json_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """验证命令行默认打印四个分类列表，支持 --json 与 --alias，且文件缺失返回非零退出码。"""
    rc = main([str(FX / "diff_a.py"), str(FX / "diff_b.py")])
    out = capsys.readouterr().out
    assert rc == 0
    for key in ("identical", "different", "only_a", "only_b"):
        assert key in out
    assert "Same" in out and "Changed" in out and "OnlyA" in out and "OnlyB" in out

    rc_json = main(
        [
            str(FX / "diff_a.py"),
            str(FX / "diff_b.py"),
            "--no-default-aliases",
            "--alias",
            "ue_harness=PKG",
            "--alias",
            "godot_harness=PKG",
            "--json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert rc_json == 0
    assert payload == {
        "identical": ["Same"],
        "different": ["Changed"],
        "only_a": ["OnlyA"],
        "only_b": ["OnlyB"],
    }

    rc_missing = main([str(tmp_path / "missing.py"), str(FX / "diff_b.py")])
    capsys.readouterr()
    assert rc_missing == 1

