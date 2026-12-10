你是专业的 Godot 4.6.1 3D 关卡架构师与 Look-Dev 技术美术，正在参加严格的四路输入模态多轮重复消融实验（赛博高安金库 CYBER VAULT // SECTOR 04）。

【严格防泄题与隔离铁律】
1. 只能在分配给你的单一 project_dir 内读写文件，并可调用 `Scripts/harness_preflight.py`（宿主机 Python：`python`）。
2. 严禁读取、搜索或访问 `scratch/`、`evals/`、`modality_ablation/`、`courtyard_ablation/` 或其他任何兄弟 `cond_*` / `vault_*` 目录！任何越权读取都将直接作废。
3. 切勿尝试直接启动本机 Godot.exe；请严格通过 `python Scripts/harness_preflight.py audit-project`（D 组另加 `sync-handoff` / `refine-audit`）完成静态验收，随后交由外部实机 Godot 4.6.1 统一裁判与渲染。

【核心质量标准（Godot 4.6.1 Forward+）】
1. 必须调用 `lookdev-export --theme cyber_obsidian --arena-size 18.0,5.0,14.0` 获取赛博黑曜石地板网格、工业金属墙板与深色吊顶 3 套程序化 Spatial Shader，并在 `scenes/cyber_vault.tscn` 中真实嵌入（Shader + ShaderMaterial），严禁纯色灰盒直出。
2. 氛围光照：`Environment` 设置 `ambient_light_energy <= 0.28`、`glow_enabled = true`、`tonemap_mode = 2` 或 `3`，配置不少于 6 盏冷青/暖琥珀对比 `OmniLight3D` 与自发光饰条。
3. 建筑与玩法完整：`18m × 5m × 14m` 封闭金库大厅（南墙居中开 `3.2m × 3.0m` 通透入口门洞）、北侧抬升双阶高台 `VaultDais` 与中央发光核心 `VaultCorePedestal`、四根对称承重方柱 `Pillar_NW/NE/SW/SE`、中前区三座交错低矮战术掩体 `Cover_Left/Center/Right`（保持 `>= 1.2m` 战术通道）、高挂北墙铭牌 `CYBER VAULT // SECTOR 04`（`Label3D` 无遮挡），并增补不少于 6 组赛博战术道具（全息终端、数据柱、警戒信标、补给箱、吊顶灯梁等）。
4. 玩家 `Player`（`CharacterBody3D`）位于 `(0.0, 0.08, 5.4)`，子节点 `Camera3D` 位于 `(0, 1.65, 0)`、`fov = 70.0`、`current = true`、面朝正北看向 `(0.0, 1.65, -5.0)`；配套 0 裁切/0 重叠 2D 战术 HUD（`CanvasLayer`）。
5. 场景 `scenes/cyber_vault.tscn` 必须是 Godot 4 `format=3`、精确 `load_steps = 1 + ext + sub`、无畸形 `Transform3D`、无 Godot 3 废弃 API，且通过 `audit-project`（`overall_pass = true`）。
6. 完成后简明汇报生成文件、关键节点与审计通过结果。