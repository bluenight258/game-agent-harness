"""F-15/F-16 论文与代码/实验结果一致性自动化校验器。"""

from __future__ import annotations

import ast
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import re
from typing import Any


PATH_PATTERN = re.compile(
    r"(?:src/ue_harness|evals|Scripts|ue5_project|\.agents/skills|docs)/[A-Za-z0-9_./\-]+"
)
FENCED_BLOCK_PATTERN = re.compile(
    r"```[^\n]*\n(.*?)```|~~~[^\n]*\n(.*?)~~~",
    re.DOTALL,
)
BARE_PYTHON_RE = re.compile(
    r"(?:^|[\s\"'(\[])(?:python(?:\d+(?:\.\d+)?)?(?:\.exe)?|py(?:\.exe)?)(?=$|[\s\"')\]])",
    re.IGNORECASE,
)
_SHELL_SEGMENT_SPLIT_RE = re.compile(r"&&|\|\||[;|&]")
PLACEHOLDER_RE = re.compile(r"\b(?:TODO|TBD|PLACEHOLDER|FIXME)\b|\[insert", re.IGNORECASE)
UE_SYMBOL_REF_RE = re.compile(r"\bue_harness(?:\.[A-Za-z_][A-Za-z0-9_]*){2,}\b")

_MD_INLINE_LINK_RE = re.compile(
    r"!?\[[^\]]*\]\(\s*(?:<([^>\n]+)>|([^)\s]+))(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?\s*\)"
)
_MD_REF_DEF_RE = re.compile(
    r"^[ \t]{0,3}\[([^\]]+)\]:[ \t]*(?:<([^>\n]+)>|([^\s]+))(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?[ \t]*$",
    re.MULTILINE,
)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")

REQUIRED_PORTS: tuple[str, ...] = ("8000", "30010", "30020", "6776", "8765")
ALLOWED_EXPLICIT_PYTHON_MARKERS: tuple[str, ...] = (
    r"AppData\Local\Python\bin\python.exe",
    r".venv\Scripts\python.exe",
    r"UE58\Engine\Binaries\ThirdParty\Python3\Win64\python.exe",
)
_EXPLICIT_MARKER_RE = re.compile(
    r"(?:[A-Za-z]:)?[^\s\"']*?(?:"
    + "|".join(re.escape(m).replace(r"\\", r"[\\/]") for m in ALLOWED_EXPLICIT_PYTHON_MARKERS)
    + r")",
    re.IGNORECASE,
)


@dataclass
class ConsistencyReport:
    """论文与代码/实验数据一致性审计结果。"""

    passed: bool
    checked_files: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    metrics_checked: dict[str, Any] = field(default_factory=dict)

    @property
    def valid(self) -> bool:
        return self.passed

    @property
    def success(self) -> bool:
        return self.passed

    @property
    def ok(self) -> bool:
        return self.passed

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


PaperConsistencyReport = ConsistencyReport


def _strip_code_spans(text: str) -> str:
    cleaned = FENCED_BLOCK_PATTERN.sub("", text)
    cleaned = _INLINE_CODE_RE.sub("", cleaned)
    return cleaned


def _extract_relative_links(text: str) -> list[str]:
    cleaned = _strip_code_spans(text)
    targets: list[str] = []
    seen: set[str] = set()

    for m in _MD_REF_DEF_RE.finditer(cleaned):
        raw = (m.group(2) or m.group(3) or "").strip()
        if raw:
            targets.append(raw)
    cleaned_no_defs = _MD_REF_DEF_RE.sub("", cleaned)
    for m in _MD_INLINE_LINK_RE.finditer(cleaned_no_defs):
        raw = (m.group(1) or m.group(2) or "").strip()
        if raw:
            targets.append(raw)

    result: list[str] = []
    for raw in targets:
        target = raw.strip("<>").strip()
        if not target:
            continue
        lower = target.lower()
        if lower.startswith(("http://", "https://", "mailto:", "tel:", "#")):
            continue
        base_target = target.split("#", 1)[0].split("?", 1)[0].strip()
        if base_target and base_target not in seen:
            seen.add(base_target)
            result.append(base_target)
    return result


