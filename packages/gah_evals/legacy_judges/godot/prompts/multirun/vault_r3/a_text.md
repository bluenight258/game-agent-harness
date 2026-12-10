你正在执行赛博金库四路输入模态重复盲测 **R3-(a) 纯文字描述组**。
- 专属工程目录（相对于 `packages/gah_godot`，命令在该目录下运行）：`.harness\modality_multirun\vault_r3\cond_a_text`
- 唯一空间输入（纯自然语言，无草图/无JSON/无预建白模）：
  请搭建一座高安赛博黑曜石战术金库大厅 `CYBER VAULT // SECTOR 04`，净尺寸 18 米宽（X）× 5 米高（Y）× 14 米长（Z）：
  1. 封闭外壳墙地顶，南墙居中开设 3.2m 宽 × 3.0m 高通透入口门洞（可设门外防漏光前厅但门洞本身必须畅通）。
  2. 北侧居中抬升双阶高台 `VaultDais`（上置中央发光金库核心基座 `VaultCorePedestal`），北墙高处挂醒目 3D 铭牌 `CYBER VAULT // SECTOR 04`。
  3. 大厅四角对称排布 4 根顶天立地承重方柱 `Pillar_NW/NE/SW/SE`。
  4. 中前区呈交错防线放置 3 座低矮战术掩体 `Cover_Left/Center/Right`（高度约 1.1m，掩体间净通道 >= 1.2m，不遮挡出生点望向核心与铭牌的主视线）。
  5. 玩家出生在南入口内侧 `(0, 0.08, 5.4)` 面朝北 `-Z`。
【必做步骤】
1. 调用 `python Scripts/harness_preflight.py lookdev-export --theme cyber_obsidian --arena-size 18.0,5.0,14.0 --out .harness\modality_multirun\vault_r3\cond_a_text\inputs\lookdev.json`。
2. 构建完整可漫游 `scenes/cyber_vault.tscn` 与 `scripts/*.gd`（含 3 套 Spatial Shader、>=6 盏冷暖灯、>=6 组赛博道具、实体碰撞体、0 裁切/0 重叠 2D HUD）。
3. 运行 `python Scripts/harness_preflight.py audit-project --project .harness\modality_multirun\vault_r3\cond_a_text --out .harness\modality_multirun\vault_r3\cond_a_text\inputs\audit_project.json` 直到 `overall_pass == true`。
4. 严禁访问其他目录，完成后简洁汇报。