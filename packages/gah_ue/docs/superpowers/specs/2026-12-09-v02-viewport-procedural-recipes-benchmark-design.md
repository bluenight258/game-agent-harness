# UE5 Agent Harness v0.2 — 视口视觉自检闭环、程序化白盒几何、零插件深度配方与实机评测基准设计文档

- **日期**：2026-12-09
- **状态**：`/goal` 自主执行中
- **基线提交**：`6047c28`（`bluenight258/ue5-agent-harness`）

## 1. 硬不变量（严禁破坏）
1. `src/ue_harness/mcp_host/tool_search.py` 的 4 元工具英文 Schema（`289` tokens / `1,156` chars vs 50 扁平工具 `3,586` tokens / `14,343` chars，节省 `91.94%`）**保持零改动**。
2. `evals/results/ablation_results.json`、`evals/results/ablation_report.md`、`src/ue_harness/evals/report_generator.py` 与 `HOST_PYTHON_EXE` / `start_workbench.bat` **保持零改动**；`test_self_checks_pass_on_repo` 与 `test_isolated_ablation_preserves_repo_baseline` 必须 100% 通过。
3. `STUDIO_LIMITS` 保持原有 15 键与数值不变（`max_actors = 200`、`max_floors = 8`、`max_chat_sketches = 2` 等）。
4. 前端严格纯离线零 CDN、零 `innerHTML`/`outerHTML`/`insertAdjacentHTML`/`document.write` 字面量、零内联 `<script>`、零 `window.prompt`/`window.confirm`、零新增 `backdrop-filter`（保持 QtWebEngineView D3D11 防闪烁）、零裸半角波浪号。
5. 实机 UE 5.8.4 测试均在隔离坐标偏移执行并自动清理恢复基线 Actor 数，**绝不保存 `Lvl_NeonRange.umap`**。

## 2. 模块一：程序化白盒几何升级（`studio_geometry.py` + `studio.py` + `studio.js`）
- **新增 2 类原生图元**：
  - `kind: "stair"`（可走楼梯）：支持 `style = "straight" | "spiral"`、`width_cm`、`depth_cm`、`height_cm`（缺省自动跟随所在楼层层高）、`steps`（`4–16`，自动按 `round(h/30)` 裁剪适配预算）、`angle_deg`、`clockwise`、`has_railing`；生成逐级抬升的 `StaticMeshActor` 踏步与中心立柱/侧栏，挂载 `UEH_Stair` 标签；ASCII 符号 **`^`**。
  - `kind: "opening"`（楼板开洞 / 楼梯井 / 中庭天井）：矩形开洞 `(x, y, width_cm, depth_cm)`、`has_railing`（默认 `True`）、`open_side`（`"none" | "south" | "north" | "east" | "west"`，预留楼梯上口通道）；楼板编译采用**确定性 2D AABB 断头台递归裁剪**将整块楼板拆分为零重叠矩形片（过滤 `< 15 cm` 极细碎片），无需布尔插件即可真正打通上下楼层；ASCII 符号 **`X`**。
- **可选智能语义几何开关**：`sketch_blockout` 新增 `smart_custom_geometry: bool`（**默认 `False`**，100% 兼容既有单块占位单测）；开启后对 `custom` 图元按名称关键词（旋转楼梯 / 楼梯 / 楼梯井 / 天窗 / 战术台 / 控制台 / 拱门 / 反应堆等）自动展开为多部件白盒轮廓，未命中时回退为单块带标签占位立方体。
- **第 5 套内置示例草图**：`triplex_atrium_citadel`（三层复式：`B1` `-320..0 cm`、`1F` `0..360 cm`、`2F` `360..700 cm`，含真 `stair`、`opening` 楼梯井/中庭开洞与 `@` 自定义语义元素）。

