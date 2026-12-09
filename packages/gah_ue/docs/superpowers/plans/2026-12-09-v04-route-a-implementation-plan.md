# UE5 Agent Harness v0.4.0（路线 A）实施计划

> **For agentic workers:** 按任务顺序严格推进，遵循 TDD 与验证门禁，每阶段执行测试并通过终审后再交付。

**Goal:** 为 UE5 Agent Harness 实现 `v0.4.0` 路线 A：UE5 双向同步回读与 Diff、墙体 `GeometryScript` 布尔门窗与自由曲线挤压弧形墙、纯离线 Canvas 2D 软件 3D 实时交互预览、UE5 内存级语义白盒着色，以及扩展至 10 项的实机评测基准（`LT-01..LT-10`）。

**Architecture:** 后端在既有 `studio.py` / `studio_geometry.py` / `studio_geometry_script.py` 基础上向后兼容扩展，并新增独立 `level_sync.py` 处理实机/仿真场景反推与 Diff 合并；前端在 `studio.js` / `index.html` / `app.css` 内原位扩展零外链 Canvas 3D 交互渲染器、窗洞工具与内联 Diff 审查面板。

**Tech Stack:** Python 3.11+ (Flask, PySide6/QtWebEngineView, Pillow), Unreal Engine 5.8.4 Native Python (`GeometryScripting`, `Web Remote Control`), Vanilla ES6 Canvas 2D / CSS3 (Offline Zero-CDN).

**Spec:** `docs/superpowers/specs/2026-12-09-v04-route-a-bidirectional-boolean-3d-design.md`

## Global Constraints
- 严禁改动 `src/ue_harness/mcp_host/tool_search.py`、SHA-256 锁定论文文件、`config.py`、`start_workbench.bat`、`sim_adapter.py`。
- `STUDIO_LIMITS` 精确维持 15 键与数值不变；`RECIPE_DEFINITIONS` 精确维持 9 套配方。
- `sketch_blockout` 新增的 3 个布尔开关（`use_geometry_script_walls`, `extrude_curved_walls`, `semantic_blockout_colors`）默认均为 `False`。
- 前端严格零 CDN、零 `http(s)://`、零禁用 DOM 写入字面量（含注释）、零 inline `<script>`、零 `window.prompt`/`window.confirm`、零新增 `backdrop-filter`、零裸半角波浪号。
- 实机验证严禁保存 `.umap`，基线 Actor 数量 100% 还原。

## Review Focus
1. **墙体同时挂靠重叠/相邻门洞与窗洞时的静/布尔切分防穿透与退化段**：窗台高度 + 窗高超墙高时自动安全钳制，避免负高度或零缩放 `StaticMeshActor`。
2. **布尔墙体与弧形挤压墙在无 `GeometryScript` 或运行时报错时的零泄漏回退**：必须在 `finally:` 释放 compute meshes，销毁半成品 `DynamicMeshActor`，并精准触发对应静态替代件生成。
3. **双向同步导入外部无标签 Actor 时的防爆与类型安全**：排除天空/灯光体积/相机等系统 Actor，严格遵守 `max_primitives=160` 截断并附中文提示，防止把 `Lvl_NeonRange` 104 个场景杂物打崩画板。
4. **多部件图元（楼梯/开洞/多段墙）反向聚合去重与墙体位移联动**：按 `UEH_Pid_<id>` 聚合回单图元而非碎成多块；移动布尔墙时关联门/窗随墙同步平移。
5. **前端 3D 预览不污染 `sketch.mode` 契约且防 D3D11 闪烁**：切换 3D 预览不把 `sketch.mode` 改成非法值，编译与保存仍用原 2D 模式；零 WebGL、零 `backdrop-filter`，交互拖拽高帧率不卡顿。

---

### Task 1: 墙体静态/布尔门窗、弧形挤压墙与内存级语义着色后端引擎
- **Files**:
  - Modify: `src/ue_harness/workbench/studio_geometry.py`
  - Modify: `src/ue_harness/workbench/studio_geometry_script.py`
  - Modify: `src/ue_harness/workbench/studio.py`
  - Test: `tests/workbench/test_workbench_v04_route_a.py` (新建)
- **Produces**:
  - `slice_wall_with_openings(wall, doors, windows)`（`studio_geometry.py`）
  - `build_curved_wall_fallback_actors(...)`（`studio_geometry.py`）
  - `compile_boolean_wall_spec(...)`, `compile_curved_wall_spec(...)`（`studio_geometry_script.py`）
  - `SEMANTIC_BLOCKOUT_PALETTE`, `resolve_semantic_color_rgb(...)`（`studio_geometry.py`）
  - `sketch_blockout` 支持 `window` 图元、`door.style`、`use_geometry_script_walls`、`extrude_curved_walls`、`semantic_blockout_colors` 与 `UEH_Pid_*` / `UEH_Kind_*` 溯源标签（`studio.py`）
