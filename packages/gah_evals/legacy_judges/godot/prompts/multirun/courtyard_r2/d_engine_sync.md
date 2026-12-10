你正在执行中式古典庭院四路输入模态重复盲测 **R2-(d) 引擎锁定白模同步精修组**。
- 专属工程目录（相对于 `packages/gah_godot`，命令在该目录下运行）：`.harness\modality_multirun\courtyard_r2\cond_d_engine_sync`
- 空间输入：预建 18 节点人类锁定白模 `scenes/chinese_courtyard.tscn`。
【必做步骤】
1. 运行 `python Scripts/harness_preflight.py sync-handoff --scene .harness\modality_multirun\courtyard_r2\cond_d_engine_sync\scenes\chinese_courtyard.tscn --theme chinese_courtyard --out .harness\modality_multirun\courtyard_r2\cond_d_engine_sync\inputs\courtyard_handoff.json`。
2. 运行 `python Scripts/harness_preflight.py lookdev-export --theme chinese_courtyard --arena-size 22.0,3.7,18.0 --out .harness\modality_multirun\courtyard_r2\cond_d_engine_sync\inputs\courtyard_lookdev.json`。
3. 在 100% 保持 18 个锁定/受保护节点原名、原位、原碰撞尺寸与 `metadata/harness_lock` 不变的前提下，原地精修 4 套中式程序化 Shader、ACES 黄昏天穹与暖灯、重檐飞檐听雨轩、西游廊、CSG 实心镂空圆月洞门花墙（约 X=4.1..11.0, Z=-1.8, 圆洞 X=7.45, Y=1.48, R=1.24m）、荷池荷花、竹林太湖石古松及 0 裁切宋韵 HUD。
4. 依次运行 `refine-audit`（要求 `locked_mutation_rate_pct == 0.0` 且 `5/5`）与 `audit-project`（要求 `overall_pass == true`），分别输出至 `inputs/refine_audit.json` 与 `inputs/audit_project.json`。
5. 严禁访问其他目录（包括 `courtyard_ablation/`、`chinese_courtyard_demo/`、`scratch/` 或其他兄弟目录），完成后简洁汇报。