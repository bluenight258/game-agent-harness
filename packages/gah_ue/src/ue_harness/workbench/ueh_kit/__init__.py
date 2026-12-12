"""Deterministic UEH parametric kit compiler. No editor or registry side effects."""
from .spec import (
    COMPILER_VERSION, KitArray, KitBlueprint, KitBudget, KitEnvelope, KitMaterial,
    KitMirror, KitPart, StudioValidationError, normalize_kit_blueprint,
)
from .validators import validate_kit_blueprint
from .compiler import build_kit_spawn_script, compile_kit_blueprint

__all__ = [
    "COMPILER_VERSION", "KitArray", "KitBlueprint", "KitBudget", "KitEnvelope",
    "KitMaterial", "KitMirror", "KitPart", "StudioValidationError",
    "normalize_kit_blueprint", "validate_kit_blueprint", "compile_kit_blueprint",
    "build_kit_spawn_script",
]
