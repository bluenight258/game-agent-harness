"""确定性 UE5 仿真适配器 (`SimUEAdapter`) — 完整实现 12 个 UEEngineAdapter 抽象方法。"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import copy
import json
import math
import os
from pathlib import Path
import random
import re
import threading
from typing import Any, Literal

from ue_harness.adapters.base import UEEngineAdapter
from ue_harness.adapters.ue5_live_bridge import validate_loopback_endpoint
from ue_harness.gateway.schema_validator import SchemaValidator
from ue_harness.mcp_host.blueprint_serializer import serialize_blueprint as _serialize_bp
from ue_harness.models import (
    AdapterResult,
    CheckoutResult,
    EngineRuntimeState,
    HealthStatus,
    SaveResult,
    SourceControlState,
    TransactionWriteError,
)
from ue_harness.transactions.readback import strip_pie_prefix
from ue_harness.transactions.tx_middleware import TransactionMiddleware

_UEDPIE_ID_RE = re.compile(r"\bUEDPIE_(\d+)_")


def _extract_pie_id(path: str) -> int | None:
    match = _UEDPIE_ID_RE.search(path)
    return int(match.group(1)) if match else None


class SimUEAdapter(UEEngineAdapter):
    """
    高保真确定性 UE5 仿真适配器：
    - 支持 JSON 持久化与跨实例重载（仅 `save_assets` / `save_current_level` 落盘，`end_transaction(commit=True)` 仅提交内存与脏包）；
    - 支持 `begin_transaction` / `modify_object` / `end_transaction` / `undo_last_transaction` LIFO 回滚栈；
    - 支持 PIE 隔离与单/双段 `UEDPIE_<id>_` 前缀归一化；
    - 支持静默空操作故障注入；
    - 支持 Source Control / OFPA (`__ExternalActors__` / `__ExternalObjects__`) 路径归一化与 OS 只读文件拦截；
    - 相同 `seed` 与相同调用序列保证确定性状态输出。
    """

    def __init__(
        self,
        *,
        state_file: str | Path | None = None,
        state_path: str | Path | None = None,
        persist_path: str | Path | None = None,
        workspace_root: str | Path | None = None,
        workspace: str | Path | None = None,
        project_root: str | Path | None = None,
        seed: int = 42,
        open_level: str = "/Game/Maps/Main",
        silent_noop_properties: Iterable[tuple[str, str] | str] | None = None,
        source_control_enforced: bool = False,
    ) -> None:
        raw_state = state_file or state_path or persist_path
        self._state_file: Path | None = Path(raw_state) if raw_state is not None else None
        raw_ws = workspace_root or workspace or project_root
        self._workspace_root: Path | None = Path(raw_ws) if raw_ws is not None else None
        self.seed = int(seed)
        self._rng = random.Random(self.seed)
        self._open_level = open_level
        self._source_control_enforced = bool(source_control_enforced)

        self._lock = threading.RLock()
        self._connected = False
        self._actors: dict[str, dict[str, Any]] = {}
        self._blueprints: dict[str, dict[str, Any]] = {}
        self._materials: dict[str, dict[str, Any]] = {}
        self._dirty_packages: list[str] = []
        self._sc_states: dict[str, SourceControlState] = {}
        self._sc_explicit_invalid: set[str] = set()

        self._tx_counter = 0
        self._tx_stack: list[tuple[str, str, dict[str, Any], int]] = []
        self._undo_stack: list[dict[str, Any]] = []

        self._pie_active = False
        self._pie_instance_index = 0
        self._pie_actors: dict[int, dict[str, dict[str, Any]]] = {}

        self._silent_noop_targets: set[tuple[str, str]] = set()
        if silent_noop_properties:
            for item in silent_noop_properties:
                if isinstance(item, tuple) and len(item) == 2:
                    self._silent_noop_targets.add((strip_pie_prefix(item[0]), item[1]))
                elif isinstance(item, str):
                    self._silent_noop_targets.add(("*", item))

    # ------------------------------------------------------------------
    # Path & Store Normalization Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _package_from_object(object_path: str) -> str:
        return TransactionMiddleware.extract_package_path(object_path)

    @classmethod
    def _normalize_sc_key(cls, raw_path: str) -> str:
        p = raw_path.strip().replace("\\", "/")
        while p.startswith("./"):
            p = p[2:]
        p = strip_pie_prefix(p)
        if ":" in p:
            p = p.split(":", 1)[0]
        for ext in (".uasset", ".umap"):
            if p.lower().endswith(ext):
                p = p[: -len(ext)]
                break
        if p.lower().startswith("content/"):
            p = "/Game/" + p[len("content/") :]
        elif p.startswith("__ExternalActors__/") or p.startswith("__ExternalObjects__/"):
            p = "/Game/" + p
        return cls._package_from_object(p) if p.startswith("/") else p

    def _disk_candidates_for_pkg(self, norm_pkg: str) -> list[Path]:
        if self._workspace_root is None or not norm_pkg.startswith("/Game/"):
            return []
        rel = norm_pkg[len("/Game/") :]
        base = self._workspace_root / "Content" / Path(*rel.split("/"))
        return [base.with_suffix(".uasset"), base.with_suffix(".umap")]

    def _is_disk_readonly(self, norm_pkg: str) -> bool:
        for candidate in self._disk_candidates_for_pkg(norm_pkg):
            if candidate.exists() and not os.access(candidate, os.W_OK):
                return True
        return False

    def _mark_dirty(self, package_path: str) -> None:
        if package_path and package_path not in self._dirty_packages:
            self._dirty_packages.append(package_path)

    def _take_snapshot(self) -> dict[str, Any]:
        return {
            "actors": copy.deepcopy(self._actors),
            "pie_actors": copy.deepcopy(self._pie_actors),
            "blueprints": copy.deepcopy(self._blueprints),
            "materials": copy.deepcopy(self._materials),
            "dirty_packages": list(self._dirty_packages),
        }

    def _restore_snapshot(self, snap: dict[str, Any]) -> None:
        self._actors = copy.deepcopy(snap["actors"])
        self._pie_actors = copy.deepcopy(snap["pie_actors"])
        self._blueprints = copy.deepcopy(snap["blueprints"])
        self._materials = copy.deepcopy(snap["materials"])
        self._dirty_packages = list(snap["dirty_packages"])

    def _resolve_store_and_key(
        self, object_path: str
    ) -> tuple[dict[str, dict[str, Any]], str]:
        pie_id = _extract_pie_id(object_path)
        canonical = strip_pie_prefix(object_path.strip())
        if pie_id is not None:
            store = self._pie_actors.setdefault(pie_id, {})
            return store, canonical
        return self._actors, canonical

    def _persist_to_disk(self) -> None:
        if self._state_file is None:
            return
        self._state_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "seed": self.seed,
            "open_level": self._open_level,
            "actors": self._actors,
            "blueprints": self._blueprints,
            "materials": self._materials,
        }
        tmp_path = self._state_file.with_suffix(".tmp")
        tmp_path.write_text(
            json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(tmp_path, self._state_file)

    # ------------------------------------------------------------------
    # Test / Fault-Injection / Inspection Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _coerce_vec3(
        val: Any,
        default: list[float],
        field_name: str,
        *,
        strict: bool = False,
    ) -> list[float]:
        if val is None:
            return list(default)
        if isinstance(val, Mapping):
            if len(val) != 3 or not all(isinstance(k, str) for k in val.keys()):
                if strict:
                    raise ValueError(
                        f"Invalid {field_name}={val!r}; expected 3-element finite numeric sequence or exact 3-key x/y/z dict."
                    )
                return list(default)
            lower_map = {k.lower(): v for k, v in val.items()}
            if len(lower_map) != 3:
                if strict:
                    raise ValueError(
                        f"Invalid {field_name}={val!r}; vector dict must not contain case-colliding keys."
                    )
                return list(default)
            if field_name == "rotation" and set(lower_map.keys()) == {"pitch", "yaw", "roll"}:
                seq: Any = [lower_map["pitch"], lower_map["yaw"], lower_map["roll"]]
            elif set(lower_map.keys()) == {"x", "y", "z"}:
                seq = [lower_map["x"], lower_map["y"], lower_map["z"]]
            else:
                if strict:
                    raise ValueError(
                        f"Invalid {field_name}={val!r}; expected 3-element finite numeric sequence or x/y/z dict."
                    )
                return list(default)
        elif isinstance(val, (list, tuple)):
            seq = val
        else:
            if strict:
                raise ValueError(
                    f"Invalid {field_name}={val!r}; expected 3-element finite numeric sequence."
                )
            return list(default)

        if len(seq) != 3:
            if strict:
                raise ValueError(
                    f"Invalid {field_name}={val!r}; expected 3-element finite numeric sequence."
                )
            return list(default)

        out: list[float] = []
        for item in seq:
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                if strict:
                    raise ValueError(
                        f"Invalid {field_name}={val!r}; expected finite numeric components."
                    )
                return list(default)
            fval = float(item)
            if not math.isfinite(fval):
                if strict:
                    raise ValueError(
                        f"Invalid {field_name}={val!r}; expected finite numeric components."
                    )
                return list(default)
            out.append(fval)
        if strict and field_name == "scale" and any(v == 0.0 for v in out):
            raise ValueError(
                f"Invalid {field_name}={val!r}; scale vector must not contain zero components."
            )
        return out

    def spawn_actor(
        self,
        actor_path: str,
        *,
        location: list[float] | tuple[float, ...] | None = None,
        rotation: list[float] | tuple[float, ...] | None = None,
        scale: list[float] | tuple[float, ...] | None = None,
        actor_class: str = "StaticMeshActor",
        **properties: Any,
    ) -> dict[str, Any]:
        """辅助方法：直接预置 Actor（非事务期间不自动标脏，便于测试前置造数）。"""
        with self._lock:
            canonical = strip_pie_prefix(actor_path.strip())
            loc = self._coerce_vec3(location, [0.0, 0.0, 0.0], "location", strict=False)
            rot = self._coerce_vec3(rotation, [0.0, 0.0, 0.0], "rotation", strict=False)
            scl = self._coerce_vec3(scale, [1.0, 1.0, 1.0], "scale", strict=False)
            record: dict[str, Any] = {
                "actor_path": canonical,
                "class": actor_class,
                "RelativeLocation": loc,
                "RelativeRotation": rot,
                "RelativeScale3D": scl,
            }
            for k, v in properties.items():
                record[k] = copy.deepcopy(v)

            pie_id = _extract_pie_id(actor_path)
            if pie_id is not None:
                self._pie_actors.setdefault(pie_id, {})[canonical] = copy.deepcopy(record)
            else:
                self._actors[canonical] = copy.deepcopy(record)
                if self._pie_active:
                    self._pie_actors.setdefault(self._pie_instance_index, {})[canonical] = copy.deepcopy(record)

            if self._tx_stack:
                pkg = self._package_from_object(canonical)
                self._mark_dirty(pkg)

            return copy.deepcopy(record)

    def remove_object(self, object_path: str) -> bool:
        """移除仿真对象（用于模拟 GC 回收或对象销毁边界；严格保持 Editor / PIE 双世界隔离）。"""
        with self._lock:
            pie_id = _extract_pie_id(object_path)
            canonical = strip_pie_prefix(object_path.strip())
            if pie_id is not None:
                pie_store = self._pie_actors.get(pie_id)
                if pie_store is None:
                    return False
                return pie_store.pop(canonical, None) is not None
            return self._actors.pop(canonical, None) is not None

    def set_pie_active(self, active: bool, pie_instance_index: int = 0) -> None:
        """切换 PIE 运行态；开启时克隆编辑器 Actor 至独立 PIE 命名空间。"""
        with self._lock:
            if active:
                self._pie_active = True
                self._pie_instance_index = int(pie_instance_index)
                self._pie_actors[self._pie_instance_index] = copy.deepcopy(self._actors)
            else:
                self._pie_active = False
                self._pie_actors.clear()

    def register_blueprint(
        self,
        asset_path: str,
        *,
        nodes: list[dict[str, Any]] | None = None,
        links: list[dict[str, Any]] | None = None,
        variables: list[dict[str, Any]] | None = None,
        functions: list[dict[str, Any]] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """注册或更新仿真蓝图图谱数据。"""
        with self._lock:
            pkg = self._package_from_object(asset_path)
            self._blueprints[pkg] = {
                "asset_path": pkg,
                "nodes": copy.deepcopy(nodes or []),
                "links": copy.deepcopy(links or []),
                "variables": copy.deepcopy(variables or []),
                "functions": copy.deepcopy(functions or []),
                "metadata": copy.deepcopy(metadata or {}),
                "compiled": True,
            }

    def inject_silent_noop(
        self, object_path: str, property_name: str, enabled: bool = True
    ) -> None:
        """注入或取消针对指定对象+属性的静默空操作故障。"""
        with self._lock:
            key = (strip_pie_prefix(object_path), property_name)
            if enabled:
                self._silent_noop_targets.add(key)
            else:
                self._silent_noop_targets.discard(key)

    def clear_silent_noops(self) -> None:
        with self._lock:
            self._silent_noop_targets.clear()

    def set_source_control_state(
        self,
        path: str,
        *,
        is_valid: bool = True,
        is_checked_out: bool = False,
        is_checked_out_other: bool = False,
        other_checked_out_user: str | None = None,
        other_user: str | None = None,
        is_added: bool = False,
        is_dirty: bool = False,
    ) -> None:
        """设置资产/OFPA 文件的模拟 Source Control 状态。"""
        with self._lock:
            norm = self._normalize_sc_key(path)
            holder = other_checked_out_user if other_checked_out_user is not None else other_user
            self._sc_states[norm] = SourceControlState(
                path=norm,
                is_valid=is_valid,
                is_checked_out=is_checked_out,
                is_checked_out_other=is_checked_out_other,
                other_checked_out_user=holder,
                is_added=is_added,
                is_dirty=is_dirty,
            )
            if not is_valid:
                self._sc_explicit_invalid.add(norm)
            else:
                self._sc_explicit_invalid.discard(norm)

    def configure_source_control(self, mapping: Mapping[str, Mapping[str, Any]]) -> None:
        with self._lock:
            for path, cfg in mapping.items():
                self.set_source_control_state(path, **dict(cfg))

    def lock_by_other(self, path: str, user: str = "other_user") -> None:
        self.set_source_control_state(
            path,
            is_valid=True,
            is_checked_out=False,
            is_checked_out_other=True,
            other_checked_out_user=user,
        )

    def unlock_source_control(self, path: str) -> None:
        self.set_source_control_state(
            path,
            is_valid=True,
            is_checked_out=False,
            is_checked_out_other=False,
            other_checked_out_user=None,
        )

    def set_source_control_enforcement(self, enabled: bool) -> None:
        with self._lock:
            self._source_control_enforced = bool(enabled)

    def undo_last_transaction(self) -> bool:
        """LIFO 弹出 Undo 栈并回滚最近一次已提交事务。"""
        with self._lock:
            if not self._undo_stack:
                return False
            snap = self._undo_stack.pop()
            self._restore_snapshot(snap)
            return True

    def undo(self) -> bool:
        return self.undo_last_transaction()

    # ------------------------------------------------------------------
    # UEEngineAdapter 12 Abstract Methods
    # ------------------------------------------------------------------

    def connect(self) -> HealthStatus:
        with self._lock:
            if self._state_file is not None and self._state_file.is_file():
                raw = json.loads(self._state_file.read_text(encoding="utf-8"))
                self._open_level = str(raw.get("open_level", self._open_level))
                self._actors = copy.deepcopy(raw.get("actors", {}))
                self._blueprints = copy.deepcopy(raw.get("blueprints", {}))
                self._materials = copy.deepcopy(raw.get("materials", {}))
                self._dirty_packages = []
            self._connected = True
            return HealthStatus(
                healthy=True,
                engine_version="5.8.4-Sim",
                endpoint="127.0.0.1",
                details={
                    "seed": self.seed,
                    "open_level": self._open_level,
                    "actor_count": len(self._actors),
                },
            )

    def get_state(self) -> EngineRuntimeState:
        with self._lock:
            return EngineRuntimeState(
                is_pie_active=self._pie_active,
                open_level=self._open_level,
                dirty_packages=list(self._dirty_packages),
                pie_instance_index=self._pie_instance_index,
                active_transaction_id=self._tx_stack[-1][0] if self._tx_stack else None,
                live_coding_enabled=True,
            )

    def begin_transaction(self, label: str) -> str:
        with self._lock:
            self._tx_counter += 1
            tx_id = f"tx-{self._tx_counter:04d}"
            self._tx_stack.append((tx_id, label, self._take_snapshot(), len(self._undo_stack)))
            return tx_id

    def end_transaction(self, tx_id: str, commit: bool) -> None:
        with self._lock:
            if not self._tx_stack:
                return
            idx = next(
                (i for i in range(len(self._tx_stack) - 1, -1, -1) if self._tx_stack[i][0] == tx_id),
                None,
            )
            if idx is None:
                return
            _active_id, _label, pre_snap, undo_depth = self._tx_stack[idx]
            del self._tx_stack[idx:]
            if commit:
                del self._undo_stack[undo_depth:]
                self._undo_stack.append(pre_snap)
            else:
                del self._undo_stack[undo_depth:]
                self._restore_snapshot(pre_snap)

    def modify_object(self, object_path: str) -> bool:
        with self._lock:
            store, canonical = self._resolve_store_and_key(object_path)
            if canonical not in store and canonical not in self._blueprints and canonical not in self._materials:
                return False
            pkg = self._package_from_object(canonical)
            self._mark_dirty(pkg)
            return True

    def read_property(self, object_path: str, property_name: str) -> Any:
        with self._lock:
            store, canonical = self._resolve_store_and_key(object_path)
            target = store.get(canonical)
            if target is None:
                pkg = self._package_from_object(canonical)
                target = self._blueprints.get(pkg) or self._materials.get(pkg)
            if target is None:
                raise TransactionWriteError(
                    f"Object not found during read_property: '{object_path}'.",
                    code="OBJECT_NOT_FOUND",
                    details={"object_path": object_path, "property_name": property_name},
                )
            if property_name in target:
                return copy.deepcopy(target[property_name])
            if property_name == "RelativeLocation" and "location" in target:
                return copy.deepcopy(target["location"])
            if property_name == "RelativeRotation" and "rotation" in target:
                return copy.deepcopy(target["rotation"])
            if property_name == "RelativeScale3D" and "scale" in target:
                return copy.deepcopy(target["scale"])
            return None

    def _is_silent_noop(self, object_path: str, property_name: str) -> bool:
        clean = strip_pie_prefix(object_path.strip())
        return (
            (clean, property_name) in self._silent_noop_targets
            or ("*", property_name) in self._silent_noop_targets
        )

    def execute_serial(
        self, action: str, params: dict[str, Any] | None, timeout_s: float = 30.0
    ) -> AdapterResult:
        with self._lock:
            if params is None:
                p: dict[str, Any] = {}
            elif not isinstance(params, dict):
                return AdapterResult(
                    success=False,
                    action=action,
                    error=f"Invalid params type {type(params).__name__}; expected dict or None.",
                )
            else:
                p = dict(params)

            if action == "spawn_actor":
                raw_actor_path = (
                    p.get("actor_path")
                    if p.get("actor_path") is not None
                    else p.get("object_path")
                )
                if not isinstance(raw_actor_path, str) or not raw_actor_path.strip():
                    return AdapterResult(
                        success=False, action=action, error="Missing actor_path"
                    )
                actor_path = raw_actor_path.strip()
                try:
                    loc_val = self._coerce_vec3(
                        p.get("location"), [0.0, 0.0, 0.0], "location", strict=True
                    )
                    rot_val = self._coerce_vec3(
                        p.get("rotation"), [0.0, 0.0, 0.0], "rotation", strict=True
                    )
                    scl_val = self._coerce_vec3(
                        p.get("scale"), [1.0, 1.0, 1.0], "scale", strict=True
                    )
                except (TypeError, ValueError) as exc:
                    return AdapterResult(success=False, action=action, error=str(exc))
                extra = {
                    k: v
                    for k, v in p.items()
                    if k not in {"actor_path", "object_path", "location", "rotation", "scale", "class", "actor_class"}
                }
                rec = self.spawn_actor(
                    actor_path,
                    location=loc_val,
                    rotation=rot_val,
                    scale=scl_val,
                    actor_class=str(p.get("class") or p.get("actor_class") or "StaticMeshActor"),
                    **extra,
                )
                return AdapterResult(success=True, action=action, data=rec)

            if action == "batch_spawn_static_meshes":
                base_path = str(p.get("actor_path") or p.get("object_path") or "").strip()
                if not base_path:
                    return AdapterResult(
                        success=False,
                        action=action,
                        error="Missing actor_path or object_path for batch_spawn_static_meshes.",
                    )

                raw_count = p.get("count")
                if isinstance(raw_count, bool) or not isinstance(raw_count, int) or raw_count < 1:
                    return AdapterResult(
                        success=False,
                        action=action,
                        error=f"Invalid count={raw_count!r}; expected a positive integer.",
                    )
                if raw_count > 10000:
                    return AdapterResult(
                        success=False,
                        action=action,
                        error=f"Invalid count={raw_count!r}; batch count exceeds maximum 10000.",
                    )
                try:
                    loc_val = self._coerce_vec3(
                        p.get("location"), [0.0, 0.0, 0.0], "location", strict=True
                    )
                    rot_val = self._coerce_vec3(
                        p.get("rotation"), [0.0, 0.0, 0.0], "rotation", strict=True
                    )
                    scl_val = self._coerce_vec3(
                        p.get("scale"), [1.0, 1.0, 1.0], "scale", strict=True
                    )
                except (TypeError, ValueError) as exc:
                    return AdapterResult(success=False, action=action, error=str(exc))

                store, canonical_base = self._resolve_store_and_key(base_path)
                actor_cls = str(p.get("class") or p.get("actor_class") or "StaticMeshActor")
                extra = {
                    k: v
                    for k, v in p.items()
                    if k
                    not in {
                        "actor_path",
                        "object_path",
                        "count",
                        "location",
                        "rotation",
                        "scale",
                        "class",
                        "actor_class",
                    }
                }
                spawned_paths: list[str] = []
                suffix = 0
                for idx in range(raw_count):
                    if idx == 0 and raw_count == 1 and canonical_base not in store:
                        cand = base_path
                    else:
                        while True:
                            cand = f"{base_path}_{suffix}"
                            suffix += 1
                            if strip_pie_prefix(cand.strip()) not in store:
                                break
                    self.spawn_actor(
                        cand,
                        location=loc_val,
                        rotation=rot_val,
                        scale=scl_val,
                        actor_class=actor_cls,
                        **extra,
                    )
                    self._mark_dirty(self._package_from_object(strip_pie_prefix(cand.strip())))
                    spawned_paths.append(cand)
                self._mark_dirty(self._package_from_object(self._open_level))
                return AdapterResult(
                    success=True,
                    action=action,
                    data={"actor_paths": spawned_paths, "count": len(spawned_paths)},
                )

            if action in (
                "set_actor_location",
                "set_actor_rotation",
                "set_actor_scale",
                "set_actor_property",
                "set_property",
                "write_property",
                "modify_and_write",
                "transactional_write",
                "set_material_parameter",
                "set_light_intensity",
            ):
                obj_path = str(p.get("actor_path") or p.get("object_path") or "")
                default_prop = {
                    "set_actor_location": "RelativeLocation",
                    "set_actor_rotation": "RelativeRotation",
                    "set_actor_scale": "RelativeScale3D",
                    "set_light_intensity": "Intensity",
                }.get(action, "RelativeLocation")
                raw_pn = p.get("property_name")
                raw_pa = p.get("property")
                prop_name = (
                    (raw_pn.strip() if isinstance(raw_pn, str) and raw_pn.strip() else None)
                    or (raw_pa.strip() if isinstance(raw_pa, str) and raw_pa.strip() else None)
                    or default_prop
                )
                if action == "set_actor_location":
                    val = p.get("location", p.get("value", p.get("expected_value")))
                elif action == "set_actor_rotation":
                    val = p.get("rotation", p.get("value", p.get("expected_value")))
                elif action == "set_actor_scale":
                    val = p.get("scale", p.get("value", p.get("expected_value")))
                elif action == "set_light_intensity":
                    val = p.get("value", p.get("expected_value"))
                else:
                    if prop_name == "RelativeRotation":
                        val = p.get("value", p.get("rotation", p.get("expected_value")))
                    elif prop_name == "RelativeScale3D":
                        val = p.get("value", p.get("scale", p.get("expected_value")))
                    else:
                        val = p.get("value", p.get("location", p.get("expected_value")))

                vector_prop_fields = {
                    "RelativeLocation": "location",
                    "RelativeRotation": "rotation",
                    "RelativeScale3D": "scale",
                }
                vector_actions = {
                    "set_actor_location",
                    "set_actor_rotation",
                    "set_actor_scale",
                    "set_actor_property",
                    "set_property",
                    "write_property",
                    "modify_and_write",
                    "transactional_write",
                }
                if action in vector_actions and prop_name in vector_prop_fields:
                    vec_field = vector_prop_fields[prop_name]
                    if val is None:
                        return AdapterResult(
                            success=False,
                            action=action,
                            error=f"Invalid {vec_field}=None; expected 3-element finite numeric sequence or dict.",
                        )
                    try:
                        val = self._coerce_vec3(
                            val,
                            [1.0, 1.0, 1.0] if vec_field == "scale" else [0.0, 0.0, 0.0],
                            vec_field,
                            strict=True,
                        )
                    except (TypeError, ValueError) as exc:
                        return AdapterResult(success=False, action=action, error=str(exc))

                if self._is_silent_noop(obj_path, prop_name):
                    return AdapterResult(
                        success=True,
                        action=action,
                        data={"silent_noop": True, "object_path": obj_path, "property_name": prop_name},
                    )

                store, canonical = self._resolve_store_and_key(obj_path)
                target = store.get(canonical)
                if target is None:
                    pkg = self._package_from_object(canonical)
                    target = self._materials.get(pkg) or self._blueprints.get(pkg)
                if target is None:
                    return AdapterResult(
                        success=False,
                        action=action,
                        error=f"Object not found: '{obj_path}'",
                    )

                if isinstance(val, (list, tuple)):
                    target[prop_name] = [
                        float(x)
                        if isinstance(x, (int, float)) and not isinstance(x, bool)
                        else copy.deepcopy(x)
                        for x in val
                    ]
                else:
                    target[prop_name] = copy.deepcopy(val)
                return AdapterResult(
                    success=True,
                    action=action,
                    data={"object_path": canonical, "property_name": prop_name, "value": copy.deepcopy(target[prop_name])},
                )

            if action == "start_pie":
                raw_idx = p.get("pie_instance_index", 0)
                if raw_idx is None:
                    idx = 0
                elif isinstance(raw_idx, bool) or not isinstance(raw_idx, int):
                    if (
                        isinstance(raw_idx, str)
                        and raw_idx.strip().isascii()
                        and raw_idx.strip().isdigit()
                    ):
                        idx = int(raw_idx.strip())
                    else:
                        return AdapterResult(
                            success=False,
                            action=action,
                            error=f"Invalid pie_instance_index={raw_idx!r}; expected a non-negative integer.",
                        )
                else:
                    idx = raw_idx
                if idx < 0:
                    return AdapterResult(
                        success=False,
                        action=action,
                        error=f"Invalid pie_instance_index={raw_idx!r}; expected a non-negative integer.",
                    )
                self.set_pie_active(True, pie_instance_index=idx)
                return AdapterResult(
                    success=True,
                    action=action,
                    data={"is_pie_active": True, "pie_instance_index": idx},
                )

            if action == "stop_pie":
                self.set_pie_active(False)
                return AdapterResult(
                    success=True,
                    action=action,
                    data={"is_pie_active": False},
                )

            if action in ("undo", "undo_last_transaction"):
                ok = self.undo_last_transaction()
                return AdapterResult(
                    success=ok,
                    action=action,
                    data={"undone": ok},
                    error=None if ok else "Undo stack is empty.",
                )

            if action == "create_blueprint":
                bp_path = str(p.get("asset_path") or "/Game/BP/BP_New")
                self.register_blueprint(
                    bp_path,
                    nodes=p.get("nodes"),
                    links=p.get("links"),
                    metadata={"parent_class": p.get("parent_class", "Actor")},
                )
                self._mark_dirty(self._package_from_object(bp_path))
                return AdapterResult(success=True, action=action, data={"asset_path": bp_path})

            if action == "add_blueprint_node":
                bp_path = self._package_from_object(str(p.get("asset_path") or ""))
                bp = self._blueprints.setdefault(
                    bp_path,
                    {"asset_path": bp_path, "nodes": [], "links": [], "variables": [], "functions": [], "metadata": {}},
                )
                node_id = str(p.get("node_id") or f"Node_{len(bp['nodes'])}")
                bp["nodes"].append({"id": node_id, "type": str(p.get("node_type") or "K2Node_CallFunction")})
                self._mark_dirty(bp_path)
                return AdapterResult(success=True, action=action, data={"asset_path": bp_path, "node_id": node_id})

            if action == "compile_blueprint":
                bp_path = self._package_from_object(str(p.get("asset_path") or ""))
                bp = self._blueprints.get(bp_path)
                if bp is not None:
                    bp["compiled"] = True
                return AdapterResult(success=True, action=action, data={"asset_path": bp_path, "compiled": True})

            if action == "create_material":
                mat_path = self._package_from_object(str(p.get("asset_path") or "/Game/Materials/M_New"))
                self._materials[mat_path] = {"asset_path": mat_path, **copy.deepcopy(p)}
                self._mark_dirty(mat_path)
                return AdapterResult(success=True, action=action, data={"asset_path": mat_path})

            if action == "recompile_material":
                return AdapterResult(success=True, action=action, data={"recompiled": True})

            if action == "remote_get_property":
                obj_path = str(p.get("object_path") or p.get("actor_path") or "").strip()
                prop_name = str(p.get("property_name") or p.get("property") or "").strip()
                if not obj_path or not prop_name:
                    return AdapterResult(
                        success=False,
                        action=action,
                        error="Missing object_path or property_name for remote_get_property.",
                    )
                try:
                    val = self.read_property(obj_path, prop_name)
                except TransactionWriteError as exc:
                    return AdapterResult(success=False, action=action, error=str(exc))
                return AdapterResult(
                    success=True,
                    action=action,
                    data={
                        "object_path": obj_path,
                        "property_name": prop_name,
                        "value": val,
                    },
                )

            if action == "probe_endpoint":
                raw_ep = p.get("endpoint")
                if not isinstance(raw_ep, str) or not raw_ep.strip():
                    return AdapterResult(
                        success=False,
                        action=action,
                        data={"ok": False, "healthy": False, "status_code": None},
                        error="Missing or empty endpoint for probe_endpoint.",
                    )
                try:
                    endpoint = validate_loopback_endpoint(raw_ep, "endpoint")
                except ValueError as exc:
                    return AdapterResult(
                        success=False,
                        action=action,
                        data={"ok": False, "endpoint": raw_ep, "healthy": False, "status_code": None},
                        error=str(exc),
                    )
                return AdapterResult(
                    success=True,
                    action=action,
                    data={
                        "ok": True,
                        "endpoint": endpoint,
                        "healthy": True,
                        "status_code": 200,
                        "open_level": self._open_level,
                        "is_pie_active": self._pie_active,
                    },
                )

            if action == "eval_python_expr":
                raw_expr = p.get("expression")
                if not isinstance(raw_expr, str) or not raw_expr.strip():
                    return AdapterResult(
                        success=False,
                        action=action,
                        error="Missing or empty expression for eval_python_expr.",
                    )
                expr = raw_expr.strip()
                if SchemaValidator._contains_banned_editor_level_library(expr):
                    return AdapterResult(
                        success=False,
                        action=action,
                        error="Deprecated 'EditorLevelLibrary' is banned in eval_python_expr.",
                    )
                return AdapterResult(
                    success=True,
                    action=action,
                    data={"ok": True, "action": action, "expression": expr, "params": p},
                )

            if action in ("get_scene_info", "get_state", "ping", "find_assets"):
                return AdapterResult(
                    success=True,
                    action=action,
                    data={
                        "open_level": self._open_level,
                        "is_pie_active": self._pie_active,
                        "actor_count": len(self._actors),
                        "dirty_packages": list(self._dirty_packages),
                        "actors": sorted(self._actors.keys()),
                    },
                )

            if action in (
                "execute_python",
                "delete_assets",
                "fix_up_redirectors",
                "write_source_file",
                "edit_source_file",
                "edit_ini",
                "edit_uproject",
                "write_file",
                "run_data_validation",
                "run_automation_tests",
                "capture_screenshot",
                "ubt_build",
                "compile_live_coding",
            ):
                return AdapterResult(
                    success=True,
                    action=action,
                    data={"ok": True, "action": action, "params": p},
                )

            if action == "save_current_level":
                sres = self.save_current_level()
                return AdapterResult(success=sres.success, action=action, data={"saved_paths": sres.saved_paths}, error=sres.error)

            if action == "save_assets":
                raw_paths = p.get("asset_paths", [])
                if not isinstance(raw_paths, (list, tuple)):
                    return AdapterResult(
                        success=False,
                        action=action,
                        error=f"Invalid 'asset_paths' for save_assets: expected a list or tuple of strings, got {type(raw_paths).__name__}.",
                    )
                sres = self.save_assets(list(raw_paths))
                return AdapterResult(success=sres.success, action=action, data={"saved_paths": sres.saved_paths}, error=sres.error)

            return AdapterResult(
                success=True,
                action=action,
                data={"ok": True, "action": action, "params": p},
            )

    def save_assets(self, asset_paths: list[str]) -> SaveResult:
        with self._lock:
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

            known_packages: set[str] = set(self._dirty_packages)
            known_packages.add(self._package_from_object(self._open_level))
            for k in self._actors:
                known_packages.add(self._package_from_object(k))
            for k in self._blueprints:
                known_packages.add(self._package_from_object(k))
            for k in self._materials:
                known_packages.add(self._package_from_object(k))
            for k in self._sc_states:
                known_packages.add(self._normalize_sc_key(k))

            normalized_targets: list[str] = []
            missing: list[str] = []
            readonly_failed: list[str] = []
            for raw_p in asset_paths:
                norm_pkg = self._normalize_sc_key(raw_p)
                if norm_pkg not in known_packages:
                    missing.append(raw_p)
                elif self._is_disk_readonly(norm_pkg):
                    readonly_failed.append(raw_p)
                else:
                    normalized_targets.append(norm_pkg)

            if missing:
                return SaveResult(
                    success=False,
                    failed_paths=missing,
                    error=f"Unknown asset path(s) cannot be saved: {missing}",
                )
            if readonly_failed:
                return SaveResult(
                    success=False,
                    failed_paths=readonly_failed,
                    error=f"Cannot overwrite read-only asset file(s): {readonly_failed}",
                )

            target_set = set(normalized_targets)
            self._dirty_packages = [
                pkg for pkg in self._dirty_packages if pkg not in target_set
            ]
            self._persist_to_disk()
            return SaveResult(success=True, saved_paths=list(asset_paths))

    def save_current_level(self) -> SaveResult:
        with self._lock:
            level_pkg = self._package_from_object(self._open_level)
            if self._is_disk_readonly(level_pkg):
                return SaveResult(
                    success=False,
                    failed_paths=[level_pkg],
                    error=f"Level file is read-only on disk: {level_pkg}",
                )
            self._dirty_packages = [
                pkg for pkg in self._dirty_packages if pkg != level_pkg
            ]
            self._persist_to_disk()
            return SaveResult(success=True, saved_paths=[level_pkg])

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
        with self._lock:
            result: dict[str, SourceControlState] = {}
            for raw_p in paths_list:
                norm = self._normalize_sc_key(raw_p)
                st = self._sc_states.get(norm)
                if st is None:
                    result[raw_p] = SourceControlState(path=norm, is_valid=True)
                else:
                    result[raw_p] = SourceControlState(
                        path=st.path,
                        is_valid=st.is_valid,
                        is_checked_out=st.is_checked_out,
                        is_checked_out_other=st.is_checked_out_other,
                        other_checked_out_user=st.other_checked_out_user,
                        is_added=st.is_added,
                        is_dirty=st.is_dirty,
                    )
            return result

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
        with self._lock:
            failed: dict[str, str] = {}
            norm_map: list[tuple[str, str]] = []
            for raw_p in paths_list:
                norm = self._normalize_sc_key(raw_p)
                norm_map.append((raw_p, norm))
                st = self._sc_states.get(norm)
                disk_ro = self._is_disk_readonly(norm)
                if st is not None and st.is_valid and st.is_checked_out_other:
                    failed[raw_p] = (
                        f"checked_out_other:{st.other_checked_out_user or 'unknown'}"
                    )
                elif st is not None and not st.is_valid and (
                    self._source_control_enforced or disk_ro or norm in self._sc_explicit_invalid
                ):
                    failed[raw_p] = "source_control_invalid_or_disconnected"
                elif disk_ro and (st is None or not st.is_checked_out):
                    failed[raw_p] = "os_readonly_file"

            if failed:
                return CheckoutResult(
                    success=False,
                    checked_out_paths=[],
                    failed=failed,
                    error=f"Source Control checkout_or_add failed: {failed}",
                )

            for _raw_p, norm in norm_map:
                existing = self._sc_states.get(norm)
                if existing is None:
                    self._sc_states[norm] = SourceControlState(
                        path=norm,
                        is_valid=True,
                        is_checked_out=True,
                        is_added=True,
                    )
                else:
                    was_untracked = not existing.is_checked_out and not existing.is_added
                    self._sc_states[norm] = SourceControlState(
                        path=norm,
                        is_valid=True,
                        is_checked_out=True,
                        is_checked_out_other=False,
                        other_checked_out_user=None,
                        is_added=existing.is_added or was_untracked,
                        is_dirty=existing.is_dirty,
                    )

            return CheckoutResult(
                success=True,
                checked_out_paths=paths_list,
                failed={},
            )

    def serialize_blueprint(
        self,
        asset_path: str,
        depth: Literal["Minimal", "Standard", "Extended", "Complete"],
        max_nodes: int = 5000,
    ) -> dict[str, Any]:
        with self._lock:
            pkg = self._package_from_object(asset_path)
            bp_data = self._blueprints.get(pkg)
            return _serialize_bp(
                blueprint=bp_data,
                asset_path=asset_path,
                depth=depth,
                max_nodes=max_nodes,
            )
