"""UE 5.8.4 (Python 3.11.8) 编辑器/无头运行时载荷库。

严格遵循 UE 5.8 现代子系统接口（EditorActorSubsystem / LevelEditorSubsystem /
EditorAssetLibrary / UnrealEditorSubsystem），绝不调用已废弃 API。
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any


def ping_state() -> dict[str, Any]:
    """探测 UE 5.8.4 运行时与四大核心子系统可用性。"""
    import unreal

    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    level_sub = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    world = level_sub.get_current_level() if level_sub else None
    actors = actor_sub.get_all_level_actors() if actor_sub else []
    return {
        "ok": True,
        "python_version": sys.version.split()[0],
        "engine_version": str(unreal.SystemLibrary.get_engine_version()),
        "open_level": str(world.get_path_name()) if world else "",
        "actor_count": len(actors),
        "subsystems": {
            "EditorActorSubsystem": actor_sub is not None,
            "LevelEditorSubsystem": level_sub is not None,
        },
    }


def read_property(object_path: str, property_name: str) -> Any:
    """读取 UObject / Actor 属性并转换为可 JSON 序列化格式。"""
    import unreal

    obj = unreal.find_object(None, object_path)
    if obj is None:
        raise RuntimeError(f"Object not found: {object_path}")
    val = obj.get_editor_property(property_name)
    if hasattr(val, "x") and hasattr(val, "y") and hasattr(val, "z"):
        return [float(val.x), float(val.y), float(val.z)]
    if hasattr(val, "pitch") and hasattr(val, "yaw") and hasattr(val, "roll"):
        return [float(val.pitch), float(val.yaw), float(val.roll)]
    return val


def _normalize_vec3(raw: Any, *, is_rot: bool = False) -> tuple[float, float, float] | None:
    if isinstance(raw, (list, tuple)) and len(raw) == 3:
        return (float(raw[0]), float(raw[1]), float(raw[2]))
    if isinstance(raw, dict):
        low = {str(k).lower(): v for k, v in raw.items()}
        if is_rot and all(k in low for k in ("pitch", "yaw", "roll")):
            return (float(low["pitch"]), float(low["yaw"]), float(low["roll"]))
        if all(k in low for k in ("x", "y", "z")):
            return (float(low["x"]), float(low["y"]), float(low["z"]))
    return None


def write_property_tx(
    object_path: str,
    property_name: str,
    value: Any,
    label: str = "UEHarnessWrite",
) -> dict[str, Any]:
    """在 ScopedEditorTransaction + modify() 保护下写入属性并立即回读。"""
    import unreal

    obj = unreal.find_object(None, object_path)
    if obj is None:
        raise RuntimeError(f"Object not found: {object_path}")
    before = read_property(object_path, property_name)
    with unreal.ScopedEditorTransaction(label):
        obj.modify()
        vec3 = _normalize_vec3(value, is_rot=(property_name == "RelativeRotation"))
        if property_name == "RelativeLocation" and vec3 is not None:
            obj.set_actor_location(
                unreal.Vector(x=vec3[0], y=vec3[1], z=vec3[2]),
                False,
                False,
            )
        elif property_name == "RelativeRotation" and vec3 is not None:
            obj.set_actor_rotation(
                unreal.Rotator(pitch=vec3[0], yaw=vec3[1], roll=vec3[2]),
                False,
            )
        elif property_name == "RelativeScale3D" and vec3 is not None:
            obj.set_editor_property(
                property_name, unreal.Vector(x=vec3[0], y=vec3[1], z=vec3[2])
            )
        else:
            obj.set_editor_property(property_name, value)
    after = read_property(object_path, property_name)
    return {
        "ok": True,
        "object_path": object_path,
        "property_name": property_name,
        "before": before,
        "after": after,
    }


def save_assets(asset_paths: list[str]) -> dict[str, Any]:
    """显式持久化保存资产包列表。"""
    import unreal

    saved: list[str] = []
    failed: list[str] = []
    for path in asset_paths:
        if unreal.EditorAssetLibrary.save_asset(path, only_if_is_dirty=False):
            saved.append(path)
        else:
            failed.append(path)
    return {"ok": len(failed) == 0, "saved_paths": saved, "failed_paths": failed}


def save_current_level() -> dict[str, Any]:
    """显式保存当前关卡。"""
    import unreal

    level_sub = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    ok = bool(level_sub.save_current_level()) if level_sub else False
    return {"ok": ok}


def query_source_control(paths: list[str]) -> dict[str, Any]:
    """查询资产与 OFPA 文件 Source Control 状态。"""
    import unreal

    states: dict[str, dict[str, Any]] = {}
    for p in paths:
        st = unreal.SourceControl.query_file_state(p, silent=True)
        if st is None:
            states[p] = {
                "is_valid": False,
                "is_checked_out": False,
                "is_checked_out_other": False,
                "other_checked_out_user": None,
                "is_added": False,
                "is_dirty": False,
            }
        else:
            is_other = bool(getattr(st, "is_checked_out_other", False))
            other_user = getattr(st, "other_user_checked_out", None)
            states[p] = {
                "is_valid": bool(getattr(st, "is_valid", False)),
                "is_checked_out": bool(getattr(st, "is_checked_out", False)),
                "is_checked_out_other": is_other,
                "other_checked_out_user": str(other_user) if (is_other and other_user) else None,
                "is_added": bool(getattr(st, "is_added", False)),
                "is_dirty": bool(getattr(st, "is_modified", False)),
            }
    return {"ok": True, "states": states}


def checkout_or_add(paths: list[str]) -> dict[str, Any]:
    """先检查他锁再检出已有资产或标记新增资产。"""
    import unreal

    checked_out: list[str] = []
    failed: dict[str, str] = {}
    for p in paths:
        st = unreal.SourceControl.query_file_state(p, silent=True)
        if st is not None and bool(getattr(st, "is_valid", False)) and bool(getattr(st, "is_checked_out_other", False)):
            other_user = getattr(st, "other_user_checked_out", None) or "unknown"
            failed[p] = f"checked_out_other:{other_user}"
            continue
        if unreal.SourceControl.check_out_or_add_file(p, silent=True):
            checked_out.append(p)
        else:
            failed[p] = "checkout_failed"
    return {
        "ok": len(failed) == 0,
        "checked_out_paths": checked_out,
        "failed": failed,
    }


def serialize_blueprint(
    asset_path: str, depth: str = "Standard", max_nodes: int = 5000
) -> dict[str, Any]:
    """在 UE 内按 4 级深度和 5,000 节点上限序列化蓝图。"""
    import unreal

    valid_depths = ("Minimal", "Standard", "Extended", "Complete")
    if depth not in valid_depths:
        raise ValueError(f"Invalid depth {depth!r}; expected one of {valid_depths}")
    if isinstance(max_nodes, bool) or not isinstance(max_nodes, int) or max_nodes < 1:
        raise ValueError(f"max_nodes must be a positive integer, got {max_nodes!r}.")
    cap = min(max_nodes, 5000)
    bp = unreal.EditorAssetLibrary.load_asset(asset_path)
    nodes: list[dict[str, Any]] = []
    if bp is not None and hasattr(bp, "ubergraph_pages"):
        for page in list(bp.get_editor_property("ubergraph_pages") or []):
            for node in list(getattr(page, "nodes", []) or []):
                nodes.append(
                    {
                        "id": str(node.get_name()),
                        "type": str(node.get_class().get_name()),
                        "graph": str(page.get_name()),
                    }
                )
    total = len(nodes)
    truncated = total > cap
    return {
        "asset_path": asset_path,
        "depth": depth,
        "total_nodes": total,
        "returned_nodes": len(nodes[:cap]),
        "truncated": truncated,
        "nodes": nodes[:cap],
    }


def capture_offscreen_screenshot(output_path: str) -> dict[str, Any]:
    """使用 slate pre-tick 回调完成 Tick 同步后截取高分辨率截图（需 -RenderOffScreen）。"""
    import unreal

    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    state = {"captured": False}

    def _on_pre_tick(_delta: float) -> None:
        if state["captured"]:
            return
        state["captured"] = True
        unreal.AutomationLibrary.take_high_res_screenshot(1280, 720, str(target))

    handle = unreal.register_slate_pre_tick_callback(_on_pre_tick)
    return {
        "ok": True,
        "output_path": str(target),
        "callback_registered": handle is not None,
    }


def write_json_result(output_file: str | Path, payload: dict[str, Any]) -> None:
    path = Path(output_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, default=str), encoding="utf-8")
