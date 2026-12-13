"""Opt-in Workbench HTTP acceptance test for a disposable, unsaved UE editor world.

Use an isolated project with Remote Control enabled. No level or asset is saved.
The optional model test only contacts a local Ollama server.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT.parent / "gah_core" / "src")]

from ue_harness.workbench import WorkbenchRuntime, WorkbenchServer  # noqa: E402
from ue_harness.workbench.level_sync import actor_visual_record  # noqa: E402
from ue_harness.workbench.server import _incremental_probe  # noqa: E402


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def gallery():
    """Use the same gallery as the editor, including its multi-height exhibition stand."""
    module = ROOT / "src/ue_harness/workbench/static/studio/templates.mjs"
    script = "import {editorSamples} from './templates.mjs'; console.log(JSON.stringify(editorSamples([])[0]))"
    sketch = json.loads(subprocess.check_output(
        ["node", "--input-type=module", "-e", script], cwd=module.parent, timeout=15,
        stdin=subprocess.DEVNULL, stderr=subprocess.PIPE,
    ))
    check(sketch["id"] == "gallery", "Gallery sample unavailable")
    sketch["origin_cm"] = [0, 3100, 0]
    base = next(p for p in sketch["primitives"] if p["id"] == "atrium_17")
    base["width_cm"] = 295
    return sketch


def visual(actors):
    # Actor paths change on a rebuild. Compare the complete multiset, including roles and UID tags.
    return sorted(json.dumps(actor_visual_record(actor), sort_keys=True) for actor in actors)


def run(args, runtime, session, url, report):
    prefix = "StudioQA" + uuid4().hex[:12]
    report.update(prefix=prefix, requests=[])

    def post(route, **body):
        response = session.post(url + route, json=body, timeout=1000 if route == "studio/sculpt" else 60)
        result = response.json()
        report["requests"].append(dict(route=route, status=response.status_code, ok=result.get("ok"),
                                       seconds=round(response.elapsed.total_seconds(), 2)))
        if not result.get("ok"):
            report["error"] = result.get("error") or result.get("readback") or result.get("code")
        check(response.ok and result.get("ok") is True,
              f"{route}: {result.get('error') or result.get('readback') or result.get('code')}")
        return result

    live = post("backend", mode="ue5_live")
    check(live["backend_mode"] == "ue5_live" and live["health"]["healthy"] and not live["forced"],
          "Live backend required")
    host = runtime.tool_host
    check(host.list_toolsets()["ok"] and host.describe_toolsets(["level_actors", "visual_capture"])["ok"],
          "Missing editor tools")
    prelude = f"""
import unreal
editor = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)
world = editor.get_editor_world()
if editor.get_game_world() is not None or not world.get_path_name().startswith('/Temp/'):
    raise RuntimeError('Only unsaved test levels outside PIE are allowed')
sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
actors = list(sub.get_all_level_actors())
targets = [a for a in actors if {{'UEH_Studio', 'UEH_Studio_{prefix}'}} <= set(map(str, a.tags))]
"""

    def inspect():
        probe = runtime.execute_internal_viewport_python(prelude + """
RESULT.update(project=unreal.Paths.convert_relative_path_to_full(unreal.Paths.get_project_file_path()),
              world=world.get_path_name(), engine=unreal.SystemLibrary.get_engine_version(),
              paths=sorted(a.get_path_name() for a in actors), managed=len(targets))
