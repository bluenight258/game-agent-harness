"""Tier 2 Boundary Value Analysis E2E tests for F-13: Verification Gates Bounds."""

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

pytestmark = [pytest.mark.tier2, pytest.mark.f13]


def _load_pipeline_cls() -> Any:
    return resolve_first_symbol(
        "ue_harness.ops.verification",
        ("VerificationPipeline", "VerificationGateRunner", "FourLayerVerifier"),
        kind="class",
    )


@pytest.mark.parametrize("mode", ["missing", "corrupt"])
def test_t2_f13_01_l3_exit_zero_with_missing_or_corrupt_index_json_fails(
    isolated_workspace: Path, tmp_path: Path, ue5_paths, mode: str
) -> None:
    """E2E-T2-F13-01: L3 exit code 0 MUST fail when index.json is missing or corrupt JSON."""
    pipeline_cls = _load_pipeline_cls()
    report_dir = tmp_path / f"l3_{mode}"

    def runner(cmd: list[str], **_kwargs: Any) -> Any:
        export_arg = next(a for a in cmd if str(a).startswith("-ReportExportPath="))
        export_dir = Path(str(export_arg).split("=", 1)[1].strip('"'))
        export_dir.mkdir(parents=True, exist_ok=True)
        if mode == "corrupt":
            (export_dir / "index.json").write_text('{"tests": [', encoding="utf-8")
        return type("ProcRes", (), {"returncode": 0, "stdout": "Exit 0", "stderr": ""})()

    pipe = call_with_accepted_kwargs(
        pipeline_cls,
        uproject_path=isolated_workspace / "HarnessSandbox.uproject",
        workspace_root=isolated_workspace,
        unreal_editor_cmd=ue5_paths.unreal_editor_cmd,
        command_runner=runner,
    )
    res = call_with_accepted_kwargs(
        pipe.run_l3,
        test_prefix="Project.Harness.",
        report_dir=report_dir,
        report_export_path=report_dir,
    )
    assert extract_field(res, "passed", "success") is False


def test_t2_f13_02_l3_exit_zero_with_matched_count_zero_fails(
    isolated_workspace: Path, tmp_path: Path, ue5_paths
) -> None:
    """E2E-T2-F13-02: L3 exit code 0 with 0 matched tests in index.json MUST fail (false-pass trap)."""
    pipeline_cls = _load_pipeline_cls()
    report_dir = tmp_path / "l3_empty_matches"

    def runner(cmd: list[str], **_kwargs: Any) -> Any:
        export_arg = next(a for a in cmd if str(a).startswith("-ReportExportPath="))
        export_dir = Path(str(export_arg).split("=", 1)[1].strip('"'))
        export_dir.mkdir(parents=True, exist_ok=True)
        (export_dir / "index.json").write_text(
            json.dumps({"succeeded": 0, "failed": 0, "notRun": 0, "inProcess": 0, "tests": []}),
            encoding="utf-8",
        )
        return type("ProcRes", (), {"returncode": 0, "stdout": "0 tests run", "stderr": ""})()

    pipe = call_with_accepted_kwargs(
        pipeline_cls,
        uproject_path=isolated_workspace / "HarnessSandbox.uproject",
        workspace_root=isolated_workspace,
        unreal_editor_cmd=ue5_paths.unreal_editor_cmd,
        command_runner=runner,
    )
    res = call_with_accepted_kwargs(
        pipe.run_l3,
        test_prefix="Project.Harness.",
        report_dir=report_dir,
        report_export_path=report_dir,
    )
    assert extract_field(res, "passed", "success") is False


@pytest.mark.parametrize(
    "variant,payload",
    [
        (
            "failed_nonzero",
            {
                "succeeded": 0,
                "failed": 1,
                "notRun": 0,
                "inProcess": 0,
                "tests": [
                    {"fullTestPath": "Project.Harness.A", "state": "Fail", "entries": []}
                ],
            },
        ),
        (
            "not_run_nonzero",
            {
                "succeeded": 1,
                "failed": 0,
                "notRun": 1,
                "inProcess": 0,
                "tests": [
                    {"fullTestPath": "Project.Harness.A", "state": "Success", "entries": []},
                    {"fullTestPath": "Project.Harness.B", "state": "NotRun", "entries": []},
                ],
            },
        ),
        (
            "in_process_nonzero",
            {
                "succeeded": 0,
                "failed": 0,
                "notRun": 0,
                "inProcess": 1,
                "tests": [
                    {"fullTestPath": "Project.Harness.A", "state": "InProcess", "entries": []}
                ],
            },
        ),
        (
            "out_of_prefix",
            {
                "succeeded": 1,
                "failed": 0,
                "notRun": 0,
                "inProcess": 0,
                "tests": [
                    {"fullTestPath": "OtherSuite.Unrelated.Test", "state": "Success", "entries": []}
                ],
            },
        ),
    ],
)
def test_t2_f13_03_l3_failed_notrun_inprocess_or_out_of_prefix_fails(
    isolated_workspace: Path, tmp_path: Path, ue5_paths, variant: str, payload: dict[str, Any]
) -> None:
    """E2E-T2-F13-03: Any failed, notRun, inProcess, or out-of-prefix test causes L3 failure."""
    pipeline_cls = _load_pipeline_cls()
    report_dir = tmp_path / f"l3_{variant}"
    report_dir.mkdir(parents=True, exist_ok=True)
    index_path = report_dir / "index.json"
    index_path.write_text(json.dumps(payload), encoding="utf-8")

    pipe = call_with_accepted_kwargs(
        pipeline_cls,
        uproject_path=isolated_workspace / "HarnessSandbox.uproject",
        workspace_root=isolated_workspace,
        unreal_editor_cmd=ue5_paths.unreal_editor_cmd,
    )
    res = call_with_accepted_kwargs(
        pipe.validate_automation_report,
        report_dir=report_dir,
        index_path=index_path,
        test_prefix="Project.Harness.",
    )
    assert extract_field(res, "passed", "valid", "success") is False


