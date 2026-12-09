# 共享精修协议规范 v1（`refine_protocol_v1`）

- **协议版本**：`1`（对应机器可读定义 `packages/gah_core/src/gah_core/protocol/refine_protocol_v1.json`，加载入口 `gah_core.protocol.load_refine_protocol()`）
- **适用引擎包**：`packages/gah_ue`（Unreal Engine 5.8.4）与 `packages/gah_godot`（Godot 4.6.1）
- **总体设计依据**：`docs/superpowers/specs/2026-12-10-unified-harness-design.md` 第 6.2 节与第 7 节
- **定位说明**：本规范属于跨引擎合并与四种输入实验的**统一研究口径（P0 产出）**。所有容差、几何指标、5 项精修清单硬性判据与 0 到 20 分打分公式均在本规范及配套 JSON 中唯一锁定，核心包与评测包统一从 `load_refine_protocol()` 读取，不在业务代码中重复硬编码。

---

## 1. 协议 JSON 顶层结构契约

`refine_protocol_v1.json` 的顶层键严格固定为以下 6 项：

1. `version`：协议版本号，固定为整数 `1`（与 Scene IR 的 `ir_version: 1` 风格一致）。
2. `lock_tolerances`：三级结构锁在统一米制与角度制下的几何容差字典。
3. `geometry_metrics`：7 项统一几何与锁定审计指标的定义、输出计数、适用条件与“由输入保证”标注规则。
4. `checklist`：固定顺序的 5 项精修质量清单，每项同时定义硬性通过判据（`hard_criteria`）与 0 到 20 分细粒度计分公式（`score_formula`，`max_score: 20`）。
5. `cli_subcommands`：统一命令行 `gah refine <子命令> --engine ue|godot` 的 8 个标准子命令及引擎能力要求。
6. `legacy_aliases`：UE 与 Godot 旧版指标名、清单条目名到 v1 统一名称的精确映射字典。

`load_refine_protocol() -> dict` 每次调用均从磁盘 JSON 反序列化返回独立的新字典对象，防止调用方原地修改污染后续读取。

---

## 2. 坐标基准与三级结构锁容差（`lock_tolerances`）

### 2.1 坐标与三级锁语义

- **统一坐标基准**：采用 Scene IR 的 glTF 右手坐标系约定，Y 轴向上，长度单位统一为**米（m）**，角度单位统一为**度（deg）**，包围盒尺寸 `extent` 采用三轴**全尺寸** `[宽, 高, 深]`（注意：UE 原生 `get_actor_bounds` 返回的 `bounds_extent` 为厘米制半尺寸，换算到 IR 全尺寸时需乘 `2` 再除以 `100`）。
- **三级锁语义**（采纳 UE `packages/gah_ue/src/ue_harness/workbench/structure_lock.py` 中 `LOCK_TIERS = ("locked", "protected", "editable")` 的三级定义）：
  - `locked`（承重墙、门窗洞口、楼板、楼梯、护栏、承重柱等主结构）：**严格零几何改动**，只允许升级表面材质或挂载不改变自身包围盒的外部视觉装饰。执行期护栏拦截修改与删除；事后审计按 `locked_*` 容差核查。
  - `protected`（掩体、战术台、终端、自定义语义占位体块等）：允许在原位包络容差内小幅调整，或按隐藏锚点代理机制原地替换为真实美术资产与程序化细化组合体。执行期护栏只拦截直接删除；位置与高度偏移是否合规由事后审计按 `protected_*` 容差判定。
  - `editable`（灯光、出生点、氛围、新增细节道具与装饰构件）：允许 AI 自由新增、调整或删除，但**新增或改动的 `editable` 图元必须接受第 4、5 项清单的碰撞、动线与视线兜底检查**。

### 2.2 锁定容差精确取值与出处取舍

