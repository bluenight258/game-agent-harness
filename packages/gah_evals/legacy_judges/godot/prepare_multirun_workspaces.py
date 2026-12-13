#!/usr/bin/env python3
"""初始化双场景（赛博金库 + 中式庭院）多次重复（r2/r3）与跨模型（flash）盲测隔离工程目录。

严格原则：
- 不触碰原有 .harness/modality_ablation 或 .harness/courtyard_ablation 中的任何 Run 1 产物；
- 不触碰 evals/results/ 中任何已锁定基线 JSON。
"""

from __future__ import annotations

from pathlib import Path
import shutil

REPO_ROOT = Path(__file__).resolve().parents[3] / "gah_godot"
VAULT_R1 = REPO_ROOT / ".harness" / "modality_ablation"
COURT_R1 = REPO_ROOT / ".harness" / "courtyard_ablation"
MR_ROOT = REPO_ROOT / ".harness" / "modality_multirun"

VAULT_PROJECT_GODOT = """; Engine configuration file.
config_version=5

[application]
config/name="CYBER VAULT SECTOR 04"
run/main_scene="res://scenes/cyber_vault.tscn"
config/features=PackedStringArray("4.6", "Forward Plus")

[display]
window/size/viewport_width=1280
window/size/viewport_height=720
"""

COURT_PROJECT_GODOT = """; Engine configuration file.
config_version=5

[application]
config/name="TingYuXuan Courtyard Ablation"
run/main_scene="res://scenes/chinese_courtyard.tscn"
config/features=PackedStringArray("4.6", "Forward Plus")

[display]
window/size/viewport_width=1280
window/size/viewport_height=720

[rendering]
anti_aliasing/quality/msaa_3d=2
lights_and_shadows/directional_shadow/soft_shadow_filter_quality=3
"""


def setup_vault_batch(batch_name: str) -> None:
    bdir = MR_ROOT / f"vault_{batch_name}"
    if bdir.exists():
        shutil.rmtree(bdir)
    for arm in ("cond_a_text", "cond_b_sketch_png", "cond_c_primitives", "cond_d_engine_sync"):
        p = bdir / arm
        (p / "scenes").mkdir(parents=True, exist_ok=True)
        (p / "scripts").mkdir(parents=True, exist_ok=True)
        (p / "inputs").mkdir(parents=True, exist_ok=True)
        (p / "project.godot").write_text(VAULT_PROJECT_GODOT, encoding="utf-8")

    # B 组：规范草图 PNG
    shutil.copy2(VAULT_R1 / "cond_b_sketch_png" / "inputs" / "vault_sketch.png", bdir / "cond_b_sketch_png" / "inputs" / "vault_sketch.png")
    # C 组：结构图元 JSON
    shutil.copy2(VAULT_R1 / "cond_c_primitives" / "inputs" / "vault_primitives.json", bdir / "cond_c_primitives" / "inputs" / "vault_primitives.json")
    # D 组：未精修人类锁定白模 .tscn
    shutil.copy2(VAULT_R1 / "_ref_human_graybox" / "scenes" / "cyber_vault.tscn", bdir / "cond_d_engine_sync" / "scenes" / "cyber_vault.tscn")


def setup_courtyard_batch(batch_name: str) -> None:
    bdir = MR_ROOT / f"courtyard_{batch_name}"
    if bdir.exists():
        shutil.rmtree(bdir)
    for arm in ("cond_a_text", "cond_b_sketch_png", "cond_c_primitives", "cond_d_engine_sync"):
        p = bdir / arm
        (p / "scenes").mkdir(parents=True, exist_ok=True)
        (p / "scripts").mkdir(parents=True, exist_ok=True)
        (p / "inputs").mkdir(parents=True, exist_ok=True)
        (p / "project.godot").write_text(COURT_PROJECT_GODOT, encoding="utf-8")

    shutil.copy2(COURT_R1 / "cond_b_sketch_png" / "inputs" / "courtyard_sketch.png", bdir / "cond_b_sketch_png" / "inputs" / "courtyard_sketch.png")
    shutil.copy2(COURT_R1 / "cond_c_primitives" / "inputs" / "courtyard_primitives.json", bdir / "cond_c_primitives" / "inputs" / "courtyard_primitives.json")
    shutil.copy2(COURT_R1 / "_ref_human_graybox" / "scenes" / "chinese_courtyard.tscn", bdir / "cond_d_engine_sync" / "scenes" / "chinese_courtyard.tscn")


def main() -> int:
    for bn in ("r2", "r3", "flash"):
        setup_vault_batch(bn)
        setup_courtyard_batch(bn)
    print("Prepared 6 isolated batches (24 project workspaces) under:", MR_ROOT)
    for p in sorted(MR_ROOT.iterdir()):
        print(" -", p.name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
