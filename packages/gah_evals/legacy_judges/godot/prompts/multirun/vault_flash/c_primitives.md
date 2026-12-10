你正在执行赛博金库四路输入模态跨模型盲测 **Flash-(c) 结构图元 JSON 组**。
- 专属工程目录（相对于 `packages/gah_godot`，命令在该目录下运行）：`.harness\modality_multirun\vault_flash\cond_c_primitives`
- 空间输入：先用 `read_file` 读取 `.harness\modality_multirun\vault_flash\cond_c_primitives\inputs\vault_primitives.json`，严格 1:1 复原其中全部 19 个结构图元（保留同名、同位、同尺寸 `BoxShape3D` 与 `metadata/harness_lock`）。
【必做步骤】
1. 用 `read_file` 读取 `inputs/vault_primitives.json`。
2. 调用 `python Scripts/harness_preflight.py lookdev-export --theme cyber_obsidian --arena-size 18.0,5.0,14.0 --out .harness\modality_multirun\vault_flash\cond_c_primitives\inputs\lookdev.json`。
3. 构建完整精修的 `scenes/cyber_vault.tscn` 与 `scripts/*.gd`（19 个结构图元 1:1 匹配、3 套 Spatial Shader、>=6 盏冷暖灯、>=6 组赛博道具、`Player` 在 `(0, 0.08, 5.4)`、0 裁切/0 重叠 2D HUD）。
4. 运行 `python Scripts/harness_preflight.py audit-project --project .harness\modality_multirun\vault_flash\cond_c_primitives --out .harness\modality_multirun\vault_flash\cond_c_primitives\inputs\audit_project.json` 直到 `overall_pass == true`。
5. 严禁访问其他目录，完成后简洁汇报。