def test_t2_f13_04_l3_non_empty_report_export_path_rejected(
    isolated_workspace: Path, tmp_path: Path, ue5_paths
) -> None:
    """E2E-T2-F13-04: Pre-populated ReportExportPath with stale index.json is rejected before run."""
    pipeline_cls = _load_pipeline_cls()
    stale_dir = tmp_path / "stale_report"
    stale_dir.mkdir(parents=True, exist_ok=True)
    (stale_dir / "index.json").write_text('{"succeeded": 1}', encoding="utf-8")

    runner_invoked: list[bool] = []

    def runner(_cmd: list[str], **_kwargs: Any) -> Any:
        runner_invoked.append(True)
        return type("ProcRes", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    pipe = call_with_accepted_kwargs(
        pipeline_cls,
        uproject_path=isolated_workspace / "HarnessSandbox.uproject",
        workspace_root=isolated_workspace,
        unreal_editor_cmd=ue5_paths.unreal_editor_cmd,
        command_runner=runner,
    )

    try:
        res = call_with_accepted_kwargs(
            pipe.run_l3,
            test_prefix="Project.Harness.",
            report_dir=stale_dir,
            report_export_path=stale_dir,
        )
        assert extract_field(res, "passed", "success") is False
    except (ValueError, FileExistsError, Exception):
        pass

    assert runner_invoked == [], "Runner must NOT execute with non-empty ReportExportPath"


def test_t2_f13_05_l4_null_rhi_incompatibility_rejected(
    isolated_workspace: Path, tmp_path: Path, ue5_paths
) -> None:
    """E2E-T2-F13-05: L4 visual capture refuses -NullRHI before launching UnrealEditor-Cmd."""
    pipeline_cls = _load_pipeline_cls()
    launched: list[bool] = []

    def runner(_cmd: list[str], **_kwargs: Any) -> Any:
        launched.append(True)
        return type("ProcRes", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    pipe = call_with_accepted_kwargs(
        pipeline_cls,
        uproject_path=isolated_workspace / "HarnessSandbox.uproject",
        workspace_root=isolated_workspace,
        unreal_editor_cmd=ue5_paths.unreal_editor_cmd,
        command_runner=runner,
    )

    with pytest.raises(Exception):
        res = call_with_accepted_kwargs(
            pipe.run_l4,
            output_path=tmp_path / "shot.png",
            screenshot_path=tmp_path / "shot.png",
            use_null_rhi=True,
            extra_args=["-NullRHI"],
        )
        if extract_field(res, "passed", "success", default=True) is False:
            raise ValueError("NullRHI rejected")

    assert launched == []


@pytest.mark.parametrize("exit_code", [1, -1073741819])
def test_t2_f13_06_l2_nonzero_exit_code_fails_despite_benign_stdout(
    isolated_workspace: Path, ue5_paths, exit_code: int
) -> None:
    """E2E-T2-F13-06: L2 DataValidation fails on non-zero exit code even when stdout says 0 errors."""
    pipeline_cls = _load_pipeline_cls()

    def runner(_cmd: list[str], **_kwargs: Any) -> Any:
        return type("ProcRes", (), {"returncode": exit_code, "stdout": "0 errors, 0 warnings", "stderr": ""})()

    pipe = call_with_accepted_kwargs(
        pipeline_cls,
        uproject_path=isolated_workspace / "HarnessSandbox.uproject",
        workspace_root=isolated_workspace,
        unreal_editor_cmd=ue5_paths.unreal_editor_cmd,
        command_runner=runner,
    )
    res = pipe.run_l2()
    assert extract_field(res, "passed", "success") is False