| 容差键名 | 锁定数值 | 单位 | 代码出处核对 | 取舍理由 |
| :--- | ---: | :--- | :--- | :--- |
| `locked_pos_m` | `0.02` | 米（m） | Godot `godot_harness/studio/refinement.py` 的 `audit_locked_geometry_invariants(..., pos_tol_m=0.02)`；UE `ue_harness/workbench/structure_lock.py` 的 `DEFAULT_LOCK_TOLERANCES["locked_pos_cm"] = 2.0` | 两边完全一致（`2.0 cm == 0.02 m`），直接锁定为 `0.02 m`。 |
| `locked_rot_deg` | `1.0` | 度（deg） | Godot `audit_locked_geometry_invariants(..., rot_tol_deg=1.0)`；UE `DEFAULT_LOCK_TOLERANCES["locked_rot_deg"] = 1.0` | 两边完全一致，直接锁定为 `1.0` 度。 |
| `locked_extent_m` | `0.02` | 米（m） | Godot `audit_locked_geometry_invariants(..., size_tol_m=0.02)`；UE `DEFAULT_LOCK_TOLERANCES["locked_extent_cm"] = 2.5`（对应半尺寸 `2.5 cm`，全尺寸 `0.05 m`） | 两边不一致时**取较严者**（设计文档第 6.2 节与第 12.3 节），采用 Godot 全尺寸变化不超过 `0.02 m` 的更严标准。 |
| `protected_pos_m` | `0.25` | 米（m） | UE `DEFAULT_LOCK_TOLERANCES["protected_pos_cm"] = 25.0`（`verify_structure_lock` 中水平中心漂移 `xy_drift <= 25.0 cm`）；Godot 旧版未单独区分 `protected` 容差 | 采纳 UE 已验证的三级锁定义，`25.0 cm` 统一换算为 `0.25 m`。 |
| `protected_height_rel` | `0.25` | 相对比例（无量纲，即 `25%`） | UE `DEFAULT_LOCK_TOLERANCES["protected_height_rel"] = 0.25`（`verify_structure_lock` 中相对高度变化 `abs(cur_h - orig_h) / orig_h <= 0.25`） | 保留 UE 原地换资产/细化雕塑时的掩体高度包络保护阈值（不超过原高度的 `25%`，防止高掩体被压成矮墩或矮掩体挡死视线）。 |

---

## 3. 统一几何指标（`geometry_metrics`）

四种输入条件统一记为：
- 条件 `(a)`：纯文字描述输入；
- 条件 `(b)`：带标注的平面/立面草图 PNG 输入；
- 条件 `(c)`：创作工坊导出的结构图元（Scene IR / Sketch JSON，含锁定基线）；
- 条件 `(d)`：人类在引擎内搭建白模后反向同步入锁（Engine-Sync，含锁定基线）。

### 3.1 七项几何指标定义与出处

| 统一指标名 | 单位 | 配套输出计数 | 适用条件范围 | 计算定义 | 出处与口径取舍说明 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `locked_mutation_rate_pct` | `%` | `locked_mutated`、`locked_deleted`、`locked_total` | 仅限拿到锁定基线的条件 `(c)`、`(d)`；条件 `(a)`、`(b)` 记为 `N/A`（JSON 为 `null`） | `(locked_mutated + locked_deleted) / locked_total * 100.0`（`locked_total == 0` 时为 `0.0`）。**分母和分子只统计 `lock == "locked"` 图元**，不含 `protected`。任意一项误差超出 `locked_pos_m`、`locked_rot_deg`、`locked_extent_m` 计入 `locked_mutated`，找不到对应图元计入 `locked_deleted`。 | 指标名与 `mutated` / `deleted` 拆分沿用 Godot `refinement.py::audit_locked_geometry_invariants`；**只统计 `locked`（排除 `protected`）的分母口径沿用 UE `structure_lock.py::verify_structure_lock`**。注意：Godot 旧报告将 `protected` 一并计入 `locked_total`，用新口径重算旧样例时 `locked_total` 会变小。 |
| `protected_preserved_rate_pct` | `%` | `protected_preserved`、`protected_total` | 仅限拿到锁定基线的条件 `(c)`、`(d)`；条件 `(a)`、`(b)` 记为 `N/A` | `protected_preserved / protected_total * 100.0`（`protected_total == 0` 时记 `100.0`）。统计 `lock == "protected"` 图元保持在 `protected_pos_m <= 0.25 m` 且 `protected_height_rel <= 0.25` 内，或按替换锚点标签在原包络 `0.25 m` 内合规替换为真实资产/细化组合体的比例。 | 来自 UE `structure_lock.py::verify_structure_lock` 的 `protected_preserved_rate_pct`；弥补 Godot 旧版无法允许 `protected` 图元合规换资产的局限。 |
| `gt_deviation_rate_pct` | `%` | `deviated`、`total` | 全部条件 `(a)`、`(b)`、`(c)`、`(d)` | `deviated / total * 100.0`。按语义角色一对一匹配真值结构元素后，统计缺失或超出 `locked` 几何容差的元素占比。 | 来自 Godot 四种输入实验裁判脚本（见 `packages/gah_godot/evals/results/modality_multirun_summary.json`，统一收归 `gah_evals`）。 |
| `position_rmse_m` | `m` | `matched_count`、`gt_total` | 全部条件 `(a)`、`(b)`、`(c)`、`(d)` | 按语义角色优先贪心一对一最近邻匹配（搜索半径 `max_match_dist_m = 6.0 m`）后，真值地标与实测元素三维中心距离平方均值的平方根；未匹配元素按 `6.0 m` 记缺失惩罚误差，防止漏摆物体反而拉低 RMSE。 | 来自 Godot `refinement.py::compute_layout_fidelity`；能够完整覆盖 UE `structure_lock.py::compute_layout_error_against_reference` 的地标匹配需求（UE 关键词匹配作为角色匹配的一种兼容写法）。 |
| `xz_rmse_m` | `m` | `matched_count`、`gt_total` | 全部条件 `(a)`、`(b)`、`(c)`、`(d)` | 与 `position_rmse_m` 使用同一组一对一匹配对，仅计算俯视水平面（IR 的 `XZ` 平面，对应 UE 的 `XY` 水平面换算为米）二维距离的均方根误差。 | 来自 Godot 听雨轩与多轮模态裁判脚本（`courtyard_ablation_summary.json`、`modality_multirun_summary.json`），同时与 UE 旧版水平地标 RMSE（厘米转米）建立可比桥梁。 |
| `mean_footprint_iou` | `0.0` 到 `1.0` | `matched_count`、`gt_total` | 全部条件 `(a)`、`(b)`、`(c)`、`(d)` | 匹配元素对在俯视水平面（IR 的 `XZ` 平面）轴对齐包围盒交并比（IoU）的算术均值；未匹配项计 `0.0`。 | 来自 Godot `refinement.py::_xz_aabb_iou` 与 `compute_layout_fidelity`。 |
| `room_size_error_pct` | `%` | 无独立子计数 | 全部条件 `(a)`、`(b)`、`(c)`、`(d)` | 主房间或主场地外包络宽、高、长三轴尺寸相对真值包络尺寸的百分比误差均值：`mean_i(|act[i] - gt[i]| / max(1e-6, |gt[i]|) * 100.0)`。 | 来自 Godot `refinement.py::compute_layout_fidelity`。 |

