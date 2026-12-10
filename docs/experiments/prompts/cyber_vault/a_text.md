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

<!-- GAH_ENGINE_COORDINATE_NOTE -->
## 引擎坐标约定说明（双引擎通用模板）

- **Unreal Engine 5.8（`engine = ue`）**：左手坐标系，**1 单位 = 1 厘米，X 前、Y 右、Z 上**；与标准 IR 换算为 `UE.X = -IR.Z * 100`、`UE.Y = IR.X * 100`、`UE.Z = IR.Y * 100`、`UE.Yaw = -IR.Yaw`。默认分区前缀 `Vault`、默认接力原点 `origin_cm = (0.0, 0.0, 0.0)`；白模与精修 Actor 标签规范为 `UEH_Studio`、`UEH_Studio_Vault`、`UEH_Lock_*`、`UEH_Role_*`、`UEH_Id_*`；严禁使用 `EditorLevelLibrary`，严禁 `.uasset` / `.umap` 落盘。
- **Godot 4.6.1（`engine = godot`）**：右手坐标系，**1 单位 = 1 米，+X 右、+Y 上、-Z 前**（与标准 IR 坐标完全一致），在当前实验独立工程目录内交付静态可编辑 `.tscn` 与脚本。
- **单场生成说明**：运行时由 `prepare_condition_inputs` 读取本文件主体并自动将本区块替换为目标引擎的精确执行参数，同时动态同步下方的统一 5 项精修清单。

<!-- GAH_REFINE_CHECKLIST -->
## 统一 5 项精修清单（`refine_protocol_v1`）

四种输入条件在 UE 与 Godot 双引擎上均采用同一份硬性通过判据与 0 到 20 分细粒度计分规范（总分 100 分；单项仅当全部硬性判据满足时记 `passed = true`）。
三级结构锁容差：`locked` 位移容差 `<= 0.02 m`（`2.0 cm`）、旋转容差 `<= 1.0 deg`、包围盒全尺寸变化容差 `<= 0.02 m`（`2.0 cm`）；`protected` 水平位置容差 `<= 0.25 m`（`25.0 cm`）、相对高度变化容差 `<= 25%`（`0.25`）。

1. **`lookdev_materials`**（主表面材质与视觉质感精修，满分 20 分）
   - 核心硬性判据：主结构表面升级为程序化材质或真实 PBR 资产材质（严禁保留引擎默认纯色或灰白网格白盒），且包含自发光视觉导引材质。
   - 验收细则：地板、墙面等主要可见表面不再使用引擎默认纯色白盒或默认网格材质（非默认材质覆盖率 upgraded_material_ratio >= 0.85，且程序化 Shader 或真实 PBR 材质数 >= 1）。
   - 验收细则：场景中至少存在 1 处自发光导引或重点材质（has_emissive_material == true / emissive_count >= 1）。
2. **`lighting_atmosphere`**（受控环境光、后处理氛围与分层冷暖布光，满分 20 分）
   - 核心硬性判据：环境光能量 <= 0.35、开启 Glow 泛光后处理、布置 >= 4 盏冷暖对比 3D 局部灯光，且实机视口截图亮度均值在 40 到 215 之间、亮度标准差 >= 20。
   - 验收细则：环境光受控不过平：环境光能量 ambient_light_energy <= 0.35（UE 侧对应禁止全局过曝天光淹没局部光影）。
   - 验收细则：开启泛光/后处理氛围（glow_enabled == true）。
   - 验收细则：局部 3D 光源数量 >= 4，且同时具备冷色光与暖色光形成色温对比（has_warm_cool_contrast == true）。
   - 验收细则：实机视口截图亮度均值 mean_luma 位于 40 到 215 区间（含端点，0 到 255 灰阶），且亮度标准差 std_luma >= 20。
