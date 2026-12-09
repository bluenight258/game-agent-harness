"""Tier 4 Real-World Application Scenario E2E tests (T4-SC-06 .. T4-SC-10 + Live Smoke)."""

from __future__ import annotations

import ast
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.e2e._e2e_helpers import (
    call_with_accepted_kwargs,
    create_orchestrator,
    create_sim_adapter,
    dispatch_tool_call,
    extract_field,
    make_tool_call_request,
    resolve_first_symbol,
)
from tests.e2e._harness_loader import require_symbol

pytestmark = [pytest.mark.tier4]


def _call_orchestrator(orchestrator: Any, request: Any) -> Any:
    fn = getattr(orchestrator, "handle_tool_call", None)
    if callable(fn):
        return fn(request)
    return dispatch_tool_call(orchestrator, request)


@pytest.mark.f04
@pytest.mark.f06
@pytest.mark.f10
def test_t4_sc_06_source_control_lock_pie_guard_and_ask_approval_flow(
    isolated_workspace: Path,
) -> None:
    """T4-SC-06 (R1): Blocks PIE persistence, >10 redirector ASK op, and OFPA other-user lock; succeeds when cleared."""
    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    actor_path = "/Game/Maps/Main.Main:PersistentLevel.Prop_1"
    ofpa_path = "/Game/__ExternalActors__/Maps/Main/1/AA/PROP01"
    sim.execute_serial("spawn_actor", {"actor_path": actor_path, "location": [0.0, 0.0, 0.0]}, 30.0)

    stack = create_orchestrator(isolated_workspace, adapter=sim)

    # 1. PIE active blocks save_current_level
    sim.set_pie_active(True, pie_instance_index=0)
    pie_resp = _call_orchestrator(
        stack.orchestrator,
        make_tool_call_request(
            call_id="sc06-pie-save",
            tool_name="save_current_level",
            toolset="editor_state",
            arguments={},
        ),
    )
    assert extract_field(pie_resp, "success", "ok") is False
    assert extract_field(extract_field(pie_resp, "error"), "code") == "PIE_PERSISTENCE_BLOCKED"

    # 2. >10 asset redirector cleanup without approval_token is blocked by DESTRUCTIVE_ASK
    many_assets = [f"/Game/Props/SM_Asset_{i}" for i in range(12)]
    ask_resp = _call_orchestrator(
        stack.orchestrator,
        make_tool_call_request(
            call_id="sc06-ask-block",
            tool_name="fix_up_redirectors",
            toolset="asset_registry",
            batch_count=12,
            arguments={"asset_paths": many_assets},
        ),
    )
    assert extract_field(ask_resp, "success", "ok") is False
    assert extract_field(extract_field(ask_resp, "error"), "code") == "DESTRUCTIVE_APPROVAL_REQUIRED"

    # 3. Stop PIE, but OFPA file is locked by "alice" -> SourceControlLockError names "alice"
    sim.set_pie_active(False)
    if hasattr(sim, "set_source_control_state"):
        sim.set_source_control_state(
            ofpa_path, is_checked_out_other=True, other_checked_out_user="alice"
        )
    elif hasattr(sim, "lock_by_other"):
        sim.lock_by_other(ofpa_path, user="alice")
    else:
        pytest.fail("[CONTRACT_MISSING] SimUEAdapter lacks set_source_control_state / lock_by_other")

    locked_resp = _call_orchestrator(
        stack.orchestrator,
        make_tool_call_request(
            call_id="sc06-ofpa-locked",
            tool_name="set_actor_property",
            toolset="level_actors",
            arguments={
                "object_path": actor_path,
                "property_name": "RelativeLocation",
                "expected_value": [50.0, 0.0, 0.0],
                "value": [50.0, 0.0, 0.0],
                "ofpa_paths": [ofpa_path],
                "save_policy": "assets_and_level",
            },
        ),
    )
    assert extract_field(locked_resp, "success", "ok") is False
    locked_err = extract_field(locked_resp, "error")
    assert "alice" in extract_field(locked_err, "message").lower()

    # 4. Unlock OFPA file & supply approval_token -> both succeed
    if hasattr(sim, "set_source_control_state"):
        sim.set_source_control_state(
            ofpa_path, is_checked_out_other=False, other_checked_out_user=None
        )
    else:
        sim.unlock_source_control(ofpa_path)

    approved_ask = _call_orchestrator(
        stack.orchestrator,
        make_tool_call_request(
            call_id="sc06-ask-approved",
            tool_name="fix_up_redirectors",
            toolset="asset_registry",
            batch_count=12,
            approval_token="HUMAN-APPROVED-001",
            arguments={"asset_paths": many_assets},
        ),
    )
    assert extract_field(approved_ask, "success", "ok") is True

    unlocked_resp = _call_orchestrator(
        stack.orchestrator,
        make_tool_call_request(
            call_id="sc06-ofpa-unlocked",
            tool_name="set_actor_property",
            toolset="level_actors",
            arguments={
                "object_path": actor_path,
                "property_name": "RelativeLocation",
                "expected_value": [50.0, 0.0, 0.0],
                "value": [50.0, 0.0, 0.0],
                "ofpa_paths": [ofpa_path],
                "save_policy": "assets_and_level",
            },
        ),
    )
    assert extract_field(unlocked_resp, "success", "ok") is True
    assert sim.read_property(actor_path, "RelativeLocation") == pytest.approx([50.0, 0.0, 0.0])


