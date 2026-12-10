"""四种输入条件材料生成（`gah_evals.modality.conditions`）、基准提示词文档与 CLI 单元测试。"""

from __future__ import annotations

import ast
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

import gah_core.protocol
import gah_evals.modality as modality_pkg
from gah_evals.modality.__main__ import main as modality_cli_main
from gah_evals.modality.conditions import (
    CHECKLIST_MARKER,
    ENGINE_NOTE_MARKER,
    VALID_CONDITIONS,
    VALID_ENGINES,
    extract_prompt_body,
    prepare_condition_inputs,
    render_refine_checklist_markdown,
)
from gah_evals.modality.scene_spec import ElementSpec, SceneSpec, load_scene_spec
from gah_ir.frames import ir_to_ue_extent, ir_to_ue_point, ir_to_ue_yaw_deg

TESTS_DIR = Path(__file__).resolve().parent
PKG_ROOT = TESTS_DIR.parent
REPO_ROOT = PKG_ROOT.parents[1]
SCENES_DIR = PKG_ROOT / "scenes"
PROMPTS_DOCS_DIR = REPO_ROOT / "docs" / "experiments" / "prompts"
LEGACY_GODOT_PROMPTS_DIR = PKG_ROOT / "legacy_judges" / "godot" / "prompts"
LEGACY_SKETCH_FILES: dict[str, Path] = {
    "cyber_vault": (
        PKG_ROOT
        / "fixtures"
        / "godot_modality"
        / "modality_ablation"
        / "cond_b_sketch_png"
        / "inputs"
        / "vault_sketch.png"
    ),
    "tingyu_courtyard": (
        PKG_ROOT
        / "fixtures"
        / "godot_modality"
        / "courtyard_ablation"
        / "cond_b_sketch_png"
        / "inputs"
        / "courtyard_sketch.png"
    ),
}
SCENE_IDS: tuple[str, ...] = ("cyber_vault", "tingyu_courtyard")

# 所有输出材料（含 prompt.md、JSON 与基准文档）严禁泄露的禁读路径特征
FORBIDDEN_LEAK_SUBSTRINGS: tuple[str, ...] = (
    "packages/gah_evals/scenes",
    "packages\\gah_evals\\scenes",
    "gah_evals/scenes",
    "gah_evals\\scenes",
    ".scene.json",
    "legacy_judges",
    "fixtures/",
    "fixtures\\",
    "docs/experiments/results",
    "docs\\experiments\\results",
)


def _sha256_file(path: Path) -> str:
    """计算单个文件的 SHA-256 十六进制摘要。"""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _vec_close(a: list[float] | tuple[float, ...], b: list[float] | tuple[float, ...]) -> bool:
    """判断两个三维向量是否在 1e-6 容差内逐分量相等。"""
    return len(a) == len(b) and all(
        math.isclose(float(x), float(y), abs_tol=1e-6) for x, y in zip(a, b)
    )


def _load_scene(scene_id: str) -> SceneSpec:
    """加载仓库内指定场景的引擎无关规格。"""
    return load_scene_spec(SCENES_DIR / f"{scene_id}.scene.json")


def _assert_clean_utf8_lf_no_tilde(path: Path) -> str:
    """断言文件为 UTF-8 无 BOM、纯 LF 换行、不含裸半角波浪号，并返回解码文本。"""
    raw = path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), f"文件含 UTF-8 BOM：{path}"
    assert b"\r" not in raw, f"文件含 CR/CRLF 换行符：{path}"
    text = raw.decode("utf-8")
    assert "\x7e" not in text, f"文件含裸半角波浪号：{path}"
    return text


def _assert_no_forbidden_paths(text: str, *, label: str, allow_legacy_godot_tscn: bool = False) -> None:
    """断言文本绝不泄露真值规格目录、旧裁判归档、样例目录或实验结果目录路径。"""
    lowered = text.lower()
    for bad in FORBIDDEN_LEAK_SUBSTRINGS:
        assert bad.lower() not in lowered, f"{label} 泄露了禁读路径片段 {bad!r}"
    if not allow_legacy_godot_tscn:
        assert "scenes/" not in lowered and "scenes\\" not in lowered, (
            f"{label} 不应包含裸 scenes/ 路径片段"
        )