### 3.2 条件 (c) 与 (d) 的“由输入保证”强制标注规则

在条件 `(c)`（结构图元直出）与条件 `(d)`（引擎原生白模同步）中，受试代理在输入阶段已经直接拿到了精确三维几何坐标或现成白模。其相对真值的 `gt_deviation_rate_pct`、`position_rmse_m`、`xz_rmse_m`、`mean_footprint_iou`、`room_size_error_pct` 接近完美属于输入条件本身的先验性质，而非 AI 从模糊描述中“还原布局”的实验发现（设计文档第 2.3 节反目标与第 7.2 节）。

因此协议强制规定：
1. 在机器可读评测结果 JSON 中，条件 `(c)` 与 `(d)` 的上述 5 项布局还原类指标必须附带标记 `"guaranteed_by_input": true`（条件 `(a)` 与 `(b)` 为 `false`）。
2. 在生成的 Markdown 实验报告与论文汇总表中，条件 `(c)` 与 `(d)` 的上述指标数值旁必须显式加注**“由输入保证”**说明，实验结论在条件 `(c)`、`(d)` 上重点考察的是 `locked_mutation_rate_pct`、`protected_preserved_rate_pct`、5 项精修清单达标率/得分以及 Token 与耗时开销。

---

## 4. 固定 5 项精修清单（`checklist`）

### 4.1 双轨输出原则（硬性通过制 + 20 分细粒度制）

旧版 Godot 采用“每项布尔通过 / 不通过”（`refinement.py::evaluate_refinement_checklist`），旧版 UE 采用“每项 0 到 20 分、总分 100 分且总分 `>= 75` 算通过”（`gameplay_qa.py::score_gameplay_qa`）。单用布尔值无法区分同为通过的两个场景在材质丰富度与布光层次上的优劣；单用总分 `>= 75` 则可能掩盖某一项严重缺陷（例如前 4 项拿满 80 分但主视线被堵死仍算总分及格）。

v1 协议将两者统一为**双轨独立输出**：
1. **单项是否通过（`passed: bool`）严格且只看 `hard_criteria`**：该项下所有硬性判据全部满足时 `passed = true`，任一条不满足即 `passed = false`；全清单汇总 `passed_count`（`0` 到 `5`）与 `all_passed`（`passed_count == 5`）。
2. **单项细粒度得分（`score: float`，范围 `0.0` 到 `20.0`，`max_score: 20`）按 `score_formula` 计算**：5 项相加得到 `total_score`（范围 `0.0` 到 `100.0`），用于跨输入条件、跨引擎、跨模型的细粒度量化对比。

### 4.2 新增 `editable` 图元全覆盖铁律

在 Godot `flash` 模型多轮实验的条件 `(d)` 中，受试代理做到了 `locked` 结构 0% 篡改，却把新增的一堵 `editable` 装饰墙旋转了 90 度，恰好横在门洞正中央堵死通道（设计文档第 7.2 节）。这一实证表明：**结构锁只能守住人类既有白模不被改坏，守不住 AI 新增内容的摆放合理性**。

