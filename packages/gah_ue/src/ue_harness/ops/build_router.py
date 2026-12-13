"""F-11 C++ 双轨编译路由器（BuildRouter）：Live Coding vs 5 步 Clean UBT 冷重编。"""

from __future__ import annotations

import csv
from dataclasses import asdict, dataclass, field
from enum import StrEnum
import io
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Callable, Mapping, Sequence

from ue_harness.config import (
    HEAVY_TIMEOUT_FLOOR_S,
    SOURCE_CODE_EXTENSIONS,
    UE_ROOT,
)
from ue_harness.gateway.budget import BudgetGuard
from ue_harness.installation import BUILD_TOOL, UNAVAILABLE_ROOT
from ue_harness.models import (
    BudgetConfig,
    CircuitBreakerOpenError,
    CompileDiagnostic,
    HarnessError,
)
from ue_harness.ops.compiler_parser import parse_compiler_diagnostics
from ue_harness.ops.lease import SharedBuildLease
from ue_harness.ops.log_ring import LogRing

DEFAULT_UBT_EXE = str(Path(UE_ROOT or UNAVAILABLE_ROOT) / BUILD_TOOL)

_REFLECTION_MACRO_RE = re.compile(
    r"\b(UCLASS|UPROPERTY|UFUNCTION|USTRUCT|UENUM|UINTERFACE|GENERATED_BODY|GENERATED_UCLASS_BODY)\b"
)
_CDO_CONSTRUCTOR_RE = re.compile(
    r"\b(ConstructorHelpers|CreateDefaultSubobject|FObjectFinder|FClassFinder)\b"
)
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
_CPP_IMPL_EXTENSIONS = frozenset({".cpp", ".c", ".cc", ".cxx", ".mm"})
_COLD_EXTENSIONS = frozenset({".h", ".hpp", ".inl", ".cs", ".uproject", ".uplugin"})
_ZOMBIE_IMAGE_NAMES = frozenset({"unrealeditor.exe", "livecodingconsole.exe"})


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
    active_cpp_file = True
    for raw_line in diff_text.splitlines():
        if raw_line.startswith("diff --git "):
            in_ctor = False
            old_state = None
            new_state = None
            old_in_block = False
            new_in_block = False
            parts = raw_line.split()
            target_tok = parts[-1] if parts else ""
            active_cpp_file = Path(target_tok).suffix.lower() in _CPP_IMPL_EXTENSIONS
            continue
        if raw_line.startswith(("--- ", "+++ ")):
            in_ctor = False
            old_state = None
            new_state = None
            old_in_block = False
            new_in_block = False
            if raw_line.startswith("+++ ") and not raw_line.startswith("+++ /dev/null"):
                target_tok = _unquote_git_path(raw_line[4:])
                active_cpp_file = Path(target_tok).suffix.lower() in _CPP_IMPL_EXTENSIONS
            continue
        if not active_cpp_file:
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


def _unquote_git_path(path_str: str) -> str:
    cleaned = path_str.strip()
    if len(cleaned) >= 2 and cleaned.startswith('"') and cleaned.endswith('"'):
        cleaned = cleaned[1:-1]
    return cleaned


def _is_source_path(rel_path: str) -> bool:
    lower_name = rel_path.lower()
    return (
        Path(rel_path).suffix.lower() in SOURCE_CODE_EXTENSIONS
        or lower_name.endswith(".build.cs")
        or lower_name.endswith(".target.cs")
    )


class BuildTrack(StrEnum):
    """C++ 编译双轨决策枚举。"""

    LIVE_CODING = "LIVE_CODING"
    COLD_UBT_REBUILD = "COLD_UBT_REBUILD"


class BuildRouterError(HarnessError):
    """C++ 构建路由与执行基类异常。"""

    default_code = "BUILD_ROUTER_ERROR"
    default_layer = "BuildRouter"


class LiveCodingActiveError(BuildRouterError):
    """Live Coding 处于激活状态时拒绝冷重编（MSB3073 防护）。"""

    default_code = "LIVE_CODING_ACTIVE_MSB3073"


