"""Tier 1 E2E tests for F-11: Dual-Track C++ Build Router & Shared Build Lease."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from tests.e2e._e2e_helpers import (
    call_with_accepted_kwargs,
    extract_field,
    init_temp_git_repo,
    resolve_first_symbol,
)
from tests.e2e._harness_loader import require_symbol

pytestmark = [pytest.mark.tier1, pytest.mark.f11]


def _load_build_router_cls() -> Any:
    return resolve_first_symbol(
        "ue_harness.ops.build_router",
        ("BuildRouter", "CppBuildRouter"),
        kind="class",
    )


def _load_lease_cls() -> Any:
    return resolve_first_symbol(
        "ue_harness.ops.lease",
        ("SharedBuildLease", "BuildLease"),
        kind="class",
    )


def _load_compiler_parser() -> Any:
    return resolve_first_symbol(
        "ue_harness.ops.compiler_parser",
        ("parse_compiler_diagnostics", "parse_build_output", "CompilerDiagnosticParser"),
    )


def _normalize_track_name(result: Any) -> str:
    raw = extract_field(result, "track", "route", "build_track", "mode", default=result)
    if hasattr(raw, "value"):
        raw = raw.value
    elif hasattr(raw, "name"):
        raw = raw.name
    return str(raw).upper()


def test_t1_f11_01_track_a_cpp_body_only_selects_live_coding(tmp_path: Path) -> None:
    """E2E-T1-F11-01: .cpp body-only diff routes to LIVE_CODING with >=120s deferred compile."""
    repo = init_temp_git_repo(tmp_path / "repo")
    cpp_file = repo / "Source" / "HarnessSandbox" / "SampleActor.cpp"
    cpp_file.write_text(
        '#include "SampleActor.h"\n'
        "void ASampleActor::Tick(float DeltaTime) {\n"
        "    const float Scaled = DeltaTime * 2.0f;\n"
        "    (void)Scaled;\n"
        "}\n",
        encoding="utf-8",
    )

    router_cls = _load_build_router_cls()
    recorded_calls: list[dict[str, Any]] = []

    def live_coding_runner(timeout_s: float = 120.0, **_kwargs: Any) -> Any:
        recorded_calls.append({"timeout_s": timeout_s, "deferred": True})
        return {
            "success": True,
            "deferred": True,
            "game_thread_released": True,
            "diagnostics": [],
        }

    router = call_with_accepted_kwargs(
        router_cls,
        repo_root=repo,
        project_root=repo,
        workspace_root=repo,
        live_coding_enabled=True,
        is_live_coding_enabled=True,
        live_coding_runner=live_coding_runner,
    )

    if hasattr(router, "classify_diff"):
        decision = call_with_accepted_kwargs(
            router.classify_diff,
            repo_root=repo,
            live_coding_enabled=True,
        )
    elif hasattr(router, "select_track"):
        decision = call_with_accepted_kwargs(
            router.select_track,
            repo_root=repo,
            live_coding_enabled=True,
        )
    else:
        decision = call_with_accepted_kwargs(
            router.route_and_build,
            repo_root=repo,
            timeout_s=120.0,
            live_coding_enabled=True,
        )

    track_name = _normalize_track_name(decision)
    assert "LIVE_CODING" in track_name

    if hasattr(router, "execute_live_coding") and not recorded_calls:
        exec_res = call_with_accepted_kwargs(
            router.execute_live_coding,
            timeout_s=120.0,
            deferred=True,
        )
    elif hasattr(router, "build") and not recorded_calls:
        exec_res = call_with_accepted_kwargs(
            router.build,
            repo_root=repo,
            timeout_s=120.0,
            live_coding_enabled=True,
        )
    else:
        exec_res = decision

    effective_timeout = extract_field(
        exec_res, "timeout_s", "effective_timeout_s", default=120.0
    )
    assert float(effective_timeout) >= 120.0
    diagnostics = extract_field(exec_res, "diagnostics", default=[])
    assert isinstance(diagnostics, list)


def test_t1_f11_02_track_b_header_edit_runs_5_step_cold_ubt_rebuild(
    tmp_path: Path,
) -> None:
    """E2E-T1-F11-02: .h diff selects COLD_UBT_REBUILD and executes strict 5-step sequence."""
    repo = init_temp_git_repo(tmp_path / "repo")
    hdr_file = repo / "Source" / "HarnessSandbox" / "SampleActor.h"
    hdr_file.write_text(
        '#pragma once\n#include "GameFramework/Actor.h"\n'
        "class ASampleActor : public AActor {\n"
        "public:\n"
        "    void HelperMethod();\n"
        "};\n",
        encoding="utf-8",
    )

    router_cls = _load_build_router_cls()
    lease_cls = _load_lease_cls()
    lease = call_with_accepted_kwargs(
        lease_cls,
        lease_dir=tmp_path / "leases",
        lock_path=tmp_path / "leases" / "build.lease.json",
        workspace_root=repo,
    )

    events: list[str] = []
    ubt_commands: list[list[str]] = []

    def save_and_shutdown() -> bool:
        events.append("step1_save_shutdown")
        return True

    def cleanup_zombies() -> list[int]:
        events.append("step2_cleanup_zombies")
        return []

    def run_ubt(cmd: list[str], **_kwargs: Any) -> Any:
        events.append("step3_ubt_build")
        ubt_commands.append(list(cmd))
        return type("ProcRes", (), {"returncode": 0, "stdout": "Build succeeded", "stderr": ""})()

    def relaunch_and_wait() -> bool:
        events.append("step4_relaunch_wait_health")
        return True

    def run_post_gates() -> dict[str, Any]:
        events.append("step5_post_gates_l2_l3")
        return {"L2": True, "L3": True, "passed": True}

    router = call_with_accepted_kwargs(
        router_cls,
        repo_root=repo,
        project_root=repo,
        workspace_root=repo,
        lease=lease,
        save_and_shutdown=save_and_shutdown,
        shutdown_editor=save_and_shutdown,
        cleanup_zombies=cleanup_zombies,
        command_runner=run_ubt,
        ubt_runner=run_ubt,
        relaunch_editor=relaunch_and_wait,
        wait_for_health=relaunch_and_wait,
        post_build_gates=run_post_gates,
        run_verification_gates=run_post_gates,
    )

    if hasattr(router, "execute_cold_rebuild"):
        res = call_with_accepted_kwargs(
            router.execute_cold_rebuild,
            target="HarnessSandboxEditor",
            config="Development",
            platform="Win64",
            timeout_s=120.0,
        )
    elif hasattr(router, "route_and_build"):
        res = call_with_accepted_kwargs(
            router.route_and_build,
            repo_root=repo,
            target="HarnessSandboxEditor",
            config="Development",
            platform="Win64",
            timeout_s=120.0,
        )
    else:
        res = call_with_accepted_kwargs(
            router.build,
            repo_root=repo,
            target="HarnessSandboxEditor",
            config="Development",
            platform="Win64",
            timeout_s=120.0,
        )

    assert extract_field(res, "success", "passed", default=True) is True
    assert "COLD" in _normalize_track_name(res) or events
    assert events == [
        "step1_save_shutdown",
        "step2_cleanup_zombies",
        "step3_ubt_build",
        "step4_relaunch_wait_health",
        "step5_post_gates_l2_l3",
    ]
    assert ubt_commands, "Track B cold rebuild must invoke UBT command"
    flat = " ".join(str(x) for x in ubt_commands[-1])
    assert "Development" in flat and "Editor" in flat and "Win64" in flat


@pytest.mark.parametrize(
    "case_name,rel_path,new_content",
    [
        (
            "up_property",
            "Source/HarnessSandbox/SampleActor.cpp",
            '#include "SampleActor.h"\n// UPROPERTY(EditAnywhere)\nvoid ASampleActor::Tick(float d) {}\n',
        ),
        (
            "u_function",
            "Source/HarnessSandbox/SampleActor.cpp",
            '#include "SampleActor.h"\n// UFUNCTION(BlueprintCallable)\nvoid ASampleActor::Tick(float d) {}\n',
        ),
        (
            "u_class",
            "Source/HarnessSandbox/SampleActor.cpp",
            '#include "SampleActor.h"\n// UCLASS()\nvoid ASampleActor::Tick(float d) {}\n',
        ),
        (
            "u_struct",
            "Source/HarnessSandbox/SampleActor.cpp",
            '#include "SampleActor.h"\n// USTRUCT()\nvoid ASampleActor::Tick(float d) {}\n',
        ),
        (
            "u_enum",
            "Source/HarnessSandbox/SampleActor.cpp",
            '#include "SampleActor.h"\n// UENUM()\nvoid ASampleActor::Tick(float d) {}\n',
        ),
        (
            "build_cs",
            "Source/HarnessSandbox/HarnessSandbox.Build.cs",
            'using UnrealBuildTool;\npublic class HarnessSandbox : ModuleRules { /* CoreUObject */ }\n',
        ),
    ],
    ids=["up_property", "u_function", "u_class", "u_struct", "u_enum", "build_cs"],
)
def test_t1_f11_03_track_b_reflection_macros_and_build_cs_classify_cold_rebuild(
    tmp_path: Path, case_name: str, rel_path: str, new_content: str
) -> None:
    """E2E-T1-F11-03: Reflection macros (UCLASS/UPROPERTY/UFUNCTION/USTRUCT/UENUM) and .Build.cs require Track B."""
    repo = init_temp_git_repo(tmp_path / f"repo_{case_name}")
    (repo / rel_path).write_text(new_content, encoding="utf-8")

    router_cls = _load_build_router_cls()
    router = call_with_accepted_kwargs(
        router_cls, repo_root=repo, project_root=repo, workspace_root=repo
    )

    if hasattr(router, "classify_diff"):
        decision = call_with_accepted_kwargs(
            router.classify_diff, repo_root=repo, live_coding_enabled=True
        )
    elif hasattr(router, "select_track"):
        decision = call_with_accepted_kwargs(
            router.select_track, repo_root=repo, live_coding_enabled=True
        )
    else:
        decision = call_with_accepted_kwargs(
            router.decide, repo_root=repo, live_coding_enabled=True
        )

    track = _normalize_track_name(decision)
    assert "COLD" in track and "LIVE_CODING" not in track


def test_t1_f11_04_track_b_added_source_file_triggers_projectfiles_before_ubt(
    tmp_path: Path,
) -> None:
    """E2E-T1-F11-04: Adding new .h/.cpp source files executes UBT -projectfiles before compile."""
    repo = init_temp_git_repo(tmp_path / "repo")
    (repo / "Source" / "HarnessSandbox" / "NewActor.h").write_text(
        "#pragma once\nclass ANewActor {};\n", encoding="utf-8"
    )
    (repo / "Source" / "HarnessSandbox" / "NewActor.cpp").write_text(
        '#include "NewActor.h"\n', encoding="utf-8"
    )

    router_cls = _load_build_router_cls()
    cmds: list[str] = []

    def runner(cmd: list[str], **_kwargs: Any) -> Any:
        cmds.append(" ".join(str(x) for x in cmd))
        return type("ProcRes", (), {"returncode": 0, "stdout": "ok", "stderr": ""})()

    router = call_with_accepted_kwargs(
        router_cls,
        repo_root=repo,
        project_root=repo,
        workspace_root=repo,
        command_runner=runner,
        ubt_runner=runner,
        save_and_shutdown=lambda: True,
        cleanup_zombies=lambda: [],
        relaunch_editor=lambda: True,
        post_build_gates=lambda: {"passed": True},
    )

    if hasattr(router, "route_and_build"):
        call_with_accepted_kwargs(
            router.route_and_build,
            repo_root=repo,
            target="HarnessSandboxEditor",
            config="Development",
            platform="Win64",
            timeout_s=120.0,
        )
    else:
        call_with_accepted_kwargs(
            router.execute_cold_rebuild,
            repo_root=repo,
            target="HarnessSandboxEditor",
            config="Development",
            platform="Win64",
            timeout_s=120.0,
        )

    projectfiles_idx = next(
        (i for i, c in enumerate(cmds) if "-projectfiles" in c.lower()), None
    )
    compile_idx = next(
        (
            i
            for i, c in enumerate(cmds)
            if "development" in c.lower() and "win64" in c.lower() and "-projectfiles" not in c.lower()
        ),
        None,
    )
    assert projectfiles_idx is not None, f"Expected UBT -projectfiles command, got: {cmds}"
    assert compile_idx is not None, f"Expected Development Editor Win64 compile command, got: {cmds}"
    assert projectfiles_idx < compile_idx


def test_t1_f11_05_structured_compile_diagnostic_parser_and_schema(
    e2e_schema_validators,
) -> None:
    """E2E-T1-F11-05: Compiler parser emits schema-valid CompileDiagnostic items for MSVC & LNK."""
    parser_obj = _load_compiler_parser()
    diag_cls = require_symbol("ue_harness.models", "CompileDiagnostic", kind="class")

    raw_log = (
        r"C:\Proj\Source\HarnessSandbox\SampleActor.cpp(42): error C2065: 'MissingVar': undeclared identifier"
        + "\n"
        + r"C:\Proj\Source\HarnessSandbox\SampleActor.h(17): warning C4996: 'OldFunc': deprecated"
        + "\n"
        + r"SampleActor.cpp.obj : error LNK2019: unresolved external symbol __imp_Foo"
        + "\n"
    )

    if callable(parser_obj) and not isinstance(parser_obj, type):
        diagnostics = parser_obj(raw_log)
    else:
        instance = parser_obj()
        parse_fn = getattr(instance, "parse", None) or getattr(instance, "parse_output")
        diagnostics = parse_fn(raw_log)

    assert len(diagnostics) >= 3
    for item in diagnostics:
        if isinstance(item, diag_cls):
            assert item.file
            assert isinstance(item.line, int) and item.line >= 0
            assert item.severity in ("error", "warning")
            assert item.message
        e2e_schema_validators.validate_compile_diagnostic(item)

    severities = [extract_field(d, "severity") for d in diagnostics]
    assert "error" in severities and "warning" in severities


def test_t1_f11_06_shared_build_lease_acquire_verify_and_release(
    tmp_path: Path,
) -> None:
    """E2E-T1-F11-06: SharedBuildLease acquires exclusively, records owner/PID, and releases cleanly."""
    lease_cls = _load_lease_cls()
    lease_dir = tmp_path / "leases"
    lease_file = lease_dir / "shared_build.lease.json"

    lease_a = call_with_accepted_kwargs(
        lease_cls,
        lease_dir=lease_dir,
        lock_path=lease_file,
        lease_path=lease_file,
        owner="build-task-1",
    )
    acquired = call_with_accepted_kwargs(
        lease_a.acquire, owner="build-task-1", pid=os.getpid(), timeout_s=5.0
    )
    assert acquired is not False
    assert any(lease_dir.iterdir()), "Lease acquisition must create lock file on disk"

    if hasattr(lease_a, "current_holder"):
        holder = lease_a.current_holder()
        assert holder is not None
        assert extract_field(holder, "pid") == os.getpid()

    lease_a.release()

    lease_b = call_with_accepted_kwargs(
        lease_cls,
        lease_dir=lease_dir,
        lock_path=lease_file,
        lease_path=lease_file,
        owner="test-task-2",
    )
    assert (
        call_with_accepted_kwargs(
            lease_b.acquire, owner="test-task-2", pid=os.getpid(), timeout_s=5.0
        )
        is not False
    )
    lease_b.release()
