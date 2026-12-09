# 双引擎精修旧指标与旧命令对照表（`legacy_metric_map`）

- **配套协议规范**：`docs/specs/refine_protocol_v1.md`（机器可读文件：`packages/gah_core/src/gah_core/protocol/refine_protocol_v1.json`）
- **覆盖旧基线来源**：
  - UE5 旧基线（冻结 tag `v0.5.0`）：`packages/gah_ue/src/ue_harness/workbench/structure_lock.py`、`gameplay_qa.py`、`asset_catalog.py`、`Scripts/ue_refine_cli.py`，以及 `packages/gah_ue/evals/results/ue5_four_input_modality_ablation.json`
  - Godot 旧基线（冻结 tag `v0.5.1-modality-multirun`）：`packages/gah_godot/src/godot_harness/studio/refinement.py`、`lookdev.py`、`hud_audit.py`、`Scripts/harness_preflight.py`，以及 `packages/gah_godot/evals/results/modality_ablation_summary.json`、`courtyard_ablation_summary.json`、`modality_multirun_summary.json`

---

## 1. 旧报告兼容与 `N/A` 硬性转换原则

根据总体设计规范（`docs/superpowers/specs/2026-12-10-unified-harness-design.md` 第 2.2 节与第 7.2 节）：

1. **旧仓库与历史报告只读冻结**：绝不回写或篡改 `ue5_agent_harness` 与 `godot_agent_harness` 两个旧仓库中的任何 JSON、Markdown 报告或消融基线文件；新仓库内已导入的旧基线结果文件同样保留原貌用于回归校验。
2. **仅允许确定性等价转换**：只有当旧 JSON 中存在语义完全对应、或仅差确定性单位系数（例如厘米除以 `100.0` 转为米）的原始字段时，转换器才可映射并填充新字段。
3. **推不出的字段一律记为 `N/A`（严禁估算或凑数）**：
   - 凡旧 JSON 中未采集、维度缺失（如仅有二维水平误差而无三维高度误差或包围盒尺寸）、或判据粒度不足（如仅有布尔通过值而无 0 到 20 分连续分项）导致无法确定性导出的新协议字段，在 Markdown 对比表中**一律记为 `N/A`**（在转换后的 JSON 结构中记为 `"N/A"` 或 `null` 并附 `"missing_reason"`），严禁插值、按布尔值乘满分估算或回填默认值。
4. **条件 (c) 与 (d) 的先验标注补齐**：在将旧报告中的条件 `(c)`（结构图元）与条件 `(d)`（引擎白模同步）转换到新口径表格时，其布局还原类指标必须统一补标**“由输入保证”**（`"guaranteed_by_input": true`）。

---

## 2. 核心别名精确映射表（对应 `refine_protocol_v1.json` 的 `legacy_aliases`）

| 旧字段 / 旧条目 ID | 所属引擎与代码出处 | v1 统一名称 | 类别 |
| :--- | :--- | :--- | :--- |
| `locked_violation_rate_pct` | UE `structure_lock.py::verify_structure_lock` | `locked_mutation_rate_pct` | 几何锁定指标 |
| `lighting_exposure` | UE `gameplay_qa.py::score_gameplay_qa`（`breakdown.lighting_exposure`） | `lighting_atmosphere` | 5 项清单条目 ID |
| `atmosphere_lighting` | Godot `refinement.py::REFINEMENT_CHECKLIST_ITEMS[1]` | `lighting_atmosphere` | 5 项清单条目 ID |
| `prop_grounding` | UE `gameplay_qa.py::score_gameplay_qa`（`breakdown.prop_grounding`） | `props_detail` | 5 项清单条目 ID |
| `tactical_props_detail` | Godot `refinement.py::REFINEMENT_CHECKLIST_ITEMS[2]` | `props_detail` | 5 项清单条目 ID |
| `gameplay_tactics` | UE `gameplay_qa.py::score_gameplay_qa`（`breakdown.gameplay_tactics`） | `gameplay_sightlines_hud` | 5 项清单条目 ID |
| `gameplay_sightlines_and_hud` | Godot `refinement.py::REFINEMENT_CHECKLIST_ITEMS[4]` | `gameplay_sightlines_hud` | 5 项清单条目 ID |

（注：`lookdev_materials` 与 `collision_navigation` 在 UE 和 Godot 旧代码中原本即同名，v1 原名保留。）

---

## 3. 锁定审计与几何还原字段全量对照表

### 3.1 结构锁容差与锁定审计字段对照