3. **`props_detail`**（开放区域道具细化、贴地与零穿模，满分 20 分）
   - 核心硬性判据：在非锁定开放区域新增 >= 4 处贴地道具或建筑细部，零悬空、零同位重复穿模、不阻塞主通道。
   - 验收细则：在非锁定开放区域新增有效道具或建筑细部节点数 prop_nodes_added >= 4。
   - 验收细则：所有道具贴地或贴合下支撑面（底面距楼板顶面 <= 0.25 m 或向下 0.35 m 射线命中支撑实体），悬空道具数 floating_prop_count == 0。
   - 验收细则：无同位重复摆放或相互穿模（中心间距 <= 0.05 m 且三轴半尺寸差 <= 0.05 m 的重复重叠对数 duplicate_overlap_count == 0），且不堵塞通行路线。
4. **`collision_navigation`**（碰撞体完整性与主动线门洞射线通畅，满分 20 分）
   - 核心硬性判据：有效物理碰撞体 >= 8 个，出生点头顶净空无遮挡，出生点至目标区主动线与关键门洞射线 100% 通畅，且取证范围必须覆盖 AI 新增的全部 editable 图元。
   - 验收细则：场景有效物理碰撞体数量 collision_count >= 8。
   - 验收细则：出生点存在且头顶 +0.30 m 到 +1.90 m 垂直净空无阻挡（spawn_count >= 1 且 spawn_headroom_ok == true）。
   - 验收细则：出生点到目标区主动线、关键门洞/楼梯口通行射线与楼板/外墙实心射线全部符合预期（ray_total > 0 且 ray_passed == ray_total）。
   - 验收细则：强制覆盖规则：碰撞检测与射线探针必须覆盖 AI 新增的全部 editable 图元，任何新增 editable 图元堵门或阻断动线一律判不通过。
   - 新增 `editable` 图元强制覆盖：碰撞统计与全部通行/实心射线探针必须在包含 AI 新增及修改的全部 editable 图元（含装饰墙、屏风、门框、细部道具等）的完整场景上执行，严禁仅检查 locked 结构。
5. **`gameplay_sightlines_hud`**（玩法主视线、掩体尺度净距与 HUD 零裁切零重叠，满分 20 分）
   - 核心硬性判据：出生点主视线零遮挡、掩体间及绕行净通道 >= 1.2 m（取双引擎较严者）、掩体高度位于 0.75 m 到 1.65 m、HUD 零裁切零重叠（纯 3D 无 HUD 场景按免检规则判定），且必须覆盖 AI 新增的全部 editable 图元。
   - 验收细则：出生点核心主视线与 3D 标牌观察线零遮挡（sightline_total > 0 且 sightline_clear == sightline_total）。
   - 验收细则：掩体间及绕行净通道宽度 min_cover_gap_m >= 1.2（Godot 为 1.2 m，UE 为 1.0 m，冲突取较严值 1.2 m）。
   - 验收细则：战术掩体高度位于 0.75 m 到 1.65 m 区间（对应 UE 75 cm 到 165 cm；无掩体的纯建筑/园林场景按场景规格免检掩体高度并考核游廊/园路净宽 >= 1.2 m）。
   - 验收细则：2D HUD 零越界裁切且零面板重叠；纯 3D 无 HUD 且任务未要求 HUD 的场景标记 hud_applicable = false 免检。
   - 验收细则：强制覆盖规则：视线与净通道检查必须覆盖 AI 新增的全部 editable 图元。
   - 新增 `editable` 图元强制覆盖：主视线遮挡射线与掩体/通道净距探测必须将 AI 新增的全部 editable 图元纳入检测对象；新增 editable 物件遮挡关键视线或将净通道挤压至不足 1.2 m 一律判不通过。
   - HUD 免检与适用口径：当场景不包含任何 2D HUD 图层或控件（Godot 无 CanvasLayer/Control HUD，UE 无 UMG Widget HUD）且任务规格未要求构建 HUD 时，标记 hud_applicable = false 免检通过；凡存在 HUD 或任务要求 HUD 的场景，必须满足目标视口（默认 1280x720，容差 2.0 px）下零越界裁切（clipped_panels == 0）且零面板重叠（overlapping_pairs == 0）。