def _collect_module_ast_symbols(py_path: Path) -> set[str]:
    try:
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    except (OSError, UnicodeDecodeError, SyntaxError):
        return set()

    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name):
                    names.add(tgt.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                names.add(alias.asname or alias.name)
    return names


def _count_unit_tests_ast(unit_dir: Path) -> int:
    total = 0
    for py_file in sorted(unit_dir.glob("test_*.py")):
        try:
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        except (OSError, UnicodeDecodeError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                total += 1
    return total


def _parametrize_factor(dec: ast.AST) -> int:
    if not isinstance(dec, ast.Call):
        return 1
    func = dec.func
    name = func.attr if isinstance(func, ast.Attribute) else (func.id if isinstance(func, ast.Name) else "")
    if name != "parametrize":
        return 1
    argvals: ast.AST | None = dec.args[1] if len(dec.args) >= 2 else None
    if argvals is None:
        for kw in dec.keywords:
            if kw.arg == "argvalues":
                argvals = kw.value
                break
    if isinstance(argvals, (ast.List, ast.Tuple, ast.Set)):
        return max(1, len(argvals.elts))
    return 1


def _count_unit_tests_collected(unit_dir: Path) -> int:
    total = 0
    for py_file in sorted(unit_dir.glob("test_*.py")):
        try:
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        except (OSError, UnicodeDecodeError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                factor = 1
                for dec in node.decorator_list:
                    factor *= _parametrize_factor(dec)
                total += factor
    return total


class PaperConsistencyChecker:
    """校验 docs/paper/*.md 与仓库源码、AST 符号、端口配置及 evals/results/*.json 的严格一致性。"""

    def __init__(
        self,
        root: str | Path | None = None,
        *,
        repo_root: str | Path | None = None,
        workspace_root: str | Path | None = None,
        paper_dir: str | Path | None = None,
        results_dir: str | Path | None = None,
    ) -> None:
        chosen = repo_root or workspace_root or root or "."
        self.repo_root = Path(chosen).resolve()
        self.paper_dir = Path(paper_dir).resolve() if paper_dir is not None else (self.repo_root / "docs" / "paper")
        self.results_dir = Path(results_dir).resolve() if results_dir is not None else (self.repo_root / "evals" / "results")

    def _resolve_dirs(
        self,
        *,
        root: str | Path | None = None,
        repo_root: str | Path | None = None,
        workspace_root: str | Path | None = None,
        paper_dir: str | Path | None = None,
        results_dir: str | Path | None = None,
    ) -> tuple[Path, Path, Path]:
        chosen_root = repo_root or workspace_root or root
        eff_root = Path(chosen_root).resolve() if chosen_root is not None else self.repo_root
        eff_paper = Path(paper_dir).resolve() if paper_dir is not None else (
            eff_root / "docs" / "paper" if chosen_root is not None else self.paper_dir
        )
        eff_results = Path(results_dir).resolve() if results_dir is not None else (
            eff_root / "evals" / "results" if chosen_root is not None else self.results_dir
        )
        return eff_root, eff_paper, eff_results

    def verify(
        self,
        root: str | Path | None = None,
        *,
        repo_root: str | Path | None = None,
        workspace_root: str | Path | None = None,
        paper_dir: str | Path | None = None,
        results_dir: str | Path | None = None,
    ) -> ConsistencyReport:
        eff_root, eff_paper, eff_results = self._resolve_dirs(
            root=root,
            repo_root=repo_root,
            workspace_root=workspace_root,
            paper_dir=paper_dir,
            results_dir=results_dir,
        )
        errors: list[str] = []
        warnings: list[str] = []
        checked_files: list[str] = []
        metrics_checked: dict[str, Any] = {}

        if not eff_paper.is_dir():
            return ConsistencyReport(
                passed=False,
                checked_files=[],
                errors=[f"Paper directory missing: {eff_paper}"],
                warnings=[],
                metrics_checked={},
            )

        md_files = sorted(eff_paper.rglob("*.md"))
        if not md_files:
            return ConsistencyReport(
                passed=False,
                checked_files=[],
                errors=[f"No markdown documents found in {eff_paper}"],
                warnings=[],
                metrics_checked={},
            )

        texts_by_file: dict[Path, str] = {}
        for md_file in md_files:
            rel = md_file.relative_to(eff_root).as_posix() if md_file.is_relative_to(eff_root) else str(md_file)
            checked_files.append(rel)
            texts_by_file[md_file] = md_file.read_text(encoding="utf-8")

        corpus = "\n\n".join(texts_by_file.values())
        lower_corpus = corpus.lower()

        # 1. 文档套件完整性检查
        if len(md_files) < 3:
            errors.append(f"Expected >= 3 markdown files in docs/paper/, found {len(md_files)}.")
        if not any(k in lower_corpus for k in ("methodology", "方法论", "制作流程")):
            errors.append("Paper corpus missing methodology coverage.")
        if not any(k in lower_corpus for k in ("adr", "architecture decision", "架构决策", "备选")):
            errors.append("Paper corpus missing ADR / architecture decisions coverage.")
        if not any(k in lower_corpus for k in ("troubleshoot", "排障", "演进")):
            errors.append("Paper corpus missing troubleshooting / evolution coverage.")
        if not any(k in lower_corpus for k in ("ablation", "消融", "empirical", "实验结果", "evaluated")):
            errors.append("Paper corpus missing empirical / ablation results coverage.")

        # 2. 仓库路径存在性检查
        cited_paths = 0
        for md_file, text in texts_by_file.items():
            for match in PATH_PATTERN.findall(text):
                cleaned = match.rstrip(".,;:)`'\"")
                if "*" in cleaned or "<" in cleaned or ">" in cleaned:
                    continue
                cited_paths += 1
                if not (eff_root / cleaned).exists():
                    errors.append(f"Nonexistent repo path cited in {md_file.name}: {cleaned}")
        if cited_paths < 3:
            errors.append(f"Paper docs must cite >= 3 concrete repository paths (found {cited_paths}).")
        metrics_checked["cited_paths"] = cited_paths

        # 3. 相对 Markdown 链接校验
        for md_file, text in texts_by_file.items():
            for target in _extract_relative_links(text):
                posix = target.replace("\\", "/")
                if posix.startswith("/") or re.match(r"^[A-Za-z]:", posix):
                    errors.append(f"Absolute link target not allowed in {md_file.name}: {target}")
                    continue
                resolved = (md_file.parent / posix).resolve()
                if not resolved.is_relative_to(eff_root):
                    errors.append(f"Relative link escapes repo root in {md_file.name}: {target}")
                    continue
                if not resolved.exists():
                    errors.append(f"Broken relative Markdown link in {md_file.name}: {target}")

        # 4. 禁用未完成占位符检查
        for md_file, text in texts_by_file.items():
            for lineno, line in enumerate(text.splitlines(), start=1):
                if PLACEHOLDER_RE.search(line):
                    errors.append(f"Unresolved placeholder in {md_file.name}:{lineno}: {line.strip()}")

        # 5. 代码块禁止裸 `python ` / `py ` 命令检查（逐个 shell 链段校验）
        fenced_blocks = 0
        for md_file, text in texts_by_file.items():
            for g1, g2 in FENCED_BLOCK_PATTERN.findall(text):
                block = g1 or g2
                fenced_blocks += 1
                for line in block.splitlines():
                    stripped = line.strip()
                    if not stripped or stripped.startswith("#"):
                        continue
                    for segment in _SHELL_SEGMENT_SPLIT_RE.split(stripped):
                        seg = segment.strip()
                        if not seg or seg.startswith("#"):
                            continue
                        cleaned_seg = _EXPLICIT_MARKER_RE.sub(" ", seg)
                        if BARE_PYTHON_RE.search(cleaned_seg):
                            errors.append(
                                f"Bare `python` command in fenced block of {md_file.name}: {stripped}"
                            )
                            break
        if fenced_blocks < 1:
            errors.append("Paper corpus must include >= 1 fenced reproduction command block.")
        metrics_checked["fenced_blocks"] = fenced_blocks

        # 6. ADR 完整性检查（必须含 Alternatives/备选 与 Trade-offs/Consequences/权衡/取舍）
        adr_files = [
            f for f, txt in texts_by_file.items()
            if "adr" in f.stem.lower()
            or "architecture_decision" in f.stem.lower()
            or "架构决策" in txt
            or re.search(r"(?m)^#{1,3}\s+ADR-\d+", txt)
        ]
        if not adr_files:
            errors.append("No ADR document detected in docs/paper/.")
        for adr_file in adr_files:
            adr_txt = texts_by_file[adr_file]
            adr_lower = adr_txt.lower()
            if not any(k in adr_lower for k in ("alternatives", "备选")):
                errors.append(f"ADR document {adr_file.name} missing Alternatives / 备选方案 section.")
            if not any(k in adr_lower for k in ("trade-off", "tradeoff", "consequences", "权衡", "取舍", "后果")):
                errors.append(f"ADR document {adr_file.name} missing Trade-offs / Consequences / 权衡 section.")

        # 7. 环境、路径与端口一致性检查
        config_py = eff_root / "src" / "ue_harness" / "config.py"
        config_text = config_py.read_text(encoding="utf-8") if config_py.is_file() else ""
        if "5.8.4" not in corpus:
            errors.append("UE version '5.8.4' missing from docs/paper/.")
        if r"C:\UE58" not in corpus:
            errors.append("UE root 'C:\\UE58' missing from docs/paper/.")
        if "127.0.0.1" in config_text and "127.0.0.1" not in corpus:
            errors.append("Loopback host '127.0.0.1' missing from docs/paper/.")
        for port in REQUIRED_PORTS:
            if port not in corpus:
                errors.append(f"Required endpoint port '{port}' missing from docs/paper/.")

        # 8. 实测 JSON 与论文数值一致性检查（优先匹配 ablation_results.json）
        if eff_results.is_dir():
            preferred_json = eff_results / "ablation_results.json"
            if preferred_json.is_file():
                target_json: Path | None = preferred_json
            else:
                json_files = sorted(eff_results.glob("*.json"))
                target_json = json_files[0] if json_files else None
            if target_json is not None:
                self._check_results_numeric_sync(target_json, corpus, texts_by_file, errors, metrics_checked)
            else:
                warnings.append(f"No JSON report found under {eff_results}")
        else:
            warnings.append(f"Results directory not found: {eff_results}")

        # 9. Python AST 符号存在性校验（针对显式 ue_harness.<mod>.<Symbol> 引用）
        self._check_ast_symbol_refs(eff_root, corpus, errors, metrics_checked)

        # 10. 单元测试数量一致性校验（仅当 tests/unit/ 存在时）
        unit_dir = eff_root / "tests" / "unit"
        if unit_dir.is_dir():
            actual_unit_tests = _count_unit_tests_ast(unit_dir)
            actual_collected_tests = _count_unit_tests_collected(unit_dir)
            metrics_checked["actual_unit_test_count"] = actual_unit_tests
            metrics_checked["actual_unit_test_collected_count"] = actual_collected_tests
            self._check_unit_test_count_claims(
                corpus,
                actual_unit_tests,
                errors,
                actual_collected_tests=actual_collected_tests,
            )

        return ConsistencyReport(
            passed=(len(errors) == 0),
            checked_files=checked_files,
            errors=errors,
            warnings=warnings,
            metrics_checked=metrics_checked,
        )

    @staticmethod
    def _check_results_numeric_sync(
        json_file: Path,
        corpus: str,
        texts_by_file: dict[Path, str],
        errors: list[str],
        metrics_checked: dict[str, Any],
    ) -> None:
        try:
            report = json.loads(json_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"Failed to parse results JSON {json_file.name}: {exc}")
            return

        task_count = report.get("task_count", report.get("total_tasks"))
        if task_count is not None:
            metrics_checked["task_count"] = int(task_count)
            if not re.search(rf"(?<!\d){int(task_count)}(?!\d)", corpus):
                errors.append(f"Task count '{task_count}' from {json_file.name} missing in docs/paper/.")

        modes = report.get("modes", report.get("results_by_mode", report.get("ablation_modes")))
        if not modes:
            return

        mode_items: list[tuple[str, dict[str, Any]]] = []
        if isinstance(modes, dict):
            mode_items = [(str(k), v) for k, v in modes.items() if isinstance(v, dict)]
        elif isinstance(modes, list):
            for item in modes:
                if isinstance(item, dict):
                    mode_items.append((str(item.get("mode", item.get("name", ""))), item))

        checked_rates: dict[str, float] = {}
        expected_pcts: dict[str, tuple[str, str]] = {}
        for mode_name, mode_data in mode_items:
            raw_rate = mode_data.get("success_rate", mode_data.get("pass_rate"))
            if raw_rate is None:
                continue
            rate = float(raw_rate)
            checked_rates[mode_name] = rate
            pct_str = f"{rate * 100:.1f}%"
            pct_int = f"{round(rate * 100)}%"
            dec_str = f"{rate:.2f}"
            expected_pcts[mode_name] = (pct_str, pct_int)
            if pct_str not in corpus and pct_int not in corpus and dec_str not in corpus:
                errors.append(
                    f"Mode '{mode_name}' success_rate {pct_str} from {json_file.name} missing in docs/paper/."
                )

        # 逐行/逐模式配对：将每个 mode_name 与其后紧邻（下一 mode_name 之前）的第一个非 token 降幅百分比配对校验
        known_modes = list(expected_pcts.keys())
        if known_modes:
            mode_re = re.compile("|".join(re.escape(m) for m in sorted(known_modes, key=len, reverse=True)))
            pct_re = re.compile(r"(\d+(?:\.\d+)?)%")
            prefix_pct_re = re.compile(r"(\d+(?:\.\d+)?)%\s*[*_`]*\s*[(（]\s*[*_`]*$")
            suffix_paren_re = re.compile(r"^[*_`]*\s*[)）]")
            token_before_re = re.compile(
                r"(?:token|降幅|减少|降低|下降|压缩|削减|reduced|reduction|saving|overhead)\s*(?:达|为|至|了|约|:|：)?$"
            )
            token_after_re = re.compile(
                r"^(?:的\s*)?(?:token|降幅|减少|降低|下降|压缩|削减|reduction)"
            )
            for md_file, txt in texts_by_file.items():
                for lineno, line in enumerate(txt.splitlines(), start=1):
                    matches = list(mode_re.finditer(line))
                    if not matches:
                        continue
                    for idx, m_mode in enumerate(matches):
                        mode_name = m_mode.group(0)
                        prefix_m = prefix_pct_re.search(line[:m_mode.start()])
                        if prefix_m and suffix_paren_re.match(line[m_mode.end():]):
                            ctx_before_prefix = re.sub(
                                r"[`*_\s]+$",
                                "",
                                line[max(0, prefix_m.start() - 28):prefix_m.start()].lower(),
                            )
                            if not token_before_re.search(ctx_before_prefix):
                                pct_str, pct_int = expected_pcts[mode_name]
                                closest_pct = prefix_m.group(1) + "%"
                                if closest_pct not in (pct_str, pct_int):
                                    errors.append(
                                        f"Metric drift in {md_file.name}:{lineno} for '{mode_name}': found {closest_pct}, expected {pct_str}."
                                    )
                            continue

                        seg_start = m_mode.end()
                        seg_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(line)
                        segment = line[seg_start:seg_end]

                        non_token_pcts: list[str] = []
                        for pm in pct_re.finditer(segment):
                            ctx_before = re.sub(r"[`*_\s]+$", "", segment[max(0, pm.start() - 28):pm.start()].lower())
                            ctx_after = re.sub(r"^[`*_\s]+", "", segment[pm.end():min(len(segment), pm.end() + 28)].lower())
                            if token_before_re.search(ctx_before) or token_after_re.search(ctx_after):
                                continue
                            non_token_pcts.append(pm.group(1) + "%")

                        if non_token_pcts:
                            pct_str, pct_int = expected_pcts[mode_name]
                            closest_pct = non_token_pcts[0]
                            if closest_pct not in (pct_str, pct_int):
                                errors.append(
                                    f"Metric drift in {md_file.name}:{lineno} for '{mode_name}': found {closest_pct}, expected {pct_str}."
                                )

        metrics_checked["mode_success_rates"] = checked_rates

    @staticmethod
    def _check_ast_symbol_refs(
        eff_root: Path,
        corpus: str,
        errors: list[str],
        metrics_checked: dict[str, Any],
    ) -> None:
        src_pkg = eff_root / "src" / "ue_harness"
        if not src_pkg.is_dir():
            return

        verified_symbols = 0
        for ref in sorted(set(UE_SYMBOL_REF_RE.findall(corpus))):
            parts = ref.split(".")
            # 形如 ue_harness.gateway.orchestrator.HarnessOrchestrator
            mod_parts = parts[1:-1]
            symbol_name = parts[-1]
            mod_file = src_pkg.joinpath(*mod_parts).with_suffix(".py")
            pkg_init = src_pkg.joinpath(*mod_parts, "__init__.py")
            target_file = mod_file if mod_file.is_file() else (pkg_init if pkg_init.is_file() else None)
            if target_file is None:
                # 可能是 ue_harness.gateway.orchestrator（模块路径本身而非符号）
                as_mod = src_pkg.joinpath(*parts[1:]).with_suffix(".py")
                as_pkg = src_pkg.joinpath(*parts[1:], "__init__.py")
                if as_mod.is_file() or as_pkg.is_file():
                    continue
                errors.append(f"Referenced ue_harness module/symbol not found on disk: {ref}")
                continue
            symbols = _collect_module_ast_symbols(target_file)
            if symbol_name not in symbols:
                errors.append(f"AST symbol '{symbol_name}' not found in {target_file.relative_to(eff_root).as_posix()} (ref: {ref}).")
            else:
                verified_symbols += 1
        metrics_checked["ast_verified_symbols"] = verified_symbols

    @staticmethod
    def _check_unit_test_count_claims(
        corpus: str,
        actual_unit_tests: int,
        errors: list[str],
        *,
        actual_collected_tests: int | None = None,
    ) -> None:
        eff_collected = actual_unit_tests if actual_collected_tests is None else actual_collected_tests
        # 去除代码块后逐句检查中英文全量单元测试数量声明（兼容 AST 函数数与 pytest 参数化用例数）
        prose = FENCED_BLOCK_PATTERN.sub("", corpus)

        def _validate_claim(claimed: int, local_ctx: str) -> None:
            is_collected = bool(
                re.search(r"(?:pytest|参数化|parametri[sz]ed|collected|实测用例)", local_ctx, re.IGNORECASE)
            )
            is_ast = bool(
                re.search(r"(?:\bAST\b|def\s+test_|\b函数\b)", local_ctx, re.IGNORECASE)
            )
            if is_ast and not is_collected:
                ok = claimed == actual_unit_tests
            elif is_collected and not is_ast:
                ok = claimed == eff_collected
            else:
                ok = claimed in (actual_unit_tests, eff_collected)
            if not ok:
                errors.append(
                    f"Unit test count drift in docs/paper/: claimed {claimed}, "
                    f"actual AST count in tests/unit is {actual_unit_tests} (collected: {eff_collected})."
                )

        en_patterns = (
            re.compile(
                r"(?i)\b(?:total\s+)?unit\s+tests?\b[^.\n;]*?"
                r"(?:[:=：\s(（]|\bis\b|\bare\b|\btotal(?:ing|ed)?\b|\bhad\b|\bwith\b)\s*"
                r"(\d+)\b(?:\s*(?:passed|tests?|cases?|items?|collected|executed|ran|AST|functions?))?"
            ),
            re.compile(
                r"(?i)\b(\d+)\s+(?:(?:collected|parameterized|parametrized|total)\s+)*"
                r"(?:unit\s+tests?|unit\s+test\s+cases?)\b"
            ),
            re.compile(
                r"(?i)\btests/unit/?\b[^.\n;]*?\b(\d+)\s*(?:passed|tests?|cases?|items?|collected)\b"
            ),
        )
        en_anchor_re = re.compile(r"(?i)\b(?:total\s+)?unit\s+tests?\b|\btests/unit/?\b")
        en_tail_count_re = re.compile(
            r"(?i)\b(\d+)\s*(?:passed|tests?|cases?|items?|collected|executed|ran|AST|functions?|parametri[sz]ed|parameterized)\b"
        )
        cn_clause_anchor_re = re.compile(
            r"(?:(?:全量|最终|总计|共计|总共|一共|合计|共|全部)?\s*单元测试(?!文件)|tests/unit/?)"
        )
        cn_count_re = re.compile(
            r"(\d+)\s*(?:个\s*(?:def\s*test_?\s*)?函数|条\s*(?:实测)?用例|条(?!\s*(?:规则|限制|路径))|个(?!\s*(?:[^\s，,；;。]{0,12}文件|模块|阶段|步骤|子系统|脚本|目录|类别|维度|功能|环境))|项|例|passed|cases?|tests?|items?|函数|(?:实测)?用例)"
        )
        cn_reverse_re = re.compile(
            r"(?:共|总计|共计|全量)?\s*(\d+)\s*(?:条|个|项|例)\s*(?:全量)?单元测试"
        )

        for raw_line in prose.splitlines():
            clean_line = raw_line.replace("`", "").replace("*", "")
            for sentence in re.split(r"[。；;]|(?<!\d)\.(?!\d)", clean_line):
                anchor_en = en_anchor_re.search(sentence)
                if anchor_en:
                    tail_en = sentence[anchor_en.end():]
                    tail_en = re.split(r"(?i)\b(?:covering|cover)\b", tail_en, maxsplit=1)[0]
                    explicit_spans: list[tuple[int, int]] = []
                    for tm in en_tail_count_re.finditer(tail_en):
                        explicit_spans.append(tm.span())
                        ctx_end = min(len(tail_en), tm.end() + 20)
                        _validate_claim(int(tm.group(1)), tail_en[max(0, tm.start() - 16):ctx_end])

                    # Fall back to sub-clause regexes only for claims not already validated by explicit token spans
                    for sub_clause in re.split(r"[，,]", sentence):
                        for pat in en_patterns:
                            for match in pat.finditer(sub_clause):
                                m_val = int(match.group(1))
                                m_start_in_tail = sentence.find(sub_clause) + match.start(1) - anchor_en.end()
                                if any(s <= m_start_in_tail <= e for s, e in explicit_spans):
                                    continue
                                _validate_claim(m_val, sub_clause)

                for sub_clause in re.split(r"[，,]", sentence):
                    if not anchor_en:
                        for match in en_patterns[1].finditer(sub_clause):
                            _validate_claim(int(match.group(1)), sub_clause)
                    for match in cn_reverse_re.finditer(sub_clause):
                        _validate_claim(int(match.group(1)), sub_clause)

            for sentence in re.split(r"[。；]", clean_line):
                anchor = cn_clause_anchor_re.search(sentence)
                if not anchor:
                    continue
                tail = sentence[anchor.end():]
                tail = re.split(r"覆盖[：:]", tail, maxsplit=1)[0]
                for sub_clause in re.split(r"[，,；;]", tail):
                    for cm in cn_count_re.finditer(sub_clause):
                        _validate_claim(int(cm.group(1)), sub_clause)

    def check(self, *args: Any, **kwargs: Any) -> ConsistencyReport:
        return self.verify(*args, **kwargs)

    def validate(self, *args: Any, **kwargs: Any) -> ConsistencyReport:
        return self.verify(*args, **kwargs)


def verify_paper_consistency(
    root: str | Path | None = None,
    *,
    repo_root: str | Path | None = None,
    workspace_root: str | Path | None = None,
    paper_dir: str | Path | None = None,
    results_dir: str | Path | None = None,
) -> ConsistencyReport:
    """独立校验论文文档、源码实现与实验结果的一致性。"""
    checker = PaperConsistencyChecker(
        root=root,
        repo_root=repo_root,
        workspace_root=workspace_root,
        paper_dir=paper_dir,
        results_dir=results_dir,
    )
    return checker.verify()