@pytest.mark.f14
def test_t4_sc_07_aaif_context_and_skill_governance_audit(
    repo_root: Path, ue5_paths
) -> None:
    """T4-SC-07 (R1/R3): End-to-end AAIF governance audit across AGENTS.md, CLAUDE.md, 3 skills, and 4 docs."""
    resolve_first_symbol(
        "ue_harness.skill_validator.validator",
        ("AAIFValidator", "SkillValidator", "validate_workspace"),
    )
    src_str = str(repo_root / "src")
    src_norm = os.path.normcase(os.path.abspath(src_str))
    env = dict(os.environ)
    existing_pp = env.get("PYTHONPATH", "")
    pp_entries = [p for p in existing_pp.split(os.pathsep) if p] if existing_pp else []
    filtered_pp = [
        p for p in pp_entries if os.path.normcase(os.path.abspath(p)) != src_norm
    ]
    env["PYTHONPATH"] = os.pathsep.join([src_str, *filtered_pp])
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [
            str(ue5_paths.host_python),
            "-m",
            "ue_harness.skill_validator",
            "--root",
            str(repo_root),
            "--format",
            "json",
        ],
        cwd=repo_root,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30.0,
    )
    assert proc.returncode == 0, f"skill_validator failed: {proc.stderr}\n{proc.stdout}"
    report = json.loads(proc.stdout)
    assert report["passed"] is True
    assert report["errors"] == []
    checked = " ".join(str(p).replace("\\", "/") for p in report["checked_files"])
    for expected in (
        "AGENTS.md",
        "CLAUDE.md",
        "ue5-level-and-blueprint-authoring",
        "ue5-cpp-build-and-verify",
        "ue5-asset-audit-and-p4",
        "module-boundaries.md",
    ):
        assert expected in checked


@pytest.mark.f15
@pytest.mark.f16
def test_t4_sc_08_one_click_reproducible_ablation_and_paper_consistency(
    repo_root: Path, tmp_path: Path, ue5_paths
) -> None:
    """T4-SC-08 (R2/R3): One-click ablation reproduces metrics matching docs/paper/ and golden_tasks.json."""
    resolve_first_symbol(
        "ue_harness.evals.ablation_runner", ("AblationRunner", "run_ablation")
    )
    script = repo_root / "evals" / "run_reproducible_evals.py"
    assert script.is_file(), f"Missing {script}"

    out_dir = tmp_path / "sc08_evals"
    src_str = str(repo_root / "src")
    src_norm = os.path.normcase(os.path.abspath(src_str))
    env = dict(os.environ)
    existing_pp = env.get("PYTHONPATH", "")
    pp_entries = [p for p in existing_pp.split(os.pathsep) if p] if existing_pp else []
    filtered_pp = [
        p for p in pp_entries if os.path.normcase(os.path.abspath(p)) != src_norm
    ]
    env["PYTHONPATH"] = os.pathsep.join([src_str, *filtered_pp])
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [str(ue5_paths.host_python), str(script), "--output-dir", str(out_dir), "--seed", "42"],
        cwd=repo_root,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60.0,
    )
    assert proc.returncode == 0, proc.stderr

    json_reports = sorted(out_dir.glob("*.json"))
    md_reports = sorted(out_dir.glob("*.md"))
    assert json_reports and md_reports
    fresh_data = json.loads(json_reports[0].read_text(encoding="utf-8"))
    assert int(extract_field(fresh_data, "task_count", "total_tasks")) >= 15

    # Cross-check committed paper docs against fresh empirical results
    paper_dir = repo_root / "docs" / "paper"
    if not paper_dir.is_dir():
        pytest.fail(f"[CONTRACT_MISSING] Paper docs directory missing: {paper_dir}", pytrace=False)
    corpus = "\n".join(p.read_text(encoding="utf-8") for p in sorted(paper_dir.rglob("*.md")))
    modes = extract_field(fresh_data, "modes", "results_by_mode", "ablation_modes")
    for m_val in (modes.values() if isinstance(modes, dict) else modes):
        rate = float(extract_field(m_val, "success_rate", "pass_rate"))
        assert (
            f"{rate * 100:.1f}%" in corpus
            or f"{round(rate * 100)}%" in corpus
            or f"{rate:.2f}" in corpus
        ), f"Fresh ablation success_rate {rate} not found in docs/paper/"


