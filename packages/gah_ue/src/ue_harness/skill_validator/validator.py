"""Pure-Python AAIF validator for AGENTS.md, CLAUDE.md, SKILL.md bundles, docs, and evals."""

from __future__ import annotations

import ast
import base64
import binascii
import codecs
from dataclasses import dataclass, field
import itertools
import json
from pathlib import Path, PurePosixPath
import re
from typing import Any
import unicodedata

import yaml

REQUIRED_AGENTS_MIN_LINES = 60
REQUIRED_AGENTS_MAX_LINES = 140
REQUIRED_AGENTS_TOKENS: tuple[str, ...] = (
    "Z-up",
    "X-forward",
    "Y-right",
    "127.0.0.1",
    "NEVER",
    "ASK",
    "ALWAYS",
)

REQUIRED_DOCS: tuple[str, ...] = (
    "docs/architecture/module-boundaries.md",
    "docs/conventions/asset-naming.md",
    "docs/workflows/pie-testing-guide.md",
    "docs/pitfalls/ue5-known-gotchas.md",
)

SKILL_NAME_PATTERN = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
SKILL_MAX_NAME_LEN = 64
SKILL_MAX_DESC_LEN = 1024
SKILL_MAX_BODY_LINES = 500
MIN_EVAL_POS_TRIGGERS = 3
MIN_EVAL_NEG_TRIGGERS = 2
MIN_EVAL_QUALITY_CASES = 5

_FENCED_CODE_RE = re.compile(r"```[\s\S]*?```|~~~[\s\S]*?~~~")
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_MD_INLINE_LINK_RE = re.compile(
    r"!?\[[^\]]*\]\(\s*(?:<([^>\n]+)>|([^)\s]+))(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?\s*\)"
)
_MD_REF_DEF_RE = re.compile(
    r"^[ \t]{0,3}\[([^\]]+)\]:[ \t]*(?:<([^>\n]+)>|([^\s]+))(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?[ \t]*$",
    re.MULTILINE,
)
_MD_REF_FULL_RE = re.compile(r"!?\[([^\]]+)\]\[([^\]]+)\]")
_MD_REF_COLLAPSED_RE = re.compile(r"!?\[([^\]]+)\]\[\]")
_MD_REF_SHORTCUT_RE = re.compile(r"!?\[([^\]]+)\](?!\s*[\(\[:])")
_DRIVE_ABS_RE = re.compile(r"^[A-Za-z]:")
_FRONTMATTER_OPEN_RE = re.compile(r"\A---(?:\r?\n|\Z)")
_FRONTMATTER_EMPTY_RE = re.compile(r"\A---\r?\n---(?:\r?\n|\Z)")
_FRONTMATTER_BLOCK_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", re.DOTALL)


@dataclass(slots=True)
class ValidationReport:
    """Structured result from AAIF workspace validation."""

    passed: bool
    checked_files: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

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
        return {
            "passed": self.passed,
            "checked_files": list(self.checked_files),
            "errors": list(self.errors),
            "warnings": list(self.warnings),
        }


def _strip_code_spans(markdown_text: str) -> str:
    cleaned = _FENCED_CODE_RE.sub("", markdown_text)
    cleaned = _INLINE_CODE_RE.sub("", cleaned)
    return cleaned


def _extract_relative_links(markdown_text: str) -> list[str]:
    cleaned = _strip_code_spans(markdown_text)
    raw_targets: list[str] = []

    ref_defs: dict[str, str] = {}
    for m in _MD_REF_DEF_RE.finditer(cleaned):
        ref_id = m.group(1).strip().lower()
        target = (m.group(2) or m.group(3) or "").strip()
        if ref_id and target:
            ref_defs[ref_id] = target
            raw_targets.append(target)

    cleaned_no_defs = _MD_REF_DEF_RE.sub("", cleaned)

    for m in _MD_INLINE_LINK_RE.finditer(cleaned_no_defs):
        target = (m.group(1) or m.group(2) or "").strip()
        if target:
            raw_targets.append(target)

    cleaned_refs = _MD_INLINE_LINK_RE.sub("", cleaned_no_defs)
    for m in _MD_REF_FULL_RE.finditer(cleaned_refs):
        ref_id = m.group(2).strip().lower()
        if ref_id in ref_defs:
            raw_targets.append(ref_defs[ref_id])
    for m in _MD_REF_COLLAPSED_RE.finditer(cleaned_refs):
        ref_id = m.group(1).strip().lower()
        if ref_id in ref_defs:
            raw_targets.append(ref_defs[ref_id])
    for m in _MD_REF_SHORTCUT_RE.finditer(cleaned_refs):
        ref_id = m.group(1).strip().lower()
        if ref_id in ref_defs:
            raw_targets.append(ref_defs[ref_id])

    targets: list[str] = []
    seen: set[str] = set()
    for raw_target in raw_targets:
        target = raw_target.strip().strip("<>")
        if not target:
            continue
        lower = target.lower()
        if lower.startswith(("http://", "https://", "mailto:", "tel:", "#")):
            continue
        base_target = target.split("#", 1)[0].split("?", 1)[0].strip()
        if base_target and base_target not in seen:
            seen.add(base_target)
            targets.append(base_target)
    return targets


def _collect_tree_files(base_dir: Path) -> dict[str, Path]:
    files: dict[str, Path] = {}
    if not base_dir.is_dir():
        return files
    for item in sorted(base_dir.rglob("*")):
        if not item.is_file():
            continue
        if "__pycache__" in item.parts or item.suffix == ".pyc":
            continue
        rel = item.relative_to(base_dir).as_posix()
        files[rel] = item
    return files


