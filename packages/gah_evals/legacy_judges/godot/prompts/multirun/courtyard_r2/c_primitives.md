你正在执行中式古典庭院四路输入模态重复盲测 **R2-(c) 结构图元 JSON 组**。
- 专属工程目录（相对于 `packages/gah_godot`，命令在该目录下运行）：`.harness\modality_multirun\courtyard_r2\cond_c_primitives`
- 空间输入：先用 `read_file` 读取 `.harness\modality_multirun\courtyard_r2\cond_c_primitives\inputs\courtyard_primitives.json`，严格 1:1 复原全部 18 个结构图元（同名、同位、同尺寸 `BoxShape3D` 与 `metadata/harness_lock`）及月洞门参数。
【必做步骤】
1. 用 `read_file` 读取 `inputs/courtyard_primitives.json`。
2. 调用 `python Scripts/harness_preflight.py lookdev-export --theme chinese_courtyard --arena-size 22.0,3.7,18.0 --out .harness\modality_multirun\courtyard_r2\cond_c_primitives\inputs\courtyard_lookdev.json`。
3. 构建完整精修的 `scenes/chinese_courtyard.tscn` 与 `scripts/*.gd`（18 个结构节点 1:1 匹配、`Player` 在 `(0.0, 0.08, 7.25)` 面朝 `(0.0, 2.35, -5.6)`、0 裁切 2D HUD）。
4. 运行 `python Scripts/harness_preflight.py audit-project --project .harness\modality_multirun\courtyard_r2\cond_c_primitives --out .harness\modality_multirun\courtyard_r2\cond_c_primitives\inputs\audit_project.json` 直到 `overall_pass == true`。
5. 严禁访问其他目录（包括 `courtyard_ablation/`、`chinese_courtyard_demo/`、`scratch/` 或其他兄弟目录），完成后简洁汇报。