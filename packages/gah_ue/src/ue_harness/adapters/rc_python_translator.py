"""UE 5.8.4 Remote Control HTTP (`30010`) -> PythonScriptLibrary 规范工具翻译层。

当 UE 5.8 原生 MCP (`8000`) 未开启（默认 `bAutoStartServer=False`）时，将核心规范工具
安全翻译为现代 UE 5.8 子系统 Python 脚本（`EditorActorSubsystem` / `LevelEditorSubsystem` /
`EditorAssetLibrary` / `ScopedEditorTransaction`），通过 `PUT /remote/object/call`
在编辑器 Game Thread 串行执行并回读属性。严禁使用已废弃的旧关卡静态库。
"""

from __future__ import annotations

import base64
import json
from typing import Any

RESULT_SENTINEL = "__UEH_RC_JSON__:"
PYTHON_LIB_OBJECT_PATH = "/Script/PythonScriptPlugin.Default__PythonScriptLibrary"

SUPPORTED_RC_ACTIONS = frozenset(
    {
        "get_scene_info",
        "execute_python",
        "spawn_actor",
        "set_actor_location",
        "set_actor_rotation",
        "set_actor_scale",
        "set_actor_property",
        "batch_spawn_static_meshes",
        "set_light_intensity",
        "save_assets",
        "save_current_level",
        "find_assets",
        "capture_screenshot",
        "capture_viewport_screenshot",
        "begin_transaction",
        "commit_transaction",
        "undo_transaction",
        "read_actor_property",
    }
)