""", prefer_rc_direct=True)
        check(probe["success"], probe.get("error"))
        info = probe["data"]["result"]
        check(Path(info["project"]).resolve() == args.project.resolve(), "Wrong UE project")
        return info

    baseline = inspect()
    check(baseline["managed"] == 0, "Prefix collision")
    report.update(engine=baseline["engine"], world=baseline["world"], baseline=len(baseline["paths"]))
    design = dict(recipe_id="sketch_blockout", sketch=gallery(),
                  params=dict(prefix=prefix, clean_previous=True, floor_scope="all", semantic_blockout_colors=True))

    def mutate(code):
        guard = f"if world.get_path_name() != {baseline['world']!r}: raise RuntimeError('World changed')\n"
        result = runtime.call_meta_tool("call_tool", {
            "name": "execute_python", "arguments": {"code": prelude + guard + code},
        }, source="workbench_studio")
        check(result["success"], result.get("error"))

    def sample(name):
        snap = _incremental_probe(runtime, prefix)
        check(snap["world"] == baseline["world"] and not snap["truncated"], "Incomplete live snapshot")
        (args.results_dir / f"{name}.json").write_text(json.dumps(snap, indent=2, ensure_ascii=False), "utf-8")
        return snap["actors"]

    def execute(name):
        check(inspect()["world"] == baseline["world"], "Editor world changed")
        response = post("studio/execute", **design)
        verified = response["readback"]
        actors = sample(name)
        check(verified["verified"] and verified["actor_count"] == len(actors) > 0, "Unverified write")
        plan = post("studio/incremental/plan", **design)
        check(set(plan["summary"]) == {"noop"} and not plan["fallbacks"], "Unexpected incremental edits")
        report[name] = dict(**verified, plan=plan["summary"])
        return actors

    def sync(name, expected_ids):
        response = post("studio/sync-from-ue", prefix=prefix, current_sketch=design["sketch"], max_actors=500)
        diff = response["diff"]
        report[name] = diff["counts"]
        check(response["backend_mode"] == "ue5_live" and not response["truncated"]
              and not diff["added"] and not diff["removed"]
              and [item["id"] for item in diff["modified"]] == expected_ids, f"{name}: {diff['counts']}")
        return response["synced_sketch"]

    def capture(name, bounds=None):
        body = {"bounds_cm": bounds} if bounds else design
        meta = post("studio/capture-viewport", **body)["sketch"]
        check(meta["backend_mode"] == "ue5_live" and meta["luma_std"] > 1, "Missing editor image")
        png = session.get(url + "studio/sketches/" + meta["filename"], timeout=15)
        png.raise_for_status()
        check(png.content.startswith(b"\x89PNG\r\n\x1a\n"), "Invalid viewport PNG")
        (args.results_dir / f"{name}.png").write_bytes(png.content)
        report[name] = meta["capture_method"]

    try:
        original = execute("generated")
        base, = [a for a in original if "UEH_Pid_atrium_17" in a["tags"]]
        check(abs(base["scale"][1] * 100 - 295) < .02, "Stand width edit missing")
        design["sketch"] = post("studio/sync-apply", merge_mode="replace", current_sketch=design["sketch"],
                                synced_sketch=sync("initial_diff", []))["merged_sketch"]
        rebuilt = execute("rebuilt")
        check(visual(original) == visual(rebuilt), "Actor drift after replacing the canvas and rebuilding")
        report["same_visual_records"] = True
        capture("gallery")
        mutate("""
bench, = [a for a in targets if 'UEH_Pid_atrium_23' in list(map(str, a.tags))]
with unreal.ScopedEditorTransaction('Studio QA move bench'):
    bench.modify()
    bench.set_actor_location(bench.get_actor_location() + unreal.Vector(0, 30, 0), False, True)
