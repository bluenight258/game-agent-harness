"""实验组 (c)：Studio 结构图元白盒（locked）→ AI 锁定精修（With Harness）Zone C 闭环编排脚本。

约束：仅操作 Zone C（原点 [0, 15000, 0]，前缀 ExpC_StudioLock）；不动其他分区、不动 locked 结构件、
不生成全局灯光、不保存 .umap/.uasset；全程复用 compile_studio_bundle 与 ue_refine_cli.py。
"""

from __future__ import annotations

import copy
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

HARNESS_ROOT = Path(__file__).resolve().parents[5] / "gah_ue"
CORE_SRC = HARNESS_ROOT.parent / "gah_core" / "src"
sys.path.insert(0, str(CORE_SRC))
SRC_DIR = HARNESS_ROOT / "src"
REFINE_CLI = HARNESS_ROOT / "Scripts" / "ue_refine_cli.py"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ue_harness.adapters.rc_python_translator import PYTHON_LIB_OBJECT_PATH  # noqa: E402
from ue_harness.adapters.ue5_live_bridge import UE5LiveBridgeAdapter  # noqa: E402
from ue_harness.gateway.schema_validator import SchemaValidator  # noqa: E402
from ue_harness.models import SchemaValidationError, ToolCallRequest  # noqa: E402
from ue_harness.workbench.studio import compile_studio_bundle  # noqa: E402

OUT_DIR = Path(__file__).resolve().parent
SKETCH_PATH = OUT_DIR.parent / "agent_c_input_sketch.json"
PREFIX = "ExpC_StudioLock"
STUDIO_TAG = f"UEH_Studio_{PREFIX}"
ORIGIN_CM = [0.0, 15000.0, 0.0]
ORIGIN_STR = "0,15000,0"
ZONE_X_MAX, ZONE_Y_MIN, ZONE_Y_MAX = 1800.0, 13200.0, 16800.0
RC_PORT = 30010


def adapt_sketch_for_studio(raw: dict[str, Any]) -> dict[str, Any]:
    """将工坊草图 JSON 适配为 Studio normalize_sketch_document 规范并注入 Zone C 原点。"""
    doc = copy.deepcopy(raw)
    doc["origin_cm"] = list(ORIGIN_CM)
    doc["grid_cm"] = int(round(float(doc.get("grid_cm", 50))))
    bounds = doc.get("bounds_cm")
    if isinstance(bounds, (list, tuple)) and len(bounds) == 4:
        doc.setdefault("world_width_cm", abs(float(bounds[2]) - float(bounds[0])))
        doc.setdefault("world_depth_cm", abs(float(bounds[3]) - float(bounds[1])))

    for prim in doc.get("primitives", []):
        kind = prim.get("kind")
        if kind == "stair" and "x" not in prim and all(k in prim for k in ("x1", "y1", "x2", "y2")):
            x1, y1, x2, y2 = float(prim["x1"]), float(prim["y1"]), float(prim["x2"]), float(prim["y2"])
            vx, vy = x2 - x1, y2 - y1
            prim.update(
                style=str(prim.get("style") or "straight"),
                x=(x1 + x2) * 0.5,
                y=(y1 + y2) * 0.5,
                depth_cm=max(80.0, round(math.hypot(vx, vy), 2)),
                angle_deg=round(math.degrees(math.atan2(vx, vy)), 2),
            )
        elif kind == "opening":
            if "has_railing" not in prim and "railing" in prim:
                prim["has_railing"] = bool(prim["railing"])
            # 楼梯井位于东南角，默认朝西侧 2F 露台主平面留出通行口
            prim.setdefault("open_side", "west")
        elif kind == "spawn" and "yaw_deg" not in prim and "angle_deg" in prim:
            prim["yaw_deg"] = float(prim["angle_deg"])

    zones: list[dict[str, Any]] = []
    for zone in doc.get("zones", []):
        z = dict(zone)
        if "x" not in z and all(k in z for k in ("x1", "y1", "x2", "y2")):
            x1, y1, x2, y2 = float(z["x1"]), float(z["y1"]), float(z["x2"]), float(z["y2"])
            z.update(x=min(x1, x2), y=min(y1, y2), w=abs(x2 - x1), h=abs(y2 - y1))
        zones.append(z)
    doc["zones"] = zones
    return doc