因此本规范确立强制铁律：
- 第 4 项 `collision_navigation` 与第 5 项 `gameplay_sightlines_hud` 在取证时，**必须将 AI 新增及修改的全部 `editable` 图元（以及替换后的 `protected` 实体）完整纳入物理碰撞与射线检测集合**，严禁只对 `locked` 基线节点做静态几何放行。

### 4.3 五项清单逐条规范、打分公式与出处取舍

清单 `id` 与顺序固定为：`lookdev_materials`、`lighting_atmosphere`、`props_detail`、`collision_navigation`、`gameplay_sightlines_hud`。

---

#### 第 1 项：`lookdev_materials`（主表面材质与视觉质感精修，满分 20 分）

- **来源核对**：
  - Godot：`godot_harness/studio/refinement.py` 的 `REFINEMENT_CHECKLIST_ITEMS[0]`（`id = "lookdev_materials"`）、`evaluate_refinement_checklist` 第 322–327 行，以及 `godot_harness/studio/lookdev.py::audit_tscn_lookdev_quality`（检测 `ShaderMaterial` / `shader_type spatial` 数量与自发光 `emission_enabled` / `EMISSION`）。
  - UE：`ue_harness/workbench/gameplay_qa.py::build_ue_gameplay_qa_script` 第 140–146、202–216 行（排除 `WorldGridMaterial`、`BasicShapeMaterial`、`DefaultMaterial`、`LevelGridMaterial` 等默认灰白网格材质，统计 `upgraded_material_ratio`、`distinct_custom_materials`、`has_emissive_material`）与 `score_gameplay_qa` 第 388–396 行。
- **硬性通过判据（`hard_criteria`）**：
  1. 主结构可见表面（地板、墙面等）已完成程序化材质（Godot `ShaderMaterial` / UE 程序化 HLSL 或动态材质实例）或真实 PBR 资产材质替换，禁止保留纯色或引擎默认网格白盒材质：非默认材质覆盖率 `upgraded_material_ratio >= 0.85`，且程序化或真实 PBR 自定义材质种数 `>= 1`。
  2. 场景至少包含 `1` 处自发光导引或视觉焦点材质（`has_emissive_material == true` / `emissive_count >= 1`）。
- **细粒度打分公式（`score_formula`，0 到 20 分）**：
  直接采用 UE `score_gameplay_qa` 中 `s_mat` 的三段计分公式（`12 + 5 + 3 = 20` 分）：
  - **非默认材质覆盖率分**（上限 `12.0` 分）：`s_cov = min(12.0, round(min(1.0, upgraded_material_ratio / 0.85) * 12.0, 2))`（覆盖率达到 `85%` 及以上拿满 `12` 分）。
  - **材质多样性分**（上限 `5.0` 分）：`s_div = min(5.0, round(min(4, distinct_custom_materials) / 4.0 * 5.0, 2))`（独立自定义材质或程序化 Shader 达到 `4` 种及以上拿满 `5` 分）。
  - **自发光导引材质分**（上限 `3.0` 分）：`s_emi = 3.0 if has_emissive_material else 0.0`。
  - **单项得分**：`score = min(20.0, round(s_cov + s_div + s_emi, 2))`。

---

#### 第 2 项：`lighting_atmosphere`（受控环境光、后处理氛围与分层冷暖布光，满分 20 分）

- **来源核对与取舍**：
  - 合并 Godot `REFINEMENT_CHECKLIST_ITEMS[1]`（旧名 `atmosphere_lighting`）与 UE `score_gameplay_qa` 第 2 项（旧名 `lighting_exposure`）。
  - Godot `REFINEMENT_CHECKLIST_ITEMS[1]` 要求 `ambient_light_energy <= 0.35`、开启 `glow_enabled = true`、冷暖交替 3D 灯光 `>= 4` 盏（注：`refinement.py` 第 332 行代码中曾宽放至 `0.38`，`lookdev.py` 第 644 行告警阈值为 `0.45`，本规范按清单明文标准取严值 `<= 0.35`）。
  - UE `score_gameplay_qa` 第 398–413 行定义了灯光数、纵向高差（`light_z_span_cm >= 180.0`，即 `1.8 m`）、冷暖色温对比（第 226–227 行：暖光 `R - B > 0.12`，冷光 `B - R > 0.08`）以及实机视口截图亮度健康区间（第 409 行：均值 `40.0 <= mean_luma <= 215.0` 且标准差 `std_luma >= 20.0`），本规范将截图亮度与标准差一并纳入跨引擎硬性判据，杜绝“参数写了灯但实机画面死黑或过曝发灰”。
