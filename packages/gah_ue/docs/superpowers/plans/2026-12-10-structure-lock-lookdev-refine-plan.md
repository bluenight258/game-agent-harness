# 实施计划：UE5 结构锁 + 程序化 Lookdev 精修闭环 + 四输入源实机实验

## Task 1：UE 5.8.4 实机材质 Spike 验证
- 编写 `scratch/spike_ue5_lookdev_mat.py` 在实时 UE 5.8.4 上验证 `MaterialEditingLibrary` + `MaterialExpressionCustom` 世界空间三平面 HLSL（`WorldPosition` / `PixelNormalWS`）编译与赋给 `StaticMeshActor` / `DynamicMeshActor` 的实机效果（不写盘）。

## Task 2：实现 `src/ue_harness/workbench/structure_lock.py`
- 实现 `LOCK_TIERS = ("locked", "protected", "editable")`、`classify_actor_lock_tier`、`build_ue_lock_snapshot_script`、`create_lock_manifest`、`verify_structure_lock`、`compute_layout_error_against_reference`。
- 完整支持「工坊标签白模」与「UE 引擎原生无标签白模（经 `level_sync` / 区域扫描打锁）」两种入口。
- 所有写入/读取脚本通过 `SchemaValidator` L1 AST 检验且零 `EditorLevelLibrary`。

## Task 3：实现 `src/ue_harness/workbench/ue_lookdev.py`
- 实现 5 套零外部贴图 UE 5.8 程序化材质生成器（`M_UEH_TacticalFloor`、`M_UEH_IndustrialWall`、`M_UEH_ConcreteBunker`、`M_UEH_SandbagWeave`、`M_UEH_EmissiveTrim`），支持 `MaterialExpressionCustom` 世界空间 HLSL 主路径与原生节点/MID 自动降级，严禁保存 `.uasset`。
- 实现 `build_lookdev_refine_script`（按语义自动给锁定建筑赋程序化材质、原地细化 `protected` 语义道具、补齐分层冷暖照明与后处理曝光校准，且绝不移动任何 `locked` 几何）。

## Task 4：实现 `src/ue_harness/workbench/gameplay_qa.py` + `scripts/ue_refine_cli.py` + `studio.py` 接力升级
- 实现 `build_ue_gameplay_qa_script` 与 `score_gameplay_qa`（5 项固定 0–100 分体检：材质品质、布光亮度、贴地与零穿模、物理射线通行、掩体高度/通道净宽/视线玩法检查）。
- 实现一站式 CLI `scripts/ue_refine_cli.py`（`lock-snapshot` / `apply-lookdev` / `verify-lock` / `qa-audit`）。
- 升级 `studio.py` `handoff` 提示词段落注入三级结构锁与 5 项精修清单（不改动 `STUDIO_LIMITS` 15 项与 `RECIPE_DEFINITIONS` 9 套）。
- 编写 `tests/workbench/test_workbench_structure_lock_lookdev.py` 并跑通全部工作台单测回归（`-W error`）。

## Task 5：UE 5.8.4 实机四输入源 `(a)/(b)/(c)/(d)` 受控对比实验
- 先用干净画布为 `(b)` 组生成真实的 `1200×800` 手绘风俯视草图 PNG（含图例与语义字标，无精确坐标表），并在 Zone D 预置模拟关卡设计师在 UE 内手动摆好的原生无标签白模。
- 依次派发 4 个同模型独立子代理分别在 `Y = 6000 / 10500 / 15000 / 19500` 完成建造/精修。
- 运行统一第三方实机裁判抓取 4 组布局误差、锁定篡改率、5 项 QA 得分与多角度实机对比图，产出论文级实证报告 `four_input_ab_report.md`。