- **Verification**: `pytest tests/workbench/test_workbench_v04_route_a.py -k "wall or curved or semantic or window" -v -W error` 与既有 `test_workbench_studio.py` 全部通过。

### Task 2: UE5 双向同步回读、场景重建与 Diff 合并引擎 + REST 路由
- **Files**:
  - Create: `src/ue_harness/workbench/level_sync.py`
  - Modify: `src/ue_harness/workbench/runtime.py`（仅新增纯内存 `_sim_studio_scenes` 记录/读取与同步辅助）
  - Modify: `src/ue_harness/workbench/server.py`（新增 `/api/workbench/studio/sync-from-ue` 与 `/api/workbench/studio/sync-apply`；同步 `/api/workbench/studio/execute` 在 `sim` 下写入场景快照）
  - Test: `tests/workbench/test_workbench_v04_route_a.py`
- **Produces**:
  - `build_ue_level_sync_probe_script(...)`
  - `reconstruct_sketch_from_actors(...)`
  - `compute_sketch_diff(...)`
  - `merge_synced_sketch(...)`
  - `sync_studio_from_runtime(runtime, payload)`
  - `POST /api/workbench/studio/sync-from-ue` & `POST /api/workbench/studio/sync-apply`
- **Verification**: `pytest tests/workbench/test_workbench_v04_route_a.py -k "sync or diff or merge" -v -W error`。

### Task 3: 前端离线 Canvas 3D 交互预览、窗洞工具、门洞圆拱与双向同步 Diff 面板
- **Files**:
  - Modify: `src/ue_harness/workbench/static/index.html`
  - Modify: `src/ue_harness/workbench/static/app.css`
  - Modify: `src/ue_harness/workbench/static/studio.js`
  - Modify: `src/ue_harness/workbench/static/app.js`
  - Modify: `tests/workbench/test_workbench_ui_assets.py`
  - Test: `tests/workbench/test_workbench_v04_route_a.py`（含 Node VM 交互测试）
- **Verification**: `node --check studio.js`, `node --check app.js`, `pytest tests/workbench/test_workbench_ui_assets.py tests/workbench/test_workbench_v04_route_a.py -v -W error`。

### Task 4: 扩展端到端评测基准（8 → 10 项：LT-09 & LT-10）
- **Files**:
  - Modify: `src/ue_harness/evals/live_ue_benchmark.py`
  - Modify: `evals/run_live_ue_benchmark.py`
  - Test: `tests/workbench/test_workbench_v04_route_a.py`
- **Verification**: `python evals/run_live_ue_benchmark.py --mode sim` 返回 `10 / 10 (100.0%) PASS`。

### Task 5: UE 5.8.4 实机验证、HiDPI 桌面界面验真与资产采集
- 启动 UE 5.8.4（`Lvl_NeonRange`，零弹窗参数），运行 10 项实机评测基准，采集：
  - `docs/assets/ue5_live_v04_boolean_walls.png`（真布尔圆拱门 + 窗洞墙 + 弧形挤压墙 + 语义着色实机特写）
  - `docs/assets/v04_studio_3d_preview.png`（HiDPI `QtWebEngineView` 离线 3D 实时拖拽视口截图）
  - `docs/assets/v04_studio_sync_diff.png`（HiDPI `QtWebEngineView` 双向同步 Diff 审查面板截图）
  - `docs/assets/v04_ablation_10task_bench.png`（10 项实机评测仪表盘截图）
- 验证实机 HTTP `/api/workbench/studio/sync-from-ue` 零预算通道往返正常，关闭 UE 5.8.4 并确认 `.umap` 零修改。

### Task 6: 独立代码终审、全量回归测试、双语文档与 GitHub v0.4.0 发布
- 派发独立只读代码审阅子代理做整分支终审，修复任何发现项；
- 跑全量 `pytest tests/unit tests/workbench -q -W error` + 论文一致性校验 + AAIF 技能校验 + 静态安全/红线扫描；
- 更新 `README.md`、`README_EN.md`（并同步 `pyproject.toml` / `server.py` 版本号为 `0.4.0`——先确认无锁定测试阻止）；
- 提交并推送至 `origin/main`，打标签 `v0.4.0` 并在 GitHub 发布 `v0.4.0` Latest Release，更新仓库 About 描述并用浏览器子代理做线上渲染核验。
