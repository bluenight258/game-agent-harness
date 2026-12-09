"""Tier 1 E2E tests for F-14: AAIF AGENTS.md, 3 SKILL.md Bundles, Docs & Validator."""

from __future__ import annotations

import ast
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.e2e._e2e_helpers import (
    call_with_accepted_kwargs,
    extract_field,
    resolve_first_symbol,
)

pytestmark = [pytest.mark.tier1, pytest.mark.f14]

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


def _load_validator() -> Any:
    return resolve_first_symbol(
        "ue_harness.skill_validator.validator",
        ("AAIFValidator", "SkillValidator", "validate_workspace"),
    )


def _run_validator(validator_obj: Any, root: Path) -> Any:
    if callable(validator_obj) and not isinstance(validator_obj, type):
        return call_with_accepted_kwargs(validator_obj, root=root, repo_root=root, workspace_root=root)
    inst = call_with_accepted_kwargs(validator_obj, root=root, repo_root=root, workspace_root=root)
    for m in ("validate_all", "validate_workspace", "validate"):
        fn = getattr(inst, m, None)
        if callable(fn):
            return call_with_accepted_kwargs(fn, root=root, repo_root=root, workspace_root=root)
    pytest.fail("[CONTRACT_MISSING] Validator exposes no validate_all/validate_workspace/validate method")


def test_t1_f14_01_full_aaif_repository_validation(repo_root: Path) -> None:
    """E2E-T1-F14-01: skill_validator passes with 0 errors on the real repository."""
    validator_obj = _load_validator()
    result = _run_validator(validator_obj, repo_root)
    assert extract_field(result, "passed", "valid", "success") is True
    errors = extract_field(result, "errors", default=[])
    assert errors == [], f"Unexpected AAIF validation errors in repo: {errors}"


def test_t1_f14_02_agents_md_structure_and_claude_mirror_parity(repo_root: Path) -> None:
    """E2E-T1-F14-02: AGENTS.md (~100 lines) contains required sections and matches CLAUDE.md/.claude/skills."""
    _load_validator()  # Enforce module existence before asset checks
    agents_path = repo_root / "AGENTS.md"
    claude_path = repo_root / "CLAUDE.md"
    assert agents_path.is_file(), "Root AGENTS.md missing"
    assert claude_path.is_file(), "Root CLAUDE.md missing"

    agents_text = agents_path.read_text(encoding="utf-8")
    claude_text = claude_path.read_text(encoding="utf-8")
    assert agents_text == claude_text, "CLAUDE.md must mirror/link to AGENTS.md identically"

    line_count = len(agents_text.splitlines())
    assert 60 <= line_count <= 140, f"AGENTS.md line count {line_count} outside [60, 140]"

    for token in ("Z-up", "X-forward", "Y-right", "127.0.0.1", "NEVER", "ASK", "ALWAYS"):
        assert token in agents_text, f"AGENTS.md missing required token '{token}'"
    for skill in REQUIRED_SKILLS:
        assert skill in agents_text, f"AGENTS.md Available Skills missing '{skill}'"

    claude_skills_dir = repo_root / ".claude" / "skills"
    assert claude_skills_dir.exists(), ".claude/skills link/mirror missing"
    for skill in REQUIRED_SKILLS:
        assert (claude_skills_dir / skill / "SKILL.md").is_file()


def test_t1_f14_03_three_skill_bundles_and_evals_json_valid(repo_root: Path) -> None:
    """E2E-T1-F14-03: All 3 SKILL.md bundles pass frontmatter, line cap <=500, and evals.json counts."""
    _load_validator()
    for skill in REQUIRED_SKILLS:
        skill_dir = repo_root / ".agents" / "skills" / skill
        skill_md = skill_dir / "SKILL.md"
        assert skill_md.is_file(), f"Missing {skill_md}"

        raw = skill_md.read_text(encoding="utf-8")
        assert raw.startswith("---"), f"{skill_md} missing YAML frontmatter"
        parts = raw.split("---", 2)
        assert len(parts) == 3, f"{skill_md} malformed YAML frontmatter delimiters"

        meta = yaml.safe_load(parts[1])
        assert isinstance(meta, dict)
        assert meta.get("name") == skill
        desc = meta.get("description", "")
        assert isinstance(desc, str) and 1 <= len(desc) <= 1024

        body_lines = parts[2].strip().splitlines()
        assert len(body_lines) <= 500, f"{skill_md} body exceeds 500 lines ({len(body_lines)})"

        evals_path = skill_dir / "evals" / "evals.json"
        assert evals_path.is_file(), f"Missing {evals_path}"
        evals_data = json.loads(evals_path.read_text(encoding="utf-8"))
        triggers = evals_data.get("trigger_boundary_tests", [])
        pos = [t for t in triggers if t.get("should_trigger") is True]
        neg = [t for t in triggers if t.get("should_trigger") is False]
        qual = evals_data.get("output_quality_evals", [])
        assert len(pos) >= 3, f"{skill} evals.json needs >=3 positive triggers"
        assert len(neg) >= 2, f"{skill} evals.json needs >=2 negative triggers"
        assert len(qual) >= 5, f"{skill} evals.json needs >=5 output quality cases"


def test_t1_f14_04_progressive_docs_and_relative_link_resolution(repo_root: Path) -> None:
    """E2E-T1-F14-04: All 4 progressive docs exist, are non-empty, and all relative links resolve."""
    validator_obj = _load_validator()
    for rel in REQUIRED_DOCS:
        doc_path = repo_root / rel
        assert doc_path.is_file(), f"Required doc missing: {doc_path}"
        assert doc_path.read_text(encoding="utf-8").strip(), f"Empty doc: {doc_path}"

    res = _run_validator(validator_obj, repo_root)
    assert extract_field(res, "passed", "valid", "success") is True
    assert extract_field(res, "errors", default=[]) == []


def test_t1_f14_05_skill_helper_scripts_ast_and_api_compliance(repo_root: Path) -> None:
    """E2E-T1-F14-05: safe_batch_template.py parses cleanly, uses modern subsystems, bans EditorLevelLibrary."""
    _load_validator()
    script_path = (
        repo_root
        / ".agents"
        / "skills"
        / "ue5-level-and-blueprint-authoring"
        / "scripts"
        / "safe_batch_template.py"
    )
    assert script_path.is_file(), f"Missing skill script: {script_path}"
    source = script_path.read_text(encoding="utf-8")
    ast.parse(source, filename=str(script_path))
    assert "ScopedEditorTransaction" in source
    assert "EditorActorSubsystem" in source
    assert "EditorLevelLibrary" not in source


def test_t1_f14_06_validator_cli_structured_json_report(
    repo_root: Path, ue5_paths
) -> None:
    """E2E-T1-F14-06: python -m ue_harness.skill_validator --format json exits 0 with valid JSON."""
    _load_validator()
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
    assert proc.returncode == 0, f"Validator CLI failed: {proc.stderr}\n{proc.stdout}"
    report = json.loads(proc.stdout)
    assert report["passed"] is True
    assert isinstance(report["checked_files"], list) and len(report["checked_files"]) > 0
    assert report["errors"] == []
    assert isinstance(report.get("warnings", []), list)