@dataclass
class BuildDecision:
    """`git diff` 双轨编译分流决策。"""

    track: BuildTrack
    reason: str
    changed_files: list[str] = field(default_factory=list)
    added_source_files: list[str] = field(default_factory=list)
    deleted_source_files: list[str] = field(default_factory=list)
    requires_projectfiles: bool = False
    triggers: list[str] = field(default_factory=list)

    @property
    def route(self) -> str:
        return self.track.value

    @property
    def build_track(self) -> str:
        return self.track.value

    @property
    def mode(self) -> str:
        return self.track.value

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["track"] = self.track.value
        return data


@dataclass
class BuildResult:
    """C++ 编译或失败升级报告结构化输出。"""

    success: bool
    track: BuildTrack
    timeout_s: float = HEAVY_TIMEOUT_FLOOR_S
    deferred: bool = False
    game_thread_released: bool = False
    diagnostics: list[CompileDiagnostic] = field(default_factory=list)
    steps_executed: list[str] = field(default_factory=list)
    projectfiles_regenerated: bool = False
    ubt_commands: list[list[str]] = field(default_factory=list)
    post_gates_result: dict[str, Any] | None = None
    consecutive_failures: int = 0
    escalated: bool = False
    escalation_report: dict[str, Any] | None = None
    log_tail: list[str] = field(default_factory=list)
    git_diff: str = ""
    error: str | None = None

    @property
    def passed(self) -> bool:
        return self.success

    @property
    def effective_timeout_s(self) -> float:
        return self.timeout_s

    @property
    def escalation_required(self) -> bool:
        return self.escalated

    @property
    def route(self) -> str:
        return self.track.value

    @property
    def mode(self) -> str:
        return self.track.value

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["track"] = self.track.value
        return data


def _default_process_lister() -> list[dict[str, Any]]:
    if sys.platform != "win32" and os.name != "nt":
        return []
    try:
        proc = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10.0,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    found: list[dict[str, Any]] = []
    reader = csv.reader(io.StringIO(proc.stdout))
    for row in reader:
        if len(row) < 2:
            continue
        image_name = row[0].strip()
        if image_name.lower() in _ZOMBIE_IMAGE_NAMES:
            try:
                pid_val = int(row[1].strip())
                found.append({"pid": pid_val, "name": image_name})
            except ValueError:
                continue
    return found


def _default_process_killer(pid: int) -> None:
    if sys.platform == "win32" or os.name == "nt":
        proc = subprocess.run(
            ["taskkill", "/F", "/PID", str(int(pid))],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10.0,
        )
        if proc.returncode != 0:
            raise ProcessLookupError(f"PID {pid} not found or could not be terminated")
        return
    os.kill(int(pid), 15)


def _default_ubt_runner(cmd: list[str], *, timeout_s: float) -> Any:
    return subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_s,
    )


