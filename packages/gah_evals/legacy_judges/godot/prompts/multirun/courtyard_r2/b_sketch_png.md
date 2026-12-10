你正在执行中式古典庭院四路输入模态重复盲测 **R2-(b) 规范草图 PNG 识图组**。
- 专属工程目录（相对于 `packages/gah_godot`，命令在该目录下运行）：`.harness\modality_multirun\courtyard_r2\cond_b_sketch_png`
- 空间输入：先用 `read_file` 读取 `.harness\modality_multirun\courtyard_r2\cond_b_sketch_png\inputs\courtyard_sketch.png`，忠实按草图比例、建筑位置、九曲桥折线、主亭四柱、西游廊与东月洞门+方花窗构建黄昏暮色中式古典庭院「听雨轩 · 栖云小院」。
【必做步骤】
1. 用 `read_file` 查看 `inputs/courtyard_sketch.png`。
2. 调用 `python Scripts/harness_preflight.py lookdev-export --theme chinese_courtyard --arena-size 22.0,3.7,18.0 --out .harness\modality_multirun\courtyard_r2\cond_b_sketch_png\inputs\courtyard_lookdev.json`。
3. 构建完整可漫游 `scenes/chinese_courtyard.tscn` 与 `scripts/*.gd`（`Player` 在 `(0.0, 0.08, 7.25)`、`Camera3D` `(0, 1.65, 0)`、`fov = 62.0`、`current = true`、面朝 `(0.0, 2.35, -5.6)`，核心结构清晰命名 + 实体碰撞体 + 0 裁切 2D HUD）。
4. 运行 `python Scripts/harness_preflight.py audit-project --project .harness\modality_multirun\courtyard_r2\cond_b_sketch_png --out .harness\modality_multirun\courtyard_r2\cond_b_sketch_png\inputs\audit_project.json` 直到 `overall_pass == true`。
5. 严禁访问其他目录（包括 `courtyard_ablation/`、`chinese_courtyard_demo/`、`scratch/` 或其他兄弟目录），完成后简洁汇报。