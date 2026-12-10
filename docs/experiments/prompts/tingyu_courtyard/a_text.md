你正在执行中式古典庭院四路输入模态盲测的 **(a) 纯文字描述组 (`cond_a_text`)**。

- 专属工程目录（相对于 `packages/gah_godot`，命令在该目录下运行）：`.harness\courtyard_ablation\cond_a_text`
- 唯一空间输入（纯自然语言意图，无草图、无结构 JSON、无预建白模）：
  请搭建一座宽约 22 米（东西向 X）、长约 18 米（南北向 Z）、粉墙高约 3.7 米的江南古典中式庭院「听雨轩 · 栖云小院」：
  1. 四周围以暖白粉墙、青石勒脚与黛瓦压顶，院坪铺设青石板。
  2. 庭院中央偏南下沉一座长方形翡翠荷花池，池中荷叶粉荷摇曳；一座三段折转的九曲青石桥跨池连接南北院坪，桥旁点缀低矮望柱，保持中轴视野通透。
  3. 荷花池北侧抬升一座宽敞的青石台基（前设踏跺台阶与镂空木栏），其上立四根朱漆圆木柱撑起「听雨轩」重檐黛瓦飞檐亭轩；悬黑漆描金匾额「听 雨 轩」，亭后为暖黄透光格扇屏风，亭内放圆青石桌与石鼓凳，前檐挂两盏红宫灯。
  4. 庭院西侧沿西墙建一座带抬升台基的江南抄手游廊（朱漆廊柱、美人靠、单坡黛瓦顶、挂三盏暖红灯笼）。
  5. 庭院东侧偏北竖起一面粉墙黛瓦花墙，墙上开一座真正的圆月洞门（CSG 镂空）和一扇方花窗，门洞前方不要放置遮挡物，透过月洞门可以直接望见后方东小院的太湖奇石、暖光石灯笼与翠竹丛借景。
  6. 围墙北侧与角落错落点缀翠竹丛与一株苍劲古松（扁平云片松冠），营造黄昏暖金落日与清冷暮色阴影交织的诗意江南氛围。

【必做步骤】
1. 使用 `python Scripts/harness_preflight.py lookdev-export --theme chinese_courtyard --arena-size 22.0,3.7,18.0 --out .harness\courtyard_ablation\cond_a_text\inputs\courtyard_lookdev.json` 导出 4 套中式程序化 Shader 与配色方案。
2. 构建完整可漫游的 `scenes/chinese_courtyard.tscn` 与 `scripts/*.gd`（`Player` 位于 `(0.0, 0.08, 7.25)`，`Camera3D` 位于 `(0, 1.65, 0)`、`fov = 62.0`、`current = true`、面朝正北看向 `(0.0, 2.35, -5.6)`；配套 0 裁切/0 重叠的宋韵墨金 2D HUD）。请给核心结构节点清晰命名（如 `PavilionTerrace`、`PavilionPillar_*`、`BridgeSeg_*`、`PondBasinFloor`、`WestCorridorDeck`、`Wall_*`、`CourtFloor_*`）并配置实体碰撞体 `CollisionShape3D`。
3. 运行 `python Scripts/harness_preflight.py audit-project --project .harness\courtyard_ablation\cond_a_text --out .harness\courtyard_ablation\cond_a_text\inputs\audit_project.json` 直到 `overall_pass == true`。
4. 严禁访问其他目录，完成后简洁汇报结果。

<!-- GAH_ENGINE_COORDINATE_NOTE -->
## 引擎坐标约定说明（双引擎通用模板）

- **Unreal Engine 5.8（`engine = ue`）**：左手坐标系，**1 单位 = 1 厘米，X 前、Y 右、Z 上**；与标准 IR 换算为 `UE.X = -IR.Z * 100`、`UE.Y = IR.X * 100`、`UE.Z = IR.Y * 100`、`UE.Yaw = -IR.Yaw`。默认分区前缀 `Tingyu`、默认接力原点 `origin_cm = (0.0, 8000.0, 0.0)`；白模与精修 Actor 标签规范为 `UEH_Studio`、`UEH_Studio_Tingyu`、`UEH_Lock_*`、`UEH_Role_*`、`UEH_Id_*`；严禁使用 `EditorLevelLibrary`，严禁 `.uasset` / `.umap` 落盘。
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
