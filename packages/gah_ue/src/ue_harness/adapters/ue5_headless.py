"""UE 5.8.4 无头命令行适配器 (`UE5HeadlessAdapter`)。"""

from __future__ import annotations

from collections.abc import Callable, Sequence
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from typing import Any, Literal
import unicodedata
import uuid

from ue_harness.adapters.base import UEEngineAdapter
from ue_harness.adapters.ue5_live_bridge import validate_loopback_endpoint
from ue_harness.gateway.schema_validator import SchemaValidator
from ue_harness.installation import EDITOR_CMD, UNAVAILABLE_ROOT, find_ue_root
from ue_harness.mcp_host.blueprint_serializer import (
    MAX_BLUEPRINT_NODES,
    VALID_SERIALIZATION_DEPTHS,
)
from ue_harness.models import (
    AdapterResult,
    CheckoutResult,
    EngineRuntimeState,
    HealthStatus,
    SaveResult,
    SourceControlState,
    TransactionWriteError,
)

REQUIRED_UE5_PLUGINS: tuple[str, ...] = (
    "PythonScriptPlugin",
    "EditorScriptingUtilities",
    "RemoteControl",
    "ModelContextProtocol",
)
_VALID_ACTION_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


class UE5HeadlessAdapter(UEEngineAdapter):
    """
    真实 UE 5.8 的 UnrealEditor-Cmd.exe 无头适配器：
    - 严格校验 `.uproject` 与 4 大必需插件；
    - 规避 `EditorPythonExecuter` 空格引号截断陷阱（无空格临时脚本路径 + UTF-8 JSON 结果文件）；
    - 全载荷兼容 UE 内置 Python 3.11.8，严格禁用 `EditorLevelLibrary`；
    - 支持注入 `command_runner` / `runner` 进行离线与契约测试。
    """

    def __init__(
        self,
        uproject_path: str | Path,
        *,
        ue5_root: str | Path | None = None,
        unreal_editor_cmd: str | Path | None = None,
        command_runner: Callable[..., Any] | None = None,
        runner: Callable[..., Any] | None = None,
        scratch_dir: str | Path | None = None,
        timeout_s: float = 120.0,
    ) -> None:
        self.uproject_path = Path(uproject_path)
        self.ue5_root = Path(ue5_root) if ue5_root is not None else (find_ue_root() or UNAVAILABLE_ROOT)
        self.unreal_editor_cmd = (
            Path(unreal_editor_cmd) if unreal_editor_cmd is not None else self.ue5_root / EDITOR_CMD
        )
        self._runner = command_runner or runner
        self.scratch_dir: Path | None = Path(scratch_dir) if scratch_dir is not None else None
        self.timeout_s = self._validate_timeout(timeout_s)
        self._last_state = EngineRuntimeState(is_pie_active=False, open_level="/Engine/Maps/Templates/Template_Default")

    @staticmethod
    def _validate_timeout(timeout_s: float) -> float:
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)):
            raise ValueError(f"timeout_s must be a finite number > 0, got {timeout_s!r}")
        try:
            validated_timeout = float(timeout_s)
        except OverflowError as exc:
            raise ValueError(f"timeout_s overflows float, got {timeout_s!r}") from exc
        if not math.isfinite(validated_timeout) or validated_timeout <= 0.0:
            raise ValueError(f"timeout_s must be finite and > 0, got {validated_timeout!r}")
        return validated_timeout

    def validate_project(self) -> dict[str, Any]:
        """校验 `.uproject` 存在性及 4 大必需插件是否全部启用。"""
        if not self.uproject_path.is_file():
            raise FileNotFoundError(
                f"Missing UE5 .uproject file: {self.uproject_path}"
            )
        try:
            data = json.loads(self.uproject_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise ValueError(
                f"Failed to parse .uproject JSON at {self.uproject_path}: {exc}"
            ) from exc

        plugins = data.get("Plugins") or []
        enabled = {
            str(p.get("Name"))
            for p in plugins
            if isinstance(p, dict) and p.get("Enabled") is True
        }
        missing = [name for name in REQUIRED_UE5_PLUGINS if name not in enabled]
        if missing:
            raise ValueError(
                f"uproject {self.uproject_path} is missing required enabled plugins: {missing}"
            )
        if self._runner is None and not self.unreal_editor_cmd.is_file():
            raise FileNotFoundError(
                f"Missing UnrealEditor-Cmd.exe at: {self.unreal_editor_cmd}. Check GAH_UE_ROOT."
            )
        return data

    def build_command(
        self,
        *,
        script_path: str | Path,
        script_args: Sequence[str] = (),
        extra_flags: Sequence[str] = (),
        null_rhi: bool = True,
    ) -> list[str]:
        """构造合规的 UE 5.8.4 `UnrealEditor-Cmd.exe` 无头执行参数列表。"""
        script_str = str(script_path)
        if script_args:
            joined_args = " ".join(str(a) for a in script_args)
            exec_arg = f"-ExecutePythonScript={script_str} {joined_args}"
        else:
            exec_arg = f"-ExecutePythonScript={script_str}"

        cmd: list[str] = [
            str(self.unreal_editor_cmd),
            str(self.uproject_path),
        ]
        if null_rhi:
            cmd.append("-NullRHI")
        cmd.extend(
            [
                "-unattended",
                "-nopause",
                "-nosplash",
                "-stdout",
                "-UTF8Output",
                "-FullStdOutLogOutput",
            ]
        )
        cmd.extend(str(f) for f in extra_flags)
        cmd.append(exec_arg)
        return cmd

    build_cli_args = build_command

    @staticmethod
    def _validate_action_name(action: str) -> str:
        if not isinstance(action, str) or not action or action != action.strip():
            raise ValueError(f"Invalid headless action name: {action!r}")
        if "/" in action or "\\" in action or ".." in action:
            raise ValueError(
                f"Invalid headless action name (path traversal forbidden): {action!r}"
            )
        if any(
            ord(ch) < 32
            or ord(ch) == 127
            or unicodedata.category(ch) in {"Cc", "Cf"}
            or ch.isspace()
            for ch in action
        ):
            raise ValueError(
                f"Invalid headless action name (control or whitespace characters forbidden): {action!r}"
            )
        if not _VALID_ACTION_NAME_RE.fullmatch(action) or action in {".", ".."}:
            raise ValueError(f"Invalid headless action name: {action!r}")
        return action

    def render_payload(
        self,
        action: str,
        params: dict[str, Any] | None,
        result_path: str | Path | None = None,
    ) -> str:
        """
        生成兼容 UE 5.8.4 内置 Python 3.11.8 的无头执行载荷脚本。
        仅使用 EditorActorSubsystem / LevelEditorSubsystem 等现代接口。
        """
        action = self._validate_action_name(action)
        if params is None:
            norm_params: dict[str, Any] = {}
        elif not isinstance(params, dict):
            raise ValueError(
                f"Invalid params type {type(params).__name__}; expected dict or None."
            )
        else:
            norm_params = params
        try:
            params_json = json.dumps(norm_params, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Params must be JSON-serializable: {exc}") from exc
        action_json = json.dumps(action)
        result_json = json.dumps(str(result_path) if result_path is not None else "")

        return "\n".join(
            [
                "from __future__ import annotations",
                "import json",
                "import math",
                "from pathlib import Path",
                "import traceback",
                "",
                f"ACTION = {action_json}",
                f"PARAMS = json.loads({json.dumps(params_json)})",
                f"RESULT_PATH = {result_json}",
                "",
                "def _write_result(payload: dict) -> None:",
                "    encoded = json.dumps(payload, ensure_ascii=False, default=str)",
                "    if RESULT_PATH:",
                "        p = Path(RESULT_PATH)",
                "        p.parent.mkdir(parents=True, exist_ok=True)",
                "        p.write_text(encoded, encoding='utf-8')",
                "    print('UE_HARNESS_RESULT:' + encoded)",
                "",
                "def _norm_vec3(raw, is_rot=False):",
                "    seq = None",
                "    if isinstance(raw, (list, tuple)) and len(raw) == 3:",
                "        seq = raw",
                "    elif isinstance(raw, dict) and len(raw) == 3 and all(isinstance(k, str) for k in raw.keys()):",
                "        low = {k.lower(): v for k, v in raw.items()}",
                "        if len(low) == 3:",
                "            if is_rot and set(low.keys()) == {'pitch', 'yaw', 'roll'}:",
                "                seq = (low['pitch'], low['yaw'], low['roll'])",
                "            elif set(low.keys()) == {'x', 'y', 'z'}:",
                "                seq = (low['x'], low['y'], low['z'])",
                "    if seq is None:",
                "        return None",
                "    out = []",
                "    for item in seq:",
                "        if isinstance(item, bool) or not isinstance(item, (int, float)):",
                "            return None",
                "        fval = float(item)",
                "        if not math.isfinite(fval):",
                "            return None",
                "        out.append(fval)",
                "    return (out[0], out[1], out[2])",
                "",
                "def _run() -> dict:",
                "    import unreal",
                "    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)",
                "    level_sub = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)",
                "    if ACTION == 'ping':",
                "        return {",
                "            'ok': True,",
                "            'engine_version': str(unreal.SystemLibrary.get_engine_version()),",
                "            'actor_count': len(actor_sub.get_all_level_actors()) if actor_sub else 0,",
                "        }",
                "    if ACTION == 'get_state':",
                "        world = level_sub.get_current_level() if level_sub else None",
                "        return {",
                "            'ok': True,",
                "            'is_pie_active': bool(unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_game_world() is not None) if hasattr(unreal, 'UnrealEditorSubsystem') else False,",
                "            'open_level': str(world.get_path_name()) if world else '',",
                "            'dirty_packages': [],",
                "        }",
                "    if ACTION in ('read_property', 'remote_get_property'):",
                "        obj_path = str(PARAMS.get('object_path') or PARAMS.get('actor_path') or '').strip()",
                "        raw_pn = PARAMS.get('property_name')",
                "        raw_pa = PARAMS.get('property')",
                "        prop = (raw_pn.strip() if isinstance(raw_pn, str) and raw_pn.strip() else None) or (raw_pa.strip() if isinstance(raw_pa, str) and raw_pa.strip() else None) or ''",
                "        if not obj_path or not prop:",
                "            return {'ok': False, 'error': 'Missing object_path or property_name'}",
                "        obj = unreal.find_object(None, obj_path)",
                "        if obj is None and str(obj_path).startswith('/') and ':' not in str(obj_path):",
                "            obj = unreal.EditorAssetLibrary.load_asset(obj_path)",
                "        if obj is None:",
                "            return {'ok': False, 'error': 'Object not found: ' + obj_path}",
                "        val = obj.get_editor_property(prop)",
                "        if hasattr(val, 'x') and hasattr(val, 'y') and hasattr(val, 'z'):",
                "            val = [float(val.x), float(val.y), float(val.z)]",
                "        elif hasattr(val, 'pitch') and hasattr(val, 'yaw') and hasattr(val, 'roll'):",
                "            val = [float(val.pitch), float(val.yaw), float(val.roll)]",
                "        return {'ok': True, 'object_path': obj_path, 'property_name': prop, 'value': val}",
                "    if ACTION == 'spawn_actor':",
                "        raw_actor_path = PARAMS.get('actor_path') or PARAMS.get('object_path')",
                "        if not isinstance(raw_actor_path, str) or not raw_actor_path.strip():",
                "            return {'ok': False, 'error': 'Missing actor_path or object_path for spawn_actor'}",
                "        actor_path = raw_actor_path.strip()",
                "        if 'location' in PARAMS and PARAMS['location'] is not None:",
                "            loc_vec = _norm_vec3(PARAMS['location'])",
                "            if loc_vec is None:",
                "                return {'ok': False, 'error': 'Invalid location vector'}",
                "        else:",
                "            loc_vec = (0.0, 0.0, 0.0)",
                "        if 'rotation' in PARAMS and PARAMS['rotation'] is not None:",
                "            rot_vec = _norm_vec3(PARAMS['rotation'], is_rot=True)",
                "            if rot_vec is None:",
                "                return {'ok': False, 'error': 'Invalid rotation vector'}",
                "        else:",
                "            rot_vec = (0.0, 0.0, 0.0)",
                "        scale_vec = None",
                "        if 'scale' in PARAMS and PARAMS['scale'] is not None:",
                "            scale_vec = _norm_vec3(PARAMS['scale'])",
                "            if scale_vec is None or any(c == 0.0 for c in scale_vec):",
                "                return {'ok': False, 'error': 'Invalid scale vector'}",
                "        if actor_sub is None:",
                "            return {'ok': False, 'error': 'EditorActorSubsystem unavailable'}",
                "        raw_cls = None",
                "        cls_specified = False",
                "        for _ck in ('actor_class', 'class_name', 'class'):",
                "            if _ck in PARAMS and PARAMS[_ck] is not None:",
                "                raw_cls = PARAMS[_ck]",
                "                cls_specified = True",
                "                break",
                "        if cls_specified:",
                "            if not isinstance(raw_cls, str) or not raw_cls.strip() or raw_cls.strip().startswith('_'):",
                "                return {'ok': False, 'error': f'Invalid actor_class: {raw_cls!r}'}",
                "            actor_cls_name = raw_cls.strip()",
                "        else:",
                "            actor_cls_name = 'StaticMeshActor'",
                "        actor_cls = getattr(unreal, actor_cls_name, None)",
                "        if actor_cls is None:",
                "            return {'ok': False, 'error': f'{actor_cls_name} class unavailable'}",
                "        actor_label = actor_path.rsplit('.', 1)[-1].rsplit('/', 1)[-1] or actor_cls_name",
                "        with unreal.ScopedEditorTransaction(PARAMS.get('transaction_label') or 'SpawnActor'):",
                "            u_loc = unreal.Vector(x=loc_vec[0], y=loc_vec[1], z=loc_vec[2])",
                "            u_rot = unreal.Rotator(pitch=rot_vec[0], yaw=rot_vec[1], roll=rot_vec[2])",
                "            actor = actor_sub.spawn_actor_from_class(actor_cls, u_loc, u_rot)",
                "            if actor is None:",
                "                return {'ok': False, 'error': f'Failed to spawn actor of class {actor_cls_name}'}",
                "            if scale_vec is not None and hasattr(actor, 'set_actor_scale3d'):",
                "                actor.set_actor_scale3d(unreal.Vector(x=scale_vec[0], y=scale_vec[1], z=scale_vec[2]))",
                "            if hasattr(actor, 'set_actor_label'):",
                "                actor.set_actor_label(actor_label)",
                "            if hasattr(actor, 'modify'):",
                "                actor.modify()",
                "        spawned_path = str(actor.get_path_name()) if hasattr(actor, 'get_path_name') else actor_path",
                "        saved = False",
                "        if PARAMS.get('save_after_write') is True or PARAMS.get('save') is True:",
                "            if level_sub and hasattr(level_sub, 'save_current_level'):",
                "                saved = bool(level_sub.save_current_level())",
                "        eff_scale = scale_vec if scale_vec is not None else (1.0, 1.0, 1.0)",
                "        return {",
                "            'ok': True,",
                "            'action': 'spawn_actor',",
                "            'actor_path': spawned_path,",
                "            'actor_class': actor_cls_name,",
                "            'RelativeLocation': [loc_vec[0], loc_vec[1], loc_vec[2]],",
                "            'RelativeRotation': [rot_vec[0], rot_vec[1], rot_vec[2]],",
                "            'RelativeScale3D': [eff_scale[0], eff_scale[1], eff_scale[2]],",
                "            'saved': saved,",
                "        }",
                "    if ACTION == 'batch_spawn_static_meshes':",
                "        base_path = str(PARAMS.get('actor_path') or PARAMS.get('object_path') or '').strip()",
                "        if not base_path:",
                "            return {'ok': False, 'error': 'Missing actor_path or object_path for batch_spawn_static_meshes'}",
                "        raw_count = PARAMS.get('count')",
                "        if isinstance(raw_count, bool) or not isinstance(raw_count, int) or raw_count < 1:",
                "            return {'ok': False, 'error': f'Invalid count={raw_count!r}; expected positive integer'}",
                "        if raw_count > 10000:",
                "            return {'ok': False, 'error': f'Invalid count={raw_count!r}; exceeds maximum 10000'}",
                "        if 'location' in PARAMS and PARAMS['location'] is not None:",
                "            loc_vec = _norm_vec3(PARAMS['location'])",
                "            if loc_vec is None:",
                "                return {'ok': False, 'error': 'Invalid location vector'}",
                "        else:",
                "            loc_vec = (0.0, 0.0, 0.0)",
                "        if 'rotation' in PARAMS and PARAMS['rotation'] is not None:",
                "            rot_vec = _norm_vec3(PARAMS['rotation'], is_rot=True)",
                "            if rot_vec is None:",
                "                return {'ok': False, 'error': 'Invalid rotation vector'}",
                "        else:",
                "            rot_vec = (0.0, 0.0, 0.0)",
                "        scale_vec = None",
                "        if 'scale' in PARAMS and PARAMS['scale'] is not None:",
                "            scale_vec = _norm_vec3(PARAMS['scale'])",
                "            if scale_vec is None or any(c == 0.0 for c in scale_vec):",
                "                return {'ok': False, 'error': 'Invalid scale vector'}",
                "        if actor_sub is None:",
                "            return {'ok': False, 'error': 'EditorActorSubsystem unavailable'}",
                "        base_label = base_path.rsplit('.', 1)[-1].rsplit('/', 1)[-1] or 'StaticMeshActor'",
                "        mesh_cls = getattr(unreal, 'StaticMeshActor', None)",
                "        if mesh_cls is None:",
                "            return {'ok': False, 'error': 'StaticMeshActor class unavailable'}",
                "        spawned = []",
                "        with unreal.ScopedEditorTransaction(PARAMS.get('transaction_label') or 'BatchSpawnStaticMeshes'):",
                "            for idx in range(raw_count):",
                "                u_loc = unreal.Vector(x=loc_vec[0], y=loc_vec[1], z=loc_vec[2])",
                "                u_rot = unreal.Rotator(pitch=rot_vec[0], yaw=rot_vec[1], roll=rot_vec[2])",
                "                actor = actor_sub.spawn_actor_from_class(mesh_cls, u_loc, u_rot)",
                "                if actor is None:",
                "                    return {'ok': False, 'error': f'Failed to spawn static mesh actor index {idx}'}",
                "                if scale_vec is not None and hasattr(actor, 'set_actor_scale3d'):",
                "                    actor.set_actor_scale3d(unreal.Vector(x=scale_vec[0], y=scale_vec[1], z=scale_vec[2]))",
                "                if hasattr(actor, 'set_actor_label'):",
                "                    actor.set_actor_label(f'{base_label}_{idx}' if raw_count > 1 else base_label)",
                "                spawned.append(str(actor.get_path_name()) if hasattr(actor, 'get_path_name') else f'{base_path}_{idx}')",
                "        return {'ok': True, 'actor_paths': spawned, 'count': len(spawned)}",
                "    if ACTION in ('set_actor_location', 'set_actor_rotation', 'set_actor_scale', 'set_actor_property', 'set_property', 'write_property', 'modify_and_write', 'transactional_write', 'set_light_intensity', 'set_material_parameter'):",
                "        obj_path = str(PARAMS.get('object_path') or PARAMS.get('actor_path') or '').strip()",
                "        if not obj_path:",
                "            return {'ok': False, 'error': 'Missing object_path or actor_path'}",
                "        if ACTION == 'set_actor_rotation':",
                "            default_prop = 'RelativeRotation'",
                "        elif ACTION == 'set_actor_scale':",
                "            default_prop = 'RelativeScale3D'",
                "        elif ACTION == 'set_light_intensity':",
                "            default_prop = 'Intensity'",
                "        else:",
                "            default_prop = 'RelativeLocation'",
                "        raw_pn = PARAMS.get('property_name')",
                "        raw_pa = PARAMS.get('property')",
                "        prop = (raw_pn.strip() if isinstance(raw_pn, str) and raw_pn.strip() else None) or (raw_pa.strip() if isinstance(raw_pa, str) and raw_pa.strip() else None) or default_prop",
                "        if ACTION == 'set_actor_rotation' or prop == 'RelativeRotation':",
                "            _val_keys = ('rotation', 'value', 'expected_value') if ACTION == 'set_actor_rotation' else ('value', 'rotation', 'expected_value')",
                "        elif ACTION == 'set_actor_scale' or prop == 'RelativeScale3D':",
                "            _val_keys = ('scale', 'value', 'expected_value') if ACTION == 'set_actor_scale' else ('value', 'scale', 'expected_value')",
                "        elif ACTION == 'set_actor_location' or prop == 'RelativeLocation':",
                "            _val_keys = ('location', 'value', 'expected_value') if ACTION == 'set_actor_location' else ('value', 'location', 'expected_value')",
                "        else:",
                "            _val_keys = ('value', 'expected_value')",
                "        val = None",
                "        for _vk in _val_keys:",
                "            if _vk in PARAMS:",
                "                val = PARAMS[_vk]",
                "                break",
                "        vec3 = _norm_vec3(val, is_rot=(prop == 'RelativeRotation' or ACTION == 'set_actor_rotation'))",
                "        if prop in ('RelativeLocation', 'RelativeRotation', 'RelativeScale3D'):",
                "            if vec3 is None:",
                "                return {'ok': False, 'error': 'Invalid vector value for ' + prop}",
                "            if prop == 'RelativeScale3D' and any(c == 0.0 for c in vec3):",
                "                return {'ok': False, 'error': 'Scale vector must not contain zero components'}",
                "        obj = unreal.find_object(None, obj_path)",
                "        if obj is None and str(obj_path).startswith('/') and ':' not in str(obj_path) and hasattr(unreal, 'EditorAssetLibrary'):",
                "            obj = unreal.EditorAssetLibrary.load_asset(obj_path)",
                "        if obj is None:",
                "            return {'ok': False, 'error': 'Object not found: ' + obj_path}",
                "        with unreal.ScopedEditorTransaction(PARAMS.get('transaction_label') or 'HarnessWrite'):",
                "            obj.modify()",
                "            if prop == 'RelativeLocation' and vec3 is not None:",
                "                obj.set_actor_location(unreal.Vector(x=vec3[0], y=vec3[1], z=vec3[2]), False, False)",
                "            elif prop == 'RelativeRotation' and vec3 is not None:",
                "                obj.set_actor_rotation(unreal.Rotator(pitch=vec3[0], yaw=vec3[1], roll=vec3[2]), False)",
                "            elif prop == 'RelativeScale3D' and vec3 is not None:",
                "                obj.set_editor_property(prop, unreal.Vector(x=vec3[0], y=vec3[1], z=vec3[2]))",
                "            else:",
                "                obj.set_editor_property(prop, val)",
                "        return {'ok': True, 'object_path': obj_path, 'property_name': prop}",
                "    if ACTION == 'modify_object':",
                "        obj_path = str(PARAMS.get('object_path', ''))",
                "        obj = unreal.find_object(None, obj_path)",
                "        if obj is None and obj_path.startswith('/') and ':' not in obj_path:",
                "            obj = unreal.EditorAssetLibrary.load_asset(obj_path)",
                "        if obj is None and actor_sub:",
                "            for actor in list(actor_sub.get_all_level_actors() or []):",
                "                if str(actor.get_path_name()) == obj_path or str(actor.get_actor_label()) == obj_path:",
                "                    obj = actor",
                "                    break",
                "        if obj is None:",
                "            return {'ok': False, 'modified': False, 'error': 'Object not found: ' + obj_path}",
                "        modified = bool(obj.modify())",
                "        return {'ok': modified, 'modified': modified, 'object_path': obj_path}",
                "    if ACTION == 'query_source_control':",
                "        paths = list(PARAMS.get('paths', []))",
                "        states = {}",
                "        for p in paths:",
                "            st = unreal.SourceControl.query_file_state(p, silent=True)",
                "            if st is None:",
                "                states[p] = {",
                "                    'is_valid': False,",
                "                    'is_checked_out': False,",
                "                    'is_checked_out_other': False,",
                "                    'other_checked_out_user': None,",
                "                    'is_added': False,",
                "                    'is_dirty': False,",
                "                }",
                "            else:",
                "                is_other = bool(getattr(st, 'is_checked_out_other', False))",
                "                other_user = getattr(st, 'other_user_checked_out', None)",
                "                states[p] = {",
                "                    'is_valid': bool(getattr(st, 'is_valid', False)),",
                "                    'is_checked_out': bool(getattr(st, 'is_checked_out', False)),",
                "                    'is_checked_out_other': is_other,",
                "                    'other_checked_out_user': str(other_user) if (is_other and other_user) else None,",
                "                    'is_added': bool(getattr(st, 'is_added', False)),",
                "                    'is_dirty': bool(getattr(st, 'is_modified', False)),",
                "                }",
                "        return {'ok': True, 'states': states}",
                "    if ACTION == 'checkout_or_add':",
                "        paths = list(PARAMS.get('paths', []))",
                "        checked_out = []",
                "        failed = {}",
                "        for p in paths:",
                "            st = unreal.SourceControl.query_file_state(p, silent=True)",
                "            if st is not None and bool(getattr(st, 'is_valid', False)) and bool(getattr(st, 'is_checked_out_other', False)):",
                "                other_user = getattr(st, 'other_user_checked_out', None) or 'unknown'",
                "                failed[p] = 'checked_out_other:' + str(other_user)",
                "                continue",
                "            if unreal.SourceControl.check_out_or_add_file(p, silent=True):",
                "                checked_out.append(p)",
                "            else:",
                "                failed[p] = 'checkout_failed'",
                "        return {'ok': len(failed) == 0, 'checked_out_paths': checked_out, 'failed': failed}",
                "    if ACTION == 'serialize_blueprint':",
                "        asset_path = str(PARAMS.get('asset_path', ''))",
                "        depth = str(PARAMS.get('depth', 'Standard'))",
                "        valid_depths = ('Minimal', 'Standard', 'Extended', 'Complete')",
                "        if depth not in valid_depths:",
                "            return {'ok': False, 'error': f'Invalid serialization depth {depth!r}; expected one of {valid_depths}'}",
                "        raw_max_nodes = PARAMS.get('max_nodes', 5000)",
                "        if isinstance(raw_max_nodes, bool) or not isinstance(raw_max_nodes, int) or raw_max_nodes < 1:",
                "            return {'ok': False, 'error': f'max_nodes must be a positive integer, got {raw_max_nodes!r}.'}",
                "        cap = min(raw_max_nodes, 5000)",
                "        depth_rank = valid_depths.index(depth)",
                "        bp = unreal.EditorAssetLibrary.load_asset(asset_path)",
                "        if bp is None:",
                "            return {'ok': False, 'error': 'Blueprint asset not found: ' + asset_path}",
                "        graphs = []",
                "        for attr in ('ubergraph_pages', 'function_graphs', 'macro_graphs'):",
                "            try:",
                "                vals = bp.get_editor_property(attr) if hasattr(bp, 'get_editor_property') else getattr(bp, attr, None)",
                "            except Exception:",
                "                vals = getattr(bp, attr, None)",
                "            if vals:",
                "                graphs.extend(list(vals))",
                "        raw_nodes = []",
                "        links = []",
                "        type_counts = {}",
                "        for page in graphs:",
                "            graph_name = str(page.get_name()) if hasattr(page, 'get_name') else str(page)",
                "            try:",
                "                page_nodes = page.get_editor_property('nodes') if hasattr(page, 'get_editor_property') else getattr(page, 'nodes', None)",
                "            except Exception:",
                "                page_nodes = getattr(page, 'nodes', None)",
                "            for node in list(page_nodes or []):",
                "                node_id = str(node.get_name()) if hasattr(node, 'get_name') else str(node)",
                "                node_type = str(node.get_class().get_name()) if hasattr(node, 'get_class') else type(node).__name__",
                "                entry = {'id': node_id, 'type': node_type}",
                "                if depth_rank >= 1:",
                "                    entry['name'] = str(node.get_node_title()) if hasattr(node, 'get_node_title') else node_id",
                "                    entry['graph'] = graph_name",
                "                if depth_rank >= 2:",
                "                    pins_out = []",
                "                    for pin in list(getattr(node, 'pins', None) or []):",
                "                        pin_name = str(getattr(pin, 'pin_name', '') or getattr(pin, 'name', ''))",
                "                        pins_out.append({'name': pin_name, 'direction': str(getattr(pin, 'direction', ''))})",
                "                        for target_pin in list(getattr(pin, 'linked_to', None) or []):",
                "                            owner = target_pin.get_owning_node() if hasattr(target_pin, 'get_owning_node') else None",
                "                            to_node = str(owner.get_name()) if owner and hasattr(owner, 'get_name') else ''",
                "                            to_pin = str(getattr(target_pin, 'pin_name', ''))",
                "                            if to_node:",
                "                                links.append({'from': node_id + '.' + pin_name, 'to': to_node + '.' + to_pin})",
                "                    entry['pins'] = pins_out",
                "                if depth_rank >= 3:",
                "                    entry['defaults'] = {}",
                "                raw_nodes.append(entry)",
                "        total_nodes = len(raw_nodes)",
                "        truncated = total_nodes > cap",
                "        nodes_out = raw_nodes[:cap]",
                "        for n in nodes_out:",
                "            nt = n['type']",
                "            type_counts[nt] = type_counts.get(nt, 0) + 1",
                "        out = {",
                "            'ok': True,",
                "            'asset_path': asset_path,",
                "            'depth': depth,",
                "            'total_nodes': total_nodes,",
                "            'returned_nodes': len(nodes_out),",
                "            'truncated': truncated,",
                "            'max_nodes': cap,",
                "            'nodes': nodes_out,",
                "        }",
                "        if depth_rank >= 1:",
                "            out['node_count_by_type'] = dict(sorted(type_counts.items()))",
                "            out['summary'] = f'Blueprint {asset_path} ({len(nodes_out)}/{total_nodes} nodes, depth={depth})'",
                "        if depth_rank >= 2:",
                "            out['links'] = links",
                "            out['graph_edges_count'] = len(links)",
                "        if depth_rank >= 3:",
                "            out['variables'] = [str(getattr(v, 'var_name', v)) for v in list(getattr(bp, 'new_variables', None) or [])]",
                "            out['functions'] = [str(g.get_name()) for g in list(getattr(bp, 'function_graphs', None) or []) if hasattr(g, 'get_name')]",
                "            parent_cls = getattr(bp, 'parent_class', None)",
                "            out['metadata'] = {'parent_class': str(parent_cls.get_name()) if parent_cls and hasattr(parent_cls, 'get_name') else str(parent_cls or '')}",
                "        return out",
                "    if ACTION in ('begin_transaction', 'end_transaction'):",
                "        return {",
                "            'ok': False,",
                "            'error': 'Cross-process transactions cannot span separate UnrealEditor-Cmd invocations; use atomic write actions',",
                "        }",
                "    if ACTION == 'save_current_level':",
                "        saved = bool(level_sub.save_current_level()) if level_sub else False",
                "        return {'ok': saved, 'saved_paths': [PARAMS.get('open_level', '')] if saved else []}",
                "    if ACTION == 'save_assets':",
                "        raw_paths = PARAMS.get('asset_paths', [])",
                "        if not isinstance(raw_paths, list) or not raw_paths or any(not isinstance(p, str) or not p.strip() for p in raw_paths):",
                "            return {'ok': False, 'error': 'Invalid asset_paths: expected non-empty list of non-empty strings.'}",
                "        paths = list(raw_paths)",
                "        saved_paths = [p for p in paths if unreal.EditorAssetLibrary.save_asset(p, only_if_is_dirty=False)]",
                "        saved_set = set(saved_paths)",
                "        failed_paths = [p for p in paths if p not in saved_set]",
                "        return {'ok': len(failed_paths) == 0, 'saved_paths': saved_paths, 'failed_paths': failed_paths}",
                "    if ACTION == 'execute_python':",
                "        code = str(PARAMS.get('code', ''))",
                "        ns = {'unreal': unreal}",
                "        exec(compile(code, '<ue_harness_exec>', 'exec'), ns, ns)",
                "        return {'ok': True}",
                "    if ACTION == 'eval_python_expr':",
                "        raw_expr = PARAMS.get('expression')",
                "        if not isinstance(raw_expr, str) or not raw_expr.strip():",
                "            return {'ok': False, 'error': 'Missing or empty expression for eval_python_expr'}",
                "        expr = raw_expr.strip()",
                "        banned_tok = 'Editor' + 'LevelLibrary'",
                "        if banned_tok in expr:",
                "            return {'ok': False, 'error': f'Deprecated {banned_tok} is banned in eval_python_expr'}",
                "        ns = {'unreal': unreal}",
                "        val = eval(compile(expr, '<ue_harness_eval>', 'eval'), ns, ns)",
                "        if hasattr(val, 'x') and hasattr(val, 'y') and hasattr(val, 'z'):",
                "            val = [float(val.x), float(val.y), float(val.z)]",
                "        elif hasattr(val, 'pitch') and hasattr(val, 'yaw') and hasattr(val, 'roll'):",
                "            val = [float(val.pitch), float(val.yaw), float(val.roll)]",
                "        return {'ok': True, 'expression': expr, 'value': val}",
                "    if ACTION == 'probe_endpoint':",
                "        import socket",
                "        import unicodedata as _ud",
                "        import urllib.error",
                "        import urllib.parse",
                "        import urllib.request",
                "        raw_ep = PARAMS.get('endpoint')",
                "        if not isinstance(raw_ep, str) or not raw_ep.strip():",
                "            return {'ok': False, 'healthy': False, 'status_code': None, 'error': 'Missing or empty endpoint for probe_endpoint'}",
                "        if any(ord(ch) < 32 or ord(ch) == 127 or _ud.category(ch) in ('Cc', 'Cf', 'Zl', 'Zp') for ch in raw_ep):",
                "            return {'ok': False, 'endpoint': raw_ep, 'healthy': False, 'status_code': None, 'error': 'Endpoint contains forbidden control or format characters'}",
                "        ep = raw_ep.strip()",
                "        probe_timeout = 3.0",
                "        if '://' in ep or ep.startswith('//'):",
                "            parsed = urllib.parse.urlparse(ep)",
                "            if '\\\\' in parsed.netloc or '@' in parsed.netloc:",
                "                return {'ok': False, 'endpoint': ep, 'healthy': False, 'status_code': None, 'error': 'Endpoint contains forbidden authority userinfo or backslash'}",
                "            host = (parsed.hostname or '').lower()",
                "            if host != '127.0.0.1':",
                "                return {'ok': False, 'endpoint': ep, 'healthy': False, 'status_code': None, 'error': f'Endpoint must strictly use 127.0.0.1 loopback, got {host!r}'}",
                "            netloc_hp = parsed.netloc",
                "            if not netloc_hp.startswith('[') and netloc_hp.count(':') > 1:",
                "                return {'ok': False, 'endpoint': ep, 'healthy': False, 'status_code': None, 'error': f'Malformed host:port in endpoint {ep!r}'}",
                "            if ':' in netloc_hp:",
                "                raw_port = netloc_hp.rsplit(':', 1)[1]",
                "                if not raw_port.isascii() or not raw_port.isdigit() or not (1 <= int(raw_port) <= 65535):",
                "                    return {'ok': False, 'endpoint': ep, 'healthy': False, 'status_code': None, 'error': f'Invalid port in endpoint {ep!r}'}",
                "            scheme = parsed.scheme.lower()",
                "            if scheme in ('http', 'https'):",
                "                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))",
                "                req = urllib.request.Request(ep, method='GET')",
                "                try:",
                "                    with opener.open(req, timeout=probe_timeout) as resp:",
                "                        code = int(getattr(resp, 'status', None) or resp.getcode() or 200)",
                "                        healthy = 200 <= code < 400",
                "                        return {'ok': healthy, 'endpoint': ep, 'healthy': healthy, 'status_code': code, 'scheme': scheme}",
                "                except urllib.error.HTTPError as exc:",
                "                    return {'ok': False, 'endpoint': ep, 'healthy': False, 'status_code': int(exc.code), 'scheme': scheme, 'error': f'HTTP {exc.code}: {exc.reason}'}",
                "                except (urllib.error.URLError, OSError, ValueError) as exc:",
                "                    return {'ok': False, 'endpoint': ep, 'healthy': False, 'status_code': None, 'scheme': scheme, 'error': f'Loopback HTTP probe failed for {ep}: {exc}'}",
                "            if scheme in ('ws', 'wss'):",
                "                port = parsed.port or (443 if scheme == 'wss' else 80)",
                "                try:",
                "                    with socket.create_connection(('127.0.0.1', port), timeout=probe_timeout):",
                "                        pass",
                "                    return {'ok': True, 'endpoint': ep, 'healthy': True, 'status_code': None, 'scheme': scheme}",
                "                except OSError as exc:",
                "                    return {'ok': False, 'endpoint': ep, 'healthy': False, 'status_code': None, 'scheme': scheme, 'error': f'Loopback socket probe failed for {ep}: {exc}'}",
                "            return {'ok': False, 'endpoint': ep, 'healthy': False, 'status_code': None, 'error': f'Unsupported endpoint scheme {scheme!r}'}",
                "        if '\\\\' in ep or '@' in ep or ':' not in ep or ep.count(':') != 1:",
                "            return {'ok': False, 'endpoint': ep, 'healthy': False, 'status_code': None, 'error': 'Endpoint must strictly use 127.0.0.1:<port> loopback'}",
                "        host_part, port_part = ep.split(':', 1)",
                "        if host_part != '127.0.0.1' or not port_part.isascii() or not port_part.isdigit() or not (1 <= int(port_part) <= 65535):",
                "            return {'ok': False, 'endpoint': ep, 'healthy': False, 'status_code': None, 'error': f'Endpoint must strictly use 127.0.0.1:<port> loopback, got {ep!r}'}",
                "        try:",
                "            with socket.create_connection(('127.0.0.1', int(port_part)), timeout=probe_timeout):",
                "                pass",
                "            return {'ok': True, 'endpoint': ep, 'healthy': True, 'status_code': None, 'scheme': 'tcp'}",
                "        except OSError as exc:",
                "            return {'ok': False, 'endpoint': ep, 'healthy': False, 'status_code': None, 'scheme': 'tcp', 'error': f'Loopback TCP probe failed for {ep}: {exc}'}",
                "    return {'ok': False, 'error': f'Unsupported headless action: {ACTION}'}",
                "",
                "try:",
                "    _write_result(_run())",
                "except Exception as exc:",
                "    _write_result({'ok': False, 'error': str(exc), 'traceback': traceback.format_exc()})",
            ]
        )

    def _pick_spaceless_scratch_dir(self) -> tuple[Path, bool]:
        if self.scratch_dir is not None and " " not in str(self.scratch_dir):
            self.scratch_dir.mkdir(parents=True, exist_ok=True)
            return self.scratch_dir, False
        project_tmp = self.uproject_path.parent / ".harness_tmp"
        if " " not in str(project_tmp):
            project_tmp.mkdir(parents=True, exist_ok=True)
            return project_tmp, False
        temp_dir = Path(tempfile.mkdtemp(prefix="ueh_"))
        return temp_dir, True

    def _run_payload(
        self, action: str, params: dict[str, Any], timeout_s: float | None = None
    ) -> tuple[bool, dict[str, Any], str | None, float]:
        eff_timeout = (
            self._validate_timeout(timeout_s)
            if timeout_s is not None
            else self.timeout_s
        )
        action = self._validate_action_name(action)
        self.validate_project()
        t0 = time.monotonic()
        work_dir, remove_dir = self._pick_spaceless_scratch_dir()
        resolved_work_dir = work_dir.resolve()
        token = uuid.uuid4().hex[:10]
        script_path = (work_dir / f"payload_{action}_{token}.py").resolve()
        result_path = (work_dir / f"result_{action}_{token}.json").resolve()
        if not script_path.is_relative_to(resolved_work_dir) or not result_path.is_relative_to(
            resolved_work_dir
        ):
            raise ValueError(
                f"Headless payload path escapes scratch directory for action {action!r}."
            )
        script_path.write_text(
            self.render_payload(action, params, result_path=result_path),
            encoding="utf-8",
        )
        cmd = self.build_command(script_path=script_path)
        try:
            if self._runner is not None:
                proc = self._runner(cmd, timeout=eff_timeout)
            else:
                proc = subprocess.run(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=eff_timeout,
                )
            rc = int(getattr(proc, "returncode", 1))
            stdout = str(getattr(proc, "stdout", "") or "")
            stderr = str(getattr(proc, "stderr", "") or "")
            elapsed_ms = (time.monotonic() - t0) * 1000.0

            if rc != 0:
                detail = stderr.strip() or stdout.strip() or "non-zero exit"
                return False, {}, f"UnrealEditor-Cmd exited with code {rc}: {detail}", elapsed_ms

            parsed: Any = {}
            found_result = False
            if result_path.is_file():
                try:
                    parsed = json.loads(result_path.read_text(encoding="utf-8"))
                except json.JSONDecodeError as exc:
                    return False, {}, f"Malformed harness JSON result: {exc}", elapsed_ms
                found_result = True
            else:
                for line in reversed(stdout.splitlines()):
                    if line.startswith("UE_HARNESS_RESULT:"):
                        try:
                            parsed = json.loads(line.split("UE_HARNESS_RESULT:", 1)[1])
                        except json.JSONDecodeError as exc:
                            return False, {}, f"Malformed harness JSON result: {exc}", elapsed_ms
                        found_result = True
                        break
                if not found_result and stdout.strip():
                    try:
                        parsed = json.loads(stdout.strip())
                    except json.JSONDecodeError:
                        return (
                            False,
                            {"raw_stdout": stdout.strip()},
                            "UnrealEditor-Cmd exited without structured harness JSON result.",
                            elapsed_ms,
                        )
                    found_result = True

            if not found_result and not stdout.strip():
                detail = f" stderr={stderr.strip()!r}" if stderr.strip() else ""
                return (
                    False,
                    {},
                    "UnrealEditor-Cmd produced no result file and empty stdout "
                    f"(possible pre-init crash or AppContainer sandbox block).{detail}",
                    elapsed_ms,
                )

            if not isinstance(parsed, dict):
                return (
                    False,
                    {"raw_result": parsed},
                    f"Malformed non-object JSON payload: expected dict, got {type(parsed).__name__}",
                    elapsed_ms,
                )

            if "ok" not in parsed and "success" not in parsed:
                return (
                    False,
                    parsed,
                    "UnrealEditor-Cmd returned JSON object without 'ok' or 'success' status field.",
                    elapsed_ms,
                )

            ok = bool(parsed.get("ok", True)) and bool(parsed.get("success", True))
            err = parsed.get("error") if not ok else None
            if not ok and not err and parsed.get("success") is False:
                err = f"Headless action '{action}' reported success=False."
            return ok, parsed, err, elapsed_ms
        except subprocess.TimeoutExpired as exc:
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            return False, {}, f"Headless UE5 execution timed out after {eff_timeout}s: {exc}", elapsed_ms
        finally:
            for f in (script_path, result_path):
                try:
                    if f.exists():
                        f.unlink()
                except OSError:
                    pass
            if remove_dir:
                shutil.rmtree(work_dir, ignore_errors=True)

    # ------------------------------------------------------------------
    # UEEngineAdapter 12 Abstract Methods
    # ------------------------------------------------------------------

    def connect(self) -> HealthStatus:
        self.validate_project()
        ok, data, err, _ms = self._run_payload("ping", {}, timeout_s=self.timeout_s)
        return HealthStatus(
            healthy=ok,
            engine_version=str(data.get("engine_version") or "5.8.4"),
            endpoint="127.0.0.1",
            details=data,
            error=err,
        )

    def get_state(self) -> EngineRuntimeState:
        ok, data, _err, _ms = self._run_payload("get_state", {}, timeout_s=self.timeout_s)
        if ok and data:
            raw_pie_idx = data.get("pie_instance_index")
            if raw_pie_idx is None or isinstance(raw_pie_idx, bool):
                pie_idx = 0
            elif isinstance(raw_pie_idx, int):
                pie_idx = raw_pie_idx
            else:
                try:
                    pie_idx = int(raw_pie_idx)
                except (TypeError, ValueError):
                    pie_idx = 0
            raw_dirty = data.get("dirty_packages")
            dirty_pkgs = list(raw_dirty) if isinstance(raw_dirty, (list, tuple)) else []
            self._last_state = EngineRuntimeState(
                is_pie_active=bool(data.get("is_pie_active", False)),
                open_level=str(data.get("open_level") or self._last_state.open_level),
                dirty_packages=dirty_pkgs,
                pie_instance_index=pie_idx,
                active_transaction_id=data.get("active_transaction_id"),
            )
        return self._last_state

    def execute_serial(
        self, action: str, params: dict[str, Any] | None, timeout_s: float = 30.0
    ) -> AdapterResult:
        if timeout_s is not None:
            self._validate_timeout(timeout_s)
        if params is None:
            norm_params: dict[str, Any] = {}
        elif not isinstance(params, dict):
            return AdapterResult(
                success=False,
                action=action,
                error=f"Invalid params type {type(params).__name__}; expected dict or None.",
                duration_ms=0.0,
            )
        else:
            norm_params = params
        try:
            json.dumps(norm_params, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            return AdapterResult(
                success=False,
                action=action,
                error=f"Params must be JSON-serializable: {exc}",
                duration_ms=0.0,
            )
        if action == "eval_python_expr":
            raw_expr = norm_params.get("expression")
            if not isinstance(raw_expr, str) or not raw_expr.strip():
                return AdapterResult(
                    success=False,
                    action=action,
                    error="Missing or empty expression for eval_python_expr.",
                    duration_ms=0.0,
                )
            if SchemaValidator._contains_banned_editor_level_library(raw_expr):
                return AdapterResult(
                    success=False,
                    action=action,
                    error="Deprecated 'EditorLevelLibrary' is banned in eval_python_expr.",
                    duration_ms=0.0,
                )
        if action == "probe_endpoint":
            raw_ep = norm_params.get("endpoint")
            if not isinstance(raw_ep, str) or not raw_ep.strip():
                return AdapterResult(
                    success=False,
                    action=action,
                    data={"ok": False, "healthy": False, "status_code": None},
                    error="Missing or empty endpoint for probe_endpoint.",
                    duration_ms=0.0,
                )
            try:
                validate_loopback_endpoint(raw_ep, "endpoint")
            except ValueError as exc:
                return AdapterResult(
                    success=False,
                    action=action,
                    data={"ok": False, "endpoint": raw_ep, "healthy": False, "status_code": None},
                    error=str(exc),
                    duration_ms=0.0,
                )
        if action == "save_assets":
            raw_paths = norm_params.get("asset_paths", [])
            if (
                not isinstance(raw_paths, (list, tuple))
                or not raw_paths
                or any(not isinstance(item, str) or not item.strip() for item in raw_paths)
            ):
                return AdapterResult(
                    success=False,
                    action=action,
                    error="Invalid 'asset_paths' for save_assets: expected a non-empty list or tuple of non-empty strings.",
                    duration_ms=0.0,
                )
        ok, data, err, elapsed_ms = self._run_payload(action, norm_params, timeout_s=timeout_s)
        return AdapterResult(
            success=ok,
            action=action,
            data=data,
            error=err,
            duration_ms=elapsed_ms,
        )

    def read_property(self, object_path: str, property_name: str) -> Any:
        ok, data, err, _ms = self._run_payload(
            "read_property",
            {"object_path": object_path, "property_name": property_name},
            timeout_s=self.timeout_s,
        )
        if not ok:
            raise TransactionWriteError(
                err or f"Failed to read property {property_name} on {object_path}",
                code="READ_PROPERTY_FAILED",
            )
        return data.get("value")

    def begin_transaction(self, label: str) -> str:
        ok, data, err, _ms = self._run_payload("begin_transaction", {"label": label})
        if not ok or data.get("ok") is False or data.get("success") is False:
            raise TransactionWriteError(
                err
                or data.get("error")
                or "Cross-process transactions cannot span separate UnrealEditor-Cmd invocations; use atomic write actions",
                code="HEADLESS_CROSS_PROCESS_TX_UNSUPPORTED",
            )
        if isinstance(data.get("tx_id"), str) and data["tx_id"]:
            return str(data["tx_id"])
        return f"headless-tx-{uuid.uuid4().hex[:8]}"

    def end_transaction(self, tx_id: str, commit: bool) -> None:
        ok, data, err, _ms = self._run_payload("end_transaction", {"tx_id": tx_id, "commit": commit})
        if not ok or data.get("ok") is False or data.get("success") is False:
            raise TransactionWriteError(
                err
                or data.get("error")
                or "Cross-process transactions cannot span separate UnrealEditor-Cmd invocations; use atomic write actions",
                code="HEADLESS_CROSS_PROCESS_TX_UNSUPPORTED",
            )

    def modify_object(self, object_path: str) -> bool:
        ok, data, _err, _ms = self._run_payload("modify_object", {"object_path": object_path})
        if not ok:
            return False
        if "modified" in data:
            return bool(data["modified"])
        return True

    def save_assets(self, asset_paths: list[str]) -> SaveResult:
        if not isinstance(asset_paths, (list, tuple)):
            return SaveResult(
                success=False,
                error=f"Invalid asset_paths: expected list or tuple, got {type(asset_paths).__name__}.",
            )
        if not asset_paths:
            return SaveResult(success=False, error="No asset paths provided to save_assets.")
        if any(not isinstance(item, str) or not item.strip() for item in asset_paths):
            return SaveResult(
                success=False,
                error="All asset_paths entries must be non-empty strings.",
            )
        paths_list = list(asset_paths)
        ok, data, err, _ms = self._run_payload("save_assets", {"asset_paths": paths_list})
        data_ok = (
            bool(data.get("ok", True)) and bool(data.get("success", True))
            if isinstance(data, dict)
            else True
        )
        raw_saved = data.get("saved_paths") if isinstance(data, dict) else None
        raw_failed = data.get("failed_paths") if isinstance(data, dict) else None
        parsed_saved = (
            [str(p) for p in raw_saved if p is not None and str(p).strip()]
            if isinstance(raw_saved, (list, tuple))
            else None
        )
        parsed_failed = (
            [str(p) for p in raw_failed if p is not None and str(p).strip()]
            if isinstance(raw_failed, (list, tuple))
            else None
        )
        overall_ok = bool(ok) and data_ok
        missing_failed = (
            [p for p in paths_list if p not in set(parsed_saved)]
            if parsed_saved is not None
            else []
        )
        has_failed = bool(parsed_failed) or bool(missing_failed)
        eff_ok = overall_ok and not has_failed
        if eff_ok:
            saved_paths = parsed_saved if parsed_saved is not None else paths_list
            failed_paths: list[str] = []
        else:
            combined_failed = list(dict.fromkeys([*(parsed_failed or ()), *missing_failed]))
            failed_set = set(combined_failed)
            saved_paths = (
                [p for p in parsed_saved if p not in failed_set]
                if parsed_saved is not None and (overall_ok or combined_failed)
                else []
            )
            failed_paths = combined_failed if combined_failed else paths_list
        err_msg = err or (
            str(data.get("error"))
            if not eff_ok and isinstance(data, dict) and data.get("error")
            else None
        )
        if not eff_ok and not err_msg:
            err_msg = f"save_assets failed for {failed_paths}."
        return SaveResult(
            success=eff_ok,
            saved_paths=saved_paths,
            failed_paths=failed_paths,
            error=err_msg,
        )

    def save_current_level(self) -> SaveResult:
        ok, data, err, _ms = self._run_payload(
            "save_current_level", {"open_level": self._last_state.open_level}
        )
        data_ok = (
            bool(data.get("ok", True)) and bool(data.get("success", True))
            if isinstance(data, dict)
            else True
        )
        raw_saved = data.get("saved_paths") if isinstance(data, dict) else None
        raw_failed = data.get("failed_paths") if isinstance(data, dict) else None
        parsed_saved = (
            [str(p) for p in raw_saved if p is not None and str(p).strip()]
            if isinstance(raw_saved, (list, tuple))
            else None
        )
        parsed_failed = (
            [str(p) for p in raw_failed if p is not None and str(p).strip()]
            if isinstance(raw_failed, (list, tuple))
            else None
        )
        has_failed = bool(parsed_failed)
        eff_ok = bool(ok) and data_ok and not has_failed
        if eff_ok:
            saved_paths = parsed_saved if parsed_saved is not None else []
            failed_paths: list[str] = []
        else:
            failed_set = set(parsed_failed or ())
            saved_paths = (
                [p for p in parsed_saved if p not in failed_set]
                if parsed_saved is not None and parsed_failed
                else []
            )
            default_lvl = [self._last_state.open_level] if self._last_state.open_level else []
            failed_paths = parsed_failed if parsed_failed else default_lvl
        err_msg = err or (
            str(data.get("error"))
            if not eff_ok and isinstance(data, dict) and data.get("error")
            else None
        )
        if not eff_ok and not err_msg:
            err_msg = f"save_current_level failed for {failed_paths or 'current level'}."
        return SaveResult(
            success=eff_ok,
            saved_paths=saved_paths,
            failed_paths=failed_paths,
            error=err_msg,
        )

    def query_source_control(self, paths: list[str]) -> dict[str, SourceControlState]:
        if not isinstance(paths, (list, tuple)) or any(
            not isinstance(p, str) or not p.strip() for p in paths
        ):
            raise ValueError(
                "Invalid paths for query_source_control: expected a list or tuple of non-empty strings."
            )
        if not paths:
            return {}
        paths_list = list(paths)
        ok, data, _err, _ms = self._run_payload("query_source_control", {"paths": paths_list})
        data_ok = (
            bool(data.get("ok", True)) and bool(data.get("success", True))
            if isinstance(data, dict)
            else True
        )
        eff_ok = bool(ok) and data_ok
        raw_states = data.get("states") if eff_ok and isinstance(data, dict) else None
        out: dict[str, SourceControlState] = {}
        for p in paths_list:
            st = raw_states.get(p) if isinstance(raw_states, dict) else None
            if eff_ok and isinstance(st, dict):
                out[p] = SourceControlState(
                    path=p,
                    is_valid=bool(st.get("is_valid", True)),
                    is_checked_out=bool(st.get("is_checked_out", False)),
                    is_checked_out_other=bool(st.get("is_checked_out_other", False)),
                    other_checked_out_user=st.get("other_checked_out_user"),
                    is_added=bool(st.get("is_added", False)),
                    is_dirty=bool(st.get("is_dirty", False)),
                )
            else:
                out[p] = SourceControlState(path=p, is_valid=False)
        return out

    def checkout_or_add(self, paths: list[str]) -> CheckoutResult:
        if not isinstance(paths, (list, tuple)):
            return CheckoutResult(
                success=False,
                checked_out_paths=[],
                failed={},
                error=f"Invalid paths: expected list or tuple, got {type(paths).__name__}.",
            )
        if not paths:
            return CheckoutResult(
                success=False,
                checked_out_paths=[],
                failed={},
                error="No paths provided to checkout_or_add.",
            )
        if any(not isinstance(p, str) or not p.strip() for p in paths):
            return CheckoutResult(
                success=False,
                checked_out_paths=[],
                failed={},
                error="All paths entries must be non-empty strings.",
            )
        paths_list = list(paths)
        ok, data, err, _ms = self._run_payload("checkout_or_add", {"paths": paths_list})
        raw_failed = data.get("failed", {}) if isinstance(data, dict) else {}
        if isinstance(raw_failed, dict):
            failed: dict[str, str] | list[dict[str, str]] = dict(raw_failed)
            failed_keys = {str(k) for k in raw_failed.keys()}
        elif isinstance(raw_failed, list):
            failed = list(raw_failed)
            failed_keys = {
                str(item.get("path"))
                for item in raw_failed
                if isinstance(item, dict) and item.get("path")
            }
        else:
            failed = {}
            failed_keys = set()

        data_success = (
            bool(data.get("ok", True)) and bool(data.get("success", True))
            if isinstance(data, dict)
            else True
        )
        overall_ok = bool(ok) and data_success

        if not overall_ok:
            fail_reason = (
                err
                or (
                    str(data.get("error"))
                    if isinstance(data, dict) and data.get("error")
                    else None
                )
                or "checkout_failed"
            )
            if isinstance(failed, dict):
                for p in paths_list:
                    if p not in failed_keys:
                        failed[p] = fail_reason
                        failed_keys.add(p)
            elif isinstance(failed, list):
                for p in paths_list:
                    if p not in failed_keys:
                        failed.append({"path": p, "error": fail_reason})
                        failed_keys.add(p)
            return CheckoutResult(
                success=False,
                checked_out_paths=[],
                failed=failed,
                error=err or fail_reason,
            )

        raw_checked = (
            data.get("checked_out_paths")
            if isinstance(data, dict)
            else None
        )
        parsed_checked = (
            [p for p in raw_checked if isinstance(p, str) and p.strip()]
            if isinstance(raw_checked, (list, tuple))
            else None
        )
        candidates = parsed_checked if parsed_checked is not None else list(paths_list)
        checked_set = set(candidates)
        missing_failed = (
            [p for p in paths_list if p not in checked_set]
            if parsed_checked is not None
            else []
        )
        if missing_failed:
            if isinstance(failed, dict):
                for p in missing_failed:
                    if p not in failed_keys:
                        failed[p] = "checkout_omitted"
                        failed_keys.add(p)
            elif isinstance(failed, list):
                for p in missing_failed:
                    if p not in failed_keys:
                        failed.append({"path": p, "error": "checkout_omitted"})
                        failed_keys.add(p)

        checked_out = [p for p in candidates if p not in failed_keys]
        has_failed = bool(failed) or bool(missing_failed)
        err_msg = err or (
            str(data.get("error"))
            if has_failed and isinstance(data, dict) and data.get("error")
            else None
        )
        if has_failed and not err_msg:
            err_msg = f"checkout_or_add failed for {missing_failed or sorted(failed_keys)}."
        return CheckoutResult(
            success=overall_ok and not has_failed,
            checked_out_paths=checked_out,
            failed=failed,
            error=err_msg,
        )

    def serialize_blueprint(
        self,
        asset_path: str,
        depth: Literal["Minimal", "Standard", "Extended", "Complete"],
        max_nodes: int = MAX_BLUEPRINT_NODES,
    ) -> dict[str, Any]:
        if depth not in VALID_SERIALIZATION_DEPTHS:
            raise ValueError(
                f"Invalid serialization depth {depth!r}; expected one of {VALID_SERIALIZATION_DEPTHS}."
            )
        if isinstance(max_nodes, bool) or not isinstance(max_nodes, int) or max_nodes < 1:
            raise ValueError(
                f"max_nodes must be a positive integer, got {max_nodes!r}."
            )
        cap = min(max_nodes, MAX_BLUEPRINT_NODES)
        ok, data, err, _ms = self._run_payload(
            "serialize_blueprint",
            {"asset_path": asset_path, "depth": depth, "max_nodes": cap},
        )
        if not ok:
            raise RuntimeError(err or f"Failed to serialize blueprint: {asset_path}")
        return data