def test_text_prompt_identical_to_legacy_except_engine_note(tmp_path: Path) -> None:
    """两个场景的 a_text 正文必须与旧 Godot 实验提示词逐字完全相同，仅末尾追加引擎坐标说明与统一 5 项清单。"""
    for scene_id in SCENE_IDS:
        spec = _load_scene(scene_id)
        legacy_text = (LEGACY_GODOT_PROMPTS_DIR / scene_id / "a_text.md").read_text(
            encoding="utf-8"
        )

        # 1. 验证 docs/experiments/prompts/<scene_id>/a_text.md 基准文档主体与旧原文逐字一致
        canonical_doc = PROMPTS_DOCS_DIR / scene_id / "a_text.md"
        assert canonical_doc.is_file(), f"缺少基准提示词文档：{canonical_doc}"
        canonical_text = _assert_clean_utf8_lf_no_tilde(canonical_doc)
        assert extract_prompt_body(canonical_text) == legacy_text
        assert canonical_text.split(ENGINE_NOTE_MARKER, 1)[0].rstrip("\n") == legacy_text

        # 2. 验证 UE 与 Godot 两个引擎的 prepare_condition_inputs 输出
        ue_dir = tmp_path / scene_id / "ue_a_text"
        godot_dir = tmp_path / scene_id / "godot_a_text"
        ue_files = prepare_condition_inputs(
            spec,
            condition="a_text",
            engine="ue",
            out_dir=ue_dir,
        )
        godot_files = prepare_condition_inputs(
            spec,
            condition="a_text",
            engine="godot",
            out_dir=godot_dir,
        )

        assert set(ue_files.keys()) == {"prompt"}
        assert set(godot_files.keys()) == {"prompt"}
        assert ue_files["prompt"] == ue_dir / "prompt.md"
        assert godot_files["prompt"] == godot_dir / "prompt.md"

        ue_text = _assert_clean_utf8_lf_no_tilde(ue_files["prompt"])
        godot_text = _assert_clean_utf8_lf_no_tilde(godot_files["prompt"])

        # 去掉末尾引擎坐标说明与统一 5 项清单区块后，正文与旧原文逐字完全相同
        assert extract_prompt_body(ue_text) == legacy_text
        assert extract_prompt_body(godot_text) == legacy_text
        assert ue_text.split(ENGINE_NOTE_MARKER, 1)[0].rstrip("\n") == legacy_text
        assert godot_text.split(ENGINE_NOTE_MARKER, 1)[0].rstrip("\n") == legacy_text

        # 末尾引擎坐标约定说明核验
        ue_tail = ue_text.split(ENGINE_NOTE_MARKER, 1)[1]
        godot_tail = godot_text.split(ENGINE_NOTE_MARKER, 1)[1]
        assert "1 单位 = 1 厘米，X 前、Y 右、Z 上" in ue_tail
        assert "1 单位 = 1 米，+X 右、+Y 上、-Z 前" in godot_tail
        # 追加内容自身也不得出现任何裸 scenes/ 或禁读路径
        _assert_no_forbidden_paths(ue_tail, label=f"{scene_id}/ue/a_text 追加区块")
        _assert_no_forbidden_paths(godot_tail, label=f"{scene_id}/godot/a_text 追加区块")


