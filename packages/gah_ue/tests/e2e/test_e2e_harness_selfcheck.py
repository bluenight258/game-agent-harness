"""Executable self-check meta-tests for the E2E harness infrastructure.

All 6 tests MUST pass immediately even when src/ue_harness does not exist yet.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import jsonschema
import pytest
from _pytest.outcomes import Failed

from tests.e2e._harness_loader import (
    ContractSpec,
    HarnessContractError,
    load_symbol,
    probe_symbol,
    require_bundle,
    require_symbol,
)

pytestmark = [pytest.mark.selfcheck]


def test_selfcheck_markers_registered_without_warnings(pytestconfig: pytest.Config) -> None:
    """Verify conftest.py registers selfcheck, tier1..4, ue5_live, and f01..f16 markers."""
    raw_markers = pytestconfig.getini("markers")
    registered_names = {entry.split(":", 1)[0].strip() for entry in raw_markers}

    expected = {"selfcheck", "tier1", "tier2", "tier3", "tier4", "ue5_live"}
    expected.update(f"f{idx:02d}" for idx in range(1, 17))

    missing = sorted(expected - registered_names)
    assert not missing, f"Missing programmatically registered pytest markers: {missing}"


def test_selfcheck_lazy_loader_missing_module_fails_loudly() -> None:
    """require_symbol MUST call pytest.fail (never pytest.skip) on missing modules."""
    ok, obj, err = probe_symbol("ue_harness.__nonexistent_module__", "MissingClass")
    assert ok is False
    assert obj is None
    assert err is not None and "ue_harness.__nonexistent_module__" in err

    with pytest.raises(Failed) as exc_info:
        require_symbol("ue_harness.__nonexistent_module__", "MissingClass")

    msg = str(exc_info.value)
    assert "ue_harness.__nonexistent_module__" in msg
    assert "MissingClass" in msg


def test_selfcheck_lazy_loader_bundle_aggregates_all_failures() -> None:
    """require_bundle MUST report every missing contract in one failure message."""
    specs = {
        "alpha": ContractSpec("ue_harness.__missing_alpha__", "AlphaGate", kind="class"),
        "beta": ContractSpec("ue_harness.__missing_beta__", "BetaDispatcher", kind="class"),
    }
    with pytest.raises(Failed) as exc_info:
        require_bundle(specs)

    msg = str(exc_info.value)
    assert "__missing_alpha__" in msg and "AlphaGate" in msg
    assert "__missing_beta__" in msg and "BetaDispatcher" in msg


def test_selfcheck_lazy_loader_loads_dynamic_tmp_module(tmp_path: Path) -> None:
    """load_symbol resolves valid classes/callables and rejects mismatched contract kinds."""
    pkg_dir = tmp_path / "src" / "fake_ue_harness"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "sample_contract.py").write_text(
        "class FakeAdapter:\n"
        "    def connect(self):\n"
        "        return True\n"
        "\n"
        "def helper_fn(x):\n"
        "    return x + 1\n",
        encoding="utf-8",
    )

    fake_src = str(tmp_path / "src")
    sys.path.insert(0, fake_src)
    try:
        adapter_cls = load_symbol(
            ContractSpec(
                "fake_ue_harness.sample_contract",
                "FakeAdapter",
                kind="class",
                required_attrs=("connect",),
            )
        )
        assert adapter_cls().connect() is True

        fn = load_symbol("fake_ue_harness.sample_contract", "helper_fn", kind="callable")
        assert fn(41) == 42

        with pytest.raises(HarnessContractError):
            load_symbol(
                ContractSpec(
                    "fake_ue_harness.sample_contract",
                    "FakeAdapter",
                    kind="class",
                    required_attrs=("nonexistent_method",),
                )
            )
    finally:
        if fake_src in sys.path:
            sys.path.remove(fake_src)
        for mod_name in list(sys.modules):
            if mod_name == "fake_ue_harness" or mod_name.startswith("fake_ue_harness."):
                sys.modules.pop(mod_name, None)


def test_selfcheck_isolated_workspace_layout_and_uproject_schema(
    isolated_workspace: Path, repo_root: Path
) -> None:
    """isolated_workspace creates UE5/OFPA/harness layout without touching repo_root."""
    assert isolated_workspace.resolve() != repo_root.resolve()
    assert (isolated_workspace / ".harness" / "state").is_dir()
    assert (isolated_workspace / "Source" / "HarnessSandbox").is_dir()
    assert (isolated_workspace / "Content" / "__ExternalActors__").is_dir()
    assert (isolated_workspace / "Content" / "__ExternalObjects__").is_dir()
    assert (isolated_workspace / "Config" / "DefaultEngine.ini").is_file()

    uproject_path = isolated_workspace / "HarnessSandbox.uproject"
    assert uproject_path.is_file()
    uproject = json.loads(uproject_path.read_text(encoding="utf-8"))
    enabled_plugins = {
        p["Name"] for p in uproject.get("Plugins", []) if p.get("Enabled") is True
    }
    assert {
        "PythonScriptPlugin",
        "EditorScriptingUtilities",
        "RemoteControl",
        "ModelContextProtocol",
    }.issubset(enabled_plugins)


def test_selfcheck_free_loopback_port_and_schema_validators(
    free_loopback_port: int, e2e_schema_validators
) -> None:
    """free_loopback_port returns an unprivileged port and schema validators enforce contracts."""
    assert isinstance(free_loopback_port, int)
    assert 1024 <= free_loopback_port <= 65535

    e2e_schema_validators.validate_task_entry(
        {
            "id": "T-01",
            "title": "Verify gateway",
            "milestone": "M1",
            "status": "pending",
            "acceptance_criteria": ["Passes Tier 1"],
            "verified_evidence": None,
        }
    )
    e2e_schema_validators.validate_tool_call_request(
        {
            "call_id": "c1",
            "tool_name": "set_actor_location",
            "toolset": "level_actors",
            "arguments": {"location": [1.0, 2.0, 3.0]},
            "batch_count": 1,
            "is_homogeneous": False,
            "caller_step": 0,
        }
    )
    e2e_schema_validators.validate_write_verification_result(
        {
            "before": [0.0, 0.0, 0.0],
            "after": [1.0, 2.0, 3.0],
            "diff": {"RelativeLocation": {"before": [0.0, 0.0, 0.0], "after": [1.0, 2.0, 3.0]}},
            "verified": True,
            "transaction_label": "MoveCube",
            "saved": True,
        }
    )

    with pytest.raises(jsonschema.ValidationError):
        e2e_schema_validators.validate_task_entry(
            {
                "id": "T-01",
                "title": "Bad status",
                "milestone": "M1",
                "status": "completed",
                "acceptance_criteria": [],
                "verified_evidence": None,
            }
        )
