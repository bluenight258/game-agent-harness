# UE5 Agent Harness「结构约束锁定 → AI 受控精修与自动验证」设计规格（方案 A）

- **日期**：2026-12-10
- **定位升级**：从“AI 看懂人类手绘线稿”正式升级为 **「人定结构约束（`locked / protected / editable`）→ AI 在锁定结构上执行可测 5 项精修 → 自动验证零破坏结构且达标」**。
- **核心硬约束**：不修改既有 `STUDIO_LIMITS`（15 项）与 `RECIPE_DEFINITIONS`（9 套），不修改锁定论文消融文件，严禁使用废弃 `EditorLevelLibrary`，绝不调用 `.umap` 写盘。

## 1. 三级结构锁与防篡改核验器（`src/ue_harness/workbench/structure_lock.py`）
- **双源统一入锁**：支持（1）工坊草图直出白盒（按 `UEH_Kind_*` 标签分类）与（2）UE 引擎内人工原生摆白模经 `level_sync` 同步打锁（按标签或名称/包围盒尺寸自动分级，支持显式覆盖）。
- **三级权限模型**：
  - **`locked`**（墙体 `wall`、楼板 `floor`、门窗框 `door_frame/window_frame`、楼梯 `stair`、楼板开洞护栏 `opening_railing`）：**位置漂移 `<= 2.0 cm`、旋转漂移 `<= 1.0°`、包围盒尺寸漂移 `<= 2.0 cm`、存在性 `100%`**；允许更换材质与光照表现，严禁删除/移动/缩放。
  - **`protected`**（掩体 `cover`、语义占位 `custom`）：允许原地细化替换或增加子构件，要求包围盒中心水平漂移 `<= 25.0 cm`、高度偏差 `<= 25%` 且不得侵入门洞/楼梯通道净空。
  - **`editable`**（灯光 `light`、装饰道具 `prop_detail`、氛围/后处理 `atmos/pp`、出生点微调）：AI 自由增删与精修。
- **核心输出指标**：
  - `locked_violation_rate`（锁定几何篡改率 = 违规或缺失 `locked` 数 / 总 `locked` 数，目标 `0.0%`）；
  - `layout_rmse_cm` & `layout_max_drift_cm`（全结构相对参考基准的布局还原误差，单位 `cm`）；
  - `protected_preserved_rate`（受保护掩体/语义元素原地保留与细化率）。

## 2. 零外部资产 UE 5.8 程序化 Lookdev 材质与语义道具精修库（`src/ue_harness/workbench/ue_lookdev.py`）
- **打破“白盒锚定”**：借鉴 `godot_agent_harness` v2 `lookdev.py`，使用 UE 5.8 原生 `MaterialEditingLibrary` + 世界空间三平面 HLSL（`MaterialExpressionCustom` + `WorldPosition` + `PixelNormalWS`；若 `Custom` 节点编译受限则自动降级原生世界坐标程序化节点 / `MaterialInstanceDynamic`），零外部贴图依赖，在 `/Game/UEH_Lookdev/` 内存态创建（不落盘 `.uasset`，支持幂等复用）：
  1. `M_UEH_TacticalFloor`：世界坐标 200 cm 主网格 + 50 cm 次网格 + 棋盘微色差 + 金属度/粗糙度反差（网格线 `Roughness=0.18`，砖面 `0.62`）；
  2. `M_UEH_IndustrialWall`：世界法线免 UV 自适应护墙板（下部 `Z_local < 130 cm` 暗金属护墙板 + 竖向加强筋，上部哑光拼接面板 + 水平微发光饰槽）；
  3. `M_UEH_ConcreteBunker`：三平面风化混凝土颗粒 + 模板拼缝 + 边角磨白与高粗糙度对比；
  4. `M_UEH_SandbagWeave`：战术编织纹理 + 层叠阴影条纹；
  5. `M_UEH_EmissiveTrim`：可控 HDR 自发光装饰条/全息投影核心材质。
- **语义道具原地细化（`refine_semantic_props`）**：针对 `全息战术台`、`补给终端`、`屋顶通信塔底座` 等语义占位，在原包围盒内生成多层底座、屏幕/全息发射环、警示灯柱等贴地复合细部，严禁悬空与穿墙。
- **分层氛围布光（`apply_refined_lighting`）**：冷暖主辅点光源 + 方向天光/曝光校准（防止纯黑或惨白过曝）。

## 3. 固定 5 项可测精修与玩法体检器（`src/ue_harness/workbench/gameplay_qa.py`）
单次 UE 5.8 实机只读探针返回 `0–100` 量化得分与逐项通过明细：
1. **Lookdev 材质品质（20 分）**：非默认灰白材质覆盖率 `>= 80%`、程序化/多参数材质种类 `>= 3`、存在自发光焦点；
2. **布光与视口亮度层次（20 分）**：有效灯光数 `>= 3`、实机抓图 `luma_mean ∈ [28, 175]` 且 `luma_std >= 22`；
3. **道具贴地与零穿模（20 分）**：新增/细化道具底面贴地误差 `<= 5 cm`、零重复重影 Actor、不侵入门洞与楼梯净空；
4. **碰撞与导航物理射线通行（20 分）**：前立面门洞、左右窗洞、2F 瞭望窗、2F 楼梯井开洞、楼梯 10 级单调递增全部实机 `line_trace_single` 通过；
5. **玩法空间体验检查（20 分）**：掩体有效高度落在 `90–150 cm` 战术掩护带、L 形沙袋与 6 边形掩体堡凹角空透、掩体与墙体间通道净宽 `>= 100 cm`、PlayerStart 前向 250 cm 视线无死堵。

## 4. 一键低开销 CLI（`scripts/ue_refine_cli.py`）与 Studio 接力升级
- 提供 4 个标准子命令供 Agent 零样板调用：`lock-snapshot`、`apply-lookdev`、`verify-lock`、`qa-audit`；
- 升级 `studio.py` 的接力上下文提示词模板，自动附带 `locked / protected / editable` 三级约束声明与 5 项精修清单。

## 5. UE 5.8.4 实机四输入源受控盲测实验
- 4 个同模型独立子代理在 `HarnessSandbox` 的 4 个并排隔离区（`Y = 6000 / 10500 / 15000 / 19500`，间隔 45 米，不保存 `.umap`）完成同一「两层复式战术指挥馆精修」任务：
  - **(a) 纯文字**：仅给自然语言关卡需求，无草图无白模无精修工具；
  - **(b) 手绘草图 PNG + 文字**：提供 1200×800 俯视手绘草图 PNG（无精确坐标表）+ 文字需求，实测 VLM 读线稿的几何漂移；
  - **(c) 画板结构图元白盒（`locked`）→ AI 受控精修**：通过 Harness 确定性直出白盒并打三级锁，AI 调用 Lookdev / 道具 / 布光精修并过 `verify-lock` + `qa-audit`；
  - **(d) UE 引擎内人工白模 → `level_sync` 同步打 `locked` 锁 → AI 受控精修**：先在 UE 场景中放好原生非 Harness 静态白模（模拟关卡设计师用 UE Modeling Mode 摆好），经 `level_sync` 回读打三级锁，再交 AI 在锁定结构上精修并验算零篡改。
- 统一由第三方独立裁判测量：**布局还原误差（cm）**、**锁定几何篡改率（%）**、**5 项精修 QA 得分**、**多角度实机对比截图**、**耗时与自写代码行数**。
