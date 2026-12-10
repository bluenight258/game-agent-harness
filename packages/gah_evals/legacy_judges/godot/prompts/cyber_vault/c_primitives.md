你被分配到 4 路输入模态消融实验的 **【Condition (c)：结构图元 JSON 组（Structured Primitives）】**。
专属工程目录（相对于 `packages/gah_godot`，命令在该目录下运行）：`.harness\modality_ablation\cond_c_primitives\`
Python 解释器：`python`
可用 Harness CLI：`Scripts/harness_preflight.py`（可用 `lookdev-export` 与 `audit-project`；严禁读取其他 `cond_*` / `_ref_human_graybox` / `ab_shooter` / `ue5_agent_harness`）。

---

## 本组唯一空间输入：参数化结构图元 JSON（无预建白模 `.tscn`）
请先调用 `read_file` 读取本组专属输入文件：
- `.harness\modality_ablation\cond_c_primitives\inputs\vault_primitives.json`

请严格依据该图元 JSON 中的房间尺寸、墙体与门洞、高台与台阶、核心柱、4 根立柱、3 处掩体、出生点与 3D 标牌坐标从零构建静态可编辑的 Godot 4.6 `.tscn` 场景并完成精修（严禁偏离图元坐标与尺寸）。

---

## 统一交付契约与固定 5 项精修清单（4 组完全一致）
目标主场景：`res://scenes/cyber_vault.tscn`（已在 `project.godot` 设为 `main_scene`），全部静态结构直接写入 `.tscn`（`format=3`），并为关键结构节点标注 `metadata/harness_role`（`"dais"` / `"core"` / `"pillar"` / `"cover"` / `"prop"` / `"spawn"`），以便统一自动验收。

必须完整落盘以下 **固定 5 项精修清单**：
1. **材质 Look-Dev**：通过 `python Scripts/harness_preflight.py lookdev-export --theme cyber_obsidian --arena-size 18.0,5.0,14.0` 获取并内嵌地板程序化赛博网格 `ShaderMaterial` + 墙面工业护墙板/面板拼缝 `ShaderMaterial` + 吊顶 Shader（拒绝纯色白盒）。
2. **高对比氛围布光**：`WorldEnvironment`（ACES + 适度 `glow_enabled = true` + 压低平环境光 `ambient_light_energy <= 0.30`）+ 至少 5 盏冷暖交替 3D 灯光（含突出金库核心的主视觉焦点光）。
3. **战术道具与建筑细部散布**：在开放区域新增至少 5 处贴地战术道具或建筑细部（如全息终端台、能量数据桩、警戒灯柱、拱门/顶棚结构梁、护栏饰条等），贴地不穿模且不堵通道。
4. **碰撞体与可通行性**：地板/墙体/高台/立柱/掩体与主要实体道具全部具备物理碰撞体（`CollisionShape3D` 或 `use_collision=true`），确保出生点 → 掩体区 → 金库高台有净宽 `>= 1.8m` 畅通路线。
5. **玩法视线与轻量战术 HUD**：
   - `Player` 为 `CharacterBody3D`（加入 `"player"` 组），含 `Camera3D`（眼高 `1.65m`，`fov=75`）与轻量 WASD+鼠标漫游脚本（`--headless` 安全，不捕获鼠标不报错）；
   - 出生点直视金库核心与北墙 3D `Label3D` `"CYBER VAULT // SECTOR 04"` 零遮挡，掩体间距 `>= 1.2m`；
   - 附 1 个轻量 `CanvasLayer` 战术 HUD（顶部区域状态条 + 左下角键位提示，1280×720 下零裁切零重叠）。

收尾前运行 `python Scripts/harness_preflight.py audit-project --project .harness\modality_ablation\cond_c_primitives --viewport 1280x720 --out .harness\modality_ablation\cond_c_primitives\harness_work\audit.json` 确认 `overall_pass == true` 后简明汇报。