| 概念 | UE5 旧字段（`structure_lock.py` / `lock_verify`） | Godot 旧字段（`refinement.py` / `locked_invariants`） | v1 统一字段 | 转换与口径差异说明 |
| :--- | :--- | :--- | :--- | :--- |
| `locked` 位置容差 | `locked_pos_cm`（`2.0` cm） | `pos_tol_m`（`0.02` m） | `locked_pos_m`（`0.02` m） | 数值等价（`2.0 / 100 == 0.02`）。 |
| `locked` 旋转容差 | `locked_rot_deg`（`1.0` deg） | `rot_tol_deg`（`1.0` deg） | `locked_rot_deg`（`1.0` deg） | 数值完全一致。 |
| `locked` 尺寸容差 | `locked_extent_cm`（半尺寸 `2.5` cm，对应全尺寸 `0.05` m） | `size_tol_m`（全尺寸 `0.02` m） | `locked_extent_m`（全尺寸 `0.02` m） | v1 取较严值 `0.02 m`。旧 UE 报告在原 `2.5 cm` 半尺寸下若漂移为 `0.0 cm`（如 D 组 `locked_max_drift_cm == 0.0`），可直接对上；若存在非零边界漂移则需注明旧容差口径或重新裁判。 |
| `protected` 位置容差 | `protected_pos_cm`（`25.0` cm） | 无独立字段（旧版混入 `pos_tol_m = 0.02`） | `protected_pos_m`（`0.25` m） | 沿用 UE 定义并由厘米换算为米。 |
| `protected` 高度相对容差 | `protected_height_rel`（`0.25`） | 无独立字段 | `protected_height_rel`（`0.25`） | 沿用 UE 定义（`25%`）。 |
| 锁定结构改动比例 | `locked_violation_rate_pct` | `locked_mutation_rate_pct`（多轮汇总亦出现于顶层） | `locked_mutation_rate_pct` | **关键分母差异**：UE 旧版与 v1 新口径均**只统计 `lock == "locked"`**；Godot 旧版 `audit_locked_geometry_invariants` 将 `locked` 与 `protected` 合并计入分母（如赛博金库 19、听雨轩 18）。直接转换旧 Godot JSON 时须加注“旧分母含 `protected`”；对旧 `.tscn` 场景重跑 v1 裁判可得出精确的新口径数字。 |
| 锁定图元总数 | `locked_total`（只含 `locked`） | `locked_total`（含 `locked + protected`） | `locked_total`（只含 `locked`） | 若仅转换旧 Godot 报告文本而不重读 `.tscn` 锁级别元数据，纯 `locked` 分母无法单凭汇总数拆分，须重读场景规格或标注旧口径分母。 |
| 被篡改的 `locked` 数 | 包含在 `locked_violated_count` 与 `locked_violations` 列表中 | `locked_mutated`（`modality_multirun_summary.json` 中亦作 `locked_mutated_count`） | `locked_mutated` | UE 旧 JSON 可从 `locked_violations` 列表中统计 `reason != "MISSING_LOCKED_ACTOR"` 的条数得到 `locked_mutated`；若旧摘要（如 `zone_e_asset_replace_verification.verify_lock`）未附 `locked_violations` 明细且 `locked_violation_rate_pct == 0.0`，则确定为 `0`，否则若违规率非零且无明细则记 `N/A`。 |
| 被删除的 `locked` 数 | `locked_violations` 中 `reason == "MISSING_LOCKED_ACTOR"` 的条数 | `locked_deleted`（多轮汇总 JSON 未单独落盘该键） | `locked_deleted` | UE 按 `MISSING_LOCKED_ACTOR` 精确计数；Godot 单轮 `locked_invariants.locked_deleted` 直接映射，多轮汇总 `modality_multirun_summary.json` 若仅有 `locked_mutated_count == 0` 且 `locked_mutation_rate_pct == 0.0` 可确定为 `0`，非零且缺明细时记 `N/A`。 |
| `protected` 保持率与计数 | `protected_preserved_rate_pct`、`protected_preserved`、`protected_total` | 无（旧版未单独统计 `protected`） | `protected_preserved_rate_pct`、`protected_preserved`、`protected_total` | UE 直接映射；旧 Godot 报告未拆分 `protected` 统计，在不重跑 `.tscn` 裁判的纯 JSON 转换中一律记为 **`N/A`**。 |
| 锁定节点漂移均方根/最大漂移 | `locked_pos_rmse_cm`、`locked_max_drift_cm` | `violations[*].pos_err_m`（未篡改节点未汇总漂移 RMSE） | 辅助诊断字段（厘米除以 `100.0` 转米） | UE 旧字段除以 `100.0` 转为米；Godot 旧 JSON 无全量未违规节点漂移 RMSE，对应辅助字段记 `N/A`。 |

### 3.2 布局还原与真值偏离字段对照（重点执行 `N/A` 规则）

