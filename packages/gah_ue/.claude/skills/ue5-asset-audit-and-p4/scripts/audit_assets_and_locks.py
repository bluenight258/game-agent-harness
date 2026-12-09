"""Pure-Python helper for OFPA path detection, asset naming audit, >10 ASK threshold, and P4 lock checks."""

from __future__ import annotations

from pathlib import Path
from typing import Any

DESTRUCTIVE_ASSET_COUNT_THRESHOLD = 10
OFPA_MARKERS: tuple[str, ...] = ("/__ExternalActors__/", "/__ExternalObjects__/")

ASSET_PREFIX_MAP: dict[str, tuple[str, ...]] = {
    "Blueprint": ("BP_",),
    "WidgetBlueprint": ("WBP_",),
    "StaticMesh": ("SM_",),
    "SkeletalMesh": ("SK_",),
    "Material": ("M_",),
    "MaterialInstance": ("MI_",),
    "MaterialFunction": ("MF_",),
    "Texture2D": ("T_",),
    "World": ("L_",),
    "LevelSequence": ("LS_",),
    "DataTable": ("DT_",),
    "DataAsset": ("DA_",),
    "Enum": ("E_",),
    "Struct": ("F_",),
}


def is_ofpa_package_path(path: str) -> bool:
    """Return True if path belongs to World Partition __ExternalActors__ or __ExternalObjects__."""
    norm = path.replace("\\", "/")
    return any(marker in norm for marker in OFPA_MARKERS) or (
        norm.startswith("__ExternalActors__/")
        or norm.startswith("__ExternalObjects__/")
    )


def requires_destructive_ask(
    asset_paths: list[str],
    *,
    all_project: bool = False,
    threshold: int = DESTRUCTIVE_ASSET_COUNT_THRESHOLD,
) -> dict[str, Any]:
    """Evaluate whether an asset deletion or redirector cleanup triggers RiskTier.DESTRUCTIVE_ASK."""
    unique_paths = sorted({p.replace("\\", "/") for p in asset_paths})
    ofpa_paths = [p for p in unique_paths if is_ofpa_package_path(p)]
    ask_required = all_project or len(unique_paths) > threshold
    return {
        "ask_required": ask_required,
        "count": len(unique_paths),
        "threshold": threshold,
        "all_project": all_project,
        "ofpa_count": len(ofpa_paths),
        "affected_paths": unique_paths,
    }


def check_naming_prefix(asset_name: str, asset_class: str) -> bool:
    """Return True if asset_name satisfies the prefix convention for asset_class."""
    prefixes = ASSET_PREFIX_MAP.get(asset_class)
    if not prefixes:
        return True
    stem = Path(asset_name).stem
    return any(stem.startswith(prefix) for prefix in prefixes)


def audit_and_checkout_ue_assets(asset_paths: list[str]) -> dict[str, Any]:
    """
    Query UE Source Control state for assets (including OFPA paths) and check out if unlocked.

    Must be run inside UE Python where `unreal` is importable.
    """
    import unreal

    locked_by_others: list[dict[str, str]] = []
    checked_out: list[str] = []

    for path in asset_paths:
        state = unreal.SourceControl.query_file_state(path)
        if state is None:
            continue
        if state.is_valid and state.is_checked_out_other:
            locked_by_others.append(
                {
                    "path": path,
                    "holder": str(getattr(state, "other_checked_out_user", "unknown")),
                }
            )

    if locked_by_others:
        raise RuntimeError(
            f"Aborting write: {len(locked_by_others)} asset(s) locked by other users: {locked_by_others}"
        )

    for path in asset_paths:
        state = unreal.SourceControl.query_file_state(path)
        if state is None:
            continue
        if state.is_valid and not state.is_checked_out and not state.is_added:
            if not unreal.SourceControl.check_out_or_add_file(path):
                raise RuntimeError(f"Failed to check out or add '{path}'.")
        checked_out.append(path)

    return {
        "checked_out": checked_out,
        "ofpa_paths": [p for p in checked_out if is_ofpa_package_path(p)],
        "locked_by_others": locked_by_others,
    }