def test_sketch_file_is_byte_identical_across_engines(tmp_path: Path) -> None:
    """两场景在 UE 与 Godot 下生成的 b_sketch_png 草图必须与旧实验草图三者 SHA-256 逐字节一致。"""
    for scene_id in SCENE_IDS:
        spec = _load_scene(scene_id)
        legacy_png = LEGACY_SKETCH_FILES[scene_id]
        assert legacy_png.is_file(), f"缺少旧实验草图参考文件：{legacy_png}"
        expected_sha = _sha256_file(legacy_png)
        expected_bytes = legacy_png.read_bytes()

        ue_out = prepare_condition_inputs(
            spec,
            condition="b_sketch_png",
            engine="ue",
            out_dir=tmp_path / scene_id / "ue_b",
        )
        godot_out = prepare_condition_inputs(
            spec,
            condition="b_sketch_png",
            engine="godot",
            out_dir=tmp_path / scene_id / "godot_b",
        )

        assert set(ue_out.keys()) == {"prompt", "sketch"}
        assert set(godot_out.keys()) == {"prompt", "sketch"}
        assert ue_out["sketch"].name == f"{scene_id}_sketch.png"
        assert godot_out["sketch"].name == f"{scene_id}_sketch.png"

        assert _sha256_file(ue_out["sketch"]) == expected_sha
        assert _sha256_file(godot_out["sketch"]) == expected_sha
        assert ue_out["sketch"].read_bytes() == expected_bytes
        assert godot_out["sketch"].read_bytes() == expected_bytes

        # 提示词应指引读取当前目录草图文件名而非旧目录路径
        ue_prompt = _assert_clean_utf8_lf_no_tilde(ue_out["prompt"])
        godot_prompt = _assert_clean_utf8_lf_no_tilde(godot_out["prompt"])
        assert f"{scene_id}_sketch.png" in ue_prompt
        assert f"{scene_id}_sketch.png" in godot_prompt