| v1 统一指标名 | UE5 旧字段（`layout_error`） | Godot 旧字段（`layout_fidelity` / 多轮汇总） | 旧 JSON 转换规则与 `N/A` 判定 |
| :--- | :--- | :--- | :--- |
| `gt_deviation_rate_pct`（含 `deviated`、`total`） | 无对应字段 | `gt_deviation_rate_pct`、`gt_deviated_count` -> `deviated`、`gt_total_count` -> `total` | Godot 多轮汇总直接映射（旧单轮 `modality_ablation_summary.json` 若未落盘该键则记 `N/A`）；**UE 旧报告无该指标且旧 JSON 未保存全量三维包围盒与旋转与真值的一一对照，一律记为 `N/A`**。 |
| `position_rmse_m` | 无（注意 `layout_rmse_cm` 仅计算水平 `XY` 二维距离 `math.hypot(lx - ex, ly - ey)`，不含高度 `Z` 轴误差！） | `position_rmse_m` | Godot 直接映射；**UE 旧 `layout_rmse_cm` 缺少竖直轴误差分量，绝不能除以 100 冒充三维 `position_rmse_m`，转换旧 UE 报告时 `position_rmse_m` 一律记为 `N/A`**。 |
| `xz_rmse_m` | `layout_rmse_cm`（UE 水平面 `XY` 均方根误差，单位 cm） | `xz_rmse_m`（听雨轩与多轮汇总已含；早期赛博金库批次为 `null`） | UE 旧 `layout_rmse_cm / 100.0` 可精确折算为水平面误差米值（需附注基于旧 10 地标集合）；**Godot 旧 JSON 中 `xz_rmse_m` 为 `null` 的批次（如 `vault_r1_locked`）无法从三维 `position_rmse_m` 反推水平分量，必须保留为 `N/A`**。 |
| `mean_footprint_iou` | 无对应字段 | `mean_footprint_iou` | Godot 直接映射；**UE 旧 `layout_error` 仅记录地标二维距离 `error_xy_cm`，未记录实测包围盒投影面积交并比，一律记为 `N/A`**。 |
| `room_size_error_pct` | 无对应字段 | `room_size_error_pct`（单轮 `layout_fidelity` 中存在；多轮汇总 `modality_multirun_summary.json` 未单独落盘） | Godot 单轮报告直接映射，多轮汇总未落盘处记 `N/A`；**UE 旧报告未记录主房间外包络三轴误差，一律记为 `N/A`**。 |

---

## 4. 5 项精修清单结构与评分转换对照表

| 序号 | v1 统一条目 ID | UE5 旧条目（`qa_score.breakdown`） | Godot 旧条目（`refinement_checklist.items`） | 旧数据双轨字段转换与 `N/A` 规则 |
| :---: | :--- | :--- | :--- | :--- |
| 1 | `lookdev_materials` | `lookdev_materials`（`0.0` 到 `20.0` 分） | `lookdev_materials`（`passed: bool`、`detail: str`） | **旧 UE -> v1**：保留旧 `0` 到 `20` 原始分（标注旧公式口径）；单项硬性 `passed` 仅在 `qa_raw_summary` 与 `luma_combined` 原始取证字段齐全可确定性验算时给出，否则记 **`N/A`**。<br>**旧 Godot -> v1**：保留旧单项布尔 `passed`；因旧 JSON 未采集全部连续计分子项（如覆盖率浮点值、掩体合规比例等），**单项 `0` 到 `20` 细粒度分数与 `0` 到 `100` 总分一律记为 `N/A`**（严禁将 `passed == true` 乘以 `20` 伪造为 `20.0` 分，旧 `score_pct` 仅是 `passed_count / 5 * 100` 的通过项占比）。 |
| 2 | `lighting_atmosphere` | `lighting_exposure`（`0.0` 到 `20.0` 分） | `atmosphere_lighting`（`passed: bool`、`detail: str`） | 同上。此外 UE 旧报告未采集 Godot 专属 `ambient_light_energy`，Godot 旧 `refinement_checklist` 未纳入截图亮度区间（需结合同报告 `image.luma_mean` / `luma_std` 查看），跨版本对照时保留原判据注释，不强行改写历史通过结论。 |
| 3 | `props_detail` | `prop_grounding`（`0.0` 到 `20.0` 分） | `tactical_props_detail`（`passed: bool`、`detail: str`） | 同上。注意旧 UE 未统计 `prop_nodes_added`，旧 Godot `refinement_checklist` 未输出 `floating_prop_count` 与 `duplicate_overlap_count`，各自缺失的子计数记为 **`N/A`**。 |
| 4 | `collision_navigation` | `collision_navigation`（`0.0` 到 `20.0` 分） | `collision_navigation`（`passed: bool`、`detail: str`） | 同上。旧 UE 缺少 `collision_count` 汇总键、旧 Godot 缺少逐条射线通过数 `ray_passed` / `ray_total` 时，对应缺失子字段记为 **`N/A`**。 |
| 5 | `gameplay_sightlines_hud` | `gameplay_tactics`（`0.0` 到 `20.0` 分，旧净宽阈值为 `1.0 m`） | `gameplay_sightlines_and_hud`（`passed: bool`、`detail: str`，净宽阈值为 `1.2 m`） | 同上。注意旧 UE 掩体绕行探针使用的是 `100 cm`（`1.0 m`）而非 v1 升级后的 `1.2 m`：旧 UE JSON 只记录了 `1.0 m` 下的 `cover_aisle_ok_count`，**无法从旧 JSON 推算 `1.2 m` 阈值下的通过数**，在按新口径严格对账且未重跑实机射线前，须明确标注“旧 `1.0 m` 口径”或对 `1.2 m` 新阈值判定记 **`N/A`**。 |

