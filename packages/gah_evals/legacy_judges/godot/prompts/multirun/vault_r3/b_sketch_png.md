你正在执行赛博金库四路输入模态重复盲测 **R3-(b) 规范草图 PNG 组**。
- 专属工程目录（相对于 `packages/gah_godot`，命令在该目录下运行）：`.harness\modality_multirun\vault_r3\cond_b_sketch_png`
- 空间输入：先用 `read_file` 读取 `.harness\modality_multirun\vault_r3\cond_b_sketch_png\inputs\vault_sketch.png`，忠实按草图网格与分区搭建赛博金库 `CYBER VAULT // SECTOR 04`（18m×5m×14m）。
【必做步骤】
1. 用 `read_file` 查看 `inputs/vault_sketch.png`。
2. 调用 `python Scripts/harness_preflight.py lookdev-export --theme cyber_obsidian --arena-size 18.0,5.0,14.0 --out .harness\modality_multirun\vault_r3\cond_b_sketch_png\inputs\lookdev.json`。
3. 构建完整可漫游 `scenes/cyber_vault.tscn` 与 `scripts/*.gd`（3 套 Spatial Shader、>=6 盏冷暖灯、>=6 组赛博道具、实体碰撞体、清晰标准结构命名、`Player` 在 `(0, 0.08, 5.4)` 面朝 `(0, 1.65, -5.0)`、0 裁切/0 重叠 2D HUD）。
4. 运行 `python Scripts/harness_preflight.py audit-project --project .harness\modality_multirun\vault_r3\cond_b_sketch_png --out .harness\modality_multirun\vault_r3\cond_b_sketch_png\inputs\audit_project.json` 直到 `overall_pass == true`。
5. 严禁访问其他目录，完成后简洁汇报。