def test_primitives_converted_to_ue_cm(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """两场景 c_primitives UE 版须严格经 ir_to_ue_* 换算（含非零 origin_cm 叠加），且容差动态来自协议。"""
    protocol = gah_core.protocol.load_refine_protocol()
    expected_tols = protocol["lock_tolerances"]

    for scene_id in SCENE_IDS:
        spec = _load_scene(scene_id)

        # 1. UE 默认 origin_cm = (0, 0, 0)：每个元素坐标严格等于 ir_to_ue_point(el.position_m)
        ue_out = prepare_condition_inputs(
            spec,
            condition="c_primitives",
            engine="ue",
            out_dir=tmp_path / scene_id / "ue_c_default",
        )
        assert set(ue_out.keys()) == {"prompt", "primitives"}
        assert ue_out["primitives"].name == f"{scene_id}_primitives_ue.json"
        ue_doc = json.loads(_assert_clean_utf8_lf_no_tilde(ue_out["primitives"]))
        assert ue_doc["scene_id"] == scene_id
        assert ue_doc["engine"] == "ue"
        assert ue_doc["coordinate_system"]["origin_cm"] == [0.0, 0.0, 0.0]
        assert ue_doc["lock_tolerances"] == expected_tols
        assert len(ue_doc["elements"]) == len(spec.elements)

        for spec_el, out_el in zip(spec.elements, ue_doc["elements"]):
            assert out_el["id"] == spec_el.id
            assert out_el["role"] == spec_el.role
            assert out_el["kind"] == spec_el.kind
            assert out_el["lock"] == spec_el.lock
            assert _vec_close(out_el["location_cm"], ir_to_ue_point(spec_el.position_m))
            assert _vec_close(out_el["extent_cm"], ir_to_ue_extent(spec_el.extent_m))
            assert math.isclose(
                float(out_el["yaw_deg"]),
                ir_to_ue_yaw_deg(spec_el.yaw_deg),
                abs_tol=1e-6,
            )
            assert isinstance(out_el["params"], dict)

        # 核查包含布尔开洞说明的元素提供了换算后的 UE 厘米开洞提示
        by_id = {e["id"]: e for e in ue_doc["elements"]}
        if scene_id == "cyber_vault":
            assert "boolean_ue" in by_id["wall_south_lintel"]
            assert len(by_id["wall_south_lintel"]["boolean_ue"]) == 1
        elif scene_id == "tingyu_courtyard":
            assert "boolean_ue" in by_id["wall_e"]
            assert len(by_id["wall_e"]["boolean_ue"]) == 2

        # 2. UE 非零 origin_cm 叠加验证
        offset = (150.5, 8000.0, -25.0)
        ue_shifted = prepare_condition_inputs(
            spec,
            condition="c_primitives",
            engine="ue",
            out_dir=tmp_path / scene_id / "ue_c_shifted",
            origin_cm=offset,
            prefix="CustomZone",
        )
        shifted_doc = json.loads(_assert_clean_utf8_lf_no_tilde(ue_shifted["primitives"]))
        assert shifted_doc["coordinate_system"]["origin_cm"] == list(offset)
        assert shifted_doc["ue_zone"]["prefix"] == "CustomZone"
        for spec_el, out_el in zip(spec.elements, shifted_doc["elements"]):
            ux, uy, uz = ir_to_ue_point(spec_el.position_m)
            assert _vec_close(
                out_el["location_cm"],
                (ux + offset[0], uy + offset[1], uz + offset[2]),
            )
            assert _vec_close(out_el["extent_cm"], ir_to_ue_extent(spec_el.extent_m))

        # 3. Godot 版保持 IR 右手米制坐标
        godot_out = prepare_condition_inputs(
            spec,
            condition="c_primitives",
            engine="godot",
            out_dir=tmp_path / scene_id / "godot_c",
        )
        assert godot_out["primitives"].name == f"{scene_id}_primitives_godot.json"
        godot_doc = json.loads(_assert_clean_utf8_lf_no_tilde(godot_out["primitives"]))
        assert godot_doc["engine"] == "godot"
        assert len(godot_doc["elements"]) == len(spec.elements)
        for spec_el, out_el in zip(spec.elements, godot_doc["elements"]):
            assert out_el["id"] == spec_el.id
            assert _vec_close(out_el["position_m"], spec_el.position_m)
            assert _vec_close(out_el["extent_m"], spec_el.extent_m)
            assert math.isclose(float(out_el["yaw_deg"]), spec_el.yaw_deg, abs_tol=1e-6)

    # 4. 验证容差从 load_refine_protocol() 动态读取，未硬编码
    def _patched_protocol() -> dict[str, Any]:
        doc = gah_core.protocol.load_refine_protocol()
        doc["lock_tolerances"]["locked_pos_m"] = 0.035
        return doc

    monkeypatch.setattr("gah_evals.modality.conditions.load_refine_protocol", _patched_protocol)
    dyn_out = prepare_condition_inputs(
        _load_scene("cyber_vault"),
        condition="c_primitives",
        engine="ue",
        out_dir=tmp_path / "dynamic_tol_check",
    )
    dyn_doc = json.loads(dyn_out["primitives"].read_text(encoding="utf-8"))
    assert math.isclose(dyn_doc["lock_tolerances"]["locked_pos_m"], 0.035, abs_tol=1e-9)
    assert math.isclose(dyn_doc["lock_tolerances_cm"]["locked_pos_cm"], 3.5, abs_tol=1e-9)


def test_every_condition_includes_checklist(tmp_path: Path) -> None:
    """2 场景 × 4 条件 × 2 引擎 = 16 组合与 8 份基准提示词均须含统一 5 项清单且零禁读路径泄露。"""
    protocol = gah_core.protocol.load_refine_protocol()
    checklist_items = protocol["checklist"]
    expected_ids = [item["id"] for item in checklist_items]
    assert expected_ids == [
        "lookdev_materials",
        "lighting_atmosphere",
        "props_detail",
        "collision_navigation",
        "gameplay_sightlines_hud",
    ]
    canonical_checklist_md = render_refine_checklist_markdown(protocol)

    # 1. 检查全部 8 份 docs/experiments/prompts/<scene_id>/<condition>.md 基准文档
    for scene_id in SCENE_IDS:
        for condition in VALID_CONDITIONS:
            doc_path = PROMPTS_DOCS_DIR / scene_id / f"{condition}.md"
            assert doc_path.is_file(), f"缺少规范提示词文档：{doc_path}"
            text = _assert_clean_utf8_lf_no_tilde(doc_path)
            assert ENGINE_NOTE_MARKER in text
            assert CHECKLIST_MARKER in text
            checklist_tail = text.split(CHECKLIST_MARKER, 1)[1].strip()
            assert checklist_tail == canonical_checklist_md.strip(), (
                f"基准文档 {doc_path} 的 5 项精修清单与 load_refine_protocol() 渲染结果发生漂移"
            )
            for item in checklist_items:
                assert item["id"] in text
                assert item["hard_criteria"]["summary"] in text
            _assert_no_forbidden_paths(
                text,
                label=str(doc_path),
                allow_legacy_godot_tscn=(condition == "a_text"),
            )

    # 2. 检查 2 场景 × 4 条件 × 2 引擎 = 16 组合输出目录全部材料
    combo_count = 0
    for scene_id in SCENE_IDS:
        spec = _load_scene(scene_id)
        for condition in VALID_CONDITIONS:
            for engine in VALID_ENGINES:
                combo_count += 1
                out_dir = tmp_path / f"{scene_id}_{condition}_{engine}"
                outputs = prepare_condition_inputs(
                    spec,
                    condition=condition,
                    engine=engine,
                    out_dir=out_dir,
                )
                assert "prompt" in outputs
                prompt_text = _assert_clean_utf8_lf_no_tilde(outputs["prompt"])
                for item in checklist_items:
                    assert item["id"] in prompt_text
                    assert item["hard_criteria"]["summary"] in prompt_text

                # 审查输出目录下的每一个文本/JSON 文件，确认无任何禁读路径泄露
                for key, path in outputs.items():
                    assert path.is_file()
                    assert path.parent == out_dir
                    if path.suffix.lower() in {".md", ".json"}:
                        content = _assert_clean_utf8_lf_no_tilde(path)
                        _assert_no_forbidden_paths(
                            content,
                            label=f"{scene_id}/{condition}/{engine}/{key}",
                            allow_legacy_godot_tscn=(condition == "a_text" and key == "prompt"),
                        )
    assert combo_count == 16


def test_engine_sync_handoff_lock_groups_and_ue_tags(tmp_path: Path) -> None:
    """d_engine_sync 须输出三级锁分组清单、默认 UE 分区原点/前缀、完整标签规范与硬性保护说明。"""
    expected_defaults: dict[str, tuple[str, list[float], int, int]] = {
        "cyber_vault": ("Vault", [0.0, 0.0, 0.0], 16, 3),
        "tingyu_courtyard": ("Tingyu", [0.0, 8000.0, 0.0], 14, 4),
    }
    for scene_id, (exp_prefix, exp_origin, exp_locked, exp_protected) in expected_defaults.items():
        spec = _load_scene(scene_id)
        ue_dir = tmp_path / scene_id / "ue_d"
        ue_out = prepare_condition_inputs(
            spec,
            condition="d_engine_sync",
            engine="ue",
            out_dir=ue_dir,
        )
        assert set(ue_out.keys()) == {"prompt", "handoff"}
        assert ue_out["handoff"].name == f"{scene_id}_handoff_ue.json"

        handoff = json.loads(_assert_clean_utf8_lf_no_tilde(ue_out["handoff"]))
        assert handoff["scene_id"] == scene_id
        assert handoff["engine"] == "ue"
        assert handoff["counts"]["locked"] == exp_locked
        assert handoff["counts"]["protected"] == exp_protected
        assert handoff["counts"]["editable"] == 0
        assert handoff["counts"]["total"] == len(spec.elements)
        assert len(handoff["groups"]["locked"]) == exp_locked
        assert len(handoff["groups"]["protected"]) == exp_protected
        assert len(handoff["groups"]["editable"]) == 0
        assert len(handoff["locked_baseline"]) == exp_locked + exp_protected

        # UE 默认分区与标签规范核验
        ue_graybox = handoff["ue_graybox"]
        assert ue_graybox["prefix"] == exp_prefix
        assert ue_graybox["origin_cm"] == exp_origin
        tag_conventions = ue_graybox["tag_conventions"]
        assert "UEH_Studio" in tag_conventions
        assert f"UEH_Studio_{exp_prefix}" in tag_conventions
        assert "UEH_Lock_*" in tag_conventions
        assert "UEH_Role_*" in tag_conventions
        assert "UEH_Id_*" in tag_conventions

        # 核验首个 locked 元素的坐标叠加与 5 项标准标签
        first_spec = next(e for e in spec.elements if e.lock == "locked")
        first_entry = handoff["groups"]["locked"][0]
        assert first_entry["id"] == first_spec.id
        assert first_entry["role"] == first_spec.role
        assert first_entry["lock"] == "locked"
        ux, uy, uz = ir_to_ue_point(first_spec.position_m)
        assert _vec_close(
            first_entry["location_cm"],
            (ux + exp_origin[0], uy + exp_origin[1], uz + exp_origin[2]),
        )
        assert first_entry["ue_tags"] == [
            "UEH_Studio",
            f"UEH_Studio_{exp_prefix}",
            f"UEH_Lock_{first_spec.lock}",
            f"UEH_Role_{first_spec.role}",
            f"UEH_Id_{first_spec.id}",
        ]

        # 硬性保护红线说明核验
        assert "locked" in handoff["invariants"]["locked_rule"]
        assert "protected" in handoff["invariants"]["protected_rule"]
        assert "editable" in handoff["invariants"]["editable_rule"]

        # 重复调用输出逐字节确定性
        ue_dir_2 = tmp_path / scene_id / "ue_d_repeat"
        ue_out_2 = prepare_condition_inputs(
            spec,
            condition="d_engine_sync",
            engine="ue",
            out_dir=ue_dir_2,
        )
        assert ue_out["handoff"].read_bytes() == ue_out_2["handoff"].read_bytes()
        assert ue_out["prompt"].read_bytes() == ue_out_2["prompt"].read_bytes()

        # Godot 侧 handoff 同样完整分组且为米制
        godot_out = prepare_condition_inputs(
            spec,
            condition="d_engine_sync",
            engine="godot",
            out_dir=tmp_path / scene_id / "godot_d",
        )
        g_handoff = json.loads(_assert_clean_utf8_lf_no_tilde(godot_out["handoff"]))
        assert g_handoff["engine"] == "godot"
        assert len(g_handoff["groups"]["locked"]) == exp_locked
        assert len(g_handoff["groups"]["protected"]) == exp_protected
        assert _vec_close(g_handoff["groups"]["locked"][0]["position_m"], first_spec.position_m)


def test_prepare_cli_end_to_end_and_lazy_exports(tmp_path: Path) -> None:
    """`python -m gah_evals.modality prepare` 命令行与 PEP 562 延迟导出必须端到端可用。"""
    # 1. PEP 562 延迟导出验证
    assert "prepare_condition_inputs" in modality_pkg.__all__
    assert modality_pkg.prepare_condition_inputs is prepare_condition_inputs

    # 2. 进程内 CLI 测试（c_primitives + 自定义 origin_cm 与 prefix）
    out_dir_c = tmp_path / "cli_c"
    rc = modality_cli_main(
        [
            "prepare",
            "--scene",
            str(SCENES_DIR / "cyber_vault.scene.json"),
            "--condition",
            "c_primitives",
            "--engine",
            "ue",
            "--out-dir",
            str(out_dir_c),
            "--origin-cm",
            "100",
            "200",
            "0",
            "--prefix",
            "VaultCli",
        ]
    )
    assert rc == 0
    assert (out_dir_c / "prompt.md").is_file()
    prim_file = out_dir_c / "cyber_vault_primitives_ue.json"
    assert prim_file.is_file()
    prim_doc = json.loads(prim_file.read_text(encoding="utf-8"))
    assert prim_doc["coordinate_system"]["origin_cm"] == [100.0, 200.0, 0.0]
    assert prim_doc["ue_zone"]["prefix"] == "VaultCli"

    # 3. 真实子进程 `python -m gah_evals.modality prepare` 端到端测试（d_engine_sync 默认参数）
    # 仅设置 gah_evals/src 到 PYTHONPATH，顺带验证 __main__._ensure_monorepo_sibling_paths 自动挂载兄弟包
    out_dir_d = tmp_path / "cli_d_subprocess"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(PKG_ROOT / "src")
    cmd = [
        sys.executable,
        "-m",
        "gah_evals.modality",
        "prepare",
        "--scene",
        str(SCENES_DIR / "tingyu_courtyard.scene.json"),
        "--condition",
        "d_engine_sync",
        "--engine",
        "ue",
        "--out-dir",
        str(out_dir_d),
    ]
    proc = subprocess.run(
        cmd,
        cwd=str(PKG_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, f"CLI 执行失败：{proc.stderr}"
    assert proc.stderr == ""
    mapping = json.loads(proc.stdout)
    assert set(mapping.keys()) == {"prompt", "handoff"}
    assert Path(mapping["prompt"]).is_file()
    assert Path(mapping["handoff"]).is_file()
    handoff = json.loads(Path(mapping["handoff"]).read_text(encoding="utf-8"))
    assert handoff["ue_graybox"]["prefix"] == "Tingyu"
    assert handoff["ue_graybox"]["origin_cm"] == [0.0, 8000.0, 0.0]


def test_invalid_condition_or_engine_raises_value_error(tmp_path: Path) -> None:
    """非法 condition、非法 engine 或非法 origin_cm 必须显式抛出 ValueError。"""
    spec = _load_scene("cyber_vault")
    with pytest.raises(ValueError):
        prepare_condition_inputs(
            spec,
            condition="e_unknown",  # type: ignore[arg-type]
            engine="ue",
            out_dir=tmp_path / "bad_cond",
        )
    with pytest.raises(ValueError):
        prepare_condition_inputs(
            spec,
            condition="a_text",
            engine="unity",  # type: ignore[arg-type]
            out_dir=tmp_path / "bad_eng",
        )
    with pytest.raises(ValueError):
        prepare_condition_inputs(
            spec,
            condition="c_primitives",
            engine="ue",
            out_dir=tmp_path / "bad_origin",
            origin_cm=(float("nan"), 0.0, 0.0),
        )

    # 自定义场景含 editable 元素时，handoff 也应正确归入 editable 分组
    custom_spec = SceneSpec(
        scene_id="custom_demo",
        title="自定义示例场景",
        elements=[
            ElementSpec(
                id="wall_1",
                role="structure",
                kind="box",
                lock="locked",
                position_m=(0.0, 1.5, -3.0),
                extent_m=(6.0, 3.0, 0.4),
            ),
            ElementSpec(
                id="lamp_1",
                role="prop",
                kind="box",
                lock="editable",
                position_m=(1.0, 0.5, 0.0),
                extent_m=(0.4, 1.0, 0.4),
            ),
        ],
        landmark_ids=["wall_1"],
        ray_checks=[],
        zones=[],
    )
    custom_out = prepare_condition_inputs(
        custom_spec,
        condition="d_engine_sync",
        engine="ue",
        out_dir=tmp_path / "custom_d",
    )
    custom_handoff = json.loads(custom_out["handoff"].read_text(encoding="utf-8"))
    assert custom_handoff["counts"] == {"total": 2, "locked": 1, "protected": 0, "editable": 1}
    assert custom_handoff["groups"]["editable"][0]["id"] == "lamp_1"


def test_conditions_module_never_imports_legacy_judges() -> None:
    """业务模块源码严禁以任何形式 import legacy_judges，且源码与测试均为纯 LF 无 BOM 无裸波浪号。"""
    src_dir = PKG_ROOT / "src" / "gah_evals" / "modality"
    for filename in ("conditions.py", "__init__.py", "__main__.py"):
        file_path = src_dir / filename
        source = _assert_clean_utf8_lf_no_tilde(file_path)
        tree = ast.parse(source, filename=filename)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "legacy_judges" not in alias.name
            elif isinstance(node, ast.ImportFrom):
                assert "legacy_judges" not in (node.module or "")
        assert "legacy_judges" not in source
    _assert_clean_utf8_lf_no_tilde(Path(__file__).resolve())