---

## 5. 命令行脚本与子命令对照表

| 旧脚本与旧子命令 | 所属引擎 | v1 统一命令（`gah refine <子命令> --engine ue\|godot`） | 能力要求与归属说明 |
| :--- | :--- | :--- | :--- |
| `Scripts/ue_refine_cli.py lock-snapshot` | UE5 | `gah refine lock-snapshot --engine ue` | 核心统一子命令（无额外能力要求）。 |
| `Scripts/harness_preflight.py sync-handoff`（导出 `locked_baseline` 部分） | Godot | `gah refine lock-snapshot --engine godot` | 核心统一子命令（将旧 `sync-handoff` 的锁定基线快照职能拆入 `lock-snapshot`）。 |
| `Scripts/ue_refine_cli.py verify-lock` | UE5 | `gah refine verify-lock --engine ue` | 核心统一子命令。 |
| `Scripts/harness_preflight.py refine-audit`（前半 `locked_invariants` 核查） | Godot | `gah refine verify-lock --engine godot` | 核心统一子命令（将旧 `refine-audit` 中锁校验与 5 项清单审计解耦为 `verify-lock` 与 `qa-audit`）。 |
| 工作台运行时反向同步接口（`ue_harness/workbench/level_sync.py`、`godot_harness/studio/level_sync.py`）与 `Scripts/harness_preflight.py sync-handoff` | UE5 / Godot | `gah refine sync-from-engine --engine ue\|godot` | 核心统一子命令（补齐旧 CLI 缺少独立双向同步与 IR Diff 子命令的缺口）。 |
| `Scripts/ue_refine_cli.py apply-lookdev` | UE5 | `gah refine apply-lookdev --engine ue` | 核心统一子命令。 |
| `Scripts/harness_preflight.py lookdev-export` | Godot | `gah refine apply-lookdev --engine godot` | 核心统一子命令。 |
| `Scripts/ue_refine_cli.py qa-audit` | UE5 | `gah refine qa-audit --engine ue` | 核心统一子命令。 |
| `Scripts/harness_preflight.py refine-audit`（后半 `refinement_checklist` 审计） | Godot | `gah refine qa-audit --engine godot` | 核心统一子命令。 |
| `Scripts/ue_refine_cli.py index-assets` | UE5 | `gah refine index-assets --engine ue` | 核心统一子命令，要求引擎声明 `requires_capability: "asset_catalog"`。 |
| `Scripts/ue_refine_cli.py search-assets` | UE5 | `gah refine search-assets --engine ue` | 核心统一子命令，要求引擎声明 `requires_capability: "asset_catalog"`。 |
| `Scripts/ue_refine_cli.py replace-assets` | UE5 | `gah refine replace-assets --engine ue` | 核心统一子命令，要求引擎声明 `requires_capability: "asset_catalog"`。 |
| `Scripts/harness_preflight.py blockout-qa` | Godot | **不进入 `gah refine`**（保留在 `packages/gah_godot` 引擎包内） | 设计文档第 12.6 节明确：Sim 紧凑白盒一键构建加双图预检属 Godot 专属工作流脚本，留在引擎包。 |
| `Scripts/harness_preflight.py audit-project` | Godot | **不进入 `gah refine`**（保留在 `packages/gah_godot` 引擎包内；其中 HUD 与 Lookdev 取证函数供 Godot 的 `checklist_evidence()` 调用） | 设计文档第 12.6 节明确：全工程 `.gd` 废弃 Godot 3 语法与 `.tscn` `load_steps` 完整性静态体检属 Godot 引擎包专属能力。 |