class AAIFValidator:
    """Validates AAIF root docs, skills, evals, helper scripts, and progressive context docs."""

    def __init__(
        self,
        root: str | Path | None = None,
        *,
        repo_root: str | Path | None = None,
        workspace_root: str | Path | None = None,
    ) -> None:
        chosen = root or repo_root or workspace_root or "."
        self.root = Path(chosen)

    def _resolve_root(
        self,
        root: str | Path | None = None,
        repo_root: str | Path | None = None,
        workspace_root: str | Path | None = None,
    ) -> Path:
        chosen = root or repo_root or workspace_root or self.root
        return Path(chosen).resolve()

    def validate(
        self,
        root: str | Path | None = None,
        *,
        repo_root: str | Path | None = None,
        workspace_root: str | Path | None = None,
    ) -> ValidationReport:
        return self.validate_workspace(
            root=root, repo_root=repo_root, workspace_root=workspace_root
        )

    def validate_all(
        self,
        root: str | Path | None = None,
        *,
        repo_root: str | Path | None = None,
        workspace_root: str | Path | None = None,
    ) -> ValidationReport:
        return self.validate_workspace(
            root=root, repo_root=repo_root, workspace_root=workspace_root
        )

    def validate_workspace(
        self,
        root: str | Path | None = None,
        *,
        repo_root: str | Path | None = None,
        workspace_root: str | Path | None = None,
    ) -> ValidationReport:
        ws_root = self._resolve_root(root, repo_root, workspace_root)
        checked_files: list[str] = []
        errors: list[str] = []
        warnings: list[str] = []

        agents_text = self._validate_root_guides(ws_root, checked_files, errors)
        self._validate_skills(ws_root, agents_text, checked_files, errors, warnings)
        self._validate_docs(ws_root, checked_files, errors)

        return ValidationReport(
            passed=len(errors) == 0,
            checked_files=checked_files,
            errors=errors,
            warnings=warnings,
        )

    def _validate_root_guides(
        self,
        ws_root: Path,
        checked_files: list[str],
        errors: list[str],
    ) -> str:
        agents_path = ws_root / "AGENTS.md"
        claude_path = ws_root / "CLAUDE.md"
        agents_text = ""

        if not agents_path.is_file():
            errors.append("Missing root AGENTS.md")
        else:
            checked_files.append("AGENTS.md")
            agents_text = agents_path.read_text(encoding="utf-8")
            line_count = len(agents_text.splitlines())
            if not (REQUIRED_AGENTS_MIN_LINES <= line_count <= REQUIRED_AGENTS_MAX_LINES):
                errors.append(
                    f"AGENTS.md line count {line_count} outside [{REQUIRED_AGENTS_MIN_LINES}, {REQUIRED_AGENTS_MAX_LINES}]"
                )
            for token in REQUIRED_AGENTS_TOKENS:
                if token not in agents_text:
                    errors.append(f"AGENTS.md missing required token '{token}'")
            self._validate_workspace_relative_links(
                agents_path, ws_root, ws_root, "AGENTS.md", errors
            )

        if not claude_path.is_file():
            errors.append("Missing root CLAUDE.md")
        else:
            checked_files.append("CLAUDE.md")
            claude_text = claude_path.read_text(encoding="utf-8")
            if agents_path.is_file() and claude_text != agents_text:
                errors.append("CLAUDE.md content diverged from AGENTS.md")

        return agents_text

    def _validate_workspace_relative_links(
        self,
        doc_path: Path,
        base_dir: Path,
        boundary_root: Path,
        label: str,
        errors: list[str],
    ) -> None:
        text = doc_path.read_text(encoding="utf-8")
        for target in _extract_relative_links(text):
            posix = target.replace("\\", "/")
            if posix.startswith("/") or _DRIVE_ABS_RE.match(posix):
                errors.append(f"{label}: absolute link target not allowed: '{target}'")
                continue
            resolved = (base_dir / posix).resolve()
            if not resolved.is_relative_to(boundary_root):
                errors.append(f"{label}: relative link escapes repository boundary: '{target}'")
                continue
            if not resolved.exists():
                errors.append(f"{label}: dead relative link '{target}'")

    def _validate_skills(
        self,
        ws_root: Path,
        agents_text: str,
        checked_files: list[str],
        errors: list[str],
        warnings: list[str],
    ) -> None:
        agents_skills_dir = ws_root / ".agents" / "skills"
        claude_skills_dir = ws_root / ".claude" / "skills"

        if not agents_skills_dir.is_dir():
            errors.append("Missing .agents/skills directory")
            return

        skill_dirs = sorted(
            p for p in agents_skills_dir.iterdir()
            if p.is_dir() and not p.name.startswith((".", "__"))
        )
        if not skill_dirs:
            errors.append(".agents/skills contains no skill directories")
            return

        for skill_dir in skill_dirs:
            skill_name = skill_dir.name
            if agents_text and not re.search(
                rf"(?<![A-Za-z0-9_-]){re.escape(skill_name)}(?![A-Za-z0-9_-])",
                agents_text,
            ):
                errors.append(f"AGENTS.md Available Skills missing '{skill_name}'")
            self._validate_single_skill(skill_dir, checked_files, errors, warnings)

        if not claude_skills_dir.exists() or not claude_skills_dir.is_dir():
            errors.append("Missing .claude/skills junction or mirror directory")
            return

        agents_tree = _collect_tree_files(agents_skills_dir)
        claude_tree = _collect_tree_files(claude_skills_dir)
        for rel_file, src_file in agents_tree.items():
            checked_files.append(f".claude/skills/{rel_file}")
            dst_file = claude_tree.get(rel_file)
            if dst_file is None:
                errors.append(f".claude/skills missing mirrored file '{rel_file}'")
                continue
            if src_file.read_bytes() != dst_file.read_bytes():
                errors.append(f".claude/skills file diverged from .agents/skills: '{rel_file}'")

        for rel_file in sorted(set(claude_tree) - set(agents_tree)):
            errors.append(f".claude/skills contains extra file not in .agents/skills: '{rel_file}'")

    def _validate_single_skill(
        self,
        skill_dir: Path,
        checked_files: list[str],
        errors: list[str],
        warnings: list[str],
    ) -> None:
        skill_name = skill_dir.name
        skill_md_path = skill_dir / "SKILL.md"
        rel_skill_md = f".agents/skills/{skill_name}/SKILL.md"
        if not skill_md_path.is_file():
            errors.append(f"Missing {rel_skill_md}")
        else:
            checked_files.append(rel_skill_md)
            self._validate_skill_md(skill_dir, skill_md_path, rel_skill_md, errors)

        evals_path = skill_dir / "evals" / "evals.json"
        rel_evals = f".agents/skills/{skill_name}/evals/evals.json"
        if not evals_path.is_file():
            errors.append(f"Missing {rel_evals}")
        else:
            checked_files.append(rel_evals)
            self._validate_evals_json(evals_path, rel_evals, errors)

        scripts_dir = skill_dir / "scripts"
        if scripts_dir.is_dir():
            for py_path in sorted(scripts_dir.glob("*.py")):
                rel_py = f".agents/skills/{skill_name}/scripts/{py_path.name}"
                checked_files.append(rel_py)
                self._validate_skill_script(py_path, rel_py, errors)
        else:
            warnings.append(f"Skill '{skill_name}' has no scripts/ directory")

        refs_dir = skill_dir / "references"
        if refs_dir.is_dir():
            for ref_path in sorted(refs_dir.glob("*.md")):
                rel_ref = f".agents/skills/{skill_name}/references/{ref_path.name}"
                checked_files.append(rel_ref)
                if not ref_path.read_text(encoding="utf-8").strip():
                    errors.append(f"{rel_ref}: reference markdown file is empty")

    def _validate_skill_md(
        self,
        skill_dir: Path,
        skill_md_path: Path,
        label: str,
        errors: list[str],
    ) -> None:
        raw = skill_md_path.read_text(encoding="utf-8")
        if not _FRONTMATTER_OPEN_RE.match(raw):
            errors.append(f"{label}: missing YAML frontmatter opening '---'")
            return
        if _FRONTMATTER_EMPTY_RE.match(raw):
            errors.append(f"{label}: YAML frontmatter is empty")
            return
        fm_match = _FRONTMATTER_BLOCK_RE.match(raw)
        if not fm_match:
            errors.append(f"{label}: malformed YAML frontmatter delimiters")
            return
        fm_raw = fm_match.group(1)
        body_raw = raw[fm_match.end():]

        try:
            meta = yaml.safe_load(fm_raw)
        except yaml.YAMLError as exc:
            errors.append(f"{label}: invalid YAML frontmatter: {exc}")
            return

        if not isinstance(meta, dict):
            errors.append(f"{label}: YAML frontmatter must parse to a mapping")
            return

        fm_name = meta.get("name")
        if not isinstance(fm_name, str) or not (1 <= len(fm_name) <= SKILL_MAX_NAME_LEN):
            errors.append(f"{label}: frontmatter 'name' must be 1..{SKILL_MAX_NAME_LEN} chars")
        else:
            if not SKILL_NAME_PATTERN.match(fm_name):
                errors.append(
                    f"{label}: frontmatter 'name' '{fm_name}' violates ^[a-z0-9]+(-[a-z0-9]+)*$"
                )
            if fm_name != skill_dir.name:
                errors.append(
                    f"{label}: frontmatter 'name' '{fm_name}' != directory '{skill_dir.name}'"
                )

        desc = meta.get("description")
        if (
            not isinstance(desc, str)
            or not desc.strip()
            or len(desc) > SKILL_MAX_DESC_LEN
        ):
            errors.append(
                f"{label}: frontmatter 'description' must be non-empty string <= {SKILL_MAX_DESC_LEN} chars"
            )

        body_text = body_raw.strip()
        body_lines = body_text.splitlines() if body_text else []
        if len(body_lines) > SKILL_MAX_BODY_LINES:
            errors.append(
                f"{label}: body line count {len(body_lines)} exceeds {SKILL_MAX_BODY_LINES}"
            )

        skill_root_resolved = skill_dir.resolve()
        for target in _extract_relative_links(body_raw):
            posix = target.replace("\\", "/")
            if posix.startswith("/") or _DRIVE_ABS_RE.match(posix):
                errors.append(f"{label}: absolute link not allowed: '{target}'")
                continue
            posix_parts = PurePosixPath(posix).parts
            if ".." in posix_parts:
                errors.append(f"{label}: relative link contains '..' escape: '{target}'")
                continue
            if len(posix_parts) > 2:
                errors.append(
                    f"{label}: relative link '{target}' exceeds 1 subdirectory level deep"
                )
                continue
            resolved = (skill_dir / posix).resolve()
            if not resolved.is_relative_to(skill_root_resolved):
                errors.append(f"{label}: link escapes skill directory: '{target}'")
                continue
            if not resolved.exists():
                errors.append(f"{label}: dead relative link '{target}'")

    def _validate_evals_json(
        self,
        evals_path: Path,
        label: str,
        errors: list[str],
    ) -> None:
        try:
            data = json.loads(evals_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.append(f"{label}: malformed JSON: {exc}")
            return

        if not isinstance(data, dict):
            errors.append(f"{label}: root JSON value must be an object")
            return

        triggers = data.get("trigger_boundary_tests")
        if not isinstance(triggers, list):
            errors.append(f"{label}: missing 'trigger_boundary_tests' list")
        else:
            pos_count = 0
            neg_count = 0
            for idx, item in enumerate(triggers):
                if not isinstance(item, dict):
                    errors.append(
                        f"{label}: trigger_boundary_tests[{idx}] must be an object"
                    )
                    continue
                prompt = item.get("prompt")
                should_trigger = item.get("should_trigger")
                if not isinstance(prompt, str) or not prompt.strip():
                    errors.append(
                        f"{label}: trigger_boundary_tests[{idx}] missing non-empty 'prompt' string"
                    )
                if not isinstance(should_trigger, bool):
                    errors.append(
                        f"{label}: trigger_boundary_tests[{idx}] 'should_trigger' must be boolean"
                    )
                    continue
                if should_trigger is True:
                    pos_count += 1
                else:
                    neg_count += 1
            if pos_count < MIN_EVAL_POS_TRIGGERS:
                errors.append(
                    f"{label}: needs >= {MIN_EVAL_POS_TRIGGERS} positive triggers (got {pos_count})"
                )
            if neg_count < MIN_EVAL_NEG_TRIGGERS:
                errors.append(
                    f"{label}: needs >= {MIN_EVAL_NEG_TRIGGERS} negative triggers (got {neg_count})"
                )

        qual = data.get("output_quality_evals")
        if not isinstance(qual, list):
            errors.append(
                f"{label}: needs >= {MIN_EVAL_QUALITY_CASES} output_quality_evals (got 0)"
            )
        else:
            if len(qual) < MIN_EVAL_QUALITY_CASES:
                errors.append(
                    f"{label}: needs >= {MIN_EVAL_QUALITY_CASES} output_quality_evals (got {len(qual)})"
                )
            for idx, item in enumerate(qual):
                if not isinstance(item, dict):
                    errors.append(
                        f"{label}: output_quality_evals[{idx}] must be an object"
                    )
                    continue
                ident = item.get("id") if item.get("id") is not None else item.get("name")
                if not isinstance(ident, str) or not ident.strip():
                    errors.append(
                        f"{label}: output_quality_evals[{idx}] missing non-empty 'id' or 'name' string"
                    )
                prompt = item.get("prompt")
                if not isinstance(prompt, str) or not prompt.strip():
                    errors.append(
                        f"{label}: output_quality_evals[{idx}] missing non-empty 'prompt' string"
                    )
                assertions = item.get("assertions")
                if (
                    not isinstance(assertions, list)
                    or not assertions
                    or not all(isinstance(a, str) and bool(a.strip()) for a in assertions)
                ):
                    errors.append(
                        f"{label}: output_quality_evals[{idx}] 'assertions' must be a non-empty list of non-empty strings"
                    )

    def _validate_skill_script(
        self,
        py_path: Path,
        label: str,
        errors: list[str],
    ) -> None:
        source = py_path.read_text(encoding="utf-8")
        tree: ast.AST | None = None
        try:
            tree = ast.parse(source, filename=str(py_path))
        except SyntaxError as exc:
            errors.append(f"{label}: syntax error: {exc}")

        if self._script_uses_editor_level_library(source, tree):
            errors.append(f"{label}: contains banned deprecated API 'EditorLevelLibrary'")

    @staticmethod
    def _normalize_script_text(text: str) -> str:
        normalized = unicodedata.normalize("NFKC", text)
        out: list[str] = []
        for ch in normalized:
            cat = unicodedata.category(ch)
            if cat == "Cf":
                continue
            if cat == "Cc":
                if ch in ("\n", "\r", "\t"):
                    out.append(" ")
                continue
            out.append(ch)
        return "".join(out)

    @staticmethod
    def _normalize_script_for_ast(text: str) -> str:
        normalized = unicodedata.normalize("NFKC", text)
        out: list[str] = []
        for ch in normalized:
            cat = unicodedata.category(ch)
            if cat == "Cf":
                continue
            if cat == "Cc" and ch not in ("\n", "\r", "\t"):
                continue
            out.append(ch)
        return "".join(out)

    @classmethod
    def _script_uses_editor_level_library(
        cls, source: str, tree: ast.AST | None
    ) -> bool:
        banned_re = re.compile(
            r"(?<![A-Za-z0-9])EditorLevelLibrary(?![A-Za-z0-9])", re.IGNORECASE
        )
        cleaned = cls._normalize_script_text(source)
        if banned_re.search(cleaned):
            return True
        collapsed = re.sub(r"""(['"])\s*(?:\+\s*)?(['"])""", "", cleaned)
        if banned_re.search(collapsed):
            return True

        if tree is None:
            try:
                tree = ast.parse(cls._normalize_script_for_ast(source))
            except SyntaxError:
                return False

        class _AstInstance:
            __slots__ = ("cls_name", "attrs")

            def __init__(self, cls_name: str, attrs: dict[str, Any]) -> None:
                self.cls_name = cls_name
                self.attrs = attrs

            def __repr__(self) -> str:
                items = tuple(sorted((k, repr(v)) for k, v in self.attrs.items()))
                return f"_AstInstance({self.cls_name!r}, {items!r})"

        class _AstLambda:
            __slots__ = ("node", "closure_env")

            def __init__(self, node: ast.Lambda, closure_env: dict[str, Any]) -> None:
                self.node = node
                self.closure_env = closure_env

            def __repr__(self) -> str:
                items = tuple(
                    sorted(
                        (k, repr(v))
                        for k, v in self.closure_env.items()
                        if not isinstance(v, _AstLambda)
                    )
                )
                return f"_AstLambda({id(self.node)}, {items!r})"

        def _resolve_class_attr(
            node: ast.Attribute, env: dict[str, Any] | None
        ) -> tuple[bool, Any]:
            if env is None:
                return False, None
            if isinstance(node.value, ast.Name):
                bound = env.get(node.value.id)
                if isinstance(bound, _AstInstance) and node.attr in bound.attrs:
                    return True, bound.attrs[node.attr]
            elif isinstance(node.value, ast.Call):
                fn_eval = env.get("__fn_eval__")
                if callable(fn_eval):
                    found_fn, fn_val = fn_eval(node.value, env)
                    if (
                        found_fn
                        and isinstance(fn_val, _AstInstance)
                        and node.attr in fn_val.attrs
                    ):
                        return True, fn_val.attrs[node.attr]
            elif isinstance(node.value, ast.Attribute):
                found_parent, parent_val = _resolve_class_attr(node.value, env)
                if (
                    found_parent
                    and isinstance(parent_val, _AstInstance)
                    and node.attr in parent_val.attrs
                ):
                    return True, parent_val.attrs[node.attr]
            cls_name: str | None = None
            if isinstance(node.value, ast.Name):
                cls_name = node.value.id
            elif isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name):
                cls_name = node.value.func.id
            if cls_name is None:
                return False, None
            cls_ns = env.get(f"__cls__:{cls_name}")
            if isinstance(cls_ns, dict) and node.attr in cls_ns:
                return True, cls_ns[node.attr]
            return False, None

        def _sync_eval_env(target_env: dict[str, Any], eval_env: dict[str, Any]) -> None:
            for k, v in eval_env.items():
                if not k.startswith(("__fn_", "__ifexp_")):
                    target_env[k] = v

        def _resolve_container_chain(
            target_node: ast.AST,
            env: dict[str, Any],
            eval_env: dict[str, Any],
        ) -> tuple[bool, str | None, list[tuple[Any, Any]], Any]:
            steps: list[ast.AST] = []
            cur: ast.AST = target_node
            while isinstance(cur, ast.Subscript) and len(steps) < 16:
                if isinstance(cur.slice, ast.Slice):
                    return False, None, [], None
                steps.append(cur.slice)
                cur = cur.value
            if not isinstance(cur, ast.Name):
                return False, None, [], None
            root_name = cur.id
            if root_name not in env:
                return False, None, [], None
            steps.reverse()
            curr_val: Any = env[root_name]
            trail: list[tuple[Any, Any]] = []
            for slice_node in steps:
                if isinstance(curr_val, dict):
                    key: Any = _eval_str(slice_node, eval_env)
                    if key is None:
                        key = _eval_int(slice_node, eval_env)
                    if key is None or key not in curr_val:
                        return False, None, [], None
                    trail.append((curr_val, key))
                    curr_val = curr_val[key]
                elif isinstance(curr_val, (tuple, list)):
                    idx = _eval_int(slice_node, eval_env)
                    if idx is None or not (-len(curr_val) <= idx < len(curr_val)):
                        return False, None, [], None
                    norm_idx = idx if idx >= 0 else len(curr_val) + idx
                    trail.append((curr_val, norm_idx))
                    curr_val = curr_val[norm_idx]
                else:
                    return False, None, [], None
            return True, root_name, trail, curr_val

        def _commit_container_chain(
            env: dict[str, Any],
            root_name: str,
            trail: list[tuple[Any, Any]],
            new_leaf: Any,
        ) -> None:
            updated_val = new_leaf
            for parent_container, norm_key in reversed(trail):
                if isinstance(parent_container, dict):
                    new_parent = dict(parent_container)
                    new_parent[norm_key] = updated_val
                    updated_val = new_parent
                elif isinstance(parent_container, (tuple, list)):
                    new_parent_list = list(parent_container)
                    new_parent_list[norm_key] = updated_val
                    updated_val = tuple(new_parent_list)
            env[root_name] = updated_val

        def _eval_pop_value(
            node: ast.Call,
            env: dict[str, Any],
            default_eval_fn: Any,
        ) -> tuple[bool, Any, Any]:
            if (
                not isinstance(node.func, ast.Attribute)
                or node.func.attr != "pop"
                or node.keywords
                or any(isinstance(a, ast.Starred) for a in node.args)
            ):
                return False, None, None

            target_node = node.func.value
            if len(node.args) in (0, 1):
                seq_target = _eval_seq(target_node, env)
                if seq_target is not None and seq_target:
                    pop_idx = -1 if len(node.args) == 0 else _eval_int(node.args[0], env)
                    if pop_idx is not None:
                        norm_idx = pop_idx if pop_idx >= 0 else len(seq_target) + pop_idx
                        if 0 <= norm_idx < len(seq_target):
                            elem = seq_target[norm_idx]

                            def _commit_seq() -> None:
                                ok, root_name, trail, leaf = _resolve_container_chain(
                                    target_node, env, env
                                )
                                if (
                                    ok
                                    and root_name is not None
                                    and isinstance(leaf, (tuple, list))
                                    and 0 <= norm_idx < len(leaf)
                                ):
                                    lst = list(leaf)
                                    lst.pop(norm_idx)
                                    _commit_container_chain(env, root_name, trail, tuple(lst))

                            return True, elem, _commit_seq

            if len(node.args) == 0:
                set_target = _eval_set(target_node, env)
                if set_target is not None and len(set_target) == 1:
                    elem = next(iter(set_target))

                    def _commit_set() -> None:
                        ok, root_name, trail, leaf = _resolve_container_chain(
                            target_node, env, env
                        )
                        if (
                            ok
                            and root_name is not None
                            and isinstance(leaf, set)
                            and len(leaf) == 1
                        ):
                            upd = set(leaf)
                            upd.pop()
                            _commit_container_chain(env, root_name, trail, upd)

                    return True, elem, _commit_set

            if len(node.args) in (1, 2):
                dict_target = _eval_dict(target_node, env)
                if dict_target is not None:
                    key_val: Any = _eval_str(node.args[0], env)
                    if key_val is None:
                        key_val = _eval_int(node.args[0], env)
                    if key_val is not None:
                        if key_val in dict_target:
                            elem = dict_target[key_val]

                            def _commit_dict() -> None:
                                ok, root_name, trail, leaf = _resolve_container_chain(
                                    target_node, env, env
                                )
                                if (
                                    ok
                                    and root_name is not None
                                    and isinstance(leaf, dict)
                                    and key_val in leaf
                                ):
                                    upd = dict(leaf)
                                    upd.pop(key_val, None)
                                    _commit_container_chain(env, root_name, trail, upd)

                            return True, elem, _commit_dict
                        if len(node.args) == 2:
                            ok_def, def_val = default_eval_fn(node.args[1], env)
                            if ok_def:
                                return True, def_val, None
            return False, None, None

        def _eval_int(
            node: ast.AST, env: dict[str, Any] | None = None
        ) -> int | None:
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, int)
                and not isinstance(node.value, bool)
            ):
                return node.value
            if env is not None and isinstance(node, ast.Name) and node.id in env:
                val = env[node.id]
                if isinstance(val, int) and not isinstance(val, bool):
                    return val
            if isinstance(node, ast.Attribute):
                found, attr_val = _resolve_class_attr(node, env)
                if found and isinstance(attr_val, int) and not isinstance(attr_val, bool):
                    return attr_val
            if isinstance(node, ast.Subscript):
                eff_env = env if env is not None else {}
                mapping = _eval_dict(node.value, eff_env)
                if mapping is not None:
                    key: Any = _eval_str(node.slice, eff_env)
                    if key is None:
                        key = _eval_int(node.slice, eff_env)
                    if key is not None and key in mapping:
                        m_val = mapping[key]
                        return m_val if isinstance(m_val, int) and not isinstance(m_val, bool) else None
                    return None
                seq_val = _eval_seq(node.value, eff_env)
                bytes_val = _eval_bytes(node.value, eff_env) if seq_val is None else None
                target_seq = seq_val if seq_val is not None else bytes_val
                if target_seq is not None:
                    idx = _eval_int(node.slice, eff_env)
                    if idx is not None:
                        try:
                            elem = target_seq[idx]
                            return elem if isinstance(elem, int) and not isinstance(elem, bool) else None
                        except IndexError:
                            return None
                return None
            if isinstance(node, ast.UnaryOp):
                inner = _eval_int(node.operand, env)
                if inner is not None:
                    if isinstance(node.op, ast.USub):
                        return -inner
                    if isinstance(node.op, ast.UAdd):
                        return +inner
                    if isinstance(node.op, ast.Invert):
                        return ~inner
                return None
            if isinstance(node, ast.BinOp):
                left = _eval_int(node.left, env)
                right = _eval_int(node.right, env)
                if left is not None and right is not None:
                    if isinstance(node.op, ast.Add):
                        return left + right
                    if isinstance(node.op, ast.Sub):
                        return left - right
                    if isinstance(node.op, ast.Mult):
                        if abs(left) <= 1_000_000 and abs(right) <= 1_000_000:
                            return left * right
                        return None
                    if isinstance(node.op, ast.FloorDiv) and right != 0:
                        return left // right
                    if isinstance(node.op, ast.Mod) and right != 0:
                        return left % right
                    if isinstance(node.op, ast.BitOr):
                        return left | right
                    if isinstance(node.op, ast.BitXor):
                        return left ^ right
                    if isinstance(node.op, ast.BitAnd):
                        return left & right
                    if isinstance(node.op, ast.LShift) and 0 <= right <= 64:
                        return left << right
                    if isinstance(node.op, ast.RShift) and 0 <= right <= 64:
                        return left >> right
                    if isinstance(node.op, ast.Pow) and 0 <= right <= 32 and abs(left) <= 1024:
                        return left ** right
                return None
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "ord"
                and len(node.args) == 1
                and not node.keywords
            ):
                s_val = _eval_str(node.args[0], env if env is not None else {})
                if s_val is not None and len(s_val) == 1:
                    return ord(s_val)
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "int"
                and not node.keywords
                and len(node.args) in (1, 2)
            ):
                eff_env = env if env is not None else {}
                if len(node.args) == 1:
                    s_val = _eval_str(node.args[0], eff_env)
                    if s_val is not None and len(s_val) <= 64:
                        try:
                            return int(s_val)
                        except ValueError:
                            return None
                    return _eval_int(node.args[0], env)
                s_val = _eval_str(node.args[0], eff_env)
                base_val = _eval_int(node.args[1], env)
                if (
                    s_val is not None
                    and len(s_val) <= 64
                    and base_val is not None
                    and (base_val == 0 or 2 <= base_val <= 36)
                ):
                    try:
                        return int(s_val, base_val)
                    except ValueError:
                        return None
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "pop"
                and env is not None
            ):
                found_p, pop_val, commit_fn = _eval_pop_value(
                    node,
                    env,
                    lambda n, e: ((v := _eval_int(n, e)) is not None, v),
                )
                if found_p and isinstance(pop_val, int) and not isinstance(pop_val, bool):
                    if callable(commit_fn):
                        commit_fn()
                    return pop_val
            fn_eval = env.get("__fn_eval__") if env is not None else None
            if callable(fn_eval) and isinstance(node, ast.Call):
                found_fn, fn_val = fn_eval(node, env if env is not None else {})
                if found_fn and isinstance(fn_val, int) and not isinstance(fn_val, bool):
                    return fn_val
            return None

        def _eval_bool(node: ast.AST, env: dict[str, Any]) -> bool | None:
            if isinstance(node, ast.Constant) and isinstance(
                node.value, (bool, int, float, str, bytes, type(None))
            ):
                return bool(node.value)
            if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
                inner = _eval_bool(node.operand, env)
                if inner is not None:
                    return not inner
                s_inner = _eval_str(node.operand, env)
                return (not s_inner) if s_inner is not None else None
            if isinstance(node, ast.Compare) and len(node.ops) == 1 and len(node.comparators) == 1:
                left_s = _eval_str(node.left, env)
                op = node.ops[0]
                right_node = node.comparators[0]
                if left_s is not None and isinstance(op, (ast.Eq, ast.NotEq)):
                    right_s = _eval_str(right_node, env)
                    if right_s is not None:
                        return left_s == right_s if isinstance(op, ast.Eq) else left_s != right_s
                if left_s is not None and isinstance(op, (ast.In, ast.NotIn)):
                    right_seq = _eval_seq(right_node, env)
                    if right_seq is not None:
                        return (left_s in right_seq) if isinstance(op, ast.In) else (left_s not in right_seq)
                    right_set = _eval_set(right_node, env)
                    if right_set is not None:
                        return (left_s in right_set) if isinstance(op, ast.In) else (left_s not in right_set)
                    right_s = _eval_str(right_node, env)
                    if right_s is not None:
                        return (left_s in right_s) if isinstance(op, ast.In) else (left_s not in right_s)
                left_i = _eval_int(node.left, env)
                if left_i is not None:
                    if isinstance(op, (ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE)):
                        right_i = _eval_int(right_node, env)
                        if right_i is not None:
                            if isinstance(op, ast.Eq):
                                return left_i == right_i
                            if isinstance(op, ast.NotEq):
                                return left_i != right_i
                            if isinstance(op, ast.Lt):
                                return left_i < right_i
                            if isinstance(op, ast.LtE):
                                return left_i <= right_i
                            if isinstance(op, ast.Gt):
                                return left_i > right_i
                            if isinstance(op, ast.GtE):
                                return left_i >= right_i
                    if isinstance(op, (ast.In, ast.NotIn)):
                        right_seq = _eval_seq(right_node, env)
                        if right_seq is not None:
                            return (left_i in right_seq) if isinstance(op, ast.In) else (left_i not in right_seq)
                        right_b = _eval_bytes(right_node, env)
                        if right_b is not None:
                            return (left_i in right_b) if isinstance(op, ast.In) else (left_i not in right_b)
            return None

        def _eval_dict(node: ast.AST, env: dict[str, Any]) -> dict[Any, Any] | None:
            if isinstance(node, ast.Dict):
                mapping: dict[Any, Any] = {}
                for k_node, v_node in zip(node.keys, node.values):
                    if k_node is None:
                        other = _eval_dict(v_node, env)
                        if other is None:
                            return None
                        mapping.update(other)
                        continue
                    k_val: Any = _eval_str(k_node, env)
                    if k_val is None:
                        k_val = _eval_int(k_node, env)
                    if k_val is None:
                        return None
                    v_found, v_val = _eval_seq_item(v_node, env)
                    if not v_found:
                        return None
                    mapping[k_val] = v_val
                return mapping
            if isinstance(node, ast.DictComp):
                if not node.generators:
                    return None

                def _eval_dict_comp(
                    gen_idx: int, comp_env: dict[str, Any], acc: dict[Any, Any]
                ) -> bool:
                    if len(acc) > 256:
                        return False
                    if gen_idx == len(node.generators):
                        k_val: Any = _eval_str(node.key, comp_env)
                        if k_val is None:
                            k_val = _eval_int(node.key, comp_env)
                        if k_val is None:
                            return False
                        v_found, v_val = _eval_seq_item(node.value, comp_env)
                        if not v_found:
                            return False
                        acc[k_val] = v_val
                        return len(acc) <= 256
                    comp = node.generators[gen_idx]
                    if comp.is_async:
                        return False
                    iter_seq: tuple[Any, ...] | None = _eval_seq(comp.iter, comp_env)
                    if iter_seq is None:
                        iter_str = _eval_str(comp.iter, comp_env)
                        if iter_str is not None:
                            iter_seq = tuple(iter_str)
                        else:
                            iter_bytes = _eval_bytes(comp.iter, comp_env)
                            if iter_bytes is not None and len(iter_bytes) <= 256:
                                iter_seq = tuple(iter_bytes)
                            else:
                                return False
                    for item in iter_seq:
                        next_env = dict(comp_env)
                        if not _bind_comp_target(comp.target, item, next_env):
                            return False
                        keep = True
                        for if_node in comp.ifs:
                            cond_val = _eval_bool(if_node, next_env)
                            if cond_val is None:
                                return False
                            if not cond_val:
                                keep = False
                                break
                        if keep and not _eval_dict_comp(gen_idx + 1, next_env, acc):
                            return False
                        bound_t = {n.id for n in ast.walk(comp.target) if isinstance(n, ast.Name)}
                        for k, v in next_env.items():
                            if k not in bound_t and not k.startswith(("__fn_", "__ifexp_")):
                                comp_env[k] = v
                    return True

                comp_map: dict[Any, Any] = {}
                comp_root = dict(env)
                if _eval_dict_comp(0, comp_root, comp_map):
                    all_bound = {
                        n.id
                        for g in node.generators
                        for n in ast.walk(g.target)
                        if isinstance(n, ast.Name)
                    }
                    for k, v in comp_root.items():
                        if k not in all_bound and not k.startswith(("__fn_", "__ifexp_")):
                            env[k] = v
                    return comp_map
                return None
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "dict"
                and len(node.args) == 0
                and not node.keywords
            ):
                return {}
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "dict"
                and len(node.args) == 1
                and not node.keywords
            ):
                other = _eval_dict(node.args[0], env)
                if other is not None:
                    return dict(other)
                pairs = _eval_seq(node.args[0], env)
                if pairs is not None and len(pairs) <= 256:
                    built: dict[Any, Any] = {}
                    for pair in pairs:
                        if (
                            not isinstance(pair, (tuple, list))
                            or len(pair) != 2
                            or isinstance(pair[0], bool)
                            or not isinstance(pair[0], (str, int))
                        ):
                            return None
                        built[pair[0]] = pair[1]
                    return built
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
                left_d = _eval_dict(node.left, env)
                right_d = _eval_dict(node.right, env)
                if left_d is not None and right_d is not None and len(left_d) + len(right_d) <= 512:
                    merged_d = dict(left_d)
                    merged_d.update(right_d)
                    if len(merged_d) <= 256:
                        return merged_d
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "copy"
                and not node.keywords
            ):
                if (
                    isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "dict"
                    and len(node.args) == 1
                ):
                    other = _eval_dict(node.args[0], env)
                    if other is not None:
                        return dict(other)
                elif not node.args:
                    other = _eval_dict(node.func.value, env)
                    if other is not None:
                        return dict(other)
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "pop"
            ):
                found_p, pop_val, commit_fn = _eval_pop_value(
                    node,
                    env,
                    lambda n, e: ((v := _eval_dict(n, e)) is not None, v),
                )
                if found_p and isinstance(pop_val, dict):
                    if callable(commit_fn):
                        commit_fn()
                    return pop_val
            if isinstance(node, ast.Subscript):
                mapping = _eval_dict(node.value, env)
                if mapping is not None:
                    key: Any = _eval_str(node.slice, env)
                    if key is None:
                        key = _eval_int(node.slice, env)
                    if key is not None and key in mapping:
                        val = mapping[key]
                        return val if isinstance(val, dict) else None
                    return None
                base_seq = _eval_seq(node.value, env)
                if base_seq is not None and not isinstance(node.slice, ast.Slice):
                    idx = _eval_int(node.slice, env)
                    if idx is not None and -len(base_seq) <= idx < len(base_seq):
                        val = base_seq[idx]
                        return val if isinstance(val, dict) else None
                return None
            if isinstance(node, ast.Name) and node.id in env:
                val = env[node.id]
                return val if isinstance(val, dict) else None
            if isinstance(node, ast.NamedExpr):
                d = _eval_dict(node.value, env)
                if d is not None:
                    env[node.target.id] = d
                return d
            fn_eval = env.get("__fn_eval__") if env is not None else None
            if callable(fn_eval) and isinstance(node, ast.Call):
                found_fn, fn_val = fn_eval(node, env)
                if found_fn and isinstance(fn_val, dict):
                    return fn_val
            return None

        def _eval_set(node: ast.AST, env: dict[str, Any]) -> set[Any] | None:
            if isinstance(node, ast.Set):
                out_set: set[Any] = set()
                for elt in node.elts:
                    if isinstance(elt, ast.Starred):
                        starred_seq = _eval_seq(elt.value, env)
                        if starred_seq is None:
                            starred_set = _eval_set(elt.value, env)
                            if starred_set is not None and len(starred_set) <= 256:
                                starred_seq = tuple(starred_set)
                            else:
                                starred_str = _eval_str(elt.value, env)
                                if starred_str is not None and len(starred_str) <= 256:
                                    starred_seq = tuple(starred_str)
                                else:
                                    starred_bytes = _eval_bytes(elt.value, env)
                                    if starred_bytes is not None and len(starred_bytes) <= 256:
                                        starred_seq = tuple(starred_bytes)
                                    else:
                                        return None
                        for item in starred_seq:
                            try:
                                out_set.add(item)
                            except TypeError:
                                return None
                            if len(out_set) > 256:
                                return None
                        continue
                    v_found, v_val = _eval_seq_item(elt, env)
                    if not v_found:
                        return None
                    try:
                        out_set.add(v_val)
                    except TypeError:
                        return None
                    if len(out_set) > 256:
                        return None
                return out_set
            if isinstance(node, ast.SetComp):
                if not node.generators:
                    return None

                def _eval_set_comp(
                    gen_idx: int, comp_env: dict[str, Any], acc: set[Any]
                ) -> bool:
                    if len(acc) > 256:
                        return False
                    if gen_idx == len(node.generators):
                        v_found, v_val = _eval_seq_item(node.elt, comp_env)
                        if not v_found:
                            return False
                        try:
                            acc.add(v_val)
                        except TypeError:
                            return False
                        return len(acc) <= 256
                    comp = node.generators[gen_idx]
                    if comp.is_async:
                        return False
                    iter_seq: tuple[Any, ...] | None = _eval_seq(comp.iter, comp_env)
                    if iter_seq is None:
                        iter_set = _eval_set(comp.iter, comp_env)
                        if iter_set is not None and len(iter_set) <= 1:
                            iter_seq = tuple(iter_set)
                        else:
                            iter_str = _eval_str(comp.iter, comp_env)
                            if iter_str is not None:
                                iter_seq = tuple(iter_str)
                            else:
                                iter_bytes = _eval_bytes(comp.iter, comp_env)
                                if iter_bytes is not None and len(iter_bytes) <= 256:
                                    iter_seq = tuple(iter_bytes)
                                else:
                                    return False
                    for item in iter_seq:
                        next_env = dict(comp_env)
                        if not _bind_comp_target(comp.target, item, next_env):
                            return False
                        keep = True
                        for if_node in comp.ifs:
                            cond_val = _eval_bool(if_node, next_env)
                            if cond_val is None:
                                return False
                            if not cond_val:
                                keep = False
                                break
                        if keep and not _eval_set_comp(gen_idx + 1, next_env, acc):
                            return False
                        bound_t = {n.id for n in ast.walk(comp.target) if isinstance(n, ast.Name)}
                        for k, v in next_env.items():
                            if k not in bound_t and not k.startswith(("__fn_", "__ifexp_")):
                                comp_env[k] = v
                    return True

                comp_set: set[Any] = set()
                comp_root = dict(env)
                if _eval_set_comp(0, comp_root, comp_set):
                    all_bound = {
                        n.id
                        for g in node.generators
                        for n in ast.walk(g.target)
                        if isinstance(n, ast.Name)
                    }
                    for k, v in comp_root.items():
                        if k not in all_bound and not k.startswith(("__fn_", "__ifexp_")):
                            env[k] = v
                    return comp_set
                return None
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "set"
                and len(node.args) == 0
                and not node.keywords
            ):
                return set()
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "set"
                and len(node.args) == 1
                and not node.keywords
            ):
                other_set = _eval_set(node.args[0], env)
                if other_set is not None:
                    return set(other_set)
                seq_val = _eval_seq(node.args[0], env)
                if seq_val is not None and len(seq_val) <= 256:
                    try:
                        return set(seq_val)
                    except TypeError:
                        return None
                str_val = _eval_str(node.args[0], env)
                if str_val is not None and len(str_val) <= 256:
                    return set(str_val)
                bytes_val = _eval_bytes(node.args[0], env)
                if bytes_val is not None and len(bytes_val) <= 256:
                    return set(bytes_val)
            if isinstance(node, ast.BinOp) and isinstance(
                node.op, (ast.BitOr, ast.BitAnd, ast.Sub, ast.BitXor)
            ):
                left_s = _eval_set(node.left, env)
                right_s = _eval_set(node.right, env)
                if left_s is not None and right_s is not None and len(left_s) + len(right_s) <= 512:
                    if isinstance(node.op, ast.BitOr):
                        res_s = left_s | right_s
                    elif isinstance(node.op, ast.BitAnd):
                        res_s = left_s & right_s
                    elif isinstance(node.op, ast.Sub):
                        res_s = left_s - right_s
                    else:
                        res_s = left_s ^ right_s
                    if len(res_s) <= 256:
                        return res_s
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "copy"
                and not node.keywords
            ):
                if (
                    isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "set"
                    and len(node.args) == 1
                ):
                    other_s = _eval_set(node.args[0], env)
                    if other_s is not None:
                        return set(other_s)
                elif not node.args:
                    other_s = _eval_set(node.func.value, env)
                    if other_s is not None:
                        return set(other_s)
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "pop"
            ):
                found_p, pop_val, commit_fn = _eval_pop_value(
                    node,
                    env,
                    lambda n, e: ((v := _eval_set(n, e)) is not None, v),
                )
                if found_p and isinstance(pop_val, set):
                    if callable(commit_fn):
                        commit_fn()
                    return set(pop_val)
            if isinstance(node, ast.Subscript):
                mapping = _eval_dict(node.value, env)
                if mapping is not None:
                    key: Any = _eval_str(node.slice, env)
                    if key is None:
                        key = _eval_int(node.slice, env)
                    if key is not None and key in mapping:
                        val = mapping[key]
                        return set(val) if isinstance(val, set) else None
                    return None
                base_seq = _eval_seq(node.value, env)
                if base_seq is not None and not isinstance(node.slice, ast.Slice):
                    idx = _eval_int(node.slice, env)
                    if idx is not None and -len(base_seq) <= idx < len(base_seq):
                        val = base_seq[idx]
                        return set(val) if isinstance(val, set) else None
                return None
            if isinstance(node, ast.Name) and node.id in env:
                val = env[node.id]
                return set(val) if isinstance(val, set) else None
            if isinstance(node, ast.NamedExpr):
                s_val = _eval_set(node.value, env)
                if s_val is not None:
                    env[node.target.id] = set(s_val)
                return s_val
            if isinstance(node, ast.Attribute):
                found, attr_val = _resolve_class_attr(node, env)
                if found and isinstance(attr_val, set):
                    return set(attr_val)
            if isinstance(node, ast.IfExp):
                overrides = env.get("__ifexp_overrides__")
                if isinstance(overrides, dict) and id(node) in overrides:
                    chosen = node.body if overrides[id(node)] else node.orelse
                    return _eval_set(chosen, env)
                cond = _eval_bool(node.test, env)
                if cond is True:
                    return _eval_set(node.body, env)
                if cond is False:
                    return _eval_set(node.orelse, env)
                body_val = _eval_set(node.body, dict(env))
                else_val = _eval_set(node.orelse, dict(env))
                if body_val is not None and body_val == else_val:
                    return body_val
                return None
            fn_eval = env.get("__fn_eval__") if env is not None else None
            if callable(fn_eval) and isinstance(node, ast.Call):
                found_fn, fn_val = fn_eval(node, env)
                if found_fn and isinstance(fn_val, set):
                    return set(fn_val)
            return None

        def _eval_bytes(node: ast.AST, env: dict[str, Any]) -> bytes | None:
            if isinstance(node, ast.Constant) and isinstance(node.value, bytes):
                return node.value
            if isinstance(node, ast.Name) and node.id in env:
                val = env[node.id]
                return val if isinstance(val, bytes) else None
            if isinstance(node, ast.NamedExpr):
                b_val = _eval_bytes(node.value, env)
                if b_val is not None:
                    env[node.target.id] = b_val
                return b_val
            if isinstance(node, ast.Subscript):
                mapping = _eval_dict(node.value, env)
                if mapping is not None:
                    key: Any = _eval_str(node.slice, env)
                    if key is None:
                        key = _eval_int(node.slice, env)
                    if key is not None and key in mapping:
                        val = mapping[key]
                        return val if isinstance(val, bytes) else None
                    return None
                base_bytes = _eval_bytes(node.value, env)
                if base_bytes is not None and isinstance(node.slice, ast.Slice):
                    low = (
                        _eval_int(node.slice.lower, env)
                        if node.slice.lower is not None
                        else None
                    )
                    up = (
                        _eval_int(node.slice.upper, env)
                        if node.slice.upper is not None
                        else None
                    )
                    stp = (
                        _eval_int(node.slice.step, env)
                        if node.slice.step is not None
                        else None
                    )
                    if (
                        (node.slice.lower is None or low is not None)
                        and (node.slice.upper is None or up is not None)
                        and (node.slice.step is None or (stp is not None and stp != 0))
                    ):
                        return base_bytes[low:up:stp]
                return None
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get"
                and not node.keywords
                and len(node.args) in (1, 2)
            ):
                mapping = _eval_dict(node.func.value, env)
                if mapping is not None:
                    key_val: Any = _eval_str(node.args[0], env)
                    if key_val is None:
                        key_val = _eval_int(node.args[0], env)
                    if key_val is not None:
                        if key_val in mapping:
                            found = mapping[key_val]
                            return found if isinstance(found, bytes) else None
                        if len(node.args) == 2:
                            return _eval_bytes(node.args[1], env)
                        return None
            if isinstance(node, ast.IfExp):
                overrides = env.get("__ifexp_overrides__")
                if isinstance(overrides, dict) and id(node) in overrides:
                    chosen = node.body if overrides[id(node)] else node.orelse
                    return _eval_bytes(chosen, env)
                cond = _eval_bool(node.test, env)
                if cond is True:
                    return _eval_bytes(node.body, env)
                if cond is False:
                    return _eval_bytes(node.orelse, env)
                body_val = _eval_bytes(node.body, dict(env))
                else_val = _eval_bytes(node.orelse, dict(env))
                if body_val is not None and body_val == else_val:
                    return body_val
                return None
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
                left = _eval_bytes(node.left, env)
                right = _eval_bytes(node.right, env)
                if left is not None and right is not None:
                    return left + right
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
                left_b = _eval_bytes(node.left, env)
                if left_b is not None:
                    right_i = _eval_int(node.right, env)
                    if right_i is not None and 0 <= right_i <= 64 and len(left_b) * right_i <= 65536:
                        return left_b * right_i
                    return None
                right_b = _eval_bytes(node.right, env)
                if right_b is not None:
                    left_i = _eval_int(node.left, env)
                    if left_i is not None and 0 <= left_i <= 64 and len(right_b) * left_i <= 65536:
                        return left_i * right_b
                    return None
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
                template_b = _eval_bytes(node.left, env)
                if (
                    template_b is None
                    or len(template_b) > 8192
                    or re.search(rb"%[^a-zA-Z%]*\d{5,}", template_b)
                ):
                    return None

                def _eval_pct_bytes_val(v_node: ast.AST) -> tuple[bool, Any]:
                    bv = _eval_bytes(v_node, env)
                    if bv is not None:
                        return True, bv
                    iv = _eval_int(v_node, env)
                    if iv is not None:
                        return True, iv
                    sv = _eval_str(v_node, env)
                    if sv is not None:
                        return True, sv
                    if isinstance(v_node, ast.Constant) and isinstance(
                        v_node.value, (bool, float, type(None))
                    ):
                        return True, v_node.value
                    return False, None

                if isinstance(node.right, ast.Tuple):
                    items_b: list[Any] = []
                    for elt in node.right.elts:
                        ok_v, item_v = _eval_pct_bytes_val(elt)
                        if not ok_v:
                            return None
                        items_b.append(item_v)
                    try:
                        out_b = template_b % tuple(items_b)
                        return out_b if len(out_b) <= 65536 else None
                    except Exception:
                        return None
                if isinstance(node.right, ast.Dict):
                    mapping_b: dict[bytes, Any] = {}
                    for k_node, v_node in zip(node.right.keys, node.right.values):
                        if k_node is None:
                            return None
                        k_val_b = _eval_bytes(k_node, env)
                        ok_v, v_val_b = _eval_pct_bytes_val(v_node)
                        if k_val_b is None or not ok_v:
                            return None
                        mapping_b[k_val_b] = v_val_b
                    try:
                        out_b = template_b % mapping_b
                        return out_b if len(out_b) <= 65536 else None
                    except Exception:
                        return None
                ok_r, right_v = _eval_pct_bytes_val(node.right)
                if ok_r:
                    try:
                        out_b = template_b % right_v
                        return out_b if len(out_b) <= 65536 else None
                    except Exception:
                        return None
                return None
            if isinstance(node, ast.Attribute):
                found, attr_val = _resolve_class_attr(node, env)
                if found and isinstance(attr_val, bytes):
                    return attr_val
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in ("bytes", "bytearray")
                and node.func.attr == "fromhex"
                and len(node.args) == 1
                and not node.keywords
            ):
                hex_str = _eval_str(node.args[0], env)
                if hex_str is not None:
                    try:
                        return bytes.fromhex(hex_str)
                    except ValueError:
                        return None
            if isinstance(node, ast.Call) and (
                (
                    isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "base64"
                    and node.func.attr
                    in (
                        "b64decode",
                        "urlsafe_b64decode",
                        "standard_b64decode",
                        "b16decode",
                        "b32decode",
                        "b32hexdecode",
                        "b85decode",
                        "a85decode",
                    )
                )
                or (
                    isinstance(node.func, ast.Name)
                    and node.func.id
                    in (
                        "b64decode",
                        "urlsafe_b64decode",
                        "standard_b64decode",
                        "b16decode",
                        "b32decode",
                        "b32hexdecode",
                        "b85decode",
                        "a85decode",
                    )
                )
            ):
                if len(node.args) <= 4 and not any(isinstance(a, ast.Starred) for a in node.args):
                    def _eval_b64_arg(a_node: ast.AST) -> tuple[bool, Any]:
                        if isinstance(a_node, ast.Constant) and a_node.value is None:
                            return True, None
                        if isinstance(a_node, ast.Constant) and isinstance(a_node.value, bool):
                            return True, a_node.value
                        s_v = _eval_str(a_node, env)
                        if s_v is not None and len(s_v) <= 8192:
                            return True, s_v
                        b_v = _eval_bytes(a_node, env)
                        if b_v is not None and len(b_v) <= 8192:
                            return True, b_v
                        bool_v = _eval_bool(a_node, env)
                        if bool_v is not None:
                            return True, bool_v
                        return False, None

                    pos_b64: list[Any] = []
                    b64_ok = True
                    for arg in node.args:
                        ok_a, val_a = _eval_b64_arg(arg)
                        if not ok_a:
                            b64_ok = False
                            break
                        pos_b64.append(val_a)
                    kw_b64: dict[str, Any] = {}
                    if b64_ok:
                        for kw in node.keywords:
                            if kw.arg is None or kw.arg in kw_b64:
                                b64_ok = False
                                break
                            ok_k, val_k = _eval_b64_arg(kw.value)
                            if not ok_k:
                                b64_ok = False
                                break
                            kw_b64[kw.arg] = val_k
                    if b64_ok:
                        decoder_name = (
                            node.func.attr
                            if isinstance(node.func, ast.Attribute)
                            else node.func.id
                        )
                        decoder = getattr(base64, decoder_name, None)
                        if decoder is not None:
                            try:
                                decoded = decoder(*pos_b64, **kw_b64)
                                if isinstance(decoded, bytes) and len(decoded) <= 65536:
                                    return decoded
                            except (ValueError, TypeError, binascii.Error, OverflowError):
                                return None
            if isinstance(node, ast.Call) and (
                (
                    isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "binascii"
                    and node.func.attr in ("unhexlify", "a2b_hex", "a2b_base64")
                )
                or (
                    isinstance(node.func, ast.Name)
                    and node.func.id in ("unhexlify", "a2b_hex", "a2b_base64")
                )
            ):
                bin_name = (
                    node.func.attr
                    if isinstance(node.func, ast.Attribute)
                    else node.func.id
                )
                if (
                    len(node.args) == 1
                    and not isinstance(node.args[0], ast.Starred)
                    and (
                        not node.keywords
                        or (
                            bin_name == "a2b_base64"
                            and len(node.keywords) == 1
                            and node.keywords[0].arg == "strict_mode"
                        )
                    )
                ):
                    raw_bin: str | bytes | None = _eval_str(node.args[0], env)
                    if raw_bin is None:
                        raw_bin = _eval_bytes(node.args[0], env)
                    if raw_bin is not None and len(raw_bin) <= 8192:
                        bin_fn = getattr(binascii, bin_name, None)
                        if bin_fn is not None:
                            try:
                                if node.keywords:
                                    strict_v = _eval_bool(node.keywords[0].value, env)
                                    if strict_v is None:
                                        return None
                                    decoded_bin = bin_fn(raw_bin, strict_mode=strict_v)
                                else:
                                    decoded_bin = bin_fn(raw_bin)
                                if isinstance(decoded_bin, bytes) and len(decoded_bin) <= 65536:
                                    return decoded_bin
                            except (ValueError, TypeError, binascii.Error):
                                return None
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "codecs"
                and node.func.attr == "decode"
                and len(node.args) <= 3
            ):
                c_pos: list[ast.AST] = list(node.args)
                c_kw: dict[str, ast.AST] = {}
                c_ok = not any(isinstance(a, ast.Starred) for a in c_pos)
                for kw in node.keywords:
                    if kw.arg not in ("obj", "encoding", "errors") or kw.arg in c_kw:
                        c_ok = False
                        break
                    c_kw[kw.arg] = kw.value
                if c_ok:
                    obj_node = c_pos[0] if len(c_pos) >= 1 else c_kw.get("obj")
                    enc_node = c_pos[1] if len(c_pos) >= 2 else c_kw.get("encoding")
                    err_node = c_pos[2] if len(c_pos) >= 3 else c_kw.get("errors")
                    if (
                        obj_node is not None
                        and not (len(c_pos) >= 1 and "obj" in c_kw)
                        and not (len(c_pos) >= 2 and "encoding" in c_kw)
                        and not (len(c_pos) >= 3 and "errors" in c_kw)
                    ):
                        raw_obj: str | bytes | None = _eval_bytes(obj_node, env)
                        if raw_obj is None:
                            raw_obj = _eval_str(obj_node, env)
                        enc_val = _eval_str(enc_node, env) if enc_node is not None else "utf-8"
                        err_val = _eval_str(err_node, env) if err_node is not None else "strict"
                        if (
                            raw_obj is not None
                            and len(raw_obj) <= 8192
                            and enc_val is not None
                            and err_val is not None
                        ):
                            try:
                                dec_out = codecs.decode(raw_obj, enc_val, err_val)
                                return dec_out if isinstance(dec_out, bytes) else None
                            except Exception:
                                return None
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in ("bytes", "bytearray")
                and len(node.args) == 1
                and not node.keywords
            ):
                if isinstance(node.args[0], (ast.List, ast.Tuple)):
                    if len(node.args[0].elts) <= 4096:
                        byte_vals: list[int] = []
                        for elt in node.args[0].elts:
                            iv = _eval_int(elt, env)
                            if iv is None or not (0 <= iv <= 255):
                                return None
                            byte_vals.append(iv)
                        return bytes(byte_vals)
                    return None
                seq_val = _eval_seq(node.args[0], env)
                if seq_val is not None and len(seq_val) <= 4096:
                    byte_vals = []
                    for item in seq_val:
                        if (
                            isinstance(item, bool)
                            or not isinstance(item, int)
                            or not (0 <= item <= 255)
                        ):
                            return None
                        byte_vals.append(item)
                    return bytes(byte_vals)
                b_arg = _eval_bytes(node.args[0], env)
                if b_arg is not None and len(b_arg) <= 4096:
                    return b_arg
                return None
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in ("bytes", "bytearray")
                and len(node.args) in (2, 3)
                and not node.keywords
            ):
                s_arg = _eval_str(node.args[0], env)
                enc_arg = _eval_str(node.args[1], env)
                err_arg = _eval_str(node.args[2], env) if len(node.args) == 3 else "strict"
                if (
                    s_arg is not None
                    and len(s_arg) <= 8192
                    and enc_arg is not None
                    and err_arg is not None
                ):
                    try:
                        return s_arg.encode(enc_arg, err_arg)
                    except Exception:
                        return None
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "encode"
                and len(node.args) <= 3
            ):
                is_unbound_encode = (
                    isinstance(node.func.value, ast.Name) and node.func.value.id == "str"
                )
                if is_unbound_encode:
                    raw_str = _eval_str(node.args[0], env) if node.args else None
                    rem_enc_args = node.args[1:]
                elif len(node.args) <= 2:
                    raw_str = _eval_str(node.func.value, env)
                    rem_enc_args = node.args
                else:
                    raw_str = None
                    rem_enc_args = []
                if raw_str is not None and len(raw_str) <= 8192:
                    enc_args: list[str] = []
                    enc_ok = True
                    for arg in rem_enc_args:
                        if isinstance(arg, ast.Starred):
                            enc_ok = False
                            break
                        s = _eval_str(arg, env)
                        if s is None:
                            enc_ok = False
                            break
                        enc_args.append(s)
                    enc_kwargs: dict[str, str] = {}
                    for kw in node.keywords:
                        if kw.arg not in ("encoding", "errors") or kw.arg in enc_kwargs:
                            enc_ok = False
                            break
                        s = _eval_str(kw.value, env)
                        if s is None:
                            enc_ok = False
                            break
                        enc_kwargs[kw.arg] = s
                    if enc_ok:
                        try:
                            out_enc = raw_str.encode(*enc_args, **enc_kwargs)
                            return out_enc if len(out_enc) <= 65536 else None
                        except Exception:
                            return None
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "join" and not node.keywords:
                    if (
                        isinstance(node.func.value, ast.Name)
                        and node.func.value.id in ("bytes", "bytearray")
                        and len(node.args) == 2
                    ):
                        sep_b = _eval_bytes(node.args[0], env)
                        seq_b = _eval_seq(node.args[1], env)
                        if (
                            sep_b is not None
                            and len(sep_b) <= 4096
                            and seq_b is not None
                            and len(seq_b) <= 4096
                            and all(isinstance(item, bytes) for item in seq_b)
                            and sum(len(item) for item in seq_b) + len(sep_b) * max(len(seq_b) - 1, 0) <= 65536
                        ):
                            return sep_b.join(seq_b)
                    elif len(node.args) == 1:
                        sep_b = _eval_bytes(node.func.value, env)
                        seq_b = _eval_seq(node.args[0], env)
                        if (
                            sep_b is not None
                            and len(sep_b) <= 4096
                            and seq_b is not None
                            and len(seq_b) <= 4096
                            and all(isinstance(item, bytes) for item in seq_b)
                            and sum(len(item) for item in seq_b) + len(sep_b) * max(len(seq_b) - 1, 0) <= 65536
                        ):
                            return sep_b.join(seq_b)
                if (
                    node.func.attr == "replace"
                    and not node.keywords
                ):
                    if (
                        isinstance(node.func.value, ast.Name)
                        and node.func.value.id in ("bytes", "bytearray")
                        and len(node.args) in (3, 4)
                    ):
                        base_b = _eval_bytes(node.args[0], env)
                        old_b = _eval_bytes(node.args[1], env)
                        new_b = _eval_bytes(node.args[2], env)
                        if (
                            base_b is not None
                            and old_b is not None
                            and new_b is not None
                            and len(base_b) <= 65536
                            and len(new_b) <= 65536
                        ):
                            if len(node.args) == 3:
                                out_b = base_b.replace(old_b, new_b)
                                return out_b if len(out_b) <= 65536 else None
                            cnt_b = _eval_int(node.args[3], env)
                            if cnt_b is not None:
                                out_b = base_b.replace(old_b, new_b, cnt_b)
                                return out_b if len(out_b) <= 65536 else None
                    elif len(node.args) in (2, 3):
                        base_b = _eval_bytes(node.func.value, env)
                        old_b = _eval_bytes(node.args[0], env)
                        new_b = _eval_bytes(node.args[1], env)
                        if (
                            base_b is not None
                            and old_b is not None
                            and new_b is not None
                            and len(base_b) <= 65536
                            and len(new_b) <= 65536
                        ):
                            if len(node.args) == 2:
                                out_b = base_b.replace(old_b, new_b)
                                return out_b if len(out_b) <= 65536 else None
                            cnt_b = _eval_int(node.args[2], env)
                            if cnt_b is not None:
                                out_b = base_b.replace(old_b, new_b, cnt_b)
                                return out_b if len(out_b) <= 65536 else None
                if (
                    node.func.attr in ("strip", "lstrip", "rstrip")
                    and not node.keywords
                ):
                    if (
                        isinstance(node.func.value, ast.Name)
                        and node.func.value.id in ("bytes", "bytearray")
                        and len(node.args) in (1, 2)
                    ):
                        base_b = _eval_bytes(node.args[0], env)
                        if base_b is not None and len(base_b) <= 65536:
                            if len(node.args) == 1 or (
                                isinstance(node.args[1], ast.Constant) and node.args[1].value is None
                            ):
                                return getattr(base_b, node.func.attr)(None)
                            chars_b = _eval_bytes(node.args[1], env)
                            if chars_b is not None and len(chars_b) <= 65536:
                                return getattr(base_b, node.func.attr)(chars_b)
                    elif len(node.args) in (0, 1):
                        base_b = _eval_bytes(node.func.value, env)
                        if base_b is not None and len(base_b) <= 65536:
                            if len(node.args) == 0:
                                return getattr(base_b, node.func.attr)()
                            if isinstance(node.args[0], ast.Constant) and node.args[0].value is None:
                                return getattr(base_b, node.func.attr)(None)
                            chars_b = _eval_bytes(node.args[0], env)
                            if chars_b is not None and len(chars_b) <= 65536:
                                return getattr(base_b, node.func.attr)(chars_b)
                if (
                    node.func.attr in ("removeprefix", "removesuffix")
                    and not node.keywords
                ):
                    if (
                        isinstance(node.func.value, ast.Name)
                        and node.func.value.id in ("bytes", "bytearray")
                        and len(node.args) == 2
                    ):
                        base_b = _eval_bytes(node.args[0], env)
                        affix_b = _eval_bytes(node.args[1], env)
                    elif len(node.args) == 1:
                        base_b = _eval_bytes(node.func.value, env)
                        affix_b = _eval_bytes(node.args[0], env)
                    else:
                        base_b = None
                        affix_b = None
                    if (
                        base_b is not None
                        and affix_b is not None
                        and len(base_b) <= 65536
                        and len(affix_b) <= 65536
                    ):
                        return getattr(base_b, node.func.attr)(affix_b)
                if (
                    node.func.attr in ("lower", "upper", "capitalize", "title", "swapcase")
                    and not node.keywords
                ):
                    if (
                        isinstance(node.func.value, ast.Name)
                        and node.func.value.id in ("bytes", "bytearray")
                        and len(node.args) == 1
                    ):
                        base_b = _eval_bytes(node.args[0], env)
                    elif not node.args:
                        base_b = _eval_bytes(node.func.value, env)
                    else:
                        base_b = None
                    if base_b is not None and len(base_b) <= 65536:
                        return getattr(base_b, node.func.attr)()
                if node.func.attr == "pop":
                    found_p, pop_val, commit_fn = _eval_pop_value(
                        node,
                        env,
                        lambda n, e: ((v := _eval_bytes(n, e)) is not None, v),
                    )
                    if found_p and isinstance(pop_val, bytes):
                        if callable(commit_fn):
                            commit_fn()
                        return pop_val
            fn_eval = env.get("__fn_eval__") if env is not None else None
            if callable(fn_eval) and isinstance(node, ast.Call):
                found_fn, fn_val = fn_eval(node, env)
                if found_fn and isinstance(fn_val, bytes):
                    return fn_val
            return None

        def _eval_range_call(node: ast.AST, env: dict[str, Any]) -> tuple[int, ...] | None:
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "range"
                and not node.keywords
                and 1 <= len(node.args) <= 3
            ):
                r_args: list[int] = []
                for arg in node.args:
                    if isinstance(arg, ast.Starred):
                        return None
                    iv = _eval_int(arg, env)
                    if iv is None:
                        return None
                    r_args.append(iv)
                if len(r_args) == 3 and r_args[2] == 0:
                    return None
                try:
                    r_obj = range(*r_args)
                except ValueError:
                    return None
                if len(r_obj) > 256:
                    return None
                return tuple(r_obj)
            return None

        def _eval_seq_item(node: ast.AST, env: dict[str, Any]) -> tuple[bool, Any]:
            s_val = _eval_str(node, env)
            if s_val is not None:
                return True, s_val
            i_val = _eval_int(node, env)
            if i_val is not None:
                return True, i_val
            b_val = _eval_bytes(node, env)
            if b_val is not None:
                return True, b_val
            seq_val = _eval_seq(node, env)
            if seq_val is not None:
                return True, seq_val
            dict_val = _eval_dict(node, env)
            if dict_val is not None:
                return True, dict_val
            set_val = _eval_set(node, env)
            if set_val is not None:
                return True, set_val
            return False, None

        def _bind_comp_target(target: ast.AST, item: Any, env: dict[str, Any]) -> bool:
            if isinstance(target, ast.Name):
                env[target.id] = item
                return True
            if isinstance(target, (ast.Tuple, ast.List)) and isinstance(item, (tuple, list)):
                if len(target.elts) != len(item):
                    return False
                for t_elt, v_item in zip(target.elts, item):
                    if not _bind_comp_target(t_elt, v_item, env):
                        return False
                return True
            return False

        def _eval_seq(node: ast.AST, env: dict[str, Any]) -> tuple[Any, ...] | None:
            if isinstance(node, (ast.List, ast.Tuple)):
                items: list[Any] = []
                for elt in node.elts:
                    if isinstance(elt, ast.Starred):
                        starred_seq = _eval_seq(elt.value, env)
                        if starred_seq is None:
                            starred_str = _eval_str(elt.value, env)
                            if starred_str is not None and len(starred_str) <= 1000:
                                starred_seq = tuple(starred_str)
                            else:
                                starred_bytes = _eval_bytes(elt.value, env)
                                if starred_bytes is not None and len(starred_bytes) <= 1000:
                                    starred_seq = tuple(starred_bytes)
                                else:
                                    return None
                        if len(items) + len(starred_seq) > 4096:
                            return None
                        items.extend(starred_seq)
                        continue
                    found, val = _eval_seq_item(elt, env)
                    if not found:
                        return None
                    if len(items) >= 4096:
                        return None
                    items.append(val)
                return tuple(items)
            range_seq = _eval_range_call(node, env)
            if range_seq is not None:
                return range_seq
            if isinstance(node, (ast.ListComp, ast.GeneratorExp)):
                if not node.generators:
                    return None

                def _eval_comp(gen_idx: int, comp_env: dict[str, Any], acc: list[Any]) -> bool:
                    if len(acc) > 1000:
                        return False
                    if gen_idx == len(node.generators):
                        found, val = _eval_seq_item(node.elt, comp_env)
                        if not found:
                            return False
                        acc.append(val)
                        return True
                    comp = node.generators[gen_idx]
                    if comp.is_async:
                        return False
                    iter_seq: tuple[Any, ...] | None = _eval_seq(comp.iter, comp_env)
                    if iter_seq is None:
                        iter_str = _eval_str(comp.iter, comp_env)
                        if iter_str is not None:
                            iter_seq = tuple(iter_str)
                        else:
                            iter_bytes = _eval_bytes(comp.iter, comp_env)
                            if iter_bytes is not None and len(iter_bytes) <= 1000:
                                iter_seq = tuple(iter_bytes)
                            else:
                                return False
                    for item in iter_seq:
                        next_env = dict(comp_env)
                        if not _bind_comp_target(comp.target, item, next_env):
                            return False
                        keep = True
                        for if_node in comp.ifs:
                            cond_val = _eval_bool(if_node, next_env)
                            if cond_val is None:
                                return False
                            if not cond_val:
                                keep = False
                                break
                        if keep and not _eval_comp(gen_idx + 1, next_env, acc):
                            return False
                        if isinstance(node, ast.ListComp):
                            bound_t = {n.id for n in ast.walk(comp.target) if isinstance(n, ast.Name)}
                            for k, v in next_env.items():
                                if k not in bound_t and not k.startswith(("__fn_", "__ifexp_")):
                                    comp_env[k] = v
                    return True

                comp_items: list[Any] = []
                comp_root = dict(env)
                if _eval_comp(0, comp_root, comp_items):
                    if isinstance(node, ast.ListComp):
                        all_bound = {
                            n.id
                            for g in node.generators
                            for n in ast.walk(g.target)
                            if isinstance(n, ast.Name)
                        }
                        for k, v in comp_root.items():
                            if k not in all_bound and not k.startswith(("__fn_", "__ifexp_")):
                                env[k] = v
                    return tuple(comp_items)
                return None
            if isinstance(node, ast.Subscript):
                mapping = _eval_dict(node.value, env)
                if mapping is not None:
                    key: Any = _eval_str(node.slice, env)
                    if key is None:
                        key = _eval_int(node.slice, env)
                    if key is not None and key in mapping:
                        val = mapping[key]
                        if isinstance(val, tuple):
                            return val
                        if isinstance(val, list):
                            return tuple(val)
                    return None
                base_seq = _eval_seq(node.value, env)
                if base_seq is not None:
                    if isinstance(node.slice, ast.Slice):
                        low = (
                            _eval_int(node.slice.lower, env)
                            if node.slice.lower is not None
                            else None
                        )
                        up = (
                            _eval_int(node.slice.upper, env)
                            if node.slice.upper is not None
                            else None
                        )
                        stp = (
                            _eval_int(node.slice.step, env)
                            if node.slice.step is not None
                            else None
                        )
                        if (
                            (node.slice.lower is None or low is not None)
                            and (node.slice.upper is None or up is not None)
                            and (node.slice.step is None or (stp is not None and stp != 0))
                        ):
                            return base_seq[low:up:stp]
                    else:
                        idx = _eval_int(node.slice, env)
                        if idx is not None and -len(base_seq) <= idx < len(base_seq):
                            elem = base_seq[idx]
                            if isinstance(elem, tuple):
                                return elem
                            if isinstance(elem, list):
                                return tuple(elem)
                return None
            if isinstance(node, ast.IfExp):
                overrides = env.get("__ifexp_overrides__")
                if isinstance(overrides, dict) and id(node) in overrides:
                    chosen = node.body if overrides[id(node)] else node.orelse
                    return _eval_seq(chosen, env)
                cond = _eval_bool(node.test, env)
                if cond is True:
                    return _eval_seq(node.body, env)
                if cond is False:
                    return _eval_seq(node.orelse, env)
                body_val = _eval_seq(node.body, dict(env))
                else_val = _eval_seq(node.orelse, dict(env))
                if body_val is not None and body_val == else_val:
                    return body_val
                return None
            if isinstance(node, ast.Name) and node.id in env:
                val = env[node.id]
                if isinstance(val, tuple):
                    return val
                if isinstance(val, list):
                    return tuple(val)
                return None
            if isinstance(node, ast.NamedExpr):
                seq = _eval_seq(node.value, env)
                if seq is not None:
                    env[node.target.id] = seq
                return seq
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
                left = _eval_seq(node.left, env)
                right = _eval_seq(node.right, env)
                if left is not None and right is not None:
                    return left + right
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
                left_seq = _eval_seq(node.left, env)
                if left_seq is not None:
                    right_i = _eval_int(node.right, env)
                    if right_i is not None and 0 <= right_i <= 64 and len(left_seq) * right_i <= 4096:
                        return left_seq * right_i
                    return None
                right_seq = _eval_seq(node.right, env)
                if right_seq is not None:
                    left_i = _eval_int(node.left, env)
                    if left_i is not None and 0 <= left_i <= 64 and len(right_seq) * left_i <= 4096:
                        return left_i * right_seq
                    return None
            if isinstance(node, ast.Attribute):
                found, attr_val = _resolve_class_attr(node, env)
                if found:
                    if isinstance(attr_val, tuple):
                        return attr_val
                    if isinstance(attr_val, list):
                        return tuple(attr_val)
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "reversed"
                and len(node.args) == 1
                and not node.keywords
            ):
                seq_val = _eval_seq(node.args[0], env)
                if seq_val is not None:
                    return tuple(reversed(seq_val))
                str_val = _eval_str(node.args[0], env)
                if str_val is not None:
                    return tuple(reversed(str_val))
                bytes_val = _eval_bytes(node.args[0], env)
                if bytes_val is not None and len(bytes_val) <= 1000:
                    return tuple(reversed(bytes_val))
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in ("list", "tuple")
                and len(node.args) == 0
                and not node.keywords
            ):
                return ()
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in ("list", "tuple")
                and len(node.args) == 1
                and not node.keywords
            ):
                seq_val = _eval_seq(node.args[0], env)
                if seq_val is not None:
                    return seq_val
                set_val = _eval_set(node.args[0], env)
                if set_val is not None and len(set_val) <= 1:
                    return tuple(set_val)
                str_val = _eval_str(node.args[0], env)
                if str_val is not None:
                    return tuple(str_val)
                bytes_val = _eval_bytes(node.args[0], env)
                if bytes_val is not None and len(bytes_val) <= 1000:
                    return tuple(bytes_val)
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "enumerate"
                and not node.keywords
                and 1 <= len(node.args) <= 2
                and not any(isinstance(a, ast.Starred) for a in node.args)
            ):
                inner_seq = _eval_seq(node.args[0], env)
                if inner_seq is None:
                    inner_str = _eval_str(node.args[0], env)
                    if inner_str is not None:
                        inner_seq = tuple(inner_str)
                    else:
                        inner_bytes = _eval_bytes(node.args[0], env)
                        if inner_bytes is not None and len(inner_bytes) <= 256:
                            inner_seq = tuple(inner_bytes)
                if inner_seq is not None and len(inner_seq) <= 256:
                    start = 0
                    if len(node.args) == 2:
                        s_int = _eval_int(node.args[1], env)
                        if s_int is None:
                            return None
                        start = s_int
                    return tuple(enumerate(inner_seq, start))
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "zip"
                and not node.keywords
                and node.args
                and not any(isinstance(a, ast.Starred) for a in node.args)
            ):
                zip_cols: list[tuple[Any, ...]] = []
                for arg in node.args:
                    col_seq = _eval_seq(arg, env)
                    if col_seq is not None:
                        zip_cols.append(col_seq)
                        continue
                    col_str = _eval_str(arg, env)
                    if col_str is not None:
                        zip_cols.append(tuple(col_str))
                        continue
                    col_bytes = _eval_bytes(arg, env)
                    if col_bytes is not None and len(col_bytes) <= 256:
                        zip_cols.append(tuple(col_bytes))
                        continue
                    zip_cols = []
                    break
                if zip_cols:
                    zipped = tuple(zip(*zip_cols))
                    if len(zipped) <= 256:
                        return zipped
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "map"
                and not node.keywords
                and len(node.args) >= 2
                and not any(isinstance(a, ast.Starred) for a in node.args)
            ):
                func_node = node.args[0]
                map_cols: list[tuple[Any, ...]] = []
                for iter_arg in node.args[1:]:
                    col_seq = _eval_seq(iter_arg, env)
                    if col_seq is not None:
                        map_cols.append(col_seq)
                        continue
                    col_str = _eval_str(iter_arg, env)
                    if col_str is not None:
                        map_cols.append(tuple(col_str))
                        continue
                    col_bytes = _eval_bytes(iter_arg, env)
                    if col_bytes is not None and len(col_bytes) <= 256:
                        map_cols.append(tuple(col_bytes))
                        continue
                    map_cols = []
                    break
                if map_cols:
                    zipped_map = list(zip(*map_cols))
                    if len(zipped_map) <= 256:
                        if isinstance(func_node, ast.Name) and len(map_cols) == 1:
                            fn_id = func_node.id
                            mapped: list[Any] = []
                            ok_map = True
                            for (item,) in zipped_map:
                                if fn_id == "chr":
                                    if (
                                        isinstance(item, bool)
                                        or not isinstance(item, int)
                                        or not (0 <= item <= 0x10FFFF)
                                    ):
                                        ok_map = False
                                        break
                                    mapped.append(chr(item))
                                elif fn_id == "str":
                                    if isinstance(item, (str, int, bool, float)):
                                        mapped.append(str(item))
                                    else:
                                        ok_map = False
                                        break
                                elif fn_id == "int":
                                    if isinstance(item, bool) or not isinstance(item, (int, str)):
                                        ok_map = False
                                        break
                                    try:
                                        mapped.append(int(item))
                                    except (ValueError, TypeError):
                                        ok_map = False
                                        break
                                elif fn_id == "ord":
                                    if not isinstance(item, str) or len(item) != 1:
                                        ok_map = False
                                        break
                                    mapped.append(ord(item))
                                else:
                                    ok_map = False
                                    break
                            if ok_map:
                                return tuple(mapped)
                        elif (
                            isinstance(func_node, ast.Lambda)
                            and not func_node.args.vararg
                            and not func_node.args.kwarg
                            and not func_node.args.kwonlyargs
                        ):
                            lam_params = list(func_node.args.posonlyargs) + list(
                                func_node.args.args
                            )
                            if len(lam_params) == len(map_cols):
                                mapped_lam: list[Any] = []
                                ok_lam = True
                                for tup in zipped_map:
                                    lam_env = dict(env)
                                    for p_node, p_val in zip(lam_params, tup):
                                        lam_env[p_node.arg] = p_val
                                    found_val, out_val = _eval_seq_item(
                                        func_node.body, lam_env
                                    )
                                    if not found_val:
                                        ok_lam = False
                                        break
                                    mapped_lam.append(out_val)
                                if ok_lam:
                                    return tuple(mapped_lam)
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "sorted"
                and len(node.args) == 1
                and not isinstance(node.args[0], ast.Starred)
            ):
                sort_ok = True
                sort_rev = False
                for kw in node.keywords:
                    if kw.arg == "reverse":
                        rev_b = _eval_bool(kw.value, env)
                        if rev_b is None:
                            rev_i = _eval_int(kw.value, env)
                            if rev_i is None:
                                sort_ok = False
                                break
                            sort_rev = bool(rev_i)
                        else:
                            sort_rev = rev_b
                    elif kw.arg == "key" and isinstance(kw.value, ast.Constant) and kw.value.value is None:
                        continue
                    else:
                        sort_ok = False
                        break
                if sort_ok:
                    sort_seq = _eval_seq(node.args[0], env)
                    if sort_seq is None:
                        sort_set = _eval_set(node.args[0], env)
                        if sort_set is not None and len(sort_set) <= 1000:
                            sort_seq = tuple(sort_set)
                        else:
                            sort_str = _eval_str(node.args[0], env)
                            if sort_str is not None and len(sort_str) <= 1000:
                                sort_seq = tuple(sort_str)
                            else:
                                sort_bytes = _eval_bytes(node.args[0], env)
                                if sort_bytes is not None and len(sort_bytes) <= 1000:
                                    sort_seq = tuple(sort_bytes)
                    if sort_seq is not None and len(sort_seq) <= 1000:
                        try:
                            return tuple(sorted(sort_seq, reverse=sort_rev))
                        except TypeError:
                            return None
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("split", "rsplit")
                and len(node.args) <= 3
                and not any(isinstance(a, ast.Starred) for a in node.args)
            ):
                is_unbound_sp = (
                    isinstance(node.func.value, ast.Name)
                    and node.func.value.id in ("str", "bytes", "bytearray")
                )
                base_str: str | None = None
                base_bytes: bytes | None = None
                sp_args: list[ast.AST] = list(node.args)
                if is_unbound_sp:
                    if not sp_args:
                        target_base = None
                    elif node.func.value.id == "str":
                        base_str = _eval_str(sp_args[0], env)
                        target_base = base_str
                        sp_args = sp_args[1:]
                    else:
                        base_bytes = _eval_bytes(sp_args[0], env)
                        target_base = base_bytes
                        sp_args = sp_args[1:]
                elif len(sp_args) <= 2:
                    base_str = _eval_str(node.func.value, env)
                    base_bytes = _eval_bytes(node.func.value, env) if base_str is None else None
                    target_base = base_str if base_str is not None else base_bytes
                else:
                    target_base = None
                if target_base is not None and len(target_base) <= 65536 and len(sp_args) <= 2:
                    sp_kw: dict[str, ast.AST] = {}
                    sp_ok = True
                    for kw in node.keywords:
                        if kw.arg not in ("sep", "maxsplit") or kw.arg in sp_kw:
                            sp_ok = False
                            break
                        sp_kw[kw.arg] = kw.value
                    if sp_ok:
                        sep_node = sp_args[0] if len(sp_args) >= 1 else sp_kw.get("sep")
                        max_node = sp_args[1] if len(sp_args) >= 2 else sp_kw.get("maxsplit")
                        if (len(sp_args) >= 1 and "sep" in sp_kw) or (
                            len(sp_args) >= 2 and "maxsplit" in sp_kw
                        ):
                            sp_ok = False
                        sep_val: str | bytes | None = None
                        if sp_ok and sep_node is not None:
                            if isinstance(sep_node, ast.Constant) and sep_node.value is None:
                                sep_val = None
                            elif base_str is not None:
                                s_sep = _eval_str(sep_node, env)
                                if s_sep is None:
                                    sp_ok = False
                                else:
                                    sep_val = s_sep
                            else:
                                b_sep = _eval_bytes(sep_node, env)
                                if b_sep is None:
                                    sp_ok = False
                                else:
                                    sep_val = b_sep
                        max_val = -1
                        if sp_ok and max_node is not None:
                            i_max = _eval_int(max_node, env)
                            if i_max is None:
                                sp_ok = False
                            else:
                                max_val = i_max
                        if sp_ok:
                            try:
                                parts = getattr(target_base, node.func.attr)(sep_val, max_val)
                                if len(parts) <= 1024:
                                    return tuple(parts)
                            except (ValueError, TypeError):
                                return None
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "splitlines"
                and len(node.args) <= 2
                and not any(isinstance(a, ast.Starred) for a in node.args)
            ):
                is_unbound_sl = (
                    isinstance(node.func.value, ast.Name)
                    and node.func.value.id in ("str", "bytes", "bytearray")
                )
                sl_target: str | bytes | None = None
                sl_args: list[ast.AST] = list(node.args)
                if is_unbound_sl:
                    if sl_args:
                        if node.func.value.id == "str":
                            sl_target = _eval_str(sl_args[0], env)
                        else:
                            sl_target = _eval_bytes(sl_args[0], env)
                        sl_args = sl_args[1:]
                elif len(sl_args) <= 1:
                    sl_str = _eval_str(node.func.value, env)
                    sl_target = sl_str if sl_str is not None else _eval_bytes(node.func.value, env)
                if sl_target is not None and len(sl_target) <= 65536 and len(sl_args) <= 1:
                    sl_ok = True
                    keep_node: ast.AST | None = sl_args[0] if len(sl_args) == 1 else None
                    for kw in node.keywords:
                        if kw.arg != "keepends" or keep_node is not None:
                            sl_ok = False
                            break
                        keep_node = kw.value
                    keepends_val = False
                    if sl_ok and keep_node is not None:
                        k_int = _eval_int(keep_node, env)
                        if k_int is not None:
                            keepends_val = bool(k_int)
                        else:
                            k_bool = _eval_bool(keep_node, env)
                            if k_bool is None:
                                sl_ok = False
                            else:
                                keepends_val = k_bool
                    if sl_ok:
                        try:
                            parts = sl_target.splitlines(keepends_val)
                            if len(parts) <= 1024:
                                return tuple(parts)
                        except (ValueError, TypeError):
                            return None
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("partition", "rpartition")
                and not node.keywords
            ):
                if (
                    isinstance(node.func.value, ast.Name)
                    and node.func.value.id in ("str", "bytes", "bytearray")
                    and len(node.args) == 2
                ):
                    if node.func.value.id == "str":
                        base_str = _eval_str(node.args[0], env)
                        sep_str = _eval_str(node.args[1], env)
                        if base_str is not None and len(base_str) <= 65536 and sep_str is not None:
                            try:
                                return getattr(base_str, node.func.attr)(sep_str)
                            except ValueError:
                                return None
                    else:
                        base_bytes = _eval_bytes(node.args[0], env)
                        sep_bytes = _eval_bytes(node.args[1], env)
                        if base_bytes is not None and len(base_bytes) <= 65536 and sep_bytes is not None:
                            try:
                                return getattr(base_bytes, node.func.attr)(sep_bytes)
                            except ValueError:
                                return None
                elif len(node.args) == 1:
                    base_str = _eval_str(node.func.value, env)
                    if base_str is not None and len(base_str) <= 65536:
                        sep_str = _eval_str(node.args[0], env)
                        if sep_str is not None:
                            try:
                                return getattr(base_str, node.func.attr)(sep_str)
                            except ValueError:
                                return None
                    base_bytes = _eval_bytes(node.func.value, env)
                    if base_bytes is not None and len(base_bytes) <= 65536:
                        sep_bytes = _eval_bytes(node.args[0], env)
                        if sep_bytes is not None:
                            try:
                                return getattr(base_bytes, node.func.attr)(sep_bytes)
                            except ValueError:
                                return None
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "copy"
                and not node.keywords
            ):
                if (
                    isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "list"
                    and len(node.args) == 1
                ):
                    copied_seq = _eval_seq(node.args[0], env)
                    if copied_seq is not None:
                        return copied_seq
                elif not node.args:
                    copied_seq = _eval_seq(node.func.value, env)
                    if copied_seq is not None:
                        return copied_seq
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "pop"
            ):
                found_p, pop_val, commit_fn = _eval_pop_value(
                    node,
                    env,
                    lambda n, e: ((v := _eval_seq(n, e)) is not None, v),
                )
                if found_p and isinstance(pop_val, (tuple, list)):
                    if callable(commit_fn):
                        commit_fn()
                    return tuple(pop_val)
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("items", "keys", "values")
                and not node.args
                and not node.keywords
            ):
                mapping = _eval_dict(node.func.value, env)
                if mapping is not None and len(mapping) <= 256:
                    if node.func.attr == "items":
                        return tuple(mapping.items())
                    if node.func.attr == "keys":
                        return tuple(mapping.keys())
                    return tuple(mapping.values())
            fn_eval = env.get("__fn_eval__") if env is not None else None
            if callable(fn_eval) and isinstance(node, ast.Call):
                found_fn, fn_val = fn_eval(node, env)
                if found_fn:
                    if isinstance(fn_val, tuple):
                        return fn_val
                    if isinstance(fn_val, list):
                        return tuple(fn_val)
            return None

        def _eval_str(node: ast.AST, env: dict[str, Any]) -> str | None:
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                return node.value
            if isinstance(node, ast.Name) and node.id in env:
                val = env[node.id]
                return val if isinstance(val, str) else None
            if isinstance(node, ast.NamedExpr):
                val = _eval_str(node.value, env)
                if val is not None:
                    env[node.target.id] = val
                return val
            if isinstance(node, ast.Attribute):
                found, attr_val = _resolve_class_attr(node, env)
                if found and isinstance(attr_val, str):
                    return attr_val
            if isinstance(node, ast.Subscript):
                mapping = _eval_dict(node.value, env)
                if mapping is not None:
                    key: Any = _eval_str(node.slice, env)
                    if key is None:
                        key = _eval_int(node.slice, env)
                    if key is not None and key in mapping:
                        val = mapping[key]
                        return val if isinstance(val, str) else None
                    return None
                seq = _eval_seq(node.value, env)
                base_str = _eval_str(node.value, env) if seq is None else None
                target_seq = seq if seq is not None else base_str
                if target_seq is not None:
                    idx = _eval_int(node.slice, env)
                    if idx is not None:
                        try:
                            elem = target_seq[idx]
                            return elem if isinstance(elem, str) else None
                        except IndexError:
                            return None
                    if isinstance(node.slice, ast.Slice) and base_str is not None:
                        low = (
                            _eval_int(node.slice.lower, env)
                            if node.slice.lower is not None
                            else None
                        )
                        up = (
                            _eval_int(node.slice.upper, env)
                            if node.slice.upper is not None
                            else None
                        )
                        stp = (
                            _eval_int(node.slice.step, env)
                            if node.slice.step is not None
                            else None
                        )
                        if (
                            (node.slice.lower is None or low is not None)
                            and (node.slice.upper is None or up is not None)
                            and (node.slice.step is None or (stp is not None and stp != 0))
                        ):
                            return base_str[low:up:stp]
                return None
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
                left = _eval_str(node.left, env)
                right = _eval_str(node.right, env)
                if left is not None and right is not None:
                    return left + right
                return None
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
                left_s = _eval_str(node.left, env)
                if left_s is not None:
                    right_i = _eval_int(node.right, env)
                    if right_i is not None and 0 <= right_i <= 64 and len(left_s) * right_i <= 65536:
                        return left_s * right_i
                    return None
                right_s = _eval_str(node.right, env)
                if right_s is not None:
                    left_i = _eval_int(node.left, env)
                    if left_i is not None and 0 <= left_i <= 64 and len(right_s) * left_i <= 65536:
                        return left_i * right_s
                    return None
                return None
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
                template = _eval_str(node.left, env)
                if template is None or len(template) > 8192 or re.search(r"%[^a-zA-Z%]*\d{5,}", template):
                    return None

                def _eval_pct_val(v_node: ast.AST) -> tuple[bool, Any]:
                    sv = _eval_str(v_node, env)
                    if sv is not None:
                        return True, sv
                    iv = _eval_int(v_node, env)
                    if iv is not None:
                        return True, iv
                    if isinstance(v_node, ast.Constant) and isinstance(v_node.value, (bool, float, type(None))):
                        return True, v_node.value
                    return False, None

                if isinstance(node.right, ast.Tuple):
                    items: list[Any] = []
                    for elt in node.right.elts:
                        ok_v, item_v = _eval_pct_val(elt)
                        if not ok_v:
                            return None
                        items.append(item_v)
                    try:
                        out = template % tuple(items)
                        return out if len(out) <= 65536 else None
                    except Exception:
                        return None
                if isinstance(node.right, ast.Dict):
                    mapping: dict[str, Any] = {}
                    for k_node, v_node in zip(node.right.keys, node.right.values):
                        if k_node is None:
                            return None
                        k_val = _eval_str(k_node, env)
                        ok_v, v_val = _eval_pct_val(v_node)
                        if k_val is None or not ok_v:
                            return None
                        mapping[k_val] = v_val
                    try:
                        out = template % mapping
                        return out if len(out) <= 65536 else None
                    except Exception:
                        return None
                ok_r, right_v = _eval_pct_val(node.right)
                if ok_r:
                    try:
                        out = template % right_v
                        return out if len(out) <= 65536 else None
                    except Exception:
                        return None
                return None
            if isinstance(node, ast.JoinedStr):
                parts: list[str] = []
                for val in node.values:
                    if isinstance(val, ast.Constant) and isinstance(val.value, str):
                        parts.append(val.value)
                    elif isinstance(val, ast.FormattedValue):
                        sub_val: Any = _eval_str(val.value, env)
                        if sub_val is None:
                            sub_val = _eval_int(val.value, env)
                        if sub_val is None and isinstance(val.value, ast.Constant) and isinstance(val.value.value, (bool, float, type(None))):
                            sub_val = val.value.value
                        if sub_val is None:
                            return None
                        if val.conversion == ord("r"):
                            sub_val = repr(sub_val)
                        elif val.conversion == ord("a"):
                            sub_val = ascii(sub_val)
                        elif val.conversion == ord("s"):
                            sub_val = str(sub_val)
                        spec = ""
                        if val.format_spec is not None:
                            eval_spec = _eval_str(val.format_spec, env)
                            if eval_spec is None or re.search(r"\d{5,}", eval_spec):
                                return None
                            spec = eval_spec
                        try:
                            formatted = format(sub_val, spec) if spec or val.conversion != -1 else str(sub_val)
                        except Exception:
                            return None
                        parts.append(formatted)
                    else:
                        return None
                out = "".join(parts)
                return out if len(out) <= 65536 else None
            if isinstance(node, ast.IfExp):
                overrides = env.get("__ifexp_overrides__")
                if isinstance(overrides, dict) and id(node) in overrides:
                    chosen = node.body if overrides[id(node)] else node.orelse
                    return _eval_str(chosen, env)
                cond = _eval_bool(node.test, env)
                if cond is True:
                    return _eval_str(node.body, env)
                if cond is False:
                    return _eval_str(node.orelse, env)
                body_val = _eval_str(node.body, dict(env))
                else_val = _eval_str(node.orelse, dict(env))
                if body_val is not None and body_val == else_val:
                    return body_val
                return None
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "chr"
                and len(node.args) == 1
                and not node.keywords
            ):
                code_pt = _eval_int(node.args[0], env)
                if code_pt is not None and 0 <= code_pt <= 0x10FFFF:
                    return chr(code_pt)
                return None
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "str"
                and len(node.args) <= 3
                and not any(isinstance(a, ast.Starred) for a in node.args)
            ):
                str_pos: list[ast.AST] = list(node.args)
                str_kw: dict[str, ast.AST] = {}
                str_ok = True
                for kw in node.keywords:
                    if kw.arg not in ("object", "encoding", "errors") or kw.arg in str_kw:
                        str_ok = False
                        break
                    str_kw[kw.arg] = kw.value
                if (
                    str_ok
                    and not (len(str_pos) >= 1 and "object" in str_kw)
                    and not (len(str_pos) >= 2 and "encoding" in str_kw)
                    and not (len(str_pos) >= 3 and "errors" in str_kw)
                ):
                    obj_node = str_pos[0] if len(str_pos) >= 1 else str_kw.get("object")
                    enc_node = str_pos[1] if len(str_pos) >= 2 else str_kw.get("encoding")
                    err_node = str_pos[2] if len(str_pos) >= 3 else str_kw.get("errors")
                    if obj_node is None and enc_node is None and err_node is None:
                        return ""
                    if obj_node is not None and enc_node is None and err_node is None:
                        s_inner = _eval_str(obj_node, env)
                        if s_inner is not None:
                            return s_inner
                        i_inner = _eval_int(obj_node, env)
                        if i_inner is not None:
                            return str(i_inner)
                        return None
                    if obj_node is not None:
                        b_inner = _eval_bytes(obj_node, env)
                        enc_val = _eval_str(enc_node, env) if enc_node is not None else "utf-8"
                        err_val = _eval_str(err_node, env) if err_node is not None else "strict"
                        if (
                            b_inner is not None
                            and len(b_inner) <= 65536
                            and enc_val is not None
                            and err_val is not None
                        ):
                            try:
                                out_s = str(b_inner, enc_val, err_val)
                                return out_s if len(out_s) <= 65536 else None
                            except Exception:
                                return None
                return None
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if (
                    node.func.attr == "join"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "str"
                    and len(node.args) == 2
                    and not node.keywords
                ):
                    sep = _eval_str(node.args[0], env)
                    seq_items = _eval_seq(node.args[1], env)
                    if seq_items is None:
                        set_items = _eval_set(node.args[1], env)
                        if set_items is not None and len(set_items) <= 1:
                            seq_items = tuple(set_items)
                    if (
                        sep is not None
                        and seq_items is not None
                        and all(isinstance(item, str) for item in seq_items)
                    ):
                        out_j = sep.join(seq_items)
                        return out_j if len(out_j) <= 65536 else None
                if (
                    node.func.attr == "join"
                    and len(node.args) == 1
                    and not node.keywords
                ):
                    sep = _eval_str(node.func.value, env)
                    seq_items = _eval_seq(node.args[0], env)
                    if seq_items is None:
                        set_items = _eval_set(node.args[0], env)
                        if set_items is not None and len(set_items) <= 1:
                            seq_items = tuple(set_items)
                    if (
                        sep is not None
                        and seq_items is not None
                        and all(isinstance(item, str) for item in seq_items)
                    ):
                        return sep.join(seq_items)
                if node.func.attr == "format":
                    is_unbound_str_fmt = (
                        isinstance(node.func.value, ast.Name) and node.func.value.id == "str"
                    )
                    template: str | None = None
                    raw_fmt_args: list[ast.AST] = list(node.args)
                    if is_unbound_str_fmt:
                        if raw_fmt_args and not isinstance(raw_fmt_args[0], ast.Starred):
                            template = _eval_str(raw_fmt_args[0], env)
                            raw_fmt_args = raw_fmt_args[1:]
                    else:
                        template = _eval_str(node.func.value, env)
                    if template is None or len(template) > 8192 or re.search(r":[^}]*\d{5,}", template):
                        return None

                    def _eval_fmt_arg(a_node: ast.AST) -> tuple[bool, Any]:
                        sv = _eval_str(a_node, env)
                        if sv is not None:
                            return True, sv
                        iv = _eval_int(a_node, env)
                        if iv is not None:
                            return True, iv
                        sq = _eval_seq(a_node, env)
                        if sq is not None:
                            return True, sq
                        dm = _eval_dict(a_node, env)
                        if dm is not None:
                            return True, dm
                        bv = _eval_bytes(a_node, env)
                        if bv is not None:
                            return True, bv
                        if isinstance(a_node, ast.Constant) and isinstance(a_node.value, (bool, float, type(None))):
                            return True, a_node.value
                        return False, None

                    pos_args: list[Any] = []
                    for arg in raw_fmt_args:
                        if isinstance(arg, ast.Starred):
                            starred_seq = _eval_seq(arg.value, env)
                            if starred_seq is None:
                                starred_s = _eval_str(arg.value, env)
                                if starred_s is not None and len(starred_s) <= 256:
                                    starred_seq = tuple(starred_s)
                                else:
                                    return None
                            if len(pos_args) + len(starred_seq) > 256:
                                return None
                            pos_args.extend(starred_seq)
                            continue
                        ok_a, val_a = _eval_fmt_arg(arg)
                        if not ok_a:
                            return None
                        if len(pos_args) >= 256:
                            return None
                        pos_args.append(val_a)
                    kw_args: dict[str, Any] = {}
                    for kw in node.keywords:
                        if kw.arg is None:
                            mapping = _eval_dict(kw.value, env)
                            if mapping is None or not all(isinstance(k, str) for k in mapping):
                                return None
                            if len(kw_args) + len(mapping) > 256:
                                return None
                            kw_args.update(mapping)
                            continue
                        ok_k, val_k = _eval_fmt_arg(kw.value)
                        if not ok_k:
                            return None
                        kw_args[kw.arg] = val_k
                    try:
                        out = template.format(*pos_args, **kw_args)
                        return out if len(out) <= 65536 else None
                    except Exception:
                        return None
                if (
                    node.func.attr == "format_map"
                    and len(node.args) == 1
                    and not node.keywords
                ):
                    template = _eval_str(node.func.value, env)
                    if template is None or len(template) > 8192 or re.search(r":[^}]*\d{5,}", template):
                        return None
                    mapping = _eval_dict(node.args[0], env)
                    if mapping is not None and len(mapping) <= 256:
                        try:
                            out = template.format_map(mapping)
                            return out if len(out) <= 65536 else None
                        except Exception:
                            return None
                if (
                    node.func.attr in ("removeprefix", "removesuffix")
                    and not node.keywords
                ):
                    if (
                        isinstance(node.func.value, ast.Name)
                        and node.func.value.id == "str"
                        and len(node.args) == 2
                    ):
                        base = _eval_str(node.args[0], env)
                        affix = _eval_str(node.args[1], env)
                    elif len(node.args) == 1:
                        base = _eval_str(node.func.value, env)
                        affix = _eval_str(node.args[0], env)
                    else:
                        base = None
                        affix = None
                    if base is not None and affix is not None:
                        return getattr(base, node.func.attr)(affix)
                if node.func.attr == "replace":
                    if (
                        isinstance(node.func.value, ast.Name)
                        and node.func.value.id == "str"
                        and len(node.args) in (3, 4)
                        and not any(isinstance(a, ast.Starred) for a in node.args)
                    ):
                        rep_kw_ok = not node.keywords or (
                            len(node.args) == 3
                            and len(node.keywords) == 1
                            and node.keywords[0].arg == "count"
                        )
                        if rep_kw_ok:
                            base = _eval_str(node.args[0], env)
                            old = _eval_str(node.args[1], env)
                            new = _eval_str(node.args[2], env)
                            if (
                                base is not None
                                and old is not None
                                and new is not None
                                and len(base) <= 65536
                                and len(new) <= 65536
                            ):
                                if len(node.args) == 3 and not node.keywords:
                                    out_r = base.replace(old, new)
                                    return out_r if len(out_r) <= 65536 else None
                                cnt_node = (
                                    node.args[3]
                                    if len(node.args) == 4
                                    else node.keywords[0].value
                                )
                                count = _eval_int(cnt_node, env)
                                if count is not None:
                                    out_r = base.replace(old, new, count)
                                    return out_r if len(out_r) <= 65536 else None
                    elif not node.keywords and len(node.args) in (2, 3):
                        base = _eval_str(node.func.value, env)
                        old = _eval_str(node.args[0], env)
                        new = _eval_str(node.args[1], env)
                        if (
                            base is not None
                            and old is not None
                            and new is not None
                            and len(base) <= 65536
                            and len(new) <= 65536
                        ):
                            if len(node.args) == 2:
                                out_r = base.replace(old, new)
                                return out_r if len(out_r) <= 65536 else None
                            count = _eval_int(node.args[2], env)
                            if count is not None:
                                out_r = base.replace(old, new, count)
                                return out_r if len(out_r) <= 65536 else None
                if (
                    node.func.attr in ("strip", "lstrip", "rstrip")
                    and not node.keywords
                ):
                    if (
                        isinstance(node.func.value, ast.Name)
                        and node.func.value.id == "str"
                        and len(node.args) in (1, 2)
                    ):
                        base = _eval_str(node.args[0], env)
                        if base is not None:
                            if len(node.args) == 1 or (
                                isinstance(node.args[1], ast.Constant) and node.args[1].value is None
                            ):
                                return getattr(base, node.func.attr)(None)
                            chars = _eval_str(node.args[1], env)
                            if chars is not None:
                                return getattr(base, node.func.attr)(chars)
                    elif len(node.args) in (0, 1):
                        base = _eval_str(node.func.value, env)
                        if base is not None:
                            if len(node.args) == 0:
                                return getattr(base, node.func.attr)()
                            if isinstance(node.args[0], ast.Constant) and node.args[0].value is None:
                                return getattr(base, node.func.attr)(None)
                            chars = _eval_str(node.args[0], env)
                            if chars is not None:
                                return getattr(base, node.func.attr)(chars)
                if (
                    node.func.attr
                    in ("lower", "upper", "capitalize", "title", "swapcase", "casefold")
                    and not node.keywords
                ):
                    if (
                        isinstance(node.func.value, ast.Name)
                        and node.func.value.id == "str"
                        and len(node.args) == 1
                    ):
                        base = _eval_str(node.args[0], env)
                    elif not node.args:
                        base = _eval_str(node.func.value, env)
                    else:
                        base = None
                    if base is not None:
                        return getattr(base, node.func.attr)()
                if node.func.attr == "pop":
                    found_p, pop_val, commit_fn = _eval_pop_value(
                        node,
                        env,
                        lambda n, e: ((v := _eval_str(n, e)) is not None, v),
                    )
                    if found_p and isinstance(pop_val, str):
                        if callable(commit_fn):
                            commit_fn()
                        return pop_val
                if (
                    node.func.attr in ("get", "setdefault")
                    and not node.keywords
                    and len(node.args) in (1, 2)
                ):
                    mapping = _eval_dict(node.func.value, env)
                    if mapping is not None:
                        key_val: Any = _eval_str(node.args[0], env)
                        if key_val is None:
                            key_val = _eval_int(node.args[0], env)
                        if key_val is not None:
                            if key_val in mapping:
                                found = mapping[key_val]
                                return found if isinstance(found, str) else None
                            if len(node.args) == 2:
                                return _eval_str(node.args[1], env)
                            return None
                if node.func.attr == "decode" and len(node.args) <= 3:
                    if isinstance(node.func.value, ast.Name) and node.func.value.id == "codecs":
                        c_pos: list[ast.AST] = list(node.args)
                        c_kw: dict[str, ast.AST] = {}
                        c_ok = not any(isinstance(a, ast.Starred) for a in c_pos)
                        for kw in node.keywords:
                            if kw.arg not in ("obj", "encoding", "errors") or kw.arg in c_kw:
                                c_ok = False
                                break
                            c_kw[kw.arg] = kw.value
                        if c_ok:
                            obj_node = c_pos[0] if len(c_pos) >= 1 else c_kw.get("obj")
                            enc_node = c_pos[1] if len(c_pos) >= 2 else c_kw.get("encoding")
                            err_node = c_pos[2] if len(c_pos) >= 3 else c_kw.get("errors")
                            if (
                                obj_node is not None
                                and not (len(c_pos) >= 1 and "obj" in c_kw)
                                and not (len(c_pos) >= 2 and "encoding" in c_kw)
                                and not (len(c_pos) >= 3 and "errors" in c_kw)
                            ):
                                raw_obj: str | bytes | None = _eval_str(obj_node, env)
                                if raw_obj is None:
                                    raw_obj = _eval_bytes(obj_node, env)
                                enc_val = _eval_str(enc_node, env) if enc_node is not None else "utf-8"
                                err_val = _eval_str(err_node, env) if err_node is not None else "strict"
                                if (
                                    raw_obj is not None
                                    and len(raw_obj) <= 8192
                                    and enc_val is not None
                                    and err_val is not None
                                ):
                                    try:
                                        dec_out = codecs.decode(raw_obj, enc_val, err_val)
                                        return dec_out if isinstance(dec_out, str) else None
                                    except Exception:
                                        return None
                    if (
                        isinstance(node.func.value, ast.Name)
                        and node.func.value.id in ("bytes", "bytearray")
                        and 1 <= len(node.args) <= 3
                        and not any(isinstance(a, ast.Starred) for a in node.args)
                    ):
                        b_pos: list[ast.AST] = list(node.args)
                        b_kw: dict[str, ast.AST] = {}
                        b_ok = True
                        for kw in node.keywords:
                            if kw.arg not in ("encoding", "errors") or kw.arg in b_kw:
                                b_ok = False
                                break
                            b_kw[kw.arg] = kw.value
                        if (
                            b_ok
                            and not (len(b_pos) >= 2 and "encoding" in b_kw)
                            and not (len(b_pos) >= 3 and "errors" in b_kw)
                        ):
                            raw_bytes_ub = _eval_bytes(b_pos[0], env)
                            enc_node_ub = b_pos[1] if len(b_pos) >= 2 else b_kw.get("encoding")
                            err_node_ub = b_pos[2] if len(b_pos) >= 3 else b_kw.get("errors")
                            enc_val_ub = (
                                _eval_str(enc_node_ub, env)
                                if enc_node_ub is not None
                                else "utf-8"
                            )
                            err_val_ub = (
                                _eval_str(err_node_ub, env)
                                if err_node_ub is not None
                                else "strict"
                            )
                            if (
                                raw_bytes_ub is not None
                                and len(raw_bytes_ub) <= 65536
                                and enc_val_ub is not None
                                and err_val_ub is not None
                            ):
                                try:
                                    out_ub = raw_bytes_ub.decode(enc_val_ub, err_val_ub)
                                    return out_ub if len(out_ub) <= 65536 else None
                                except Exception:
                                    return None
                    if len(node.args) <= 2:
                        raw_bytes = _eval_bytes(node.func.value, env)
                        if raw_bytes is not None:
                            dec_args: list[str] = []
                            dec_ok = True
                            for arg in node.args:
                                if isinstance(arg, ast.Starred):
                                    dec_ok = False
                                    break
                                s = _eval_str(arg, env)
                                if s is None:
                                    dec_ok = False
                                    break
                                dec_args.append(s)
                            dec_kwargs: dict[str, str] = {}
                            for kw in node.keywords:
                                if kw.arg not in ("encoding", "errors"):
                                    dec_ok = False
                                    break
                                s = _eval_str(kw.value, env)
                                if s is None:
                                    dec_ok = False
                                    break
                                dec_kwargs[kw.arg] = s
                            if dec_ok:
                                try:
                                    return raw_bytes.decode(*dec_args, **dec_kwargs)
                                except Exception:
                                    return None
            fn_eval = env.get("__fn_eval__") if env is not None else None
            if callable(fn_eval) and isinstance(node, ast.Call):
                found_fn, fn_val = fn_eval(node, env)
                if found_fn and isinstance(fn_val, str):
                    return fn_val
            return None

        def _matches(val: str | None) -> bool:
            return val is not None and bool(
                banned_re.search(cls._normalize_script_text(val))
            )

        def _eval_any_val(node: ast.AST, env: dict[str, Any]) -> tuple[bool, Any]:
            s_val = _eval_str(node, env)
            if s_val is not None:
                return True, s_val
            seq_val = _eval_seq(node, env)
            if seq_val is not None:
                return True, seq_val
            dict_val = _eval_dict(node, env)
            if dict_val is not None:
                return True, dict_val
            set_val = _eval_set(node, env)
            if set_val is not None:
                return True, set_val
            b_val = _eval_bytes(node, env)
            if b_val is not None:
                return True, b_val
            i_val = _eval_int(node, env)
            if i_val is not None:
                return True, i_val
            if isinstance(node, ast.Lambda):
                closure = {
                    k: v
                    for k, v in env.items()
                    if not k.startswith("__fn_") and k != "__ifexp_overrides__"
                }
                return True, _AstLambda(node, closure)
            if isinstance(node, ast.Name) and node.id in env:
                val = env[node.id]
                if isinstance(val, (_AstInstance, _AstLambda)):
                    return True, val
            if isinstance(node, ast.Attribute):
                found_attr, attr_val = _resolve_class_attr(node, env)
                if found_attr and isinstance(attr_val, (_AstInstance, _AstLambda)):
                    return True, attr_val
            if isinstance(node, ast.Call):
                if (
                    isinstance(node.func, ast.Attribute)
                    and not node.keywords
                    and node.func.attr in ("pop", "setdefault")
                ):
                    if node.func.attr == "pop":
                        found_pop, pop_val, commit_fn = _eval_pop_value(
                            node, env, _eval_any_val
                        )
                        if found_pop:
                            if callable(commit_fn):
                                commit_fn()
                            return True, pop_val
                    elif node.func.attr == "setdefault" and len(node.args) in (1, 2):
                        dict_target = _eval_dict(node.func.value, env)
                        if dict_target is not None:
                            k_val: Any = _eval_str(node.args[0], env)
                            if k_val is None:
                                k_val = _eval_int(node.args[0], env)
                            if k_val is not None:
                                if k_val in dict_target:
                                    return True, dict_target[k_val]
                                if len(node.args) == 2:
                                    return _eval_any_val(node.args[1], env)
                                return True, None
                fn_eval = env.get("__fn_eval__")
                if callable(fn_eval):
                    found_fn, fn_val = fn_eval(node, env)
                    if found_fn:
                        return True, fn_val
            return False, None

        def _bind_args_defaults(
            args: ast.arguments, fn_env: dict[str, Any], outer_env: dict[str, Any]
        ) -> bool:
            pos_params = list(args.posonlyargs) + list(args.args)
            if args.defaults:
                for arg_node, default_node in zip(
                    pos_params[-len(args.defaults) :], args.defaults
                ):
                    if _expr_tree_matches(default_node, outer_env):
                        return True
                    found, val = _eval_any_val(default_node, outer_env)
                    if found:
                        fn_env[arg_node.arg] = val
            for arg_node, default_node in zip(args.kwonlyargs, args.kw_defaults):
                if default_node is None:
                    continue
                if _expr_tree_matches(default_node, outer_env):
                    return True
                found, val = _eval_any_val(default_node, outer_env)
                if found:
                    fn_env[arg_node.arg] = val
            return False

        def _bind_call_args(
            fn_or_args: ast.FunctionDef | ast.AsyncFunctionDef | ast.arguments,
            call: ast.Call,
            call_env: dict[str, Any],
            fn_env: dict[str, Any],
            *,
            skip_first_pos: bool = False,
        ) -> None:
            fn_args = fn_or_args if isinstance(fn_or_args, ast.arguments) else fn_or_args.args
            pos_params = list(fn_args.posonlyargs) + list(fn_args.args)
            if skip_first_pos and pos_params:
                pos_params = pos_params[1:]
            pos_idx = 0
            for arg_node in call.args:
                if isinstance(arg_node, ast.Starred):
                    seq_val = _eval_seq(arg_node.value, call_env)
                    if seq_val is None:
                        break
                    for item in seq_val:
                        if pos_idx < len(pos_params):
                            fn_env[pos_params[pos_idx].arg] = item
                            pos_idx += 1
                    continue
                if pos_idx < len(pos_params):
                    found, val = _eval_any_val(arg_node, call_env)
                    if found:
                        fn_env[pos_params[pos_idx].arg] = val
                pos_idx += 1

            allowed_kw = {
                a.arg
                for a in (
                    list(fn_args.posonlyargs)
                    + list(fn_args.args)
                    + list(fn_args.kwonlyargs)
                )
            }
            for kw in call.keywords:
                if kw.arg is None:
                    mapping = _eval_dict(kw.value, call_env)
                    if mapping is not None:
                        for k, v in mapping.items():
                            if isinstance(k, str) and k in allowed_kw:
                                fn_env[k] = v
                    continue
                if kw.arg in allowed_kw:
                    found, val = _eval_any_val(kw.value, call_env)
                    if found:
                        fn_env[kw.arg] = val

        def _expr_tree_matches(node: ast.AST, env: dict[str, Any]) -> bool:
            for sub in ast.walk(node):
                if isinstance(
                    sub,
                    (
                        ast.Constant,
                        ast.Name,
                        ast.Attribute,
                        ast.BinOp,
                        ast.JoinedStr,
                        ast.Call,
                        ast.Subscript,
                        ast.NamedExpr,
                        ast.IfExp,
                    ),
                ):
                    if _matches(_eval_str(sub, dict(env))):
                        return True
                    unresolved_ifexps = [
                        n
                        for n in ast.walk(sub)
                        if isinstance(n, ast.IfExp) and _eval_bool(n.test, env) is None
                    ]
                    if unresolved_ifexps:
                        capped = unresolved_ifexps[:4]
                        base_overrides = env.get("__ifexp_overrides__")
                        for combo in itertools.product((True, False), repeat=len(capped)):
                            merged_overrides = (
                                dict(base_overrides)
                                if isinstance(base_overrides, dict)
                                else {}
                            )
                            for if_node, branch_flag in zip(capped, combo):
                                merged_overrides[id(if_node)] = branch_flag
                            branch_env = dict(env)
                            branch_env["__ifexp_overrides__"] = merged_overrides
                            if _matches(_eval_str(sub, branch_env)):
                                return True
                elif isinstance(sub, ast.Lambda):
                    lam_env = dict(env)
                    if _bind_args_defaults(sub.args, lam_env, env):
                        return True
                    if _expr_tree_matches(sub.body, lam_env):
                        return True
            return False

        def _check_fn_header_exprs(
            fn: ast.FunctionDef | ast.AsyncFunctionDef, env: dict[str, Any]
        ) -> bool:
            for dec in fn.decorator_list:
                if _expr_tree_matches(dec, env):
                    return True
            if fn.returns is not None and _expr_tree_matches(fn.returns, env):
                return True
            all_args = (
                list(fn.args.posonlyargs)
                + list(fn.args.args)
                + list(fn.args.kwonlyargs)
            )
            if fn.args.vararg is not None:
                all_args.append(fn.args.vararg)
            if fn.args.kwarg is not None:
                all_args.append(fn.args.kwarg)
            for arg in all_args:
                if arg.annotation is not None and _expr_tree_matches(arg.annotation, env):
                    return True
            for default_node in fn.args.defaults:
                if _expr_tree_matches(default_node, env):
                    return True
            for default_node in fn.args.kw_defaults:
                if default_node is not None and _expr_tree_matches(default_node, env):
                    return True
            return False

        def _check_class_header_exprs(cls_node: ast.ClassDef, env: dict[str, Any]) -> bool:
            for dec in cls_node.decorator_list:
                if _expr_tree_matches(dec, env):
                    return True
            for base in cls_node.bases:
                if _expr_tree_matches(base, env):
                    return True
            for kw in cls_node.keywords:
                if _expr_tree_matches(kw.value, env):
                    return True
            return False

        _UNBOUND = object()

        def _contains_unbound(val: Any) -> bool:
            if val is _UNBOUND:
                return True
            if isinstance(val, (tuple, list)):
                return any(_contains_unbound(item) for item in val)
            if isinstance(val, dict):
                return any(_contains_unbound(item) for item in val.values())
            return False

        def _eval_match_subject(node: ast.AST, env: dict[str, Any]) -> Any:
            probe_env = dict(env)
            found, val = _eval_any_val(node, probe_env)
            if found:
                _sync_eval_env(env, probe_env)
                return val
            if isinstance(node, (ast.Tuple, ast.List)):
                return tuple(_eval_match_subject(elt, env) for elt in node.elts)
            if isinstance(node, ast.Dict):
                mapping: dict[Any, Any] = {}
                unbound_hit = False
                for k_node, v_node in zip(node.keys, node.values):
                    if unbound_hit:
                        if k_node is not None:
                            _commit_expr_side_effects(k_node, env)
                        _commit_expr_side_effects(v_node, env)
                        continue
                    if k_node is None:
                        spread_env = dict(env)
                        other = _eval_dict(v_node, spread_env)
                        if other is None:
                            _commit_expr_side_effects(v_node, env)
                            unbound_hit = True
                            continue
                        _sync_eval_env(env, spread_env)
                        mapping.update(other)
                        continue
                    k_probe = dict(env)
                    k_found, k_val = _eval_any_val(k_node, k_probe)
                    if not k_found or not isinstance(k_val, (str, int, bytes)):
                        _commit_expr_side_effects(k_node, env)
                        _commit_expr_side_effects(v_node, env)
                        unbound_hit = True
                        continue
                    _sync_eval_env(env, k_probe)
                    mapping[k_val] = _eval_match_subject(v_node, env)
                return _UNBOUND if unbound_hit else mapping
            _commit_expr_side_effects(node, env)
            return _UNBOUND

        def _match_pattern(
            pattern: ast.AST, val: Any, env: dict[str, Any]
        ) -> tuple[bool, dict[str, Any]]:
            if hasattr(ast, "MatchAs") and isinstance(pattern, ast.MatchAs):
                if pattern.pattern is not None:
                    ok, next_env = _match_pattern(pattern.pattern, val, env)
                    if not ok:
                        return False, env
                else:
                    next_env = dict(env)
                if pattern.name is not None and val is not _UNBOUND:
                    next_env[pattern.name] = val
                return True, next_env
            if hasattr(ast, "MatchValue") and isinstance(pattern, ast.MatchValue):
                found_p, p_val = _eval_any_val(pattern.value, env)
                if val is _UNBOUND or not found_p or _contains_unbound(val):
                    return True, dict(env)
                if isinstance(val, bool) != isinstance(p_val, bool):
                    return False, env
                if val != p_val:
                    return False, env
                return True, dict(env)
            if hasattr(ast, "MatchSingleton") and isinstance(pattern, ast.MatchSingleton):
                if val is _UNBOUND:
                    return True, dict(env)
                return (val is pattern.value), dict(env)
            if hasattr(ast, "MatchSequence") and isinstance(pattern, ast.MatchSequence):
                if val is _UNBOUND:
                    return True, dict(env)
                if not isinstance(val, (tuple, list)):
                    return False, env
                sub_pats = list(pattern.patterns)
                match_star_cls = getattr(ast, "MatchStar", None)
                star_indices = [
                    idx
                    for idx, sp in enumerate(sub_pats)
                    if match_star_cls is not None and isinstance(sp, match_star_cls)
                ]
                if len(star_indices) > 1:
                    return False, env
                if not star_indices:
                    if len(val) != len(sub_pats):
                        return False, env
                    cur_bind = dict(env)
                    for sp, sv in zip(sub_pats, val):
                        ok, cur_bind = _match_pattern(sp, sv, cur_bind)
                        if not ok:
                            return False, env
                    return True, cur_bind
                s_idx = star_indices[0]
                prefix_pats = sub_pats[:s_idx]
                suffix_pats = sub_pats[s_idx + 1 :]
                if len(val) < len(prefix_pats) + len(suffix_pats):
                    return False, env
                cur_bind = dict(env)
                for sp, sv in zip(prefix_pats, val[: len(prefix_pats)]):
                    ok, cur_bind = _match_pattern(sp, sv, cur_bind)
                    if not ok:
                        return False, env
                end_idx = len(val) - len(suffix_pats) if suffix_pats else len(val)
                star_pat = sub_pats[s_idx]
                if getattr(star_pat, "name", None) is not None:
                    star_items = tuple(val[len(prefix_pats) : end_idx])
                    if not _contains_unbound(star_items):
                        cur_bind[star_pat.name] = star_items
                if suffix_pats:
                    for sp, sv in zip(suffix_pats, val[end_idx:]):
                        ok, cur_bind = _match_pattern(sp, sv, cur_bind)
                        if not ok:
                            return False, env
                return True, cur_bind
            if hasattr(ast, "MatchMapping") and isinstance(pattern, ast.MatchMapping):
                if val is _UNBOUND:
                    return True, dict(env)
                if not isinstance(val, dict):
                    return False, env
                cur_bind = dict(env)
                matched_keys: set[Any] = set()
                for k_node, sub_pat in zip(pattern.keys, pattern.patterns):
                    k_found, k_val = _eval_any_val(k_node, env)
                    if not k_found:
                        return True, cur_bind
                    if k_val not in val:
                        return False, env
                    matched_keys.add(k_val)
                    ok, cur_bind = _match_pattern(sub_pat, val[k_val], cur_bind)
                    if not ok:
                        return False, env
                if pattern.rest is not None:
                    rest_map = {
                        k: v
                        for k, v in val.items()
                        if k not in matched_keys and not _contains_unbound(v)
                    }
                    cur_bind[pattern.rest] = rest_map
                return True, cur_bind
            if hasattr(ast, "MatchOr") and isinstance(pattern, ast.MatchOr):
                if val is _UNBOUND:
                    return True, dict(env)
                for sub_pat in pattern.patterns:
                    ok, sub_env = _match_pattern(sub_pat, val, env)
                    if ok:
                        return True, sub_env
                return False, env
            if hasattr(ast, "MatchClass") and isinstance(pattern, ast.MatchClass):
                builtin_self_match_types: dict[str, tuple[type[Any], ...]] = {
                    "str": (str,),
                    "int": (int,),
                    "bool": (bool,),
                    "float": (float,),
                    "bytes": (bytes, bytearray),
                    "bytearray": (bytes, bytearray),
                    "list": (list, tuple),
                    "tuple": (list, tuple),
                    "dict": (dict,),
                }
                cls_name: str | None = None
                if isinstance(pattern.cls, ast.Name):
                    cls_name = pattern.cls.id
                elif (
                    isinstance(pattern.cls, ast.Attribute)
                    and isinstance(pattern.cls.value, ast.Name)
                    and pattern.cls.value.id == "builtins"
                ):
                    cls_name = pattern.cls.attr
                if cls_name in builtin_self_match_types:
                    if pattern.kwd_attrs or pattern.kwd_patterns or len(pattern.patterns) > 1:
                        return False, env
                    if val is _UNBOUND:
                        return True, dict(env)
                    if not isinstance(val, builtin_self_match_types[cls_name]):
                        return False, env
                    if len(pattern.patterns) == 1:
                        return _match_pattern(pattern.patterns[0], val, env)
                    return True, dict(env)
                if val is not _UNBOUND and cls_name != "object":
                    return False, env
                if cls_name is not None:
                    cls_ns = env.get(f"__cls__:{cls_name}")
                    if isinstance(cls_ns, dict) and not pattern.patterns:
                        cur_bind = dict(env)
                        for k_attr, k_pat in zip(pattern.kwd_attrs, pattern.kwd_patterns):
                            attr_val = cls_ns.get(k_attr, _UNBOUND)
                            ok, cur_bind = _match_pattern(k_pat, attr_val, cur_bind)
                            if not ok:
                                return False, env
                        return True, cur_bind
                return True, dict(env)
            return True, dict(env)

        def _bind_target_value(target: ast.AST, val: Any, env: dict[str, Any]) -> None:
            if isinstance(target, ast.Name):
                env[target.id] = val
            elif isinstance(target, (ast.Tuple, ast.List)):
                seq_items: tuple[Any, ...] | None = None
                if isinstance(val, (tuple, list)):
                    seq_items = tuple(val)
                elif isinstance(val, set) and len(val) <= 1:
                    seq_items = tuple(val)
                elif isinstance(val, str) and len(val) <= 256:
                    seq_items = tuple(val)
                elif isinstance(val, (bytes, bytearray)) and len(val) <= 256:
                    seq_items = tuple(val)
                if seq_items is None:
                    return
                elts = list(target.elts)
                star_indices = [
                    idx for idx, elt in enumerate(elts) if isinstance(elt, ast.Starred)
                ]
                if len(star_indices) > 1:
                    return
                if not star_indices:
                    if len(elts) == len(seq_items):
                        for t_elt, v_item in zip(elts, seq_items):
                            _bind_target_value(t_elt, v_item, env)
                    return
                s_idx = star_indices[0]
                prefix_elts = elts[:s_idx]
                suffix_elts = elts[s_idx + 1 :]
                if len(seq_items) < len(prefix_elts) + len(suffix_elts):
                    return
                for t_elt, v_item in zip(prefix_elts, seq_items[: len(prefix_elts)]):
                    _bind_target_value(t_elt, v_item, env)
                end_idx = len(seq_items) - len(suffix_elts) if suffix_elts else len(seq_items)
                star_elt = elts[s_idx]
                if isinstance(star_elt, ast.Starred):
                    _bind_target_value(
                        star_elt.value,
                        tuple(seq_items[len(prefix_elts) : end_idx]),
                        env,
                    )
                for t_elt, v_item in zip(suffix_elts, seq_items[end_idx:]):
                    _bind_target_value(t_elt, v_item, env)

        def _eval_for_iterable(
            iter_node: ast.AST, env: dict[str, Any]
        ) -> tuple[bool, list[Any]]:
            seq_val = _eval_seq(iter_node, env)
            if seq_val is not None:
                return True, list(seq_val[:64])
            set_val = _eval_set(iter_node, env)
            if set_val is not None and len(set_val) <= 1:
                return True, list(set_val)
            str_val = _eval_str(iter_node, env)
            if str_val is not None:
                return True, list(str_val[:64])
            bytes_val = _eval_bytes(iter_node, env)
            if bytes_val is not None:
                return True, list(bytes_val[:64])
            if isinstance(iter_node, (ast.Tuple, ast.List)):
                items: list[Any] = []
                for elt in iter_node.elts[:64]:
                    found, val = _eval_any_val(elt, env)
                    if not found:
                        return False, []
                    items.append(val)
                return True, items
            if (
                isinstance(iter_node, ast.Call)
                and isinstance(iter_node.func, ast.Name)
                and iter_node.func.id == "enumerate"
                and not iter_node.keywords
                and 1 <= len(iter_node.args) <= 2
            ):
                ok, inner_items = _eval_for_iterable(iter_node.args[0], env)
                if ok:
                    start = 0
                    if len(iter_node.args) == 2:
                        s_int = _eval_int(iter_node.args[1], env)
                        if s_int is None:
                            return False, []
                        start = s_int
                    return True, list(enumerate(inner_items, start))[:64]
            if (
                isinstance(iter_node, ast.Call)
                and isinstance(iter_node.func, ast.Name)
                and iter_node.func.id == "zip"
                and not iter_node.keywords
                and iter_node.args
            ):
                cols: list[list[Any]] = []
                for arg in iter_node.args:
                    ok, col = _eval_for_iterable(arg, env)
                    if not ok:
                        return False, []
                    cols.append(col)
                return True, list(zip(*cols))[:64]
            return False, []

        def _apply_list_mutation(
            stmt: ast.stmt, env: dict[str, Any], defs: list[_DeferredDef] | None = None
        ) -> bool:
            call_node: ast.Call | None = None
            is_expr_stmt = False
            if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
                call_node = stmt.value
                is_expr_stmt = True
            elif isinstance(stmt, (ast.Assign, ast.AnnAssign)) and isinstance(stmt.value, ast.Call):
                call_node = stmt.value
            if call_node is None or not isinstance(call_node.func, ast.Attribute):
                return False
            attr = call_node.func.attr
            if not is_expr_stmt and attr == "pop":
                return False
            if isinstance(call_node.func.value, (ast.Name, ast.Subscript)):
                is_unbound_list = (
                    isinstance(call_node.func.value, ast.Name)
                    and call_node.func.value.id == "list"
                    and call_node.func.value.id not in env
                )
                if is_unbound_list:
                    if not call_node.args or isinstance(call_node.args[0], ast.Starred):
                        return False
                    target_node: ast.AST = call_node.args[0]
                    if not isinstance(target_node, (ast.Name, ast.Subscript)):
                        return False
                    args = call_node.args[1:]
                else:
                    target_node = call_node.func.value
                    args = call_node.args
            else:
                return False
            eval_env = _with_fn_env(env, defs)
            mut_env = dict(eval_env)
            ok_chain, root_name, trail, existing = _resolve_container_chain(
                target_node, mut_env, mut_env
            )
            if not ok_chain or root_name is None:
                return False

            def _commit_mut(new_val: Any) -> bool:
                _sync_eval_env(env, mut_env)
                ok_re, r_name, r_trail, _ = _resolve_container_chain(target_node, env, _with_fn_env(env, defs))
                if ok_re and r_name is not None:
                    _commit_container_chain(env, r_name, r_trail, new_val)
                else:
                    _commit_container_chain(env, root_name, trail, new_val)
                return True

            if isinstance(existing, (tuple, list)):
                if attr == "sort" and len(args) == 0 and len(existing) <= 1000:
                    sort_ok = True
                    sort_rev = False
                    for kw in call_node.keywords:
                        if kw.arg == "reverse":
                            rev_b = _eval_bool(kw.value, mut_env)
                            if rev_b is None:
                                rev_i = _eval_int(kw.value, mut_env)
                                if rev_i is None:
                                    sort_ok = False
                                    break
                                sort_rev = bool(rev_i)
                            else:
                                sort_rev = rev_b
                        elif (
                            kw.arg == "key"
                            and isinstance(kw.value, ast.Constant)
                            and kw.value.value is None
                        ):
                            continue
                        else:
                            sort_ok = False
                            break
                    if sort_ok:
                        try:
                            return _commit_mut(tuple(sorted(existing, reverse=sort_rev)))
                        except TypeError:
                            pass
                    return False
                if call_node.keywords:
                    return False
                if attr == "append" and len(args) == 1:
                    found, val = _eval_any_val(args[0], mut_env)
                    if found:
                        ok_l, _, _, cur_existing = _resolve_container_chain(target_node, mut_env, mut_env)
                        base_seq = cur_existing if ok_l and isinstance(cur_existing, (tuple, list)) else existing
                        return _commit_mut(tuple(base_seq) + (val,))
                elif attr == "extend" and len(args) == 1:
                    seq = _eval_seq(args[0], mut_env)
                    if seq is not None:
                        ok_l, _, _, cur_existing = _resolve_container_chain(target_node, mut_env, mut_env)
                        base_seq = cur_existing if ok_l and isinstance(cur_existing, (tuple, list)) else existing
                        return _commit_mut(tuple(base_seq) + seq)
                elif attr == "insert" and len(args) == 2:
                    idx = _eval_int(args[0], mut_env)
                    found, val = _eval_any_val(args[1], mut_env)
                    if idx is not None and found:
                        ok_l, _, _, cur_existing = _resolve_container_chain(target_node, mut_env, mut_env)
                        base_seq = cur_existing if ok_l and isinstance(cur_existing, (tuple, list)) else existing
                        lst = list(base_seq)
                        lst.insert(idx, val)
                        return _commit_mut(tuple(lst))
                elif attr == "remove" and len(args) == 1:
                    found, val = _eval_any_val(args[0], mut_env)
                    if found:
                        ok_l, _, _, cur_existing = _resolve_container_chain(target_node, mut_env, mut_env)
                        base_seq = cur_existing if ok_l and isinstance(cur_existing, (tuple, list)) else existing
                        lst = list(base_seq)
                        try:
                            lst.remove(val)
                            return _commit_mut(tuple(lst))
                        except ValueError:
                            pass
                elif attr == "pop" and len(args) in (0, 1):
                    lst = list(existing)
                    if lst:
                        if len(args) == 0:
                            lst.pop()
                            return _commit_mut(tuple(lst))
                        else:
                            idx = _eval_int(args[0], mut_env)
                            if idx is not None:
                                try:
                                    ok_l, _, _, cur_existing = _resolve_container_chain(target_node, mut_env, mut_env)
                                    base_seq = cur_existing if ok_l and isinstance(cur_existing, (tuple, list)) else existing
                                    lst = list(base_seq)
                                    lst.pop(idx)
                                    return _commit_mut(tuple(lst))
                                except IndexError:
                                    pass
                elif attr == "reverse" and len(args) == 0:
                    return _commit_mut(tuple(reversed(existing)))
                elif attr == "clear" and len(args) == 0:
                    return _commit_mut(())
                return False

            if isinstance(existing, dict):
                if attr == "setdefault" and not call_node.keywords and len(args) in (1, 2):
                    key_val: Any = _eval_str(args[0], mut_env)
                    if key_val is None:
                        key_val = _eval_int(args[0], mut_env)
                    if key_val is not None and key_val not in existing and len(existing) < 256:
                        if len(args) == 1:
                            updated = dict(existing)
                            updated[key_val] = None
                            return _commit_mut(updated)
                        else:
                            found, def_val = _eval_any_val(args[1], mut_env)
                            if found:
                                ok_d, _, _, cur_d = _resolve_container_chain(target_node, mut_env, mut_env)
                                base_d = cur_d if ok_d and isinstance(cur_d, dict) else existing
                                updated = dict(base_d)
                                updated[key_val] = def_val
                                return _commit_mut(updated)
                elif attr == "update" and len(args) <= 1 and not any(isinstance(a, ast.Starred) for a in args):
                    updated = dict(existing)
                    ok_upd = True
                    if len(args) == 1:
                        other_d = _eval_dict(args[0], mut_env)
                        if other_d is not None:
                            updated.update(other_d)
                        else:
                            pairs = _eval_seq(args[0], mut_env)
                            if pairs is not None and len(pairs) <= 256:
                                for pair in pairs:
                                    if (
                                        not isinstance(pair, (tuple, list))
                                        or len(pair) != 2
                                        or isinstance(pair[0], bool)
                                        or not isinstance(pair[0], (str, int))
                                    ):
                                        ok_upd = False
                                        break
                                    updated[pair[0]] = pair[1]
                            else:
                                ok_upd = False
                    if ok_upd:
                        for kw in call_node.keywords:
                            if kw.arg is None:
                                kw_map = _eval_dict(kw.value, mut_env)
                                if kw_map is None:
                                    ok_upd = False
                                    break
                                updated.update(kw_map)
                            else:
                                found_k, kw_val = _eval_any_val(kw.value, mut_env)
                                if not found_k:
                                    ok_upd = False
                                    break
                                updated[kw.arg] = kw_val
                    if ok_upd and len(updated) <= 256:
                        return _commit_mut(updated)
                elif attr == "pop" and not call_node.keywords and len(args) in (1, 2):
                    key_val = _eval_str(args[0], mut_env)
                    if key_val is None:
                        key_val = _eval_int(args[0], mut_env)
                    if key_val is not None and key_val in existing:
                        updated = dict(existing)
                        updated.pop(key_val, None)
                        return _commit_mut(updated)
                elif attr == "clear" and not call_node.keywords and len(args) == 0:
                    return _commit_mut({})
            if isinstance(existing, set):
                if attr == "pop" and not call_node.keywords and len(args) == 0:
                    if len(existing) == 1:
                        return _commit_mut(set())
                elif attr == "clear" and not call_node.keywords and len(args) == 0:
                    return _commit_mut(set())
                elif attr == "add" and not call_node.keywords and len(args) == 1 and len(existing) < 256:
                    found, val = _eval_any_val(args[0], mut_env)
                    if found:
                        updated_s = set(existing)
                        try:
                            updated_s.add(val)
                        except TypeError:
                            return False
                        return _commit_mut(updated_s)
                elif attr in ("discard", "remove") and not call_node.keywords and len(args) == 1:
                    found, val = _eval_any_val(args[0], mut_env)
                    if found:
                        updated_s = set(existing)
                        try:
                            if attr == "remove" and val not in updated_s:
                                return False
                            updated_s.discard(val)
                        except TypeError:
                            return False
                        return _commit_mut(updated_s)
            return False

        def _assign_value_to_target(
            target: ast.AST,
            assigned: Any,
            env: dict[str, Any],
            defs: list[_DeferredDef] | None = None,
        ) -> None:
            eval_env = _with_fn_env(env, defs)
            if isinstance(target, ast.Name):
                env[target.id] = assigned
            elif isinstance(target, ast.Subscript):
                if not isinstance(target.value, (ast.Name, ast.Subscript)):
                    _commit_target_side_effects(target, eval_env)
                    _sync_eval_env(env, eval_env)
                    return
                chain_env = dict(eval_env)
                ok_chain, root_name, trail, existing = _resolve_container_chain(
                    target.value, env, chain_env
                )
                if not ok_chain or root_name is None:
                    _commit_target_side_effects(target, eval_env)
                    _sync_eval_env(env, eval_env)
                    return
                _sync_eval_env(eval_env, chain_env)
                _sync_eval_env(env, chain_env)
                slice_env = dict(eval_env)
                if isinstance(existing, dict):
                    key_val: Any = _eval_str(target.slice, slice_env)
                    if key_val is None:
                        key_val = _eval_int(target.slice, slice_env)
                    if key_val is not None:
                        _sync_eval_env(env, slice_env)
                        updated = dict(existing)
                        updated[key_val] = assigned
                        _commit_container_chain(env, root_name, trail, updated)
                    else:
                        _commit_expr_side_effects(target.slice, eval_env)
                        _sync_eval_env(env, eval_env)
                elif isinstance(existing, (tuple, list)):
                    if isinstance(target.slice, ast.Slice):
                        low = (
                            _eval_int(target.slice.lower, slice_env)
                            if target.slice.lower is not None
                            else None
                        )
                        up = (
                            _eval_int(target.slice.upper, slice_env)
                            if target.slice.upper is not None
                            else None
                        )
                        stp = (
                            _eval_int(target.slice.step, slice_env)
                            if target.slice.step is not None
                            else None
                        )
                        if (
                            (target.slice.lower is None or low is not None)
                            and (target.slice.upper is None or up is not None)
                            and (target.slice.step is None or (stp is not None and stp != 0))
                            and len(existing) <= 4096
                        ):
                            _sync_eval_env(env, slice_env)
                            rep_items: list[Any] | None = None
                            if isinstance(assigned, (tuple, list)) and len(assigned) <= 4096:
                                rep_items = list(assigned)
                            elif isinstance(assigned, str) and len(assigned) <= 1024:
                                rep_items = list(assigned)
                            elif isinstance(assigned, (bytes, bytearray)) and len(assigned) <= 1024:
                                rep_items = list(assigned)
                            if rep_items is not None:
                                lst = list(existing)
                                try:
                                    lst[low:up:stp] = rep_items
                                    if len(lst) <= 4096:
                                        _commit_container_chain(env, root_name, trail, tuple(lst))
                                except ValueError:
                                    pass
                        else:
                            _commit_expr_side_effects(target.slice, eval_env)
                            _sync_eval_env(env, eval_env)
                    else:
                        idx = _eval_int(target.slice, slice_env)
                        if idx is not None:
                            _sync_eval_env(env, slice_env)
                            if -len(existing) <= idx < len(existing):
                                lst = list(existing)
                                lst[idx] = assigned
                                _commit_container_chain(env, root_name, trail, tuple(lst))
                        else:
                            _commit_expr_side_effects(target.slice, eval_env)
                            _sync_eval_env(env, eval_env)
                else:
                    _commit_expr_side_effects(target.slice, eval_env)
                    _sync_eval_env(env, eval_env)
            elif isinstance(target, ast.Attribute):
                if not isinstance(target.value, ast.Name):
                    _commit_expr_side_effects(target.value, eval_env)
                    _sync_eval_env(env, eval_env)
                    return
                cls_key = f"__cls__:{target.value.id}"
                existing_inst = env.get(target.value.id)
                existing_cls = env.get(cls_key)
                if isinstance(existing_inst, _AstInstance):
                    new_attrs = dict(existing_inst.attrs)
                    new_attrs[target.attr] = assigned
                    new_inst = _AstInstance(existing_inst.cls_name, new_attrs)
                    env[target.value.id] = new_inst
                    if isinstance(existing_cls, dict):
                        env[cls_key] = new_attrs
                elif isinstance(existing_cls, dict):
                    updated_cls = dict(existing_cls)
                    updated_cls[target.attr] = assigned
                    env[cls_key] = updated_cls
            elif isinstance(target, (ast.Tuple, ast.List)):
                seq_items: tuple[Any, ...] | None = None
                if isinstance(assigned, (tuple, list)):
                    seq_items = tuple(assigned)
                elif isinstance(assigned, set) and len(assigned) <= 1:
                    seq_items = tuple(assigned)
                elif isinstance(assigned, str) and len(assigned) <= 256:
                    seq_items = tuple(assigned)
                elif isinstance(assigned, (bytes, bytearray)) and len(assigned) <= 256:
                    seq_items = tuple(assigned)
                if seq_items is None:
                    _commit_target_side_effects(target, eval_env)
                    _sync_eval_env(env, eval_env)
                    return
                elts = list(target.elts)
                star_indices = [
                    idx for idx, elt in enumerate(elts) if isinstance(elt, ast.Starred)
                ]
                if len(star_indices) > 1:
                    _commit_target_side_effects(target, eval_env)
                    _sync_eval_env(env, eval_env)
                    return
                if not star_indices:
                    if len(elts) == len(seq_items):
                        for t_elt, v_item in zip(elts, seq_items):
                            _assign_value_to_target(t_elt, v_item, env, defs)
                    else:
                        _commit_target_side_effects(target, eval_env)
                        _sync_eval_env(env, eval_env)
                    return
                s_idx = star_indices[0]
                prefix_elts = elts[:s_idx]
                suffix_elts = elts[s_idx + 1 :]
                if len(seq_items) < len(prefix_elts) + len(suffix_elts):
                    _commit_target_side_effects(target, eval_env)
                    _sync_eval_env(env, eval_env)
                    return
                for t_elt, v_item in zip(prefix_elts, seq_items[: len(prefix_elts)]):
                    _assign_value_to_target(t_elt, v_item, env, defs)
                end_idx = len(seq_items) - len(suffix_elts) if suffix_elts else len(seq_items)
                star_elt = elts[s_idx]
                if isinstance(star_elt, ast.Starred):
                    _assign_value_to_target(
                        star_elt.value,
                        tuple(seq_items[len(prefix_elts) : end_idx]),
                        env,
                        defs,
                    )
                for t_elt, v_item in zip(suffix_elts, seq_items[end_idx:]):
                    _assign_value_to_target(t_elt, v_item, env, defs)

        def _assign_targets(
            target: ast.AST,
            value: ast.AST,
            env: dict[str, Any],
            defs: list[_DeferredDef] | None = None,
        ) -> bool:
            eval_env = _with_fn_env(env, defs)
            if isinstance(target, (ast.Name, ast.Subscript, ast.Attribute)):
                found, val = _eval_any_val(value, eval_env)
                if found:
                    _sync_eval_env(env, eval_env)
                    _assign_value_to_target(target, val, env, defs)
                    return True
                return False
            elif isinstance(target, (ast.Tuple, ast.List)):
                has_star_target = any(isinstance(e, ast.Starred) for e in target.elts)
                if (
                    not has_star_target
                    and isinstance(value, (ast.Tuple, ast.List))
                    and not any(isinstance(v, ast.Starred) for v in value.elts)
                    and len(target.elts) == len(value.elts)
                ):
                    evaled = [_eval_any_val(v_elt, eval_env) for v_elt in value.elts]
                    if all(found_v for found_v, _ in evaled):
                        _sync_eval_env(env, eval_env)
                        for t_elt, (_, v_val) in zip(target.elts, evaled):
                            _assign_value_to_target(t_elt, v_val, env, defs)
                        return True
                    return False
                seq_val = _eval_seq(value, eval_env)
                if seq_val is None:
                    set_val = _eval_set(value, eval_env)
                    if set_val is not None and len(set_val) <= 1:
                        seq_val = tuple(set_val)
                if seq_val is None:
                    s_val = _eval_str(value, eval_env)
                    if s_val is not None and len(s_val) <= 256:
                        seq_val = tuple(s_val)
                    else:
                        b_val = _eval_bytes(value, eval_env)
                        if b_val is not None and len(b_val) <= 256:
                            seq_val = tuple(b_val)
                if seq_val is not None:
                    _sync_eval_env(env, eval_env)
                    _assign_value_to_target(target, seq_val, env, defs)
                    return True
                return False
            return False

        def _assign_stmt_targets(
            targets: list[ast.AST],
            value: ast.AST,
            env: dict[str, Any],
            defs: list[_DeferredDef] | None = None,
        ) -> bool:
            if len(targets) == 1:
                return _assign_targets(targets[0], value, env, defs)
            eval_env = _with_fn_env(env, defs)
            found, val = _eval_any_val(value, eval_env)
            if found:
                _sync_eval_env(env, eval_env)
                for t in targets:
                    _assign_value_to_target(t, val, env, defs)
                return True
            return False

        def _delete_target(
            target: ast.AST,
            env: dict[str, Any],
            eval_env: dict[str, Any],
        ) -> None:
            if isinstance(target, ast.Name):
                if not target.id.startswith("__"):
                    env.pop(target.id, None)
                    eval_env.pop(target.id, None)
                return
            if isinstance(target, ast.Attribute):
                _commit_expr_side_effects(target.value, eval_env)
                _sync_eval_env(env, eval_env)
                return
            if isinstance(target, ast.Subscript):
                if not isinstance(target.value, (ast.Name, ast.Subscript)):
                    _commit_target_side_effects(target, eval_env)
                    _sync_eval_env(env, eval_env)
                    return
                chain_env = dict(eval_env)
                ok_chain, root_name, trail, existing = _resolve_container_chain(
                    target.value, chain_env, chain_env
                )
                if not ok_chain or root_name is None:
                    _commit_target_side_effects(target, eval_env)
                    _sync_eval_env(env, eval_env)
                    return
                _sync_eval_env(eval_env, chain_env)
                _sync_eval_env(env, chain_env)
                slice_env = dict(eval_env)
                if isinstance(existing, dict):
                    key_val: Any = _eval_str(target.slice, slice_env)
                    if key_val is None:
                        key_val = _eval_int(target.slice, slice_env)
                    if key_val is not None:
                        _sync_eval_env(eval_env, slice_env)
                        _sync_eval_env(env, slice_env)
                        if key_val in existing:
                            updated = dict(existing)
                            updated.pop(key_val, None)
                            _commit_container_chain(eval_env, root_name, trail, updated)
                            _commit_container_chain(env, root_name, trail, updated)
                    else:
                        _commit_expr_side_effects(target.slice, eval_env)
                        _sync_eval_env(env, eval_env)
                elif isinstance(existing, (tuple, list)):
                    if isinstance(target.slice, ast.Slice):
                        low = (
                            _eval_int(target.slice.lower, slice_env)
                            if target.slice.lower is not None
                            else None
                        )
                        up = (
                            _eval_int(target.slice.upper, slice_env)
                            if target.slice.upper is not None
                            else None
                        )
                        stp = (
                            _eval_int(target.slice.step, slice_env)
                            if target.slice.step is not None
                            else None
                        )
                        if (
                            (target.slice.lower is None or low is not None)
                            and (target.slice.upper is None or up is not None)
                            and (target.slice.step is None or (stp is not None and stp != 0))
                            and len(existing) <= 4096
                        ):
                            _sync_eval_env(eval_env, slice_env)
                            _sync_eval_env(env, slice_env)
                            lst = list(existing)
                            del lst[low:up:stp]
                            new_t = tuple(lst)
                            _commit_container_chain(eval_env, root_name, trail, new_t)
                            _commit_container_chain(env, root_name, trail, new_t)
                        else:
                            _commit_expr_side_effects(target.slice, eval_env)
                            _sync_eval_env(env, eval_env)
                    else:
                        idx = _eval_int(target.slice, slice_env)
                        if idx is not None:
                            _sync_eval_env(eval_env, slice_env)
                            _sync_eval_env(env, slice_env)
                            if -len(existing) <= idx < len(existing):
                                lst = list(existing)
                                del lst[idx]
                                new_t = tuple(lst)
                                _commit_container_chain(eval_env, root_name, trail, new_t)
                                _commit_container_chain(env, root_name, trail, new_t)
                        else:
                            _commit_expr_side_effects(target.slice, eval_env)
                            _sync_eval_env(env, eval_env)
                else:
                    _commit_expr_side_effects(target.slice, eval_env)
                    _sync_eval_env(env, eval_env)
            elif isinstance(target, (ast.Tuple, ast.List)):
                for elt in target.elts:
                    _delete_target(elt, env, eval_env)

        def _apply_augassign(
            stmt: ast.AugAssign,
            target_env: dict[str, Any],
            eval_env: dict[str, Any],
            *,
            check_match: bool = False,
        ) -> tuple[bool, bool]:
            if not isinstance(stmt.op, (ast.Add, ast.BitOr)) or not isinstance(
                stmt.target, (ast.Name, ast.Subscript)
            ):
                return False, False
            probe_env = dict(eval_env)
            ok_chain, root_name, trail, lhs_val = _resolve_container_chain(
                stmt.target, target_env, probe_env
            )
            if not ok_chain or root_name is None:
                return False, False
            if isinstance(stmt.op, ast.Add):
                if isinstance(lhs_val, str):
                    rhs = _eval_str(stmt.value, probe_env)
                    if rhs is not None:
                        _sync_eval_env(eval_env, probe_env)
                        _sync_eval_env(target_env, probe_env)
                        combined = lhs_val + rhs
                        _commit_container_chain(target_env, root_name, trail, combined)
                        if check_match and _matches(combined):
                            return True, True
                        return False, True
                elif isinstance(lhs_val, tuple):
                    rhs_seq = _eval_seq(stmt.value, probe_env)
                    if rhs_seq is not None:
                        _sync_eval_env(eval_env, probe_env)
                        _sync_eval_env(target_env, probe_env)
                        _commit_container_chain(target_env, root_name, trail, lhs_val + rhs_seq)
                        return False, True
                elif isinstance(lhs_val, bytes):
                    rhs_bytes = _eval_bytes(stmt.value, probe_env)
                    if rhs_bytes is not None:
                        _sync_eval_env(eval_env, probe_env)
                        _sync_eval_env(target_env, probe_env)
                        _commit_container_chain(target_env, root_name, trail, lhs_val + rhs_bytes)
                        return False, True
            elif isinstance(lhs_val, dict):
                rhs_dict = _eval_dict(stmt.value, probe_env)
                if rhs_dict is None:
                    rhs_pairs = _eval_seq(stmt.value, probe_env)
                    if rhs_pairs is not None and len(rhs_pairs) <= 256:
                        built_rhs: dict[Any, Any] = {}
                        pairs_ok = True
                        for pair in rhs_pairs:
                            if (
                                not isinstance(pair, (tuple, list))
                                or len(pair) != 2
                                or isinstance(pair[0], bool)
                                or not isinstance(pair[0], (str, int))
                            ):
                                pairs_ok = False
                                break
                            built_rhs[pair[0]] = pair[1]
                        if pairs_ok:
                            rhs_dict = built_rhs
                if rhs_dict is not None:
                    _sync_eval_env(eval_env, probe_env)
                    _sync_eval_env(target_env, probe_env)
                    updated_d = dict(lhs_val)
                    updated_d.update(rhs_dict)
                    if len(updated_d) <= 256:
                        _commit_container_chain(target_env, root_name, trail, updated_d)
                    return False, True
            return False, False

        _DeferredDef = tuple[ast.FunctionDef | ast.AsyncFunctionDef, dict[str, Any]]
        _DeferredExpr = tuple[ast.Lambda, dict[str, Any]]
        _DeferredCall = tuple[ast.Call, dict[str, Any]]
        _ScanState = tuple[
            dict[str, Any], list[_DeferredDef], list[_DeferredExpr], list[_DeferredCall]
        ]

        def _eval_user_fn_call(call: ast.Call, call_env: dict[str, Any]) -> tuple[bool, Any]:
            fn_defs = call_env.get("__fn_defs__") or []
            depth = int(call_env.get("__fn_depth__", 0))
            if depth >= 4:
                return False, None
            budget = call_env.get("__fn_budget__")
            if not isinstance(budget, list) or not budget:
                budget = [64]
            if budget[0] <= 0:
                return False, None

            def _exec_fn_return(
                body_stmts: list[ast.stmt], cur_fn_env: dict[str, Any], steps_left: list[int]
            ) -> tuple[bool, Any]:
                for s in body_stmts:
                    if steps_left[0] <= 0:
                        return False, None
                    steps_left[0] -= 1
                    if isinstance(s, ast.Return):
                        if s.value is None:
                            return True, None
                        return _eval_any_val(s.value, cur_fn_env)
                    if isinstance(s, ast.FunctionDef):
                        cur_defs_list = list(cur_fn_env.get("__fn_defs__") or ())
                        cur_defs_list.append((s, dict(cur_fn_env)))
                        cur_fn_env["__fn_defs__"] = cur_defs_list
                    elif isinstance(s, ast.Assign):
                        assigned_ok = _assign_stmt_targets(s.targets, s.value, cur_fn_env)
                        mutated = _apply_list_mutation(s, cur_fn_env)
                        if not assigned_ok and not mutated:
                            fresh_assign_env = dict(cur_fn_env)
                            _commit_expr_side_effects(s.value, fresh_assign_env)
                            for t in s.targets:
                                _commit_target_side_effects(t, fresh_assign_env)
                            _sync_eval_env(cur_fn_env, fresh_assign_env)
                        elif not assigned_ok and mutated:
                            fresh_target_env = dict(cur_fn_env)
                            for t in s.targets:
                                _commit_target_side_effects(t, fresh_target_env)
                            _sync_eval_env(cur_fn_env, fresh_target_env)
                    elif isinstance(s, ast.AnnAssign) and s.value is not None:
                        assigned_ok = _assign_targets(s.target, s.value, cur_fn_env)
                        mutated = _apply_list_mutation(s, cur_fn_env)
                        if not assigned_ok and not mutated:
                            fresh_ann_env = dict(cur_fn_env)
                            _commit_expr_side_effects(s.value, fresh_ann_env)
                            _commit_target_side_effects(s.target, fresh_ann_env)
                            _sync_eval_env(cur_fn_env, fresh_ann_env)
                        elif not assigned_ok and mutated:
                            fresh_target_env = dict(cur_fn_env)
                            _commit_target_side_effects(s.target, fresh_target_env)
                            _sync_eval_env(cur_fn_env, fresh_target_env)
                    elif isinstance(s, ast.AugAssign):
                        aug_fn_env = dict(cur_fn_env)
                        _aug_m, aug_applied = _apply_augassign(
                            s, cur_fn_env, aug_fn_env, check_match=False
                        )
                        if not aug_applied:
                            fresh_aug_env = dict(cur_fn_env)
                            _commit_expr_side_effects(s.value, fresh_aug_env)
                            _commit_target_side_effects(s.target, fresh_aug_env)
                            _sync_eval_env(cur_fn_env, fresh_aug_env)
                    elif isinstance(s, ast.Delete):
                        for t in s.targets:
                            _delete_target(t, cur_fn_env, cur_fn_env)
                    elif isinstance(s, ast.If):
                        if_fn_env = dict(cur_fn_env)
                        cond_v = _eval_bool(s.test, if_fn_env)
                        if cond_v is None:
                            fresh_if_env = dict(cur_fn_env)
                            _commit_expr_side_effects(s.test, fresh_if_env)
                            _sync_eval_env(cur_fn_env, fresh_if_env)
                        else:
                            _sync_eval_env(cur_fn_env, if_fn_env)
                        if cond_v is True:
                            has_r, ret_v = _exec_fn_return(s.body, cur_fn_env, steps_left)
                            if has_r:
                                return True, ret_v
                        elif cond_v is False:
                            has_r, ret_v = _exec_fn_return(s.orelse, cur_fn_env, steps_left)
                            if has_r:
                                return True, ret_v
                        else:
                            b_env = dict(cur_fn_env)
                            e_env = dict(cur_fn_env)
                            b_r, b_v = _exec_fn_return(s.body, b_env, steps_left)
                            e_r, e_v = _exec_fn_return(s.orelse, e_env, steps_left)
                            if b_r and e_r and b_v == e_v and type(b_v) is type(e_v):
                                return True, b_v
                    elif isinstance(s, ast.For):
                        for_fn_env = dict(cur_fn_env)
                        has_it, it_items = _eval_for_iterable(s.iter, for_fn_env)
                        if has_it:
                            _sync_eval_env(cur_fn_env, for_fn_env)
                            for item in it_items[:32]:
                                _bind_target_value(s.target, item, cur_fn_env)
                                has_r, ret_v = _exec_fn_return(s.body, cur_fn_env, steps_left)
                                if has_r:
                                    return True, ret_v
                            if s.orelse:
                                has_r, ret_v = _exec_fn_return(s.orelse, cur_fn_env, steps_left)
                                if has_r:
                                    return True, ret_v
                        else:
                            fresh_for_env = dict(cur_fn_env)
                            _commit_expr_side_effects(s.iter, fresh_for_env)
                            _sync_eval_env(cur_fn_env, fresh_for_env)
                            if s.orelse:
                                has_r, ret_v = _exec_fn_return(s.orelse, dict(cur_fn_env), steps_left)
                                if has_r:
                                    return True, ret_v
                    elif isinstance(s, ast.While):
                        while_fn_env = dict(cur_fn_env)
                        cond_v = _eval_bool(s.test, while_fn_env)
                        if cond_v is None:
                            fresh_while_env = dict(cur_fn_env)
                            _commit_expr_side_effects(s.test, fresh_while_env)
                            _sync_eval_env(cur_fn_env, fresh_while_env)
                        else:
                            _sync_eval_env(cur_fn_env, while_fn_env)
                        if cond_v is False:
                            if s.orelse:
                                has_r, ret_v = _exec_fn_return(s.orelse, cur_fn_env, steps_left)
                                if has_r:
                                    return True, ret_v
                        elif cond_v is True:
                            b_r, b_v = _exec_fn_return(s.body, dict(cur_fn_env), steps_left)
                            if b_r:
                                return True, b_v
                    elif isinstance(s, (ast.With, ast.AsyncWith)):
                        for item in s.items:
                            ctx_fn_env = dict(cur_fn_env)
                            _commit_expr_side_effects(item.context_expr, ctx_fn_env)
                            if item.optional_vars is not None:
                                _commit_target_side_effects(item.optional_vars, ctx_fn_env)
                            _sync_eval_env(cur_fn_env, ctx_fn_env)
                        has_r, ret_v = _exec_fn_return(s.body, cur_fn_env, steps_left)
                        if has_r:
                            return True, ret_v
                    elif isinstance(
                        s,
                        (ast.Try, ast.TryStar) if hasattr(ast, "TryStar") else (ast.Try,),
                    ):
                        fin_body = getattr(s, "finalbody", [])
                        if fin_body:
                            f_r, f_v = _exec_fn_return(fin_body, dict(cur_fn_env), steps_left)
                            if f_r:
                                return True, f_v
                        try_env = dict(cur_fn_env)
                        t_r, t_v = _exec_fn_return(s.body, try_env, steps_left)  # type: ignore[attr-defined]
                        if t_r:
                            return True, t_v
                        orelse_body = getattr(s, "orelse", [])
                        if orelse_body:
                            o_r, o_v = _exec_fn_return(orelse_body, try_env, steps_left)
                            if o_r:
                                return True, o_v
                        for handler in getattr(s, "handlers", []):
                            h_r, h_v = _exec_fn_return(handler.body, dict(cur_fn_env), steps_left)
                            if h_r:
                                return True, h_v
                        cur_fn_env.update(try_env)
                    elif hasattr(ast, "Match") and isinstance(s, ast.Match):
                        subj_fn_env = dict(cur_fn_env)
                        subject_val = _eval_match_subject(s.subject, subj_fn_env)
                        _sync_eval_env(cur_fn_env, subj_fn_env)
                        subject_fully_known = not _contains_unbound(subject_val)
                        matched_returns: list[tuple[bool, Any, dict[str, Any]]] = []
                        has_catchall = False
                        for case in s.cases:
                            pat_matched, case_env = _match_pattern(
                                case.pattern, subject_val, cur_fn_env
                            )
                            if not pat_matched:
                                continue
                            pattern_only_keys = set(case_env.keys()) - set(cur_fn_env.keys())
                            guard_val: bool | None = None
                            if case.guard is not None:
                                guard_fn_env = dict(case_env)
                                guard_val = _eval_bool(case.guard, guard_fn_env)
                                if guard_val is None:
                                    fresh_guard_env = dict(case_env)
                                    _commit_expr_side_effects(case.guard, fresh_guard_env)
                                    _sync_eval_env(case_env, fresh_guard_env)
                                    for k, v in fresh_guard_env.items():
                                        if k not in pattern_only_keys and not k.startswith(("__fn_", "__ifexp_")):
                                            cur_fn_env[k] = v
                                else:
                                    _sync_eval_env(case_env, guard_fn_env)
                                    for k, v in guard_fn_env.items():
                                        if k not in pattern_only_keys and not k.startswith(("__fn_", "__ifexp_")):
                                            cur_fn_env[k] = v
                                if guard_val is False:
                                    continue
                            c_env = dict(case_env)
                            c_r, c_v = _exec_fn_return(case.body, c_env, steps_left)
                            matched_returns.append((c_r, c_v, c_env))
                            if subject_fully_known and (case.guard is None or guard_val is True):
                                has_catchall = True
                                break
                            if (
                                case.guard is None
                                and isinstance(case.pattern, ast.MatchAs)
                                and case.pattern.pattern is None
                            ):
                                has_catchall = True
                                break
                        if has_catchall and len(matched_returns) == 1:
                            c_r, c_v, c_env = matched_returns[0]
                            cur_fn_env.update(c_env)
                            if c_r:
                                return True, c_v
                        elif matched_returns:
                            returning = [(c_r, c_v) for c_r, c_v, _ in matched_returns if c_r]
                            if len(returning) == len(matched_returns) and has_catchall:
                                first_v = returning[0][1]
                                if all(v == first_v and type(v) is type(first_v) for _, v in returning):
                                    return True, first_v
                            elif len(returning) == 1 and subject_fully_known:
                                return True, returning[0][1]
                    elif isinstance(s, ast.Assert):
                        assert_fn_env = dict(cur_fn_env)
                        cond_a = _eval_bool(s.test, assert_fn_env)
                        if cond_a is None:
                            fresh_a_env = dict(cur_fn_env)
                            _commit_expr_side_effects(s.test, fresh_a_env)
                            if s.msg is not None:
                                _commit_expr_side_effects(s.msg, fresh_a_env)
                            _sync_eval_env(cur_fn_env, fresh_a_env)
                        else:
                            if cond_a is False and s.msg is not None:
                                _commit_expr_side_effects(s.msg, assert_fn_env)
                            _sync_eval_env(cur_fn_env, assert_fn_env)
                    elif isinstance(s, ast.Raise):
                        raise_fn_env = dict(cur_fn_env)
                        if s.exc is not None:
                            _commit_expr_side_effects(s.exc, raise_fn_env)
                        if s.cause is not None:
                            _commit_expr_side_effects(s.cause, raise_fn_env)
                        _sync_eval_env(cur_fn_env, raise_fn_env)
                    elif isinstance(s, ast.Expr):
                        if not _apply_list_mutation(s, cur_fn_env):
                            expr_fn_env = dict(cur_fn_env)
                            _commit_expr_side_effects(s.value, expr_fn_env)
                            _sync_eval_env(cur_fn_env, expr_fn_env)
                    elif isinstance(s, ast.Pass):
                        continue
                return False, None

            # 1. Bound lambda variable / IIFE / callable expression
            callee_lam: _AstLambda | None = None
            if isinstance(call.func, ast.Name):
                bound_val = call_env.get(call.func.id)
                if isinstance(bound_val, _AstLambda):
                    callee_lam = bound_val
            elif isinstance(call.func, ast.Lambda):
                callee_lam = _AstLambda(call.func, call_env)
            elif isinstance(call.func, (ast.Subscript, ast.Attribute)):
                found_callee, callee_val = _eval_any_val(call.func, call_env)
                if found_callee and isinstance(callee_val, _AstLambda):
                    callee_lam = callee_val

            if callee_lam is not None:
                budget[0] -= 1
                lam_env: dict[str, Any] = {
                    k: v
                    for k, v in callee_lam.closure_env.items()
                    if not k.startswith("__fn_") and k != "__ifexp_overrides__"
                }
                for k, v in call_env.items():
                    if not k.startswith("__fn_") and k != "__ifexp_overrides__":
                        lam_env[k] = v
                lam_env["__fn_defs__"] = fn_defs
                lam_env["__fn_eval__"] = _eval_user_fn_call
                lam_env["__fn_depth__"] = depth + 1
                lam_env["__fn_budget__"] = budget
                _bind_args_defaults(callee_lam.node.args, lam_env, lam_env)
                _bind_call_args(callee_lam.node.args, call, call_env, lam_env)
                return _eval_any_val(callee_lam.node.body, lam_env)

            # 2. Class instantiation C(...)
            if isinstance(call.func, ast.Name) and f"__cls_def__:{call.func.id}" in call_env:
                cls_name, class_attrs, class_methods = call_env[f"__cls_def__:{call.func.id}"]
                budget[0] -= 1
                inst = _AstInstance(cls_name, dict(class_attrs))
                init_entry = class_methods.get("__init__")
                if init_entry is not None:
                    init_fn, init_def_env = init_entry
                    init_env: dict[str, Any] = {
                        k: v
                        for k, v in init_def_env.items()
                        if not k.startswith("__fn_") and k != "__ifexp_overrides__"
                    }
                    for k, v in call_env.items():
                        if not k.startswith("__fn_") and k != "__ifexp_overrides__":
                            init_env[k] = v
                    init_env["__fn_defs__"] = fn_defs
                    init_env["__fn_eval__"] = _eval_user_fn_call
                    init_env["__fn_depth__"] = depth + 1
                    init_env["__fn_budget__"] = budget
                    pos_p = list(init_fn.args.posonlyargs) + list(init_fn.args.args)
                    self_name = pos_p[0].arg if pos_p else None
                    if self_name is not None:
                        init_env[self_name] = inst
                        init_env[f"__cls__:{self_name}"] = inst.attrs
                    _bind_args_defaults(init_fn.args, init_env, init_env)
                    _bind_call_args(init_fn, call, call_env, init_env, skip_first_pos=bool(pos_p))
                    _exec_fn_return(init_fn.body, init_env, [64])
                    if self_name is not None and isinstance(init_env.get(self_name), _AstInstance):
                        inst = init_env[self_name]
                return True, inst

            # 3. Instance method call (c.get(), C().get(), self.get()) or class method call (C.get())
            matched_entry: tuple[ast.FunctionDef, dict[str, Any], bool, _AstInstance | None] | None = None
            if isinstance(call.func, ast.Name):
                for fn, def_env in reversed(fn_defs):
                    if isinstance(fn, ast.FunctionDef) and fn.name == call.func.id:
                        matched_entry = (fn, def_env, False, None)
                        break
            elif isinstance(call.func, ast.Attribute):
                inst_obj: _AstInstance | None = None
                if isinstance(call.func.value, ast.Name):
                    v = call_env.get(call.func.value.id)
                    if isinstance(v, _AstInstance):
                        inst_obj = v
                elif isinstance(call.func.value, ast.Call):
                    sub_env = dict(call_env)
                    sub_env["__fn_depth__"] = depth + 1
                    sub_env["__fn_budget__"] = budget
                    sub_env["__fn_eval__"] = _eval_user_fn_call
                    found_inst, maybe_inst = _eval_user_fn_call(call.func.value, sub_env)
                    if found_inst and isinstance(maybe_inst, _AstInstance):
                        inst_obj = maybe_inst
                elif isinstance(call.func.value, ast.Attribute):
                    found_a, maybe_a = _resolve_class_attr(call.func.value, call_env)
                    if found_a and isinstance(maybe_a, _AstInstance):
                        inst_obj = maybe_a

                if inst_obj is not None and f"__cls_def__:{inst_obj.cls_name}" in call_env:
                    _, _, class_methods = call_env[f"__cls_def__:{inst_obj.cls_name}"]
                    m_entry = class_methods.get(call.func.attr)
                    if m_entry is not None:
                        fn, def_env = m_entry
                        pos_p = list(fn.args.posonlyargs) + list(fn.args.args)
                        is_static = any(
                            isinstance(d, ast.Name) and d.id == "staticmethod"
                            for d in fn.decorator_list
                        )
                        skip_first = bool(not is_static and pos_p)
                        matched_entry = (fn, def_env, skip_first, None if is_static else inst_obj)

                if matched_entry is None and isinstance(call.func.value, ast.Name):
                    cls_def_key = f"__cls_def__:{call.func.value.id}"
                    if cls_def_key in call_env:
                        _, _, class_methods = call_env[cls_def_key]
                        m_entry = class_methods.get(call.func.attr)
                        if m_entry is not None:
                            fn, def_env = m_entry
                            pos_p = list(fn.args.posonlyargs) + list(fn.args.args)
                            is_static = any(
                                isinstance(d, ast.Name) and d.id == "staticmethod"
                                for d in fn.decorator_list
                            )
                            skip_first = bool(
                                not is_static and pos_p and pos_p[0].arg in ("self", "cls")
                            )
                            matched_entry = (fn, def_env, skip_first, None)
                    cls_key = f"__cls__:{call.func.value.id}"
                    if matched_entry is None and cls_key in call_env:
                        for fn, def_env in reversed(fn_defs):
                            if isinstance(fn, ast.FunctionDef) and fn.name == call.func.attr:
                                pos_p = list(fn.args.posonlyargs) + list(fn.args.args)
                                is_static = any(
                                    isinstance(d, ast.Name) and d.id == "staticmethod"
                                    for d in fn.decorator_list
                                )
                                skip_first = bool(
                                    not is_static and pos_p and pos_p[0].arg in ("self", "cls")
                                )
                                matched_entry = (fn, def_env, skip_first, None)
                                break

            if matched_entry is None:
                return False, None

            fn, def_env, skip_first_pos, bound_inst = matched_entry
            budget[0] -= 1

            fn_env: dict[str, Any] = {
                k: v
                for k, v in def_env.items()
                if not k.startswith("__fn_") and k != "__ifexp_overrides__"
            }
            for k, v in call_env.items():
                if not k.startswith("__fn_") and k != "__ifexp_overrides__":
                    fn_env[k] = v
            fn_env["__fn_defs__"] = fn_defs
            fn_env["__fn_eval__"] = _eval_user_fn_call
            fn_env["__fn_depth__"] = depth + 1
            fn_env["__fn_budget__"] = budget
            if bound_inst is not None:
                pos_p = list(fn.args.posonlyargs) + list(fn.args.args)
                if pos_p:
                    inst_copy = _AstInstance(bound_inst.cls_name, dict(bound_inst.attrs))
                    fn_env[pos_p[0].arg] = inst_copy
                    fn_env[f"__cls__:{pos_p[0].arg}"] = inst_copy.attrs

            _bind_args_defaults(fn.args, fn_env, fn_env)
            _bind_call_args(fn, call, call_env, fn_env, skip_first_pos=skip_first_pos)

            return _exec_fn_return(fn.body, fn_env, [64])

        def _with_fn_env(
            base_env: dict[str, Any], defs: list[_DeferredDef] | None
        ) -> dict[str, Any]:
            out = dict(base_env)
            if defs:
                out["__fn_defs__"] = defs
            out["__fn_eval__"] = _eval_user_fn_call
            if "__fn_depth__" not in out:
                out["__fn_depth__"] = 0
            if "__fn_budget__" not in out:
                out["__fn_budget__"] = [64]
            return out

        def _collect_lambdas(node: ast.AST) -> list[ast.Lambda]:
            return [sub for sub in ast.walk(node) if isinstance(sub, ast.Lambda)]

        def _collect_calls(node: ast.AST) -> list[ast.Call]:
            return [sub for sub in ast.walk(node) if isinstance(sub, ast.Call)]

        def _state_key(
            st_env: dict[str, Any],
            st_defs: list[_DeferredDef],
            st_exprs: list[_DeferredExpr],
            st_calls: list[_DeferredCall],
        ) -> tuple[Any, ...]:
            env_key = tuple(sorted((k, repr(v)) for k, v in st_env.items()))
            def_key = tuple(
                (id(fn), tuple(sorted((k, repr(v)) for k, v in denv.items())))
                for fn, denv in st_defs
            )
            expr_key = tuple(
                (id(ex), tuple(sorted((k, repr(v)) for k, v in eenv.items())))
                for ex, eenv in st_exprs
            )
            call_key = tuple(
                (id(cl), tuple(sorted((k, repr(v)) for k, v in cenv.items())))
                for cl, cenv in st_calls
            )
            return (env_key, def_key, expr_key, call_key)

        def _dedupe_states(
            states: list[_ScanState],
            cap: int = 32,
        ) -> list[_ScanState]:
            deduped: list[_ScanState] = []
            seen: set[tuple[Any, ...]] = set()
            for st_env, st_defs, st_exprs, st_calls in states:
                key = _state_key(st_env, st_defs, st_exprs, st_calls)
                if key not in seen:
                    seen.add(key)
                    deduped.append((st_env, st_defs, st_exprs, st_calls))
                    if len(deduped) >= cap:
                        break
            return deduped

        def _merge_states(states: list[_ScanState]) -> _ScanState:
            merged_env: dict[str, Any] = {}
            merged_defs: list[_DeferredDef] = []
            merged_exprs: list[_DeferredExpr] = []
            merged_calls: list[_DeferredCall] = []
            seen_defs: set[tuple[int, tuple[tuple[str, str], ...]]] = set()
            seen_exprs: set[tuple[int, tuple[tuple[str, str], ...]]] = set()
            seen_calls: set[tuple[int, tuple[tuple[str, str], ...]]] = set()
            for st_env, st_defs, st_exprs, st_calls in states:
                merged_env.update(st_env)
                for fn, denv in st_defs:
                    dk = (id(fn), tuple(sorted((k, repr(v)) for k, v in denv.items())))
                    if dk not in seen_defs:
                        seen_defs.add(dk)
                        merged_defs.append((fn, denv))
                for ex, eenv in st_exprs:
                    ek = (id(ex), tuple(sorted((k, repr(v)) for k, v in eenv.items())))
                    if ek not in seen_exprs:
                        seen_exprs.add(ek)
                        merged_exprs.append((ex, eenv))
                for cl, cenv in st_calls:
                    ck = (id(cl), tuple(sorted((k, repr(v)) for k, v in cenv.items())))
                    if ck not in seen_calls:
                        seen_calls.add(ck)
                        merged_calls.append((cl, cenv))
            return (merged_env, merged_defs, merged_exprs, merged_calls)

        def _combine_branch_states(
            states: list[_ScanState],
            fork_budget: list[int],
            cap: int = 32,
        ) -> list[_ScanState]:
            deduped = _dedupe_states(states, cap=cap)
            if len(deduped) <= 1:
                return deduped
            if fork_budget[0] > 0:
                allowed_extra = min(fork_budget[0], len(deduped) - 1)
                fork_budget[0] -= allowed_extra
                keep = 1 + allowed_extra
                if keep < len(deduped):
                    tail_merged = _merge_states(deduped[keep - 1 :])
                    return deduped[: keep - 1] + [tail_merged]
                return deduped
            return [_merge_states(deduped)]

        def _commit_target_side_effects(
            target: ast.AST, env: dict[str, Any], depth: int = 0
        ) -> None:
            if depth >= 32:
                return
            if isinstance(target, ast.Name):
                return
            if isinstance(target, ast.Attribute):
                _commit_expr_side_effects(target.value, env, depth + 1)
                return
            if isinstance(target, ast.Subscript):
                _commit_expr_side_effects(target.value, env, depth + 1)
                _commit_expr_side_effects(target.slice, env, depth + 1)
                return
            if isinstance(target, ast.Starred):
                _commit_target_side_effects(target.value, env, depth + 1)
                return
            if isinstance(target, (ast.Tuple, ast.List)):
                for elt in target.elts:
                    _commit_target_side_effects(elt, env, depth + 1)
                return

        def _commit_comp_side_effects(
            comp_node: ast.ListComp | ast.SetComp | ast.DictComp,
            env: dict[str, Any],
            depth: int,
        ) -> None:
            if depth >= 32 or not comp_node.generators:
                return
            if any(g.is_async for g in comp_node.generators):
                return

            def _collect_t_names(target: ast.AST) -> set[str]:
                return {sub.id for sub in ast.walk(target) if isinstance(sub, ast.Name)}

            def _sync_comp_outer(
                outer_env: dict[str, Any], comp_env: dict[str, Any], bound: set[str]
            ) -> None:
                for k, v in comp_env.items():
                    if k not in bound and not k.startswith(("__fn_", "__ifexp_")):
                        outer_env[k] = v

            def _walk_gen(gen_idx: int, cur_comp_env: dict[str, Any]) -> None:
                if gen_idx == len(comp_node.generators):
                    if isinstance(comp_node, ast.DictComp):
                        _commit_expr_side_effects(comp_node.key, cur_comp_env, depth + 1)
                        _commit_expr_side_effects(comp_node.value, cur_comp_env, depth + 1)
                    else:
                        _commit_expr_side_effects(comp_node.elt, cur_comp_env, depth + 1)
                    return
                comp = comp_node.generators[gen_idx]
                iter_env = dict(cur_comp_env)
                has_known_iter, iter_items = _eval_for_iterable(comp.iter, iter_env)
                if not has_known_iter:
                    _commit_expr_side_effects(comp.iter, cur_comp_env, depth + 1)
                    return
                _sync_eval_env(cur_comp_env, iter_env)
                bound_names = _collect_t_names(comp.target)
                for item in iter_items[:64]:
                    step_env = dict(cur_comp_env)
                    _bind_target_value(comp.target, item, step_env)
                    keep = True
                    for if_node in comp.ifs:
                        if_probe = dict(step_env)
                        cond_val = _eval_bool(if_node, if_probe)
                        if cond_val is None:
                            _commit_expr_side_effects(if_node, step_env, depth + 1)
                            keep = False
                            break
                        _sync_eval_env(step_env, if_probe)
                        if not cond_val:
                            keep = False
                            break
                    if keep:
                        _walk_gen(gen_idx + 1, step_env)
                    _sync_comp_outer(cur_comp_env, step_env, bound_names)

            comp_root = dict(env)
            all_bound: set[str] = set()
            for g in comp_node.generators:
                all_bound.update(_collect_t_names(g.target))
            _walk_gen(0, comp_root)
            _sync_comp_outer(env, comp_root, all_bound)

        def _commit_expr_side_effects(
            node: ast.AST, env: dict[str, Any], depth: int = 0
        ) -> None:
            if depth >= 32:
                return
            if isinstance(node, (ast.Lambda, ast.GeneratorExp)):
                return
            if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp)):
                _commit_comp_side_effects(node, env, depth + 1)
                return
            if isinstance(node, ast.IfExp):
                test_env = dict(env)
                cond = _eval_bool(node.test, test_env)
                if cond is None:
                    _commit_expr_side_effects(node.test, env, depth + 1)
                else:
                    _sync_eval_env(env, test_env)
                if cond is True:
                    _commit_expr_side_effects(node.body, env, depth + 1)
                elif cond is False:
                    _commit_expr_side_effects(node.orelse, env, depth + 1)
                return
            if isinstance(node, ast.BoolOp):
                for val_node in node.values:
                    val_env = dict(env)
                    cond = _eval_bool(val_node, val_env)
                    if cond is None:
                        _commit_expr_side_effects(val_node, env, depth + 1)
                    else:
                        _sync_eval_env(env, val_env)
                    if isinstance(node.op, ast.And) and cond is not True:
                        break
                    if isinstance(node.op, ast.Or) and cond is not False:
                        break
                return
            if isinstance(node, ast.NamedExpr):
                _commit_expr_side_effects(node.value, env, depth + 1)
                return
            if isinstance(node, ast.Call):
                if (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr == "pop"
                    and not node.keywords
                    and not any(isinstance(a, ast.Starred) for a in node.args)
                ):
                    found_p, _pop_val, commit_fn = _eval_pop_value(
                        node, env, _eval_any_val
                    )
                    if found_p and callable(commit_fn):
                        commit_fn()
                    return
                fn_eval = env.get("__fn_eval__")
                fn_defs = env.get("__fn_defs__") or ()
                if (
                    callable(fn_eval)
                    and isinstance(node.func, ast.Name)
                    and any(fn.name == node.func.id for fn, _ in fn_defs)
                ):
                    fn_eval(node, env)
                    return
                _commit_expr_side_effects(node.func, env, depth + 1)
                for arg in node.args:
                    _commit_expr_side_effects(
                        arg.value if isinstance(arg, ast.Starred) else arg,
                        env,
                        depth + 1,
                    )
                for kw in node.keywords:
                    _commit_expr_side_effects(kw.value, env, depth + 1)
                return
            if isinstance(node, ast.Dict):
                for k_node, v_node in zip(node.keys, node.values):
                    if k_node is not None:
                        _commit_expr_side_effects(k_node, env, depth + 1)
                    _commit_expr_side_effects(v_node, env, depth + 1)
                return
            for child in ast.iter_child_nodes(node):
                _commit_expr_side_effects(child, env, depth + 1)

        seen_call_scans: set[tuple[int, int, tuple[tuple[str, str], ...]]] = set()
        seen_def_scans: set[tuple[int, tuple[tuple[str, str], ...]]] = set()

        def _scan_call_with_fn(
            call: ast.Call,
            call_env: dict[str, Any],
            fn: ast.FunctionDef | ast.AsyncFunctionDef,
            base_env: dict[str, Any],
            *,
            fork_budget: list[int],
            call_depth: int,
            skip_first_pos: bool,
            sibling_defs: list[_DeferredDef] | None = None,
        ) -> bool:
            if call_depth >= 4:
                return False
            fn_env = dict(base_env)
            if _bind_args_defaults(fn.args, fn_env, _with_fn_env(base_env, sibling_defs)):
                return True
            _bind_call_args(
                fn,
                call,
                _with_fn_env(call_env, sibling_defs),
                fn_env,
                skip_first_pos=skip_first_pos,
            )
            scan_key = (id(fn), call_depth, tuple(sorted((k, repr(v)) for k, v in fn_env.items())))
            if scan_key in seen_call_scans:
                return False
            if len(seen_call_scans) < 256:
                seen_call_scans.add(scan_key)
            matched, _ = _scan_block(
                fn.body,
                fn_env,
                fork_budget=fork_budget,
                extra_deferred=list(sibling_defs or ()),
                extra_deferred_exprs=[],
                extra_deferred_calls=[],
                check_deferred=True,
                call_depth=call_depth + 1,
            )
            return matched

        def _scan_block(
            stmts: list[ast.stmt],
            env: dict[str, Any],
            *,
            fork_budget: list[int],
            extra_deferred: list[_DeferredDef] | None = None,
            extra_deferred_exprs: list[_DeferredExpr] | None = None,
            extra_deferred_calls: list[_DeferredCall] | None = None,
            check_deferred: bool = True,
            call_depth: int = 0,
        ) -> tuple[bool, list[_ScanState]]:
            try_types: tuple[type[ast.stmt], ...] = (
                (ast.Try, ast.TryStar) if hasattr(ast, "TryStar") else (ast.Try,)
            )
            match_types: tuple[type[ast.stmt], ...] = (
                (ast.Match,) if hasattr(ast, "Match") else ()
            )
            compound_types: tuple[type[ast.stmt], ...] = (
                ast.FunctionDef,
                ast.AsyncFunctionDef,
                ast.ClassDef,
                ast.If,
                ast.For,
                ast.AsyncFor,
                ast.While,
                ast.With,
                ast.AsyncWith,
                *try_types,
                *match_types,
            )
            incoming_extra_ids = {id(d_fn) for d_fn, _ in (extra_deferred or ())}
            active_states: list[_ScanState] = [
                (
                    dict(env),
                    list(extra_deferred or ()),
                    list(extra_deferred_exprs or ()),
                    list(extra_deferred_calls or ()),
                )
            ]

            for stmt in stmts:
                next_states: list[_ScanState] = []
                for cur_env, cur_defs, cur_exprs, cur_calls in active_states:
                    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        if _check_fn_header_exprs(stmt, _with_fn_env(cur_env, cur_defs)):
                            return True, []
                        next_states.append(
                            (
                                cur_env,
                                cur_defs + [(stmt, dict(cur_env))],
                                cur_exprs,
                                cur_calls,
                            )
                        )
                        continue
                    if isinstance(stmt, ast.Assign):
                        if _expr_tree_matches(stmt.value, _with_fn_env(cur_env, cur_defs)):
                            return True, []
                        assigned_ok = _assign_stmt_targets(stmt.targets, stmt.value, cur_env, cur_defs)
                        mutated = _apply_list_mutation(stmt, cur_env, cur_defs)
                        if not assigned_ok and not mutated:
                            expr_eval_env = _with_fn_env(cur_env, cur_defs)
                            _commit_expr_side_effects(stmt.value, expr_eval_env)
                            for t in stmt.targets:
                                _commit_target_side_effects(t, expr_eval_env)
                            _sync_eval_env(cur_env, expr_eval_env)
                        elif not assigned_ok and mutated:
                            target_eval_env = _with_fn_env(cur_env, cur_defs)
                            for t in stmt.targets:
                                _commit_target_side_effects(t, target_eval_env)
                            _sync_eval_env(cur_env, target_eval_env)
                        calls = _collect_calls(stmt.value)
                        for call in calls:
                            if isinstance(call.func, ast.Name):
                                for fn, def_env in cur_defs:
                                    if fn.name == call.func.id:
                                        merged = dict(cur_env)
                                        merged.update(def_env)
                                        if _scan_call_with_fn(
                                            call,
                                            cur_env,
                                            fn,
                                            merged,
                                            fork_budget=fork_budget,
                                            call_depth=call_depth,
                                            skip_first_pos=False,
                                            sibling_defs=cur_defs,
                                        ):
                                            return True, []
                        lams = _collect_lambdas(stmt.value)
                        new_exprs = (
                            cur_exprs + [(lam, dict(cur_env)) for lam in lams]
                            if lams
                            else cur_exprs
                        )
                        new_calls = (
                            cur_calls + [(cl, dict(cur_env)) for cl in calls]
                            if calls
                            else cur_calls
                        )
                        next_states.append((cur_env, cur_defs, new_exprs, new_calls))
                    elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
                        if _expr_tree_matches(stmt.value, _with_fn_env(cur_env, cur_defs)):
                            return True, []
                        assigned_ok = _assign_targets(stmt.target, stmt.value, cur_env, cur_defs)
                        mutated = _apply_list_mutation(stmt, cur_env, cur_defs)
                        if not assigned_ok and not mutated:
                            expr_eval_env = _with_fn_env(cur_env, cur_defs)
                            _commit_expr_side_effects(stmt.value, expr_eval_env)
                            _commit_target_side_effects(stmt.target, expr_eval_env)
                            _sync_eval_env(cur_env, expr_eval_env)
                        elif not assigned_ok and mutated:
                            target_eval_env = _with_fn_env(cur_env, cur_defs)
                            _commit_target_side_effects(stmt.target, target_eval_env)
                            _sync_eval_env(cur_env, target_eval_env)
                        calls = _collect_calls(stmt.value)
                        for call in calls:
                            if isinstance(call.func, ast.Name):
                                for fn, def_env in cur_defs:
                                    if fn.name == call.func.id:
                                        merged = dict(cur_env)
                                        merged.update(def_env)
                                        if _scan_call_with_fn(
                                            call,
                                            cur_env,
                                            fn,
                                            merged,
                                            fork_budget=fork_budget,
                                            call_depth=call_depth,
                                            skip_first_pos=False,
                                            sibling_defs=cur_defs,
                                        ):
                                            return True, []
                        lams = _collect_lambdas(stmt.value)
                        new_exprs = (
                            cur_exprs + [(lam, dict(cur_env)) for lam in lams]
                            if lams
                            else cur_exprs
                        )
                        new_calls = (
                            cur_calls + [(cl, dict(cur_env)) for cl in calls]
                            if calls
                            else cur_calls
                        )
                        next_states.append((cur_env, cur_defs, new_exprs, new_calls))
                    elif isinstance(stmt, ast.AugAssign):
                        if _expr_tree_matches(stmt.value, _with_fn_env(cur_env, cur_defs)):
                            return True, []
                        aug_eval_env = _with_fn_env(cur_env, cur_defs)
                        aug_matched, aug_applied = _apply_augassign(
                            stmt, cur_env, aug_eval_env, check_match=True
                        )
                        if aug_matched:
                            return True, []
                        if not aug_applied:
                            expr_eval_env = _with_fn_env(cur_env, cur_defs)
                            _commit_expr_side_effects(stmt.value, expr_eval_env)
                            _commit_target_side_effects(stmt.target, expr_eval_env)
                            _sync_eval_env(cur_env, expr_eval_env)
                        calls = _collect_calls(stmt.value)
                        lams = _collect_lambdas(stmt.value)
                        new_exprs = (
                            cur_exprs + [(lam, dict(cur_env)) for lam in lams]
                            if lams
                            else cur_exprs
                        )
                        new_calls = (
                            cur_calls + [(cl, dict(cur_env)) for cl in calls]
                            if calls
                            else cur_calls
                        )
                        next_states.append((cur_env, cur_defs, new_exprs, new_calls))
                    elif isinstance(stmt, ast.Delete):
                        del_eval_env = _with_fn_env(cur_env, cur_defs)
                        if _expr_tree_matches(stmt, del_eval_env):
                            return True, []
                        for target in stmt.targets:
                            _delete_target(target, cur_env, del_eval_env)
                        _sync_eval_env(cur_env, del_eval_env)
                        next_states.append((cur_env, cur_defs, cur_exprs, cur_calls))
                    elif isinstance(stmt, ast.ClassDef):
                        if _check_class_header_exprs(stmt, _with_fn_env(cur_env, cur_defs)):
                            return True, []
                        matched, class_states = _scan_block(
                            stmt.body,
                            dict(cur_env),
                            fork_budget=fork_budget,
                            extra_deferred=list(cur_defs),
                            extra_deferred_exprs=list(cur_exprs),
                            extra_deferred_calls=list(cur_calls),
                            check_deferred=True,
                            call_depth=call_depth,
                        )
                        if matched:
                            return True, []
                        class_attrs: dict[str, Any] = {}
                        for c_env, _c_defs, _c_exprs, _c_calls in class_states:
                            for k, v in c_env.items():
                                if k.startswith(("__cls__:", "__cls_def__:", "__fn_", "__ifexp_")):
                                    continue
                                if k not in cur_env or cur_env[k] != v:
                                    class_attrs[k] = v
                        next_env = dict(cur_env)
                        next_env[f"__cls__:{stmt.name}"] = class_attrs
                        class_fn_nodes = {
                            id(b)
                            for b in stmt.body
                            if isinstance(b, (ast.FunctionDef, ast.AsyncFunctionDef))
                        }
                        class_methods: dict[str, tuple[ast.FunctionDef, dict[str, Any]]] = {}
                        for _c_env, c_defs, _c_exprs, _c_calls in class_states:
                            for fn, denv in c_defs:
                                if id(fn) in class_fn_nodes and isinstance(fn, ast.FunctionDef):
                                    eff_m = dict(denv)
                                    eff_m[f"__cls__:{stmt.name}"] = class_attrs
                                    class_methods[fn.name] = (fn, eff_m)
                        next_env[f"__cls_def__:{stmt.name}"] = (stmt.name, class_attrs, class_methods)
                        propagated_defs: list[_DeferredDef] = list(cur_defs)
                        propagated_exprs: list[_DeferredExpr] = list(cur_exprs)
                        propagated_calls: list[_DeferredCall] = list(cur_calls)
                        seen_defs = {
                            (id(fn), tuple(sorted((k, repr(v)) for k, v in denv.items())))
                            for fn, denv in propagated_defs
                        }
                        seen_exprs = {
                            (id(ex), tuple(sorted((k, repr(v)) for k, v in eenv.items())))
                            for ex, eenv in propagated_exprs
                        }
                        seen_calls = {
                            (id(cl), tuple(sorted((k, repr(v)) for k, v in cenv.items())))
                            for cl, cenv in propagated_calls
                        }
                        for _c_env, c_defs, c_exprs, c_calls in class_states:
                            sibling_class_defs: list[_DeferredDef] = []
                            for s_fn, s_denv in c_defs:
                                s_eff = dict(s_denv)
                                if id(s_fn) in class_fn_nodes and class_attrs:
                                    s_pos = list(s_fn.args.posonlyargs) + list(s_fn.args.args)
                                    if s_pos:
                                        s_eff[f"__cls__:{s_pos[0].arg}"] = class_attrs
                                sibling_class_defs.append((s_fn, s_eff))
                            for fn, denv in c_defs:
                                eff_denv = dict(denv)
                                if id(fn) in class_fn_nodes and class_attrs:
                                    pos_p = list(fn.args.posonlyargs) + list(fn.args.args)
                                    if pos_p:
                                        eff_denv[f"__cls__:{pos_p[0].arg}"] = class_attrs
                                        fn_check_env = dict(eff_denv)
                                        if _bind_args_defaults(fn.args, fn_check_env, eff_denv):
                                            return True, []
                                        if call_depth < 4:
                                            m_matched, _ = _scan_block(
                                                fn.body,
                                                fn_check_env,
                                                fork_budget=fork_budget,
                                                extra_deferred=sibling_class_defs,
                                                extra_deferred_exprs=[],
                                                extra_deferred_calls=[],
                                                check_deferred=True,
                                                call_depth=call_depth + 1,
                                            )
                                            if m_matched:
                                                return True, []
                                dk = (
                                    id(fn),
                                    tuple(sorted((k, repr(v)) for k, v in eff_denv.items())),
                                )
                                if dk not in seen_defs:
                                    seen_defs.add(dk)
                                    propagated_defs.append((fn, eff_denv))
                            for ex, eenv in c_exprs:
                                ek = (
                                    id(ex),
                                    tuple(sorted((k, repr(v)) for k, v in eenv.items())),
                                )
                                if ek not in seen_exprs:
                                    seen_exprs.add(ek)
                                    propagated_exprs.append((ex, eenv))
                            for cl, cenv in c_calls:
                                ck = (
                                    id(cl),
                                    tuple(sorted((k, repr(v)) for k, v in cenv.items())),
                                )
                                if ck not in seen_calls:
                                    seen_calls.add(ck)
                                    propagated_calls.append((cl, cenv))
                        next_states.append(
                            (next_env, propagated_defs, propagated_exprs, propagated_calls)
                        )
                    elif isinstance(stmt, ast.If):
                        if _expr_tree_matches(stmt.test, _with_fn_env(cur_env, cur_defs)):
                            return True, []
                        if_eval_env = _with_fn_env(cur_env, cur_defs)
                        cond = _eval_bool(stmt.test, if_eval_env)
                        if cond is None:
                            fresh_if_env = _with_fn_env(cur_env, cur_defs)
                            _commit_expr_side_effects(stmt.test, fresh_if_env)
                            _sync_eval_env(cur_env, fresh_if_env)
                        else:
                            _sync_eval_env(cur_env, if_eval_env)
                        if cond is True:
                            matched, out_states = _scan_block(
                                stmt.body,
                                cur_env,
                                fork_budget=fork_budget,
                                extra_deferred=cur_defs,
                                extra_deferred_exprs=cur_exprs,
                                extra_deferred_calls=cur_calls,
                                check_deferred=False,
                                call_depth=call_depth,
                            )
                            if matched:
                                return True, []
                            next_states.extend(out_states)
                        elif cond is False:
                            matched, out_states = _scan_block(
                                stmt.orelse,
                                cur_env,
                                fork_budget=fork_budget,
                                extra_deferred=cur_defs,
                                extra_deferred_exprs=cur_exprs,
                                extra_deferred_calls=cur_calls,
                                check_deferred=False,
                                call_depth=call_depth,
                            )
                            if matched:
                                return True, []
                            next_states.extend(out_states)
                        else:
                            matched, then_states = _scan_block(
                                stmt.body,
                                dict(cur_env),
                                fork_budget=fork_budget,
                                extra_deferred=list(cur_defs),
                                extra_deferred_exprs=list(cur_exprs),
                                extra_deferred_calls=list(cur_calls),
                                check_deferred=False,
                                call_depth=call_depth,
                            )
                            if matched:
                                return True, []
                            matched, else_states = _scan_block(
                                stmt.orelse,
                                dict(cur_env),
                                fork_budget=fork_budget,
                                extra_deferred=list(cur_defs),
                                extra_deferred_exprs=list(cur_exprs),
                                extra_deferred_calls=list(cur_calls),
                                check_deferred=False,
                                call_depth=call_depth,
                            )
                            if matched:
                                return True, []
                            next_states.extend(
                                _combine_branch_states(then_states + else_states, fork_budget)
                            )
                    elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                        if _expr_tree_matches(stmt.iter, _with_fn_env(cur_env, cur_defs)):
                            return True, []
                        for_eval_env = _with_fn_env(cur_env, cur_defs)
                        has_known_iter, iter_items = _eval_for_iterable(stmt.iter, for_eval_env)
                        if has_known_iter:
                            _sync_eval_env(cur_env, for_eval_env)
                        else:
                            fresh_for_env = _with_fn_env(cur_env, cur_defs)
                            _commit_expr_side_effects(stmt.iter, fresh_for_env)
                            _sync_eval_env(cur_env, fresh_for_env)
                        if has_known_iter:
                            loop_states: list[_ScanState] = [
                                (
                                    dict(cur_env),
                                    list(cur_defs),
                                    list(cur_exprs),
                                    list(cur_calls),
                                )
                            ]
                            for item in iter_items:
                                step_states: list[_ScanState] = []
                                for l_env, l_defs, l_exprs, l_calls in loop_states:
                                    iter_env = dict(l_env)
                                    _bind_target_value(stmt.target, item, iter_env)
                                    matched, out_states = _scan_block(
                                        stmt.body,
                                        iter_env,
                                        fork_budget=fork_budget,
                                        extra_deferred=list(l_defs),
                                        extra_deferred_exprs=list(l_exprs),
                                        extra_deferred_calls=list(l_calls),
                                        check_deferred=False,
                                        call_depth=call_depth,
                                    )
                                    if matched:
                                        return True, []
                                    step_states.extend(out_states)
                                loop_states = _combine_branch_states(step_states, fork_budget)
                            for l_env, l_defs, l_exprs, l_calls in loop_states:
                                matched, orelse_states = _scan_block(
                                    stmt.orelse,
                                    l_env,
                                    fork_budget=fork_budget,
                                    extra_deferred=l_defs,
                                    extra_deferred_exprs=l_exprs,
                                    extra_deferred_calls=l_calls,
                                    check_deferred=False,
                                    call_depth=call_depth,
                                )
                                if matched:
                                    return True, []
                                next_states.extend(orelse_states)
                        else:
                            matched, body_states = _scan_block(
                                stmt.body,
                                dict(cur_env),
                                fork_budget=fork_budget,
                                extra_deferred=list(cur_defs),
                                extra_deferred_exprs=list(cur_exprs),
                                extra_deferred_calls=list(cur_calls),
                                check_deferred=False,
                                call_depth=call_depth,
                            )
                            if matched:
                                return True, []
                            loop_candidates = _combine_branch_states(
                                [
                                    (
                                        dict(cur_env),
                                        list(cur_defs),
                                        list(cur_exprs),
                                        list(cur_calls),
                                    )
                                ]
                                + body_states,
                                fork_budget,
                            )
                            for l_env, l_defs, l_exprs, l_calls in loop_candidates:
                                matched, orelse_states = _scan_block(
                                    stmt.orelse,
                                    l_env,
                                    fork_budget=fork_budget,
                                    extra_deferred=l_defs,
                                    extra_deferred_exprs=l_exprs,
                                    extra_deferred_calls=l_calls,
                                    check_deferred=False,
                                    call_depth=call_depth,
                                )
                                if matched:
                                    return True, []
                                next_states.extend(orelse_states)
                    elif isinstance(stmt, ast.While):
                        if _expr_tree_matches(stmt.test, _with_fn_env(cur_env, cur_defs)):
                            return True, []
                        while_eval_env = _with_fn_env(cur_env, cur_defs)
                        cond = _eval_bool(stmt.test, while_eval_env)
                        if cond is None:
                            fresh_while_env = _with_fn_env(cur_env, cur_defs)
                            _commit_expr_side_effects(stmt.test, fresh_while_env)
                            _sync_eval_env(cur_env, fresh_while_env)
                        else:
                            _sync_eval_env(cur_env, while_eval_env)
                        if cond is False:
                            matched, orelse_states = _scan_block(
                                stmt.orelse,
                                cur_env,
                                fork_budget=fork_budget,
                                extra_deferred=cur_defs,
                                extra_deferred_exprs=cur_exprs,
                                extra_deferred_calls=cur_calls,
                                check_deferred=False,
                                call_depth=call_depth,
                            )
                            if matched:
                                return True, []
                            next_states.extend(orelse_states)
                        else:
                            matched, body_states = _scan_block(
                                stmt.body,
                                dict(cur_env),
                                fork_budget=fork_budget,
                                extra_deferred=list(cur_defs),
                                extra_deferred_exprs=list(cur_exprs),
                                extra_deferred_calls=list(cur_calls),
                                check_deferred=False,
                                call_depth=call_depth,
                            )
                            if matched:
                                return True, []
                            loop_candidates = _combine_branch_states(
                                [
                                    (
                                        dict(cur_env),
                                        list(cur_defs),
                                        list(cur_exprs),
                                        list(cur_calls),
                                    )
                                ]
                                + body_states,
                                fork_budget,
                            )
                            for l_env, l_defs, l_exprs, l_calls in loop_candidates:
                                matched, orelse_states = _scan_block(
                                    stmt.orelse,
                                    l_env,
                                    fork_budget=fork_budget,
                                    extra_deferred=l_defs,
                                    extra_deferred_exprs=l_exprs,
                                    extra_deferred_calls=l_calls,
                                    check_deferred=False,
                                    call_depth=call_depth,
                                )
                                if matched:
                                    return True, []
                                next_states.extend(orelse_states)
                    elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                        for item in stmt.items:
                            if _expr_tree_matches(item.context_expr, _with_fn_env(cur_env, cur_defs)):
                                return True, []
                            ctx_eval_env = _with_fn_env(cur_env, cur_defs)
                            _commit_expr_side_effects(item.context_expr, ctx_eval_env)
                            if item.optional_vars is not None:
                                _commit_target_side_effects(item.optional_vars, ctx_eval_env)
                            _sync_eval_env(cur_env, ctx_eval_env)
                        matched, out_states = _scan_block(
                            stmt.body,
                            cur_env,
                            fork_budget=fork_budget,
                            extra_deferred=cur_defs,
                            extra_deferred_exprs=cur_exprs,
                            extra_deferred_calls=cur_calls,
                            check_deferred=False,
                            call_depth=call_depth,
                        )
                        if matched:
                            return True, []
                        next_states.extend(out_states)
                    elif isinstance(stmt, try_types):
                        matched, try_states = _scan_block(
                            stmt.body,  # type: ignore[attr-defined]
                            dict(cur_env),
                            fork_budget=fork_budget,
                            extra_deferred=list(cur_defs),
                            extra_deferred_exprs=list(cur_exprs),
                            extra_deferred_calls=list(cur_calls),
                            check_deferred=False,
                            call_depth=call_depth,
                        )
                        if matched:
                            return True, []
                        pre_finally: list[_ScanState] = []
                        for t_env, t_defs, t_exprs, t_calls in try_states:
                            matched, else_states = _scan_block(
                                stmt.orelse,  # type: ignore[attr-defined]
                                dict(t_env),
                                fork_budget=fork_budget,
                                extra_deferred=list(t_defs),
                                extra_deferred_exprs=list(t_exprs),
                                extra_deferred_calls=list(t_calls),
                                check_deferred=False,
                                call_depth=call_depth,
                            )
                            if matched:
                                return True, []
                            pre_finally.extend(else_states)
                        handler_inputs = _dedupe_states(
                            [
                                (
                                    dict(cur_env),
                                    list(cur_defs),
                                    list(cur_exprs),
                                    list(cur_calls),
                                )
                            ]
                            + try_states,
                            cap=8,
                        )
                        for handler in stmt.handlers:  # type: ignore[attr-defined]
                            for h_env, h_defs, h_exprs, h_calls in handler_inputs:
                                matched, h_states = _scan_block(
                                    handler.body,
                                    dict(h_env),
                                    fork_budget=fork_budget,
                                    extra_deferred=list(h_defs),
                                    extra_deferred_exprs=list(h_exprs),
                                    extra_deferred_calls=list(h_calls),
                                    check_deferred=False,
                                    call_depth=call_depth,
                                )
                                if matched:
                                    return True, []
                                pre_finally.extend(h_states)
                        for pf_env, pf_defs, pf_exprs, pf_calls in _combine_branch_states(
                            pre_finally, fork_budget
                        ):
                            matched, fin_states = _scan_block(
                                stmt.finalbody,  # type: ignore[attr-defined]
                                pf_env,
                                fork_budget=fork_budget,
                                extra_deferred=pf_defs,
                                extra_deferred_exprs=pf_exprs,
                                extra_deferred_calls=pf_calls,
                                check_deferred=False,
                                call_depth=call_depth,
                            )
                            if matched:
                                return True, []
                            next_states.extend(fin_states)
                    elif match_types and isinstance(stmt, match_types):
                        match_eval_env = _with_fn_env(cur_env, cur_defs)
                        if _expr_tree_matches(stmt.subject, match_eval_env):  # type: ignore[attr-defined]
                            return True, []
                        subject_val = _eval_match_subject(stmt.subject, match_eval_env)  # type: ignore[attr-defined]
                        _sync_eval_env(cur_env, match_eval_env)
                        subject_fully_known = not _contains_unbound(subject_val)
                        case_states: list[_ScanState] = []
                        has_catchall = False
                        for case in stmt.cases:  # type: ignore[attr-defined]
                            pat_matched, case_env = _match_pattern(
                                case.pattern, subject_val, _with_fn_env(cur_env, cur_defs)
                            )
                            if not pat_matched:
                                continue
                            case_env = {
                                k: v
                                for k, v in case_env.items()
                                if not k.startswith("__fn_")
                            }
                            pattern_only_keys = set(case_env.keys()) - set(cur_env.keys())
                            guard_val: bool | None = None
                            if case.guard is not None:
                                guard_eval_env = _with_fn_env(case_env, cur_defs)
                                if _expr_tree_matches(case.guard, guard_eval_env):
                                    return True, []
                                guard_val = _eval_bool(case.guard, guard_eval_env)
                                if guard_val is None:
                                    fresh_guard_env = _with_fn_env(case_env, cur_defs)
                                    _commit_expr_side_effects(case.guard, fresh_guard_env)
                                    _sync_eval_env(case_env, fresh_guard_env)
                                    for k, v in fresh_guard_env.items():
                                        if k not in pattern_only_keys and not k.startswith(("__fn_", "__ifexp_")):
                                            cur_env[k] = v
                                else:
                                    _sync_eval_env(case_env, guard_eval_env)
                                    for k, v in guard_eval_env.items():
                                        if k not in pattern_only_keys and not k.startswith(("__fn_", "__ifexp_")):
                                            cur_env[k] = v
                                if guard_val is False:
                                    continue
                            matched, c_states = _scan_block(
                                case.body,
                                dict(case_env),
                                fork_budget=fork_budget,
                                extra_deferred=list(cur_defs),
                                extra_deferred_exprs=list(cur_exprs),
                                extra_deferred_calls=list(cur_calls),
                                check_deferred=False,
                                call_depth=call_depth,
                            )
                            if matched:
                                return True, []
                            case_states.extend(c_states)
                            if subject_fully_known and (
                                case.guard is None or guard_val is True
                            ):
                                has_catchall = True
                                break
                            if (
                                case.guard is None
                                and isinstance(case.pattern, ast.MatchAs)
                                and case.pattern.pattern is None
                            ):
                                has_catchall = True
                                break
                        if not has_catchall:
                            case_states.append(
                                (
                                    dict(cur_env),
                                    list(cur_defs),
                                    list(cur_exprs),
                                    list(cur_calls),
                                )
                            )
                        next_states.extend(_combine_branch_states(case_states, fork_budget))
                    else:
                        did_mutate = _apply_list_mutation(stmt, cur_env, cur_defs)
                        if _expr_tree_matches(stmt, _with_fn_env(cur_env, cur_defs)):
                            return True, []
                        calls = _collect_calls(stmt)
                        for call in calls:
                            if isinstance(call.func, ast.Name):
                                for fn, def_env in cur_defs:
                                    if fn.name == call.func.id:
                                        merged = dict(cur_env)
                                        merged.update(def_env)
                                        if _scan_call_with_fn(
                                            call,
                                            cur_env,
                                            fn,
                                            merged,
                                            fork_budget=fork_budget,
                                            call_depth=call_depth,
                                            skip_first_pos=False,
                                            sibling_defs=cur_defs,
                                        ):
                                            return True, []
                        if not did_mutate and isinstance(stmt, ast.Expr):
                            expr_eval_env = _with_fn_env(cur_env, cur_defs)
                            _commit_expr_side_effects(stmt.value, expr_eval_env)
                            _sync_eval_env(cur_env, expr_eval_env)
                        elif isinstance(stmt, ast.Assert):
                            assert_eval_env = _with_fn_env(cur_env, cur_defs)
                            cond_a = _eval_bool(stmt.test, assert_eval_env)
                            if cond_a is None:
                                fresh_assert_env = _with_fn_env(cur_env, cur_defs)
                                _commit_expr_side_effects(stmt.test, fresh_assert_env)
                                if stmt.msg is not None:
                                    _commit_expr_side_effects(stmt.msg, fresh_assert_env)
                                _sync_eval_env(cur_env, fresh_assert_env)
                            else:
                                if cond_a is False and stmt.msg is not None:
                                    _commit_expr_side_effects(stmt.msg, assert_eval_env)
                                _sync_eval_env(cur_env, assert_eval_env)
                        elif isinstance(stmt, ast.Raise):
                            raise_eval_env = _with_fn_env(cur_env, cur_defs)
                            if stmt.exc is not None:
                                _commit_expr_side_effects(stmt.exc, raise_eval_env)
                            if stmt.cause is not None:
                                _commit_expr_side_effects(stmt.cause, raise_eval_env)
                            _sync_eval_env(cur_env, raise_eval_env)
                        lams = _collect_lambdas(stmt)
                        new_exprs = (
                            cur_exprs + [(lam, dict(cur_env)) for lam in lams]
                            if lams
                            else cur_exprs
                        )
                        new_calls = (
                            cur_calls + [(cl, dict(cur_env)) for cl in calls]
                            if calls
                            else cur_calls
                        )
                        next_states.append((cur_env, cur_defs, new_exprs, new_calls))

                active_states = _dedupe_states(next_states, cap=32)

            if check_deferred:
                for st_env, st_defs, st_exprs, st_calls in active_states:
                    for stmt in stmts:
                        if not isinstance(stmt, compound_types):
                            if _expr_tree_matches(stmt, _with_fn_env(st_env, st_defs)):
                                return True, []
                    for lam, def_env in st_exprs:
                        prefer_def_env = dict(st_env)
                        prefer_def_env.update(def_env)
                        if _expr_tree_matches(lam, _with_fn_env(prefer_def_env, st_defs)):
                            return True, []
                        prefer_st_env = dict(def_env)
                        prefer_st_env.update(st_env)
                        if prefer_st_env != prefer_def_env and _expr_tree_matches(
                            lam, _with_fn_env(prefer_st_env, st_defs)
                        ):
                            return True, []
                    for fn, def_env in st_defs:
                        if id(fn) in incoming_extra_ids or call_depth >= 4:
                            continue
                        prefer_def_env = dict(st_env)
                        prefer_def_env.update(def_env)
                        if _check_fn_header_exprs(fn, _with_fn_env(prefer_def_env, st_defs)):
                            return True, []
                        fn_env_def = dict(prefer_def_env)
                        if _bind_args_defaults(fn.args, fn_env_def, _with_fn_env(prefer_def_env, st_defs)):
                            return True, []
                        def_scan_key = (
                            id(fn),
                            tuple(sorted((k, repr(v)) for k, v in fn_env_def.items())),
                        )
                        if def_scan_key not in seen_def_scans:
                            if len(seen_def_scans) < 256:
                                seen_def_scans.add(def_scan_key)
                            matched, _ = _scan_block(
                                fn.body,
                                fn_env_def,
                                fork_budget=fork_budget,
                                extra_deferred=list(st_defs),
                                extra_deferred_exprs=[],
                                extra_deferred_calls=[],
                                check_deferred=True,
                                call_depth=call_depth + 1,
                            )
                            if matched:
                                return True, []

                        prefer_st_env = dict(def_env)
                        prefer_st_env.update(st_env)
                        if prefer_st_env != prefer_def_env:
                            if _check_fn_header_exprs(fn, prefer_st_env):
                                return True, []
                            fn_env_st = dict(prefer_st_env)
                            if _bind_args_defaults(fn.args, fn_env_st, prefer_st_env):
                                return True, []
                            def_scan_key_st = (
                                id(fn),
                                tuple(sorted((k, repr(v)) for k, v in fn_env_st.items())),
                            )
                            if def_scan_key_st not in seen_def_scans:
                                if len(seen_def_scans) < 256:
                                    seen_def_scans.add(def_scan_key_st)
                                matched, _ = _scan_block(
                                    fn.body,
                                    fn_env_st,
                                    fork_budget=fork_budget,
                                    extra_deferred=list(st_defs),
                                    extra_deferred_exprs=[],
                                    extra_deferred_calls=[],
                                    check_deferred=True,
                                    call_depth=call_depth + 1,
                                )
                                if matched:
                                    return True, []

                    for call, call_env in st_calls:
                        for fn, def_env in st_defs:
                            is_name_call = (
                                isinstance(call.func, ast.Name) and call.func.id == fn.name
                            )
                            is_attr_call = (
                                isinstance(call.func, ast.Attribute)
                                and call.func.attr == fn.name
                            )
                            if not (is_name_call or is_attr_call):
                                continue
                            pos_p = list(fn.args.posonlyargs) + list(fn.args.args)
                            skip_first = bool(
                                is_attr_call and pos_p and pos_p[0].arg in ("self", "cls")
                            )
                            prefer_def_env = dict(st_env)
                            prefer_def_env.update(def_env)
                            if _scan_call_with_fn(
                                call,
                                call_env,
                                fn,
                                prefer_def_env,
                                fork_budget=fork_budget,
                                call_depth=call_depth,
                                skip_first_pos=skip_first,
                                sibling_defs=st_defs,
                            ):
                                return True, []
                            if call_env != prefer_def_env:
                                if _scan_call_with_fn(
                                    call,
                                    st_env,
                                    fn,
                                    prefer_def_env,
                                    fork_budget=fork_budget,
                                    call_depth=call_depth,
                                    skip_first_pos=skip_first,
                                    sibling_defs=st_defs,
                                ):
                                    return True, []
            return False, active_states

        if isinstance(tree, ast.Module):
            matched, _ = _scan_block(tree.body, {}, fork_budget=[64], check_deferred=True)
            return matched
        return _expr_tree_matches(tree, {})

    def _validate_docs(
        self,
        ws_root: Path,
        checked_files: list[str],
        errors: list[str],
    ) -> None:
        for rel_doc in REQUIRED_DOCS:
            doc_path = ws_root / rel_doc
            if not doc_path.is_file():
                errors.append(f"Missing required doc: {rel_doc}")
                continue
            checked_files.append(rel_doc)
            content = doc_path.read_text(encoding="utf-8")
            if not content.strip():
                errors.append(f"Required doc is empty: {rel_doc}")
                continue
            self._validate_workspace_relative_links(
                doc_path, doc_path.parent, ws_root, rel_doc, errors
            )


SkillValidator = AAIFValidator


def validate_workspace(
    root: str | Path | None = None,
    *,
    repo_root: str | Path | None = None,
    workspace_root: str | Path | None = None,
) -> ValidationReport:
    """Validate an AAIF repository workspace and return a ValidationReport."""
    return AAIFValidator(root=root, repo_root=repo_root, workspace_root=workspace_root).validate_workspace()
