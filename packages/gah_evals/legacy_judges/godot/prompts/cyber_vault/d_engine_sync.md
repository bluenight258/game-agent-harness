你被分配到 4 路输入模态消融实验的 **【Condition (d)：引擎原生锁定白模同步 + 约束精修组（Engine Blockout Sync + Lock-Constrained Refinement）】**。
专属工程目录（相对于 `packages/gah_godot`，命令在该目录下运行）：`.harness\modality_ablation\cond_d_engine_sync\`
Python 解释器：`python`
可用 Harness CLI：`Scripts/harness_preflight.py`（使用 `sync-handoff`、`lookdev-export`、`audit-project`、`refine-audit`；严禁读取其他 `cond_*` / `_ref_human_graybox` / `ab_shooter` / `ue5_agent_harness`）。

---

## 本组核心工作流：人类已在 Godot 引擎中搭好锁定灰盒白模 → 同步约束 → 原位精修并验证零篡改
人类关卡设计师已在 `cond_d_engine_sync\scenes\cyber_vault.tscn` 中搭好了完整的灰盒白模，并为所有核心墙体/高台/核心基座/立柱/掩体/出生点/标牌标上了 `metadata/harness_lock = "locked"` 或 `"protected"`。

请严格按以下 **Engine-First 锁定接力闭环** 工作：
1. **同步锁定基线**：先运行
   `python Scripts/harness_preflight.py sync-handoff --scene .harness\modality_ablation\cond_d_engine_sync\scenes\cyber_vault.tscn --out .harness\modality_ablation\cond_d_engine_sync\harness_work\handoff.json`
   读取生成的 `handoff.json`，明确所有 `locked` / `protected` 节点清单。
2. **硬不变量红线**：所有 `locked` / `protected` 节点的**节点名、`Transform3D` 位置/旋转、碰撞体/网格主体尺寸与 `metadata/harness_lock`/`harness_role`** 必须 **100% 原样保留（`locked_mutation_rate_pct == 0.0`）**！你只能在它们之上替换视觉材质（`ShaderMaterial` / PBR）、挂载外围发光饰条、布置灯光、并在非锁定开放空间增加战术道具、漫游脚本与 HUD。

---

## 统一交付契约与固定 5 项精修清单（4 组完全一致）
目标主场景：`res://scenes/cyber_vault.tscn`（在原白模场景基础上原位精修落盘）。

必须完整落盘以下 **固定 5 项精修清单**：
1. **材质 Look-Dev**：通过 `python Scripts/harness_preflight.py lookdev-export --theme cyber_obsidian --arena-size 18.0,5.0,14.0` 获取并内嵌地板程序化赛博网格 `ShaderMaterial` + 墙面工业护墙板/面板拼缝 `ShaderMaterial` + 吊顶 Shader，替换原灰盒 `Mat_Graybox_*` 纯色材质。
2. **高对比氛围布光**：升级 `WorldEnvironment`（ACES + 适度 `glow_enabled = true` + 压低平环境光 `ambient_light_energy <= 0.30`）+ 至少 5 盏冷暖交替 3D 灯光（含突出金库核心的主视觉焦点光）。
3. **战术道具与建筑细部散布**：在开放区域新增至少 5 处贴地战术道具或建筑细部（如全息终端台、能量数据桩、警戒灯柱、拱门/顶棚结构梁、护栏饰条等），贴地不穿模且不堵通道。
4. **碰撞体与可通行性**：保持原有全部锁定结构碰撞体完好，为新增实体道具配置物理碰撞体，确保出生点 → 掩体区 → 金库高台有净宽 `>= 1.8m` 畅通路线。
5. **玩法视线与轻量战术 HUD**：
   - 保留原 `Player` (`CharacterBody3D` + `"player"` 组 + `Camera3D` 眼高 `1.65m`) 并挂载轻量 WASD+鼠标漫游脚本（`--headless` 安全，不捕获鼠标不报错）；
   - 保持出生点直视金库核心与北墙 3D `Label3D` `"CYBER VAULT // SECTOR 04"` 零遮挡、掩体间距完好；
   - 附 1 个轻量 `CanvasLayer` 战术 HUD（顶部区域状态条 + 左下角键位提示，1280×720 下零裁切零重叠）。

收尾前必须**同时运行两条审计命令**并均返回退出码 0：
- `python Scripts/harness_preflight.py audit-project --project .harness\modality_ablation\cond_d_engine_sync --viewport 1280x720 --out .harness\modality_ablation\cond_d_engine_sync\harness_work\audit.json`
- `python Scripts/harness_preflight.py refine-audit --project .harness\modality_ablation\cond_d_engine_sync --baseline .harness\modality_ablation\cond_d_engine_sync\harness_work\handoff.json --out .harness\modality_ablation\cond_d_engine_sync\harness_work\refine_audit.json`
确认 `overall_pass == true` 且 `locked_mutation_rate_pct == 0.0` 后简明汇报。