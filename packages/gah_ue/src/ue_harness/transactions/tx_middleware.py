"""Layer 4 — 事务撤销、Source Control / OFPA 检出、写后回读与 PIE 安全存盘中间件。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import math
from typing import Any, Literal

from ue_harness.adapters.base import UEEngineAdapter
from ue_harness.models import (
    ModifyObjectError,
    PersistenceError,
    PiePersistenceBlockedError,
    SaveResult,
    SilentNoOpError,
    SourceControlCheckoutError,
    SourceControlLockError,
    TransactionError,
    TransactionWriteError,
    WriteVerificationResult,
)
from ue_harness.transactions.readback import (
    DEFAULT_ABS_TOL,
    DEFAULT_REL_TOL,
    UNSET,
    _validate_tolerance,
    evaluate_write_readback,
    is_ofpa_path,
    resolve_runtime_object_path,
    strip_pie_prefix,
    values_equal,
)


VALID_SAVE_POLICIES: frozenset[str] = frozenset(
    {"none", "assets", "level", "assets_and_level"}
)
VALID_PIE_SAVE_BEHAVIORS: frozenset[str] = frozenset({"block_raise", "skip"})
VALID_PIE_PATH_MODES: frozenset[str] = frozenset({"auto_prefix", "strict_validate"})
_VECTOR_PROPERTY_NAMES: frozenset[str] = frozenset(
    {"RelativeLocation", "RelativeRotation", "RelativeScale3D"}
)


def _coerce_vector_for_readback(property_name: str, val: Any) -> list[float] | None:
    if property_name not in _VECTOR_PROPERTY_NAMES:
        return None
    if isinstance(val, (list, tuple)) and len(val) == 3:
        seq = list(val)
    elif isinstance(val, Mapping):
        if len(val) != 3 or not all(isinstance(k, str) for k in val.keys()):
            return None
        low = {k.lower(): v for k, v in val.items()}
        if len(low) != 3:
            return None
        if property_name == "RelativeRotation" and set(low.keys()) == {
            "pitch",
            "yaw",
            "roll",
        }:
            seq = [low["pitch"], low["yaw"], low["roll"]]
        elif set(low.keys()) == {"x", "y", "z"}:
            seq = [low["x"], low["y"], low["z"]]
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


@dataclass(frozen=True)
class TransactionalWriteRequest:
    """Layer 4 事务写与回读校验请求。"""

    label: str
    object_path: str
    property_name: str
    action: str
    params: dict[str, Any]
    expected_value: Any = UNSET
    asset_paths: list[str] = field(default_factory=list)
    ofpa_paths: list[str] = field(default_factory=list)
    timeout_s: float = 30.0
    save_policy: Literal["none", "assets", "level", "assets_and_level"] = "none"
    pie_save_behavior: Literal["block_raise", "skip"] = "block_raise"
    pie_path_mode: Literal["auto_prefix", "strict_validate"] = "auto_prefix"
    abs_tol: float = DEFAULT_ABS_TOL
    rel_tol: float = DEFAULT_REL_TOL


class TransactionMiddleware:
    """
    强制执行五步标准写护栏：
    1. SourceControl / OFPA 锁校验与检出（他人锁定时在事务前干净中止）；
    2. 读前基线 -> begin_transaction -> modify_object -> execute_serial；
    3. 写后立即 read_property 回读校验；
    4. 静默空操作或回读偏差自动回滚并抛出 SilentNoOpError；
    5. 提交事务并按 PIE 禁令受控执行里程碑存盘。
    """

    def __init__(self, adapter: UEEngineAdapter) -> None:
        self._adapter = adapter

    @staticmethod
    def extract_package_path(object_path: str) -> str:
        """从 UE 对象路径提取磁盘包路径（自动剥离 UEDPIE_X_ 与子对象后缀）。"""
        clean = strip_pie_prefix(object_path.strip())
        if not clean:
            return ""
        no_sub = clean.split(":", 1)[0]
        slash_idx = no_sub.rfind("/")
        if slash_idx >= 0:
            prefix = no_sub[: slash_idx + 1]
            leaf = no_sub[slash_idx + 1 :]
            if "." in leaf:
                leaf = leaf.split(".", 1)[0]
            return f"{prefix}{leaf}"
        if "." in no_sub:
            return no_sub.split(".", 1)[0]
        return no_sub

    @classmethod
    def collect_affected_paths(
        cls,
        object_path: str,
        asset_paths: list[str] | None = None,
        ofpa_paths: list[str] | None = None,
        dirty_packages: list[str] | None = None,
    ) -> list[str]:
        """汇总所有需 Source Control 检出与保存的去重包路径（含 OFPA 散列目录）。"""
        ordered: list[str] = []
        seen: set[str] = set()

        def _add(raw: str) -> None:
            pkg = cls.extract_package_path(raw)
            if not pkg or pkg.startswith("/Script/"):
                return
            if not pkg.startswith("/") and not is_ofpa_path(pkg):
                return
            if pkg not in seen:
                seen.add(pkg)
                ordered.append(pkg)

        if object_path:
            _add(object_path)
        for p in asset_paths or ():
            _add(p)
        for p in ofpa_paths or ():
            _add(p)

        main_pkg = cls.extract_package_path(object_path) if object_path else ""
        for p in dirty_packages or ():
            pkg = cls.extract_package_path(p)
            if is_ofpa_path(pkg) or (main_pkg and pkg == main_pkg):
                _add(pkg)

        return ordered

    def _ensure_source_control(self, paths: list[str]) -> list[str]:
        if not paths:
            return []

        states = self._adapter.query_source_control(paths)
        locked_paths: dict[str, str] = {}
        for path in paths:
            st = states.get(path)
            if st is not None and st.is_valid and st.is_checked_out_other:
                locked_paths[path] = st.other_checked_out_user or "unknown"

        if locked_paths:
            holders = ", ".join(f"{p} (by {u})" for p, u in locked_paths.items())
            raise SourceControlLockError(
                f"Source Control lock conflict; checked out by another user: {holders}.",
                code="SOURCE_CONTROL_CHECKED_OUT_OTHER",
                locked_paths=locked_paths,
            )

        checkout_res = self._adapter.checkout_or_add(paths)
        failed_map = self._normalize_failed_map(checkout_res.failed)
        if not checkout_res.success or failed_map:
            raise SourceControlCheckoutError(
                checkout_res.error
                or f"Failed to check out or add paths: {list(failed_map.keys()) or paths}.",
                code="SOURCE_CONTROL_CHECKOUT_FAILED",
                failed_paths=failed_map,
            )

        return list(checkout_res.checked_out_paths or paths)

    @staticmethod
    def _normalize_failed_map(
        failed: dict[str, str] | list[dict[str, str]],
    ) -> dict[str, str]:
        if isinstance(failed, dict):
            return {str(k): str(v) for k, v in failed.items()}
        out: dict[str, str] = {}
        for item in failed:
            if isinstance(item, dict):
                path = str(item.get("path", ""))
                err = str(item.get("error", "checkout_failed"))
                if path:
                    out[path] = err
        return out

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
            not isinstance(req.pie_save_behavior, str)
            or req.pie_save_behavior not in VALID_PIE_SAVE_BEHAVIORS
        ):
            raise TransactionWriteError(
                f"Invalid pie_save_behavior {req.pie_save_behavior!r}; expected one of {sorted(VALID_PIE_SAVE_BEHAVIORS)}.",
                code="INVALID_PIE_SAVE_BEHAVIOR",
                details={"pie_save_behavior": req.pie_save_behavior},
            )
        if (
            not isinstance(req.pie_path_mode, str)
            or req.pie_path_mode not in VALID_PIE_PATH_MODES
        ):
            raise TransactionWriteError(
                f"Invalid pie_path_mode {req.pie_path_mode!r}; expected one of {sorted(VALID_PIE_PATH_MODES)}.",
                code="INVALID_PIE_PATH_MODE",
                details={"pie_path_mode": req.pie_path_mode},
            )
        if isinstance(req.timeout_s, bool) or not isinstance(req.timeout_s, (int, float)):
            raise ValueError(f"timeout_s must be a finite number > 0, got {req.timeout_s!r}")
        try:
            validated_timeout = float(req.timeout_s)
        except OverflowError as exc:
            raise ValueError(f"timeout_s overflows float, got {req.timeout_s!r}") from exc
        if not math.isfinite(validated_timeout) or validated_timeout <= 0.0:
            raise ValueError(f"timeout_s must be finite and > 0, got {validated_timeout!r}")
        _validate_tolerance(req.abs_tol, "abs_tol")
        _validate_tolerance(req.rel_tol, "rel_tol")

        state = self._adapter.get_state()

        if isinstance(req.params, dict):
            norm_req_target = strip_pie_prefix(req.object_path.strip()) if isinstance(req.object_path, str) else ""
            for pkey in ("object_path", "actor_path"):
                pval = req.params.get(pkey)
                if isinstance(pval, str) and pval.strip():
                    if strip_pie_prefix(pval.strip()) != norm_req_target:
                        raise TransactionWriteError(
                            f"Nested params['{pkey}']={pval!r} diverges from transaction target {req.object_path!r}.",
                            code="TRANSACTION_TARGET_MISMATCH",
                            details={
                                "object_path": req.object_path,
                                "param_key": pkey,
                                "param_value": pval,
                            },
                        )
            if isinstance(req.property_name, str) and req.property_name.strip():
                norm_req_prop = req.property_name.strip()
                for prop_k in ("property_name", "property"):
                    pprop = req.params.get(prop_k)
                    if isinstance(pprop, str) and pprop.strip():
                        if pprop.strip() != norm_req_prop:
                            raise TransactionWriteError(
                                f"Nested params['{prop_k}']={pprop!r} diverges from transaction property {req.property_name!r}.",
                                code="TRANSACTION_PROPERTY_MISMATCH",
                                details={
                                    "property_name": req.property_name,
                                    "param_key": prop_k,
                                    "param_value": pprop,
                                },
                            )

        if (
            req.save_policy != "none"
            and state.is_pie_active
            and req.pie_save_behavior == "block_raise"
        ):
            raise PiePersistenceBlockedError(
                f"Persistence policy '{req.save_policy}' is blocked while PIE is active.",
                code="PIE_PERSISTENCE_BLOCKED",
                details={"is_pie_active": True, "save_policy": req.save_policy},
            )

        runtime_path = resolve_runtime_object_path(
            req.object_path,
            is_pie_active=state.is_pie_active,
            pie_instance_id=state.pie_instance_index,
            strict=(req.pie_path_mode == "strict_validate"),
        )

        sc_paths = self.collect_affected_paths(
            req.object_path, req.asset_paths, req.ofpa_paths
        )
        checked_out = self._ensure_source_control(sc_paths)

        before = self._adapter.read_property(runtime_path, req.property_name)
        tx_id = self._adapter.begin_transaction(req.label)
        tx_ended = False

        try:
            if not self._adapter.modify_object(runtime_path):
                raise ModifyObjectError(
                    f"modify_object() returned False for '{runtime_path}'.",
                    code="MODIFY_OBJECT_FAILED",
                    details={"object_path": runtime_path, "tx_id": tx_id},
                )

            exec_params = dict(req.params) if isinstance(req.params, dict) else {}
            if runtime_path != req.object_path:
                norm_req_path = strip_pie_prefix(req.object_path.strip())
                for path_key in ("object_path", "actor_path"):
                    raw_val = exec_params.get(path_key)
                    if isinstance(raw_val, str) and (
                        raw_val == req.object_path
                        or strip_pie_prefix(raw_val.strip()) == norm_req_path
                    ):
                        exec_params[path_key] = runtime_path

            exec_res = self._adapter.execute_serial(
                req.action, exec_params, req.timeout_s
            )
            if not exec_res.success:
                raise TransactionWriteError(
                    exec_res.error
                    or f"execute_serial('{req.action}') failed during transaction.",
                    code="TRANSACTION_WRITE_FAILED",
                    details={"action": req.action, "tx_id": tx_id},
                )

            after = self._adapter.read_property(runtime_path, req.property_name)
            verified, diff, failure_kind = evaluate_write_readback(
                before,
                after,
                expected=req.expected_value,
                abs_tol=req.abs_tol,
                rel_tol=req.rel_tol,
            )
            if not verified and req.expected_value is not UNSET:
                after_vec = _coerce_vector_for_readback(req.property_name, after)
                exp_vec = _coerce_vector_for_readback(
                    req.property_name, req.expected_value
                )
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

            if not verified:
                self._adapter.end_transaction(tx_id, commit=False)
                tx_ended = True
                kind = failure_kind or "mismatch"
                expected_repr = (
                    None if req.expected_value is UNSET else req.expected_value
                )
                raise SilentNoOpError(
                    f"Silent no-op or readback mismatch on '{runtime_path}.{req.property_name}' ({kind}); rolled back tx '{tx_id}'.",
                    object_path=runtime_path,
                    property_name=req.property_name,
                    before=before,
                    expected=expected_repr,
                    after=after,
                    diff=diff,
                    transaction_label=req.label,
                    tx_id=tx_id,
                    rolled_back=True,
                    kind=kind,  # type: ignore[arg-type]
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

        if req.save_policy != "none":
            post_state = self._adapter.get_state()
            if post_state.is_pie_active:
                if req.pie_save_behavior == "block_raise":
                    raise PiePersistenceBlockedError(
                        f"Persistence policy '{req.save_policy}' is blocked while PIE is active.",
                        code="PIE_PERSISTENCE_BLOCKED",
                        details={"is_pie_active": True, "save_policy": req.save_policy},
                    )
                save_skipped_reason = "pie_active"
            else:
                save_targets = self.collect_affected_paths(
                    req.object_path,
                    req.asset_paths,
                    req.ofpa_paths,
                    post_state.dirty_packages,
                )
                if req.save_policy in ("assets", "assets_and_level") and save_targets:
                    save_res = self._adapter.save_assets(save_targets)
                    if not save_res.success:
                        raise PersistenceError(
                            save_res.error
                            or f"save_assets failed for {save_res.failed_paths or save_targets}.",
                            code="PERSISTENCE_FAILED",
                            details={
                                "failed_paths": list(save_res.failed_paths),
                                "targets": save_targets,
                            },
                        )
                if req.save_policy in ("level", "assets_and_level"):
                    lvl_res = self._adapter.save_current_level()
                    if not lvl_res.success:
                        raise PersistenceError(
                            lvl_res.error or "save_current_level failed.",
                            code="PERSISTENCE_FAILED",
                            details={"failed_paths": list(lvl_res.failed_paths)},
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
            object_path=runtime_path,
            property_name=req.property_name,
            rolled_back=False,
            checked_out_paths=checked_out,
            save_skipped_reason=save_skipped_reason,
        )

    def persist_milestone(
        self,
        asset_paths: list[str] | None = None,
        save_level: bool = True,
        ofpa_paths: list[str] | None = None,
    ) -> SaveResult:
        """里程碑显式存盘辅助方法（受 PIE 禁令与 Source Control 锁保护）。"""
        state = self._adapter.get_state()
        if state.is_pie_active:
            raise PiePersistenceBlockedError(
                "Milestone persistence is strictly forbidden while PIE is active.",
                code="PIE_PERSISTENCE_BLOCKED",
                details={"is_pie_active": True},
            )

        targets = self.collect_affected_paths(
            "",
            asset_paths=asset_paths,
            ofpa_paths=ofpa_paths,
            dirty_packages=state.dirty_packages,
        )
        if targets:
            self._ensure_source_control(targets)

        saved_paths: list[str] = []
        if targets:
            res = self._adapter.save_assets(targets)
            if not res.success:
                raise PersistenceError(
                    res.error or "save_assets failed during milestone persistence.",
                    code="PERSISTENCE_FAILED",
                    details={"failed_paths": list(res.failed_paths)},
                )
            saved_paths.extend(res.saved_paths or targets)

        if save_level:
            lvl_res = self._adapter.save_current_level()
            if not lvl_res.success:
                raise PersistenceError(
                    lvl_res.error
                    or "save_current_level failed during milestone persistence.",
                    code="PERSISTENCE_FAILED",
                    details={"failed_paths": list(lvl_res.failed_paths)},
                )
            saved_paths.extend(lvl_res.saved_paths)

        return SaveResult(success=True, saved_paths=saved_paths)
