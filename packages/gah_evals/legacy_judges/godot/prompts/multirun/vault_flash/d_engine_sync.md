你正在执行赛博金库四路输入模态跨模型盲测 **Flash-(d) 引擎锁定白模同步精修组**。
- 专属工程目录（相对于 `packages/gah_godot`，命令在该目录下运行）：`.harness\modality_multirun\vault_flash\cond_d_engine_sync`
- 空间输入：预建 19 节点人类锁定白模 `scenes/cyber_vault.tscn`。
【必做步骤】
1. 运行 `python Scripts/harness_preflight.py sync-handoff --scene .harness\modality_multirun\vault_flash\cond_d_engine_sync\scenes\cyber_vault.tscn --theme cyber_obsidian --out .harness\modality_multirun\vault_flash\cond_d_engine_sync\inputs\handoff.json`。
2. 运行 `python Scripts/harness_preflight.py lookdev-export --theme cyber_obsidian --arena-size 18.0,5.0,14.0 --out .harness\modality_multirun\vault_flash\cond_d_engine_sync\inputs\lookdev.json`。
3. 在 100% 保持全部 19 个锁定/受保护节点原名、原位、原尺寸与 `metadata/harness_lock` 不变的前提下，仅原地精修材质 Shader、布光、赛博道具、铭牌、漫游脚本与 0 裁切 2D HUD。
4. 依次运行 `refine-audit`（要求 `locked_mutation_rate_pct == 0.0` 且 `5/5`）与 `audit-project`（要求 `overall_pass == true`），分别输出至 `inputs/refine_audit.json` 与 `inputs/audit_project.json`。
5. 严禁访问其他目录，完成后简洁汇报。