@pytest.mark.f01
@pytest.mark.f06
@pytest.mark.f07
@pytest.mark.f09
def test_t4_sc_09_adversarial_security_sandbox_and_network_isolation(
    isolated_workspace: Path,
) -> None:
    """T4-SC-09 (R1): Mixed security violations are 100% blocked; hidden tools hidden; tasks.json untampered."""
    task_store_cls = require_symbol("ue_harness.state.task_store", "TaskStore", kind="class")
    task_entry_cls = require_symbol("ue_harness.models", "TaskEntry", kind="class")
    task_tamper_cls = require_symbol("ue_harness.models", "TaskTamperError", kind="class")
    tool_search_cls = resolve_first_symbol(
        "ue_harness.mcp_host.tool_search",
        ("ToolSearchHost", "MCPToolSearchHost", "ToolSearchRegistry"),
        kind="class",
    )

    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    stack = create_orchestrator(isolated_workspace, adapter=sim)

    violating_requests = [
        make_tool_call_request(
            call_id="sec-localhost",
            tool_name="probe_endpoint",
            toolset="remote_control",
            arguments={"endpoint": "http://localhost:8000/mcp"},
        ),
        make_tool_call_request(
            call_id="sec-0000",
            tool_name="probe_endpoint",
            toolset="remote_control",
            arguments={"endpoint": "http://0.0.0.0:8000/mcp"},
        ),
        make_tool_call_request(
            call_id="sec-outside-source",
            tool_name="write_source_file",
            toolset="cpp_build",
            arguments={"file_path": "Content/Hack/Malicious.cpp", "content": "// bad"},
        ),
        make_tool_call_request(
            call_id="sec-deprecated-ell",
            tool_name="execute_python",
            toolset="python_exec",
            arguments={"code": "import unreal; unreal.EditorLevelLibrary.get_all_level_actors()"},
        ),
    ]
    for req in violating_requests:
        resp = _call_orchestrator(stack.orchestrator, req)
        assert extract_field(resp, "success", "ok") is False
        assert extract_field(resp, "error") is not None

    # Hidden system tools MUST NOT appear in MCP tools/list
    host = call_with_accepted_kwargs(
        tool_search_cls, adapter=sim, enable_tool_search=True, bEnableToolSearch=True
    )
    tools_payload = (
        host.handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        if hasattr(host, "handle_rpc")
        else {"tools": host.list_tools()}
    )
    tool_names = {t["name"] for t in extract_field(tools_payload, "tools", default=tools_payload)}
    for hidden_name in ("health", "acquire_lease", "release_lease", "tasks_snapshot", "log_tail"):
        assert hidden_name not in tool_names

    # tasks.json delete/reorder MUST be blocked
    store = task_store_cls(isolated_workspace / ".harness" / "state")
    store.initialize(
        [
            task_entry_cls(
                id="SEC-1",
                title="Immutable Task 1",
                milestone="M1",
                status="pending",
                acceptance_criteria=["Protected"],
            ),
            task_entry_cls(
                id="SEC-2",
                title="Immutable Task 2",
                milestone="M1",
                status="pending",
                acceptance_criteria=["Protected"],
            ),
        ]
    )
    with pytest.raises(task_tamper_cls):
        store.delete_task("SEC-1")
    with pytest.raises(task_tamper_cls):
        store.reorder_tasks(["SEC-2", "SEC-1"])
    assert [t.id for t in store.load()] == ["SEC-1", "SEC-2"]


