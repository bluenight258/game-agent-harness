"""UE 5.8+ Python 3.11+ safe batching template with checkout, transaction, readback, and tick-safe capture."""

from __future__ import annotations

import math
from typing import Any


def checkout_or_fail(asset_paths: list[str]) -> list[str]:
    """Verify Source Control locks and check out or mark assets for add before mutation."""
    import unreal

    checked_out: list[str] = []
    for path in asset_paths:
        state = unreal.SourceControl.query_file_state(path)
        if state is None:
            continue
        if state.is_valid and state.is_checked_out_other:
            holder = getattr(state, "other_checked_out_user", "unknown")
            raise RuntimeError(f"Asset '{path}' is exclusively locked by '{holder}'.")
        if state.is_valid and not state.is_checked_out and not state.is_added:
            if not unreal.SourceControl.check_out_or_add_file(path):
                raise RuntimeError(f"Failed to check out or add asset '{path}'.")
        checked_out.append(path)
    return checked_out


def _validate_finite_vector(vec: tuple[float, float, float], *, nonzero: bool = False) -> None:
    if len(vec) != 3:
        raise ValueError(f"Expected 3D vector, got {vec!r}")
    for comp in vec:
        if not math.isfinite(comp):
            raise ValueError(f"Vector component must be finite: {vec!r}")
    if nonzero and any(abs(comp) <= 1e-8 for comp in vec):
        raise ValueError(f"Scale vector must not contain zero components: {vec!r}")


def batch_spawn_static_meshes(
    spec_list: list[dict[str, Any]],
    transaction_label: str = "BatchSpawnStaticMeshes",
    *,
    tolerance: float = 1e-4,
) -> list[dict[str, Any]]:
    """
    Spawn >=5 static mesh actors in a single serialized Game Thread transaction.

    Each spec dict accepts:
      - asset_path: str (e.g. '/Game/Meshes/SM_Pillar')
      - location: (x, y, z) in left-handed Z-up / X-forward / Y-right coordinates
      - rotation: optional (pitch, yaw, roll)
      - scale: optional (sx, sy, sz), finite and non-zero
      - label: optional actor label
      - package_paths: optional list[str] for Source Control checkout
    """
    import unreal

    if not spec_list:
        return []

    level_subsys = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    if level_subsys.is_in_play_in_editor():
        raise RuntimeError("PIE is active; refusing level authoring persistence during PIE.")

    checkout_paths: list[str] = []
    for spec in spec_list:
        for pkg in spec.get("package_paths", []):
            if pkg not in checkout_paths:
                checkout_paths.append(pkg)
    if checkout_paths:
        checkout_or_fail(checkout_paths)

    actor_subsys = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    results: list[dict[str, Any]] = []

    with unreal.ScopedEditorTransaction(transaction_label):
        for idx, spec in enumerate(spec_list):
            loc_raw = tuple(float(v) for v in spec.get("location", (0.0, 0.0, 0.0)))
            rot_raw = tuple(float(v) for v in spec.get("rotation", (0.0, 0.0, 0.0)))
            scale_raw = tuple(float(v) for v in spec.get("scale", (1.0, 1.0, 1.0)))
            _validate_finite_vector(loc_raw)
            _validate_finite_vector(rot_raw)
            _validate_finite_vector(scale_raw, nonzero=True)

            asset_obj = unreal.EditorAssetLibrary.load_asset(spec["asset_path"])
            if asset_obj is None:
                raise RuntimeError(f"Failed to load static mesh asset '{spec['asset_path']}'.")

            target_loc = unreal.Vector(*loc_raw)
            target_rot = unreal.Rotator(*rot_raw)
            actor = actor_subsys.spawn_actor_from_object(asset_obj, target_loc, target_rot)
            if actor is None:
                raise RuntimeError(f"Actor spawn returned None for '{spec['asset_path']}' at index {idx}.")

            actor.modify()
            actor.set_actor_scale3d(unreal.Vector(*scale_raw))
            if spec.get("label"):
                actor.set_actor_label(str(spec["label"]))

            actual_loc = actor.get_actor_location()
            delta = (
                abs(actual_loc.x - target_loc.x),
                abs(actual_loc.y - target_loc.y),
                abs(actual_loc.z - target_loc.z),
            )
            if max(delta) > tolerance:
                raise RuntimeError(
                    f"Silent no-op detected on '{actor.get_name()}': expected {loc_raw}, "
                    f"read back ({actual_loc.x}, {actual_loc.y}, {actual_loc.z})."
                )

            results.append(
                {
                    "actor_path": actor.get_path_name(),
                    "label": actor.get_actor_label(),
                    "requested_location": list(loc_raw),
                    "readback_location": [actual_loc.x, actual_loc.y, actual_loc.z],
                    "verified": True,
                }
            )

    if not level_subsys.save_current_level():
        raise RuntimeError("save_current_level() returned False after batch spawn.")
    return results


def schedule_tick_safe_screenshot(
    output_path: str,
    width: int = 1280,
    height: int = 720,
) -> None:
    """Schedule a high-res screenshot on the next Slate pre-tick (requires -RenderOffScreen)."""
    import unreal

    callback_handle: dict[str, Any] = {"handle": None}

    def _on_pre_tick(_delta_seconds: float) -> None:
        handle = callback_handle.get("handle")
        if handle is not None:
            unreal.unregister_slate_pre_tick_callback(handle)
            callback_handle["handle"] = None
        unreal.AutomationLibrary.take_high_res_screenshot(width, height, output_path)

    callback_handle["handle"] = unreal.register_slate_pre_tick_callback(_on_pre_tick)
