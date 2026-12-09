"""Layer 4 — 节点锁预检、分级基线快照、事务回滚与 Playtest 安全存盘中间件。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import math
from typing import Any, Literal

from godot_harness.models import (
    NodeLockError,
    PersistenceError,
    PlaytestPersistenceBlockedError,
    SaveResult,
    SilentNoOpError,
    TransactionError,
    TransactionWriteError,
    WriteVerificationResult,
)
from godot_harness.transactions.readback import (
    DEFAULT_ABS_TOL,
    DEFAULT_REL_TOL,
    FILE_SHA256_PROPERTY,
    NODE_SNAPSHOT_PROPERTY,
    UNSET,
    _validate_tolerance,
    compute_text_sha256,
    evaluate_write_readback,
    values_equal,
)

VALID_SAVE_POLICIES: frozenset[str] = frozenset(
    {"none", "resources", "scene", "scene_and_resources", "assets", "level", "assets_and_level"}
)
VALID_PLAYTEST_SAVE_BEHAVIORS: frozenset[str] = frozenset({"block_raise", "skip"})

TIER1_PROPERTY_TOOLS: frozenset[str] = frozenset(
    {
        "set_node_property",
        "set_node_3d_transform",
        "set_node_2d_transform",
        "set_material_parameter",
        "set_light_3d",
        "set_light_2d",
    }
)
TIER2_SNAPSHOT_TOOLS: frozenset[str] = frozenset(
    {
        "spawn_node_3d",
        "spawn_node_2d",
        "create_csg_node",
        "build_csg_boolean",
        "create_polygon_2d",
        "set_tilemap_cells",
        "apply_semantic_blockout_colors",
        "delete_nodes",
    }
)
TIER3_FILE_SHA256_TOOLS: frozenset[str] = frozenset(
    {
        "write_gdscript",
        "edit_gdscript",
        "write_source_file",
        "delete_resources",
    }
)

_VECTOR_3D_PROP_NAMES: frozenset[str] = frozenset(
    {"position", "rotation", "rotation_degrees", "scale", "RelativeLocation", "RelativeRotation", "RelativeScale3D"}
)
_VECTOR_2D_PROP_NAMES: frozenset[str] = frozenset(
    {"position_2d", "scale_2d", "offset"}
)


def _coerce_vector_for_readback(property_name: str, val: Any) -> list[float] | None:
    if property_name not in _VECTOR_3D_PROP_NAMES and property_name not in _VECTOR_2D_PROP_NAMES:
        return None
    if isinstance(val, (list, tuple)) and len(val) in (2, 3):
        seq = list(val)
    elif isinstance(val, Mapping):
        if len(val) not in (2, 3) or not all(isinstance(k, str) for k in val.keys()):
            return None
        low = {k.lower(): v for k, v in val.items()}
        if len(low) != len(val):
            return None
        if set(low.keys()) == {"x", "y", "z"}:
            seq = [low["x"], low["y"], low["z"]]
        elif set(low.keys()) == {"x", "y"}:
            seq = [low["x"], low["y"]]
        elif set(low.keys()) == {"pitch", "yaw", "roll"}:
            seq = [low["pitch"], low["yaw"], low["roll"]]
        else:
            return None
    else:
        return None

    out: list[float] = []
    for item in seq:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            return None
        try:
            fval = float(item)
        except OverflowError:
            return None
        if not math.isfinite(fval):
            return None
        out.append(fval)
    return out


def infer_verification_tier(
    action: str, property_name: str = ""
) -> Literal["property", "node_snapshot", "file_sha256"]:
    norm_action = action.strip().lower() if isinstance(action, str) else ""
    if property_name == FILE_SHA256_PROPERTY or norm_action in TIER3_FILE_SHA256_TOOLS:
        return "file_sha256"
    if property_name == NODE_SNAPSHOT_PROPERTY or norm_action in TIER2_SNAPSHOT_TOOLS:
        return "node_snapshot"
    return "property"


@dataclass(frozen=True)
class TransactionalWriteRequest:
    """Layer 4 事务写与分级回读校验请求。"""

    label: str
    node_path: str
    property_name: str
    action: str
    params: dict[str, Any]
    expected_value: Any = UNSET
    verification_tier: Literal["property", "node_snapshot", "file_sha256"] | None = None
    resource_paths: list[str] = field(default_factory=list)
    timeout_s: float = 30.0
    save_policy: Literal[
        "none",
        "resources",
        "scene",
        "scene_and_resources",
        "assets",
        "level",
        "assets_and_level",
    ] = "none"
    playtest_save_behavior: Literal["block_raise", "skip"] = "block_raise"
    abs_tol: float = DEFAULT_ABS_TOL
    rel_tol: float = DEFAULT_REL_TOL


class TransactionMiddleware:
    """
    Layer 4 事务写护栏：
    1. 节点锁预检：harness_lock == "locked"（或删除操作命中 "protected"）在开启事务前干净中止；
    2. 分级基线快照：单属性 / __node_snapshot__ / __file_sha256__；
    3. begin_transaction -> execute_serial -> 写后立即回读断言；
    4. 静默空操作或回读失配自动 end_transaction(..., commit=False) 并抛出 SilentNoOpError；
    5. 验证通过后 commit=True 并按 Playtest 禁令受控保存。
    """

    def __init__(self, adapter: Any) -> None:
        self._adapter = adapter

    @staticmethod
    def _normalize_save_policy(save_policy: str) -> str:
        alias = {
            "assets": "resources",
            "level": "scene",
            "assets_and_level": "scene_and_resources",
        }
        return alias.get(save_policy, save_policy)

    @staticmethod
    def _extract_lock_targets(req: TransactionalWriteRequest) -> list[str]:
        targets: list[str] = []
        seen: set[str] = set()

        def _add(val: Any) -> None:
            if isinstance(val, str) and val.strip():
                clean = val.strip()
                if clean not in seen and not clean.startswith("res://"):
                    seen.add(clean)
                    targets.append(clean)
            elif isinstance(val, Mapping):
                for sub_k in ("node_path", "target_node", "object_path", "target_path"):
                    sub_v = val.get(sub_k)
                    if isinstance(sub_v, str) and sub_v.strip():
                        _add(sub_v)
                        break

        _add(req.node_path)
        if isinstance(req.params, Mapping):
            for k in ("node_path", "target_node", "object_path"):
                _add(req.params.get(k))
            for k in ("node_paths", "targets", "paths", "nodes"):
                raw_list = req.params.get(k)
                if isinstance(raw_list, (list, tuple)):
                    for item in raw_list:
                        _add(item)
        return targets

    def _enforce_node_lock_precheck(self, req: TransactionalWriteRequest) -> None:
        norm_action = req.action.strip().lower()
        is_delete_op = norm_action in {"delete_nodes", "delete_resources"}
        for target in self._extract_lock_targets(req):
            lock_state = self._adapter.query_node_lock(target)
            norm_lock = str(lock_state or "editable").strip().lower()
            if norm_lock == "locked" or (is_delete_op and norm_lock == "protected"):
                raise NodeLockError(
                    f"Node '{target}' is protected by harness_lock='{norm_lock}' and cannot be modified by '{req.action}'.",
                    code="HARNESS_NODE_LOCKED",
                    details={
                        "node_path": target,
                        "harness_lock": norm_lock,
                        "action": req.action,
                    },
                )

            if norm_action == "delete_nodes":
                self._enforce_subtree_lock_precheck(target, req.action)

    def _enforce_subtree_lock_precheck(self, root_target: str, action: str) -> None:
        queue_paths: list[str] = [root_target]
        visited: set[str] = set()
        max_scan = 500
        while queue_paths and len(visited) < max_scan:
            cur_path = queue_paths.pop(0)
            if cur_path in visited:
                continue
            visited.add(cur_path)

            if cur_path != root_target:
                child_lock = str(
                    self._adapter.query_node_lock(cur_path) or "editable"
                ).strip().lower()
                if child_lock in {"locked", "protected"}:
                    raise NodeLockError(
                        f"Descendant node '{cur_path}' under '{root_target}' is protected by harness_lock='{child_lock}' and cannot be deleted by '{action}'.",
                        code="HARNESS_NODE_LOCKED",
                        details={
                            "node_path": root_target,
                            "locked_descendant": cur_path,
                            "harness_lock": child_lock,
                            "action": action,
                        },
                    )

            snap = self._adapter.read_property(cur_path, NODE_SNAPSHOT_PROPERTY)
            if not isinstance(snap, Mapping):
                continue

            if snap.get("has_locked_descendant") is True:
                raise NodeLockError(
                    f"Subtree under '{cur_path}' contains locked descendant(s) and cannot be deleted by '{action}'.",
                    code="HARNESS_NODE_LOCKED",
                    details={"node_path": root_target, "action": action},
                )
            desc_locks = snap.get("descendant_locks")
            if isinstance(desc_locks, Mapping):
                for dp, dl in desc_locks.items():
                    if str(dl).strip().lower() in {"locked", "protected"}:
                        raise NodeLockError(
                            f"Descendant node '{dp}' under '{root_target}' is protected by harness_lock='{dl}' and cannot be deleted by '{action}'.",
                            code="HARNESS_NODE_LOCKED",
                            details={
                                "node_path": root_target,
                                "locked_descendant": str(dp),
                                "harness_lock": str(dl),
                                "action": action,
                            },
                        )

            if cur_path != root_target:
                snap_lock = str(snap.get("harness_lock") or "editable").strip().lower()
                if snap_lock in {"locked", "protected"}:
                    raise NodeLockError(
                        f"Descendant node '{cur_path}' under '{root_target}' is protected by harness_lock='{snap_lock}' and cannot be deleted by '{action}'.",
                        code="HARNESS_NODE_LOCKED",
                        details={
                            "node_path": root_target,
                            "locked_descendant": cur_path,
                            "harness_lock": snap_lock,
                            "action": action,
                        },
                    )

            children = snap.get("children")
            if isinstance(children, (list, tuple)):
                base = snap.get("node_path") if isinstance(snap.get("node_path"), str) else cur_path
                for child in children:
                    if not isinstance(child, str) or not child.strip():
                        continue
                    c_clean = child.strip()
                    child_path = (
                        c_clean
                        if c_clean.startswith("/")
                        else f"{base.rstrip('/')}/{c_clean}"
                    )
                    if child_path not in visited:
                        queue_paths.append(child_path)

    def execute_write(
        self, req: TransactionalWriteRequest
    ) -> WriteVerificationResult:
        """执行完整受保护事务写序列，任何失败确保回滚。"""
        if not isinstance(req.label, str) or not req.label.strip():
            raise TransactionError(
                "Transaction label must be a non-empty, non-whitespace string.",
                code="INVALID_TRANSACTION_LABEL",
                details={"label": req.label},
            )
        if not isinstance(req.save_policy, str) or req.save_policy not in VALID_SAVE_POLICIES:
            raise TransactionWriteError(
                f"Invalid save_policy {req.save_policy!r}; expected one of {sorted(VALID_SAVE_POLICIES)}.",
                code="INVALID_SAVE_POLICY",
                details={"save_policy": req.save_policy},
            )
        if (
            not isinstance(req.playtest_save_behavior, str)
            or req.playtest_save_behavior not in VALID_PLAYTEST_SAVE_BEHAVIORS
        ):
            raise TransactionWriteError(
                f"Invalid playtest_save_behavior {req.playtest_save_behavior!r}.",
                code="INVALID_PLAYTEST_SAVE_BEHAVIOR",
                details={"playtest_save_behavior": req.playtest_save_behavior},
            )
        if isinstance(req.timeout_s, bool) or not isinstance(req.timeout_s, (int, float)):
            raise ValueError(f"timeout_s must be a finite number > 0, got {req.timeout_s!r}")
        validated_timeout = float(req.timeout_s)
        if not math.isfinite(validated_timeout) or validated_timeout <= 0.0:
            raise ValueError(f"timeout_s must be finite and > 0, got {validated_timeout!r}")
        _validate_tolerance(req.abs_tol, "abs_tol")
        _validate_tolerance(req.rel_tol, "rel_tol")

        norm_save_policy = self._normalize_save_policy(req.save_policy)
        state = self._adapter.get_state()

        if (
            norm_save_policy != "none"
            and state.is_playtest_active
            and req.playtest_save_behavior == "block_raise"
        ):
            raise PlaytestPersistenceBlockedError(
                f"Persistence policy '{req.save_policy}' is blocked while Godot Playtest is active.",
                code="PLAYTEST_PERSISTENCE_BLOCKED",
                details={"is_playtest_active": True, "save_policy": req.save_policy},
            )

        tier = req.verification_tier or infer_verification_tier(
            req.action, req.property_name
        )

        # 1. 节点锁预检（在 begin_transaction 之前）
        self._enforce_node_lock_precheck(req)

        # 2. 解析三级基线回读目标与属性键
        readback_target = req.node_path
        readback_prop = req.property_name
        expected_val = req.expected_value
        norm_action = req.action.strip().lower()

        if tier == "node_snapshot":
            readback_prop = NODE_SNAPSHOT_PROPERTY
            if not readback_target and isinstance(req.params, Mapping):
                for key in ("parent_path", "node_path", "target_path", "scene_path"):
                    cand = req.params.get(key)
                    if isinstance(cand, str) and cand.strip():
                        readback_target = cand.strip()
                        break
                if not readback_target:
                    for list_key in ("node_paths", "targets", "paths", "nodes"):
                        raw_list = req.params.get(list_key)
                        if isinstance(raw_list, (list, tuple)) and raw_list:
                            first = raw_list[0]
                            if isinstance(first, str) and first.strip():
                                readback_target = first.strip()
                                break
                            if isinstance(first, Mapping):
                                for sub_k in ("node_path", "target_path", "object_path"):
                                    sub_v = first.get(sub_k)
                                    if isinstance(sub_v, str) and sub_v.strip():
                                        readback_target = sub_v.strip()
                                        break
                                if readback_target:
                                    break
        elif tier == "file_sha256":
            readback_prop = FILE_SHA256_PROPERTY
            if isinstance(req.params, Mapping):
                if not readback_target:
                    for key in ("res_path", "script_path", "file_path", "path"):
                        cand = req.params.get(key)
                        if isinstance(cand, str) and cand.strip():
                            readback_target = cand.strip()
                            break
                    if not readback_target:
                        for list_key in ("resource_paths", "paths"):
                            raw_list = req.params.get(list_key)
                            if isinstance(raw_list, (list, tuple)) and raw_list:
                                first = raw_list[0]
                                if isinstance(first, str) and first.strip():
                                    readback_target = first.strip()
                                    break
                if norm_action == "delete_resources":
                    if expected_val is UNSET:
                        expected_val = None
                elif expected_val is UNSET and isinstance(req.params.get("content"), str):
                    expected_val = compute_text_sha256(req.params["content"])

        before = self._adapter.read_property(readback_target, readback_prop)

        # 3. 开启内存前态快照事务
        tx_id = self._adapter.begin_transaction(req.label)
        tx_ended = False

        try:
            exec_params = dict(req.params) if isinstance(req.params, dict) else {}
            exec_res = self._adapter.execute_serial(
                req.action, exec_params, validated_timeout
            )
            if not exec_res.success:
                raise TransactionWriteError(
                    exec_res.error
                    or f"execute_serial('{req.action}') failed during transaction.",
                    code="TRANSACTION_WRITE_FAILED",
                    details={"action": req.action, "tx_id": tx_id},
                )

            # 4. 写后立即回读断言
            after = self._adapter.read_property(readback_target, readback_prop)
            verified, diff, failure_kind = evaluate_write_readback(
                before,
                after,
                expected=expected_val,
                abs_tol=req.abs_tol,
                rel_tol=req.rel_tol,
            )

            if not verified and tier == "property" and expected_val is not UNSET:
                after_vec = _coerce_vector_for_readback(readback_prop, after)
                exp_vec = _coerce_vector_for_readback(readback_prop, expected_val)
                if (
                    after_vec is not None
                    and exp_vec is not None
                    and values_equal(
                        after_vec,
                        exp_vec,
                        abs_tol=req.abs_tol,
                        rel_tol=req.rel_tol,
                    )
                ):
                    verified = True
                    failure_kind = None

            # Tier 2 额外语义断言：创建类工具确保存在，删除类工具确保移除/变化
            norm_action = req.action.strip().lower()
            if verified and tier == "node_snapshot" and expected_val is UNSET:
                if norm_action in {
                    "spawn_node_3d",
                    "spawn_node_2d",
                    "create_csg_node",
                    "build_csg_boolean",
                    "create_polygon_2d",
                }:
                    if isinstance(after, Mapping) and after.get("exists") is False:
                        verified = False
                        failure_kind = "mismatch"
                elif norm_action in {"delete_nodes", "delete_resources"}:
                    if isinstance(after, Mapping) and after.get("exists") is True and values_equal(before, after):
                        verified = False
                        failure_kind = "unchanged"

            # Tier 3 额外语义断言：文件写入后哈希不可为 None（delete_resources 除外）
            if verified and tier == "file_sha256" and norm_action != "delete_resources" and after is None:
                verified = False
                failure_kind = "mismatch"

            if not verified:
                self._adapter.end_transaction(tx_id, commit=False)
                tx_ended = True
                kind: Literal["unchanged", "mismatch"] = (
                    "mismatch" if failure_kind == "mismatch" else "unchanged"
                )
                expected_repr = None if expected_val is UNSET else expected_val
                raise SilentNoOpError(
                    f"Silent no-op or readback mismatch on '{readback_target}.{readback_prop}' ({kind}); rolled back tx '{tx_id}'.",
                    node_path=readback_target,
                    property_name=readback_prop,
                    before=before,
                    expected=expected_repr,
                    after=after,
                    diff=diff,
                    transaction_label=req.label,
                    tx_id=tx_id,
                    rolled_back=True,
                    kind=kind,
                )

            self._adapter.end_transaction(tx_id, commit=True)
            tx_ended = True
        except Exception:
            if not tx_ended:
                try:
                    self._adapter.end_transaction(tx_id, commit=False)
                except Exception:
                    pass
            raise

        saved = False
        save_skipped_reason: str | None = None

        if norm_save_policy != "none":
            post_state = self._adapter.get_state()
            if post_state.is_playtest_active:
                if req.playtest_save_behavior == "block_raise":
                    raise PlaytestPersistenceBlockedError(
                        f"Persistence policy '{req.save_policy}' is blocked while Godot Playtest is active.",
                        code="PLAYTEST_PERSISTENCE_BLOCKED",
                        details={"is_playtest_active": True, "save_policy": req.save_policy},
                    )
                save_skipped_reason = "playtest_active"
            else:
                res_targets = [
                    p
                    for p in req.resource_paths
                    if isinstance(p, str) and p.strip().startswith("res://")
                ]
                if norm_save_policy in ("resources", "scene_and_resources") and res_targets:
                    save_res = self._adapter.save_resources(res_targets)
                    if not save_res.success:
                        raise PersistenceError(
                            save_res.error
                            or f"save_resources failed for {save_res.failed_paths or res_targets}.",
                            code="PERSISTENCE_FAILED",
                            details={
                                "failed_paths": list(save_res.failed_paths),
                                "targets": res_targets,
                            },
                        )
                if norm_save_policy in ("scene", "scene_and_resources"):
                    scene_res = self._adapter.save_scene(
                        post_state.open_scene or None
                    )
                    if not scene_res.success:
                        raise PersistenceError(
                            scene_res.error or "save_scene failed.",
                            code="PERSISTENCE_FAILED",
                            details={"failed_paths": list(scene_res.failed_paths)},
                        )
                saved = True

        return WriteVerificationResult(
            before=before,
            after=after,
            diff=diff,
            verified=True,
            transaction_label=req.label,
            saved=saved,
            tx_id=tx_id,
            node_path=readback_target,
            property_name=readback_prop,
            verification_tier=tier,
            rolled_back=False,
            save_skipped_reason=save_skipped_reason,
        )

    def persist_milestone(
        self,
        resource_paths: list[str] | None = None,
        save_scene: bool = True,
    ) -> SaveResult:
        """里程碑显式存盘辅助方法（受 Playtest 禁令保护）。"""
        state = self._adapter.get_state()
        if state.is_playtest_active:
            raise PlaytestPersistenceBlockedError(
                "Milestone persistence is strictly forbidden while Godot Playtest is active.",
                code="PLAYTEST_PERSISTENCE_BLOCKED",
                details={"is_playtest_active": True},
            )

        saved_paths: list[str] = []
        targets = [
            p
            for p in (resource_paths or [])
            if isinstance(p, str) and p.strip().startswith("res://")
        ]
        if targets:
            res = self._adapter.save_resources(targets)
            if not res.success:
                raise PersistenceError(
                    res.error or "save_resources failed during milestone persistence.",
                    code="PERSISTENCE_FAILED",
                    details={"failed_paths": list(res.failed_paths)},
                )
            saved_paths.extend(res.saved_paths or targets)

        if save_scene:
            scn_res = self._adapter.save_scene(state.open_scene or None)
            if not scn_res.success:
                raise PersistenceError(
                    scn_res.error or "save_scene failed during milestone persistence.",
                    code="PERSISTENCE_FAILED",
                    details={"failed_paths": list(scn_res.failed_paths)},
                )
            saved_paths.extend(scn_res.saved_paths)

        return SaveResult(success=True, saved_paths=saved_paths)