## 3. 模块二：4 套零插件 UE5 深度原生配方（`studio_recipes.py`）
在不依赖任何第三方 C++ 插件的前提下，将 `RECIPE_DEFINITIONS` 从 5 套扩展至 **9 套**（均走 Base64-JSON 注入、现代 `EditorActorSubsystem`、L1 AST 校验与三重幂等标签）：
1. `geometry_sculpt_pack`：参数化拱门 / 镂空窗框 / 柱廊 / 宏伟楼梯；优先探测 UE 5.8 内置 `GeometryScript`，未启用时自动回退至多部件 `StaticMeshActor` 组合体。
2. `atmosphere_postprocess_rig`：Lumen 氛围天光 + 体积雾 + `PostProcessVolume` 调色套件（4 套预设：`cyber_neon_night` / `golden_hour_desert` / `overcast_tactical` / `arctic_lab_day`）。
3. `camera_sequencer_rig`：多角度 `CineCameraActor` 轨道机位阵列 + 可选 `/Game/` `LevelSequence` 环绕运镜资产（受既有 `/Game/` 覆写保护锁与 L2A PIE 存盘门禁约束，无插件时自动降级仅生成机位阵列）。
4. `collision_lod_audit`：**纯只读**关卡体检审计脚本（缺失网格、零缩放、命名规范、超高亮度灯光、Studio 分组统计与 `0–100` 健康评分）。

## 4. 模块三：UE5 视口自动截图 & AI 视觉自检闭环（`viewport_capture.py` + `server.py` + `studio.js` + `llm_client.py`）
- 新增 `POST /api/workbench/studio/capture-viewport` 路由，支持 4 种视角（`current` / `iso_overview` / `topdown_check` / `entry_pov`）：
  - **`ue5_live` 模式**：通过 `UnrealEditorSubsystem` 设相机并调用 `AutomationLibrary.take_high_res_screenshot`（轮询落盘 + 自动恢复原相机）；若窗口最小化/离屏超时未产出，自动降级为瞬态 `SceneCapture2D` + `TextureRenderTarget2D` 同步导出（`finally:` 内立即销毁临时对象确保零残留）。
  - **`sim` 模式**：纯 Python（可选 Pillow 增强标签）渲染带深度排序的 3D 投影白盒预览 PNG，明确标注 `SIM PREVIEW`，无 UE5 也可跑通完整闭环。
- 截图直接存入 `StudioStore`（复用 PNG 头/体积校验、路径防穿越与 LRU 淘汰，标记 `source: "viewport"`）。
- 前端新增「截 UE5 视口」按钮、视角下拉、`直出后自动截视口` 勾选、缩略图预览卡（点击进灯箱放大）及一键 **「对比草图发起 AI 视觉自检」**（同时挂载草图/宫格 PNG + 视口 PNG 共 2 张附件，正好契合 `max_chat_sketches = 2`），`MockDemoProvider` 同步支持 `visual_review` 双图自检回复。

## 5. 模块四：真实 UE 5.8 端到端实机评测基准（`live_ue_benchmark.py`）
- 独立于锁定消融基线，输出至 `evals/results/live_benchmark_report.{json,md}`。
- 包含 **6 道实机端到端任务**（`LT-01` 探活与基线、`LT-02` 三层复式+楼梯递增+开洞无遮挡校验、`LT-03` 单层三重标签隔离防误删、`LT-04` L1 AST + L2A PIE 安全拦截、`LT-05` 氛围/机位/只读体检配方往返、`LT-06` 真实视口截图 PNG 魔数与非黑亮度校验）。
- 支持 `--mode sim`（离线 CI 确定性单测）与 `--mode live`（真实 UE 5.8.4），并接入 `GET/POST /api/workbench/live-benchmark` 与「消融与论文」仪表盘展示卡。

## 6. 模块五：双语 README、闭环动图与 GitHub 仓库曝光升级
- 新增 `README_EN.md` 并与 `README.md` 顶部互链。
- 基于真实截图用 Pillow 生成轻量离线闭环演示动图 `docs/assets/studio_workflow_demo.gif`。
- 推送 GitHub `main` 并配置仓库 Topics 标签。
