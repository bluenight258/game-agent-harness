"""F-13 四层自动化验证门禁管道（L1 编译/蓝图、L2 DataValidation、L3 Automation RunTests、L4 RenderOffScreen）。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import math
from pathlib import Path
import subprocess
from typing import Any, Callable, Literal, Mapping, Sequence
import uuid

from ue_harness.config import HEAVY_TIMEOUT_FLOOR_S, UE_CMD_EXE
from ue_harness.gateway.budget import BudgetGuard
from ue_harness.models import CompileDiagnostic


@dataclass
class GateResult:
    """单个验证层（L1–L4）的执行结果。"""

    layer: Literal["L1", "L2", "L3", "L4"]
    passed: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    command: list[str] = field(default_factory=list)
    returncode: int | None = None
    stdout: str = ""
    stderr: str = ""
    details: dict[str, Any] = field(default_factory=dict)
    matched_count: int = 0
    all_in_prefix: bool = False
    all_success: bool = False
    output_path: str | None = None
    capture_script: str = ""

    @property
    def success(self) -> bool:
        return self.passed

    @property
    def ok(self) -> bool:
        return self.passed

    @property
    def valid(self) -> bool:
        return self.passed

    @property
    def script_source(self) -> str:
        return self.capture_script

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AutomationReportVerdict:
    """L3 Automation `index.json` 严格语义断言结果。"""

    passed: bool
    valid_json: bool
    matched_count: int
    all_in_prefix: bool
    all_success: bool
    failed: int
    not_run: int
    in_process: int
    succeeded: int
    index_path: str
    errors: list[str] = field(default_factory=list)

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


@dataclass
class PipelineResult:
    """L1–L4 串行门禁管道聚合结果。"""

    passed: bool
    failed_layer: Literal["L1", "L2", "L3", "L4"] | None = None
    stages: dict[str, GateResult] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    @property
    def success(self) -> bool:
        return self.passed

    @property
    def ok(self) -> bool:
        return self.passed

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _default_command_runner(cmd: list[str], *, timeout_s: float) -> Any:
    return subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_s,
    )


def _normalize_timeout(tool_name: str, timeout_s: float) -> float:
    guard = BudgetGuard()
    eff, _ = guard.resolve_timeout(tool_name, timeout_s, is_heavy=True)
    return max(HEAVY_TIMEOUT_FLOOR_S, eff)


def _diag_field(diag: CompileDiagnostic | Mapping[str, Any], key: str, default: Any = "") -> Any:
    if isinstance(diag, Mapping):
        return diag.get(key, default)
    return getattr(diag, key, default)


def _validate_capture_dimensions(width: int, height: int) -> tuple[int, int]:
    if isinstance(width, bool) or not isinstance(width, int) or width < 1:
        raise ValueError(f"Capture width must be an integer >= 1, got {width!r}.")
    if isinstance(height, bool) or not isinstance(height, int) or height < 1:
        raise ValueError(f"Capture height must be an integer >= 1, got {height!r}.")
    return width, height


def build_offscreen_capture_script(
    output_path: Path | str,
    width: int = 1280,
    height: int = 720,
) -> str:
    """生成 Python 3.11 兼容的 UE5 Pre-Tick 离屏截图脚本（不依赖 Python 3.12+ 语法）。"""
    w, h = _validate_capture_dimensions(width, height)
    out_literal = repr(str(output_path))
    return (
        "import unreal\n\n"
        f"_OUTPUT_PATH = {out_literal}\n"
        f"_WIDTH = {w}\n"
        f"_HEIGHT = {h}\n"
        "_handle = None\n"
        "_ticks = 0\n\n"
        "def _on_pre_tick(delta_time):\n"
        "    global _ticks, _handle\n"
        "    _ticks += 1\n"
        "    if _ticks < 2:\n"
        "        return\n"
        "    if _handle is not None:\n"
        "        unreal.unregister_slate_pre_tick_callback(_handle)\n"
        "        _handle = None\n"
        "    unreal.AutomationLibrary.take_high_res_screenshot(_WIDTH, _HEIGHT, _OUTPUT_PATH)\n"
        "    unreal.SystemLibrary.quit_editor()\n\n"
        "_handle = unreal.register_slate_pre_tick_callback(_on_pre_tick)\n"
    )


def _parse_index_counter(data: Mapping[str, Any], key: str) -> int:
    if key not in data:
        return 0
    val = data[key]
    if val is None or isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(
            f"index.json '{key}' must be an integer, got {type(val).__name__}."
        )
    if val < 0:
        raise ValueError(f"index.json '{key}' must be non-negative, got {val}.")
    return val


def _is_nullrhi_arg(arg: Any) -> bool:
    token = str(arg).strip().lstrip("-/")
    if not token:
        return False
    base = token.split("=", 1)[0].split(":", 1)[0].strip().lower()
    return base == "nullrhi"


def validate_automation_index_json(
    index_or_dir: Path | str,
    *,
    prefix: str = "",
    test_prefix: str = "",
) -> AutomationReportVerdict:
    """严格解析并校验 UE Automation `index.json`（防 0 命中与半途中断假通过）。"""
    eff_prefix = test_prefix or prefix
    target = Path(index_or_dir)
    index_path = target / "index.json" if target.is_dir() else target

    if not index_path.is_file():
        return AutomationReportVerdict(
            passed=False,
            valid_json=False,
            matched_count=0,
            all_in_prefix=False,
            all_success=False,
            failed=0,
            not_run=0,
            in_process=0,
            succeeded=0,
            index_path=str(index_path),
            errors=[f"Automation report index.json not found at '{index_path}'."],
        )

    try:
        raw = index_path.read_text(encoding="utf-8-sig")
        data = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return AutomationReportVerdict(
            passed=False,
            valid_json=False,
            matched_count=0,
            all_in_prefix=False,
            all_success=False,
            failed=0,
            not_run=0,
            in_process=0,
            succeeded=0,
            index_path=str(index_path),
            errors=[f"Corrupt or unreadable index.json at '{index_path}': {exc}"],
        )

    if not isinstance(data, dict):
        return AutomationReportVerdict(
            passed=False,
            valid_json=False,
            matched_count=0,
            all_in_prefix=False,
            all_success=False,
            failed=0,
            not_run=0,
            in_process=0,
            succeeded=0,
            index_path=str(index_path),
            errors=["index.json root must be a JSON object."],
        )

    try:
        failed = _parse_index_counter(data, "failed")
        not_run = _parse_index_counter(data, "notRun")
        in_process = _parse_index_counter(data, "inProcess")
        succeeded = _parse_index_counter(data, "succeeded")
    except ValueError as exc:
        return AutomationReportVerdict(
            passed=False,
            valid_json=False,
            matched_count=0,
            all_in_prefix=False,
            all_success=False,
            failed=0,
            not_run=0,
            in_process=0,
            succeeded=0,
            index_path=str(index_path),
            errors=[str(exc)],
        )

    tests_raw = data.get("tests")
    if not isinstance(tests_raw, list):
        return AutomationReportVerdict(
            passed=False,
            valid_json=False,
            matched_count=0,
            all_in_prefix=False,
            all_success=False,
            failed=failed,
            not_run=not_run,
            in_process=in_process,
            succeeded=succeeded,
            index_path=str(index_path),
            errors=["index.json 'tests' field must be a list."],
        )

    errors: list[str] = []
    matched_count = 0
    success_count = 0
    all_in_prefix = len(tests_raw) > 0
    all_success = len(tests_raw) > 0

    def _matches_prefix(full_path: str, prefix_str: str) -> bool:
        if prefix_str.endswith("."):
            return full_path.startswith(prefix_str)
        return full_path == prefix_str or full_path.startswith(f"{prefix_str}.")

    for item in tests_raw:
        if not isinstance(item, dict):
            all_in_prefix = False
            all_success = False
            errors.append("Invalid non-object entry in tests list.")
            continue
        full_path = str(item.get("fullTestPath", ""))
        state = str(item.get("state", ""))
        if eff_prefix:
            if _matches_prefix(full_path, eff_prefix):
                matched_count += 1
            else:
                all_in_prefix = False
                errors.append(
                    f"Test '{full_path}' is outside required prefix '{eff_prefix}'."
                )
        else:
            matched_count += 1

        if state == "Success":
            success_count += 1
        else:
            all_success = False
            errors.append(f"Test '{full_path}' has state={state!r} (expected 'Success').")

    if matched_count < 1:
        errors.append(
            f"No tests matched prefix '{eff_prefix}' (matched_count={matched_count})."
        )
    if failed != 0:
        errors.append(f"Automation failed count is {failed} (expected 0).")
    if not_run != 0:
        errors.append(f"Automation notRun count is {not_run} (expected 0).")
    if in_process != 0:
        errors.append(f"Automation inProcess count is {in_process} (expected 0).")
    if "succeeded" in data and (succeeded < 1 or succeeded != success_count or succeeded != matched_count):
        errors.append(
            f"Automation succeeded count ({succeeded}) does not match passed tests ({success_count}/{matched_count})."
        )

    passed = (
        matched_count >= 1
        and all_in_prefix
        and all_success
        and failed == 0
        and not_run == 0
        and in_process == 0
        and (
            "succeeded" not in data
            or (succeeded >= 1 and succeeded == success_count and succeeded == matched_count)
        )
    )

    return AutomationReportVerdict(
        passed=passed,
        valid_json=True,
        matched_count=matched_count,
        all_in_prefix=all_in_prefix,
        all_success=all_success,
        failed=failed,
        not_run=not_run,
        in_process=in_process,
        succeeded=succeeded,
        index_path=str(index_path),
        errors=errors,
    )


def run_l1_static_and_bp_gate(
    cpp_diagnostics: Sequence[CompileDiagnostic | Mapping[str, Any]] = (),
    blueprint_diagnostics: Sequence[CompileDiagnostic | Mapping[str, Any]] = (),
    *,
    strict_cpp_warnings: bool = False,
) -> GateResult:
    """L1 静态编译与蓝图编译门禁：任何 C++ error 或蓝图 warning/error 立即失败。"""
    errors: list[str] = []
    warnings: list[str] = []

    for diag in cpp_diagnostics:
        sev = str(_diag_field(diag, "severity", "")).strip().lower()
        file_name = str(_diag_field(diag, "file", "<unknown>"))
        line = _diag_field(diag, "line", 0)
        msg = str(_diag_field(diag, "message", ""))
        formatted = f"C++ {sev} at {file_name}:{line}: {msg}"
        if sev in ("error", "fatal") or (strict_cpp_warnings and sev == "warning"):
            errors.append(formatted)
        elif sev == "warning":
            warnings.append(formatted)

    for diag in blueprint_diagnostics:
        sev = str(_diag_field(diag, "severity", "")).strip().lower()
        file_name = str(_diag_field(diag, "file", "<unknown>"))
        line = _diag_field(diag, "line", 0)
        msg = str(_diag_field(diag, "message", ""))
        formatted = f"Blueprint {sev} at {file_name}:{line}: {msg}"
        if sev in ("error", "fatal", "warning"):
            errors.append(formatted)

    return GateResult(
        layer="L1",
        passed=(len(errors) == 0),
        errors=errors,
        warnings=warnings,
        returncode=0 if not errors else 1,
    )


def run_l2_data_validation(
    *,
    uproject_path: Path | str,
    unreal_editor_cmd: Path | str = UE_CMD_EXE,
    command_runner: Callable[..., Any] | None = None,
    runner: Callable[..., Any] | None = None,
    timeout_s: float = HEAVY_TIMEOUT_FLOOR_S,
) -> GateResult:
    """L2 无头资产校验（`-run=DataValidation -ProjectOnly -unattended -nosplash -NullRHI -stdout -UTF8Output`）。"""
    eff_timeout = _normalize_timeout("run_data_validation", timeout_s)
    eff_runner = command_runner or runner or _default_command_runner
    cmd = [
        str(unreal_editor_cmd),
        str(uproject_path),
        "-run=DataValidation",
        "-ProjectOnly",
        "-unattended",
        "-nosplash",
        "-NullRHI",
        "-stdout",
        "-UTF8Output",
    ]
    proc = eff_runner(cmd, timeout_s=eff_timeout)
    rc = int(getattr(proc, "returncode", 1))
    stdout = str(getattr(proc, "stdout", "") or "")
    stderr = str(getattr(proc, "stderr", "") or "")
    if rc != 0:
        passed = False
        errors = [f"L2 DataValidation exited with non-zero code {rc}."]
    elif not stdout.strip():
        passed = False
        if stderr.strip():
            errors = [
                "L2 DataValidation exited with code 0 but produced empty stdout "
                f"(possible silent pre-init crash or AppContainer sandbox block); stderr={stderr.strip()!r}."
            ]
        else:
            errors = [
                "L2 DataValidation exited with code 0 but produced empty stdout and stderr "
                "(possible silent pre-init crash or AppContainer sandbox block)."
            ]
    else:
        passed = True
        errors = []
    return GateResult(
        layer="L2",
        passed=passed,
        errors=errors,
        command=cmd,
        returncode=rc,
        stdout=stdout,
        stderr=stderr,
    )


def run_l3_automation_tests(
    *,
    uproject_path: Path | str,
    test_prefix: str = "Project.Harness.",
    report_export_path: Path | str | None = None,
    report_dir: Path | str | None = None,
    unreal_editor_cmd: Path | str = UE_CMD_EXE,
    command_runner: Callable[..., Any] | None = None,
    runner: Callable[..., Any] | None = None,
    timeout_s: float = HEAVY_TIMEOUT_FLOOR_S,
) -> GateResult:
    """L3 自动化测试门禁：预检全新空 ReportExportPath，执行并严格断言 index.json。"""
    eff_timeout = _normalize_timeout("run_automation_tests", timeout_s)
    uproject = Path(uproject_path)
    raw_dir = report_export_path if report_export_path is not None else report_dir
    if raw_dir is None:
        export_dir = uproject.parent / "Saved" / "Reports" / f"l3_{uuid.uuid4().hex[:10]}"
    else:
        export_dir = Path(raw_dir)

    if export_dir.exists():
        if export_dir.is_file() or any(export_dir.iterdir()):
            raise FileExistsError(
                f"L3 ReportExportPath '{export_dir}' already exists and is non-empty; "
                "must provide a fresh empty directory to avoid stale index.json false-passes."
            )
    else:
        export_dir.mkdir(parents=True, exist_ok=True)

    eff_runner = command_runner or runner or _default_command_runner
    cmd = [
        str(unreal_editor_cmd),
        str(uproject),
        f"-ExecCmds=Automation RunTests {test_prefix};Quit",
        f"-ReportExportPath={export_dir}",
        "-NullRHI",
        "-unattended",
        "-nosplash",
        "-nopause",
        "-stdout",
    ]
    proc = eff_runner(cmd, timeout_s=eff_timeout)
    rc = int(getattr(proc, "returncode", 1))
    stdout = str(getattr(proc, "stdout", "") or "")
    stderr = str(getattr(proc, "stderr", "") or "")

    verdict = validate_automation_index_json(export_dir / "index.json", test_prefix=test_prefix)
    errors = list(verdict.errors)
    if rc != 0:
        errors.insert(0, f"L3 Automation RunTests exited with code {rc}.")

    passed = (rc == 0) and verdict.passed
    return GateResult(
        layer="L3",
        passed=passed,
        errors=errors,
        command=cmd,
        returncode=rc,
        stdout=stdout,
        stderr=stderr,
        details={"verdict": verdict.to_dict(), "report_export_path": str(export_dir)},
        matched_count=verdict.matched_count,
        all_in_prefix=verdict.all_in_prefix,
        all_success=verdict.all_success,
    )


def run_l4_visual_capture(
    *,
    uproject_path: Path | str,
    output_path: Path | str | None = None,
    screenshot_path: Path | str | None = None,
    width: int = 1280,
    height: int = 720,
    use_null_rhi: bool = False,
    extra_args: Sequence[str] = (),
    unreal_editor_cmd: Path | str = UE_CMD_EXE,
    command_runner: Callable[..., Any] | None = None,
    runner: Callable[..., Any] | None = None,
    timeout_s: float = HEAVY_TIMEOUT_FLOOR_S,
    script_dir: Path | str | None = None,
) -> GateResult:
    """L4 离屏视觉截图门禁：强制 -RenderOffScreen（禁用 -NullRHI）+ Pre-Tick 回调并校验非空 PNG。"""
    _validate_capture_dimensions(width, height)
    if use_null_rhi or any(_is_nullrhi_arg(a) for a in extra_args):
        raise ValueError(
            "L4 visual capture requires GPU rendering (-RenderOffScreen) and cannot run with -NullRHI."
        )

    eff_timeout = _normalize_timeout("render_offscreen_capture", timeout_s)
    uproject = Path(uproject_path)
    raw_out = output_path if output_path is not None else screenshot_path
    out_png = (
        Path(raw_out)
        if raw_out is not None
        else uproject.parent / "Saved" / "Screenshots" / "capture.png"
    )
    out_png.parent.mkdir(parents=True, exist_ok=True)

    script_parent = Path(script_dir) if script_dir is not None else out_png.parent
    script_parent.mkdir(parents=True, exist_ok=True)
    script_file = script_parent / f"capture_offscreen_pretick_{uuid.uuid4().hex[:10]}.py"
    script_src = build_offscreen_capture_script(out_png, width=width, height=height)
    script_file.write_text(script_src, encoding="utf-8")

    eff_runner = command_runner or runner or _default_command_runner
    cmd = [
        str(unreal_editor_cmd),
        str(uproject),
        "-RenderOffScreen",
        "-unattended",
        "-nosplash",
        "-nopause",
        "-stdout",
        f"-ExecCmds=py {script_file}",
        *[str(a) for a in extra_args],
    ]
    proc = eff_runner(cmd, timeout_s=eff_timeout)
    rc = int(getattr(proc, "returncode", 1))
    stdout = str(getattr(proc, "stdout", "") or "")
    stderr = str(getattr(proc, "stderr", "") or "")

    errors: list[str] = []
    if rc != 0:
        errors.append(f"L4 visual capture exited with non-zero code {rc}.")
    png_ok = out_png.is_file() and out_png.stat().st_size > 0
    if not png_ok:
        errors.append(f"L4 visual capture PNG missing or empty at '{out_png}'.")

    return GateResult(
        layer="L4",
        passed=(rc == 0) and png_ok,
        errors=errors,
        command=cmd,
        returncode=rc,
        stdout=stdout,
        stderr=stderr,
        output_path=str(out_png),
        capture_script=script_src,
        details={"script_path": str(script_file)},
    )


class VerificationPipeline:
    """L1 -> L2 -> L3 -> L4 四层自动化验证门禁串行编排器。"""

    def __init__(
        self,
        *,
        uproject_path: Path | str | None = None,
        workspace_root: Path | str | None = None,
        unreal_editor_cmd: Path | str = UE_CMD_EXE,
        command_runner: Callable[..., Any] | None = None,
        runner: Callable[..., Any] | None = None,
        l2_runner: Callable[..., Any] | None = None,
        l3_runner: Callable[..., Any] | None = None,
        l4_runner: Callable[..., Any] | None = None,
        timeout_s: float = HEAVY_TIMEOUT_FLOOR_S,
        strict_cpp_warnings: bool = False,
    ) -> None:
        ws = Path(workspace_root or ".")
        self.workspace_root = ws
        self.uproject_path = (
            Path(uproject_path)
            if uproject_path is not None
            else ws / "HarnessSandbox.uproject"
        )
        self.unreal_editor_cmd = str(unreal_editor_cmd)
        self.command_runner = command_runner or runner
        self.l2_runner = l2_runner
        self.l3_runner = l3_runner
        self.l4_runner = l4_runner
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)):
            raise ValueError(f"timeout_s must be a finite number > 0, got {timeout_s!r}")
        try:
            validated_timeout = float(timeout_s)
        except OverflowError as exc:
            raise ValueError(f"timeout_s overflows float, got {timeout_s!r}") from exc
        if not math.isfinite(validated_timeout) or validated_timeout <= 0.0:
            raise ValueError(f"timeout_s must be finite and > 0, got {validated_timeout!r}")
        self.timeout_s = validated_timeout
        self.strict_cpp_warnings = strict_cpp_warnings

    def run_l1(
        self,
        cpp_diagnostics: Sequence[CompileDiagnostic | Mapping[str, Any]] = (),
        blueprint_diagnostics: Sequence[CompileDiagnostic | Mapping[str, Any]] = (),
    ) -> GateResult:
        return run_l1_static_and_bp_gate(
            cpp_diagnostics=cpp_diagnostics,
            blueprint_diagnostics=blueprint_diagnostics,
            strict_cpp_warnings=self.strict_cpp_warnings,
        )

    def _coerce_gate_result(self, layer: Literal["L1", "L2", "L3", "L4"], raw: Any) -> GateResult:
        if isinstance(raw, GateResult):
            return raw
        if isinstance(raw, Mapping):
            return GateResult(
                layer=layer,
                passed=bool(raw.get("passed", raw.get("success", raw.get("ok", False)))),
                errors=list(raw.get("errors", [])),
                warnings=list(raw.get("warnings", [])),
                details=dict(raw),
            )
        return GateResult(layer=layer, passed=bool(raw))

    def run_l2(self, *, timeout_s: float | None = None) -> GateResult:
        if self.l2_runner is not None:
            return self._coerce_gate_result("L2", self.l2_runner())
        return run_l2_data_validation(
            uproject_path=self.uproject_path,
            unreal_editor_cmd=self.unreal_editor_cmd,
            command_runner=self.command_runner,
            timeout_s=self.timeout_s if timeout_s is None else timeout_s,
        )

    def run_l3(
        self,
        *,
        test_prefix: str = "Project.Harness.",
        report_dir: Path | str | None = None,
        report_export_path: Path | str | None = None,
        timeout_s: float | None = None,
    ) -> GateResult:
        if self.l3_runner is not None:
            return self._coerce_gate_result("L3", self.l3_runner())
        return run_l3_automation_tests(
            uproject_path=self.uproject_path,
            test_prefix=test_prefix,
            report_export_path=report_export_path,
            report_dir=report_dir,
            unreal_editor_cmd=self.unreal_editor_cmd,
            command_runner=self.command_runner,
            timeout_s=self.timeout_s if timeout_s is None else timeout_s,
        )

    def run_l4(
        self,
        *,
        output_path: Path | str | None = None,
        screenshot_path: Path | str | None = None,
        width: int = 1280,
        height: int = 720,
        use_null_rhi: bool = False,
        extra_args: Sequence[str] = (),
        timeout_s: float | None = None,
        script_dir: Path | str | None = None,
    ) -> GateResult:
        if self.l4_runner is not None:
            return self._coerce_gate_result("L4", self.l4_runner())
        return run_l4_visual_capture(
            uproject_path=self.uproject_path,
            output_path=output_path,
            screenshot_path=screenshot_path,
            width=width,
            height=height,
            use_null_rhi=use_null_rhi,
            extra_args=extra_args,
            unreal_editor_cmd=self.unreal_editor_cmd,
            command_runner=self.command_runner,
            timeout_s=self.timeout_s if timeout_s is None else timeout_s,
            script_dir=script_dir,
        )

    def validate_automation_report(
        self,
        *,
        report_dir: Path | str | None = None,
        index_path: Path | str | None = None,
        test_prefix: str = "",
        prefix: str = "",
    ) -> AutomationReportVerdict:
        target = index_path if index_path is not None else (report_dir or ".")
        return validate_automation_index_json(
            target,
            prefix=prefix,
            test_prefix=test_prefix,
        )

    def run_all(
        self,
        *,
        diagnostics: Sequence[CompileDiagnostic | Mapping[str, Any]] | None = None,
        cpp_diagnostics: Sequence[CompileDiagnostic | Mapping[str, Any]] = (),
        blueprint_diagnostics: Sequence[CompileDiagnostic | Mapping[str, Any]] = (),
        test_prefix: str = "Project.Harness.",
        report_dir: Path | str | None = None,
        report_export_path: Path | str | None = None,
        output_path: Path | str | None = None,
        screenshot_path: Path | str | None = None,
        skip_l4: bool = False,
    ) -> PipelineResult:
        eff_cpp = list(cpp_diagnostics)
        eff_bp = list(blueprint_diagnostics)
        if diagnostics:
            for item in diagnostics:
                file_val = str(_diag_field(item, "file", ""))
                if file_val.startswith("/Game/") or "BP_" in file_val:
                    eff_bp.append(item)
                else:
                    eff_cpp.append(item)

        stages: dict[str, GateResult] = {}
        l1 = self.run_l1(cpp_diagnostics=eff_cpp, blueprint_diagnostics=eff_bp)
        stages["L1"] = l1
        if not l1.passed:
            return PipelineResult(
                passed=False,
                failed_layer="L1",
                stages=stages,
                errors=list(l1.errors),
            )

        l2 = self.run_l2()
        stages["L2"] = l2
        if not l2.passed:
            return PipelineResult(
                passed=False,
                failed_layer="L2",
                stages=stages,
                errors=list(l2.errors),
            )

        l3 = self.run_l3(
            test_prefix=test_prefix,
            report_dir=report_dir,
            report_export_path=report_export_path,
        )
        stages["L3"] = l3
        if not l3.passed:
            return PipelineResult(
                passed=False,
                failed_layer="L3",
                stages=stages,
                errors=list(l3.errors),
            )

        if not skip_l4:
            l4 = self.run_l4(output_path=output_path, screenshot_path=screenshot_path)
            stages["L4"] = l4
            if not l4.passed:
                return PipelineResult(
                    passed=False,
                    failed_layer="L4",
                    stages=stages,
                    errors=list(l4.errors),
                )

        return PipelineResult(passed=True, failed_layer=None, stages=stages, errors=[])

    def run(self, **kwargs: Any) -> PipelineResult:
        return self.run_all(**kwargs)


VerificationGateRunner = VerificationPipeline
FourLayerVerifier = VerificationPipeline