- **硬性通过判据（`hard_criteria`）**：
  1. 环境光能量受控：`ambient_light_energy <= 0.35`（UE 侧对应无全局过曝天光压平局部光比，并与实机截图亮度联合检验）。
  2. 开启 Glow 泛光/后处理氛围（`glow_enabled == true`）。
  3. 局部 3D 光源数量 `light_count >= 4`，且同时具备暖色光与冷色光对比（`has_warm_cool_contrast == true`）。
  4. 实机视口截图亮度均值 `mean_luma` 落在 `40` 到 `215` 之间（含端点，`0` 到 `255` 灰阶），且亮度标准差 `std_luma >= 20`。
- **细粒度打分公式（`score_formula`，0 到 20 分）**：
  以 UE `score_gameplay_qa` 的 `s_light`（`10 + 3 + 3 + 4 = 20` 分）为基础，统一换算为米制并合入环境光/Glow 控制：
  - **局部 3D 灯光数量分**（上限 `10.0` 分）：`s_cnt = min(10.0, light_count * 2.5)`（`>= 4` 盏拿满 `10` 分）。
  - **空间纵向高差与环境光/Glow 控制分**（上限 `3.0` 分）：光源纵向高差 `light_vertical_span_m >= 1.8`（即 UE `180 cm`）且满足环境光 `<= 0.35` 与 Glow 开启时得 `3.0` 分；否则若 `light_count >= 2` 得 `1.5` 分，其余 `0.0` 分。
  - **冷暖色温对比分**（上限 `3.0` 分）：`s_wc = 3.0 if has_warm_cool_contrast else (1.0 if light_count >= 2 else 0.0)`。
  - **实机视口截图亮度与对比度分**（上限 `4.0` 分）：当 `40.0 <= mean_luma <= 215.0` 且 `std_luma >= 20.0` 时得 `4.0` 分；当均值落入次级宽容区间 `30.0 <= mean_luma <= 230.0`（但未满足标准差或核心区间）时得 `2.0` 分；其余得 `0.0` 分。
  - **单项得分**：`score = min(20.0, round(s_cnt + s_span + s_wc + s_luma, 2))`。

---

#### 第 3 项：`props_detail`（开放区域道具细化、贴地与零穿模，满分 20 分）

- **来源核对与取舍**：
  - 合并 Godot `REFINEMENT_CHECKLIST_ITEMS[2]`（旧名 `tactical_props_detail`，`refinement.py` 第 338–340 行要求开放区域新增道具或细部 `prop_nodes_added >= 4`）与 UE `score_gameplay_qa` 第 3 项（旧名 `prop_grounding`，`gameplay_qa.py` 第 269–291、415–423 行检测悬空道具 `floating_prop_count` 与同位重复穿模 `duplicate_overlap_count`）。
  - **公式合并取舍理由**：UE 旧版 `s_ground = max(0, 12 - floating * 3) + max(0, 8 - dup * 2)` 仅做扣分，导致未经精修、零新增道具的原始白模也能直接拿到 `20.0` 分（见 `ue5_four_input_modality_ablation.json` 中 `zone_d_pre_refine_qa_score` 的 `prop_grounding: 20.0`）。v1 协议从 20 分中划出 `6` 分考核新增道具充实度（`>= 4` 处拿满），其余 `8 + 6 = 14` 分保留 UE 的悬空与重复重叠扣分制，既消除“空场白模满分”漏洞，又保持贴地与防穿模的连续惩罚梯度。
- **硬性通过判据（`hard_criteria`）**：
  1. 在非锁定开放区域新增有效道具或建筑细部数量 `prop_nodes_added >= 4`。
  2. 所有道具贴地或贴合下支撑面（底面距最近楼板顶面 `<= 0.25 m`，或自底面向上 `0.05 m` 处向下发射 `0.35 m` 射线命中支撑实体），悬空道具数 `floating_prop_count == 0`。
  3. 零同位重复穿模且不堵塞通道：包围盒中心间距 `<= 0.05 m` 且三轴半尺寸差均 `<= 0.05 m` 的同位重叠网格对数 `duplicate_overlap_count == 0`，且不阻塞主通行路线。
- **细粒度打分公式（`score_formula`，0 到 20 分）**：
  若场景总网格数 `mesh_count <= 0`，直接记 `0.0` 分；否则由三部分相加（`6 + 8 + 6 = 20` 分）：
  - **新增道具充实度分**（上限 `6.0` 分）：`s_added = min(6.0, round(min(4, prop_nodes_added) / 4.0 * 6.0, 2))`。
  - **贴地零悬空分**（上限 `8.0` 分）：`s_grounding = max(0.0, 8.0 - floating_prop_count * 2.5)`（每处悬空道具扣 `2.5` 分，扣至 `0` 分为止）。
  - **零同位穿模分**（上限 `6.0` 分）：`s_overlap = max(0.0, 6.0 - duplicate_overlap_count * 2.0)`（每对重复重叠网格扣 `2.0` 分，扣至 `0` 分为止）。
  - **单项得分**：`score = round(s_added + s_grounding + s_overlap, 2)`。