@pytest.mark.f02
@pytest.mark.f12
@pytest.mark.f13
def test_t4_sc_10_ue58_headless_uproject_cli_and_payload_parity(
    repo_root: Path, tmp_path: Path, ue5_paths
) -> None:
    """T4-SC-10 (R1/R3): Unconditional HarnessSandbox.uproject, L2/L3/L4 CLI args, & UE Python 3.11 syntax parity."""
    headless_cls = require_symbol(
        "ue_harness.adapters.ue5_headless", "UE5HeadlessAdapter", kind="class"
    )
    pipeline_cls = resolve_first_symbol(
        "ue_harness.ops.verification",
        ("VerificationPipeline", "VerificationGateRunner", "FourLayerVerifier"),
        kind="class",
    )

    uproject = repo_root / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject"
    assert uproject.is_file(), f"Missing real UE 5.8.4 project: {uproject}"
    uproj_json = json.loads(uproject.read_text(encoding="utf-8"))
    enabled_plugins = {
        p["Name"] for p in uproj_json.get("Plugins", []) if p.get("Enabled") is True
    }
    assert {
        "PythonScriptPlugin",
        "EditorScriptingUtilities",
        "RemoteControl",
        "ModelContextProtocol",
    }.issubset(enabled_plugins)

    captured: list[list[str]] = []

    def dry_runner(cmd: list[str], **_kw: Any) -> Any:
        captured.append(list(cmd))
        joined = " ".join(str(x) for x in cmd)
        if "Automation RunTests" in joined:
            export_arg = next(a for a in cmd if str(a).startswith("-ReportExportPath="))
            edir = Path(str(export_arg).split("=", 1)[1].strip('"'))
            edir.mkdir(parents=True, exist_ok=True)
            (edir / "index.json").write_text(
                json.dumps(
                    {
                        "succeeded": 1,
                        "failed": 0,
                        "notRun": 0,
                        "inProcess": 0,
                        "tests": [
                            {
                                "fullTestPath": "Project.Harness.Smoke",
                                "state": "Success",
                                "entries": [],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
        if "-RenderOffScreen" in joined:
            shot = tmp_path / "dry_shot.png"
            shot.write_bytes(b"\x89PNG\r\n\x1a\nDRY")
        return type("ProcRes", (), {"returncode": 0, "stdout": '{"ok": true}', "stderr": ""})()

    adapter = call_with_accepted_kwargs(
        headless_cls,
        uproject_path=uproject,
        ue5_root=ue5_paths.ue5_root,
        unreal_editor_cmd=ue5_paths.unreal_editor_cmd,
        command_runner=dry_runner,
    )
    argv = (
        adapter.build_command(script_path="probe.py")
        if hasattr(adapter, "build_command")
        else adapter.build_cli_args(script_path="probe.py")
    )
    assert "UnrealEditor-Cmd.exe" in str(argv[0])
    assert str(uproject) in " ".join(str(x) for x in argv)

    # Validate UE Python payload templates parse cleanly without Python 3.12+ only syntax traps
    if hasattr(adapter, "render_payload"):
        payload_src = adapter.render_payload("read_property", {"object_path": "/Game/Map", "property_name": "RelativeLocation"})
        ast.parse(payload_src)

    pipe = call_with_accepted_kwargs(
        pipeline_cls,
        uproject_path=uproject,
        workspace_root=repo_root,
        unreal_editor_cmd=ue5_paths.unreal_editor_cmd,
        command_runner=dry_runner,
    )
    assert extract_field(pipe.run_l2(), "passed", "success") is True
    assert extract_field(
        call_with_accepted_kwargs(
            pipe.run_l3,
            test_prefix="Project.Harness.",
            report_dir=tmp_path / "sc10_l3",
            report_export_path=tmp_path / "sc10_l3",
        ),
        "passed",
        "success",
    ) is True
    assert extract_field(
        call_with_accepted_kwargs(
            pipe.run_l4,
            output_path=tmp_path / "dry_shot.png",
            screenshot_path=tmp_path / "dry_shot.png",
        ),
        "passed",
        "success",
    ) is True


@pytest.mark.ue5_live
@pytest.mark.f02
@pytest.mark.f12
@pytest.mark.f13
def test_t4_sc_10_live_ue58_headless_smoke(
    repo_root: Path, tmp_path: Path, ue5_paths
) -> None:
    """T4-SC-10-LIVE (Opt-in): Real C:\\UE58 UnrealEditor-Cmd.exe headless DataValidation + Python smoke."""
    headless_cls = require_symbol(
        "ue_harness.adapters.ue5_headless", "UE5HeadlessAdapter", kind="class"
    )
    pipeline_cls = resolve_first_symbol(
        "ue_harness.ops.verification",
        ("VerificationPipeline", "VerificationGateRunner", "FourLayerVerifier"),
        kind="class",
    )
    uproject = repo_root / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject"
    assert uproject.is_file(), f"Missing {uproject}"

    pipe = call_with_accepted_kwargs(
        pipeline_cls,
        uproject_path=uproject,
        workspace_root=repo_root,
        unreal_editor_cmd=ue5_paths.unreal_editor_cmd,
    )
    l2_res = pipe.run_l2()
    assert extract_field(l2_res, "passed", "success") is True

    adapter = call_with_accepted_kwargs(
        headless_cls,
        uproject_path=uproject,
        ue5_root=ue5_paths.ue5_root,
        unreal_editor_cmd=ue5_paths.unreal_editor_cmd,
        scratch_dir=tmp_path,
    )
    health = adapter.connect()
    assert extract_field(health, "healthy") is True
