# 自由造型绘制与语义标签（方案 A）实施计划

> **For agentic workers:** 按任务顺序在当前会话中以原生方式分步实施并完成测试与视觉验真。

**Goal:** 让创作工坊的 `掩体`（`cover`）、`★ 自定义`（`custom`）与 `画笔`（`stroke`）全面支持自由手绘（自动识别闭合多边形 / 折线路径）、拖拽任意矩形与折线点选，并统一以「名字即语义标签」喂给 AI、同步渲染至 2D/3D 预览及 UE 5.8 双轨白盒直出。

**Architecture:** 在完全兼容既有 JSON 结构、`STUDIO_LIMITS`（15 键）与 9 套配方的前提下，为 `cover`/`custom` 扩展可选 `name`/`shape_mode`/`points`/`thickness_cm`/`color_hex`，为 `stroke` 扩展可选 `label`/`closed`/`height_cm`；静态轨用 2D 扫描线分解 + 路径分段还原异形轮廓，`GeometryScript` 轨用 `append_simple_extrude_polygon` 与 `curved_walls` 拉伸单体水密 `DynamicMeshActor`；前端 3D 软件预览扩展多边形棱柱缓存保持 60 fps。

**Tech Stack:** Python 3.14, Flask, Unreal Engine 5.8 Python / GeometryScript, Vanilla JS (ES6+, Canvas 2D), HTML5/CSS3, PySide6 `QtWebEngineView`, pytest.

**Spec:** `docs/superpowers/specs/2026-12-09-freeform-labeled-shapes-design.md`

## Global Constraints
- `STUDIO_LIMITS` 15 键与 9 套 `RECIPE_DEFINITIONS` 默认开关保持完全不变。
- 前端严格零 CDN、零外链、零禁止 DOM 写入字面量、零 `window.prompt`/`window.confirm`、零新增 `backdrop-filter`（含注释）。
- 所有生成的 UE5 Python 脚本必须 100% 通过 L1 AST 门禁，禁止任何 `.uasset` 写盘。
- 自由造型 `points` 上限 `120` 原始点；静态扫描线分解单元素上限 `12` 块 `Cube`；所有数值严格有限浮点校验。

## Review Focus
1. 旧矩形 `cover` / `custom` 与旧 `stroke` 无新字段时，校验/渲染/直出/同步 100% 行为不变。
2. 退化或自交/微小面积多边形（如共线 3 点或面积 `< 100 cm²`）不可触发除零、NaN 或 0 缩放 Actor。
3. 自由造型移动后，双向同步回读不能把 `polygon`/`polyline` 洗回普通 `rect`，且所有顶点同步平移 `(dx, dy)`。
4. 3D 预览多边形棱柱必须纳入 `getCached3dPreviewData` 预烘焙缓存，拖拽旋转期间不重算顶点且不退化为镜像。
5. 折线点选模式按 `Esc`、切工具、切楼层或切 3D 视图时必须干净取消半成品交互，不残留悬挂顶点。

---

### Task 1: 后端几何分解器与 GeometryScript 多边形拉伸引擎
**Files:**
- Modify: `src/ue_harness/workbench/studio_geometry.py`
- Modify: `src/ue_harness/workbench/studio_geometry_script.py`
- Test: `tests/workbench/test_workbench_freeform_shapes.py`

**Interfaces:**
- Produces in `studio_geometry.py`:
  - `VALID_SHAPE_MODES: tuple[str, ...] = ("rect", "polyline", "polygon")`
  - `compute_polygon_area_2d(points: Sequence[Sequence[float]]) -> float`
  - `decompose_polygon_to_boxes(points: Sequence[Sequence[float]], *, max_boxes: int = 12, min_span_cm: float = 12.0) -> list[dict[str, float]]`
  - `build_freeform_polygon_fallback_actors(...) -> tuple[list[dict[str, Any]], list[list[float]]]`
- Produces in `studio_geometry_script.py`:
  - `compile_freeform_polygon_spec(...) -> dict[str, Any] | None`

- [ ] 实现 2D 简单多边形扫描线矩形切片 `decompose_polygon_to_boxes` 与静态降级 Actor 构造器。
- [ ] 实现 `compile_freeform_polygon_spec`，支持 UE 5.8 `append_simple_extrude_polygon` 局部坐标多边形拉伸与语义着色。

### Task 2: 后端校验、AI 提示词、ASCII 摘要、UE 执行脚本与双向同步保护
**Files:**
- Modify: `src/ue_harness/workbench/studio.py`
- Modify: `src/ue_harness/workbench/level_sync.py`

- [ ] 扩展 `normalize_sketch_document` 校验并标准化 `cover`/`custom` 的 `name`/`shape_mode`/`points`/`thickness_cm`/`color_hex` 与 `strokes` 的 `label`/`closed`/`height_cm`。
- [ ] 更新 ASCII 格网光栅化与 Markdown 提示词生成器，将语义标签名、形状类型、高度/厚度与 RDP 简化顶点清晰提供给 AI。
- [ ] 扩展 `_compile_sketch_blockout_actors` 与 UE Python 直出脚本，支持 `polyline` / `polygon` 自由造型静态兜底与 `GeometryScript` 拉伸双轨（含 `freeform_polygons` 失败自动降级）。
- [ ] 更新 `level_sync.py`，对已有底图的自由造型 `cover`/`custom` 保留 `shape_mode` 与 `points` 并同步应用平移增量。

### Task 3: 前端自由手绘 / 拖框 / 折线交互、语义标签条与 3D 多边形棱柱预览
**Files:**
- Modify: `src/ue_harness/workbench/static/index.html`
- Modify: `src/ue_harness/workbench/static/app.css`
- Modify: `src/ue_harness/workbench/static/studio.js`

- [ ] 扩展 `#studio-custom-bar` 为「绘制方式（手绘自由形 / 拖拽矩形 / 折线点选）+ 语义标签 + 快捷胶囊 + 高度/厚度/色板」统一上下文条（同时服务 `掩体` 与 `★ 自定义`）；为 `#studio-stroke-options` 增加标签与高度输入。
- [ ] 实现 3 种交互绘制流（手绘靠近起点 `<= 22 px` 亮吸附环自动闭合、拖框实时显示尺寸、折线点选支持 `Enter` 完成 / `Esc` 取消），并在结束时做轻量 RDP 简化（`<= 48` 点）。
- [ ] 实现 `polygon` / `polyline` 2D 渲染、命中检测、整块拖拽与选中条编辑（改标签、改高、改厚、一键切换闭合/折线）。
- [ ] 扩展离线 Canvas 2D 软件 3D 预览缓存（`bakedPolygons` + 多段折线体块）渲染真实异形 3D 棱柱与语义标签。

### Task 4: 全量测试与真实 `QtWebEngineView` 交互/视觉验收
**Files:**
- Create: `tests/workbench/test_workbench_freeform_shapes.py`

- [ ] 编写全面单元测试覆盖扫描线分解、自由造型校验、提示词与 ASCII 输出、UE 脚本 AST 门禁与 Sim 执行、双向同步顶点保留与前端静态契约。
- [ ] 运行 `node --check`、新增测试集与既有工作台回归测试（`-W error`）。
- [ ] 运行真实 `QtWebEngineView` 交互脚本在画板绘出 L 形沙袋掩体、闭合多边形掩体堡与拖拽自定义吧台，核查 2D/3D 实拍截图与 `0` 控制台报错。
