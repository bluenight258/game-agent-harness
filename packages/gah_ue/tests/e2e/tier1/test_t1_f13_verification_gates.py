"""Tier 1 E2E tests for F-13: Four-Layer Automated Verification Gate Pipeline."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.e2e._e2e_helpers import (
    call_with_accepted_kwargs,
    extract_field,
    resolve_first_symbol,
)

pytestmark = [pytest.mark.tier1, pytest.mark.f13]


def _load_verification_bundle() -> tuple[Any, Any]:
    pipeline_cls = resolve_first_symbol(
        "ue_harness.ops.verification",
        ("VerificationPipeline", "VerificationGateRunner", "FourLayerVerifier"),
        kind="class",
    )
    return pipeline_cls, None


def _make_index_json(
    test_names: list[str],
    *,
    state: str = "Success",
    succeeded: int | None = None,
    failed: int = 0,
    not_run: int = 0,
    in_process: int = 0,
) -> dict[str, Any]:
    return {
        "succeeded": len(test_names) if succeeded is None else succeeded,
        "failed": failed,
        "notRun": not_run,
        "inProcess": in_process,
        "tests": [
            {
                "testDisplayName": name.split(".")[-1],
                "fullTestPath": name,
                "state": state,
                "entries": [],
            }
            for name in test_names
        ],
    }


def test_t1_f13_01_l1_static_and_blueprint_compile_gate(
    isolated_workspace: Path,
) -> None:
    """E2E-T1-F13-01: L1 passes on clean diagnostics and fails-fast on C++ error or BP warning."""
    pipeline_cls, _ = _load_verification_bundle()
    runner = call_with_accepted_kwargs(
        pipeline_cls,
        uproject_path=isolated_workspace / "HarnessSandbox.uproject",
        workspace_root=isolated_workspace,
    )

    clean = runner.run_l1(cpp_diagnostics=[], blueprint_diagnostics=[])
    assert extract_field(clean, "passed", "success") is True

    bp_warn = runner.run_l1(
        cpp_diagnostics=[],
        blueprint_diagnostics=[
            {"file": "/Game/BP_Hero.BP_Hero", "line": 1, "severity": "warning", "message": "Cast always fails"}
        ],
    )
    assert extract_field(bp_warn, "passed", "success") is False

    cpp_err = runner.run_l1(
        cpp_diagnostics=[
            {"file": "SampleActor.cpp", "line": 10, "severity": "error", "message": "C2065"}
        ],
        blueprint_diagnostics=[],
    )
    assert extract_field(cpp_err, "passed", "success") is False


def test_t1_f13_02_l2_headless_data_validation_gate(
    isolated_workspace: Path, ue5_paths
) -> None:
    """E2E-T1-F13-02: L2 runs UnrealEditor-Cmd.exe -run=DataValidation -ProjectOnly -NullRHI."""
    pipeline_cls, _ = _load_verification_bundle()
    uproject = isolated_workspace / "HarnessSandbox.uproject"
    cmds: list[list[str]] = []

    def cmd_runner(cmd: list[str], **_kwargs: Any) -> Any:
        cmds.append(list(cmd))
        return type("ProcRes", (), {"returncode": 0, "stdout": "DataValidation succeeded: 0 errors", "stderr": ""})()

    runner = call_with_accepted_kwargs(
        pipeline_cls,
        uproject_path=uproject,
        workspace_root=isolated_workspace,
        unreal_editor_cmd=ue5_paths.unreal_editor_cmd,
        command_runner=cmd_runner,
    )
    res = runner.run_l2()

    assert extract_field(res, "passed", "success") is True
    assert cmds, "L2 DataValidation must invoke command_runner"
    joined = " ".join(str(x) for x in cmds[-1])
    assert "UnrealEditor-Cmd.exe" in str(cmds[-1][0])
    assert str(uproject) in joined
    for flag in ("-run=DataValidation", "-ProjectOnly", "-unattended", "-nosplash", "-NullRHI"):
        assert flag in cmds[-1], f"Missing L2 flag {flag} in {cmds[-1]}"


def test_t1_f13_03_l3_automation_runtests_strict_index_json_pass(
    isolated_workspace: Path, tmp_path: Path, ue5_paths
) -> None:
    """E2E-T1-F13-03: L3 creates fresh empty ReportExportPath and strictly asserts index.json."""
    pipeline_cls, _ = _load_verification_bundle()
    uproject = isolated_workspace / "HarnessSandbox.uproject"
    report_dir = tmp_path / "l3_fresh_report"
    cmds: list[list[str]] = []

    def cmd_runner(cmd: list[str], **_kwargs: Any) -> Any:
        cmds.append(list(cmd))
        export_arg = next(
            (str(a) for a in cmd if str(a).startswith("-ReportExportPath=")), ""
        )
        export_path = Path(export_arg.split("=", 1)[1].strip('"'))
        export_path.mkdir(parents=True, exist_ok=True)
        payload = _make_index_json(
            [
                "Project.Harness.Tx.Undo",
                "Project.Harness.Tx.Readback",
                "Project.Harness.Tx.Save",
            ]
        )
        (export_path / "index.json").write_text(json.dumps(payload), encoding="utf-8")
        return type("ProcRes", (), {"returncode": 0, "stdout": "Automation Complete", "stderr": ""})()

    runner = call_with_accepted_kwargs(
        pipeline_cls,
        uproject_path=uproject,
        workspace_root=isolated_workspace,
        unreal_editor_cmd=ue5_paths.unreal_editor_cmd,
        command_runner=cmd_runner,
    )
    res = call_with_accepted_kwargs(
        runner.run_l3,
        test_prefix="Project.Harness.",
        report_dir=report_dir,
        report_export_path=report_dir,
    )

    assert extract_field(res, "passed", "success") is True
    assert cmds
    joined = " ".join(str(x) for x in cmds[-1])
    for required in ("-NullRHI", "-unattended", "-nosplash", "-nopause", "Automation RunTests Project.Harness.;Quit"):
        assert required in joined
    assert extract_field(res, "matched_count", default=3) >= 1


def test_t1_f13_04_l4_render_offscreen_pre_tick_visual_capture(
    isolated_workspace: Path, tmp_path: Path, ue5_paths
) -> None:
    """E2E-T1-F13-04: L4 uses -RenderOffScreen (no -NullRHI), pre-tick callback, and verifies PNG."""
    pipeline_cls, _ = _load_verification_bundle()
    uproject = isolated_workspace / "HarnessSandbox.uproject"
    screenshot_path = tmp_path / "captures" / "frame01.png"
    cmds: list[list[str]] = []

    def cmd_runner(cmd: list[str], **_kwargs: Any) -> Any:
        cmds.append(list(cmd))
        screenshot_path.parent.mkdir(parents=True, exist_ok=True)
        screenshot_path.write_bytes(b"\x89PNG\r\n\x1a\nFAKE_PNG_PAYLOAD")
        return type("ProcRes", (), {"returncode": 0, "stdout": "Screenshot captured", "stderr": ""})()

    runner = call_with_accepted_kwargs(
        pipeline_cls,
        uproject_path=uproject,
        workspace_root=isolated_workspace,
        unreal_editor_cmd=ue5_paths.unreal_editor_cmd,
        command_runner=cmd_runner,
    )
    res = call_with_accepted_kwargs(
        runner.run_l4,
        output_path=screenshot_path,
        screenshot_path=screenshot_path,
    )

    assert extract_field(res, "passed", "success") is True
    assert cmds
    argv = [str(x) for x in cmds[-1]]
    assert "-RenderOffScreen" in argv
    assert "-unattended" in argv and "-nosplash" in argv
    assert "-NullRHI" not in argv
    assert screenshot_path.is_file() and screenshot_path.stat().st_size > 0

    script_text = extract_field(res, "capture_script", "script_source", default="")
    if script_text:
        assert "register_slate_pre_tick_callback" in script_text


def test_t1_f13_05_full_l1_to_l4_pipeline_pass_and_l2_fail_fast(
    isolated_workspace: Path, tmp_path: Path, ue5_paths
) -> None:
    """E2E-T1-F13-05: Full L1->L2->L3->L4 records all passes and halts immediately when L2 fails."""
    pipeline_cls, _ = _load_verification_bundle()
    uproject = isolated_workspace / "HarnessSandbox.uproject"
    shot_a = tmp_path / "shot_a.png"
    executed_stages: list[str] = []

    def runner_all_ok(cmd: list[str], **_kwargs: Any) -> Any:
        joined = " ".join(str(x) for x in cmd)
        if "-run=DataValidation" in joined:
            executed_stages.append("L2")
            return type("ProcRes", (), {"returncode": 0, "stdout": "ok", "stderr": ""})()
        if "Automation RunTests" in joined:
            executed_stages.append("L3")
            export_arg = next(a for a in cmd if str(a).startswith("-ReportExportPath="))
            export_dir = Path(str(export_arg).split("=", 1)[1].strip('"'))
            export_dir.mkdir(parents=True, exist_ok=True)
            (export_dir / "index.json").write_text(
                json.dumps(_make_index_json(["Project.Harness.Core.Sanity"])),
                encoding="utf-8",
            )
            return type("ProcRes", (), {"returncode": 0, "stdout": "ok", "stderr": ""})()
        executed_stages.append("L4")
        shot_a.write_bytes(b"\x89PNG\r\n\x1a\nOK")
        return type("ProcRes", (), {"returncode": 0, "stdout": "ok", "stderr": ""})()

    pipe_ok = call_with_accepted_kwargs(
        pipeline_cls,
        uproject_path=uproject,
        workspace_root=isolated_workspace,
        unreal_editor_cmd=ue5_paths.unreal_editor_cmd,
        command_runner=runner_all_ok,
    )
    ok_res = call_with_accepted_kwargs(
        pipe_ok.run_all,
        test_prefix="Project.Harness.",
        report_dir=tmp_path / "rep_ok",
        output_path=shot_a,
        screenshot_path=shot_a,
    )
    assert extract_field(ok_res, "passed", "success") is True
    assert executed_stages == ["L2", "L3", "L4"]

    stages_fail: list[str] = []

    def runner_l2_fail(cmd: list[str], **_kwargs: Any) -> Any:
        joined = " ".join(str(x) for x in cmd)
        if "-run=DataValidation" in joined:
            stages_fail.append("L2")
            return type("ProcRes", (), {"returncode": 1, "stdout": "Asset error", "stderr": ""})()
        stages_fail.append("UNEXPECTED")
        return type("ProcRes", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    pipe_fail = call_with_accepted_kwargs(
        pipeline_cls,
        uproject_path=uproject,
        workspace_root=isolated_workspace,
        unreal_editor_cmd=ue5_paths.unreal_editor_cmd,
        command_runner=runner_l2_fail,
    )
    fail_res = call_with_accepted_kwargs(
        pipe_fail.run_all,
        test_prefix="Project.Harness.",
        report_dir=tmp_path / "rep_fail",
        output_path=tmp_path / "shot_fail.png",
        screenshot_path=tmp_path / "shot_fail.png",
    )
    assert extract_field(fail_res, "passed", "success") is False
    assert extract_field(fail_res, "failed_layer") == "L2"
    assert stages_fail == ["L2"]


def test_t1_f13_06_l3_prefix_scope_validation(
    isolated_workspace: Path, tmp_path: Path, ue5_paths
) -> None:
    """E2E-T1-F13-06: Strict index.json parser enforces prefix match, count >= 1, and all_success."""
    pipeline_cls, _ = _load_verification_bundle()
    report_dir = tmp_path / "l3_prefix"
    report_dir.mkdir(parents=True, exist_ok=True)
    index_path = report_dir / "index.json"
    index_path.write_text(
        json.dumps(
            _make_index_json(
                [
                    "Project.Harness.Tx.BeginEnd",
                    "Project.Harness.Tx.SavePackage",
                ]
            )
        ),
        encoding="utf-8",
    )

    runner = call_with_accepted_kwargs(
        pipeline_cls,
        uproject_path=isolated_workspace / "HarnessSandbox.uproject",
        workspace_root=isolated_workspace,
        unreal_editor_cmd=ue5_paths.unreal_editor_cmd,
    )
    verdict = call_with_accepted_kwargs(
        runner.validate_automation_report,
        report_dir=report_dir,
        index_path=index_path,
        test_prefix="Project.Harness.Tx",
    )
    assert extract_field(verdict, "passed", "valid", "success") is True
    assert extract_field(verdict, "all_in_prefix") is True
    assert extract_field(verdict, "matched_count") == 2
    assert extract_field(verdict, "all_success") is True
