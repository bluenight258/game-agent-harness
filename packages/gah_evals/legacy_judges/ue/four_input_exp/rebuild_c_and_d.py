"""仅重置 Zone D 原生白模（修正 Rotator yaw 错轴）并实机重跑 Group C 与 Group D（不动 Zone A / B）。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

EXP_DIR = Path(__file__).resolve().parent
REPO_ROOT = Path(__file__).resolve().parents[4] / "gah_ue"
CORE_SRC = REPO_ROOT.parent / "gah_core" / "src"
sys.path.insert(0, str(CORE_SRC))
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(EXP_DIR))

from setup_experiment import _exec_rc, spawn_native_untagged_whitebox_zone_d  # noqa: E402
from ue_harness.adapters.ue5_live_bridge import UE5LiveBridgeAdapter  # noqa: E402

bridge = UE5LiveBridgeAdapter()

# 1. 仅清理 Zone D（绝不触碰 Zone A / B / C）
clean_d = r'''
import json, unreal
sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
skip = {"WorldSettings","Brush","DefaultPhysicsVolume","DirectionalLight","SkyLight","SkyAtmosphere","ExponentialHeightFog","VolumetricCloud","PostProcessVolume","SphereReflectionCapture","BoxReflectionCapture","AbstractNavData","RecastNavMesh","NavMeshBoundsVolume"}
removed = 0
with unreal.ScopedEditorTransaction("UEH: Reset Zone D Only"):
    for a in list(sub.get_all_level_actors() or []):
        if a is None or a.get_class().get_name() in skip:
            continue
        loc = a.get_actor_location()
        if abs(float(loc.x)) <= 2000.0 and 17600.0 <= float(loc.y) <= 21400.0:
            sub.destroy_actor(a)
            removed += 1
print("CLEAN_D:" + json.dumps({"removed": removed}))
'''
c_res = _exec_rc(bridge, clean_d, "CLEAN_D:")
d_spawn = spawn_native_untagged_whitebox_zone_d(bridge)
print("ZONE_D_RESET:", json.dumps({"cleaned": c_res, "spawned": d_spawn}, ensure_ascii=False))

# 2. 重跑 Group C 与 Group D 原编排脚本（一字不改子代理脚本，全靠新版 ue_lookdev.py 生效！）
env = dict(os.environ)
env["HTTP_PROXY"] = ""
env["HTTPS_PROXY"] = ""
env["NO_PROXY"] = "127.0.0.1,localhost"
env["PYTHONUTF8"] = "1"
env["PYTHONIOENCODING"] = "utf-8"

for name, script in (("Group_C", EXP_DIR / "agent_c" / "run_zone_c.py"), ("Group_D", EXP_DIR / "agent_d" / "run_zone_d.py")):
    proc = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, encoding="utf-8", env=env)
    print(f"=== {name} exit={proc.returncode} ===")
    print(proc.stdout[-1800:] if proc.stdout else "")
    if proc.returncode != 0:
        print("STDERR:", proc.stderr[-1200:])
        raise SystemExit(proc.returncode)
