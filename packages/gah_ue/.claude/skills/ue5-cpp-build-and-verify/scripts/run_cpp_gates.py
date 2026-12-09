"""Helper utilities for C++ dual-track build routing and L3 Automation index.json verification."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

_REFLECTION_MACRO_RE = re.compile(
    r"\b(UCLASS|UPROPERTY|UFUNCTION|USTRUCT|UENUM|UINTERFACE|GENERATED_BODY|GENERATED_UCLASS_BODY)\b"
)
_CDO_CONSTRUCTOR_RE = re.compile(
    r"\b(ConstructorHelpers|CreateDefaultSubobject|FObjectFinder|FClassFinder)\b"
)
_STRUCTURAL_EXTENSIONS = (".h", ".hpp", ".inl", ".cs", ".uproject", ".uplugin")
_CTOR_SIG_RE = re.compile(r"\b([A-Za-z_]\w*)::\1\s*\(")
_METHOD_DEF_RE = re.compile(
    r"^[+\- ]?(?:virtual\s+|inline\s+|static\s+)?(?:[A-Za-z_][\w:*&<>,\s]*?\s+)?([A-Za-z_]\w*)::([A-Za-z_~]\w*)\s*\("
)
_HUNK_HEADER_RE = re.compile(r"^@@[^@]*@@(.*)$")
_CTOR_INIT_ITEM_RE = re.compile(r"(?:^|[\s:,])[:,]\s*[A-Za-z_]\w*\s*[({]")
_CTOR_DEFAULT_CHANGE_RE = re.compile(
    r"(?:=|PrimaryActorTick|bReplicates|CreateDefaultSubobject|\bSuper\s*[({]|(?:^|[\s:,])[:,]\s*[A-Za-z_]\w*\s*[({])"
)
_CTOR_BODY_OPEN_RE = re.compile(r"(?:^|\)|\}|const|noexcept)\s*\{\s*$")
_CTOR_SINGLE_LINE_END_RE = re.compile(r"(?:\{\s*\}|=\s*(?:default|delete)\s*;)\s*$")
_OUTER_METHOD_DEF_RE = re.compile(
    r"^\s*(?:virtual\s+|inline\s+|static\s+|FORCEINLINE\s+)?(?:(?:[A-Za-z_][\w:*&<>,\s]*?\s+)([A-Za-z_]\w*)::([A-Za-z_~]\w*)|([A-Za-z_]\w*)::~([A-Za-z_]\w*))\s*\([^;]*$"
)


def _scan_cpp_line(line: str, in_block: bool = False) -> tuple[int, int, bool, str]:
    opens = 0
    closes = 0
    i = 0
    n = len(line)
    in_str: str | None = None
    active_chars: list[str] = []
    while i < n:
        ch = line[i]
        nxt = line[i + 1] if i + 1 < n else ""
        if in_block:
            if ch == "*" and nxt == "/":
                in_block = False
                active_chars.append(" ")
                i += 2
                continue
            i += 1
            continue
        if in_str is not None:
            active_chars.append(ch)
            if ch == "\\":
                if i + 1 < n:
                    active_chars.append(line[i + 1])
                i += 2
                continue
            if ch == in_str:
                in_str = None
            i += 1
            continue
        if ch == "/" and nxt == "/":
            break
        if ch == "/" and nxt == "*":
            in_block = True
            active_chars.append(" ")
            i += 2
            continue
        active_chars.append(ch)
        if ch in ('"', "'"):
            in_str = ch
            i += 1
            continue
        if ch == "{":
            opens += 1
        elif ch == "}":
            closes += 1
        i += 1
    return opens, closes, in_block, "".join(active_chars)


def _count_cpp_braces(line: str, in_block: bool = False) -> tuple[int, int, bool]:
    opens, closes, next_in_block, _active = _scan_cpp_line(line, in_block=in_block)
    return opens, closes, next_in_block


_INIT_PHASES = frozenset(
    {"init_expect_name", "init_paren", "init_brace", "init_after_item"}
)


def _step_ctor_state(text: str, state: list[Any], start_idx: int = 0) -> None:
    """Advance [phase, paren_depth, init_paren_depth, init_brace_depth, body_depth] over active C++ text."""
    n = len(text)
    i = start_idx
    while i < n:
        ch = text[i]
        phase = state[0]
        if phase == "done":
            return
        if phase == "params":
            if ch == "(":
                state[1] += 1
            elif ch == ")":
                state[1] -= 1
                if state[1] <= 0:
                    state[1] = 0
                    state[0] = "post_params"
        elif phase == "post_params":
            if ch == "(":
                state[1] += 1
            elif ch == ")":
                if state[1] > 0:
                    state[1] -= 1
            elif state[1] == 0:
                if ch == ":":
                    if i + 1 < n and text[i + 1] == ":":
                        i += 2
                        continue
                    state[0] = "init_expect_name"
                elif ch == "{":
                    state[0] = "body"
                    state[4] = 1
                elif ch == ";":
                    state[0] = "done"
        elif phase == "init_expect_name":
            if ch == "(":
                state[0] = "init_paren"
                state[2] = 1
            elif ch == "{":
                state[0] = "init_brace"
                state[3] = 1
            elif ch == ";":
                state[0] = "done"
        elif phase == "init_paren":
            if ch == "(":
                state[2] += 1
            elif ch == ")":
                state[2] -= 1
                if state[2] <= 0:
                    state[2] = 0
                    state[0] = "init_after_item"
        elif phase == "init_brace":
            if ch == "{":
                state[3] += 1
            elif ch == "}":
                state[3] -= 1
                if state[3] <= 0:
                    state[3] = 0
                    state[0] = "init_after_item"
        elif phase == "init_after_item":
            if ch == ",":
                state[0] = "init_expect_name"
            elif ch == "{":
                state[0] = "body"
                state[4] = 1
            elif ch == ";":
                state[0] = "done"
        elif phase == "body":
            if ch == "{":
                state[4] += 1
            elif ch == "}":
                state[4] -= 1
                if state[4] <= 0:
                    state[4] = 0
                    state[0] = "done"
        elif phase == "mid_hunk":
            if ch == "{":
                state[4] += 1
            elif ch == "}":
                state[4] -= 1
        i += 1


def _state_allows_method_exit(st: list[Any] | None) -> bool:
    if st is None or st[0] == "done":
        return True
    if st[0] == "mid_hunk":
        return st[4] <= 0
    if st[0] in ("post_params", "init_expect_name", "init_after_item"):
        return st[1] == 0
    return False


def _advance_ctor_side(
    state: list[Any] | None,
    active_text: str,
    raw_body: str,
    stripped_text: str,
) -> list[Any] | None:
    if state is None or state[0] == "done":
        return state
    start_idx = 0
    if state[0] == "mid_hunk" and state[4] == 0:
        init_m = _CTOR_INIT_ITEM_RE.search(active_text)
        if init_m:
            sep_idx = -1
            for k in range(init_m.start(), init_m.end()):
                if active_text[k] in (":", ","):
                    sep_idx = k
                    break
            if sep_idx >= 0:
                state = ["init_expect_name", 0, 0, 0, 0]
                start_idx = sep_idx + 1
    _step_ctor_state(active_text, state, start_idx=start_idx)
    if (
        state[0] == "mid_hunk"
        and state[4] < 0
        and not raw_body.startswith((" ", "\t"))
        and stripped_text.startswith("}")
    ):
        state[0] = "done"
    return state


def _has_constructor_default_change(diff_text: str) -> bool:
    if not diff_text:
        return False
    in_ctor = False
    old_state: list[Any] | None = None
    new_state: list[Any] | None = None
    old_in_block = False
    new_in_block = False
    for raw_line in diff_text.splitlines():
        if raw_line.startswith(("diff --git ", "--- ", "+++ ")):
            in_ctor = False
            old_state = None
            new_state = None
            old_in_block = False
            new_in_block = False
            continue
        hunk_match = _HUNK_HEADER_RE.match(raw_line)
        if hunk_match:
            in_ctor = bool(_CTOR_SIG_RE.search(hunk_match.group(1)))
            old_state = ["mid_hunk", 0, 0, 0, 0] if in_ctor else None
            new_state = ["mid_hunk", 0, 0, 0, 0] if in_ctor else None
            old_in_block = False
            new_in_block = False
            continue

        is_changed = raw_line.startswith(("+", "-"))
        line_prefix = raw_line[0] if raw_line.startswith(("+", "-", " ")) else " "
        body = raw_line[1:] if raw_line.startswith(("+", "-", " ")) else raw_line

        if line_prefix == "-":
            o_opens, o_closes, old_in_block, o_active = _scan_cpp_line(body, old_in_block)
            n_active = ""
            active_code = o_active
        elif line_prefix == "+":
            n_opens, n_closes, new_in_block, n_active = _scan_cpp_line(body, new_in_block)
            o_active = ""
            active_code = n_active
        else:
            o_opens, o_closes, next_old_block, o_active = _scan_cpp_line(body, old_in_block)
            if new_in_block == old_in_block:
                n_opens, n_closes, next_new_block, n_active = (
                    o_opens,
                    o_closes,
                    next_old_block,
                    o_active,
                )
            else:
                n_opens, n_closes, next_new_block, n_active = _scan_cpp_line(body, new_in_block)
            old_in_block = next_old_block
            new_in_block = next_new_block
            active_code = n_active if n_active.strip() else o_active

        stripped = active_code.strip()
        is_comment_or_blank = not stripped

        saw_ctor_sig = False
        ctor_sig_match = _CTOR_SIG_RE.search(active_code) if not is_comment_or_blank else None
        if ctor_sig_match is not None:
            in_ctor = True
            saw_ctor_sig = True
            if line_prefix in (" ", "-"):
                o_m = _CTOR_SIG_RE.search(o_active)
                old_state = ["params", 0, 0, 0, 0]
                if o_m is not None:
                    _step_ctor_state(o_active, old_state, start_idx=o_m.end() - 1)
            if line_prefix in (" ", "+"):
                n_m = _CTOR_SIG_RE.search(n_active)
                new_state = ["params", 0, 0, 0, 0]
                if n_m is not None:
                    _step_ctor_state(n_active, new_state, start_idx=n_m.end() - 1)
        elif in_ctor and not is_comment_or_blank:
            if _state_allows_method_exit(old_state) and _state_allows_method_exit(new_state):
                outer_match = _OUTER_METHOD_DEF_RE.match(active_code)
                if outer_match:
                    cls_name = outer_match.group(1) or outer_match.group(3)
                    meth_name = outer_match.group(2) or (
                        f"~{outer_match.group(4)}" if outer_match.group(4) else ""
                    )
                    if cls_name != meth_name:
                        in_ctor = False
                        old_state = None
                        new_state = None
                else:
                    method_match = _METHOD_DEF_RE.match(line_prefix + active_code)
                    if method_match and not active_code.startswith((" ", "\t")):
                        if method_match.group(1) != method_match.group(2):
                            in_ctor = False
                            old_state = None
                            new_state = None

        in_ctor_init_list = bool(
            (old_state is not None and old_state[0] in _INIT_PHASES)
            or (new_state is not None and new_state[0] in _INIT_PHASES)
        )

        if in_ctor and is_changed and not is_comment_or_blank:
            if _CTOR_DEFAULT_CHANGE_RE.search(active_code):
                return True
            if in_ctor_init_list and not saw_ctor_sig:
                return True

        if in_ctor and not saw_ctor_sig and not is_comment_or_blank:
            if line_prefix in (" ", "-"):
                old_state = _advance_ctor_side(old_state, o_active, body, stripped)
            if line_prefix in (" ", "+"):
                new_state = _advance_ctor_side(new_state, n_active, body, stripped)

        if in_ctor:
            old_done = old_state is None or old_state[0] == "done"
            new_done = new_state is None or new_state[0] == "done"
            if old_done and new_done:
                in_ctor = False
                old_state = None
                new_state = None

    return False


def _has_reflection_macro_change(diff_text: str) -> bool:
    if not diff_text:
        return False
    for diff_line in diff_text.splitlines():
        if not diff_line or diff_line.startswith(("+++", "---", "@@", "diff ", "index ")):
            continue
        if not diff_line.startswith(("+", "-")):
            continue
        if _REFLECTION_MACRO_RE.search(diff_line[1:]):
            return True
    return False


def _has_cdo_constructor_change(diff_text: str) -> bool:
    if not diff_text:
        return False
    for diff_line in diff_text.splitlines():
        if not diff_line or diff_line.startswith(("+++", "---", "@@", "diff ", "index ")):
            continue
        if not diff_line.startswith(("+", "-")):
            continue
        if _CDO_CONSTRUCTOR_RE.search(diff_line[1:]):
            return True
    return False


def classify_cpp_build_track(
    changed_files: list[str],
    diff_text: str = "",
    *,
    added_or_deleted_files: list[str] | None = None,
) -> dict[str, Any]:
    """
    Decide between Track A ('LIVE_CODING') and Track B ('COLD_UBT_REBUILD').

    Any header, reflection macro, .Build.cs, added/deleted file, CDO/ConstructorHelpers
    change, or constructor default change forces Track B ('COLD_UBT_REBUILD').
    """
    reasons: list[str] = []
    added_deleted = list(added_or_deleted_files or [])
    if added_deleted:
        reasons.append(f"added_or_deleted_files:{len(added_deleted)}")

    for path in changed_files:
        norm = path.replace("\\", "/")
        if norm.lower().endswith(_STRUCTURAL_EXTENSIONS):
            reasons.append(f"structural_file:{norm}")

    if _has_reflection_macro_change(diff_text):
        reasons.append("reflection_macro_changed")

    if _has_cdo_constructor_change(diff_text):
        reasons.append("constructor_cdo_changed")

    if _has_constructor_default_change(diff_text):
        reasons.append("constructor_default_changed")

    track = "COLD_UBT_REBUILD" if reasons else "LIVE_CODING"
    return {
        "track": track,
        "requires_projectfiles": bool(added_deleted),
        "recommended_timeout_s": 120.0,
        "reasons": reasons,
    }


def _parse_index_counter(payload: dict[str, Any], key: str) -> int:
    if key not in payload:
        return 0
    val = payload[key]
    if val is None or isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(
            f"Automation index.json '{key}' must be an integer, got {type(val).__name__}."
        )
    if val < 0:
        raise ValueError(f"Automation index.json '{key}' must be non-negative, got {val}.")
    return val


def _matches_prefix(full_path: str, test_prefix: str) -> bool:
    if not test_prefix:
        return True
    if test_prefix.endswith("."):
        return full_path.startswith(test_prefix)
    return full_path == test_prefix or full_path.startswith(f"{test_prefix}.")


def assert_automation_index_json(report_dir: str | Path, test_prefix: str) -> dict[str, Any]:
    """
    Strictly validate UE Automation RunTests index.json in a fresh ReportExportPath.

    Rejects missing files, zero matched tests, out-of-prefix tests, failures,
    notRun > 0, and inProcess > 0.
    """
    index_path = Path(report_dir) / "index.json"
    if not index_path.is_file():
        raise FileNotFoundError(f"Automation index.json not found at '{index_path}'.")

    payload = json.loads(index_path.read_text(encoding="utf-8-sig"))
    if not isinstance(payload, dict):
        raise ValueError("Automation index.json root must be a JSON object.")

    tests = payload.get("tests")
    if not isinstance(tests, list):
        raise ValueError("Automation index.json missing 'tests' array.")

    failed = _parse_index_counter(payload, "failed")
    not_run = _parse_index_counter(payload, "notRun")
    in_process = _parse_index_counter(payload, "inProcess")
    succeeded = _parse_index_counter(payload, "succeeded") if "succeeded" in payload else None

    matched_count = len(tests)
    all_in_prefix = all(
        isinstance(t, dict)
        and isinstance(t.get("fullTestPath"), str)
        and _matches_prefix(t["fullTestPath"], test_prefix)
        for t in tests
    )
    all_success = all(
        isinstance(t, dict) and t.get("state") == "Success"
        for t in tests
    )

    passed = (
        matched_count >= 1
        and all_in_prefix
        and all_success
        and failed == 0
        and not_run == 0
        and in_process == 0
        and (succeeded is None or (succeeded >= 1 and succeeded == matched_count))
    )
    summary = {
        "passed": passed,
        "matched_count": matched_count,
        "all_in_prefix": all_in_prefix,
        "all_success": all_success,
        "failed": failed,
        "not_run": not_run,
        "in_process": in_process,
    }
    if not passed:
        raise AssertionError(f"Automation gate failed strict index.json checks: {summary}")
    return summary
