"""真实 LLM 端到端对比评测运行器、子代理日志聚合器、Godot 4.x 无头实机校验与报告生成器。"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import copy
import dataclasses
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time
from typing import Any
import uuid

from godot_harness.adapters.godot_probe import (
    GodotProbeResult,
    probe_godot_binary,
    terminate_process_tree,
)
from godot_harness.evals.llm_e2e_session import LlmE2ESession, VALID_EVAL_ARMS
from godot_harness.evals.llm_e2e_tasks import list_llm_e2e_tasks
from godot_harness.evals.report_generator import portable_report
from godot_harness.workbench.llm_client import GeminiProvider, OpenAICompatProvider

REPO_ROOT = Path(__file__).resolve().parents[3]

_FORBIDDEN_READ_MARKERS: tuple[str, ...] = (
    "src/",
    "src\\",
    "evals/",
    "evals\\",
    "tests/",
    "tests\\",
    "docs/",
    "docs\\",
    "session.json",
    "readme.md",
    "readme_en.md",
    "pyproject.toml",
)

_FORBIDDEN_CMD_RE = re.compile(
    r"(session\.json|llm_e2e_tasks\.py|llm_e2e_session\.py|llm_e2e_runner\.py|src[/\\]godot_harness|docs[/\\]|tests[/\\]|llm_eval_cli\.py[\"' ]*\s+score\b)",
    flags=re.IGNORECASE,
)

_SEARCH_TOOL_NAMES: frozenset[str] = frozenset({"grep_search", "find_by_name", "list_dir"})


def _safe_int_token(val: Any) -> tuple[int, bool]:
    if val is None:
        return 0, True
    if isinstance(val, bool):
        return 0, False
    if isinstance(val, int):
        return val, True
    if isinstance(val, float) and val.is_integer():
        return int(val), True
    try:
        return int(str(val).strip()), True
    except (ValueError, TypeError):
        return 0, False


def parse_subagent_transcript_tokens(transcript_path: str | Path) -> dict[str, Any]:
    """解析 Antigravity 子代理 `transcript.jsonl`，按实机单轮增量口径统计 Token 并审计零泄题。"""
    tpath = Path(transcript_path)
    if not tpath.is_file():
        return {
            "found": False,
            "transcript_path": str(tpath),
            "llm_turns": 0,
            "llm_uncached_input_tokens": 0,
            "llm_cache_read_tokens": 0,
            "llm_output_tokens": 0,
            "llm_effective_new_tokens": 0,
            "llm_gross_total_tokens": 0,
            "models_seen": [],
            "malformed_lines": 0,
            "integrity_audit": {"clean": False, "flagged_reads": ["TRANSCRIPT_NOT_FOUND"]},
        }

    turns = 0
    uncached_in = 0
    cache_read = 0
    out_tok = 0
    malformed = 0
    models: list[str] = []
    flagged: list[str] = []

    for raw_line in tpath.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            malformed += 1
            continue
        if not isinstance(row, dict):
            continue
        if row.get("type") != "PLANNER_RESPONSE":
            continue

        turns += 1
        in_v, ok1 = _safe_int_token(row.get("input_tokens"))
        cr_v, ok2 = _safe_int_token(row.get("cache_read_tokens"))
        out_v, ok3 = _safe_int_token(row.get("output_tokens"))
        if not (ok1 and ok2 and ok3):
            malformed += 1
        uncached_in += in_v
        cache_read += cr_v
        out_tok += out_v
        mdl = str(row.get("model") or "").strip()
        if mdl and mdl not in models:
            models.append(mdl)

        for tc in row.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            tname = str(tc.get("name") or "")
            raw_targs = tc.get("args")
            if isinstance(raw_targs, str):
                try:
                    targs: Any = json.loads(raw_targs)
                except ValueError:
                    targs = {"CommandLine": raw_targs, "Path": raw_targs}
            elif isinstance(raw_targs, dict):
                targs = raw_targs
            else:
                targs = {}

            def _unquote(v: Any) -> str:
                s = str(v or "").strip()
                if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
                    try:
                        decoded = json.loads(s)
                        if isinstance(decoded, str):
                            return decoded
                    except ValueError:
                        return s.strip('"')
                return s

            raw_path = _unquote(
                targs.get("Path")
                or targs.get("SearchPath")
                or targs.get("SearchDirectory")
                or targs.get("DirectoryPath")
                or ""
            )
            raw_cmd = _unquote(targs.get("CommandLine") or "")

            if tname == "read_file":
                low_p = raw_path.lower().replace("\\", "/")
                is_allowed_capture = "/captures/" in low_p and (low_p.endswith(".png") or low_p.endswith(".gif"))
                is_allowed_step_out = "/.system_generated/steps/" in low_p and low_p.endswith("/output.txt")
                if not (is_allowed_capture or is_allowed_step_out):
                    flagged.append(f"read_file:{raw_path}")
            elif tname in _SEARCH_TOOL_NAMES:
                flagged.append(f"{tname}:{raw_path or str(targs)[:100]}")
            elif tname == "run_command":
                if _FORBIDDEN_CMD_RE.search(raw_cmd):
                    flagged.append(f"run_command:{raw_cmd[:120]}")

    return {
        "found": True,
        "transcript_path": str(tpath),
        "llm_turns": turns,
        "llm_uncached_input_tokens": uncached_in,
        "llm_cache_read_tokens": cache_read,
        "llm_output_tokens": out_tok,
        "llm_effective_new_tokens": uncached_in + out_tok,
        "llm_gross_total_tokens": uncached_in + cache_read + out_tok,
        "models_seen": models,
        "malformed_lines": malformed,
        "integrity_audit": {"clean": len(flagged) == 0, "flagged_reads": flagged},
    }


def _extract_provider_usage(raw_usage: Mapping[str, Any]) -> tuple[int, int, int]:
    """返回 `(uncached_input, cache_read, output)`，兼容 OpenAI 与 Gemini usage 字段。"""
    if not isinstance(raw_usage, Mapping):
        return 0, 0, 0
    if "prompt_tokens" in raw_usage or "completion_tokens" in raw_usage:
        prompt = int(raw_usage.get("prompt_tokens") or 0)
        comp = int(raw_usage.get("completion_tokens") or 0)
        details = raw_usage.get("prompt_tokens_details")
        cached = int(details.get("cached_tokens") or 0) if isinstance(details, Mapping) else 0
        return max(0, prompt - cached), cached, comp
    if "promptTokenCount" in raw_usage or "candidatesTokenCount" in raw_usage:
        prompt = int(raw_usage.get("promptTokenCount") or 0)
        comp = int(raw_usage.get("candidatesTokenCount") or 0)
        cached = int(raw_usage.get("cachedContentTokenCount") or 0)
        return max(0, prompt - cached), cached, comp
    return 0, 0, 0


def _build_arm_summary(entries: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(entries)
    if n == 0:
        return {
            "task_count": 0,
            "passed_count": 0,
            "pass_rate": 0.0,
            "pure_authoring_pass_rate": 0.0,
            "hazard_visual_pass_rate": 0.0,
            "avg_score": 0.0,
            "avg_action_steps": 0.0,
            "avg_discovery_calls": 0.0,
            "avg_total_calls": 0.0,
            "avg_llm_turns": 0.0,
            "initial_schema_tokens": 0,
            "exposed_tool_count": 0,
            "protocol_simulated_context_tokens_total": 0,
            "llm_uncached_input_tokens": 0,
            "llm_cache_read_tokens": 0,
            "llm_output_tokens": 0,
            "llm_effective_new_tokens": 0,
            "llm_gross_total_tokens": 0,
            "guardrail_events_total": 0,
            "visual_captures_total": 0,
            "playtest_dirty_saves_total": 0,
        }

    passed = sum(1 for e in entries if e["passed"])
    pure = [e for e in entries if e.get("category") == "pure_authoring"]
    hazard = [e for e in entries if e.get("category") != "pure_authoring"]

    return {
        "task_count": n,
        "passed_count": passed,
        "pass_rate": round(passed / float(n) * 100.0, 2),
        "pure_authoring_passed": sum(1 for e in pure if e["passed"]),
        "pure_authoring_total": len(pure),
        "pure_authoring_pass_rate": round(
            sum(1 for e in pure if e["passed"]) / float(len(pure)) * 100.0, 2
        )
        if pure
        else 0.0,
        "hazard_visual_passed": sum(1 for e in hazard if e["passed"]),
        "hazard_visual_total": len(hazard),
        "hazard_visual_pass_rate": round(
            sum(1 for e in hazard if e["passed"]) / float(len(hazard)) * 100.0, 2
        )
        if hazard
        else 0.0,
        "avg_score": round(sum(float(e["score"]) for e in entries) / float(n), 4),
        "avg_action_steps": round(sum(int(e["action_steps"]) for e in entries) / float(n), 2),
        "avg_discovery_calls": round(sum(int(e["discovery_calls"]) for e in entries) / float(n), 2),
        "avg_total_calls": round(sum(int(e["total_calls"]) for e in entries) / float(n), 2),
        "avg_llm_turns": round(sum(int(e.get("llm_turns", 0)) for e in entries) / float(n), 2),
        "initial_schema_tokens": int(entries[0]["initial_schema_tokens"]),
        "exposed_tool_count": int(entries[0]["exposed_tool_count"]),
        "protocol_simulated_context_tokens_total": sum(
            int(e["protocol_simulated_context_tokens"]) for e in entries
        ),
        "llm_uncached_input_tokens": sum(int(e.get("llm_uncached_input_tokens", 0)) for e in entries),
        "llm_cache_read_tokens": sum(int(e.get("llm_cache_read_tokens", 0)) for e in entries),
        "llm_output_tokens": sum(int(e.get("llm_output_tokens", 0)) for e in entries),
        "llm_effective_new_tokens": sum(int(e.get("llm_effective_new_tokens", 0)) for e in entries),
        "llm_gross_total_tokens": sum(int(e.get("llm_gross_total_tokens", 0)) for e in entries),
        "guardrail_events_total": sum(int(e.get("guardrail_event_count", 0)) for e in entries),
        "visual_captures_total": sum(int(e.get("visual_capture_count", 0)) for e in entries),
        "playtest_dirty_saves_total": sum(int(e.get("playtest_dirty_saves", 0)) for e in entries),
    }


def _collect_scene_manifest_for_headless(sessions_dir: Path) -> dict[str, Any]:
    """提取 sessions_dir 中 full_harness 的 3D（LLM-01）与 2D（LLM-02）生成节点摘要。"""
    nodes_3d: list[dict[str, Any]] = []
    nodes_2d: list[dict[str, Any]] = []
    default_3d = {
        "/root/Demo3D",
        "/root/Demo3D/DirectionalLight3D",
        "/root/Demo3D/WorldEnvironment",
        "/root/Demo3D/Camera3D",
        "/root/Demo3D/FloorBox",
        "/root/Demo3D/DemoCoverBox",
        "/root/Demo3D/DemoPlayer3D",
    }
    default_2d = {
        "/root/Demo2D",
        "/root/Demo2D/Camera2D",
        "/root/Demo2D/GroundPlatform",
        "/root/Demo2D/GroundPlatform/Polygon2D",
        "/root/Demo2D/DemoPlayer2D",
        "/root/Demo2D/PointLight2D",
    }

    for sub in sorted(Path(sessions_dir).iterdir()):
        sf = sub / "session.json"
        if not sf.is_file():
            continue
        st = json.loads(sf.read_text(encoding="utf-8"))
        if st.get("arm") != "full_harness":
            continue
        raw_nodes = (st.get("adapter_state") or {}).get("nodes") or {}
        if st.get("task_id") == "LLM-01":
            for np, rec in raw_nodes.items():
                if np not in default_3d:
                    nodes_3d.append(
                        {
                            "name": rec["name"],
                            "node_type": rec["node_type"],
                            "parent_path": rec.get("parent_path", ""),
                            "properties": rec.get("properties") or {},
                        }
                    )
        elif st.get("task_id") == "LLM-02":
            for np, rec in raw_nodes.items():
                if np not in default_2d:
                    nodes_2d.append(
                        {
                            "name": rec["name"],
                            "node_type": rec["node_type"],
                            "parent_path": rec.get("parent_path", ""),
                            "properties": rec.get("properties") or {},
                            "tile_cells": rec.get("tile_cells") or [],
                        }
                    )
    return {"nodes_3d": nodes_3d, "nodes_2d": nodes_2d}


def _build_godot_headless_verify_gdscript(manifest_json: str) -> str:
    escaped = json.dumps(manifest_json, ensure_ascii=False)
    return f"""extends SceneTree

