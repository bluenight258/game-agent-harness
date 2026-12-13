"""Tier 1 E2E tests for F-16: Paper Methodology, ADRs, Troubleshooting & Consistency."""

from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

from tests.e2e._e2e_helpers import extract_field
from tests.e2e._harness_loader import require_symbol

pytestmark = [pytest.mark.tier1, pytest.mark.f16]

PATH_PATTERN = re.compile(
    r"(?:src/ue_harness|evals|Scripts|ue5_project|\.agents/skills|docs)/[A-Za-z0-9_./\-]+"
)
FENCED_BLOCK_PATTERN = re.compile(r"```(?:bash|sh|powershell|pwsh|shell|cmd)?\n(.*?)```", re.DOTALL)


def _require_paper_files(repo_root: Path) -> list[Path]:
    paper_dir = repo_root / "docs" / "paper"
    if not paper_dir.is_dir():
        pytest.fail(f"[CONTRACT_MISSING] Paper documentation directory missing: {paper_dir}", pytrace=False)
    md_files = sorted(paper_dir.rglob("*.md"))
    if not md_files:
        pytest.fail(f"[CONTRACT_MISSING] No markdown documents found under {paper_dir}", pytrace=False)
    return md_files


def _load_paper_corpus(repo_root: Path) -> tuple[list[Path], str]:
    files = _require_paper_files(repo_root)
    return files, "\n\n".join(p.read_text(encoding="utf-8") for p in files)


def test_t1_f16_01_paper_document_suite_completeness(repo_root: Path) -> None:
    """E2E-T1-F16-01: docs/paper/ covers methodology, ADRs, troubleshooting, and empirical results."""
    files, corpus = _load_paper_corpus(repo_root)
    lower = corpus.lower()
    assert len(files) >= 3, f"Expected structured multi-document paper suite in docs/paper/, got {len(files)}"
    assert any(k in lower for k in ("methodology", "方法论", "制作流程"))
    assert any(k in lower for k in ("adr", "architecture decision", "架构决策", "备选"))
    assert any(k in lower for k in ("troubleshoot", "排障", "演进"))
    assert any(k in lower for k in ("ablation", "消融", "empirical", "实验结果"))


def test_t1_f16_02_paper_to_code_path_consistency(repo_root: Path) -> None:
    """E2E-T1-F16-02: 100% of repository paths cited in docs/paper/*.md exist on disk."""
    files, _ = _load_paper_corpus(repo_root)
    missing: list[str] = []
    cited_count = 0

    for md_file in files:
        text = md_file.read_text(encoding="utf-8")
        for match in PATH_PATTERN.findall(text):
            cleaned = match.rstrip(".,;:)`'\"")
            if "*" in cleaned or "<" in cleaned or ">" in cleaned:
                continue
            cited_count += 1
            if not (repo_root / cleaned).exists():
                missing.append(f"{md_file.name}: {cleaned}")

    assert cited_count >= 5, "Paper docs must explicitly cite concrete repository code/eval paths"
    assert missing == [], f"Unresolved repo paths cited in docs/paper/: {missing}"


def test_t1_f16_03_paper_to_empirical_results_numerical_consistency(repo_root: Path) -> None:
    """E2E-T1-F16-03: Golden task count and ablation metrics in docs/paper/ match evals/results/*.json."""
    _, corpus = _load_paper_corpus(repo_root)
    results_dir = repo_root / "evals" / "results"
    if not results_dir.is_dir():
        pytest.fail(f"[CONTRACT_MISSING] Empirical results dir missing: {results_dir}", pytrace=False)
    json_files = sorted(results_dir.glob("*.json"))
    if not json_files:
        pytest.fail(f"[CONTRACT_MISSING] No empirical JSON results in {results_dir}", pytrace=False)

    report = json.loads(json_files[0].read_text(encoding="utf-8"))
    task_count = int(extract_field(report, "task_count", "total_tasks"))
    assert str(task_count) in corpus, f"Task count {task_count} missing from docs/paper/"

    modes = extract_field(report, "modes", "results_by_mode", "ablation_modes")
    items = modes.values() if isinstance(modes, dict) else modes
    for mode_data in items:
        rate = float(extract_field(mode_data, "success_rate", "pass_rate"))
        pct_str = f"{rate * 100:.1f}%"
        pct_int = f"{round(rate * 100)}%"
        assert pct_str in corpus or pct_int in corpus or f"{rate:.2f}" in corpus, (
            f"Ablation rate {pct_str} from {json_files[0].name} not reflected in docs/paper/"
        )


def test_t1_f16_04_environment_and_endpoint_config_consistency(repo_root: Path) -> None:
    """E2E-T1-F16-04: Verify paper environment independently of the local UE install path."""
    ue_root = require_symbol("ue_harness.config", "UE_ROOT")
    discovered_root = require_symbol("ue_harness.installation", "find_ue_root")()
    endpoints = require_symbol("ue_harness.config", "DEFAULT_ENDPOINTS")
    _, corpus = _load_paper_corpus(repo_root)

    assert "5.8.4" in corpus
    assert str(require_symbol("ue_harness.installation", "LEGACY_ROOT")) in corpus
    assert ue_root == (str(discovered_root) if discovered_root else "")
    for port in ("8000", "30010", "30020", "6776", "8765"):
        assert any(port in str(v) for v in endpoints.values())
        assert port in corpus, f"Configured loopback port {port} missing from docs/paper/"


def test_t1_f16_05_documented_reproduction_command_validity(repo_root: Path) -> None:
    """E2E-T1-F16-05: Fenced commands in docs/paper/ never use bare `python ` and reference real scripts."""
    files, _ = _load_paper_corpus(repo_root)
    bare_python_re = re.compile(r"(?:^|[;&|]\s*)python(?:\s|$)", re.MULTILINE)
    blocks_checked = 0

    for md_file in files:
        text = md_file.read_text(encoding="utf-8")
        for block in FENCED_BLOCK_PATTERN.findall(text):
            blocks_checked += 1
            for line in block.splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                if "AppData\\Local\\Python\\bin\\python.exe" in stripped or ".venv\\Scripts\\python.exe" in stripped:
                    continue
                assert not bare_python_re.search(stripped), (
                    f"Bare `python` command trap found in {md_file.name}: {stripped}"
                )

    assert blocks_checked >= 1, "docs/paper/ must include fenced reproduction command blocks"


def test_t1_f16_06_zero_placeholder_or_unverified_claim_markers(repo_root: Path) -> None:
    """E2E-T1-F16-06: docs/paper/*.md contain zero TODO/TBD/PLACEHOLDER/FIXME/[insert markers."""
    files, _ = _load_paper_corpus(repo_root)
    banned = re.compile(r"\b(?:TODO|TBD|PLACEHOLDER|FIXME)\b|\[insert", re.IGNORECASE)
    hits: list[str] = []

    for md_file in files:
        for lineno, line in enumerate(md_file.read_text(encoding="utf-8").splitlines(), start=1):
            if banned.search(line):
                hits.append(f"{md_file.name}:{lineno}: {line.strip()}")

    assert hits == [], f"Unresolved placeholder markers in docs/paper/: {hits}"