def build_rc_python_script(action: str, params: dict[str, Any]) -> str | None:
    """将规范工具调用编码为自包含的 UE 5.8 Python 脚本；不支持的动作返回 None。"""
    if action not in SUPPORTED_RC_ACTIONS:
        return None
    payload_b64 = base64.b64encode(
        json.dumps({"action": action, "params": params}, ensure_ascii=False).encode("utf-8")
    ).decode("ascii")

    return f'''
import base64, gc, json, traceback
import unreal

_SENTINEL = {RESULT_SENTINEL!r}
_REQ = json.loads(base64.b64decode({payload_b64!r}).decode("utf-8"))
_ACTION = _REQ["action"]
_P = _REQ.get("params") or {{}}

def _emit(obj):
    unreal.log(_SENTINEL + json.dumps(obj, ensure_ascii=False, default=str))

def _vec3(raw, default=(0.0, 0.0, 0.0)):
    if isinstance(raw, (list, tuple)) and len(raw) == 3:
        return (float(raw[0]), float(raw[1]), float(raw[2]))
    if isinstance(raw, dict):
        low = {{str(k).lower(): v for k, v in raw.items()}}
        if all(k in low for k in ("x", "y", "z")):
            return (float(low["x"]), float(low["y"]), float(low["z"]))
        if all(k in low for k in ("pitch", "yaw", "roll")):
            return (float(low["pitch"]), float(low["yaw"]), float(low["roll"]))
    return default

def _to_json_val(val):
    if hasattr(val, "x") and hasattr(val, "y") and hasattr(val, "z"):
        return [round(float(val.x), 4), round(float(val.y), 4), round(float(val.z), 4)]
    if hasattr(val, "pitch") and hasattr(val, "yaw") and hasattr(val, "roll"):
        return [round(float(val.pitch), 4), round(float(val.yaw), 4), round(float(val.roll), 4)]
    if isinstance(val, (bool, int, float, str)) or val is None:
        return val
    return str(val)

def _find_actor(ref_str):
    if not ref_str:
        return None
    obj = unreal.find_object(None, ref_str)
    if obj is not None:
        return obj
    sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    for a in sub.get_all_level_actors():
        if a is None:
            continue
        if a.get_path_name() == ref_str or a.get_actor_label() == ref_str or a.get_name() == ref_str:
            return a
    return None

def _read_prop(actor, prop_name):
    if prop_name == "RelativeLocation":
        return _to_json_val(actor.get_actor_location())
    if prop_name == "RelativeRotation":
        return _to_json_val(actor.get_actor_rotation())
    if prop_name == "RelativeScale3D":
        return _to_json_val(actor.get_actor_scale3d())
    try:
        return _to_json_val(actor.get_editor_property(prop_name))
    except Exception:
        rc = actor.get_editor_property("root_component") if hasattr(actor, "get_editor_property") else None
        if rc is not None:
            return _to_json_val(rc.get_editor_property(prop_name))
        raise

try:
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    level_sub = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    editor_sub = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)

    if _ACTION == "get_scene_info":
        lvl = level_sub.get_current_level() if level_sub else None
        actors = [a for a in (actor_sub.get_all_level_actors() if actor_sub else []) if a is not None]
        sample = [
            {{
                "label": a.get_actor_label(),
                "class": a.get_class().get_name(),
                "path": a.get_path_name(),
                "location": _to_json_val(a.get_actor_location()),
            }}
            for a in actors[:80]
        ]
        _emit({{
            "ok": True,
            "success": True,
            "engine_version": str(unreal.SystemLibrary.get_engine_version()),
            "level": str(lvl.get_path_name()) if lvl else "",
            "actor_count": len(actors),
            "actors": sample,
        }})

    elif _ACTION == "execute_python":
        script = str(_P.get("script") or _P.get("code") or "")
        ns = {{"unreal": unreal, "RESULT": {{}}}}
        try:
            exec(compile(script, "<ue_harness_rc>", "exec"), ns, ns)
            _raw_res = ns.get("RESULT", {{}})
            _safe_res = json.loads(json.dumps(_raw_res, ensure_ascii=False, default=str))
        finally:
            ns.clear()
            gc.collect()
        _emit({{"ok": True, "success": True, "result": _safe_res}})

    elif _ACTION == "read_actor_property":
        target = _find_actor(str(_P.get("object_path") or _P.get("actor_path") or ""))
        if target is None:
            _emit({{"ok": False, "success": False, "error": f"Actor not found: {{_P.get('object_path')}}"}})
        else:
            prop = str(_P.get("property_name") or "")
            _emit({{"ok": True, "success": True, "value": _read_prop(target, prop)}})

    elif _ACTION == "spawn_actor":
        ref = str(_P.get("actor_path") or _P.get("class_path") or "/Script/Engine.StaticMeshActor")
        loc = _vec3(_P.get("location"), (0.0, 0.0, 0.0))
        rot = _vec3(_P.get("rotation"), (0.0, 0.0, 0.0))
        scl = _vec3(_P.get("scale"), (1.0, 1.0, 1.0))
        label = str(_P.get("label") or "").strip()
        u_loc = unreal.Vector(x=loc[0], y=loc[1], z=loc[2])
        u_rot = unreal.Rotator(pitch=rot[0], yaw=rot[1], roll=rot[2])
        with unreal.ScopedEditorTransaction("UEHarness:spawn_actor"):
            spawned = None
            if ref.startswith("/Script/"):
                cls = unreal.load_class(None, ref)
                if cls is None:
                    raise RuntimeError(f"Class not found: {{ref}}")
                spawned = actor_sub.spawn_actor_from_class(cls, u_loc, u_rot)
            elif unreal.EditorAssetLibrary.does_asset_exist(ref):
                asset = unreal.EditorAssetLibrary.load_asset(ref)
                spawned = actor_sub.spawn_actor_from_object(asset, u_loc, u_rot)
            else:
                spawned = actor_sub.spawn_actor_from_class(unreal.StaticMeshActor, u_loc, u_rot)
                cube = unreal.load_asset("/Engine/BasicShapes/Cube")
                if spawned and cube:
                    spawned.static_mesh_component.set_static_mesh(cube)
            if spawned is None:
                raise RuntimeError(f"Failed to spawn actor from {{ref}}")
            spawned.modify()
            spawned.set_actor_scale3d(unreal.Vector(x=scl[0], y=scl[1], z=scl[2]))
            if label:
                spawned.set_actor_label(label)
        _emit({{
            "ok": True,
            "success": True,
            "actor_path": spawned.get_path_name(),
            "label": spawned.get_actor_label(),
            "class": spawned.get_class().get_name(),
            "location": _to_json_val(spawned.get_actor_location()),
            "rotation": _to_json_val(spawned.get_actor_rotation()),
            "scale": _to_json_val(spawned.get_actor_scale3d()),
        }})

    elif _ACTION in ("set_actor_location", "set_actor_rotation", "set_actor_scale", "set_actor_property"):
        ref = str(_P.get("object_path") or _P.get("actor_path") or "")
        actor = _find_actor(ref)
        if actor is None:
            raise RuntimeError(f"Actor not found: {{ref}}")
        if _ACTION == "set_actor_location":
            prop, raw_val = "RelativeLocation", _P.get("location")
        elif _ACTION == "set_actor_rotation":
            prop, raw_val = "RelativeRotation", _P.get("rotation")
        elif _ACTION == "set_actor_scale":
            prop, raw_val = "RelativeScale3D", _P.get("scale")
        else:
            prop, raw_val = str(_P.get("property_name") or ""), _P.get("value")
        before = _read_prop(actor, prop)
        with unreal.ScopedEditorTransaction(f"UEHarness:{{_ACTION}}"):
            actor.modify()
            if prop == "RelativeLocation":
                v = _vec3(raw_val)
                actor.set_actor_location(unreal.Vector(x=v[0], y=v[1], z=v[2]), False, False)
            elif prop == "RelativeRotation":
                v = _vec3(raw_val)
                actor.set_actor_rotation(unreal.Rotator(pitch=v[0], yaw=v[1], roll=v[2]), False)
            elif prop == "RelativeScale3D":
                v = _vec3(raw_val, (1.0, 1.0, 1.0))
                actor.set_actor_scale3d(unreal.Vector(x=v[0], y=v[1], z=v[2]))
            else:
                actor.set_editor_property(prop, raw_val)
        after = _read_prop(actor, prop)
        _emit({{
            "ok": True,
            "success": True,
            "actor_path": actor.get_path_name(),
            "property_name": prop,
            "before": before,
            "after": after,
        }})

    elif _ACTION == "batch_spawn_static_meshes":
        count = max(1, min(100, int(_P.get("count") or 1)))
        mesh_path = str(_P.get("mesh_path") or "/Engine/BasicShapes/Cube")
        prefix = str(_P.get("actor_path") or "HarnessBatchMesh").split(":")[-1]
        base_loc = _vec3(_P.get("location"), (0.0, 0.0, 0.0))
        step = _vec3(_P.get("step"), (220.0, 0.0, 0.0))
        scl = _vec3(_P.get("scale"), (1.0, 1.0, 1.0))
        mesh = unreal.load_asset(mesh_path)
        spawned_paths = []
        with unreal.ScopedEditorTransaction("UEHarness:batch_spawn_static_meshes"):
            for i in range(count):
                loc = unreal.Vector(
                    x=base_loc[0] + step[0] * i,
                    y=base_loc[1] + step[1] * i,
                    z=base_loc[2] + step[2] * i,
                )
                a = actor_sub.spawn_actor_from_class(unreal.StaticMeshActor, loc, unreal.Rotator())
                if a is None:
                    continue
                a.modify()
                if mesh:
                    a.static_mesh_component.set_static_mesh(mesh)
                a.set_actor_scale3d(unreal.Vector(x=scl[0], y=scl[1], z=scl[2]))
                a.set_actor_label(f"{{prefix}}_{{i}}")
                spawned_paths.append(a.get_path_name())
        _emit({{"ok": True, "success": True, "spawned_count": len(spawned_paths), "actor_paths": spawned_paths}})

    elif _ACTION == "set_light_intensity":
        ref = str(_P.get("object_path") or _P.get("actor_path") or "")
        actor = _find_actor(ref)
        if actor is None:
            raise RuntimeError(f"Light actor not found: {{ref}}")
        val = float(_P.get("value") if _P.get("value") is not None else _P.get("intensity", 5000.0))
        comp = actor.get_component_by_class(unreal.LightComponent)
        if comp is None:
            raise RuntimeError(f"No LightComponent on {{ref}}")
        before = float(comp.get_editor_property("intensity"))
        with unreal.ScopedEditorTransaction("UEHarness:set_light_intensity"):
            comp.modify()
            comp.set_intensity(val)
        after = float(comp.get_editor_property("intensity"))
        _emit({{"ok": True, "success": True, "actor_path": actor.get_path_name(), "before": before, "after": after}})

    elif _ACTION == "save_current_level":
        ok = bool(level_sub.save_current_level()) if level_sub else False
        _emit({{"ok": ok, "success": ok}})

    elif _ACTION == "save_assets":
        paths = list(_P.get("asset_paths") or [])
        saved, failed = [], []
        for p in paths:
            if unreal.EditorAssetLibrary.save_asset(str(p), only_if_is_dirty=False):
                saved.append(str(p))
            else:
                failed.append(str(p))
        if not paths and level_sub:
            if level_sub.save_current_level():
                saved.append("<current_level>")
        _emit({{"ok": len(failed) == 0, "success": len(failed) == 0, "saved_paths": saved, "failed_paths": failed}})

    elif _ACTION == "find_assets":
        pkg = str(_P.get("package_path") or "/Game")
        assets = unreal.EditorAssetLibrary.list_assets(pkg, recursive=True, include_folder=False)
        _emit({{"ok": True, "success": True, "count": len(assets), "assets": [str(x) for x in assets[:200]]}})

    elif _ACTION in ("capture_screenshot", "capture_viewport_screenshot"):
        filename = str(_P.get("output_path") or _P.get("filename") or "ue_harness_capture.png")
        w = int(_P.get("width") or 1280)
        h = int(_P.get("height") or 720)
        unreal.AutomationLibrary.take_high_res_screenshot(w, h, filename)
        _emit({{"ok": True, "success": True, "output_path": filename, "width": w, "height": h}})

    elif _ACTION in ("begin_transaction", "commit_transaction"):
        _emit({{"ok": True, "success": True, "action": _ACTION}})

    elif _ACTION == "undo_transaction":
        world = editor_sub.get_editor_world() if editor_sub else None
        unreal.SystemLibrary.execute_console_command(world, "TRANSACTION UNDO")
        _emit({{"ok": True, "success": True, "undone": True}})

    else:
        _emit({{"ok": False, "success": False, "error": f"Unsupported RC action: {{_ACTION}}"}})
except Exception as exc:
    _emit({{"ok": False, "success": False, "error": str(exc), "traceback": traceback.format_exc()}})
'''


def parse_rc_python_response(raw: dict[str, Any]) -> dict[str, Any]:
    """解析 `ExecutePythonCommandEx` 的 JSON 返回体并提取 `__UEH_RC_JSON__:` 载荷。"""
    logs = raw.get("LogOutput")
    if isinstance(logs, list):
        for entry in reversed(logs):
            output = entry.get("Output", "") if isinstance(entry, dict) else str(entry)
            idx = output.find(RESULT_SENTINEL)
            if idx >= 0:
                payload_text = output[idx + len(RESULT_SENTINEL) :].strip()
                return dict(json.loads(payload_text))

    cmd_result = str(raw.get("CommandResult") or "")
    idx = cmd_result.find(RESULT_SENTINEL)
    if idx >= 0:
        return dict(json.loads(cmd_result[idx + len(RESULT_SENTINEL) :].strip()))

    ret_val = raw.get("ReturnValue")
    if ret_val is False:
        return {
            "ok": False,
            "success": False,
            "error": cmd_result or "ExecutePythonCommandEx returned ReturnValue=False.",
            "raw": raw,
        }
    return {"ok": True, "success": True, "raw": raw}
