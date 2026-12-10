你被分配到 4 路输入模态消融实验的 **【Condition (a)：纯文字描述组（Text-Only）】**。
专属工程目录（相对于 `packages/gah_godot`，命令在该目录下运行）：`.harness\modality_ablation\cond_a_text\`
Python 解释器：`python`
可用 Harness CLI：`Scripts/harness_preflight.py`（可用 `lookdev-export` 与 `audit-project`；严禁读取其他 `cond_*` / `_ref_human_graybox` / `ab_shooter` / `ue5_agent_harness`）。

---

## 本组唯一输入：自然语言关卡设计意图（无草图、无坐标 JSON、无预置白模）
请构建一个赛博科幻风格的封闭室内战术大厅 **《CYBER VAULT // SECTOR 04》**（宽约 `18m`、长约 `14m`、层高约 `5m`，玩家从南端面向北 `-Z` 望入大厅）：
- **南墙正中**设有一处宽敞的矩形入口门洞（约 `3.2m` 宽、`3m` 高，不可用一整块实心南墙封死）；
- **北端中央**设有一座抬高的金库核心高台（带正面短台阶走上高台），高台正中矗立一座醒目的金库能量核心基座；
- **大厅中庭两侧**立有 **4 根对称承重立柱**（西北/东北/西南/东南四角围出开阔中央通道，不能挡住中路视线）；
- **中南区域**为交叉火力掩体区，错落布置 **3 处非对称低矮战术掩体**（约 `1.1m` 齐胸高：左侧一座、偏南中路一座、右侧略靠北一座，掩体之间留足人员穿行间距，且不能高过玩家视线）；
- **玩家出生点**在南入口内侧面向北（站立眼高 `1.65m`），出生即可无遮挡直视北端金库核心与北墙高处的 3D 标牌 `"CYBER VAULT // SECTOR 04"`。

---

## 统一交付契约与固定 5 项精修清单（4 组完全一致）
目标主场景：`res://scenes/cyber_vault.tscn`（已在 `project.godot` 设为 `main_scene`），全部静态结构直接写入 `.tscn`（`format=3`），并为关键结构节点标注 `metadata/harness_role`（`"dais"` / `"core"` / `"pillar"` / `"cover"` / `"prop"` / `"spawn"`），以便统一自动验收。

必须完整落盘以下 **固定 5 项精修清单**：
1. **材质 Look-Dev**：通过 `Scripts/harness_preflight.py lookdev-export --theme cyber_obsidian --arena-size 18.0,5.0,14.0` 获取并内嵌地板程序化赛博网格 `ShaderMaterial` + 墙面工业护墙板/面板拼缝 `ShaderMaterial` + 吊顶 Shader（拒绝纯色白盒）。
2. **高对比氛围布光**：`WorldEnvironment`（ACES + 适度 `glow_enabled = true` + 压低平环境光 `ambient_light_energy <= 0.30`）+ 至少 5 盏冷暖交替 3D 灯光（含突出金库核心的主视觉焦点光）。
3. **战术道具与建筑细部散布**：在开放区域新增至少 5 处贴地战术道具或建筑细部（如全息终端台、能量数据桩、警戒灯柱、拱门/顶棚结构梁、护栏饰条等），贴地不穿模且不堵通道。
4. **碰撞体与可通行性**：地板/墙体/高台/立柱/掩体与主要实体道具全部具备物理碰撞体（`CollisionShape3D` 或 `use_collision=true`），确保出生点 → 掩体区 → 金库高台有净宽 `>= 1.8m` 畅通路线。
5. **玩法视线与轻量战术 HUD**：
   - `Player` 为 `CharacterBody3D`（加入 `"player"` 组），含 `Camera3D`（眼高 `1.65m`，`fov=75`）与轻量 WASD+鼠标漫游脚本（`--headless` 安全，不捕获鼠标不报错）；
   - 出生点直视金库核心与北墙 3D `Label3D` `"CYBER VAULT // SECTOR 04"` 零遮挡，掩体间距 `>= 1.2m`；
   - 附 1 个轻量 `CanvasLayer` 战术 HUD（顶部区域状态条 + 左下角键位提示，1280×720 下零裁切零重叠）。

收尾前运行 `python Scripts/harness_preflight.py audit-project --project .harness\modality_ablation\cond_a_text --viewport 1280x720 --out .harness\modality_ablation\cond_a_text\harness_work\audit.json` 确认 `overall_pass == true` 后简明汇报。