class BuildRouter:
    """根据 `git diff` 决定 Track A (Live Coding) 或 Track B (5 步 Clean UBT 冷重编)。"""

    def __init__(
        self,
        *,
        repo_root: Path | str | None = None,
        project_root: Path | str | None = None,
        workspace_root: Path | str | None = None,
        uproject_path: Path | str | None = None,
        ubt_exe: str = DEFAULT_UBT_EXE,
        lease: SharedBuildLease | None = None,
        budget_guard: BudgetGuard | None = None,
        max_consecutive_failures: int = 3,
        live_coding_enabled: bool = True,
        is_live_coding_enabled: bool | None = None,
        is_live_coding_active: bool = False,
        live_coding_active: bool | None = None,
        live_coding_runner: Callable[..., Any] | None = None,
        command_runner: Callable[..., Any] | None = None,
        ubt_runner: Callable[..., Any] | None = None,
        save_and_shutdown: Callable[[], Any] | None = None,
        shutdown_editor: Callable[[], Any] | None = None,
        cleanup_zombies: Callable[..., Any] | None = None,
        process_killer: Callable[[int], Any] | None = None,
        kill_pid: Callable[[int], Any] | None = None,
        process_lister: Callable[[], list[dict[str, Any]]] | None = None,
        relaunch_editor: Callable[[], Any] | None = None,
        wait_for_health: Callable[[], Any] | None = None,
        post_build_gates: Callable[[], Any] | None = None,
        run_verification_gates: Callable[[], Any] | None = None,
        log_ring: LogRing | None = None,
    ) -> None:
        resolved_root = Path(repo_root or project_root or workspace_root or ".")
        self.repo_root = resolved_root
        self.workspace_root = Path(workspace_root) if workspace_root is not None else resolved_root
        self.uproject_path = (
            Path(uproject_path)
            if uproject_path is not None
            else self._discover_uproject(resolved_root)
        )
        self.ubt_exe = ubt_exe
        self.lease = lease or SharedBuildLease(workspace_root=self.workspace_root)
        self.budget_guard = budget_guard or BudgetGuard(
            BudgetConfig(
                heavy_timeout_s=HEAVY_TIMEOUT_FLOOR_S,
                max_consecutive_failures=max_consecutive_failures,
            )
        )
        self.live_coding_enabled = (
            bool(is_live_coding_enabled)
            if is_live_coding_enabled is not None
            else bool(live_coding_enabled)
        )
        self.is_live_coding_active = (
            bool(live_coding_active)
            if live_coding_active is not None
            else bool(is_live_coding_active)
        )
        self.live_coding_runner = live_coding_runner
        self.ubt_runner = ubt_runner or command_runner or _default_ubt_runner
        self.save_and_shutdown = save_and_shutdown or shutdown_editor
        self._injected_cleanup_zombies = cleanup_zombies
        self.process_killer = process_killer or kill_pid or _default_process_killer
        self.process_lister = process_lister or _default_process_lister
        self.relaunch_editor = relaunch_editor or wait_for_health
        self.post_build_gates = post_build_gates or run_verification_gates
        self.log_ring = log_ring

    @staticmethod
    def _discover_uproject(root: Path) -> Path:
        candidates = list(root.glob("*.uproject"))
        if candidates:
            return candidates[0]
        nested = root / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject"
        if nested.is_file():
            return nested
        return root / "HarnessSandbox.uproject"

    @staticmethod
    def _run_git(repo: Path, args: list[str]) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(repo),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15.0,
        )
        if proc.returncode != 0:
            return ""
        return proc.stdout

    def classify_diff(
        self,
        repo_root: Path | str | None = None,
        *,
        live_coding_enabled: bool | None = None,
    ) -> BuildDecision:
        repo = Path(repo_root) if repo_root is not None else self.repo_root
        eff_lc_enabled = (
            self.live_coding_enabled
            if live_coding_enabled is None
            else bool(live_coding_enabled)
        )

        porcelain = self._run_git(repo, ["status", "--porcelain", "-uall"])
        diff_unstaged = self._run_git(repo, ["diff", "--unified=0"])
        diff_staged = self._run_git(repo, ["diff", "--cached", "--unified=0"])
        combined_diff = "\n".join(part for part in (diff_unstaged, diff_staged) if part)

        changed_files: list[str] = []
        added_source_files: list[str] = []
        deleted_source_files: list[str] = []
        triggers: list[str] = []

        for raw_line in porcelain.splitlines():
            if len(raw_line) < 4:
                continue
            status_code = raw_line[:2]
            raw_payload = raw_line[3:].strip()
            old_path: str | None = None
            if " -> " in raw_payload:
                raw_old, raw_new = raw_payload.split(" -> ", 1)
                old_path = _unquote_git_path(raw_old)
                rel_path = _unquote_git_path(raw_new)
            else:
                rel_path = _unquote_git_path(raw_payload)
            if not rel_path:
                continue
            changed_files.append(rel_path)

            ext = Path(rel_path).suffix.lower()
            is_source = _is_source_path(rel_path)
            old_is_source = _is_source_path(old_path) if old_path else False

            if "R" in status_code:
                if old_is_source and old_path:
                    if old_path not in deleted_source_files:
                        deleted_source_files.append(old_path)
                    triggers.append(f"renamed_or_copied_source_file:{old_path}->{rel_path}")
                if is_source:
                    if rel_path not in added_source_files:
                        added_source_files.append(rel_path)
                    triggers.append(f"renamed_or_copied_source_file:{old_path or ''}->{rel_path}")
                if old_path and Path(old_path).suffix.lower() in _COLD_EXTENSIONS:
                    triggers.append(f"cold_ext:{old_path}")
            if "C" in status_code:
                if is_source:
                    if rel_path not in added_source_files:
                        added_source_files.append(rel_path)
                    triggers.append(f"renamed_or_copied_source_file:{old_path or ''}->{rel_path}")

            if status_code == "??" or "A" in status_code:
                if is_source:
                    if rel_path not in added_source_files:
                        added_source_files.append(rel_path)
                    triggers.append(f"added_source:{rel_path}")
            if "D" in status_code:
                if is_source:
                    if rel_path not in deleted_source_files:
                        deleted_source_files.append(rel_path)
                    triggers.append(f"deleted_source:{rel_path}")
            if ext in _COLD_EXTENSIONS:
                triggers.append(f"cold_ext:{rel_path}")

        for diff_line in combined_diff.splitlines():
            if not diff_line or diff_line.startswith(("+++", "---", "@@", "diff ", "index ")):
                continue
            if not diff_line.startswith(("+", "-")):
                continue
            body = diff_line[1:]
            macro_match = _REFLECTION_MACRO_RE.search(body)
            if macro_match:
                triggers.append(f"reflection_macro:{macro_match.group(1)}")
            cdo_match = _CDO_CONSTRUCTOR_RE.search(body)
            if cdo_match:
                triggers.append(f"constructor_cdo:{cdo_match.group(1)}")

        ctx_unstaged = self._run_git(repo, ["diff", "-W"])
        ctx_staged = self._run_git(repo, ["diff", "--cached", "-W"])
        combined_ctx_diff = "\n".join(part for part in (ctx_unstaged, ctx_staged) if part)
        ctor_diff_target = combined_ctx_diff if combined_ctx_diff.strip() else combined_diff
        if _has_constructor_default_change(ctor_diff_target):
            triggers.append("constructor_default_changed")

        requires_projectfiles = bool(added_source_files or deleted_source_files)
        if not eff_lc_enabled:
            triggers.append("live_coding_disabled")

        if triggers:
            return BuildDecision(
                track=BuildTrack.COLD_UBT_REBUILD,
                reason="; ".join(dict.fromkeys(triggers)),
                changed_files=changed_files,
                added_source_files=added_source_files,
                deleted_source_files=deleted_source_files,
                requires_projectfiles=requires_projectfiles,
                triggers=list(dict.fromkeys(triggers)),
            )

        return BuildDecision(
            track=BuildTrack.LIVE_CODING,
            reason="Pure .cpp implementation body changes only; safe for Track A Live Coding.",
            changed_files=changed_files,
            added_source_files=[],
            deleted_source_files=[],
            requires_projectfiles=False,
            triggers=[],
        )

    def select_track(
        self,
        repo_root: Path | str | None = None,
        *,
        live_coding_enabled: bool | None = None,
    ) -> BuildDecision:
        return self.classify_diff(repo_root, live_coding_enabled=live_coding_enabled)

    def decide(
        self,
        repo_root: Path | str | None = None,
        *,
        live_coding_enabled: bool | None = None,
    ) -> BuildDecision:
        return self.classify_diff(repo_root, live_coding_enabled=live_coding_enabled)

    @staticmethod
    def _coerce_pid(raw_pid: Any) -> int | None:
        if raw_pid is None or isinstance(raw_pid, bool):
            return None
        if isinstance(raw_pid, int):
            return raw_pid
        if isinstance(raw_pid, str):
            stripped = raw_pid.strip()
            if stripped.isascii() and stripped.isdigit():
                return int(stripped)
        return None

    def cleanup_zombie_processes(
        self,
        processes: Sequence[Mapping[str, Any]] | None = None,
        pids: Sequence[int] | None = None,
    ) -> dict[str, list[int]]:
        target_pids: list[int] = []
        seen: set[int] = set()

        if processes is not None:
            for item in processes:
                if not isinstance(item, Mapping):
                    continue
                name = str(item.get("name", "")).lower()
                if not name or name in _ZOMBIE_IMAGE_NAMES:
                    pid_int = self._coerce_pid(item.get("pid"))
                    if pid_int is not None and pid_int not in seen:
                        seen.add(pid_int)
                        target_pids.append(pid_int)

        if pids is not None:
            for raw_pid in pids:
                pid_int = self._coerce_pid(raw_pid)
                if pid_int is not None and pid_int not in seen:
                    seen.add(pid_int)
                    target_pids.append(pid_int)

        if processes is None and pids is None:
            for item in self.process_lister():
                if not isinstance(item, Mapping):
                    continue
                raw_name = item.get("name")
                name = str(raw_name).strip().lower() if isinstance(raw_name, str) else ""
                if name not in _ZOMBIE_IMAGE_NAMES:
                    continue
                pid_int = self._coerce_pid(item.get("pid"))
                if pid_int is not None and pid_int not in seen:
                    seen.add(pid_int)
                    target_pids.append(pid_int)

        terminated: list[int] = []
        ignored_dead: list[int] = []
        for pid_int in target_pids:
            try:
                self.process_killer(pid_int)
                terminated.append(pid_int)
            except (ProcessLookupError, OSError):
                ignored_dead.append(pid_int)

        return {"terminated": terminated, "ignored_dead": ignored_dead}

    def cleanup_zombies(
        self,
        processes: Sequence[Mapping[str, Any]] | None = None,
        pids: Sequence[int] | None = None,
    ) -> dict[str, list[int]]:
        return self.cleanup_zombie_processes(processes=processes, pids=pids)

    @staticmethod
    def _coerce_diag_line(raw_line: Any) -> int:
        if raw_line is None or isinstance(raw_line, bool):
            return 0
        if isinstance(raw_line, int):
            return raw_line
        if isinstance(raw_line, str):
            stripped = raw_line.strip()
            if stripped.isascii() and stripped.isdigit():
                return int(stripped)
        try:
            return int(raw_line)
        except (TypeError, ValueError):
            return 0

    def _coerce_diagnostics(self, raw_diags: Any, raw_text: str = "") -> list[CompileDiagnostic]:
        result: list[CompileDiagnostic] = []
        if isinstance(raw_diags, list):
            for item in raw_diags:
                if isinstance(item, CompileDiagnostic):
                    result.append(item)
                elif isinstance(item, Mapping):
                    result.append(
                        CompileDiagnostic(
                            file=str(item.get("file", "<unknown>")),
                            line=self._coerce_diag_line(item.get("line", 0)),
                            severity="error" if str(item.get("severity", "error")).lower() == "error" else "warning",
                            message=str(item.get("message", "")),
                        )
                    )
        if not result and raw_text:
            result.extend(parse_compiler_diagnostics(raw_text))
        return result

    def _make_escalation_result(
        self,
        *,
        track: BuildTrack,
        timeout_s: float,
        log_tail: Sequence[str],
        git_diff: str,
        error_message: str,
        diagnostics: list[CompileDiagnostic] | None = None,
    ) -> BuildResult:
        report = {
            "escalation_action": "STOP_AND_ESCALATE_TO_HUMAN",
            "consecutive_failures": self.budget_guard.consecutive_failures,
            "threshold": self.budget_guard.config.max_consecutive_failures,
            "log_tail": list(log_tail),
            "git_diff": git_diff,
            "root_cause_hypotheses": [
                error_message or "Repeated build failure exceeded consecutive failure threshold."
            ],
        }
        return BuildResult(
            success=False,
            track=track,
            timeout_s=timeout_s,
            diagnostics=diagnostics or [],
            consecutive_failures=self.budget_guard.consecutive_failures,
            escalated=True,
            escalation_report=report,
            log_tail=list(log_tail),
            git_diff=git_diff,
            error=error_message or "Circuit breaker tripped; human intervention required.",
        )

    def record_failure_cycle(
        self,
        log_tail: Sequence[str] | None = None,
        git_diff: str = "",
        error_message: str = "",
        *,
        track: BuildTrack = BuildTrack.LIVE_CODING,
        timeout_s: float = HEAVY_TIMEOUT_FLOOR_S,
        diagnostics: list[CompileDiagnostic] | None = None,
    ) -> BuildResult:
        tail_list = list(log_tail or [])
        if self.log_ring is not None:
            for line in tail_list:
                self.log_ring.append_raw(line)

        if self.budget_guard.circuit_open:
            return self._make_escalation_result(
                track=track,
                timeout_s=timeout_s,
                log_tail=tail_list,
                git_diff=git_diff,
                error_message=error_message or "Circuit breaker already OPEN.",
                diagnostics=diagnostics,
            )

        try:
            self.budget_guard.record_outcome(
                call_id=f"build-fail-{self.budget_guard.steps_used + 1}",
                tool_name="cpp_build",
                success=False,
                error_code="BUILD_FAILED",
                error_message=error_message or "; ".join(tail_list[-3:]),
            )
        except CircuitBreakerOpenError as exc:
            return self._make_escalation_result(
                track=track,
                timeout_s=timeout_s,
                log_tail=tail_list,
                git_diff=git_diff,
                error_message=str(exc),
                diagnostics=diagnostics,
            )

        return BuildResult(
            success=False,
            track=track,
            timeout_s=timeout_s,
            diagnostics=diagnostics or [],
            consecutive_failures=self.budget_guard.consecutive_failures,
            escalated=False,
            log_tail=tail_list,
            git_diff=git_diff,
            error=error_message or "Build failed",
        )

    def execute_live_coding(
        self,
        timeout_s: float = HEAVY_TIMEOUT_FLOOR_S,
        *,
        deferred: bool = True,
        repo_root: Path | str | None = None,
    ) -> BuildResult:
        eff_timeout, _ = self.budget_guard.resolve_timeout(
            "compile_live_coding", timeout_s, is_heavy=True
        )
        repo = Path(repo_root) if repo_root is not None else self.repo_root
        diff_text = self._run_git(repo, ["diff"])

        if self.budget_guard.circuit_open:
            return self._make_escalation_result(
                track=BuildTrack.LIVE_CODING,
                timeout_s=eff_timeout,
                log_tail=[],
                git_diff=diff_text,
                error_message="Circuit breaker is OPEN.",
            )

        if self.live_coding_runner is None:
            return self.record_failure_cycle(
                log_tail=["No live_coding_runner configured."],
                git_diff=diff_text,
                error_message="No live_coding_runner configured.",
                track=BuildTrack.LIVE_CODING,
                timeout_s=eff_timeout,
            )

        raw = self.live_coding_runner(timeout_s=eff_timeout, deferred=deferred)
        if isinstance(raw, Mapping):
            success = bool(raw.get("success", False))
            deferred_flag = bool(raw.get("deferred", deferred))
            gt_released = bool(raw.get("game_thread_released", deferred_flag))
            raw_out = str(raw.get("stdout", "") or "") + "\n" + str(raw.get("stderr", "") or "")
            diags = self._coerce_diagnostics(raw.get("diagnostics"), raw_out)
            err_msg = str(raw.get("error", "") or "")
        else:
            success = bool(getattr(raw, "success", getattr(raw, "returncode", 1) == 0))
            deferred_flag = bool(getattr(raw, "deferred", deferred))
            gt_released = bool(getattr(raw, "game_thread_released", deferred_flag))
            raw_out = str(getattr(raw, "stdout", "") or "") + "\n" + str(getattr(raw, "stderr", "") or "")
            diags = self._coerce_diagnostics(getattr(raw, "diagnostics", None), raw_out)
            err_msg = str(getattr(raw, "error", "") or "")

        if success:
            self.budget_guard.record_outcome(
                call_id=f"lc-ok-{self.budget_guard.steps_used + 1}",
                tool_name="compile_live_coding",
                success=True,
            )
            return BuildResult(
                success=True,
                track=BuildTrack.LIVE_CODING,
                timeout_s=eff_timeout,
                deferred=deferred_flag,
                game_thread_released=gt_released,
                diagnostics=diags,
                steps_executed=["live_coding_compile"],
            )

        tail = [f"{d.file}({d.line}): {d.severity}: {d.message}" for d in diags]
        return self.record_failure_cycle(
            log_tail=tail,
            git_diff=diff_text,
            error_message=err_msg or "Live Coding compile failed",
            track=BuildTrack.LIVE_CODING,
            timeout_s=eff_timeout,
            diagnostics=diags,
        )

    def execute_cold_rebuild(
        self,
        target: str = "HarnessSandboxEditor",
        config: str = "Development",
        platform: str = "Win64",
        timeout_s: float = HEAVY_TIMEOUT_FLOOR_S,
        *,
        repo_root: Path | str | None = None,
        is_live_coding_active: bool | None = None,
        live_coding_active: bool | None = None,
        requires_projectfiles: bool | None = None,
    ) -> BuildResult:
        eff_active = (
            live_coding_active
            if live_coding_active is not None
            else (
                is_live_coding_active
                if is_live_coding_active is not None
                else self.is_live_coding_active
            )
        )
        if eff_active:
            raise LiveCodingActiveError(
                "Unable to build while Live Coding is active (MSB3073); "
                "close Live Coding / LiveCodingConsole.exe before running UBT cold rebuild."
            )

        eff_timeout, _ = self.budget_guard.resolve_timeout(
            "clean_ubt_rebuild", timeout_s, is_heavy=True
        )
        repo = Path(repo_root) if repo_root is not None else self.repo_root
        diff_text = self._run_git(repo, ["diff"])

        if self.budget_guard.circuit_open:
            return self._make_escalation_result(
                track=BuildTrack.COLD_UBT_REBUILD,
                timeout_s=eff_timeout,
                log_tail=[],
                git_diff=diff_text,
                error_message="Circuit breaker is OPEN.",
            )

        if requires_projectfiles is None:
            need_projectfiles = self.classify_diff(repo).requires_projectfiles
        else:
            need_projectfiles = bool(requires_projectfiles)

        steps: list[str] = []
        ubt_commands: list[list[str]] = []
        diagnostics: list[CompileDiagnostic] = []
        projectfiles_done = False

        # Step 1: 保存并优雅关闭编辑器
        if self.save_and_shutdown is not None:
            self.save_and_shutdown()
        steps.append("step1_save_shutdown")

        # Step 2: 清理僵尸编辑器 / LiveCodingConsole 进程
        if self._injected_cleanup_zombies is not None:
            self._injected_cleanup_zombies()
        else:
            self.cleanup_zombie_processes()
        steps.append("step2_cleanup_zombies")

        # Step 3: 持构建租约执行 UBT (-projectfiles + 完整编译)
        with self.lease.acquire(owner="build_router", timeout_s=eff_timeout):
            steps.append("step3_ubt_build")
            if need_projectfiles:
                pf_cmd = [
                    self.ubt_exe,
                    "-projectfiles",
                    f"-project={self.uproject_path}",
                    "-game",
                    "-rocket",
                    "-progress",
                ]
                ubt_commands.append(pf_cmd)
                pf_proc = self.ubt_runner(pf_cmd, timeout_s=eff_timeout)
                pf_rc = int(getattr(pf_proc, "returncode", 0))
                if pf_rc != 0:
                    pf_out = (
                        str(getattr(pf_proc, "stdout", "") or "")
                        + "\n"
                        + str(getattr(pf_proc, "stderr", "") or "")
                    )
                    diagnostics.extend(parse_compiler_diagnostics(pf_out))
                    res = self.record_failure_cycle(
                        log_tail=pf_out.splitlines()[-20:],
                        git_diff=diff_text,
                        error_message=f"UBT -projectfiles exited with {pf_rc}",
                        track=BuildTrack.COLD_UBT_REBUILD,
                        timeout_s=eff_timeout,
                        diagnostics=diagnostics,
                    )
                    res.steps_executed = steps
                    res.ubt_commands = ubt_commands
                    res.projectfiles_regenerated = projectfiles_done
                    return res
                projectfiles_done = True

            build_cmd = [
                self.ubt_exe,
                target,
                platform,
                config,
                f"-Project={self.uproject_path}",
                "-WaitMutex",
                "-FromMsBuild",
            ]
            ubt_commands.append(build_cmd)
            proc = self.ubt_runner(build_cmd, timeout_s=eff_timeout)
            rc = int(getattr(proc, "returncode", 1))
            out_text = (
                str(getattr(proc, "stdout", "") or "")
                + "\n"
                + str(getattr(proc, "stderr", "") or "")
            )
            diagnostics.extend(parse_compiler_diagnostics(out_text))
            if rc != 0:
                res = self.record_failure_cycle(
                    log_tail=out_text.splitlines()[-20:],
                    git_diff=diff_text,
                    error_message=f"UBT exited with {rc}",
                    track=BuildTrack.COLD_UBT_REBUILD,
                    timeout_s=eff_timeout,
                    diagnostics=diagnostics,
                )
                res.steps_executed = steps
                res.ubt_commands = ubt_commands
                res.projectfiles_regenerated = projectfiles_done
                return res

        # Step 4: 重启编辑器并等待健康就绪
        if self.relaunch_editor is not None:
            self.relaunch_editor()
        steps.append("step4_relaunch_wait_health")

        # Step 5: 执行构建后 L2/L3 验证门禁
        post_gates: dict[str, Any] | None = None
        if self.post_build_gates is not None:
            raw_gates = self.post_build_gates()
            if isinstance(raw_gates, Mapping):
                post_gates = dict(raw_gates)
            elif hasattr(raw_gates, "to_dict") and callable(raw_gates.to_dict):
                post_gates = dict(raw_gates.to_dict())
            elif hasattr(raw_gates, "passed"):
                post_gates = {
                    "passed": bool(raw_gates.passed),
                    "errors": list(getattr(raw_gates, "errors", [])),
                }
            else:
                post_gates = {"passed": bool(raw_gates)}
        steps.append("step5_post_gates_l2_l3")

        if post_gates is not None and (
            post_gates.get("passed") is False
            or post_gates.get("success") is False
            or post_gates.get("ok") is False
        ):
            gate_errors = post_gates.get("errors")
            if isinstance(gate_errors, (list, tuple)) and gate_errors:
                err_msg = "; ".join(str(e) for e in gate_errors)
            else:
                err_msg = str(
                    post_gates.get("error") or "Post-build verification gates failed."
                )
            res = self.record_failure_cycle(
                log_tail=err_msg.splitlines()[-20:],
                git_diff=diff_text,
                error_message=err_msg,
                track=BuildTrack.COLD_UBT_REBUILD,
                timeout_s=eff_timeout,
                diagnostics=diagnostics,
            )
            res.steps_executed = steps
            res.ubt_commands = ubt_commands
            res.projectfiles_regenerated = projectfiles_done
            res.post_gates_result = post_gates
            return res

        self.budget_guard.record_outcome(
            call_id=f"ubt-ok-{self.budget_guard.steps_used + 1}",
            tool_name="clean_ubt_rebuild",
            success=True,
        )
        return BuildResult(
            success=True,
            track=BuildTrack.COLD_UBT_REBUILD,
            timeout_s=eff_timeout,
            diagnostics=diagnostics,
            steps_executed=steps,
            projectfiles_regenerated=projectfiles_done,
            ubt_commands=ubt_commands,
            post_gates_result=post_gates,
        )

    def route_and_build(
        self,
        repo_root: Path | str | None = None,
        *,
        target: str = "HarnessSandboxEditor",
        config: str = "Development",
        platform: str = "Win64",
        timeout_s: float = HEAVY_TIMEOUT_FLOOR_S,
        live_coding_enabled: bool | None = None,
        is_live_coding_active: bool | None = None,
        live_coding_active: bool | None = None,
    ) -> BuildResult:
        eff_timeout, _ = self.budget_guard.resolve_timeout(
            "cpp_build", timeout_s, is_heavy=True
        )
        if self.budget_guard.circuit_open:
            return self._make_escalation_result(
                track=BuildTrack.LIVE_CODING,
                timeout_s=eff_timeout,
                log_tail=[],
                git_diff="",
                error_message="Circuit breaker is OPEN.",
            )

        decision = self.classify_diff(
            repo_root=repo_root,
            live_coding_enabled=live_coding_enabled,
        )
        if decision.track == BuildTrack.LIVE_CODING:
            return self.execute_live_coding(timeout_s=timeout_s, repo_root=repo_root)

        return self.execute_cold_rebuild(
            target=target,
            config=config,
            platform=platform,
            timeout_s=timeout_s,
            repo_root=repo_root,
            is_live_coding_active=is_live_coding_active,
            live_coding_active=live_coding_active,
            requires_projectfiles=decision.requires_projectfiles,
        )

    def build(self, **kwargs: Any) -> BuildResult:
        return self.route_and_build(**kwargs)

    def route_build(self, **kwargs: Any) -> BuildResult:
        return self.route_and_build(**kwargs)


CppBuildRouter = BuildRouter