def _assert_bounds_in_zone_c(bounds_cm: dict[str, Any] | None) -> None:
    """防越界校验：确保白盒世界包围盒严格位于 Zone C 内。"""
    if not isinstance(bounds_cm, dict):
        return
    bmin, bmax = bounds_cm.get("min") or [0, 0, 0], bounds_cm.get("max") or [0, 0, 0]
    if abs(float(bmin[0])) > ZONE_X_MAX or abs(float(bmax[0])) > ZONE_X_MAX:
        raise RuntimeError(f"Zone C X 越界保护触发：{bounds_cm}")
    if float(bmin[1]) < ZONE_Y_MIN or float(bmax[1]) > ZONE_Y_MAX:
        raise RuntimeError(f"Zone C Y 越界保护触发：{bounds_cm}")


def _exec_ue_python(bridge: UE5LiveBridgeAdapter, script: str, *, marker: str, timeout_s: float = 60.0) -> dict[str, Any]:
    """L1 AST 预检后经 UE 5.8 Remote Control 30010 执行并提取标记 JSON。"""
    try:
        SchemaValidator(strict_registry=False).validate(
            ToolCallRequest(
                call_id="zone_c_ast_guard",
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": script},
            )
        )
    except SchemaValidationError as exc:
        raise RuntimeError(f"L1 AST 校验拒绝脚本：{exc}") from exc

    raw = bridge._rc_put(
        "/remote/object/call",
        {
            "objectPath": PYTHON_LIB_OBJECT_PATH,
            "functionName": "ExecutePythonCommandEx",
            "parameters": {
                "PythonCommand": script,
                "ExecutionMode": "ExecuteFile",
                "FileExecutionScope": "Private",
            },
            "generateTransaction": False,
        },
        timeout_s=timeout_s,
    )
    if not isinstance(raw, dict) or raw.get("ReturnValue") is False:
        raise RuntimeError(f"UE Python 执行失败：{json.dumps(raw, ensure_ascii=False)[:1200]}")
    for row in reversed(raw.get("LogOutput") or []):
        out = str(row.get("Output") or "")
        if marker in out:
            return json.loads(out.split(marker, 1)[1].strip())
    raise RuntimeError(f"未在 UE 日志中找到标记 {marker}：{json.dumps(raw, ensure_ascii=False)[:1200]}")


def _build_zone_c_cleanup_script() -> str:
    """构造严格限定在 Zone C 内的幂等清理脚本（不动其他分区、不保存关卡）。"""
    return f'''import json
import unreal
_actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
_removed = 0
with unreal.ScopedEditorTransaction("UEH Zone C Clean: {PREFIX}"):
    for _a in list(_actor_sub.get_all_level_actors() or []):
        if _a is None:
            continue
        _loc = _a.get_actor_location()
        if abs(float(_loc.x)) > {ZONE_X_MAX} or not ({ZONE_Y_MIN} <= float(_loc.y) <= {ZONE_Y_MAX}):
            continue
        _tags = set(str(t) for t in (getattr(_a, "tags", None) or []))
        if "{STUDIO_TAG}" in _tags or str(_a.get_actor_label()).startswith("{PREFIX}"):
            if _actor_sub.destroy_actor(_a):
                _removed += 1
print("UEH_ZONE_C_CLEAN:" + json.dumps({{"ok": True, "removed_count": _removed}}, ensure_ascii=False))
'''