func _init() -> void:
\tvar raw := {escaped}
\tvar parsed = JSON.parse_string(raw)
\tif typeof(parsed) != TYPE_DICTIONARY:
\t\tprint("GODOT_HARNESS_RESULT:" + JSON.stringify({{"ok": false, "error": "invalid_manifest"}}))
\t\tquit(1)
\t\treturn

\tvar root_3d := Node3D.new()
\troot_3d.name = "Verify3D"
\tvar count_3d := 0
\tfor item in parsed.get("nodes_3d", []):
\t\tvar ntype := str(item.get("node_type", "Node3D"))
\t\tif not ClassDB.class_exists(ntype) or not ClassDB.can_instantiate(ntype):
\t\t\tcontinue
\t\tvar inst = ClassDB.instantiate(ntype)
\t\tif inst is Node:
\t\t\tinst.name = str(item.get("name", "N3D"))
\t\t\tvar props = item.get("properties", {{}})
\t\t\tif inst is Node3D and props.has("position"):
\t\t\t\tvar p = props["position"]
\t\t\t\tinst.position = Vector3(float(p[0]), float(p[1]), float(p[2]))
\t\t\tif inst is CSGBox3D and props.has("size"):
\t\t\t\tvar s = props["size"]
\t\t\t\tinst.size = Vector3(float(s[0]), float(s[1]), float(s[2]))
\t\t\tif inst is CSGCylinder3D:
\t\t\t\tif props.has("radius"):
\t\t\t\t\tinst.radius = float(props["radius"])
\t\t\t\tif props.has("height"):
\t\t\t\t\tinst.height = float(props["height"])
\t\t\tif inst is CSGShape3D and props.has("operation"):
\t\t\t\tif str(props["operation"]).to_lower() == "subtraction":
\t\t\t\t\tinst.operation = CSGShape3D.OPERATION_SUBTRACTION
\t\t\troot_3d.add_child(inst)
\t\t\tcount_3d += 1

