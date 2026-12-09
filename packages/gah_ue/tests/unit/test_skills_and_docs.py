"""M4 (`F-14`) 单元测试：AAIF AGENTS.md、CLAUDE.md、Skills、Docs 与纯 Python 校验器。"""

from __future__ import annotations

import ast
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

import pytest

from ue_harness.skill_validator import (
    AAIFValidator,
    SkillValidator,
    ValidationReport,
    validate_workspace,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
REQUIRED_SKILLS = (
    "ue5-level-and-blueprint-authoring",
    "ue5-cpp-build-and-verify",
    "ue5-asset-audit-and-p4",
)
REQUIRED_DOCS = (
    "docs/architecture/module-boundaries.md",
    "docs/conventions/asset-naming.md",
    "docs/workflows/pie-testing-guide.md",
    "docs/pitfalls/ue5-known-gotchas.md",
)


def _load_module_from_path(name: str, file_path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, file_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_synthetic_aaif_workspace(
    root: Path,
    *,
    agents_line_count: int = 80,
    skill_body_lines: int = 40,
) -> Path:
    for rel_dir in (
        "docs/architecture",
        "docs/conventions",
        "docs/workflows",
        "docs/pitfalls",
    ):
        (root / rel_dir).mkdir(parents=True, exist_ok=True)
    for doc_rel in REQUIRED_DOCS:
        (root / doc_rel).write_text(f"# {doc_rel}\n\nDoc body.\n", encoding="utf-8")

    base_lines = [
        "# AGENTS.md",
        "- Z-up / X-forward / Y-right",
        "- Loopback: 127.0.0.1",
        "- NEVER use deprecated APIs",
        "- ASK before >10 asset deletes",
        "- ALWAYS read back after write",
        "- ue5-level-and-blueprint-authoring",
        "- ue5-cpp-build-and-verify",
        "- ue5-asset-audit-and-p4",
        "- [Module Boundaries](docs/architecture/module-boundaries.md)",
    ]
    if agents_line_count <= len(base_lines):
        lines = base_lines[:agents_line_count]
    else:
        lines = base_lines + [f"- Rule {i}" for i in range(len(base_lines) + 1, agents_line_count + 1)]
    agents_text = "\n".join(lines) + "\n"
    (root / "AGENTS.md").write_text(agents_text, encoding="utf-8")
    (root / "CLAUDE.md").write_text(agents_text, encoding="utf-8")

    for skill in REQUIRED_SKILLS:
        for base in (root / ".agents" / "skills" / skill, root / ".claude" / "skills" / skill):
            (base / "references").mkdir(parents=True, exist_ok=True)
            (base / "scripts").mkdir(parents=True, exist_ok=True)
            (base / "evals").mkdir(parents=True, exist_ok=True)
            (base / "references" / "guide.md").write_text("# Guide\n", encoding="utf-8")
            (base / "scripts" / "helper.py").write_text("def ok():\n    return True\n", encoding="utf-8")
            evals_payload = {
                "skill": skill,
                "trigger_boundary_tests": [
                    {"id": "p1", "prompt": "p1", "should_trigger": True},
                    {"id": "p2", "prompt": "p2", "should_trigger": True},
                    {"id": "p3", "prompt": "p3", "should_trigger": True},
                    {"id": "n1", "prompt": "n1", "should_trigger": False},
                    {"id": "n2", "prompt": "n2", "should_trigger": False},
                ],
                "output_quality_evals": [
                    {"id": f"q{i}", "prompt": f"q{i}", "assertions": ["ok"]}
                    for i in range(1, 6)
                ],
            }
            (base / "evals" / "evals.json").write_text(json.dumps(evals_payload), encoding="utf-8")
            body = [f"# {skill}", "- [Guide](references/guide.md)"]
            while len(body) < skill_body_lines:
                body.append(f"Line {len(body) + 1}")
            (base / "SKILL.md").write_text(
                f"---\nname: {skill}\ndescription: Valid description for {skill}.\n---\n\n"
                + "\n".join(body[:skill_body_lines])
                + "\n",
                encoding="utf-8",
            )
    return root


def test_repo_aaif_validation_passes_with_expected_report() -> None:
    report = validate_workspace(REPO_ROOT)
    assert isinstance(report, ValidationReport)
    assert report.passed is True
    assert report.valid is True
    assert report.success is True
    assert report.ok is True
    assert report.errors == []

    as_dict = report.to_dict()
    assert as_dict["passed"] is True
    checked_joined = " ".join(as_dict["checked_files"])
    for expected in ("AGENTS.md", "CLAUDE.md", *REQUIRED_SKILLS, *REQUIRED_DOCS):
        assert expected in checked_joined

    assert SkillValidator is AAIFValidator
    assert AAIFValidator(REPO_ROOT).validate_all().passed is True


def test_validator_cli_json_and_text_outputs(tmp_path: Path) -> None:
    env = {
        **os.environ,
        "PYTHONPATH": str(REPO_ROOT / "src")
        + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else ""),
    }
    ok_proc = subprocess.run(
        [sys.executable, "-m", "ue_harness.skill_validator", "--root", str(REPO_ROOT), "--format", "json"],
        cwd=REPO_ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30.0,
    )
    assert ok_proc.returncode == 0, ok_proc.stderr
    payload = json.loads(ok_proc.stdout)
    assert payload["passed"] is True
    assert payload["errors"] == []

    bad_ws = _make_synthetic_aaif_workspace(tmp_path / "bad_ws")
    (bad_ws / "CLAUDE.md").unlink()
    fail_proc = subprocess.run(
        [sys.executable, "-m", "ue_harness.skill_validator", "--root", str(bad_ws), "--format", "text"],
        cwd=REPO_ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30.0,
    )
    assert fail_proc.returncode == 1
    assert "FAILED" in fail_proc.stdout
    assert "CLAUDE.md" in fail_proc.stdout


def test_real_docs_and_agents_claude_parity() -> None:
    agents_text = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    claude_text = (REPO_ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    assert agents_text == claude_text
    assert 60 <= len(agents_text.splitlines()) <= 140
    for token in ("Z-up", "X-forward", "Y-right", "127.0.0.1", "NEVER", "ASK", "ALWAYS"):
        assert token in agents_text

    for rel_doc in REQUIRED_DOCS:
        text = (REPO_ROOT / rel_doc).read_text(encoding="utf-8")
        assert text.strip()
        for forbidden in ("TODO", "TBD", "FIXME"):
            assert forbidden not in text, f"{rel_doc} contains placeholder {forbidden}"


def test_skill_scripts_ast_and_pure_helpers(tmp_path: Path) -> None:
    batch_path = (
        REPO_ROOT
        / ".agents"
        / "skills"
        / "ue5-level-and-blueprint-authoring"
        / "scripts"
        / "safe_batch_template.py"
    )
    batch_src = batch_path.read_text(encoding="utf-8")
    ast.parse(batch_src, filename=str(batch_path))
    assert "ScopedEditorTransaction" in batch_src
    assert "EditorActorSubsystem" in batch_src
    assert "LevelEditorSubsystem" in batch_src
    assert "register_slate_pre_tick_callback" in batch_src
    assert "EditorLevelLibrary" not in batch_src

    cpp_mod = _load_module_from_path(
        "run_cpp_gates",
        REPO_ROOT / ".agents" / "skills" / "ue5-cpp-build-and-verify" / "scripts" / "run_cpp_gates.py",
    )
    assert cpp_mod.classify_cpp_build_track(["Source/MyActor.cpp"], "+    x = 1;")["track"] == "LIVE_CODING"
    track_b = cpp_mod.classify_cpp_build_track(
        ["Source/MyActor.h"],
        "+UPROPERTY()",
        added_or_deleted_files=["Source/NewActor.h"],
    )
    assert track_b["track"] == "COLD_UBT_REBUILD"
    assert track_b["requires_projectfiles"] is True

    report_dir = tmp_path / "report"
    report_dir.mkdir()
    (report_dir / "index.json").write_text(
        json.dumps(
            {
                "failed": 0,
                "notRun": 0,
                "inProcess": 0,
                "tests": [{"fullTestPath": "Project.Harness.Smoke", "state": "Success"}],
            }
        ),
        encoding="utf-8",
    )
    assert cpp_mod.assert_automation_index_json(report_dir, "Project.Harness")["passed"] is True

    audit_mod = _load_module_from_path(
        "audit_assets_and_locks",
        REPO_ROOT / ".agents" / "skills" / "ue5-asset-audit-and-p4" / "scripts" / "audit_assets_and_locks.py",
    )
    assert audit_mod.is_ofpa_package_path("/Game/__ExternalActors__/Maps/L_Main/A/B.uasset") is True
    assert audit_mod.is_ofpa_package_path("/Game/Meshes/SM_Cube.uasset") is False
    assert audit_mod.requires_destructive_ask([f"/Game/A_{i}.uasset" for i in range(10)])["ask_required"] is False
    assert audit_mod.requires_destructive_ask([f"/Game/A_{i}.uasset" for i in range(11)])["ask_required"] is True
    assert audit_mod.check_naming_prefix("SM_Crate", "StaticMesh") is True
    assert audit_mod.check_naming_prefix("Crate", "StaticMesh") is False


@pytest.mark.parametrize("line_count,expected", [(59, False), (60, True), (140, True), (141, False)])
def test_agents_line_count_boundaries(tmp_path: Path, line_count: int, expected: bool) -> None:
    ws = _make_synthetic_aaif_workspace(tmp_path / f"ws_{line_count}", agents_line_count=line_count)
    assert validate_workspace(ws).passed is expected


@pytest.mark.parametrize("body_lines,expected", [(500, True), (501, False)])
def test_skill_body_line_count_boundaries(tmp_path: Path, body_lines: int, expected: bool) -> None:
    ws = _make_synthetic_aaif_workspace(tmp_path / f"ws_body_{body_lines}", skill_body_lines=body_lines)
    assert validate_workspace(ws).passed is expected


@pytest.mark.parametrize(
    "dir_name,fm_name,desc,expected",
    [
        ("ue5-level-and-blueprint-authoring", "", "Valid.", False),
        ("a" * 64, "a" * 64, "Valid.", True),
        ("a" * 65, "a" * 65, "Valid.", False),
        ("Bad_Name", "Bad_Name", "Valid.", False),
        ("-lead", "-lead", "Valid.", False),
        ("trail-", "trail-", "Valid.", False),
        ("a--b", "a--b", "Valid.", False),
        ("ue5-level-and-blueprint-authoring", "other-valid-name", "Valid.", False),
        ("ue5-level-and-blueprint-authoring", "ue5-level-and-blueprint-authoring", "d" * 1024, True),
        ("ue5-level-and-blueprint-authoring", "ue5-level-and-blueprint-authoring", "d" * 1025, False),
    ],
)
def test_skill_frontmatter_boundaries(
    tmp_path: Path, dir_name: str, fm_name: str, desc: str, expected: bool
) -> None:
    ws = _make_synthetic_aaif_workspace(tmp_path / "ws_fm")
    orig = "ue5-level-and-blueprint-authoring"
    if dir_name != orig:
        for base in (ws / ".agents" / "skills", ws / ".claude" / "skills"):
            (base / orig).rename(base / dir_name)
        for root_md in ("AGENTS.md", "CLAUDE.md"):
            (ws / root_md).write_text(
                (ws / root_md).read_text(encoding="utf-8").replace(orig, dir_name),
                encoding="utf-8",
            )
    content = f"---\nname: {fm_name!r}\ndescription: {desc!r}\n---\n\n# {dir_name}\n"
    for base in (ws / ".agents" / "skills", ws / ".claude" / "skills"):
        (base / dir_name / "SKILL.md").write_text(content, encoding="utf-8")
    assert validate_workspace(ws).passed is expected


@pytest.mark.parametrize(
    "link_target,create_file,expected",
    [
        ("references/a.md", True, True),
        ("references/sub/b.md", True, False),
        ("../outside.md", True, False),
        ("references/missing.md", False, False),
    ],
)
def test_skill_relative_link_depth_and_escape(
    tmp_path: Path, link_target: str, create_file: bool, expected: bool
) -> None:
    ws = _make_synthetic_aaif_workspace(tmp_path / "ws_links")
    skill = "ue5-level-and-blueprint-authoring"
    for base in (ws / ".agents" / "skills", ws / ".claude" / "skills"):
        sdir = base / skill
        if create_file:
            target = (sdir / link_target).resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("# Target\n", encoding="utf-8")
        (sdir / "SKILL.md").write_text(
            f"---\nname: {skill}\ndescription: Valid.\n---\n\n- [Target]({link_target})\n",
            encoding="utf-8",
        )
    assert validate_workspace(ws).passed is expected


@pytest.mark.parametrize(
    "pos_n,neg_n,qual_n,malformed,expected",
    [
        (2, 2, 5, False, False),
        (3, 1, 5, False, False),
        (3, 2, 4, False, False),
        (3, 2, 5, True, False),
        (3, 2, 5, False, True),
    ],
)
def test_evals_json_counts_and_syntax(
    tmp_path: Path, pos_n: int, neg_n: int, qual_n: int, malformed: bool, expected: bool
) -> None:
    ws = _make_synthetic_aaif_workspace(tmp_path / "ws_evals")
    skill = "ue5-level-and-blueprint-authoring"
    if malformed:
        raw = "{bad json"
    else:
        raw = json.dumps(
            {
                "skill": skill,
                "trigger_boundary_tests": (
                    [{"id": f"p{i}", "prompt": "p", "should_trigger": True} for i in range(pos_n)]
                    + [{"id": f"n{i}", "prompt": "n", "should_trigger": False} for i in range(neg_n)]
                ),
                "output_quality_evals": [
                    {"id": f"q{i}", "prompt": "q", "assertions": ["ok"]} for i in range(qual_n)
                ],
            }
        )
    for base in (ws / ".agents" / "skills", ws / ".claude" / "skills"):
        (base / skill / "evals" / "evals.json").write_text(raw, encoding="utf-8")
    assert validate_workspace(ws).passed is expected


def test_mirror_drift_missing_docs_and_banned_script_api(tmp_path: Path) -> None:
    ws_claude_drift = _make_synthetic_aaif_workspace(tmp_path / "ws_claude_drift")
    (ws_claude_drift / "CLAUDE.md").write_text("# drifted\n", encoding="utf-8")
    assert validate_workspace(ws_claude_drift).passed is False

    ws_skills_missing = _make_synthetic_aaif_workspace(tmp_path / "ws_skills_missing")
    shutil.rmtree(ws_skills_missing / ".claude" / "skills")
    assert validate_workspace(ws_skills_missing).passed is False

    ws_skill_drift = _make_synthetic_aaif_workspace(tmp_path / "ws_skill_drift")
    (ws_skill_drift / ".claude" / "skills" / "ue5-cpp-build-and-verify" / "SKILL.md").write_text(
        "---\nname: ue5-cpp-build-and-verify\ndescription: drifted\n---\n\n# Drifted\n",
        encoding="utf-8",
    )
    assert validate_workspace(ws_skill_drift).passed is False

    ws_doc_missing = _make_synthetic_aaif_workspace(tmp_path / "ws_doc_missing")
    (ws_doc_missing / "docs" / "pitfalls" / "ue5-known-gotchas.md").unlink()
    assert validate_workspace(ws_doc_missing).passed is False

    ws_banned_api = _make_synthetic_aaif_workspace(tmp_path / "ws_banned_api")
    for base in (ws_banned_api / ".agents" / "skills", ws_banned_api / ".claude" / "skills"):
        (base / "ue5-level-and-blueprint-authoring" / "scripts" / "helper.py").write_text(
            "import unreal\nunreal.EditorLevelLibrary.spawn_actor_from_class()\n",
            encoding="utf-8",
        )
    res = validate_workspace(ws_banned_api)
    assert res.passed is False
    assert any("EditorLevelLibrary" in err for err in res.errors)


def test_validate_workspace_keywords_from_external_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ext_dir = tmp_path / "external_cwd"
    ext_dir.mkdir()
    monkeypatch.chdir(ext_dir)

    res_repo = validate_workspace(repo_root=REPO_ROOT)
    assert res_repo.passed is True, res_repo.errors

    res_ws = validate_workspace(workspace_root=REPO_ROOT)
    assert res_ws.passed is True, res_ws.errors


@pytest.mark.parametrize(
    "body_snippet,expected",
    [
        ("- [Dead][ref1]\n\n[ref1]: references/missing.md\n", False),
        ("- [Dead][]\n\n[Dead]: references/missing.md\n", False),
        ("- [ref1]\n\n[ref1]: ../outside.md\n", False),
        ("[orphan]: references/sub/deep.md\n", False),
        ("- ![Diagram](references/missing.png)\n", False),
        ("- [Dead](references/missing.md 'single quote title')\n", False),
        ("- [Dead](<references/missing.md> \"double quote title\")\n", False),
        ("- [Ok](references/guide.md 'single quote title')\n", True),
        ("- [OkRef][ref1]\n\n[ref1]: references/guide.md \"title\"\n", True),
        ("```markdown\n- [Fake](references/missing.md)\n[fake]: references/missing.md\n```\n", True),
    ],
)
def test_markdown_link_variants_and_code_fence_exclusions(
    tmp_path: Path, body_snippet: str, expected: bool
) -> None:
    ws = _make_synthetic_aaif_workspace(tmp_path / "ws_md_links")
    skill = "ue5-level-and-blueprint-authoring"
    for base in (ws / ".agents" / "skills", ws / ".claude" / "skills"):
        (base / skill / "SKILL.md").write_text(
            f"---\nname: {skill}\ndescription: Valid.\n---\n\n{body_snippet}",
            encoding="utf-8",
        )
    assert validate_workspace(ws).passed is expected


def test_agents_skill_roster_boundary_rejects_prefix_substring(tmp_path: Path) -> None:
    ws = _make_synthetic_aaif_workspace(tmp_path / "ws_prefix_trap")
    for base in (ws / ".agents" / "skills", ws / ".claude" / "skills"):
        sdir = base / "ue5-cpp"
        (sdir / "references").mkdir(parents=True, exist_ok=True)
        (sdir / "scripts").mkdir(parents=True, exist_ok=True)
        (sdir / "evals").mkdir(parents=True, exist_ok=True)
        (sdir / "references" / "guide.md").write_text("# Guide\n", encoding="utf-8")
        (sdir / "scripts" / "helper.py").write_text("def ok():\n    return True\n", encoding="utf-8")
        (sdir / "evals" / "evals.json").write_text(
            json.dumps(
                {
                    "skill": "ue5-cpp",
                    "trigger_boundary_tests": [
                        {"id": f"p{i}", "prompt": f"p{i}", "should_trigger": True} for i in range(3)
                    ]
                    + [{"id": f"n{i}", "prompt": f"n{i}", "should_trigger": False} for i in range(2)],
                    "output_quality_evals": [
                        {"id": f"q{i}", "prompt": f"q{i}", "assertions": ["ok"]} for i in range(5)
                    ],
                }
            ),
            encoding="utf-8",
        )
        (sdir / "SKILL.md").write_text(
            "---\nname: ue5-cpp\ndescription: Short prefix skill.\n---\n\n# ue5-cpp\n",
            encoding="utf-8",
        )

    res = validate_workspace(ws)
    assert res.passed is False
    assert any("ue5-cpp" in err for err in res.errors)


def test_frontmatter_line_anchored_delimiters_and_quoted_dashes(tmp_path: Path) -> None:
    skill = "ue5-cpp-build-and-verify"

    ws_quoted = _make_synthetic_aaif_workspace(tmp_path / "ws_quoted_dashes")
    for base in (ws_quoted / ".agents" / "skills", ws_quoted / ".claude" / "skills"):
        (base / skill / "SKILL.md").write_text(
            f'---\nname: {skill}\ndescription: "hello --- world"\n---\n\n# {skill}\n',
            encoding="utf-8",
        )
    assert validate_workspace(ws_quoted).passed is True

    ws_unclosed = _make_synthetic_aaif_workspace(tmp_path / "ws_unclosed")
    for base in (ws_unclosed / ".agents" / "skills", ws_unclosed / ".claude" / "skills"):
        (base / skill / "SKILL.md").write_text(
            f"---\nname: {skill}\ndescription: Valid\n\nBody without closing --- inline\n",
            encoding="utf-8",
        )
    assert validate_workspace(ws_unclosed).passed is False

    ws_empty_fm = _make_synthetic_aaif_workspace(tmp_path / "ws_empty_fm")
    for base in (ws_empty_fm / ".agents" / "skills", ws_empty_fm / ".claude" / "skills"):
        (base / skill / "SKILL.md").write_text(
            "---\n---\n\n# Heading\n\n---\n\nBody\n",
            encoding="utf-8",
        )
    assert validate_workspace(ws_empty_fm).passed is False


@pytest.mark.parametrize(
    "bad_evals",
    [
        {
            "skill": "ue5-level-and-blueprint-authoring",
            "trigger_boundary_tests": [
                {"id": f"p{i}", "prompt": "p", "should_trigger": True} for i in range(3)
            ]
            + [{"id": f"n{i}", "prompt": "n", "should_trigger": False} for i in range(2)],
            "output_quality_evals": [1, 2, 3, 4, 5],
        },
        {
            "skill": "ue5-level-and-blueprint-authoring",
            "trigger_boundary_tests": [
                {"id": f"p{i}", "prompt": "", "should_trigger": True} for i in range(3)
            ]
            + [{"id": f"n{i}", "prompt": "n", "should_trigger": False} for i in range(2)],
            "output_quality_evals": [
                {"id": f"q{i}", "prompt": "q", "assertions": ["ok"]} for i in range(5)
            ],
        },
        {
            "skill": "ue5-level-and-blueprint-authoring",
            "trigger_boundary_tests": [
                {"id": f"p{i}", "prompt": "p", "should_trigger": True} for i in range(3)
            ]
            + [{"id": f"n{i}", "prompt": "n", "should_trigger": False} for i in range(2)],
            "output_quality_evals": [
                {"id": f"q{i}", "prompt": "q", "assertions": []} for i in range(5)
            ],
        },
    ],
)
def test_evals_json_rejects_invalid_element_schemas(
    tmp_path: Path, bad_evals: dict[str, Any]
) -> None:
    ws = _make_synthetic_aaif_workspace(tmp_path / "ws_bad_eval_schema")
    skill = "ue5-level-and-blueprint-authoring"
    raw = json.dumps(bad_evals)
    for base in (ws / ".agents" / "skills", ws / ".claude" / "skills"):
        (base / skill / "evals" / "evals.json").write_text(raw, encoding="utf-8")
    assert validate_workspace(ws).passed is False


def test_hardened_cpp_gates_and_asset_audit_helpers() -> None:
    cpp_mod = _load_module_from_path(
        "run_cpp_gates_hardened",
        REPO_ROOT / ".agents" / "skills" / "ue5-cpp-build-and-verify" / "scripts" / "run_cpp_gates.py",
    )
    assert cpp_mod.classify_cpp_build_track(["Source/A.H"], "")["track"] == "COLD_UBT_REBUILD"
    assert cpp_mod.classify_cpp_build_track(["Source/Game.BUILD.CS"], "")["track"] == "COLD_UBT_REBUILD"

    ctor_diff = (
        "AMyActor::AMyActor()\n"
        " {\n"
        "+    bReplicates = true;\n"
        "+    MaxHealth = 200.0f;\n"
        " }\n"
    )
    ctor_res = cpp_mod.classify_cpp_build_track(["Source/MyActor.cpp"], ctor_diff)
    assert ctor_res["track"] == "COLD_UBT_REBUILD"
    assert "constructor_default_changed" in ctor_res["reasons"]

    hunk_ctor_diff = (
        "@@ -10,4 +10,5 @@ AMyActor::AMyActor()\n"
        "+    PrimaryActorTick.bCanEverTick = true;\n"
    )
    assert cpp_mod.classify_cpp_build_track(["Source/MyActor.cpp"], hunk_ctor_diff)["track"] == "COLD_UBT_REBUILD"

    method_diff = (
        "@@ -40,4 +40,5 @@ void AMyActor::Tick(float DeltaTime)\n"
        " void AMyActor::Tick(float DeltaTime)\n"
        " {\n"
        "+    CurrentSpeed = 120.0f;\n"
        " }\n"
    )
    assert cpp_mod.classify_cpp_build_track(["Source/MyActor.cpp"], method_diff)["track"] == "LIVE_CODING"

    ctor_comma_init_diff = (
        "@@ -10,5 +10,5 @@\n"
        " AMyActor::AMyActor()\n"
        "     : Super()\n"
        "-    , Health(100.0f)\n"
        "+    , Health(200.0f)\n"
        " {\n"
        " }\n"
    )
    comma_res = cpp_mod.classify_cpp_build_track(["Source/MyActor.cpp"], ctor_comma_init_diff)
    assert comma_res["track"] == "COLD_UBT_REBUILD"
    assert "constructor_default_changed" in comma_res["reasons"]

    ctor_param_comma_diff = (
        " AMyActor::AMyActor(const FObjectInitializer& ObjectInitializer)\n"
        "     : Super(ObjectInitializer)\n"
        "-    , Armor(50.0f)\n"
        "+    , Armor(100.0f)\n"
        " {\n"
        " }\n"
    )
    assert cpp_mod.classify_cpp_build_track(["Source/MyActor.cpp"], ctor_param_comma_diff)["track"] == "COLD_UBT_REBUILD"

    ctor_brace_colon_diff = (
        " AMyActor::AMyActor()\n"
        "+    : Health{200.0f}\n"
        " {\n"
        " }\n"
    )
    assert cpp_mod.classify_cpp_build_track(["Source/MyActor.cpp"], ctor_brace_colon_diff)["track"] == "COLD_UBT_REBUILD"

    ctor_brace_comma_diff = (
        " AMyActor::AMyActor()\n"
        "     : Super()\n"
        "+    , Health{200.0f}\n"
        " {\n"
        " }\n"
    )
    assert cpp_mod.classify_cpp_build_track(["Source/MyActor.cpp"], ctor_brace_comma_diff)["track"] == "COLD_UBT_REBUILD"

    ctor_multiline_arg_diff = (
        "@@ -11,5 +11,5 @@ AMyActor::AMyActor()\n"
        "     , MyVector(\n"
        "-        1.0f, 2.0f, 3.0f)\n"
        "+        4.0f, 5.0f, 6.0f)\n"
        " {\n"
        " }\n"
    )
    assert cpp_mod.classify_cpp_build_track(["Source/MyActor.cpp"], ctor_multiline_arg_diff)["track"] == "COLD_UBT_REBUILD"

    unchanged_ctor_then_tick_diff = (
        " AMyActor::AMyActor()\n"
        "     : Super()\n"
        "     , Health(100.0f)\n"
        " {\n"
        " }\n"
        " void AMyActor::Tick(float DeltaTime)\n"
        " {\n"
        "+    int32 LocalVal = 1;\n"
        "+    Foo(LocalVal);\n"
        "+    Bar(\n"
        "+        1\n"
        "+        , Baz(2)\n"
        "+    );\n"
        "+    FVector Offset{1.0f, 2.0f, 3.0f};\n"
        " }\n"
    )
    assert cpp_mod.classify_cpp_build_track(["Source/MyActor.cpp"], unchanged_ctor_then_tick_diff)["track"] == "LIVE_CODING"

    run_cpp_src = (
        REPO_ROOT / ".agents" / "skills" / "ue5-cpp-build-and-verify" / "scripts" / "run_cpp_gates.py"
    ).read_text(encoding="utf-8")
    assert "EditorLevelLibrary" not in run_cpp_src

    audit_mod = _load_module_from_path(
        "audit_assets_and_locks_hardened",
        REPO_ROOT / ".agents" / "skills" / "ue5-asset-audit-and-p4" / "scripts" / "audit_assets_and_locks.py",
    )
    assert audit_mod.check_naming_prefix("E_DoorState", "Enum") is True
    assert audit_mod.check_naming_prefix("DoorState", "Enum") is False
    assert audit_mod.check_naming_prefix("F_WeaponRow", "Struct") is True
    assert audit_mod.check_naming_prefix("WeaponRow", "Struct") is False
    assert audit_mod.check_naming_prefix("DA_Config", "DataAsset") is True
    assert audit_mod.check_naming_prefix("WBP_Hud", "WidgetBlueprint") is True


def test_agents_md_commands_and_skills_mirror_parity() -> None:
    agents_text = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert r"DotNET\UnrealBuildTool\UnrealBuildTool.exe" in agents_text
    assert "powershell -ExecutionPolicy Bypass -File Scripts/harness/build_with_lease.ps1" in agents_text
    assert "--test-prefix" in agents_text
    assert "Scripts/harness/capture_offscreen.py" in agents_text
    assert "pwsh " not in agents_text
    assert "capture_script.py" not in agents_text
    assert r"Binaries\Win64\UnrealBuildTool.exe" not in agents_text

    skill_cpp = (
        REPO_ROOT / ".agents" / "skills" / "ue5-cpp-build-and-verify" / "SKILL.md"
    ).read_text(encoding="utf-8")
    assert "pwsh " not in skill_cpp
    assert "powershell -ExecutionPolicy Bypass -File Scripts/harness/build_with_lease.ps1" in skill_cpp

    agents_skills = REPO_ROOT / ".agents" / "skills"
    claude_skills = REPO_ROOT / ".claude" / "skills"
    for src in agents_skills.rglob("*"):
        if src.is_file() and "__pycache__" not in src.parts and src.suffix != ".pyc":
            rel = src.relative_to(agents_skills)
            dst = claude_skills / rel
            assert dst.is_file(), f"Missing mirror file {dst}"
            assert src.read_bytes() == dst.read_bytes(), f"Mirror divergence at {rel}"
