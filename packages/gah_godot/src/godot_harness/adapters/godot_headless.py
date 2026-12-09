"""Godot 4.x 无头命令行适配器 (`GodotHeadlessAdapter`)。"""

from __future__ import annotations

from collections.abc import Callable, Sequence
import json
import math
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Any, Literal
import uuid

from godot_harness.adapters.base import GodotEngineAdapter
from godot_harness.adapters.godot_probe import (
    GodotProbeResult,
    probe_godot_binary,
    terminate_process_tree,
)
from godot_harness.config import PROTECTED_HARNESS_ADDON_PREFIX
from godot_harness.models import (
    AdapterError,
    AdapterResult,
    EngineRuntimeState,
    HeadlessRenderingUnavailableError,
    HealthStatus,
    PlaytestPersistenceBlockedError,
    SaveResult,
    TransactionWriteError,
)


class GodotHeadlessAdapter(GodotEngineAdapter):
    """
    基于 `godot --headless --path ... --script res://addons/godot_agent_harness/headless_runner.gd` 的无头后端：
    - 严格使用 `try ... finally: terminate_process_tree(proc)` 清理子进程树，防止 `.godot/` 被锁死；
    - `--headless` 使用 Dummy 渲染驱动，调用 `capture_viewport()` 时直接抛出 `HeadlessRenderingUnavailableError`；
    - 支持注入 `command_runner` / `runner` 进行离线契约测试。
    """

    RUNNER_SCRIPT_RES = "res://addons/godot_agent_harness/headless_runner.gd"

    def __init__(
        self,
        project_dir: str | Path,
        *,
        godot_bin: str | Path | None = None,
        command_runner: Callable[..., Any] | None = None,
        runner: Callable[..., Any] | None = None,
        scratch_dir: str | Path | None = None,
        timeout_s: float = 120.0,
        open_scene: str = "res://scenes/demo_3d.tscn",
    ) -> None:
        self.project_dir = Path(project_dir)
        self._explicit_godot_bin = str(godot_bin) if godot_bin is not None else None
        self._runner = command_runner or runner
        self.scratch_dir = Path(scratch_dir) if scratch_dir is not None else None
        self.timeout_s = self._validate_timeout(timeout_s)
        self._open_scene = open_scene
        self._probe_result: GodotProbeResult | None = None
        self._last_state = EngineRuntimeState(
            is_playtest_active=False,
            open_scene=open_scene,
            dirty_scenes=[],
            editor_connected=False,
        )
        self._tx_counter = 0
        self._tx_backups: dict[str, dict[str, tuple[bool, bytes]]] = {}

    @staticmethod
    def _validate_timeout(timeout_s: float) -> float:
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)):
            raise ValueError(f"timeout_s must be a finite number > 0, got {timeout_s!r}")
        fval = float(timeout_s)
        if not math.isfinite(fval) or fval <= 0.0:
            raise ValueError(f"timeout_s must be finite and > 0, got {fval!r}")
        return fval

    def probe_binary(self) -> GodotProbeResult:
        if self._probe_result is None:
            self._probe_result = probe_godot_binary(self._explicit_godot_bin)
        return self._probe_result

    def validate_project(self) -> dict[str, Any]:
        project_file = self.project_dir / "project.godot"
        if not project_file.is_file():
            raise FileNotFoundError(f"Missing project.godot at {project_file}")
        content = project_file.read_text(encoding="utf-8")
        runner_file = (
            self.project_dir
            / "addons"
            / "godot_agent_harness"
            / "headless_runner.gd"
        )
        if not runner_file.is_file():
            raise FileNotFoundError(f"Missing headless_runner.gd at {runner_file}")
        return {
            "project_file": str(project_file),
            "has_harness_plugin": "godot_agent_harness/plugin.cfg" in content,
        }

    def _resolve_binary(self) -> str:
        if self._explicit_godot_bin and self._runner is not None:
            return self._explicit_godot_bin
        probe = self.probe_binary()
        if not probe.available or not probe.binary_path:
            raise AdapterError(
                probe.error or f"Godot binary unavailable (status={probe.status}).",
                code=f"GODOT_{probe.status.upper()}",
                details={"probe_status": probe.status, "candidates": list(probe.checked_candidates)},
            )
        return probe.binary_path

    def build_command(
        self,
        *,
        script_path: str = RUNNER_SCRIPT_RES,
        extra_args: Sequence[str] = (),
        check_only: bool = False,
        command_file: str | Path | None = None,
        command_json: str | None = None,
        result_file: str | Path | None = None,
        scene_path: str | None = None,
    ) -> list[str]:
        binary = (
            self._explicit_godot_bin
            if (self._explicit_godot_bin and self._runner is not None)
            else self._resolve_binary()
        )
        cmd: list[str] = [
            binary,
            "--headless",
            "--path",
            str(self.project_dir),
            "--script",
            script_path,
            "--",
        ]
        if scene_path:
            cmd.extend(["--scene", scene_path])
        if check_only:
            cmd.append("--check-only")
        if command_file is not None:
            cmd.extend(["--command-file", str(command_file)])
        if command_json is not None:
            cmd.extend(["--command-json", command_json])
        if result_file is not None:
            cmd.extend(["--result-file", str(result_file)])
        cmd.extend(str(a) for a in extra_args)
        return cmd

    def _run_subprocess(self, cmd: list[str], timeout_s: float) -> tuple[int, str, str]:
        if self._runner is not None:
            res = self._runner(cmd, timeout_s=timeout_s)
            if isinstance(res, dict):
                return (
                    int(res.get("returncode", 0)),
                    str(res.get("stdout", "")),
                    str(res.get("stderr", "")),
                )
            return (
                int(getattr(res, "returncode", 0)),
                str(getattr(res, "stdout", "")),
                str(getattr(res, "stderr", "")),
            )

        proc: subprocess.Popen[str] | None = None
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            stdout, stderr = proc.communicate(timeout=timeout_s)
            return int(proc.returncode or 0), stdout or "", stderr or ""
        except subprocess.TimeoutExpired as exc:
            raise AdapterError(
                f"Godot headless command timed out after {timeout_s:.1f}s.",
                code="HEADLESS_TIMEOUT",
                details={"cmd": cmd, "timeout_s": timeout_s},
            ) from exc
        except OSError as exc:
            raise AdapterError(
                f"Failed to execute Godot headless process: {exc}",
                code="HEADLESS_PROCESS_ERROR",
            ) from exc
        finally:
            terminate_process_tree(proc)

    def _run_headless_payload(
        self, payload: dict[str, Any], *, timeout_s: float | None = None, check_only: bool = False
    ) -> dict[str, Any]:
        self.validate_project()
        eff_timeout = self._validate_timeout(timeout_s if timeout_s is not None else self.timeout_s)
        temp_root = Path(
            tempfile.mkdtemp(
                prefix="godot_hl_",
                dir=str(self.scratch_dir) if self.scratch_dir is not None else None,
            )
        )
        try:
            cmd_file = temp_root / "cmd.json"
            res_file = temp_root / "res.json"
            if not check_only:
                cmd_file.write_text(
                    json.dumps(payload, ensure_ascii=False), encoding="utf-8"
                )
            cmd = self.build_command(
                check_only=check_only,
                command_file=None if check_only else cmd_file,
                result_file=res_file,
                scene_path=self._open_scene,
            )
            rc, stdout, stderr = self._run_subprocess(cmd, eff_timeout)

            if res_file.is_file():
                parsed = json.loads(res_file.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    return parsed

            for line in reversed(stdout.splitlines()):
                marker = "GODOT_HARNESS_RESULT:"
                idx = line.find(marker)
                if idx >= 0:
                    raw_json = line[idx + len(marker) :].strip()
                    parsed = json.loads(raw_json)
                    if isinstance(parsed, dict):
                        return parsed

            if rc != 0:
                return {
                    "success": False,
                    "error": stderr.strip() or stdout.strip() or f"Godot headless exited with code {rc}",
                }
            return {"success": False, "error": "Missing GODOT_HARNESS_RESULT output from headless runner."}
        finally:
            shutil.rmtree(temp_root, ignore_errors=True)

    def connect(self) -> HealthStatus:
        try:
            self.validate_project()
            if self._runner is None:
                probe = self.probe_binary()
                if not probe.available:
                    return HealthStatus(
                        healthy=False,
                        endpoint="headless",
                        details={"probe_status": probe.status},
                        error=probe.error,
                    )
            res = self._run_headless_payload({}, check_only=True)
            ok = bool(res.get("success", False))
            state_data = res.get("state") or {}
            version = str(state_data.get("godot_version") or (self._probe_result.version if self._probe_result else ""))
            return HealthStatus(
                healthy=ok,
                engine_version=version,
                endpoint="headless",
                details=res,
                error=None if ok else str(res.get("error", "Headless check failed.")),
            )
        except Exception as exc:
            return HealthStatus(healthy=False, endpoint="headless", error=str(exc))

    def get_state(self) -> EngineRuntimeState:
        if self._runner is None:
            probe = self.probe_binary()
            if not probe.available:
                return self._last_state
        try:
            res = self._run_headless_payload({"op": "state"})
            data = res.get("data") or res.get("state") or {}
            self._last_state = EngineRuntimeState(
                is_playtest_active=bool(data.get("is_playtest_active", False)),
                open_scene=str(data.get("open_scene") or self._open_scene),
                dirty_scenes=list(data.get("dirty_scenes", [])),
                active_transaction_id=data.get("active_transaction_id"),
                editor_connected=False,
                godot_version=str(data.get("godot_version", "")),
            )
        except Exception:
            pass
        return self._last_state

    def _backup_res_file_for_active_txs(self, res_path: str) -> None:
        if not self._tx_backups or not res_path.startswith("res://"):
            return
        rel = res_path[len("res://") :]
        disk_path = self.project_dir / rel
        existed = disk_path.is_file()
        content = disk_path.read_bytes() if existed else b""
        for backups in self._tx_backups.values():
            if res_path not in backups:
                backups[res_path] = (existed, content)

    def execute_serial(
        self, action: str, params: dict[str, Any], timeout_s: float
    ) -> AdapterResult:
        eff_timeout = self._validate_timeout(timeout_s)
        norm_action = action.strip().lower()
        if norm_action in {"write_gdscript", "edit_gdscript", "write_source_file"}:
            res_path = str(params.get("res_path") or params.get("script_path") or params.get("file_path") or "").strip()
            if res_path.lower().startswith(PROTECTED_HARNESS_ADDON_PREFIX.lower()):
                return AdapterResult(
                    success=False,
                    action=action,
                    error=f"Write forbidden inside protected addon: {res_path}",
                )
            self._backup_res_file_for_active_txs(res_path)

        res = self._run_headless_payload(
            {"op": "execute", "action": action, "params": params},
            timeout_s=eff_timeout,
        )
        if res.get("code") == "PLAYTEST_PERSISTENCE_BLOCKED":
            raise PlaytestPersistenceBlockedError(
                str(res.get("error", "Persistence blocked.")),
                code="PLAYTEST_PERSISTENCE_BLOCKED",
            )
        return AdapterResult(
            success=bool(res.get("success", False)),
            action=action,
            data=res.get("data"),
            error=res.get("error"),
        )

    def read_property(self, node_path: str, property_name: str) -> Any:
        res = self._run_headless_payload(
            {"op": "read_property", "node_path": node_path, "property_name": property_name}
        )
        if not res.get("success", False) and property_name not in ("__node_snapshot__", "__file_sha256__"):
            raise TransactionWriteError(
                str(res.get("error", "read_property failed in headless mode.")),
                code="READ_PROPERTY_FAILED",
            )
        return res.get("value")

    def begin_transaction(self, label: str) -> str:
        self._tx_counter += 1
        tx_id = f"hl-tx-{self._tx_counter:04d}-{uuid.uuid4().hex[:6]}"
        self._tx_backups[tx_id] = {}
        return tx_id

    def end_transaction(self, tx_id: str, commit: bool) -> None:
        backups = self._tx_backups.pop(tx_id, None)
        if backups is None or commit:
            return
        for res_path, (existed, raw_bytes) in backups.items():
            if not res_path.startswith("res://"):
                continue
            disk_path = self.project_dir / res_path[len("res://") :]
            if existed:
                disk_path.parent.mkdir(parents=True, exist_ok=True)
                disk_path.write_bytes(raw_bytes)
            elif disk_path.exists():
                disk_path.unlink()

    def save_scene(self, scene_path: str | None = None) -> SaveResult:
        res = self._run_headless_payload({"op": "save_scene", "scene_path": scene_path})
        if res.get("code") == "PLAYTEST_PERSISTENCE_BLOCKED":
            raise PlaytestPersistenceBlockedError(
                str(res.get("error", "Cannot save scene during Playtest.")),
                code="PLAYTEST_PERSISTENCE_BLOCKED",
            )
        return SaveResult(
            success=bool(res.get("success", False)),
            saved_paths=list(res.get("saved_paths", [])),
            failed_paths=list(res.get("failed_paths", [])),
            error=res.get("error"),
        )

    def save_resources(self, resource_paths: list[str]) -> SaveResult:
        res = self._run_headless_payload(
            {"op": "save_resources", "resource_paths": list(resource_paths)}
        )
        return SaveResult(
            success=bool(res.get("success", False)),
            saved_paths=list(res.get("saved_paths", [])),
            failed_paths=list(res.get("failed_paths", [])),
            error=res.get("error"),
        )

    def query_node_lock(self, node_path: str) -> str:
        res = self._run_headless_payload({"op": "query_node_lock", "node_path": node_path})
        lock_val = str(res.get("lock", "editable")).strip().lower()
        return lock_val if lock_val in {"editable", "protected", "locked"} else "editable"

    def capture_viewport(
        self,
        *,
        dimension: Literal["2d", "3d"] = "3d",
        camera_pose: dict[str, Any] | None = None,
        width: int = 960,
        height: int = 540,
    ) -> bytes:
        raise HeadlessRenderingUnavailableError(
            "Godot --headless uses Dummy renderer without GPU framebuffer; viewport capture is unavailable.",
            code="HEADLESS_RENDERING_UNAVAILABLE",
            details={"dimension": dimension, "width": width, "height": height},
        )

    def probe_scene_nodes(
        self,
        prefix: str,
        *,
        include_untagged: bool = False,
        max_nodes: int = 240,
    ) -> dict[str, Any]:
        return self._run_headless_payload(
            {
                "op": "sync_probe",
                "prefix": prefix,
                "include_untagged": bool(include_untagged),
                "max_nodes": int(max_nodes),
            }
        )