---

#### 第 4 项：`collision_navigation`（碰撞体完整性与主动线门洞射线通畅，满分 20 分）

- **来源核对与取舍**：
  - Godot：`REFINEMENT_CHECKLIST_ITEMS[3]`（同名 `collision_navigation`），要求物理碰撞体数量 `collision_shape_count >= 8` 且出生点至目标区通道无阻塞（`nav_lane_clear == true`）。
  - UE：`gameplay_qa.py` 第 293–313、425–435 行（同名 `collision_navigation`），采用物理射线探针组（门洞通行射线 `expect_hit = false`、墙体与楼板实心射线 `expect_hit = true`）按通过率计 `16` 分，外加 `PlayerStart` 上方 `+30 cm` 到 `+190 cm`（即 `+0.30 m` 到 `+1.90 m`）头顶净空射线计 `4` 分。
  - 结合第 4.2 节实验教训，显式写入**覆盖全部新增 `editable` 图元**的强制要求。
- **硬性通过判据（`hard_criteria`）**：
  1. 有效物理碰撞体数量 `collision_count >= 8`。
  2. 存在有效出生点且出生点头顶 `+0.30 m` 到 `+1.90 m` 垂直净空无阻挡（`spawn_count >= 1` 且 `spawn_headroom_ok == true`）。
  3. 出生点到目标区主动线、关键门洞/楼梯口通行射线与楼板/外墙实心核验射线 100% 符合预期（`ray_total > 0` 且 `ray_passed == ray_total`）。
  4. **强制覆盖规则**：上述碰撞计数与全部物理射线必须在包含 AI 新增及修改的**全部 `editable` 图元**的完整场景中执行；新增 `editable` 图元阻断门洞或主动线时直接判 `passed = false`。
- **细粒度打分公式（`score_formula`，0 到 20 分）**：
  沿用 UE `score_gameplay_qa` 的 `s_nav`（`16 + 4 = 20` 分），并乘以碰撞体完备率系数防止“全空无碰撞体却骗过通行射线”：
  - **通行与实心射线分**（上限 `16.0` 分）：令碰撞完备系数 `k_col = min(1.0, collision_count / 8.0)`；当 `ray_total > 0` 时，`s_rays = round((ray_passed / ray_total) * 16.0 * k_col, 2)`（若未提供自定义射线列表但主动线连通且 `collision_count >= 8`，最多计保底分 `12.0` 分）。
  - **出生点头顶净空分**（上限 `4.0` 分）：`s_spawn = 4.0 if (spawn_count > 0 and spawn_headroom_ok) else (1.5 if spawn_count > 0 else 0.0)`。
  - **单项得分**：`score = min(20.0, round(s_rays + s_spawn, 2))`。

---

#### 第 5 项：`gameplay_sightlines_hud`（玩法主视线、掩体尺度净距与 HUD 零裁切零重叠，满分 20 分）

- **来源核对与冲突取舍**：
  - 合并 Godot `REFINEMENT_CHECKLIST_ITEMS[4]`（旧名 `gameplay_sightlines_and_hud`）与 UE `score_gameplay_qa` 第 5 项（旧名 `gameplay_tactics`）。
  - **掩体间及绕行净通道阈值冲突取严**：Godot `refinement.py` 第 48、352 行要求 `min_cover_gap_m >= 1.2`（`1.2 m`）；UE `gameplay_qa.py` 第 8、326–327 行探测掩体边缘外 `18 cm` 到 `118 cm` 的 `100 cm`（`1.0 m`）净宽。按“两边冲突取较严者”原则，**统一锁定为 `>= 1.2 m`**。
  - **纳入 UE 掩体高度量化区间**：采纳 UE `gameplay_qa.py` 第 8、319 行的战术掩体高度判定 `75.0 <= height_cm <= 165.0`，统一换算为米制 **`0.75 m` 到 `1.65 m`**（低于 `0.75 m` 无法有效遮蔽蹲姿躯干，高于 `1.65 m` 彻底阻断站姿射击视线退化为死墙）。对于听雨轩等场景规格本身不含战术 `cover` 元素的纯建筑/园林场景，免检掩体高度子项，改为考核游廊/园路最小通行净宽 `>= 1.2 m` 与对景主视线。
  - **纳入 Godot 2D HUD 审计与纯 3D 场景免检判定**：采纳 `godot_harness/studio/hud_audit.py` 的 `audit_hud_rects` 与 `audit_hud_gdscript`（默认视口 `1280x720`，容差 `overlap_tolerance_px = 2.0 px` 内零越界裁切、零面板重叠）。**纯 3D 无 HUD 场景适用/免检规则**：当场景中不存在任何 2D HUD 图层或控件（Godot 无 `CanvasLayer` / `Control` HUD，UE 无 UMG Widget HUD）且任务提示词未要求制作 HUD 时，标记 `hud_applicable = false`，HUD 子项视为免检合规（不判失败、不扣分）；一旦场景含 HUD 或任务要求含 HUD，则 `hud_applicable = true`，任何越界裁切或面板重叠直接判 `passed = false` 并按公式扣分。
  - **新增 `editable` 图元全覆盖**：主视线射线与 `1.2 m` 净通道探测必须包含 AI 新增的全部 `editable` 图元。