def _run_refine_cli(subcmd: str, extra_args: list[str], *, out_file: Path) -> dict[str, Any]:
    """调用 ue_refine_cli.py 子命令并返回落盘 JSON。"""
    cmd = [sys.executable, str(REFINE_CLI), subcmd, *extra_args, "--rc-port", str(RC_PORT), "--out", str(out_file)]
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(CORE_SRC), env.get("PYTHONPATH")]))
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
    if proc.returncode != 0:
        raise RuntimeError(f"ue_refine_cli.py {subcmd} 失败 (rc={proc.returncode})\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return json.loads(out_file.read_text(encoding="utf-8")) if out_file.is_file() else json.loads(proc.stdout.strip())


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    # 1. 读取草图规范并用 Studio 编译器直出经 L1 AST 校验的 UE 5.8 白盒脚本
    studio_sketch = adapt_sketch_for_studio(json.loads(SKETCH_PATH.read_text(encoding="utf-8")))
    bundle = compile_studio_bundle(
        {
            "recipe_id": "sketch_blockout",
            "params": {
                "prefix": PREFIX,
                "origin_x": ORIGIN_CM[0],
                "origin_y": ORIGIN_CM[1],
                "origin_z": ORIGIN_CM[2],
                "clean_previous": False,
                "floor_enabled": True,
                "floor_scope": "all",
                "spawn_custom_placeholders": True,
            },
            "sketch": studio_sketch,
        }
    )
    if not bundle.get("ast_check", {}).get("passed") or bundle.get("save_after_write"):
        raise RuntimeError(f"Studio 编译安全校验未通过：ast={bundle.get('ast_check')}, save={bundle.get('save_after_write')}")
    _assert_bounds_in_zone_c(bundle.get("bounds_cm"))

    # 2. 幂等清理 Zone C 旧对象并实机落地 Studio 白盒
    bridge = UE5LiveBridgeAdapter(rc_port=RC_PORT, timeout_s=60.0)
    clean_res = _exec_ue_python(bridge, _build_zone_c_cleanup_script(), marker="UEH_ZONE_C_CLEAN:", timeout_s=45.0)
    blockout_res = _exec_ue_python(bridge, bundle["python_code"], marker="UEH_STUDIO_RESULT:", timeout_s=60.0)

    # 3. 落盘三级结构锁清单并就地写入 UEH_Lock_* 标签
    manifest_path = OUT_DIR / "lock_manifest.json"
    manifest = _run_refine_cli(
        "lock-snapshot",
        ["--origin", ORIGIN_STR, "--prefix", PREFIX, "--source-mode", "studio_blockout", "--no-untagged", "--stamp-tags"],
        out_file=manifest_path,
    )

    # 4. 执行零贴图程序化 Lookdev 材质 + 原地语义道具细化 + 分层冷暖局部布光
    lookdev_path = OUT_DIR / "lookdev_report.json"
    lookdev_res = _run_refine_cli("apply-lookdev", ["--origin", ORIGIN_STR, "--prefix", PREFIX, "--no-untagged"], out_file=lookdev_path)

    # 5. 验证锁定几何 0% 篡改
    verify_path = OUT_DIR / "verify_report.json"
    verify_res = _run_refine_cli("verify-lock", ["--manifest", str(manifest_path), "--no-untagged"], out_file=verify_path)
    if not verify_res.get("passed") or float(verify_res.get("locked_violation_rate_pct", 100.0)) != 0.0:
        raise RuntimeError(f"结构锁校验未达 0% 篡改标准：{verify_res}")

    # 6. 执行 5 项 QA 审计并打印汇总 JSON
    qa_path = OUT_DIR / "qa_report.json"
    qa_res = _run_refine_cli("qa-audit", ["--origin", ORIGIN_STR, "--prefix", PREFIX, "--no-untagged"], out_file=qa_path)

    summary = {
        "ok": True,
        "zone": "Zone C",
        "origin_cm": ORIGIN_CM,
        "prefix": PREFIX,
        "step1_compile": {
            "estimated_actor_count": bundle["estimated_actor_count"],
            "ast_passed": bundle["ast_check"]["passed"],
            "save_after_write": bundle["save_after_write"],
            "bounds_cm": bundle["bounds_cm"],
            "warnings": bundle["warnings"],
        },
        "step2_deploy": {
            "cleaned_old_zone_c": clean_res.get("removed_count", 0),
            "created_count": blockout_res.get("created_count", 0),
        },
        "step3_lock_snapshot": {
            "counts_by_tier": manifest.get("counts_by_tier"),
            "stamped_count": manifest.get("stamped_count"),
            "out": str(manifest_path),
        },
        "step4_lookdev": {
            "material_modes": lookdev_res.get("material_modes"),
            "materials_applied": lookdev_res.get("materials_applied"),
            "locked_material_upgraded": lookdev_res.get("locked_material_upgraded"),
            "protected_detailed": lookdev_res.get("protected_detailed"),
            "details_spawned": lookdev_res.get("details_spawned"),
            "lights_spawned": lookdev_res.get("lights_spawned"),
            "out": str(lookdev_path),
        },
        "step5_verify_lock": {
            "passed": verify_res.get("passed"),
            "locked_total": verify_res.get("locked_total"),
            "locked_intact": verify_res.get("locked_intact"),
            "locked_violation_rate_pct": verify_res.get("locked_violation_rate_pct"),
            "locked_pos_rmse_cm": verify_res.get("locked_pos_rmse_cm"),
            "protected_preserved_rate_pct": verify_res.get("protected_preserved_rate_pct"),
            "out": str(verify_path),
        },
        "step6_qa_audit": {"score": qa_res.get("score"), "out": str(qa_path)},
    }
    (OUT_DIR / "zone_c_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
