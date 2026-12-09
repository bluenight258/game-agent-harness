"""Lazy contract resolver for tests/e2e/ (fail-loud, zero silent skips)."""

from __future__ import annotations

import importlib
import inspect
import sys
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, Mapping, Sequence

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"

ContractKind = Literal["class", "callable", "enum", "any"]


class HarnessContractError(AssertionError):
    """Raised when a required ue_harness module, symbol, or contract is missing/invalid."""


@dataclass(frozen=True)
class ContractSpec:
    """Declarative specification for a lazily resolved ue_harness contract symbol."""

    module: str
    symbol: str
    kind: ContractKind = "any"
    required_attrs: tuple[str, ...] = ()


def ensure_src_on_path(repo_root: Path | None = None) -> Path | None:
    """Ensure <repo_root>/src is on sys.path if it exists on disk."""
    root = repo_root or REPO_ROOT
    src_dir = root / "src"
    if src_dir.is_dir():
        src_str = str(src_dir)
        if src_str not in sys.path:
            sys.path.insert(0, src_str)
        return src_dir
    return None


def _validate_contract(obj: Any, spec: ContractSpec) -> None:
    if spec.kind == "class" and not inspect.isclass(obj):
        raise HarnessContractError(
            f"Contract '{spec.module}.{spec.symbol}' expected a class, got {type(obj).__name__}"
        )
    if spec.kind == "callable" and not callable(obj):
        raise HarnessContractError(
            f"Contract '{spec.module}.{spec.symbol}' expected a callable, got {type(obj).__name__}"
        )
    if spec.kind == "enum" and not (inspect.isclass(obj) and issubclass(obj, Enum)):
        raise HarnessContractError(
            f"Contract '{spec.module}.{spec.symbol}' expected an Enum subclass, got {type(obj).__name__}"
        )
    if spec.required_attrs:
        missing_attrs = [attr for attr in spec.required_attrs if not hasattr(obj, attr)]
        if missing_attrs:
            raise HarnessContractError(
                f"Contract '{spec.module}.{spec.symbol}' is missing required attributes: "
                f"{', '.join(missing_attrs)}"
            )


def _normalize_spec(
    spec: ContractSpec | str,
    symbol: str | None = None,
    *,
    kind: ContractKind = "any",
    required_attrs: tuple[str, ...] = (),
) -> ContractSpec:
    if isinstance(spec, ContractSpec):
        return spec
    if not symbol:
        raise ValueError("symbol must be provided when spec is a module string")
    return ContractSpec(module=spec, symbol=symbol, kind=kind, required_attrs=required_attrs)


def load_symbol(
    spec: ContractSpec | str,
    symbol: str | None = None,
    *,
    kind: ContractKind = "any",
    required_attrs: tuple[str, ...] = (),
) -> Any:
    """Lazily import a module and resolve a contract symbol, raising HarnessContractError on failure."""
    normalized = _normalize_spec(spec, symbol, kind=kind, required_attrs=required_attrs)
    ensure_src_on_path()
    if normalized.module not in sys.modules:
        importlib.invalidate_caches()
    try:
        mod = importlib.import_module(normalized.module)
    except (ModuleNotFoundError, ImportError) as exc:
        raise HarnessContractError(
            f"Missing or unimportable module '{normalized.module}' "
            f"(required for '{normalized.symbol}'): {exc}"
        ) from exc

    if not hasattr(mod, normalized.symbol):
        raise HarnessContractError(
            f"Missing symbol '{normalized.symbol}' in module '{normalized.module}'"
        )

    obj = getattr(mod, normalized.symbol)
    _validate_contract(obj, normalized)
    return obj


def require_symbol(
    spec: ContractSpec | str,
    symbol: str | None = None,
    *,
    kind: ContractKind = "any",
    required_attrs: tuple[str, ...] = (),
) -> Any:
    """Resolve a required contract symbol or fail the test loudly (NEVER skip)."""
    try:
        return load_symbol(spec, symbol, kind=kind, required_attrs=required_attrs)
    except HarnessContractError as exc:
        pytest.fail(f"[CONTRACT_MISSING] {exc}", pytrace=False)


def require_bundle(
    specs: Mapping[str, ContractSpec | tuple[str, str]] | Sequence[ContractSpec],
) -> SimpleNamespace:
    """Resolve every contract in specs, aggregating all missing/broken targets into one failure."""
    resolved: dict[str, Any] = {}
    errors: list[str] = []

    if isinstance(specs, Mapping):
        items: list[tuple[str, ContractSpec]] = []
        for alias, raw_spec in specs.items():
            if isinstance(raw_spec, ContractSpec):
                items.append((alias, raw_spec))
            else:
                mod_name, sym_name = raw_spec
                items.append((alias, ContractSpec(module=mod_name, symbol=sym_name)))
    else:
        items = [(s.symbol, s) for s in specs]

    for alias, contract in items:
        try:
            resolved[alias] = load_symbol(contract)
        except HarnessContractError as exc:
            errors.append(f"- {alias} ({contract.module}.{contract.symbol}): {exc}")

    if errors:
        pytest.fail(
            "[CONTRACT_BUNDLE_MISSING] One or more required contracts could not be resolved:\n"
            + "\n".join(errors),
            pytrace=False,
        )

    return SimpleNamespace(**resolved)


def probe_symbol(
    module: str,
    symbol: str,
    *,
    kind: ContractKind = "any",
    required_attrs: tuple[str, ...] = (),
) -> tuple[bool, Any, str | None]:
    """Non-failing diagnostic probe reserved for harness self-check tests."""
    try:
        obj = load_symbol(module, symbol, kind=kind, required_attrs=required_attrs)
        return True, obj, None
    except HarnessContractError as exc:
        return False, None, str(exc)