""")
        moved = sample("moved")
        merged = post("studio/sync-apply", merge_mode="merge", current_sketch=design["sketch"],
                      synced_sketch=sync("editor_diff", ["atrium_23"]), selected_ids=["atrium_23"])
        design["sketch"] = merged["merged_sketch"]
        bench = next(p for p in design["sketch"]["primitives"] if p["id"] == "atrium_23")
        check(bench["x"] == -625, "Editor translation did not reach the canvas")
        accepted = execute("merged")
        check(visual(moved) == visual(accepted), "Manual UE edit changed on regeneration")
        if not args.model:
            return
        runtime.update_settings(dict(provider="openai_compat", model=args.model, api_key="", temperature=0.05,
                                     base_url=f"http://127.0.0.1:{args.ollama_port}/v1"))
        uid = next(t.removeprefix("UEH_EntityUid_") for t in base["tags"] if t.startswith("UEH_EntityUid_"))
        prompt = ("做一个三层天文展台，深蓝色方形底座 #173344 宽深约190厘米，高25厘米。"
                  "上面是青玉色圆柱 #0A9D95，高60厘米。顶端是直径70厘米的金色球体 #FFB42D。"
                  "只要这三个部件，不要发光。")
        patch = post("studio/sculpt", **design, generator="model", entity_uid=uid, proposal_mode=True,
                     prompt=prompt)["studio_patch"]
        op, = patch["ops"]
        check(patch["generation"]["generator"] == "model" and patch["target_entity_uid"] == uid
              and op["op"] == "update_primitive" and set(op["fields"]) == {"kit_blueprint"}, "Invalid proposal")
        check(visual(sample("preview")) == visual(accepted), "Proposal wrote to UE before confirmation")
        host_prim = next(p for p in design["sketch"]["primitives"] if p["id"] == op["id"])
        check(host_prim["entity_uid"] == uid, "Wrong Kit host")
        host_prim.update(op["fields"])
        parts = host_prim["kit_blueprint"]["parts"]
        check([p["shape"] for p in parts] == ["box", "cylinder", "sphere"],
              "The generated parts do not match the requested stand")
        check(parts[1]["size"][0] == parts[1]["size"][1] and parts[1]["size"][2] == 60
              and parts[2]["size"] == [70, 70, 70], "Unexpected cylinder or sphere dimensions")
        plan = post("studio/incremental/plan", **design, target_uid=uid)
        check(not plan["fallbacks"] and not plan["conflicts"] and
              [(a["entity_uid"], a["action"]) for a in plan["actions"] if a["action"] != "noop"]
              == [(uid, "update")], "Unexpected write scope")
        applied = post("studio/incremental/apply", target_uid=uid, plan_id=plan["plan_id"],
                       base_revision=plan["base_revision"])
        check(applied["applied"] == [uid], "Unexpected applied entities")
        sculpted = sample("sculpted")

        def neighbors(items):
            return {a["path"]: actor_visual_record(a) for a in items if "UEH_EntityUid_" + uid not in a["tags"]}

        check(neighbors(accepted) == neighbors(sculpted) and visual(accepted) != visual(sculpted),
              "Sculpt missed its target or changed a neighbor")
        report["sculpt"] = dict(**patch["generation"], uid=uid, unchanged_neighbors=len(neighbors(accepted)),
                                prompt=prompt, parts=parts, members=patch["member_ids"])
        capture("stand", {"min": [-340, 2385, 0], "max": [-40, 2685, 165]})
        design["sketch"] = sync("sculpt_diff", [])
        check(visual(sculpted) == visual(execute("sculpt_rebuilt")), "Kit changed on regeneration")
    finally:
        check(inspect()["world"] == baseline["world"], "World changed, skipping cleanup")
        mutate("""
with unreal.ScopedEditorTransaction('Studio QA cleanup'):
    for a in targets:
        a.modify()
        sub.destroy_actor(a)
""")
        end = inspect()
        report.update(final=len(end["paths"]), restored=end["paths"] == baseline["paths"])
        check(report["restored"], "Actor paths after cleanup differ from baseline")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path, help="Exact disposable .uproject open in UE")
    parser.add_argument("--results-dir", required=True, type=Path, help="New directory for live evidence")
    parser.add_argument("--model", help="Optional locally installed Ollama model")
    parser.add_argument("--ollama-port", type=int, default=11434)
    args = parser.parse_args()
    args.results_dir.mkdir(parents=True, exist_ok=False)
    report = {"ok": False}
    try:
        with TemporaryDirectory() as workspace, WorkbenchRuntime(workspace) as runtime, \
                WorkbenchServer(port=0, runtime=runtime) as server, requests.Session() as session:
            session.trust_env = False
            run(args, runtime, session, f"http://127.0.0.1:{server.port}/api/workbench/", report)
        report["ok"] = True
    finally:
        text = json.dumps(report, ensure_ascii=False, indent=2)
        (args.results_dir / "report.json").write_text(text, "utf-8")
        print(text)


if __name__ == "__main__":
    main()