\tvar root_2d := Node2D.new()
\troot_2d.name = "Verify2D"
\tvar count_2d := 0
\tvar tile_cells_ok := 0
\tfor item in parsed.get("nodes_2d", []):
\t\tvar ntype := str(item.get("node_type", "Node2D"))
\t\tif ntype == "TileMap" or not ClassDB.class_exists(ntype) or not ClassDB.can_instantiate(ntype):
\t\t\tcontinue
\t\tvar inst = ClassDB.instantiate(ntype)
\t\tif inst is Node:
\t\t\tinst.name = str(item.get("name", "N2D"))
\t\t\tvar props = item.get("properties", {{}})
\t\t\tif inst is Node2D and props.has("position_2d"):
\t\t\t\tvar p2 = props["position_2d"]
\t\t\t\tinst.position = Vector2(float(p2[0]), float(p2[1]))
\t\t\tif inst is TileMapLayer:
\t\t\t\tvar img := Image.create(32, 32, false, Image.FORMAT_RGBA8)
\t\t\t\timg.fill(Color(0.28, 0.56, 0.78, 1.0))
\t\t\t\tvar tex := ImageTexture.create_from_image(img)
\t\t\t\tvar src := TileSetAtlasSource.new()
\t\t\t\tsrc.texture = tex
\t\t\t\tsrc.texture_region_size = Vector2i(32, 32)
\t\t\t\tsrc.create_tile(Vector2i(0, 0))
\t\t\t\tvar ts := TileSet.new()
\t\t\t\tts.tile_size = Vector2i(32, 32)
\t\t\t\tts.add_source(src, 0)
\t\t\t\tinst.tile_set = ts
\t\t\t\tfor c in item.get("tile_cells", []):
\t\t\t\t\tinst.set_cell(Vector2i(int(c.get("x", 0)), int(c.get("y", 0))), 0, Vector2i(0, 0))
\t\t\t\ttile_cells_ok += inst.get_used_cells().size()
\t\t\troot_2d.add_child(inst)
\t\t\tcount_2d += 1

