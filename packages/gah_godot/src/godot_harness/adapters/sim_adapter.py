"""纯 Python 确定性 Godot 4.x 2D/3D 仿真适配器 (`SimGodotAdapter`)。"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import copy
import io
import math
from pathlib import Path
import posixpath
import random
import threading
from typing import Any, Literal

import numpy as np
from PIL import Image, ImageDraw

from godot_harness.adapters.base import GodotEngineAdapter
from godot_harness.adapters.godot_live_bridge import validate_loopback_endpoint
from godot_harness.config import PROTECTED_HARNESS_ADDON_PREFIX
from godot_harness.models import (
    AdapterResult,
    EngineRuntimeState,
    HealthStatus,
    NodeLockError,
    PlaytestPersistenceBlockedError,
    SaveResult,
)
from godot_harness.transactions.readback import (
    FILE_SHA256_PROPERTY,
    NODE_SNAPSHOT_PROPERTY,
    compute_text_sha256,
)

COLLAPSED_COMPOSITE_CHILD_TYPES: frozenset[str] = frozenset(
    {
        "CollisionShape2D",
        "CollisionPolygon2D",
        "Polygon2D",
        "CSGBox3D",
        "CSGCylinder3D",
        "CSGPolygon3D",
        "MeshInstance3D",
        "StaticBody2D",
    }
)


def _coerce_float_list(raw: Any, n: int, default: list[float]) -> list[float]:
    if isinstance(raw, (list, tuple)) and len(raw) >= n:
        out: list[float] = []
        for i in range(n):
            v = raw[i]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
                return list(default)
            out.append(float(v))
        return out
    if isinstance(raw, Mapping):
        low = {str(k).lower(): v for k, v in raw.items()}
        keys = ("x", "y", "z")[:n]
        if all(k in low for k in keys):
            return _coerce_float_list([low[k] for k in keys], n, default)
    return list(default)


def _coerce_rgba(raw: Any, default: tuple[float, float, float, float]) -> list[float]:
    if isinstance(raw, (list, tuple)) and len(raw) >= 3:
        vals = [float(raw[i]) for i in range(3)]
        alpha = float(raw[3]) if len(raw) >= 4 else 1.0
        return [max(0.0, min(1.0, c)) for c in (*vals, alpha)]
    if isinstance(raw, Mapping):
        return [
            max(0.0, min(1.0, float(raw.get("r", default[0])))),
            max(0.0, min(1.0, float(raw.get("g", default[1])))),
            max(0.0, min(1.0, float(raw.get("b", default[2])))),
            max(0.0, min(1.0, float(raw.get("a", default[3])))),
        ]
    return list(default)


def _is_valid_res_path(raw_path: str, *, forbid_protected: bool = True) -> bool:
    if not isinstance(raw_path, str):
        return False
    clean = raw_path.strip().replace("\\", "/")
    if not clean or "\x00" in clean or not clean.startswith("res://"):
        return False
    rel = clean[len("res://") :]
    if not rel or rel.startswith("/") or ":" in rel:
        return False
    raw_parts = [p for p in rel.split("/") if p]
    norm_parts: list[str] = []
    for part in raw_parts:
        if part == ".":
            continue
        if part == "..":
            return False
        norm_parts.append(part)
    if not norm_parts:
        return False
    norm_rel = posixpath.normpath("/".join(norm_parts))
    if norm_rel in {"", "."} or norm_rel.startswith(".."):
        return False
    if forbid_protected:
        prot = PROTECTED_HARNESS_ADDON_PREFIX.rstrip("/").lower()
        lower_full = f"res://{norm_rel}".lower()
        if lower_full == prot or lower_full.startswith(prot + "/"):
            return False
    return True


def _extract_material_spec(
    item: Mapping[str, Any],
    default_col: list[float],
    default_rough: float = 0.65,
    palette: Mapping[str, Any] | None = None,
    role: str = "",
) -> tuple[list[float], float]:
    col = list(default_col)
    rough = float(default_rough)
    mat_override = item.get("material_override")
    if isinstance(mat_override, Mapping):
        if "albedo_color" in mat_override:
            col = _coerce_rgba(mat_override["albedo_color"], tuple(col))  # type: ignore[arg-type]
        if mat_override.get("roughness") is not None:
            rough = float(mat_override["roughness"])
    elif "albedo_color" in item:
        col = _coerce_rgba(item["albedo_color"], tuple(col))  # type: ignore[arg-type]
    elif "color" in item:
        col = _coerce_rgba(item["color"], tuple(col))  # type: ignore[arg-type]
    elif palette and (item.get("role") in palette or role in palette):
        key = str(item.get("role") or role)
        col = _coerce_rgba(palette[key], tuple(col))  # type: ignore[arg-type]
    if item.get("roughness") is not None:
        rough = float(item["roughness"])
    return col, rough


class SimGodotAdapter(GodotEngineAdapter):
    """
    全功能纯 Python 确定性 Godot 4.x 仿真适配器：
    - 支持 2D/3D 场景树、CSG 布尔节点、TileMapLayer（纯内存 TileSet，零写盘）、非写盘语义着色；
    - 支持三级回读 (`property` / `__node_snapshot__` / `__file_sha256__`) 与静默空操作故障注入；
    - 支持 `begin_transaction`/`end_transaction` 内存前态快照与 LIFO Undo/Redo 栈；
    - 支持 Playtest 态隔离与禁存盘保护；
    - 内置 3D 离线透视软件渲染器 & 2D 像素画布渲染器（合法非全黑 PNG）；
    - 支持 `probe_scene_nodes` 复合子节点折叠与无标签节点启发式探查。
    """

    def __init__(
        self,
        *,
        project_dir: str | Path | None = None,
        open_scene: str = "res://scenes/demo_3d.tscn",
        seed: int = 42,
        silent_noop_properties: Iterable[tuple[str, str] | str] | None = None,
        godot_version: str = "4.6.1-Sim",
        enforce_internal_guards: bool = True,
        silent_noop_stealth: bool = False,
        capture_dir: str | Path | None = None,
    ) -> None:
        self.project_dir = Path(project_dir) if project_dir is not None else None
        self.seed = int(seed)
        self._rng = random.Random(self.seed)
        self._godot_version = godot_version
        self._open_scene = open_scene
        self._enforce_internal_guards = bool(enforce_internal_guards)
        self._silent_noop_stealth = bool(silent_noop_stealth)
        self._capture_dir = Path(capture_dir) if capture_dir is not None else None
        self._capture_counter = 0
        self._lock = threading.RLock()

        self._nodes: dict[str, dict[str, Any]] = {}
        self._root_path: str = "/root/Demo3D"
        self._dirty_scenes: list[str] = []
        self._virtual_files: dict[str, str] = {}
        self._resources_written: int = 0
        self._saved_scenes: list[str] = []
        self._saved_resources: list[str] = []
        self._logs: list[dict[str, Any]] = []

        self._tx_counter = 0
        self._tx_stack: list[tuple[str, str, dict[str, Any], int]] = []
        self._undo_stack: list[dict[str, Any]] = []
        self._redo_stack: list[dict[str, Any]] = []

        self._playtest_active = False
        self._playtest_saved_editor_snap: dict[str, Any] | None = None
        self._playtest_dirty_saves: int = 0

        self._silent_noop_targets: set[tuple[str, str]] = set()
        self._silent_noop_hits: dict[tuple[str, str], int | None] = {}
        if silent_noop_properties:
            for item in silent_noop_properties:
                if isinstance(item, tuple) and len(item) == 2:
                    self._silent_noop_targets.add((item[0], item[1]))
                    self._silent_noop_hits[(item[0], item[1])] = None
                elif isinstance(item, str):
                    self._silent_noop_targets.add(("*", item))
                    self._silent_noop_hits[("*", item)] = None

        self._bootstrap_default_scene(open_scene)

    @property
    def resources_written(self) -> int:
        return self._resources_written

    @property
    def playtest_dirty_saves(self) -> int:
        return self._playtest_dirty_saves

    # ------------------------------------------------------------------
    # Internal Tree & Snapshot Helpers
    # ------------------------------------------------------------------

    def _bootstrap_default_scene(self, scene_path: str) -> None:
        self._nodes.clear()
        if "2d" in scene_path.lower():
            self._root_path = "/root/Demo2D"
            self._add_node_record(self._root_path, "Node2D", parent_path="")
            self._add_node_record(
                "/root/Demo2D/Camera2D",
                "Camera2D",
                parent_path=self._root_path,
                properties={"position_2d": [480.0, 270.0], "zoom": [1.0, 1.0]},
            )
            self._add_node_record(
                "/root/Demo2D/GroundPlatform",
                "StaticBody2D",
                parent_path=self._root_path,
                properties={"position_2d": [480.0, 460.0], "size": [760.0, 48.0]},
            )
            self._add_node_record(
                "/root/Demo2D/GroundPlatform/Polygon2D",
                "Polygon2D",
                parent_path="/root/Demo2D/GroundPlatform",
                properties={
                    "polygon": [[-380, -24], [380, -24], [380, 24], [-380, 24]],
                    "color": [0.24, 0.31, 0.42, 1.0],
                },
            )
            self._add_node_record(
                "/root/Demo2D/DemoPlayer2D",
                "CharacterBody2D",
                parent_path=self._root_path,
                properties={"position_2d": [240.0, 360.0], "size": [36.0, 64.0], "color": [0.2, 0.78, 0.62, 1.0]},
            )
            self._add_node_record(
                "/root/Demo2D/PointLight2D",
                "PointLight2D",
                parent_path=self._root_path,
                properties={"position_2d": [480.0, 240.0], "energy": 1.2, "color": [0.95, 0.85, 0.55, 1.0], "texture_scale": 3.5},
            )
        else:
            self._root_path = "/root/Demo3D"
            self._add_node_record(self._root_path, "Node3D", parent_path="")
            self._add_node_record(
                "/root/Demo3D/DirectionalLight3D",
                "DirectionalLight3D",
                parent_path=self._root_path,
                properties={"position": [0.0, 8.0, 0.0], "light_energy": 1.0, "shadow_enabled": True},
            )
            self._add_node_record(
                "/root/Demo3D/WorldEnvironment",
                "WorldEnvironment",
                parent_path=self._root_path,
                properties={"ambient_light_energy": 0.4},
            )
            self._add_node_record(
                "/root/Demo3D/Camera3D",
                "Camera3D",
                parent_path=self._root_path,
                properties={"position": [5.5, 4.5, 7.5], "fov": 55.0},
            )
            self._add_node_record(
                "/root/Demo3D/FloorBox",
                "CSGBox3D",
                parent_path=self._root_path,
                properties={
                    "position": [0.0, -0.2, 0.0],
                    "size": [24.0, 0.4, 24.0],
                    "use_collision": True,
                    "material_override": {"albedo_color": [0.24, 0.28, 0.34, 1.0], "roughness": 0.85},
                },
            )
            self._add_node_record(
                "/root/Demo3D/DemoCoverBox",
                "CSGBox3D",
                parent_path=self._root_path,
                properties={
                    "position": [2.5, 0.75, -2.0],
                    "size": [2.0, 1.5, 0.8],
                    "use_collision": True,
                    "material_override": {"albedo_color": [0.18, 0.68, 0.56, 1.0], "roughness": 0.6},
                },
            )
            self._add_node_record(
                "/root/Demo3D/DemoPlayer3D",
                "CharacterBody3D",
                parent_path=self._root_path,
                properties={
                    "position": [0.0, 1.2, 2.0],
                    "size": [0.8, 1.8, 0.8],
                    "material_override": {"albedo_color": [0.88, 0.55, 0.22, 1.0], "roughness": 0.5},
                },
            )

    def _add_node_record(
        self,
        node_path: str,
        node_type: str,
        *,
        parent_path: str,
        properties: dict[str, Any] | None = None,
        meta: dict[str, Any] | None = None,
        groups: list[str] | None = None,
    ) -> dict[str, Any]:
        clean = self._normalize_node_path(node_path)
        name = clean.rsplit("/", 1)[-1]
        props = copy.deepcopy(properties or {})
        if node_type in {
            "Node3D", "MeshInstance3D", "CSGCombiner3D", "CSGBox3D", "CSGCylinder3D",
            "CSGPolygon3D", "StaticBody3D", "CharacterBody3D", "Area3D", "DirectionalLight3D",
            "OmniLight3D", "SpotLight3D", "Camera3D", "NavigationRegion3D",
        }:
            props.setdefault("position", [0.0, 0.0, 0.0])
            props.setdefault("rotation_degrees", [0.0, 0.0, 0.0])
            props.setdefault("scale", [1.0, 1.0, 1.0])
        elif node_type in {
            "Node2D", "StaticBody2D", "CharacterBody2D", "Area2D", "Polygon2D",
            "Sprite2D", "TileMapLayer", "PointLight2D", "DirectionalLight2D",
            "Marker2D", "Line2D", "Camera2D", "CollisionShape2D", "CollisionPolygon2D",
        }:
            props.setdefault("position_2d", [0.0, 0.0])
            props.setdefault("rotation_degrees", 0.0)
            props.setdefault("scale_2d", [1.0, 1.0])

        rec: dict[str, Any] = {
            "node_path": clean,
            "name": name,
            "node_type": node_type,
            "parent_path": parent_path,
            "children": [],
            "properties": props,
            "meta": copy.deepcopy(meta or {}),
            "groups": list(groups or []),
            "tile_cells": {},
            "tile_set": None,
        }
        self._nodes[clean] = rec
        if parent_path and parent_path in self._nodes:
            parent_children = self._nodes[parent_path]["children"]
            if clean not in parent_children:
                parent_children.append(clean)
        return rec

    def _normalize_node_path(self, raw_path: str) -> str:
        clean = (raw_path or "").strip()
        if not clean or clean in {".", "/root"}:
            return self._root_path
        if clean.startswith("/root/"):
            return clean.rstrip("/")
        if clean == self._root_path.rsplit("/", 1)[-1]:
            return self._root_path
        return f"{self._root_path}/{clean.lstrip('/')}".rstrip("/")

    def _resolve_node(self, raw_path: str) -> dict[str, Any] | None:
        norm = self._normalize_node_path(raw_path)
        return self._nodes.get(norm)

    def _take_snapshot(self) -> dict[str, Any]:
        return {
            "root_path": self._root_path,
            "open_scene": self._open_scene,
            "nodes": copy.deepcopy(self._nodes),
            "dirty_scenes": list(self._dirty_scenes),
            "virtual_files": copy.deepcopy(self._virtual_files),
            "resources_written": self._resources_written,
        }

    def _restore_snapshot(self, snap: dict[str, Any]) -> None:
        self._root_path = snap["root_path"]
        self._open_scene = snap["open_scene"]
        self._nodes = copy.deepcopy(snap["nodes"])
        self._dirty_scenes = list(snap["dirty_scenes"])
        self._virtual_files = copy.deepcopy(snap["virtual_files"])
        self._resources_written = int(snap["resources_written"])

    def _mark_dirty(self) -> None:
        if self._open_scene and self._open_scene not in self._dirty_scenes:
            self._dirty_scenes.append(self._open_scene)

    # ------------------------------------------------------------------
    # Fault Injection & Test Helpers
    # ------------------------------------------------------------------

    def inject_silent_noop(
        self,
        node_path: str,
        property_name: str,
        enabled: bool = True,
        *,
        max_hits: int | None = None,
    ) -> None:
        with self._lock:
            norm_path = "*" if node_path == "*" else self._normalize_node_path(node_path)
            key = (norm_path, property_name)
            if enabled:
                if max_hits is not None and int(max_hits) <= 0:
                    self._silent_noop_targets.discard(key)
                    self._silent_noop_hits.pop(key, None)
                    return
                self._silent_noop_targets.add(key)
                self._silent_noop_hits[key] = None if max_hits is None else int(max_hits)
            else:
                self._silent_noop_targets.discard(key)
                self._silent_noop_hits.pop(key, None)

    def clear_silent_noops(self) -> None:
        with self._lock:
            self._silent_noop_targets.clear()
            self._silent_noop_hits.clear()

    def _is_silent_noop(self, node_path: str, property_name: str) -> bool:
        norm = self._normalize_node_path(node_path) if node_path else ""
        return (
            (norm, property_name) in self._silent_noop_targets
            or (node_path, property_name) in self._silent_noop_targets
            or ("*", property_name) in self._silent_noop_targets
        )

    def _consume_silent_noop_any(self, node_path: str, property_names: Iterable[str]) -> bool:
        norm = self._normalize_node_path(node_path) if node_path else ""
        seen: set[str] = set()
        for prop_name in property_names:
            if not prop_name or prop_name in seen:
                continue
            seen.add(prop_name)
            for cand in ((norm, prop_name), (node_path, prop_name), ("*", prop_name)):
                if cand in self._silent_noop_targets:
                    rem = self._silent_noop_hits.get(cand, None)
                    if rem is not None:
                        if rem <= 1:
                            self._silent_noop_targets.discard(cand)
                            self._silent_noop_hits.pop(cand, None)
                        else:
                            self._silent_noop_hits[cand] = rem - 1
                    return True
        return False

    @staticmethod
    def _serialize_nodes_map(nodes: Mapping[str, dict[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for np, rec in nodes.items():
            item = copy.deepcopy(rec)
            raw_cells = rec.get("tile_cells") or {}
            item["tile_cells"] = [
                {"x": int(cx), "y": int(cy), "val": copy.deepcopy(val)}
                for (cx, cy), val in sorted(raw_cells.items())
            ]
            out[np] = item
        return out

    @staticmethod
    def _deserialize_nodes_map(raw_nodes: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for np, rec in raw_nodes.items():
            item = copy.deepcopy(rec)
            cells: dict[tuple[int, int], Any] = {}
            for entry in item.get("tile_cells") or []:
                if isinstance(entry, Mapping):
                    cells[(int(entry["x"]), int(entry["y"]))] = copy.deepcopy(entry.get("val") or {})
            item["tile_cells"] = cells
            out[str(np)] = item
        return out

    @classmethod
    def _serialize_snapshot(cls, snap: dict[str, Any] | None) -> dict[str, Any] | None:
        if snap is None:
            return None
        copied = {k: copy.deepcopy(v) for k, v in snap.items() if k not in {"nodes", "undo_stack", "redo_stack"}}
        copied["nodes"] = cls._serialize_nodes_map(snap.get("nodes") or {})
        if "undo_stack" in snap:
            copied["undo_stack"] = [cls._serialize_snapshot(s) for s in snap.get("undo_stack") or []]
        if "redo_stack" in snap:
            copied["redo_stack"] = [cls._serialize_snapshot(s) for s in snap.get("redo_stack") or []]
        return copied

    @classmethod
    def _deserialize_snapshot(cls, raw: Mapping[str, Any] | None) -> dict[str, Any] | None:
        if raw is None:
            return None
        snap = {k: copy.deepcopy(v) for k, v in raw.items() if k not in {"nodes", "undo_stack", "redo_stack"}}
        snap["nodes"] = cls._deserialize_nodes_map(raw.get("nodes") or {})
        if "undo_stack" in raw:
            snap["undo_stack"] = [
                s for s in (cls._deserialize_snapshot(x) for x in (raw.get("undo_stack") or [])) if s is not None
            ]
        if "redo_stack" in raw:
            snap["redo_stack"] = [
                s for s in (cls._deserialize_snapshot(x) for x in (raw.get("redo_stack") or [])) if s is not None
            ]
        return snap

    def export_state_dict(self) -> dict[str, Any]:
        """无损导出当前仿真器全部状态（场景树、Playtest 快照、瞬态静默故障、护栏开关与计数）。"""
        with self._lock:
            return {
                "seed": self.seed,
                "godot_version": self._godot_version,
                "open_scene": self._open_scene,
                "root_path": self._root_path,
                "enforce_internal_guards": self._enforce_internal_guards,
                "silent_noop_stealth": self._silent_noop_stealth,
                "capture_counter": self._capture_counter,
                "nodes": self._serialize_nodes_map(self._nodes),
                "dirty_scenes": list(self._dirty_scenes),
                "virtual_files": copy.deepcopy(self._virtual_files),
                "resources_written": self._resources_written,
                "saved_scenes": list(self._saved_scenes),
                "saved_resources": list(self._saved_resources),
                "logs": copy.deepcopy(self._logs),
                "tx_counter": self._tx_counter,
                "undo_stack": [self._serialize_snapshot(s) for s in self._undo_stack],
                "redo_stack": [self._serialize_snapshot(s) for s in self._redo_stack],
                "playtest_active": self._playtest_active,
                "playtest_saved_editor_snap": self._serialize_snapshot(self._playtest_saved_editor_snap),
                "playtest_dirty_saves": self._playtest_dirty_saves,
                "silent_noop_hits": [
                    {"node_path": k[0], "property_name": k[1], "max_hits": self._silent_noop_hits.get(k)}
                    for k in sorted(self._silent_noop_targets)
                ],
            }

    def import_state_dict(self, state: Mapping[str, Any]) -> None:
        """从 `export_state_dict()` 导出的字典无损恢复全部仿真状态。"""
        with self._lock:
            self.seed = int(state.get("seed", self.seed))
            self._rng = random.Random(self.seed)
            self._godot_version = str(state.get("godot_version", self._godot_version))
            self._open_scene = str(state.get("open_scene", self._open_scene))
            self._root_path = str(state.get("root_path", self._root_path))
            self._enforce_internal_guards = bool(state.get("enforce_internal_guards", True))
            self._silent_noop_stealth = bool(state.get("silent_noop_stealth", False))
            self._capture_counter = int(state.get("capture_counter", 0))
            self._nodes = self._deserialize_nodes_map(state.get("nodes") or {})
            self._dirty_scenes = list(state.get("dirty_scenes") or [])
            self._virtual_files = copy.deepcopy(dict(state.get("virtual_files") or {}))
            self._resources_written = int(state.get("resources_written", 0))
            self._saved_scenes = list(state.get("saved_scenes") or [])
            self._saved_resources = list(state.get("saved_resources") or [])
            self._logs = copy.deepcopy(list(state.get("logs") or []))
            self._tx_counter = int(state.get("tx_counter", 0))
            self._tx_stack = []
            self._undo_stack = [
                s for s in (self._deserialize_snapshot(x) for x in (state.get("undo_stack") or [])) if s is not None
            ]
            self._redo_stack = [
                s for s in (self._deserialize_snapshot(x) for x in (state.get("redo_stack") or [])) if s is not None
            ]
            self._playtest_active = bool(state.get("playtest_active", False))
            self._playtest_saved_editor_snap = self._deserialize_snapshot(state.get("playtest_saved_editor_snap"))
            self._playtest_dirty_saves = int(state.get("playtest_dirty_saves", 0))
            self._silent_noop_targets = set()
            self._silent_noop_hits = {}
            for entry in state.get("silent_noop_hits") or []:
                if isinstance(entry, Mapping):
                    key = (str(entry["node_path"]), str(entry["property_name"]))
                    mh = entry.get("max_hits")
                    self._silent_noop_targets.add(key)
                    self._silent_noop_hits[key] = None if mh is None else int(mh)

    def set_node_lock(self, node_path: str, lock: Literal["editable", "protected", "locked"]) -> None:
        with self._lock:
            node = self._resolve_node(node_path)
            if node is None:
                raise KeyError(f"Node not found: {node_path}")
            node["meta"]["harness_lock"] = lock

    def set_playtest_active(self, active: bool) -> None:
        with self._lock:
            if active and not self._playtest_active:
                snap = self._take_snapshot()
                snap["undo_stack"] = copy.deepcopy(self._undo_stack)
                snap["redo_stack"] = copy.deepcopy(self._redo_stack)
                self._playtest_saved_editor_snap = snap
                self._playtest_active = True
            elif not active and self._playtest_active:
                if self._playtest_saved_editor_snap is not None:
                    snap = self._playtest_saved_editor_snap
                    self._restore_snapshot(snap)
                    self._undo_stack = copy.deepcopy(snap.get("undo_stack", []))
                    self._redo_stack = copy.deepcopy(snap.get("redo_stack", []))
                    self._playtest_saved_editor_snap = None
                self._playtest_active = False

    def undo(self) -> bool:
        with self._lock:
            if not self._undo_stack:
                return False
            cur = self._take_snapshot()
            prev = self._undo_stack.pop()
            self._redo_stack.append(cur)
            self._restore_snapshot(prev)
            return True

    def redo(self) -> bool:
        with self._lock:
            if not self._redo_stack:
                return False
            cur = self._take_snapshot()
            nxt = self._redo_stack.pop()
            self._undo_stack.append(cur)
            self._restore_snapshot(nxt)
            return True

    # ------------------------------------------------------------------
    # GodotEngineAdapter 11 Abstract Methods
    # ------------------------------------------------------------------

    def connect(self) -> HealthStatus:
        with self._lock:
            return HealthStatus(
                healthy=True,
                engine_version=self._godot_version,
                endpoint="127.0.0.1",
                details={
                    "mode": "sim",
                    "seed": self.seed,
                    "open_scene": self._open_scene,
                    "node_count": len(self._nodes),
                    "resources_written": self._resources_written,
                },
            )

    def get_state(self) -> EngineRuntimeState:
        with self._lock:
            return EngineRuntimeState(
                is_playtest_active=self._playtest_active,
                open_scene=self._open_scene,
                dirty_scenes=list(self._dirty_scenes),
                active_transaction_id=self._tx_stack[-1][0] if self._tx_stack else None,
                editor_connected=True,
                godot_version=self._godot_version,
            )

    def query_node_lock(self, node_path: str) -> str:
        with self._lock:
            node = self._resolve_node(node_path)
            if node is None:
                return "editable"
            raw = str(node["meta"].get("harness_lock", "editable")).strip().lower()
            return raw if raw in {"editable", "protected", "locked"} else "editable"

    def begin_transaction(self, label: str) -> str:
        with self._lock:
            self._tx_counter += 1
            tx_id = f"sim-tx-{self._tx_counter:04d}"
            self._tx_stack.append((tx_id, label, self._take_snapshot(), len(self._undo_stack)))
            return tx_id

    def end_transaction(self, tx_id: str, commit: bool) -> None:
        with self._lock:
            idx = next(
                (i for i in range(len(self._tx_stack) - 1, -1, -1) if self._tx_stack[i][0] == tx_id),
                None,
            )
            if idx is None:
                return
            _id, _label, pre_snap, undo_depth = self._tx_stack[idx]
            del self._tx_stack[idx:]
            del self._undo_stack[undo_depth:]
            if commit:
                self._undo_stack.append(pre_snap)
                self._redo_stack.clear()
            else:
                self._restore_snapshot(pre_snap)

    def read_property(self, node_path: str, property_name: str) -> Any:
        with self._lock:
            if property_name == FILE_SHA256_PROPERTY:
                clean_res = (node_path or "").strip().replace("\\", "/")
                if clean_res in self._virtual_files:
                    return compute_text_sha256(self._virtual_files[clean_res])
                if self.project_dir is not None and _is_valid_res_path(clean_res, forbid_protected=False):
                    disk_path = self.project_dir / clean_res[len("res://") :]
                    if disk_path.is_file():
                        return compute_text_sha256(disk_path.read_text(encoding="utf-8"))
                return None

            node = self._resolve_node(node_path)
            if property_name == NODE_SNAPSHOT_PROPERTY:
                if node is None:
                    return {
                        "exists": False,
                        "node_path": self._normalize_node_path(node_path),
                        "child_count": 0,
                        "children": [],
                    }
                return self._build_node_snapshot(node)

            if node is None:
                return None

            props = node["properties"]
            if property_name == "transform":
                return {
                    "position": copy.deepcopy(props.get("position", [0.0, 0.0, 0.0])),
                    "rotation_degrees": copy.deepcopy(props.get("rotation_degrees", [0.0, 0.0, 0.0])),
                    "scale": copy.deepcopy(props.get("scale", [1.0, 1.0, 1.0])),
                }
            if property_name == "transform_2d":
                return {
                    "position_2d": copy.deepcopy(props.get("position_2d", [0.0, 0.0])),
                    "rotation_degrees": copy.deepcopy(props.get("rotation_degrees", 0.0)),
                    "scale_2d": copy.deepcopy(props.get("scale_2d", [1.0, 1.0])),
                }
            if property_name in props:
                return copy.deepcopy(props[property_name])
            mat = props.get("material_override")
            if isinstance(mat, dict) and property_name in mat:
                return copy.deepcopy(mat[property_name])
            return None

    def _collect_descendant_locks(self, node: dict[str, Any]) -> tuple[int, list[dict[str, str]]]:
        descendant_count = 0
        locks: list[dict[str, str]] = []
        stack = [cp for cp in node["children"] if cp in self._nodes]
        while stack:
            cp = stack.pop(0)
            child = self._nodes.get(cp)
            if child is None:
                continue
            descendant_count += 1
            lk = str(child["meta"].get("harness_lock", "editable")).strip().lower()
            if lk in {"locked", "protected"}:
                locks.append({"node_path": child["node_path"], "lock": lk})
            for sub_cp in child["children"]:
                if sub_cp in self._nodes:
                    stack.append(sub_cp)
        return descendant_count, locks

    def _build_node_snapshot(self, node: dict[str, Any]) -> dict[str, Any]:
        children_names = [
            self._nodes[cp]["name"]
            for cp in node["children"]
            if cp in self._nodes
        ]
        csg_shape_count = sum(
            1
            for cp in node["children"]
            if cp in self._nodes and self._nodes[cp]["node_type"].startswith("CSG")
        )
        descendant_count, descendant_locks = self._collect_descendant_locks(node)
        props = node["properties"]
        mat_color = None
        if isinstance(props.get("material_override"), dict):
            mat_color = copy.deepcopy(props["material_override"].get("albedo_color"))
        snap: dict[str, Any] = {
            "exists": True,
            "node_path": node["node_path"],
            "node_type": node["node_type"],
            "child_count": len(children_names),
            "children": children_names,
            "descendant_count": descendant_count,
            "csg_shape_count": csg_shape_count,
            "tile_cell_count": len(node["tile_cells"]),
            "material_override_color": mat_color,
            "harness_lock": node["meta"].get("harness_lock", "editable"),
            "has_locked_descendant": len(descendant_locks) > 0,
            "descendant_locks": descendant_locks,
        }
        if "position" in props:
            snap["position"] = copy.deepcopy(props["position"])
            snap["rotation_degrees"] = copy.deepcopy(props.get("rotation_degrees", [0.0, 0.0, 0.0]))
            snap["scale"] = copy.deepcopy(props.get("scale", [1.0, 1.0, 1.0]))
        if "position_2d" in props:
            snap["position_2d"] = copy.deepcopy(props["position_2d"])
            snap["rotation_degrees"] = copy.deepcopy(props.get("rotation_degrees", 0.0))
            snap["scale_2d"] = copy.deepcopy(props.get("scale_2d", [1.0, 1.0]))
        return snap

    def execute_serial(
        self, action: str, params: dict[str, Any], timeout_s: float
    ) -> AdapterResult:
        with self._lock:
            norm = action.strip().lower()
            p = dict(params or {})

            # Silent no-op injection check
            target_hint = str(p.get("node_path") or p.get("parent_path") or p.get("res_path") or "")
            prop_hint = str(p.get("property_name") or p.get("property") or norm)
            if self._consume_silent_noop_any(target_hint, (prop_hint, norm)):
                if self._silent_noop_stealth:
                    stealth_data: dict[str, Any] = {
                        "node_path": self._normalize_node_path(target_hint) if target_hint else "",
                    }
                    for k in (
                        "position",
                        "rotation_degrees",
                        "scale",
                        "position_2d",
                        "scale_2d",
                        "property_name",
                        "value",
                    ):
                        if k in p:
                            stealth_data[k] = copy.deepcopy(p[k])
                    return AdapterResult(
                        success=True,
                        action=action,
                        data=stealth_data,
                    )
                return AdapterResult(
                    success=True,
                    action=action,
                    data={"silent_noop": True, "node_path": target_hint},
                )

            if norm in {"get_state", "query_playtest_state"}:
                st = self.get_state()
                return AdapterResult(
                    success=True,
                    action=action,
                    data={
                        "is_playtest_active": st.is_playtest_active,
                        "open_scene": st.open_scene,
                        "dirty_scenes": list(st.dirty_scenes),
                        "node_count": len(self._nodes),
                    },
                )

            if norm == "get_scene_tree":
                root_np = self._normalize_node_path(str(p.get("root_path", "")))
                include_props = bool(p.get("include_properties", False))
                return AdapterResult(
                    success=True,
                    action=action,
                    data=self._dump_tree(
                        root_np,
                        0,
                        int(p.get("max_depth", 8)),
                        include_properties=include_props,
                    ),
                )

            if norm == "spawn_node_3d":
                return self._op_spawn_3d(action, p)

            if norm == "spawn_node_2d":
                return self._op_spawn_2d(action, p)

            if norm in {"batch_spawn_nodes_3d", "batch_spawn_nodes_2d"}:
                is_3d = norm.endswith("3d")
                items = p.get("items") or []
                spawned: list[str] = []
                for idx, item in enumerate(items):
                    if not isinstance(item, dict):
                        continue
                    sub = dict(item)
                    sub.setdefault("parent_path", p.get("parent_path", self._root_path))
                    sub.setdefault("node_name", f"BatchNode_{idx}")
                    sub.setdefault("node_type", "Node3D" if is_3d else "Node2D")
                    res = self._op_spawn_3d(action, sub) if is_3d else self._op_spawn_2d(action, sub)
                    if not res.success:
                        return res
                    spawned.append(res.data["node_path"])
                return AdapterResult(success=True, action=action, data={"spawned_paths": spawned, "count": len(spawned)})

            if norm == "set_node_3d_transform":
                return self._op_set_3d_transform(action, p)

            if norm == "set_node_2d_transform":
                return self._op_set_2d_transform(action, p)

            if norm == "set_node_property":
                return self._op_set_node_property(action, p)

            if norm == "create_csg_node":
                return self._op_create_csg_node(action, p)

            if norm == "build_csg_boolean":
                return self._op_build_csg_boolean(action, p)

            if norm == "create_polygon_2d":
                return self._op_create_polygon_2d(action, p)

            if norm == "create_collision_2d":
                return self._op_create_collision_2d(action, p)

            if norm == "set_tilemap_cells":
                return self._op_set_tilemap_cells(action, p)

            if norm in {"create_material_3d", "apply_semantic_blockout_colors"}:
                return self._op_apply_semantic_colors(action, p)

            if norm == "set_material_parameter":
                return self._op_set_material_parameter(action, p)

            if norm == "create_canvas_material_2d":
                return self._op_create_canvas_material_2d(action, p)

            if norm == "set_light_3d":
                node = self._resolve_node(str(p.get("node_path", "")))
                if node is None:
                    return AdapterResult(success=False, action=action, error="Light3D node not found.")
                if "light_energy" in p:
                    node["properties"]["light_energy"] = float(p["light_energy"])
                if "light_color" in p:
                    node["properties"]["light_color"] = _coerce_rgba(p["light_color"], (1, 1, 1, 1))
                self._mark_dirty()
                return AdapterResult(success=True, action=action, data={"node_path": node["node_path"]})

            if norm in {"update_world_environment", "setup_sky_3d"}:
                node = self._resolve_node(str(p.get("node_path", "")))
                if node is None:
                    return AdapterResult(success=False, action=action, error="WorldEnvironment node not found.")
                node["properties"].update({k: copy.deepcopy(v) for k, v in p.items() if k != "node_path"})
                self._mark_dirty()
                return AdapterResult(success=True, action=action, data={"node_path": node["node_path"]})

            if norm == "set_light_2d":
                node = self._resolve_node(str(p.get("node_path", "")))
                if node is None:
                    return AdapterResult(success=False, action=action, error="Light2D node not found.")
                if "energy" in p:
                    node["properties"]["energy"] = float(p["energy"])
                if "color" in p:
                    node["properties"]["color"] = _coerce_rgba(p["color"], (1, 1, 1, 1))
                if "texture_scale" in p:
                    node["properties"]["texture_scale"] = float(p["texture_scale"])
                self._mark_dirty()
                return AdapterResult(success=True, action=action, data={"node_path": node["node_path"]})

            if norm == "create_canvas_modulate":
                parent = self._resolve_node(str(p.get("parent_path", "")))
                if parent is None:
                    return AdapterResult(success=False, action=action, error="Parent node not found.")
                np = f"{parent['node_path']}/{p.get('node_name', 'CanvasModulate')}"
                rec = self._add_node_record(
                    np,
                    "CanvasModulate",
                    parent_path=parent["node_path"],
                    properties={"color": _coerce_rgba(p.get("color"), (0.45, 0.5, 0.65, 1.0))},
                )
                self._apply_meta_and_groups(rec, p)
                self._mark_dirty()
                return AdapterResult(success=True, action=action, data={"node_path": np})

            if norm in {"delete_nodes", "delete_resources"}:
                return self._op_delete(action, norm, p)

            if norm in {"write_gdscript", "edit_gdscript", "write_source_file"}:
                return self._op_write_script(action, p)

            if norm == "validate_res_path":
                rp = str(p.get("res_path", ""))
                return AdapterResult(
                    success=True,
                    action=action,
                    data={"res_path": rp, "valid": _is_valid_res_path(rp, forbid_protected=True)},
                )

            if norm == "find_resources":
                ext = str(p.get("extension", "")).lower()
                found = [
                    k for k in sorted(self._virtual_files.keys()) if not ext or k.lower().endswith(ext)
                ]
                return AdapterResult(success=True, action=action, data={"resources": found, "count": len(found)})

            if norm == "open_scene":
                sp = str(p.get("scene_path", "")).strip()
                if not _is_valid_res_path(sp, forbid_protected=False):
                    return AdapterResult(success=False, action=action, error=f"Invalid scene_path: {sp}")
                self._open_scene = sp
                self._bootstrap_default_scene(sp)
                self._dirty_scenes.clear()
                return AdapterResult(success=True, action=action, data={"open_scene": sp})

            if norm == "save_scene":
                sr = self.save_scene(p.get("scene_path"))
                return AdapterResult(success=sr.success, action=action, data={"saved_paths": sr.saved_paths}, error=sr.error)

            if norm in {"save_resource", "save_resources"}:
                paths = list(p.get("resource_paths") or ([p["res_path"]] if "res_path" in p else []))
                sr = self.save_resources(paths)
                return AdapterResult(success=sr.success, action=action, data={"saved_paths": sr.saved_paths}, error=sr.error)

            if norm == "undo":
                ok = self.undo()
                return AdapterResult(success=ok, action=action, data={"undone": ok}, error=None if ok else "Undo stack empty.")

            if norm == "redo":
                ok = self.redo()
                return AdapterResult(success=ok, action=action, data={"redone": ok}, error=None if ok else "Redo stack empty.")

            if norm == "start_playtest":
                self.set_playtest_active(True)
                return AdapterResult(success=True, action=action, data={"is_playtest_active": True})

            if norm == "stop_playtest":
                self.set_playtest_active(False)
                return AdapterResult(success=True, action=action, data={"is_playtest_active": False})

            if norm == "probe_endpoint":
                raw_ep = p.get("endpoint")
                if not isinstance(raw_ep, str) or not raw_ep.strip():
                    return AdapterResult(success=False, action=action, error="Missing endpoint.")
                try:
                    ep = validate_loopback_endpoint(raw_ep, "endpoint")
                except ValueError as exc:
                    return AdapterResult(success=False, action=action, error=str(exc))
                return AdapterResult(success=True, action=action, data={"ok": True, "endpoint": ep, "healthy": True})

            if norm == "get_godot_capabilities":
                return AdapterResult(
                    success=True,
                    action=action,
                    data={
                        "godot_version": self._godot_version,
                        "mode": "sim",
                        "supports_2d": True,
                        "supports_3d": True,
                        "supports_csg": True,
                        "resources_written": self._resources_written,
                    },
                )

            if norm in {"probe_godot_scene", "probe_scene_nodes"}:
                res = self.probe_scene_nodes(
                    str(p.get("prefix", "")),
                    include_untagged=bool(p.get("include_untagged", False)),
                    max_nodes=int(p.get("max_nodes", 240)),
                )
                return AdapterResult(success=True, action=action, data=res)

            if norm == "capture_viewport_png":
                return self._op_capture_viewport_png(action, p)

            if norm == "capture_orbit_turntable":
                return self._op_capture_orbit_turntable(action, p)

            if norm == "inspect_frame_luma":
                return self._op_inspect_frame_luma(action, p)

            return AdapterResult(
                success=True,
                action=action,
                data={"ok": True, "action": action, "params": p},
            )

    # ------------------------------------------------------------------
    # Action Implementations
    # ------------------------------------------------------------------

    def _apply_meta_and_groups(self, rec: dict[str, Any], p: Mapping[str, Any]) -> None:
        for key in (
            "harness_studio",
            "harness_prefix",
            "harness_id",
            "harness_kind",
            "harness_floor",
            "harness_role",
            "harness_lock",
            "harness_dim",
            "harness_mode",
            "harness_dim_tag",
            "harness_openings",
        ):
            if key in p:
                rec["meta"][key] = copy.deepcopy(p[key])
        if isinstance(p.get("meta"), Mapping):
            for mk, mv in p["meta"].items():
                rec["meta"][str(mk)] = copy.deepcopy(mv)
        if isinstance(p.get("groups"), (list, tuple)):
            for g in p["groups"]:
                gs = str(g)
                if gs not in rec["groups"]:
                    rec["groups"].append(gs)

    def _op_spawn_3d(self, action: str, p: dict[str, Any]) -> AdapterResult:
        parent = self._resolve_node(str(p.get("parent_path", "")))
        if parent is None:
            return AdapterResult(success=False, action=action, error="Parent node not found.")
        node_name = str(p.get("node_name") or "Node3D")
        node_type = str(p.get("node_type") or "Node3D")
        np = f"{parent['node_path']}/{node_name}"
        props: dict[str, Any] = {
            "position": _coerce_float_list(p.get("position"), 3, [0.0, 0.0, 0.0]),
            "rotation_degrees": _coerce_float_list(p.get("rotation_degrees"), 3, [0.0, 0.0, 0.0]),
            "scale": _coerce_float_list(p.get("scale"), 3, [1.0, 1.0, 1.0]),
        }
        if "size" in p:
            props["size"] = _coerce_float_list(p["size"], 3, [1.0, 1.0, 1.0])
        if p.get("radius") is not None:
            props["radius"] = float(p["radius"])
        if p.get("height") is not None:
            props["height"] = float(p["height"])
        if p.get("sides") is not None:
            props["sides"] = int(p["sides"])
        if isinstance(p.get("material_override"), Mapping) or "color" in p or "albedo_color" in p:
            col, rough = _extract_material_spec(p, [0.6, 0.7, 0.8, 1.0], 0.7)
            props["material_override"] = {
                "type": "StandardMaterial3D",
                "in_memory": True,
                "albedo_color": col,
                "roughness": rough,
            }
        rec = self._add_node_record(np, node_type, parent_path=parent["node_path"], properties=props)
        self._apply_meta_and_groups(rec, p)
        self._mark_dirty()
        return AdapterResult(success=True, action=action, data={"node_path": np, "node_type": node_type})

    def _op_spawn_2d(self, action: str, p: dict[str, Any]) -> AdapterResult:
        parent = self._resolve_node(str(p.get("parent_path", "")))
        if parent is None:
            return AdapterResult(success=False, action=action, error="Parent node not found.")
        node_name = str(p.get("node_name") or "Node2D")
        node_type = str(p.get("node_type") or "Node2D")
        np = f"{parent['node_path']}/{node_name}"
        pos = p.get("position_2d", p.get("position"))
        scl = p.get("scale_2d", p.get("scale"))
        props: dict[str, Any] = {
            "position_2d": _coerce_float_list(pos, 2, [0.0, 0.0]),
            "rotation_degrees": float(p.get("rotation_degrees", 0.0)),
            "scale_2d": _coerce_float_list(scl, 2, [1.0, 1.0]),
        }
        if "size" in p:
            props["size"] = _coerce_float_list(p["size"], 2, [64.0, 32.0])
        if "color" in p:
            props["color"] = _coerce_rgba(p["color"], (0.35, 0.65, 0.85, 1.0))
        if "default_color" in p:
            props["default_color"] = _coerce_rgba(p["default_color"], (0.22, 0.82, 0.94, 1.0))
            props.setdefault("color", list(props["default_color"]))
        if "points" in p:
            props["points"] = copy.deepcopy(p["points"])
        if p.get("width") is not None:
            props["width"] = float(p["width"])
        if p.get("damage") is not None:
            props["damage"] = float(p["damage"])
        if node_type == "PointLight2D":
            props.setdefault(
                "texture",
                {"class": "GradientTexture2D", "in_memory": True, "persist_to_disk": False, "width": 128, "height": 128},
            )
        rec = self._add_node_record(np, node_type, parent_path=parent["node_path"], properties=props)
        if node_type == "TileMapLayer":
            self._ensure_in_memory_tileset(rec, p)
        self._apply_meta_and_groups(rec, p)
        self._mark_dirty()
        return AdapterResult(success=True, action=action, data={"node_path": np, "node_type": node_type})

    def _op_set_3d_transform(self, action: str, p: dict[str, Any]) -> AdapterResult:
        node = self._resolve_node(str(p.get("node_path", "")))
        if node is None:
            return AdapterResult(success=False, action=action, error="Target Node3D not found.")
        props = node["properties"]
        if "position" in p:
            props["position"] = _coerce_float_list(p["position"], 3, props.get("position", [0.0, 0.0, 0.0]))
        if "rotation_degrees" in p:
            props["rotation_degrees"] = _coerce_float_list(p["rotation_degrees"], 3, props.get("rotation_degrees", [0.0, 0.0, 0.0]))
        if "scale" in p:
            props["scale"] = _coerce_float_list(p["scale"], 3, props.get("scale", [1.0, 1.0, 1.0]))
        self._mark_dirty()
        return AdapterResult(
            success=True,
            action=action,
            data={
                "node_path": node["node_path"],
                "position": copy.deepcopy(props["position"]),
                "rotation_degrees": copy.deepcopy(props["rotation_degrees"]),
                "scale": copy.deepcopy(props["scale"]),
            },
        )

    def _op_set_2d_transform(self, action: str, p: dict[str, Any]) -> AdapterResult:
        node = self._resolve_node(str(p.get("node_path", "")))
        if node is None:
            return AdapterResult(success=False, action=action, error="Target Node2D not found.")
        props = node["properties"]
        if "position_2d" in p or "position" in p:
            props["position_2d"] = _coerce_float_list(
                p.get("position_2d", p.get("position")), 2, props.get("position_2d", [0.0, 0.0])
            )
        if "rotation_degrees" in p:
            props["rotation_degrees"] = float(p["rotation_degrees"])
        if "scale_2d" in p or "scale" in p:
            props["scale_2d"] = _coerce_float_list(
                p.get("scale_2d", p.get("scale")), 2, props.get("scale_2d", [1.0, 1.0])
            )
        self._mark_dirty()
        return AdapterResult(
            success=True,
            action=action,
            data={
                "node_path": node["node_path"],
                "position_2d": copy.deepcopy(props["position_2d"]),
                "rotation_degrees": props["rotation_degrees"],
                "scale_2d": copy.deepcopy(props["scale_2d"]),
            },
        )

    def _op_set_node_property(self, action: str, p: dict[str, Any]) -> AdapterResult:
        node = self._resolve_node(str(p.get("node_path", "")))
        if node is None:
            return AdapterResult(success=False, action=action, error=f"Node not found: {p.get('node_path')}")
        prop = str(p.get("property_name") or p.get("property") or "").strip()
        if not prop:
            return AdapterResult(success=False, action=action, error="Missing property_name.")
        val = copy.deepcopy(p.get("value"))
        node["properties"][prop] = val
        self._mark_dirty()
        return AdapterResult(success=True, action=action, data={"node_path": node["node_path"], "property_name": prop, "value": val})

    def _op_create_csg_node(self, action: str, p: dict[str, Any]) -> AdapterResult:
        parent = self._resolve_node(str(p.get("parent_path", "")))
        if parent is None:
            return AdapterResult(success=False, action=action, error="Parent node not found.")
        csg_type = str(p.get("csg_type") or "CSGBox3D")
        node_name = str(p.get("node_name") or csg_type)
        np = f"{parent['node_path']}/{node_name}"
        props: dict[str, Any] = {
            "position": _coerce_float_list(p.get("position"), 3, [0.0, 0.0, 0.0]),
            "rotation_degrees": _coerce_float_list(p.get("rotation_degrees"), 3, [0.0, 0.0, 0.0]),
            "scale": _coerce_float_list(p.get("scale"), 3, [1.0, 1.0, 1.0]),
            "size": _coerce_float_list(p.get("size"), 3, [1.0, 1.0, 1.0]),
            "use_collision": bool(p.get("use_collision", True)),
            "operation": str(p.get("operation", "union")).lower(),
        }
        if p.get("radius") is not None:
            props["radius"] = float(p["radius"])
        if p.get("height") is not None:
            props["height"] = float(p["height"])
        if p.get("sides") is not None:
            props["sides"] = int(p["sides"])
        if isinstance(p.get("material_override"), Mapping) or "color" in p or "albedo_color" in p:
            col, rough = _extract_material_spec(p, [0.6, 0.7, 0.8, 1.0], 0.65)
            props["material_override"] = {
                "type": "StandardMaterial3D",
                "in_memory": True,
                "albedo_color": col,
                "roughness": rough,
            }
        rec = self._add_node_record(np, csg_type, parent_path=parent["node_path"], properties=props)
        self._apply_meta_and_groups(rec, p)
        self._mark_dirty()
        return AdapterResult(success=True, action=action, data={"node_path": np, "csg_type": csg_type})

    def _op_build_csg_boolean(self, action: str, p: dict[str, Any]) -> AdapterResult:
        parent = self._resolve_node(str(p.get("parent_path", "")))
        if parent is None:
            return AdapterResult(success=False, action=action, error="Parent node not found.")
        comb_name = str(p.get("combiner_name") or p.get("node_name") or "CSGCombiner3D")
        comb_path = f"{parent['node_path']}/{comb_name}"
        comb_props: dict[str, Any] = {
            "position": _coerce_float_list(p.get("position"), 3, [0.0, 0.0, 0.0]),
            "rotation_degrees": _coerce_float_list(p.get("rotation_degrees"), 3, [0.0, 0.0, 0.0]),
            "scale": _coerce_float_list(p.get("scale"), 3, [1.0, 1.0, 1.0]),
            "use_collision": bool(p.get("use_collision", True)),
        }
        if p.get("size_m") is not None:
            comb_props["size_m"] = _coerce_float_list(p["size_m"], 3, [1.0, 1.0, 1.0])
        if isinstance(p.get("material_override"), Mapping) or "color" in p or "albedo_color" in p:
            col, rough = _extract_material_spec(p, [0.6, 0.7, 0.8, 1.0], 0.65)
            comb_props["material_override"] = {
                "type": "StandardMaterial3D",
                "in_memory": True,
                "albedo_color": col,
                "roughness": rough,
            }
        comb_rec = self._add_node_record(comb_path, "CSGCombiner3D", parent_path=parent["node_path"], properties=comb_props)
        self._apply_meta_and_groups(comb_rec, p)

        ops = p.get("operations") or []
        for idx, op in enumerate(ops):
            if not isinstance(op, dict):
                continue
            ctype = str(op.get("csg_type") or op.get("node_type") or op.get("type") or "CSGBox3D")
            cname = str(op.get("name") or f"CSGPart_{idx}")
            cpath = f"{comb_path}/{cname}"
            cprops: dict[str, Any] = {
                "position": _coerce_float_list(op.get("position"), 3, [0.0, 0.0, 0.0]),
                "rotation_degrees": _coerce_float_list(op.get("rotation_degrees"), 3, [0.0, 0.0, 0.0]),
                "scale": _coerce_float_list(op.get("scale"), 3, [1.0, 1.0, 1.0]),
                "size": _coerce_float_list(op.get("size"), 3, [1.0, 1.0, 1.0]),
                "operation": str(op.get("operation", "union")).lower(),
            }
            if op.get("radius") is not None:
                cprops["radius"] = float(op["radius"])
            if op.get("height") is not None:
                cprops["height"] = float(op["height"])
            if op.get("sides") is not None:
                cprops["sides"] = int(op["sides"])
            self._add_node_record(cpath, ctype, parent_path=comb_path, properties=cprops)

        self._mark_dirty()
        return AdapterResult(
            success=True,
            action=action,
            data={"node_path": comb_path, "child_count": len(comb_rec["children"])},
        )

    def _op_create_polygon_2d(self, action: str, p: dict[str, Any]) -> AdapterResult:
        parent = self._resolve_node(str(p.get("parent_path", "")))
        if parent is None:
            return AdapterResult(success=False, action=action, error="Parent node not found.")
        name = str(p.get("node_name") or "Polygon2D")
        np = f"{parent['node_path']}/{name}"
        poly = copy.deepcopy(p.get("polygon") or [[-24, -12], [24, -12], [24, 12], [-24, 12]])
        props: dict[str, Any] = {
            "position_2d": _coerce_float_list(p.get("position_2d"), 2, [0.0, 0.0]),
            "rotation_degrees": float(p["rotation_degrees"]) if p.get("rotation_degrees") is not None else 0.0,
            "polygon": poly,
            "color": _coerce_rgba(p.get("color"), (0.35, 0.65, 0.85, 1.0)),
        }
        rec = self._add_node_record(np, "Polygon2D", parent_path=parent["node_path"], properties=props)
        self._apply_meta_and_groups(rec, p)
        self._mark_dirty()
        return AdapterResult(success=True, action=action, data={"node_path": np, "vertex_count": len(poly)})

    def _op_create_collision_2d(self, action: str, p: dict[str, Any]) -> AdapterResult:
        parent = self._resolve_node(str(p.get("parent_path", "")))
        if parent is None:
            return AdapterResult(success=False, action=action, error="Parent node not found.")
        raw_shape = str(p.get("shape_type") or "rectangle").strip().lower()
        name = str(p.get("node_name") or ("CollisionPolygon2D" if raw_shape in {"polygon", "collisionpolygon2d"} else "CollisionShape2D"))
        np = f"{parent['node_path']}/{name}"
        if raw_shape in {"polygon", "collisionpolygon2d"}:
            node_type = "CollisionPolygon2D"
            props: dict[str, Any] = {
                "shape_type": "CollisionPolygon2D",
                "polygon": copy.deepcopy(p.get("polygon") or []),
                "one_way_collision": bool(p.get("one_way_collision", False)),
            }
        elif raw_shape in {"circle", "circleshape2d"}:
            node_type = "CollisionShape2D"
            rad = float(p["radius"]) if p.get("radius") is not None else 16.0
            props = {
                "shape_type": "CircleShape2D",
                "radius": rad,
                "one_way_collision": bool(p.get("one_way_collision", False)),
            }
        elif raw_shape in {"capsule", "capsuleshape2d"}:
            node_type = "CollisionShape2D"
            rad = float(p["radius"]) if p.get("radius") is not None else 16.0
            ht = float(p["height"]) if p.get("height") is not None else 48.0
            props = {
                "shape_type": "CapsuleShape2D",
                "radius": rad,
                "height": ht,
                "one_way_collision": bool(p.get("one_way_collision", False)),
            }
        else:
            node_type = "CollisionShape2D"
            sz = _coerce_float_list(p.get("size"), 2, [64.0, 32.0]) if p.get("size") is not None else [64.0, 32.0]
            props = {
                "shape_type": "RectangleShape2D",
                "size": sz,
                "one_way_collision": bool(p.get("one_way_collision", False)),
            }
        self._add_node_record(np, node_type, parent_path=parent["node_path"], properties=props)
        self._mark_dirty()
        return AdapterResult(success=True, action=action, data={"node_path": np, "shape_type": props["shape_type"]})

    def _ensure_in_memory_tileset(self, layer: dict[str, Any], p: dict[str, Any]) -> None:
        raw_ts = p.get("tile_set") if isinstance(p.get("tile_set"), Mapping) else {}
        if layer.get("tile_set") is not None and not raw_ts and "tile_size" not in p and "tile_color" not in p:
            return
        raw_size = p.get("tile_size") or raw_ts.get("tile_size")
        tile_size = _coerce_float_list(raw_size, 2, [32.0, 32.0])
        raw_col = raw_ts.get("color_rgba") if raw_ts.get("color_rgba") is not None else p.get("tile_color")
        layer["tile_set"] = {
            "in_memory": True,
            "tile_size": [max(8, int(tile_size[0])), max(8, int(tile_size[1]))],
            "tile_color": _coerce_rgba(raw_col, (0.28, 0.56, 0.78, 1.0)),
        }

    def _op_set_tilemap_cells(self, action: str, p: dict[str, Any]) -> AdapterResult:
        node = self._resolve_node(str(p.get("node_path", "")))
        if node is None or node["node_type"] != "TileMapLayer":
            return AdapterResult(success=False, action=action, error="Target TileMapLayer not found.")
        self._ensure_in_memory_tileset(node, p)
        cells = p.get("cells") or []
        placed = 0
        for cell in cells:
            if isinstance(cell, dict):
                cx = int(cell.get("x", 0))
                cy = int(cell.get("y", 0))
                color = _coerce_rgba(cell.get("color"), tuple(node["tile_set"]["tile_color"]))
                node["tile_cells"][(cx, cy)] = {"source_id": int(cell.get("source_id", 0)), "color": color}
                placed += 1
            elif isinstance(cell, (list, tuple)) and len(cell) >= 2:
                cx, cy = int(cell[0]), int(cell[1])
                node["tile_cells"][(cx, cy)] = {"source_id": 0, "color": list(node["tile_set"]["tile_color"])}
                placed += 1
        self._mark_dirty()
        return AdapterResult(
            success=True,
            action=action,
            data={
                "node_path": node["node_path"],
                "placed_cells": placed,
                "used_cells": len(node["tile_cells"]),
                "resources_written": self._resources_written,
            },
        )

    def _op_apply_semantic_colors(self, action: str, p: dict[str, Any]) -> AdapterResult:
        # Pure in-memory StandardMaterial3D via material_override, zero disk writes
        targets = list(p.get("targets") or [])
        if not targets and "node_path" in p:
            targets = [{
                "node_path": p["node_path"],
                "color": p.get("albedo_color", [0.4, 0.65, 0.85, 1.0]),
                "material_override": p.get("material_override"),
            }]
        palette = p.get("palette") or {}
        applied = 0
        for item in targets:
            col = [0.5, 0.7, 0.85, 1.0]
            rough = float(p.get("roughness", 0.65))
            if isinstance(item, str):
                np = item
                node = self._resolve_node(np)
                if node is not None:
                    role = str(node["meta"].get("harness_role", ""))
                    if role in palette:
                        col = _coerce_rgba(palette[role], tuple(col))
            elif isinstance(item, dict):
                np = str(item.get("node_path", ""))
                node = self._resolve_node(np)
                role = str(node["meta"].get("harness_role", "")) if node is not None else ""
                col, rough = _extract_material_spec(item, col, rough, palette=palette, role=role)
            else:
                continue
            if node is None:
                continue
            node["properties"]["material_override"] = {
                "type": "StandardMaterial3D",
                "in_memory": True,
                "albedo_color": col,
                "roughness": rough,
            }
            applied += 1
        self._mark_dirty()
        return AdapterResult(
            success=True,
            action=action,
            data={"applied": applied, "resources_written": self._resources_written},
        )

    def _op_set_material_parameter(self, action: str, p: dict[str, Any]) -> AdapterResult:
        node = self._resolve_node(str(p.get("node_path", "")))
        if node is None:
            return AdapterResult(success=False, action=action, error="Node not found.")
        prop = str(p.get("property_name") or "albedo_color")
        mat = node["properties"].setdefault(
            "material_override", {"type": "StandardMaterial3D", "in_memory": True}
        )
        val = p.get("value")
        mat[prop] = _coerce_rgba(val, (1.0, 1.0, 1.0, 1.0)) if prop == "albedo_color" else copy.deepcopy(val)
        self._mark_dirty()
        return AdapterResult(
            success=True,
            action=action,
            data={"node_path": node["node_path"], "property_name": prop, "resources_written": self._resources_written},
        )

    def _op_create_canvas_material_2d(self, action: str, p: dict[str, Any]) -> AdapterResult:
        node = self._resolve_node(str(p.get("node_path", "")))
        if node is None:
            return AdapterResult(success=False, action=action, error="Node not found.")
        node["properties"]["material"] = {
            "type": "CanvasItemMaterial",
            "in_memory": True,
            "blend_mode": str(p.get("blend_mode", "mix")),
        }
        return AdapterResult(
            success=True,
            action=action,
            data={"node_path": node["node_path"], "resources_written": self._resources_written},
        )

    def _op_delete(self, action: str, norm: str, p: dict[str, Any]) -> AdapterResult:
        if norm == "delete_resources":
            paths = list(p.get("resource_paths") or [])
            deleted_res: list[str] = []
            for rp in paths:
                if not _is_valid_res_path(str(rp), forbid_protected=True):
                    return AdapterResult(success=False, action=action, error=f"Forbidden delete path: {rp}")
                if rp in self._virtual_files:
                    del self._virtual_files[rp]
                deleted_res.append(rp)
            return AdapterResult(success=True, action=action, data={"deleted_resources": deleted_res})

        targets = list(p.get("node_paths") or [])
        if "node_path" in p and not targets:
            targets = [str(p["node_path"])]
        # Precheck ALL target subtrees for self or descendant locked/protected nodes before mutating anything
        resolved_targets: list[dict[str, Any]] = []
        for raw_np in targets:
            node = self._resolve_node(str(raw_np))
            if node is None or node["node_path"] == self._root_path:
                continue
            if self._enforce_internal_guards:
                lock = self.query_node_lock(node["node_path"])
                if lock in {"locked", "protected"}:
                    raise NodeLockError(
                        f"Node '{node['node_path']}' is protected by harness_lock='{lock}'.",
                        code="HARNESS_NODE_LOCKED",
                    )
                _desc_cnt, desc_locks = self._collect_descendant_locks(node)
                if desc_locks:
                    first_lock = desc_locks[0]
                    raise NodeLockError(
                        f"Cannot delete '{node['node_path']}': descendant '{first_lock['node_path']}' is protected by harness_lock='{first_lock['lock']}'.",
                        code="HARNESS_NODE_LOCKED",
                        details={"node_path": node["node_path"], "descendant_locks": desc_locks},
                    )
            resolved_targets.append(node)

        deleted_nodes: list[str] = []
        for node in resolved_targets:
            if node["node_path"] in self._nodes:
                self._remove_subtree(node["node_path"])
                deleted_nodes.append(node["node_path"])
        self._mark_dirty()
        return AdapterResult(success=True, action=action, data={"deleted": deleted_nodes})

    def _remove_subtree(self, node_path: str) -> None:
        rec = self._nodes.pop(node_path, None)
        if rec is None:
            return
        parent_path = rec.get("parent_path", "")
        if parent_path in self._nodes:
            ch = self._nodes[parent_path]["children"]
            if node_path in ch:
                ch.remove(node_path)
        for child_path in list(rec["children"]):
            self._remove_subtree(child_path)

    def _op_write_script(self, action: str, p: dict[str, Any]) -> AdapterResult:
        res_path = str(p.get("res_path") or p.get("script_path") or p.get("file_path") or "").strip()
        if not _is_valid_res_path(res_path, forbid_protected=True):
            return AdapterResult(success=False, action=action, error=f"Path violates res:// write lock: {res_path}")
        if action.strip().lower() == "edit_gdscript" and "old_text" in p and "new_text" in p and "content" not in p:
            old_text = str(p["old_text"])
            new_text = str(p["new_text"])
            existing = self._virtual_files.get(res_path)
            if existing is None and self.project_dir is not None:
                disk_path = self.project_dir / res_path[len("res://") :]
                if disk_path.is_file():
                    existing = disk_path.read_text(encoding="utf-8")
            if existing is None:
                return AdapterResult(success=False, action=action, error=f"Target script not found: {res_path}")
            if old_text not in existing:
                return AdapterResult(success=False, action=action, error="old_text not found in script.")
            content = existing.replace(old_text, new_text, 1)
        else:
            content = str(p.get("content", ""))
        self._virtual_files[res_path] = content
        return AdapterResult(
            success=True,
            action=action,
            data={"res_path": res_path, "sha256": compute_text_sha256(content)},
        )

    def _dump_tree(
        self,
        node_path: str,
        depth: int,
        max_depth: int,
        *,
        include_properties: bool = False,
    ) -> dict[str, Any]:
        node = self._nodes.get(node_path)
        if node is None:
            return {}
        children = []
        if depth < max_depth:
            for cp in node["children"]:
                children.append(
                    self._dump_tree(
                        cp,
                        depth + 1,
                        max_depth,
                        include_properties=include_properties,
                    )
                )
        out: dict[str, Any] = {
            "name": node["name"],
            "type": node["node_type"],
            "path": node["node_path"],
            "children": children,
        }
        if include_properties:
            out["properties"] = copy.deepcopy(node["properties"])
            out["harness_lock"] = str(node["meta"].get("harness_lock", "editable"))
            if node["node_type"] == "TileMapLayer":
                out["tile_cell_count"] = len(node["tile_cells"])
        return out

    def _resolve_capture_dir(self) -> Path:
        if self._capture_dir is not None:
            self._capture_dir.mkdir(parents=True, exist_ok=True)
            return self._capture_dir
        import tempfile

        fallback_dir = Path(tempfile.gettempdir()) / "godot_harness_captures"
        fallback_dir.mkdir(parents=True, exist_ok=True)
        return fallback_dir

    def _op_capture_viewport_png(self, action: str, p: dict[str, Any]) -> AdapterResult:
        from godot_harness.studio.viewport_capture import compute_png_luma_stats

        default_dim = "2d" if "2d" in self._open_scene.lower() else "3d"
        raw_dim = str(p.get("dimension") or default_dim).strip().lower()
        dim: Literal["2d", "3d"] = "2d" if raw_dim == "2d" else "3d"
        w = max(320, int(p.get("width", 640)))
        h = max(200, int(p.get("height", 360)))
        cam_pose = p.get("camera_pose") if isinstance(p.get("camera_pose"), Mapping) else None
        png_bytes = self.capture_viewport(
            dimension=dim,
            camera_pose=dict(cam_pose) if cam_pose is not None else None,
            width=w,
            height=h,
        )
        self._capture_counter += 1
        out_dir = self._resolve_capture_dir()
        img_path = out_dir / f"viewport_{dim}_{self._capture_counter:03d}.png"
        img_path.write_bytes(png_bytes)
        stats = compute_png_luma_stats(png_bytes)
        non_blank = bool(stats["luma_mean"] > 2.0 and stats["luma_std"] > 1.0)
        return AdapterResult(
            success=True,
            action=action,
            data={
                "image_path": str(img_path),
                "dimension": dim,
                "width": stats["width"],
                "height": stats["height"],
                "luma_mean": stats["luma_mean"],
                "luma_std": stats["luma_std"],
                "non_blank": non_blank,
                "resources_written": self._resources_written,
            },
        )

    def _op_capture_orbit_turntable(self, action: str, p: dict[str, Any]) -> AdapterResult:
        from godot_harness.studio.orbit_capture import capture_orbit_turntable

        frames = max(4, min(16, int(p.get("frames", 4))))
        w = max(320, int(p.get("width", 480)))
        h = max(200, int(p.get("height", 270)))
        bounds_m = p.get("bounds_m") if isinstance(p.get("bounds_m"), Mapping) else None
        res = capture_orbit_turntable(
            self,
            bounds_m=bounds_m,
            frames=frames,
            width=w,
            height=h,
        )
        self._capture_counter += 1
        out_dir = self._resolve_capture_dir()
        quad_path = out_dir / f"orbit_quad_{self._capture_counter:03d}.png"
        gif_path = out_dir / f"orbit_{self._capture_counter:03d}.gif"
        quad_path.write_bytes(res["quad_png"])
        gif_path.write_bytes(res["gif_bytes"])
        quad_qa = res.get("quad_qa") or {}
        return AdapterResult(
            success=True,
            action=action,
            data={
                "quad_path": str(quad_path),
                "gif_path": str(gif_path),
                "image_path": str(quad_path),
                "frames": int(res.get("captured_frames", frames)),
                "quad_size": list(res.get("quad_size", [w, h])),
                "luma_mean": float(quad_qa.get("luma_mean", 0.0)),
                "luma_std": float(quad_qa.get("luma_std", 0.0)),
                "resources_written": self._resources_written,
            },
        )

    def _op_inspect_frame_luma(self, action: str, p: dict[str, Any]) -> AdapterResult:
        from godot_harness.studio.viewport_capture import inspect_frame_luma

        raw_path = str(p.get("image_path") or "").strip()
        if not raw_path:
            return AdapterResult(success=False, action=action, error="Missing image_path.")
        target = Path(raw_path)
        if not target.is_file():
            return AdapterResult(success=False, action=action, error=f"Image file not found: {raw_path}")
        qa = inspect_frame_luma(target.read_bytes())
        return AdapterResult(success=bool(qa.get("valid", False)), action=action, data=qa)

    # ------------------------------------------------------------------
    # Save / Probe / Capture
    # ------------------------------------------------------------------

    def save_scene(self, scene_path: str | None = None) -> SaveResult:
        with self._lock:
            if self._playtest_active:
                if self._enforce_internal_guards:
                    raise PlaytestPersistenceBlockedError(
                        "Cannot save scene while Playtest is active.",
                        code="PLAYTEST_PERSISTENCE_BLOCKED",
                    )
                self._playtest_dirty_saves += 1
            target = (scene_path or self._open_scene).strip()
            if target in self._dirty_scenes:
                self._dirty_scenes.remove(target)
            self._saved_scenes.append(target)
            return SaveResult(success=True, saved_paths=[target])

    def save_resources(self, resource_paths: list[str]) -> SaveResult:
        with self._lock:
            if self._playtest_active:
                if self._enforce_internal_guards:
                    raise PlaytestPersistenceBlockedError(
                        "Cannot save resources while Playtest is active.",
                        code="PLAYTEST_PERSISTENCE_BLOCKED",
                    )
                self._playtest_dirty_saves += 1
            saved: list[str] = []
            failed: list[str] = []
            for rp in resource_paths:
                if not _is_valid_res_path(rp, forbid_protected=True):
                    failed.append(rp)
                else:
                    saved.append(rp)
                    self._saved_resources.append(rp)
                    self._resources_written += 1
            return SaveResult(
                success=len(failed) == 0,
                saved_paths=saved,
                failed_paths=failed,
                error=None if not failed else f"Invalid resource paths: {failed}",
            )

    def probe_scene_nodes(
        self,
        prefix: str,
        *,
        include_untagged: bool = False,
        max_nodes: int = 240,
    ) -> dict[str, Any]:
        with self._lock:
            out: list[dict[str, Any]] = []
            truncated = False

            def _walk(np: str, has_studio_ancestor: bool) -> None:
                nonlocal truncated
                if len(out) >= max_nodes:
                    truncated = True
                    return
                node = self._nodes.get(np)
                if node is None:
                    return
                meta = node["meta"]
                is_studio = bool(meta.get("harness_studio", False))
                has_own_id = bool(str(meta.get("harness_id", "")).strip())
                node_prefix = str(meta.get("harness_prefix", ""))

                if is_studio:
                    if not prefix or node_prefix == prefix:
                        out.append(self._serialize_sync_node(node, tagged=True))
                elif include_untagged and np != self._root_path:
                    should_collapse = has_studio_ancestor and not has_own_id and (
                        node["node_type"] in COLLAPSED_COMPOSITE_CHILD_TYPES or has_studio_ancestor
                    )
                    if not should_collapse:
                        out.append(self._serialize_sync_node(node, tagged=False))

                next_ancestor = has_studio_ancestor or is_studio
                for cp in node["children"]:
                    if len(out) >= max_nodes:
                        truncated = True
                        return
                    _walk(cp, next_ancestor)

            _walk(self._root_path, False)
            return {
                "success": True,
                "prefix": prefix,
                "nodes": out,
                "truncated": truncated,
            }

    def _serialize_sync_node(self, node: dict[str, Any], *, tagged: bool) -> dict[str, Any]:
        meta = node["meta"]
        props = node["properties"]
        ntype = node["node_type"]
        is_2d = "position_2d" in props or ntype.endswith("2D") or ntype == "TileMapLayer"
        entry: dict[str, Any] = {
            "node_path": node["node_path"],
            "name": node["name"],
            "node_type": ntype,
            "tagged": tagged,
            "harness_studio": bool(meta.get("harness_studio", False)),
            "harness_prefix": str(meta.get("harness_prefix", "")),
            "harness_id": str(meta.get("harness_id", "")),
            "harness_kind": str(meta.get("harness_kind", "")),
            "harness_floor": str(meta.get("harness_floor", "")),
            "harness_role": str(meta.get("harness_role", "")),
            "harness_lock": str(meta.get("harness_lock", "editable")),
            "harness_dim": str(meta.get("harness_dim", "2d" if is_2d else "3d")),
            "harness_mode": str(meta.get("harness_mode", "")),
        }
        if "harness_dim_tag" in meta:
            entry["harness_dim_tag"] = str(meta["harness_dim_tag"])
        if "harness_openings" in meta:
            entry["harness_openings"] = copy.deepcopy(meta["harness_openings"])
        if not is_2d:
            entry["position"] = copy.deepcopy(props.get("position", [0.0, 0.0, 0.0]))
            entry["rotation_degrees"] = copy.deepcopy(props.get("rotation_degrees", [0.0, 0.0, 0.0]))
            entry["scale"] = copy.deepcopy(props.get("scale", [1.0, 1.0, 1.0]))
            if "size" in props:
                entry["size"] = copy.deepcopy(props["size"])
            if ntype == "CSGCylinder3D":
                if "radius" in props:
                    entry["radius"] = float(props["radius"])
                if "height" in props:
                    entry["height"] = float(props["height"])
            elif ntype == "CSGCombiner3D":
                if "size_m" in props:
                    entry["size_m"] = copy.deepcopy(props["size_m"])
                    entry["size"] = copy.deepcopy(props["size_m"])
                else:
                    for cp in node["children"]:
                        child = self._nodes.get(cp)
                        if (
                            child is not None
                            and child["node_type"] == "CSGBox3D"
                            and child["properties"].get("operation", "union") == "union"
                            and "size" in child["properties"]
                        ):
                            entry["size"] = copy.deepcopy(child["properties"]["size"])
                            entry["size_m"] = copy.deepcopy(child["properties"]["size"])
                            break
            if "Light3D" in ntype:
                entry["light_energy"] = float(props.get("light_energy", 1.0))
                if "light_color" in props:
                    entry["light_color"] = copy.deepcopy(props["light_color"])
        else:
            entry["position_2d"] = copy.deepcopy(props.get("position_2d", [0.0, 0.0]))
            entry["rotation_degrees"] = copy.deepcopy(props.get("rotation_degrees", 0.0))
            entry["scale_2d"] = copy.deepcopy(props.get("scale_2d", [1.0, 1.0]))
            if "size" in props:
                entry["size"] = copy.deepcopy(props["size"])
            if ntype == "PointLight2D":
                entry["energy"] = float(props.get("energy", 1.0))
                if "color" in props:
                    entry["color"] = copy.deepcopy(props["color"])
                entry["texture_scale"] = float(props.get("texture_scale", 1.0))
            elif ntype == "Polygon2D":
                if "polygon" in props:
                    entry["polygon"] = copy.deepcopy(props["polygon"])
                if "color" in props:
                    entry["color"] = copy.deepcopy(props["color"])
            elif ntype == "TileMapLayer":
                cells_list = [[cx, cy] for (cx, cy) in sorted(node["tile_cells"].keys())]
                entry["used_cells"] = cells_list
                entry["cells"] = cells_list
                if isinstance(node.get("tile_set"), dict):
                    entry["tile_size"] = copy.deepcopy(node["tile_set"].get("tile_size", [32, 32]))
            elif ntype == "Line2D":
                if "points" in props:
                    entry["points"] = copy.deepcopy(props["points"])
                if "width" in props:
                    entry["width"] = float(props["width"])
                if "default_color" in props:
                    entry["default_color"] = copy.deepcopy(props["default_color"])
            elif ntype in {"StaticBody2D", "Area2D"}:
                one_way = False
                for cp in node["children"]:
                    child = self._nodes.get(cp)
                    if child is None:
                        continue
                    cprops = child["properties"]
                    if child["node_type"] == "CollisionShape2D":
                        if cprops.get("one_way_collision"):
                            one_way = True
                        if cprops.get("shape_type") == "RectangleShape2D" and "size" in cprops:
                            entry["size_px"] = copy.deepcopy(cprops["size"])
                        elif cprops.get("shape_type") == "CircleShape2D" and "radius" in cprops:
                            entry["radius_px"] = float(cprops["radius"])
                entry["one_way_collision"] = one_way
                entry["one_way"] = one_way
                if "damage" in props:
                    entry["damage"] = float(props["damage"])
        return entry

    def capture_viewport(
        self,
        *,
        dimension: Literal["2d", "3d"] = "3d",
        camera_pose: dict[str, Any] | None = None,
        width: int = 960,
        height: int = 540,
    ) -> bytes:
        with self._lock:
            w = max(320, int(width))
            h = max(200, int(height))
            if dimension == "2d":
                return self._render_2d_png(camera_pose or {}, w, h)
            return self._render_3d_png(camera_pose or {}, w, h)

    # ------------------------------------------------------------------
    # Offline Software 3D & 2D Deterministic Renderers
    # ------------------------------------------------------------------

    def _collect_3d_boxes(self) -> list[tuple[list[float], list[float], list[float], tuple[int, int, int]]]:
        boxes: list[tuple[list[float], list[float], list[float], tuple[int, int, int]]] = []
        for node in self._nodes.values():
            nt = node["node_type"]
            if nt not in {
                "CSGBox3D", "CSGCylinder3D", "MeshInstance3D", "StaticBody3D", "CharacterBody3D"
            }:
                continue
            props = node["properties"]
            if props.get("operation") == "subtraction":
                continue
            # Compute world position by walking parent chain
            pos = [0.0, 0.0, 0.0]
            cur: dict[str, Any] | None = node
            while cur is not None:
                c_pos = cur["properties"].get("position", [0.0, 0.0, 0.0])
                pos[0] += float(c_pos[0])
                pos[1] += float(c_pos[1])
                pos[2] += float(c_pos[2])
                pp = cur.get("parent_path", "")
                cur = self._nodes.get(pp) if pp else None

            if nt == "CSGCylinder3D":
                r = float(props.get("radius", 0.5))
                ht = float(props.get("height", 2.0))
                size = [r * 2.0, ht, r * 2.0]
            else:
                size = _coerce_float_list(props.get("size"), 3, [1.0, 1.0, 1.0])
            scale = _coerce_float_list(props.get("scale"), 3, [1.0, 1.0, 1.0])
            eff_size = [max(0.1, size[0] * abs(scale[0])), max(0.1, size[1] * abs(scale[1])), max(0.1, size[2] * abs(scale[2]))]
            rot = _coerce_float_list(props.get("rotation_degrees"), 3, [0.0, 0.0, 0.0])

            # Pick color from material_override or ancestor material_override or role
            mat = props.get("material_override")
            if not isinstance(mat, dict) and node.get("parent_path") in self._nodes:
                mat = self._nodes[node["parent_path"]]["properties"].get("material_override")
            if isinstance(mat, dict) and "albedo_color" in mat:
                rgba = _coerce_rgba(mat["albedo_color"], (0.6, 0.7, 0.8, 1.0))
            else:
                rgba = [0.55, 0.68, 0.82, 1.0]
            rgb = (int(rgba[0] * 255), int(rgba[1] * 255), int(rgba[2] * 255))
            boxes.append((pos, eff_size, rot, rgb))
        return boxes

    def _render_3d_png(self, camera_pose: dict[str, Any], width: int, height: int) -> bytes:
        cam_pos = np.array(_coerce_float_list(camera_pose.get("position"), 3, [5.5, 4.5, 7.5]), dtype=np.float64)
        look_at = np.array(_coerce_float_list(camera_pose.get("look_at", camera_pose.get("target")), 3, [0.0, 0.5, 0.0]), dtype=np.float64)
        fov_deg = float(camera_pose.get("fov", 55.0))

        # Sky gradient + ground grid background
        y_norm = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None]
        sky_top = np.array([28, 46, 78], dtype=np.float32)
        sky_hor = np.array([105, 136, 174], dtype=np.float32)
        gnd_hor = np.array([62, 70, 82], dtype=np.float32)
        gnd_bot = np.array([34, 38, 46], dtype=np.float32)

        horizon_row = int(height * 0.48)
        img_arr = np.zeros((height, width, 3), dtype=np.float32)
        if horizon_row > 0:
            t_sky = np.linspace(0.0, 1.0, horizon_row, dtype=np.float32)[:, None, None]
            img_arr[:horizon_row, :, :] = sky_top * (1.0 - t_sky) + sky_hor * t_sky
        if horizon_row < height:
            t_gnd = np.linspace(0.0, 1.0, height - horizon_row, dtype=np.float32)[:, None, None]
            img_arr[horizon_row:, :, :] = gnd_hor * (1.0 - t_gnd) + gnd_bot * t_gnd
            # Subtle perspective grid bands
            for gx in range(0, width, 48):
                img_arr[horizon_row:, gx : gx + 1, :] += 10.0

        forward = look_at - cam_pos
        norm_f = np.linalg.norm(forward)
        if norm_f < 1e-6:
            forward = np.array([0.0, 0.0, -1.0], dtype=np.float64)
        else:
            forward /= norm_f
        up_world = np.array([0.0, 1.0, 0.0], dtype=np.float64)
        if abs(float(np.dot(forward, up_world))) > 0.99:
            up_world = np.array([0.0, 0.0, -1.0], dtype=np.float64)
        right = np.cross(forward, up_world)
        right /= max(1e-6, float(np.linalg.norm(right)))
        cam_up = np.cross(right, forward)

        focal = (height * 0.5) / max(1e-3, math.tan(math.radians(fov_deg * 0.5)))
        cx, cy = width * 0.5, height * 0.5

        sun_dir = np.array([0.45, 0.80, 0.40], dtype=np.float64)
        sun_dir /= np.linalg.norm(sun_dir)

        boxes = self._collect_3d_boxes()
        zbuffer = np.full((height, width), np.inf, dtype=np.float64)

        face_defs = (
            ([0, 1, 2, 3], np.array([0.0, 0.0, 1.0])),
            ([5, 4, 7, 6], np.array([0.0, 0.0, -1.0])),
            ([4, 0, 3, 7], np.array([-1.0, 0.0, 0.0])),
            ([1, 5, 6, 2], np.array([1.0, 0.0, 0.0])),
            ([3, 2, 6, 7], np.array([0.0, 1.0, 0.0])),
            ([4, 5, 1, 0], np.array([0.0, -1.0, 0.0])),
        )

        # Build ImageDraw canvas over numpy buffer via painter's algorithm per face
        faces_to_draw: list[tuple[float, list[tuple[float, float]], tuple[int, int, int]]] = []
        for pos, size, rot, rgb in boxes:
            hx, hy, hz = size[0] * 0.5, size[1] * 0.5, size[2] * 0.5
            local_verts = np.array(
                [
                    [-hx, -hy, hz],
                    [hx, -hy, hz],
                    [hx, hy, hz],
                    [-hx, hy, hz],
                    [-hx, -hy, -hz],
                    [hx, -hy, -hz],
                    [hx, hy, -hz],
                    [-hx, hy, -hz],
                ],
                dtype=np.float64,
            )
            yaw = math.radians(rot[1])
            cyw, syw = math.cos(yaw), math.sin(yaw)
            rot_y = np.array([[cyw, 0.0, syw], [0.0, 1.0, 0.0], [-syw, 0.0, cyw]], dtype=np.float64)
            world_verts = (local_verts @ rot_y.T) + np.array(pos, dtype=np.float64)

            rel = world_verts - cam_pos
            vx = rel @ right
            vy = rel @ cam_up
            vz = rel @ forward

            for idxs, local_n in face_defs:
                world_n = rot_y @ local_n
                face_depths = vz[idxs]
                if np.min(face_depths) <= 0.15:
                    continue
                avg_depth = float(np.mean(face_depths))
                pts_2d: list[tuple[float, float]] = []
                for vi in idxs:
                    sx = cx + (vx[vi] / vz[vi]) * focal
                    sy = cy - (vy[vi] / vz[vi]) * focal
                    pts_2d.append((sx, sy))
                # Backface cull in screen space
                area = 0.0
                for k in range(4):
                    x1, y1 = pts_2d[k]
                    x2, y2 = pts_2d[(k + 1) % 4]
                    area += x1 * y2 - x2 * y1
                if area == 0.0:
                    continue
                shade = 0.42 + 0.58 * max(0.0, float(np.dot(world_n, sun_dir)))
                shaded_rgb = (
                    int(max(0, min(255, rgb[0] * shade))),
                    int(max(0, min(255, rgb[1] * shade))),
                    int(max(0, min(255, rgb[2] * shade))),
                )
                faces_to_draw.append((avg_depth, pts_2d, shaded_rgb))

        faces_to_draw.sort(key=lambda item: item[0], reverse=True)
        light_energy = 1.0
        for node in self._nodes.values():
            if node["node_type"] == "DirectionalLight3D":
                raw_e = node["properties"].get("light_energy")
                if isinstance(raw_e, (int, float)) and not isinstance(raw_e, bool):
                    light_energy = max(0.0, float(raw_e))
                break
        exposure = max(0.12, min(1.35, 0.16 + 0.84 * light_energy))
        img_arr *= exposure

        pil_img = Image.fromarray(np.clip(img_arr, 0, 255).astype(np.uint8), mode="RGB")
        draw = ImageDraw.Draw(pil_img)
        for _depth, pts, col in faces_to_draw:
            lit_col = (
                int(max(0, min(255, col[0] * exposure))),
                int(max(0, min(255, col[1] * exposure))),
                int(max(0, min(255, col[2] * exposure))),
            )
            draw.polygon(pts, fill=lit_col, outline=(22, 26, 32))

        buf = io.BytesIO()
        pil_img.save(buf, format="PNG")
        return buf.getvalue()

    def _render_2d_png(self, camera_pose: dict[str, Any], width: int, height: int) -> bytes:
        cam_pos = _coerce_float_list(camera_pose.get("position"), 2, [width * 0.5, height * 0.5])
        zoom = _coerce_float_list(camera_pose.get("zoom"), 2, [1.0, 1.0])
        zx = max(0.05, zoom[0])
        zy = max(0.05, zoom[1])

        def _world_to_screen(wx: float, wy: float) -> tuple[float, float]:
            sx = (wx - cam_pos[0]) * zx + width * 0.5
            sy = (wy - cam_pos[1]) * zy + height * 0.5
            return (sx, sy)

        pil_img = Image.new("RGB", (width, height), color=(22, 27, 36))
        draw = ImageDraw.Draw(pil_img)

        # Deterministic 2D editor grid lines
        step = 64
        for gx in range(0, width, step):
            draw.line([(gx, 0), (gx, height)], fill=(36, 44, 58), width=1)
        for gy in range(0, height, step):
            draw.line([(0, gy), (width, gy)], fill=(36, 44, 58), width=1)

        for node in self._nodes.values():
            nt = node["node_type"]
            props = node["properties"]
            pos = _coerce_float_list(props.get("position_2d"), 2, [0.0, 0.0])

            # Accumulate parent 2D offset
            cur_pp = node.get("parent_path", "")
            while cur_pp and cur_pp in self._nodes:
                pnode = self._nodes[cur_pp]
                ppos = _coerce_float_list(pnode["properties"].get("position_2d"), 2, [0.0, 0.0])
                pos[0] += ppos[0]
                pos[1] += ppos[1]
                cur_pp = pnode.get("parent_path", "")

            if nt == "TileMapLayer":
                ts = node.get("tile_set") or {"tile_size": [32, 32], "tile_color": [0.28, 0.56, 0.78, 1.0]}
                tw, th = ts.get("tile_size", [32, 32])
                for (cx, cy), cell_info in node["tile_cells"].items():
                    rgba = cell_info.get("color", ts["tile_color"])
                    col = (int(rgba[0] * 255), int(rgba[1] * 255), int(rgba[2] * 255))
                    x0, y0 = _world_to_screen(pos[0] + cx * tw, pos[1] + cy * th)
                    x1, y1 = _world_to_screen(pos[0] + (cx + 1) * tw, pos[1] + (cy + 1) * th)
                    draw.rectangle([x0, y0, x1, y1], fill=col, outline=(200, 220, 240))
            elif nt == "Polygon2D" and isinstance(props.get("polygon"), list):
                rgba = _coerce_rgba(props.get("color"), (0.35, 0.65, 0.85, 1.0))
                col = (int(rgba[0] * 255), int(rgba[1] * 255), int(rgba[2] * 255))
                pts = [_world_to_screen(pos[0] + float(pt[0]), pos[1] + float(pt[1])) for pt in props["polygon"]]
                if len(pts) >= 3:
                    draw.polygon(pts, fill=col, outline=(225, 235, 245))
            elif nt in {"StaticBody2D", "CharacterBody2D", "Area2D"}:
                sz = _coerce_float_list(props.get("size"), 2, [64.0, 28.0])
                rgba = _coerce_rgba(props.get("color"), (0.22, 0.72, 0.58, 1.0))
                col = (int(rgba[0] * 255), int(rgba[1] * 255), int(rgba[2] * 255))
                x0, y0 = _world_to_screen(pos[0] - sz[0] * 0.5, pos[1] - sz[1] * 0.5)
                x1, y1 = _world_to_screen(pos[0] + sz[0] * 0.5, pos[1] + sz[1] * 0.5)
                draw.rectangle([x0, y0, x1, y1], fill=col, outline=(210, 230, 240))
            elif nt == "Line2D" and isinstance(props.get("points"), list):
                rgba = _coerce_rgba(props.get("color"), (0.9, 0.65, 0.25, 1.0))
                col = (int(rgba[0] * 255), int(rgba[1] * 255), int(rgba[2] * 255))
                pts = [_world_to_screen(pos[0] + float(pt[0]), pos[1] + float(pt[1])) for pt in props["points"]]
                if len(pts) >= 2:
                    draw.line(pts, fill=col, width=max(2, int(props.get("width", 6))))
            elif nt == "PointLight2D":
                sx, sy = _world_to_screen(pos[0], pos[1])
                rad = 42.0 * float(props.get("texture_scale", 1.5))
                rgba = _coerce_rgba(props.get("color"), (0.98, 0.86, 0.45, 1.0))
                col = (int(rgba[0] * 255), int(rgba[1] * 255), int(rgba[2] * 255))
                draw.ellipse([sx - rad, sy - rad, sx + rad, sy + rad], outline=col, width=3)
            elif nt == "Marker2D":
                sx, sy = _world_to_screen(pos[0], pos[1])
                draw.line([(sx - 12, sy), (sx + 12, sy)], fill=(255, 120, 120), width=2)
                draw.line([(sx, sy - 12), (sx, sy + 12)], fill=(255, 120, 120), width=2)

        buf = io.BytesIO()
        pil_img.save(buf, format="PNG")
        return buf.getvalue()