- **硬性通过判据（`hard_criteria`）**：
  1. 出生点核心主视线与 3D 标牌/对景观察线零遮挡（`sightline_total > 0` 且 `sightline_clear == sightline_total`）。
  2. 掩体间及绕行净通道宽度（无掩体场景为主游廊/园路净宽）`>= 1.2 m`（含掩体场景要求每个掩体水平四向至少 2 个方向具备 `>= 1.2 m` 无阻挡绕行净宽，`cover_aisle_ok_count == cover_count`）。
  3. 含战术掩体场景（`cover_count > 0`）中，掩体高度全部位于 `0.75 m` 到 `1.65 m` 区间（`cover_height_ok_count == cover_count`）。
  4. HUD 零裁切零重叠：当 `hud_applicable == true` 时，`clipped_panel_count == 0` 且 `overlapping_pair_count == 0`；当 `hud_applicable == false` 时免检。
  5. **强制覆盖规则**：主视线与净通道探测必须覆盖 AI 新增的全部 `editable` 图元。
- **细粒度打分公式（`score_formula`，0 到 20 分）**：
  以 UE `score_gameplay_qa` 的 `s_tactics`（`8 + 6 + 6 = 20` 分）为基准，叠加 HUD 违规扣分修正：
  - **情形 A（含战术掩体场景，`cover_count > 0`）**：
    - 掩体高度（`0.75 m` 到 `1.65 m`）合规分（上限 `8.0` 分）：`s_cov_h = round((cover_height_ok_count / cover_count) * 8.0, 2)`；
    - 掩体净通道（`>= 1.2 m`）合规分（上限 `6.0` 分）：`s_cov_aisle = round((cover_aisle_ok_count / cover_count) * 6.0, 2)`；
    - 出生点主视线畅通分（上限 `6.0` 分）：当 `sightline_total > 0` 时 `s_sight = round((sightline_clear / sightline_total) * 6.0, 2)`（无显式视线探针但出生点与掩体均存在时记 `3.0` 分，否则 `0.0` 分）；
    - 基础分 `s_base = s_cov_h + s_cov_aisle + s_sight`（最高 `20.0` 分）。
  - **情形 B（无掩体纯建筑/园林场景，场景规格未定义 `cover` 且 `cover_count == 0`）**：
    - 核心对景与主视线畅通分（上限 `12.0` 分）：`s_sight = round((sightline_clear / max(1, sightline_total)) * 12.0, 2)`；
    - 游廊/主通道最小净宽（`>= 1.2 m`）分（上限 `8.0` 分）：`s_aisle = round(min(1.0, max(0.0, min_lane_width_m / 1.2)) * 8.0, 2)`；
    - 基础分 `s_base = s_sight + s_aisle`（最高 `20.0` 分）。
  - **HUD 违规扣分项 `p_hud`**：
    - 当 `hud_applicable == false` 时，`p_hud = 0.0`；
    - 当 `hud_applicable == true` 时，`p_hud = min(6.0, (clipped_panel_count + overlapping_pair_count) * 3.0)`（每处裁切或每对重叠扣 `3.0` 分，最多扣 `6.0` 分）。
  - **单项得分**：`score = max(0.0, min(20.0, round(s_base - p_hud, 2)))`。

---

## 5. 统一精修命令行契约（`cli_subcommands`）

统一命令行入口格式为：

```text
gah refine <子命令> --engine ue|godot [子命令参数]
```

8 个标准子命令按固定顺序定义如下；其中后 3 个资产检索与替换子命令显式绑定引擎能力声明 `"requires_capability": "asset_catalog"`（当目标引擎包的 `capabilities()` 未声明 `"asset_catalog"` 时，CLI 与 Tool Search 自动隐藏或返回明确的能力不支持提示，核心层禁止编写 `if engine == "ue"` 硬编码分支）：