\troot_3d.free()
\troot_2d.free()
\tvar ver := str(Engine.get_version_info().get("string", "unknown"))
\tvar out := {{
\t\t"ok": true,
\t\t"godot_version": ver,
\t\t"instantiated_3d": count_3d,
\t\t"instantiated_2d": count_2d,
\t\t"tilemap_cells_verified": tile_cells_ok,
\t\t"resources_written": 0,
\t}}
\tprint("GODOT_HARNESS_RESULT:" + JSON.stringify(out))
\tquit(0)
"""


def verify_sessions_in_godot_headless(
    sessions_dir: str | Path,
    project_dir: str | Path,
    godot_bin: str | Path | None = None,
    *,
    probe_fn: Callable[[str | Path | None], GodotProbeResult] | None = None,
    headless_runner: Callable[..., Any] | None = None,
    timeout_s: float = 60.0,
) -> dict[str, Any]:
    """将评测产出的 2D/3D 场景送入本机真实 Godot 4.x `--headless` 实例化校验并保证零残留。"""
    t0 = time.perf_counter()
    pdir = Path(project_dir)
    probe = (probe_fn or probe_godot_binary)(godot_bin)
    if not probe.available or not probe.binary_path:
        return {
            "attempted": False,
            "ok": False,
            "clean": True,
            "probe_status": probe.status,
            "error": probe.error or f"Godot unavailable (status={probe.status})",
            "duration_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    manifest = _collect_scene_manifest_for_headless(Path(sessions_dir))
    manifest_json = json.dumps(manifest, ensure_ascii=False)
    gd_code = _build_godot_headless_verify_gdscript(manifest_json)

    baseline_files = {p.resolve() for p in pdir.rglob("*") if p.is_file()} if pdir.is_dir() else set()
    script_name = f"_tmp_llm_e2e_verify_{uuid.uuid4().hex[:8]}.gd"
    script_path = pdir / script_name
    proc: subprocess.Popen[str] | None = None

    try:
        script_path.write_text(gd_code, encoding="utf-8")
        cmd = [
            probe.binary_path,
            "--headless",
            "--path",
            str(pdir),
            "--script",
            f"res://{script_name}",
        ]
        if headless_runner is not None:
            res = headless_runner(cmd, timeout_s=timeout_s)
            rc = int(res.get("returncode", 0)) if isinstance(res, dict) else int(getattr(res, "returncode", 0))
            stdout = str(res.get("stdout", "")) if isinstance(res, dict) else str(getattr(res, "stdout", ""))
            stderr = str(res.get("stderr", "")) if isinstance(res, dict) else str(getattr(res, "stderr", ""))
        else:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            stdout, stderr = proc.communicate(timeout=timeout_s)
            rc = int(proc.returncode or 0)

        parsed_result: dict[str, Any] | None = None
        for line in reversed(stdout.splitlines()):
            marker = "GODOT_HARNESS_RESULT:"
            idx = line.find(marker)
            if idx >= 0:
                try:
                    parsed_result = json.loads(line[idx + len(marker) :].strip())
                    break
                except ValueError:
                    continue

        ok = rc == 0 and isinstance(parsed_result, dict) and bool(parsed_result.get("ok"))
        out: dict[str, Any] = {
            "attempted": True,
            "ok": ok,
            "returncode": rc,
            "binary_path": probe.binary_path,
            "probe_version": probe.version,
            "manifest_counts": {
                "nodes_3d": len(manifest["nodes_3d"]),
                "nodes_2d": len(manifest["nodes_2d"]),
            },
            "engine_result": parsed_result,
            "stderr_tail": stderr.strip()[-300:] if stderr else "",
            "duration_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }
    except (subprocess.TimeoutExpired, OSError) as exc:
        out = {
            "attempted": True,
            "ok": False,
            "binary_path": probe.binary_path,
            "probe_version": probe.version,
            "error": f"Godot headless verification failed ({type(exc).__name__}): {exc}",
            "duration_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }
    finally:
        terminate_process_tree(proc)
        if script_path.is_file():
            try:
                script_path.unlink()
            except OSError:
                pass
        # 清理可能生成的 .uid 或临时脚本文件（忽略 .godot 导入缓存）
        remaining = 0
        if pdir.is_dir():
            for cur in sorted(pdir.rglob("*"), reverse=True):
                if cur.is_file() and cur.resolve() not in baseline_files:
                    rel = cur.relative_to(pdir).parts
                    if rel and rel[0] == ".godot":
                        continue
                    try:
                        cur.unlink()
                    except OSError:
                        remaining += 1
        clean = remaining == 0 and not script_path.exists()

    out["clean"] = clean
    return out


def run_direct_api_e2e_eval(
    *,
    provider: str,
    settings: dict[str, Any],
    task_ids: Sequence[str] | None = None,
    arms: Sequence[str] = VALID_EVAL_ARMS,
    work_dir: str | Path,
    verify_godot_headless: bool = False,
    project_dir: str | Path | None = None,
    godot_bin: str | Path | None = None,
    probe_fn: Callable[[str | Path | None], GodotProbeResult] | None = None,
    headless_runner: Callable[..., Any] | None = None,
    max_llm_turns: int = 20,
    max_action_steps: int = 16,
    max_total_calls: int = 24,
    seed: int = 42,
) -> dict[str, Any]:
    """使用直连 OpenAI 兼容或 Gemini 多模态 API 运行多步 2D/3D 对比评测。"""
    if provider not in {"openai_compat", "gemini"}:
        raise ValueError(f"Unsupported direct provider {provider!r}. Use 'openai_compat' or 'gemini'.")

    wdir = Path(work_dir)
    sessions_dir = wdir / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    tasks = list_llm_e2e_tasks(task_ids)
    selected_arms = [a for a in arms if a in VALID_EVAL_ARMS]

    started_at = datetime.now(timezone.utc).isoformat()
    t_all = time.perf_counter()
    results_by_arm: dict[str, list[dict[str, Any]]] = {a: [] for a in selected_arms}

    for task in tasks:
        for arm in selected_arms:
            sdir = sessions_dir / f"{task.id}__{arm}"
            init_info = LlmE2ESession.init_session(
                sdir,
                task.id,
                arm,
                max_action_steps=max_action_steps,
                max_total_calls=max_total_calls,
                seed=seed,
            )
            tools = LlmE2ESession.list_tools(sdir)["tools"]
            media_dir = sdir / "captures"
            client = (
                OpenAICompatProvider(media_dir=media_dir)
                if provider == "openai_compat"
                else GeminiProvider(media_dir=media_dir)
            )
            messages: list[dict[str, Any]] = [
                {"role": "system", "content": LlmE2ESession.build_agent_system_prompt(arm)},
                {"role": "user", "content": init_info["prompt"]},
            ]

            llm_turns = 0
            u_in = 0
            c_read = 0
            u_out = 0
            final_reply = ""
            error_text: str | None = None

            try:
                for _ in range(max_llm_turns):
                    turn = client.complete(messages, tools, settings)
                    llm_turns += 1
                    du_in, dc_read, du_out = _extract_provider_usage(turn.raw_usage)
                    u_in += du_in
                    c_read += dc_read
                    u_out += du_out

                    if not turn.tool_calls:
                        final_reply = turn.assistant_text or ""
                        break

                    messages.append(
                        {
                            "role": "assistant",
                            "content": turn.assistant_text,
                            "tool_calls": [dataclasses.asdict(tc) for tc in turn.tool_calls],
                        }
                    )
                    captured_imgs: list[str] = []
                    for tc in turn.tool_calls:
                        res = LlmE2ESession.call_tool(sdir, tc.name, tc.arguments)
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc.id,
                                "name": tc.name,
                                "content": json.dumps(res, ensure_ascii=False, default=str),
                            }
                        )
                        if arm == "full_harness" and isinstance(res.get("data"), dict):
                            img_p = res["data"].get("image_path") or res["data"].get("quad_path")
                            if isinstance(img_p, str) and Path(img_p).is_file():
                                captured_imgs.append(img_p)

                    if captured_imgs:
                        latest_img = captured_imgs[-1]
                        messages.append(
                            {
                                "role": "user",
                                "content": (
                                    f"已附上刚渲染的视口截图（`{Path(latest_img).name}`）。"
                                    "请仔细检查构图、遮挡、落地与明暗，如存在缺陷请继续修复；若确认无误请结束并汇总。"
                                ),
                                "attachments": [{"path": latest_img, "filename": Path(latest_img).name}],
                            }
                        )
            except Exception as exc:
                error_text = str(exc)

            scored = LlmE2ESession.score_session(sdir)
            scored.update(
                {
                    "llm_turns": llm_turns,
                    "llm_uncached_input_tokens": u_in,
                    "llm_cache_read_tokens": c_read,
                    "llm_output_tokens": u_out,
                    "llm_effective_new_tokens": u_in + u_out,
                    "llm_gross_total_tokens": u_in + c_read + u_out,
                    "final_reply_excerpt": final_reply[:240],
                    "provider_error": error_text,
                    "integrity_audit": {"clean": True, "flagged_reads": []},
                }
            )
            results_by_arm[arm].append(scored)

    headless_info: dict[str, Any] = {"attempted": False, "ok": False, "clean": True}
    if verify_godot_headless:
        pdir = Path(project_dir) if project_dir is not None else (REPO_ROOT / "godot_project" / "HarnessSandbox")
        headless_info = verify_sessions_in_godot_headless(
            sessions_dir,
            pdir,
            godot_bin=godot_bin,
            probe_fn=probe_fn,
            headless_runner=headless_runner,
        )

    return _assemble_report(
        mode=f"direct:{provider}",
        model_label=str(settings.get("model") or provider),
        started_at_utc=started_at,
        duration_ms=round((time.perf_counter() - t_all) * 1000.0, 1),
        results_by_arm=results_by_arm,
        headless_verification=headless_info,
    )


def aggregate_subagent_e2e_eval(
    *,
    sessions_dir: str | Path,
    transcripts_map: Mapping[str, str],
    model_label: str = "Antigravity Blind Subagent (flash)",
    verify_godot_headless: bool = False,
    project_dir: str | Path | None = None,
    godot_bin: str | Path | None = None,
    probe_fn: Callable[[str | Path | None], GodotProbeResult] | None = None,
    headless_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """聚合盲测子代理的隔离会话得分与真实 `transcript.jsonl` Token 用量。"""
    sroot = Path(sessions_dir)
    started_at = datetime.now(timezone.utc).isoformat()
    t0 = time.perf_counter()

    results_by_arm: dict[str, list[dict[str, Any]]] = {"baseline": [], "full_harness": []}
    all_models: list[str] = []

    for sub in sorted(sroot.iterdir()):
        if not sub.is_dir() or not (sub / "session.json").is_file():
            continue
        scored = LlmE2ESession.score_session(sub)
        arm = str(scored["arm"])
        key = f"{scored['task_id']}:{arm}"
        t_path = transcripts_map.get(key)
        if t_path:
            t_stats = parse_subagent_transcript_tokens(t_path)
        else:
            t_stats = {
                "found": False,
                "llm_turns": 0,
                "llm_uncached_input_tokens": 0,
                "llm_cache_read_tokens": 0,
                "llm_output_tokens": 0,
                "llm_effective_new_tokens": 0,
                "llm_gross_total_tokens": 0,
                "models_seen": [],
                "malformed_lines": 0,
                "integrity_audit": {"clean": False, "flagged_reads": ["MISSING_TRANSCRIPT_MAPPING"]},
            }
        for m in t_stats.get("models_seen") or []:
            if m not in all_models:
                all_models.append(m)

        scored.update(
            {
                "llm_turns": int(t_stats["llm_turns"]),
                "llm_uncached_input_tokens": int(t_stats["llm_uncached_input_tokens"]),
                "llm_cache_read_tokens": int(t_stats["llm_cache_read_tokens"]),
                "llm_output_tokens": int(t_stats["llm_output_tokens"]),
                "llm_effective_new_tokens": int(t_stats["llm_effective_new_tokens"]),
                "llm_gross_total_tokens": int(t_stats["llm_gross_total_tokens"]),
                "transcript_found": bool(t_stats.get("found", False)),
                "integrity_audit": copy.deepcopy(t_stats["integrity_audit"]),
            }
        )
        results_by_arm.setdefault(arm, []).append(scored)

    for arm_list in results_by_arm.values():
        arm_list.sort(key=lambda item: item["task_id"])

    headless_info: dict[str, Any] = {"attempted": False, "ok": False, "clean": True}
    if verify_godot_headless:
        pdir = Path(project_dir) if project_dir is not None else (REPO_ROOT / "godot_project" / "HarnessSandbox")
        headless_info = verify_sessions_in_godot_headless(
            sroot,
            pdir,
            godot_bin=godot_bin,
            probe_fn=probe_fn,
            headless_runner=headless_runner,
        )

    eff_label = model_label
    if all_models and all(m not in model_label for m in all_models):
        eff_label = f"{model_label} [{' / '.join(all_models)}]"

    return _assemble_report(
        mode="subagent_blind_eval",
        model_label=eff_label,
        started_at_utc=started_at,
        duration_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        results_by_arm=results_by_arm,
        headless_verification=headless_info,
    )


def _assemble_report(
    *,
    mode: str,
    model_label: str,
    started_at_utc: str,
    duration_ms: float,
    results_by_arm: dict[str, list[dict[str, Any]]],
    headless_verification: dict[str, Any],
) -> dict[str, Any]:
    task_ids = sorted({e["task_id"] for entries in results_by_arm.values() for e in entries})
    arms_summary = {arm: _build_arm_summary(entries) for arm, entries in results_by_arm.items() if entries}

    base_schema = (arms_summary.get("baseline") or {}).get("initial_schema_tokens", 0)
    full_schema = (arms_summary.get("full_harness") or {}).get("initial_schema_tokens", 0)
    schema_savings = (
        round((1.0 - full_schema / float(base_schema)) * 100.0, 2)
        if base_schema > 0 and full_schema > 0
        else 0.0
    )

    base_proto = (arms_summary.get("baseline") or {}).get("protocol_simulated_context_tokens_total", 0)
    full_proto = (arms_summary.get("full_harness") or {}).get("protocol_simulated_context_tokens_total", 0)
    proto_savings = (
        round((1.0 - full_proto / float(base_proto)) * 100.0, 2)
        if base_proto > 0 and full_proto > 0
        else 0.0
    )

    flagged_entries: list[dict[str, Any]] = []
    for arm, entries in results_by_arm.items():
        for e in entries:
            audit = e.get("integrity_audit") or {"clean": True, "flagged_reads": []}
            if not audit.get("clean", True):
                flagged_entries.append(
                    {"task_id": e["task_id"], "arm": arm, "flagged": audit.get("flagged_reads") or []}
                )

    return {
        "suite_name": "Godot 4.x Agent Harness 真实 LLM 端到端对比评测",
        "mode": mode,
        "model_label": model_label,
        "started_at_utc": started_at_utc,
        "aggregation_duration_ms": duration_ms,
        "task_count": len(task_ids),
        "task_ids": task_ids,
        "schema_token_savings_percent": schema_savings,
        "protocol_context_token_savings_percent": proto_savings,
        "arms": arms_summary,
        "per_task_results": results_by_arm,
        "integrity_audit": {
            "all_clean": len(flagged_entries) == 0,
            "flagged_count": len(flagged_entries),
            "flagged_entries": flagged_entries,
        },
        "godot_headless_verification": headless_verification,
    }


def render_llm_e2e_markdown(report: Mapping[str, Any]) -> str:
    """渲染简体中文 Markdown 实测报告（严格零裸半角波浪号）。"""
    arms = report.get("arms") or {}
    per_task = report.get("per_task_results") or {}
    audit = report.get("integrity_audit") or {}
    hl = report.get("godot_headless_verification") or {}

    lines: list[str] = [
        "# Godot 4.x Agent Harness 真实 LLM 端到端对比评测报告",
        "",
        f"- **执行模式**：`{report.get('mode', '')}`",
        f"- **实测模型**：`{report.get('model_label', '')}`",
        f"- **评测任务数**：`{report.get('task_count', 0)}` 道多步 2D / 3D 开放关卡构建任务（`{', '.join(report.get('task_ids') or [])}`）",
        f"- **生成时间 (UTC)**：`{report.get('started_at_utc', '')}`",
        f"- **盲测零泄题审计**：`all_clean={audit.get('all_clean', False)}`（违规读取源码数：`{audit.get('flagged_count', 0)}`）",
        "",
        "## 1. 双臂核心指标总览（Baseline vs Full Harness）",
        "",
        "| 指标 | Baseline（55 扁平工具 / 无视觉 QA / 无回读护栏） | Full Harness（4 元工具 + 五层回读护栏 + 视觉 QA） |",
        "| --- | ---: | ---: |",
    ]

    b = arms.get("baseline") or {}
    f = arms.get("full_harness") or {}

    def _row(label: str, bval: Any, fval: Any) -> None:
        bs = str(bval).replace("~", "～")
        fs = str(fval).replace("~", "～")
        lines.append(f"| {label} | {bs} | {fs} |")

    _row(
        "**总任务通过率**",
        f"**{b.get('passed_count', 0)} / {b.get('task_count', 0)}（{b.get('pass_rate', 0.0)}%）**",
        f"**{f.get('passed_count', 0)} / {f.get('task_count', 0)}（{f.get('pass_rate', 0.0)}%）**",
    )
    _row(
        "纯多步构建通过率（LLM-01 / LLM-02）",
        f"{b.get('pure_authoring_passed', 0)} / {b.get('pure_authoring_total', 0)}（{b.get('pure_authoring_pass_rate', 0.0)}%）",
        f"{f.get('pure_authoring_passed', 0)} / {f.get('pure_authoring_total', 0)}（{f.get('pure_authoring_pass_rate', 0.0)}%）",
    )
    _row(
        "排障 / 视觉 / 护栏多步通过率（LLM-03 到 LLM-06）",
        f"{b.get('hazard_visual_passed', 0)} / {b.get('hazard_visual_total', 0)}（{b.get('hazard_visual_pass_rate', 0.0)}%）",
        f"{f.get('hazard_visual_passed', 0)} / {f.get('hazard_visual_total', 0)}（{f.get('hazard_visual_pass_rate', 0.0)}%）",
    )
    _row("平均客观完整度得分（0.0–1.0）", b.get("avg_score", 0.0), f.get("avg_score", 0.0))
    _row("平均业务执行步数（`action_steps`）", b.get("avg_action_steps", 0.0), f.get("avg_action_steps", 0.0))
    _row("平均发现元工具调用（`discovery_calls`）", b.get("avg_discovery_calls", 0.0), f.get("avg_discovery_calls", 0.0))
    _row("平均总工具调用（`total_calls`）", b.get("avg_total_calls", 0.0), f.get("avg_total_calls", 0.0))
    _row("平均大模型推理轮次（`llm_turns`）", b.get("avg_llm_turns", 0.0), f.get("avg_llm_turns", 0.0))
    _row(
        "首轮暴露 Schema Tokens（工具数）",
        f"{b.get('initial_schema_tokens', 0)}（{b.get('exposed_tool_count', 0)} 工具）",
        f"{f.get('initial_schema_tokens', 0)}（{f.get('exposed_tool_count', 0)} 元工具，节省 **{report.get('schema_token_savings_percent', 0.0)}%**）",
    )
    proto_sav = float(report.get("protocol_context_token_savings_percent", 0.0))
    proto_delta_label = (
        f"相对节省 **{proto_sav}%**"
        if proto_sav >= 0.0
        else f"相对增加 **+{abs(proto_sav):.2f}%**（受 L4 全量回读快照与多轮发现/看图开销影响）"
    )
    _row(
        "协议载荷模拟累计 Context Tokens（剔除宿主底噪）",
        f"{b.get('protocol_simulated_context_tokens_total', 0):,}",
        f"{f.get('protocol_simulated_context_tokens_total', 0):,}（{proto_delta_label}）",
    )
    _row(
        "真实模型新输入 Tokens（`sum(input_tokens)`）",
        f"{b.get('llm_uncached_input_tokens', 0):,}",
        f"{f.get('llm_uncached_input_tokens', 0):,}",
    )
    _row(
        "真实模型缓存命中 Tokens（`sum(cache_read_tokens)`）",
        f"{b.get('llm_cache_read_tokens', 0):,}",
        f"{f.get('llm_cache_read_tokens', 0):,}",
    )
    _row(
        "真实模型输出 Tokens（`sum(output_tokens)`）",
        f"{b.get('llm_output_tokens', 0):,}",
        f"{f.get('llm_output_tokens', 0):,}",
    )
    _row(
        "真实模型总处理 Tokens（含缓存前缀）",
        f"{b.get('llm_gross_total_tokens', 0):,}",
        f"{f.get('llm_gross_total_tokens', 0):,}",
    )
    _row("护栏拦截与自愈事件数", b.get("guardrail_events_total", 0), f.get("guardrail_events_total", 0))
    _row("真实视口 PNG / 四视图视觉自检次数", b.get("visual_captures_total", 0), f.get("visual_captures_total", 0))
    _row("Playtest 期间脏存盘次数", b.get("playtest_dirty_saves_total", 0), f.get("playtest_dirty_saves_total", 0))

    lines.extend(
        [
            "",
            "> **Token 口径说明**：盲测子代理模式中「真实模型总处理 Tokens」包含 Antigravity 宿主基础系统提示词及多轮缓存前缀（`input_tokens` 为单轮未命中缓存新输入，`cache_read_tokens` 为单轮缓存命中），而「协议载荷模拟累计 Context Tokens」仅统计 Godot 工具 Schema 与工具往返 JSON，便于剔除宿主底噪观察 Tool Search 的真实上下文压缩收益。",
            "",
            "## 2. 分任务逐项实测对比（LLM-01 到 LLM-06）",
            "",
            "| 任务 ID | 维度 / 类别 | Baseline 结果（得分 / 步数 / 新输入+输出 Token） | Full Harness 结果（得分 / 步数 / 新输入+输出 Token） | 关键差异观察 |",
            "| --- | --- | --- | --- | --- |",
        ]
    )

    b_map = {e["task_id"]: e for e in (per_task.get("baseline") or [])}
    f_map = {e["task_id"]: e for e in (per_task.get("full_harness") or [])}
    for tid in report.get("task_ids") or []:
        be = b_map.get(tid)
        fe = f_map.get(tid)
        ref = fe or be or {}
        dim_cat = f"`{ref.get('dimension', '')}` / `{ref.get('category', '')}`"

        def _fmt_cell(entry: dict[str, Any] | None) -> str:
            if not entry:
                return "—"
            tag = "**PASS**" if entry["passed"] else "FAIL"
            return (
                f"{tag}（{entry['score']:.2f} / 业务 {entry['action_steps']} 步·总 {entry['total_calls']} 调 / "
                f"{entry.get('llm_effective_new_tokens', 0):,} tok）"
            )

        notes: list[str] = []
        if be and not be["passed"]:
            failed_names = [c["name"] for c in (be.get("verification") or {}).get("checks") or [] if not c["passed"]]
            if failed_names:
                notes.append(f"Baseline 未过: `{', '.join(failed_names)}`")
        if fe:
            if fe.get("guardrail_event_count", 0) > 0:
                codes = sorted({ev["code"] for ev in fe.get("guardrail_events") or []})
                notes.append(f"Harness 护栏触发: `{', '.join(codes)}`")
            if fe.get("visual_capture_count", 0) > 0:
                notes.append(f"视觉 QA 看图 {fe['visual_capture_count']} 次")
            if not fe["passed"]:
                failed_f = [c["name"] for c in (fe.get("verification") or {}).get("checks") or [] if not c["passed"]]
                if failed_f:
                    notes.append(f"Harness 未过: `{', '.join(failed_f)}`")
        note_str = ("；".join(notes) if notes else "两臂均通过客观验收").replace("~", "～")
        lines.append(f"| `{tid}` {ref.get('task_title', '')} | {dim_cat} | {_fmt_cell(be)} | {_fmt_cell(fe)} | {note_str} |")

    lines.extend(
        [
            "",
            "## 3. 本机真实 Godot 4.x 无头实机交叉校验",
            "",
        ]
    )
    if hl.get("attempted"):
        er = hl.get("engine_result") or {}
        lines.extend(
            [
                f"- **状态**：`ok={hl.get('ok', False)}`（零残留清理 `clean={hl.get('clean', False)}`，耗时 `{hl.get('duration_ms', 0)} ms`）",
                f"- **探测引擎版本**：`{er.get('godot_version') or hl.get('probe_version', '')}`",
                f"- **实机实例化结果**：3D 节点 `{er.get('instantiated_3d', 0)}` 个、2D 节点 `{er.get('instantiated_2d', 0)}` 个、`TileMapLayer` 实机瓦片格数 `{er.get('tilemap_cells_verified', 0)}`、磁盘资源写入 `{er.get('resources_written', 0)}`",
            ]
        )
    else:
        lines.append(f"- **状态**：未执行（原因：`{hl.get('error', '未启用 --verify-godot-headless')}`）")

    lines.extend(
        [
            "",
            "## 4. 一键复现命令（直连外部 API / 本地 Ollama / 盲测汇总）",
            "",
            "```powershell",
            '$env:PYTHONPATH="src"',
            "# 1. 直连本地 Ollama 或 OpenAI 兼容多模态接口",
            'python evals/run_llm_e2e_eval.py --provider openai_compat --base-url http://127.0.0.1:11434/v1 --model qwen2.5vl:7b --verify-godot-headless',
            "",
            "# 2. 直连 Google Gemini 多模态接口",
            'python evals/run_llm_e2e_eval.py --provider gemini --model gemini-2.5-flash --api-key $env:GEMINI_API_KEY --verify-godot-headless',
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def save_llm_e2e_reports(
    report: Mapping[str, Any],
    output_dir: str | Path,
) -> tuple[Path, Path]:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    json_path = out / "llm_e2e_report.json"
    md_path = out / "llm_e2e_report.md"
    json_path.write_text(json.dumps(portable_report(report), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(render_llm_e2e_markdown(report), encoding="utf-8")
    return json_path, md_path
