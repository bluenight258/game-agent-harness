"""Tier 2 Boundary Value Analysis E2E tests for F-14: AAIF AGENTS.md & SKILL.md Bounds."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.e2e._e2e_helpers import (
    build_temp_aaif_workspace,
    call_with_accepted_kwargs,
    extract_field,
    resolve_first_symbol,
)

pytestmark = [pytest.mark.tier2, pytest.mark.f14]


def _validate_ws(ws: Path) -> Any:
    validator_obj = resolve_first_symbol(
        "ue_harness.skill_validator.validator",
        ("AAIFValidator", "SkillValidator", "validate_workspace"),
    )
    if callable(validator_obj) and not isinstance(validator_obj, type):
        return call_with_accepted_kwargs(validator_obj, root=ws, repo_root=ws, workspace_root=ws)
    inst = call_with_accepted_kwargs(validator_obj, root=ws, repo_root=ws, workspace_root=ws)
    for m in ("validate_all", "validate_workspace", "validate"):
        fn = getattr(inst, m, None)
        if callable(fn):
            return call_with_accepted_kwargs(fn, root=ws, repo_root=ws, workspace_root=ws)
    pytest.fail("[CONTRACT_MISSING] Validator exposes no validate method")


@pytest.mark.parametrize(
    "line_count,should_pass",
    [(59, False), (60, True), (140, True), (141, False)],
)
def test_t2_f14_01_agents_md_line_count_bounds_59_60_140_141(
    tmp_path: Path, line_count: int, should_pass: bool
) -> None:
    """E2E-T2-F14-01: AGENTS.md line count enforces [60, 140] inclusive bounds."""
    ws = build_temp_aaif_workspace(tmp_path / f"ws_{line_count}", agents_line_count=line_count)
    res = _validate_ws(ws)
    assert extract_field(res, "passed", "valid", "success") is should_pass


@pytest.mark.parametrize("body_lines,should_pass", [(500, True), (501, False)])
def test_t2_f14_02_skill_md_body_line_count_bounds_500_vs_501(
    tmp_path: Path, body_lines: int, should_pass: bool
) -> None:
    """E2E-T2-F14-02: SKILL.md body <= 500 lines passes; 501 lines fails."""
    ws = build_temp_aaif_workspace(tmp_path / f"ws_skill_{body_lines}", skill_body_lines=body_lines)
    res = _validate_ws(ws)
    assert extract_field(res, "passed", "valid", "success") is should_pass


@pytest.mark.parametrize(
    "case_id,dir_name,fm_name,desc,should_pass",
    [
        ("empty_name", "ue5-level-and-blueprint-authoring", "", "Valid desc.", False),
        ("len_64_pass", "a" * 64, "a" * 64, "Valid desc.", True),
        ("len_65_fail", "a" * 65, "a" * 65, "Valid desc.", False),
        ("uppercase_fail", "Upper_Case", "Upper_Case", "Valid desc.", False),
        ("leading_hyphen", "-lead", "-lead", "Valid desc.", False),
        ("trailing_hyphen", "trail-", "trail-", "Valid desc.", False),
        ("double_hyphen", "a--b", "a--b", "Valid desc.", False),
        ("dir_mismatch", "ue5-level-and-blueprint-authoring", "different-valid-name", "Valid desc.", False),
        ("desc_1024_pass", "ue5-level-and-blueprint-authoring", "ue5-level-and-blueprint-authoring", "d" * 1024, True),
        ("desc_1025_fail", "ue5-level-and-blueprint-authoring", "ue5-level-and-blueprint-authoring", "d" * 1025, False),
    ],
    ids=[
        "empty_name",
        "len_64_pass",
        "len_65_fail",
        "uppercase_fail",
        "leading_hyphen",
        "trailing_hyphen",
        "double_hyphen",
        "dir_mismatch",
        "desc_1024_pass",
        "desc_1025_fail",
    ],
)
def test_t2_f14_03_frontmatter_name_and_description_edge_cases(
    tmp_path: Path, case_id: str, dir_name: str, fm_name: str, desc: str, should_pass: bool
) -> None:
    """E2E-T2-F14-03: Enforces SKILL.md name regex, 1..64 len, dir match, and 1..1024 description."""
    ws = build_temp_aaif_workspace(tmp_path / f"ws_{case_id}")
    target_skill = "ue5-level-and-blueprint-authoring"

    if dir_name != target_skill:
        for base_parent in (ws / ".agents" / "skills", ws / ".claude" / "skills"):
            (base_parent / target_skill).rename(base_parent / dir_name)
        for md_name in ("AGENTS.md", "CLAUDE.md"):
            txt = (ws / md_name).read_text(encoding="utf-8").replace(target_skill, dir_name)
            (ws / md_name).write_text(txt, encoding="utf-8")

    skill_content = (
        f"---\nname: {fm_name!r}\ndescription: {desc!r}\n---\n\n"
        f"# {dir_name}\n\n"
        "- Reference: [Guide](references/guide.md)\n"
        "- Script: [Safe Batch](scripts/safe_batch_template.py)\n"
    )
    for base_parent in (ws / ".agents" / "skills", ws / ".claude" / "skills"):
        (base_parent / dir_name / "SKILL.md").write_text(skill_content, encoding="utf-8")

    res = _validate_ws(ws)
    assert extract_field(res, "passed", "valid", "success") is should_pass


@pytest.mark.parametrize(
    "link_target,create_file,should_pass",
    [
        ("references/a.md", True, True),
        ("references/sub/b.md", True, False),
        ("../outside.md", True, False),
        ("references/missing.md", False, False),
    ],
)
def test_t2_f14_04_relative_link_depth_and_dead_or_escape_links(
    tmp_path: Path, link_target: str, create_file: bool, should_pass: bool
) -> None:
    """E2E-T2-F14-04: Relative links >1 level deep, escaping .., or missing targets fail."""
    ws = build_temp_aaif_workspace(tmp_path / "ws_link")
    skill = "ue5-level-and-blueprint-authoring"

    for base_parent in (ws / ".agents" / "skills", ws / ".claude" / "skills"):
        sdir = base_parent / skill
        if create_file:
            target = (sdir / link_target).resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("# Target\n", encoding="utf-8")
        (sdir / "SKILL.md").write_text(
            f"---\nname: {skill}\ndescription: Valid description.\n---\n\n"
            f"- Link: [Target]({link_target})\n",
            encoding="utf-8",
        )

    res = _validate_ws(ws)
    assert extract_field(res, "passed", "valid", "success") is should_pass


@pytest.mark.parametrize(
    "pos_n,neg_n,qual_n,malformed,should_pass",
    [
        (2, 2, 5, False, False),
        (3, 1, 5, False, False),
        (3, 2, 4, False, False),
        (3, 2, 5, True, False),
        (3, 2, 5, False, True),
    ],
)
def test_t2_f14_05_evals_json_count_bounds_and_malformed_json(
    tmp_path: Path, pos_n: int, neg_n: int, qual_n: int, malformed: bool, should_pass: bool
) -> None:
    """E2E-T2-F14-05: evals.json enforces >=3 positive, >=2 negative, >=5 quality, and valid JSON."""
    ws = build_temp_aaif_workspace(tmp_path / f"ws_evals_{pos_n}_{neg_n}_{qual_n}_{malformed}")
    skill = "ue5-level-and-blueprint-authoring"

    if malformed:
        raw_evals = '{"trigger_boundary_tests": ['
    else:
        triggers = [
            {"id": f"pos-{i}", "prompt": f"p{i}", "should_trigger": True} for i in range(pos_n)
        ] + [
            {"id": f"neg-{i}", "prompt": f"n{i}", "should_trigger": False} for i in range(neg_n)
        ]
        qual = [
            {"id": f"qual-{i}", "prompt": f"q{i}", "assertions": ["ok"]} for i in range(qual_n)
        ]
        raw_evals = json.dumps(
            {"skill": skill, "trigger_boundary_tests": triggers, "output_quality_evals": qual}
        )

    for base_parent in (ws / ".agents" / "skills", ws / ".claude" / "skills"):
        (base_parent / skill / "evals" / "evals.json").write_text(raw_evals, encoding="utf-8")

    res = _validate_ws(ws)
    assert extract_field(res, "passed", "valid", "success") is should_pass


def test_t2_f14_06_claude_md_or_claude_skills_drift_and_absence(tmp_path: Path) -> None:
    """E2E-T2-F14-06: Missing or diverged CLAUDE.md and missing .claude/skills fail validation."""
    import shutil

    ws1 = build_temp_aaif_workspace(tmp_path / "ws_diverge")
    (ws1 / "CLAUDE.md").write_text("# Diverged content\n", encoding="utf-8")
    assert extract_field(_validate_ws(ws1), "passed", "valid", "success") is False

    ws2 = build_temp_aaif_workspace(tmp_path / "ws_missing_claude_md")
    (ws2 / "CLAUDE.md").unlink()
    assert extract_field(_validate_ws(ws2), "passed", "valid", "success") is False

    ws3 = build_temp_aaif_workspace(tmp_path / "ws_missing_claude_skills")
    shutil.rmtree(ws3 / ".claude" / "skills")
    assert extract_field(_validate_ws(ws3), "passed", "valid", "success") is False