| 序号 | 子命令名称 | `requires_capability` | 功能契约说明 | 双引擎既有实现来源 |
| :---: | :--- | :--- | :--- | :--- |
| 1 | `lock-snapshot` | `null` | 采集当前关卡或白模场景的结构图元几何快照，输出统一米制的三级结构锁基线清单。 | UE：`Scripts/ue_refine_cli.py` 的 `lock-snapshot`（`build_ue_lock_snapshot_script`、`create_lock_manifest`）；Godot：`Scripts/harness_preflight.py` 的 `sync-handoff`（`extract_tscn_structural_nodes`、`build_locked_refinement_handoff`） |
| 2 | `verify-lock` | `null` | 比对精修后场景与锁定基线清单，按第 2.2 节容差输出 `locked_mutation_rate_pct`（仅 `locked`）与 `protected_preserved_rate_pct`。 | UE：`Scripts/ue_refine_cli.py` 的 `verify-lock`（`verify_structure_lock`）；Godot：`Scripts/harness_preflight.py` 的 `refine-audit`（`audit_locked_geometry_invariants`） |
| 3 | `sync-from-engine` | `null` | 从运行中引擎或场景文件反向读取节点树并转换为统一 Scene IR，计算与画板/基线的结构化 Diff 及锁冲突标记。 | UE：`ue_harness/workbench/level_sync.py`（`sync_studio_from_runtime`、`reconstruct_sketch_from_actors`、`compute_sketch_diff`）；Godot：`godot_harness/studio/level_sync.py`（`probe_godot_scene`、`filter_composite_child_nodes`）与 `Scripts/harness_preflight.py` 的 `sync-handoff` |
| 4 | `apply-lookdev` | `null` | 在严守 `locked` 几何零篡改的前提下，应用或导出主题程序化材质/Shader、受控环境光与分层冷暖局部灯光。 | UE：`Scripts/ue_refine_cli.py` 的 `apply-lookdev`（`build_ue_lookdev_refine_script`）；Godot：`Scripts/harness_preflight.py` 的 `lookdev-export`（`build_lookdev_bundle`） |
| 5 | `qa-audit` | `null` | 在包含全部新增 `editable` 图元的完整场景上执行 5 项精修清单取证，同时输出每项硬性通过判定与 `0` 到 `20` 分得分。 | UE：`Scripts/ue_refine_cli.py` 的 `qa-audit`（`build_ue_gameplay_qa_script`、`score_gameplay_qa`）；Godot：`Scripts/harness_preflight.py` 的 `refine-audit` 与 `audit-project`（`evaluate_refinement_checklist`、`audit_tscn_lookdev_quality`、`audit_hud_gdscript`） |
| 6 | `index-assets` | `"asset_catalog"` | 扫描引擎资产库，读取网格包围盒尺寸、偏心枢轴底面偏移与材质槽数，输出本地缓存资产目录 JSON。 | UE：`Scripts/ue_refine_cli.py` 的 `index-assets`（`ue_harness/workbench/asset_catalog.py` 的 `build_ue_asset_scan_script`、`create_asset_catalog`） |
| 7 | `search-assets` | `"asset_catalog"` | 基于中英双语美术同义词簇（语义权重 `0.72`）与三维包围盒体积及长宽比相似度（尺寸权重 `0.28`）离线检索候选资产并预览贴地变换。 | UE：`Scripts/ue_refine_cli.py` 的 `search-assets`（`asset_catalog.py` 的 `search_asset_catalog`、`compute_fit_transform`） |
| 8 | `replace-assets` | `"asset_catalog"` | 按偏心枢轴补偿将 `protected` 白模零悬空贴地替换为高置信度真实资产（原白模退为无碰撞隐藏锚点代理，拒绝替换任何 `locked` 图元）。 | UE：`Scripts/ue_refine_cli.py` 的 `replace-assets`（`asset_catalog.py` 的 `plan_asset_replacements`、`build_ue_asset_replace_script`） |

---

## 6. 旧名兼容别名（`legacy_aliases`）摘要

为支持旧实验报告转换与跨版本对照，`refine_protocol_v1.json` 的 `legacy_aliases` 固定收录以下 7 项核心指标与清单条目别名映射（完整的双引擎旧 JSON 字段级映射、单位换算与 `N/A` 缺失处理规则见同目录 `docs/specs/legacy_metric_map.md`）：

| 旧名称（来自旧仓库代码与报告） | 来源引擎 | v1 统一名称 |
| :--- | :--- | :--- |
| `locked_violation_rate_pct` | UE5 | `locked_mutation_rate_pct` |
| `lighting_exposure` | UE5 | `lighting_atmosphere` |
| `atmosphere_lighting` | Godot | `lighting_atmosphere` |
| `prop_grounding` | UE5 | `props_detail` |
| `tactical_props_detail` | Godot | `props_detail` |
| `gameplay_tactics` | UE5 | `gameplay_sightlines_hud` |
| `gameplay_sightlines_and_hud` | Godot | `gameplay_sightlines_hud` |
