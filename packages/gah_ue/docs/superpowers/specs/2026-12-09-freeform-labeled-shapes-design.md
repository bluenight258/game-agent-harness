# 自由造型绘制与语义标签（方案 A）设计规格书

- **日期**：2026-12-09
- **适用模块**：`UE5 Agent Harness` 创作工坊（Prompt & Sketch Studio）
- **目标**：彻底解除 `掩体`（`cover`）与 `★ 自定义`（`custom`）的固定矩形印章限制，让人类工程师用最自然的手绘 / 拖框 / 折线方式自由画出任意造型，而名字/类别仅作为附着在图形上的**语义标签**供 AI 理解意图，同时在 2D 画板、离线 3D 预览与 UE 5.8.4 白盒直出中保持真实轮廓还原与 100% 向后兼容。

---

## 1. 背景与痛点

当前创作工坊存在两个明显割裂：
1. **`掩体` / `★ 自定义` 样式僵硬**：单击画板即落下固定尺寸方块（`掩体` `180×50×115 cm`、`自定义` `120×120×120 cm`），无法直接画出 L 形沙袋、弧形矮墙、不规则残骸掩体或异形中枢台。
2. **`画笔` 与结构元素割裂**：`画笔`（`stroke`）虽可手绘曲线，但只提供 5 个固定英文角色（`silhouette` / `terrain` / `prop` / `path` / `accent`），不能像自定义元素那样直接贴中文语义标签、设定高度，也不会把自定义闭合/折线造型自然映射到 3D 预览与 UE5 实机白盒。

---

## 2. 方案对比与选定结论

- **方案 A（已选定）**：保留现有快捷入口与全部旧草图兼容性，让 `掩体`、`★ 自定义` 与 `画笔` 全面支持「手绘自由形（自动识别闭合多边形 / 折线路径）+ 拖拽任意矩形 + 折线点选」并附着可自由编辑的语义标签，同步打通 2D 渲染、离线 3D 棱柱/路径预览、AI 语义提示词、UE5 扫描线静态兜底与 `GeometryScript` 多边形/路径真实拉伸。
- **方案 B（未采用）**：删除 `掩体` / `自定义` / `画笔` 独立入口并合并为单一自由造型工具；取舍是会破坏既有工具栏习惯与多项前端契约测试。
- **方案 C（未采用）**：仅给 AI 看草图坐标、UE5 直出用粗糙包围盒占位；取舍是直出到 UE5 后异形掩体退化回大方块，所见与所得割裂。

---

## 3. 核心设计

### 3.1 向后兼容的数据模型（不改 `STUDIO_LIMITS` 与 9 配方契约）

1. **`cover` 图元（`primitives[]`, `kind="cover"`）**
   - 保留既有必填/默认字段：`id`, `floor_id`, `x`, `y`, `width_cm`, `depth_cm`, `height_cm`, `angle_deg`, `tag`。
   - 新增可选字段（旧 JSON 缺失时自动按默认矩形兼容）：
     - `name: str`（语义标签名，最长 `64` 字；未填时显示回退为 `tag` 或 `"战术掩体"`）；
     - `shape_mode: "rect" | "polyline" | "polygon"`（默认 `"rect"`）；
     - `points: list[[x, y]]`（世界坐标 2D 顶点，`"polyline"` 至少 `2` 点、`"polygon"` 至少 `3` 点，单元素最多 `120` 原始点；后端校验有限数值并自动以包围盒中心/尺寸同步补全 `x`/`y`/`width_cm`/`depth_cm`）；
     - `thickness_cm: float`（`"polyline"` 折线体块厚度，`10–400` cm，默认 `50.0` cm）；
     - `color_hex: str`（可选标记色，默认 `#10b981`）。

2. **`custom` 图元（`primitives[]`, `kind="custom"`）**
   - 保留既有必填/默认字段：`id`, `floor_id`, `name`, `note`, `x`, `y`, `z_cm`, `width_cm`, `depth_cm`, `height_cm`, `angle_deg`, `color_hex`, `tag`。
   - 新增相同可选自由造型字段：`shape_mode`（默认 `"rect"`）、`points`、`thickness_cm`（默认 `50.0` cm）。

3. **`strokes[]` 自由画笔**
   - 保留既有字段：`id`, `floor_id`, `role`, `color_hex`, `width_px`, `points`, `wall_thickness_cm`, `wall_height_cm`。
   - 新增可选语义标签字段：`label: str`（最长 `64` 字，默认 `""`）、`closed: bool`（默认 `False`）、`height_cm: float`（`10–2000` cm，可选）。

---

### 3.2 前端画板交互（[index.html](packages/gah_ue/src/ue_harness/workbench/static/index.html)、[studio.js](packages/gah_ue/src/ue_harness/workbench/static/studio.js)、[app.css](packages/gah_ue/src/ue_harness/workbench/static/app.css)）

1. **统一「绘制方式 + 语义标签」上下文条（扩展 `#studio-custom-bar`）**
   - 当激活工具为 **`掩体` (`cover`)** 或 **`★ 自定义` (`custom`)** 时自动显示该上下文条（无需增加新的常驻工具栏行数）：
     - **绘制方式 3 选 1**：
       - **`手绘自由形`（默认）**：按住鼠标自由勾勒轮廓；松手时若点数 `>= 4` 且终点距起点屏幕距离 `<= 22 px`，自动闭合为实心多边形（`polygon`），否则生成沿路径延伸的折线体块（`polyline`）。绘制中靠近起点时在画板上亮起绿色闭合吸附环提示。
       - **`拖拽矩形` (`rect`)**：按住拖拽任意长宽矩形（实时显示 `宽 × 深 cm`）；若仅轻点未拖动（`< 12 px`），仍贴心放置默认尺寸块（`180×50` / `120×120`）保证零门槛。
       - **`折线点选` (`poly_click`)**：逐点单击打点绘制精确折线/多边形（如规整 L 形/U 形/六边形）；单击起点闭合为 `polygon`，双击或按 `Enter` 完成为 `polyline`，按 `Esc` 取消。
     - **语义标签与快捷胶囊**：
       - `掩体` 模式下标签默认预填 **`战术掩体`**，提供一键语义标签胶囊（`战术掩体`、`L形沙袋`、`混凝土矮墙`、`半高护栏`、`货箱堆`、`车辆掩体`），支持随时手打任意名字；
       - `★ 自定义` 模式下沿用自定义名输入 + 常用胶囊 + 颜色选择器；
       - 两者共用紧凑的 **高度 (`cm`)** 与 **厚度 (`cm`, 折线用)** 默认值输入。
   - 当激活工具为 **`画笔` (`stroke`)** 时，在 `#studio-stroke-options` 增加紧凑的 **标签输入框**（如 `沙袋线 / 弧棚`）与 **高度输入框**。

2. **选中内联属性条（`renderSelectionBar`）**
   - 选中任何 `cover` / `custom` / `stroke`，均可直接修改：
     - 语义标签名（`name` / `label`）、高度（`height_cm`）、厚度（`thickness_cm`）、标记色（`color_hex`）；
     - 若为自由造型（`points` 存在且点数 `>= 3`），提供一键按钮 **`闭合实心 ↔ 折线路径`**（切换 `polygon` 与 `polyline`），画错是否闭合一秒纠正。

3. **2D 画板渲染与命中拖拽**
   - `polygon`：半透明语义色填充 + 实线轮廓描边 + 重心漂浮语义标签胶囊（显示 `name`）；支持点内命中与整块拖拽平移（同步平移所有 `points` 与 `x`/`y`）。
   - `polyline`：按真实世界 `thickness_cm` 绘制圆头圆角粗折带 + 路径中点语义标签胶囊；支持线段距离命中与整块拖拽平移。
   - `rect`：延续既有旋转矩形渲染，并在有 `name` 或 `tag` 时清晰标注文字。

4. **离线 Canvas 2D 软件 3D 实时预览（`build3dPreviewBoxes` + `drawPreview3DScene`）**
   - **自由折线（`polyline`）**：沿 RDP 简化后的每一段生成有方向角 `yawRad` 的 3D 体块段，精准呈现 L 形、弧形掩体。
   - **闭合多边形（`polygon`）**：扩展 3D 缓存支持 **任意 2D 多边形棱柱（`bakedPolygons`）**——生成底面、顶面与全部侧面 Quad，直接与现有 `bakedBoxes` 一同参与画家深度排序与背面剔除，保持 100% 右手系零镜像与 60 fps 帧缓存性能！
   - 自由造型与带标签的 `stroke` 均显示语义着色与防重叠漂浮标签。

---

### 3.3 AI 语义提示词、ASCII 摘要与 UE 5.8 白盒直出（[studio.py](packages/gah_ue/src/ue_harness/workbench/studio.py)、[studio_geometry.py](packages/gah_ue/src/ue_harness/workbench/studio_geometry.py)、[studio_geometry_script.py](packages/gah_ue/src/ue_harness/workbench/studio_geometry_script.py)）

1. **AI 提示词与草图摘要**
   - 在编译生成的 Markdown 提示词中，为每个自由造型 `cover` / `custom` 与带 `label` 的 `stroke` 输出清晰的语义清单：
     - 标签名、形状类型（`闭合多边形` / `折线路径` / `矩形`）、楼层标高、高度/厚度、世界包围盒以及 RDP 简化后的精确 2D 顶点列表（最多 24 点）；
   - ASCII 格网同步把多边形边界与折线点光栅化为对应字符（`C` / `@`），不再退化成单点。

2. **UE 5.8 确定性静态白盒 + `GeometryScript` 真实异形拉伸双轨**
   - **折线自由造型（`polyline`）**：
     - 静态轨：调用 `simplify_polyline_for_wall` + `build_curved_wall_fallback_actors` 沿路径生成贴合各段的 `StaticMeshActor`（带 `UEH_Pid_<id>`、`UEH_Kind_<kind>`、语义标签 `UEH_Label_<name>` 及内存语义着色）；
     - `GeometryScript` 轨（当 UE5 存在 `GeometryScripting` 且用户开启布尔/挤压选项时）：复用 `compile_curved_wall_spec` 合成单体水密 `DynamicMeshActor`（box 段 + 拐角圆柱），失败自动降级静态轨。
   - **闭合多边形（`polygon`）**：
     - 静态轨（纯 Python 零外部依赖）：在 [studio_geometry.py](packages/gah_ue/src/ue_harness/workbench/studio_geometry.py) 新增确定性 **2D 扫描线水平矩形分解器 `decompose_polygon_to_boxes`**，将任意简单闭合多边形（含 L 形、U 形、T 形、圆形/椭圆手绘轮廓）精准切片为 `1–12` 块不重叠的实心 `Cube`（例如 L 形完美拆成 2 块严丝合缝的矩形，绝不退化成实心大包围盒，且受 `max_actors=200` 保护）；
     - `GeometryScript` 轨：在 [studio_geometry_script.py](packages/gah_ue/src/ue_harness/workbench/studio_geometry_script.py) 新增 `compile_freeform_polygon_spec`，优先调用 UE 5.8 原生 `GeometryScript_Primitives.append_simple_extrude_polygon` 直接按真实多边形顶点拉伸出单体水密 `DynamicMeshActor`（配重算法线、盒式 UV、复杂即简单碰撞、`finally:` 释放计算网格、内存态语义着色）；若 API 不可用或自交/运行时异常，自动销毁半成品并无缝降级为扫描线静态切片！
   - **带标签且设高度的 `stroke`**：除原有 `extrude_curved_walls` 行为外，若画笔填写了 `label` 并在草图提示词中始终重点标注给 AI；开启 `extrude_curved_walls` 且 `closed=True` 时支持按闭合多边形拉伸。

3. **双向同步保护（[level_sync.py](packages/gah_ue/src/ue_harness/workbench/level_sync.py)）**
   - 从 UE5 回读已有 `base_prim` 的自由造型 `cover` / `custom`（`shape_mode in ("polyline", "polygon")` 且存在 `points`）时，完整保留其 `shape_mode`、`points`、`name`、`thickness_cm`，并将 UE5 中的中心平移增量 `(dx, dy)` 同步应用到所有顶点，杜绝把用户手绘异形回写成普通方块。

---

## 4. 关键边界与防退化护栏

- **严格守住全部既有不变量**：`STUDIO_LIMITS` 15 键不动、`RECIPE_DEFINITIONS` 9 配方与全部默认开关不动、前端零 CDN / 零外链 / 零禁止 DOM 写入字面量 / 零新增模糊滤镜、全量测试与 10 项基准全部保持 100% 兼容。
- **自交/退化多边形保护**：手绘点过少、面积过小（`< 100 cm²`）或线段长度过短时自动降级为折线或最小合法体块，不产生 0 缩放 Actor 或 NaN。
- **性能保护**：手绘采样间距 `>= 6 px` 并在结束时对前端 `points` 做轻量 RDP 简化（保留平滑轮廓同时将点数控制在 `<= 48` 点），`3D` 预览棱柱完全纳入 `getCached3dPreviewData` 预烘焙缓存，保持 60 fps 流畅度。

---

## 5. 默认设计决策清单（供确认）

1. 选中 **`掩体`** 或 **`★ 自定义`** 时，默认绘制方式为 **「手绘自由形」**（靠近起点松手自动闭合为实心多边形，否则为折线路径；也可一键切「拖拽矩形」或「折线点选」）。
2. **`掩体`** 模式下默认预填标签 **`战术掩体`**，用户可直接改任意名字，改完后名字即作为语义标签直接显示在画板、3D 预览和 AI 提示词中。
3. UE5 静态模式下闭合多边形默认用 **扫描线切片分解（最多 12 块贴合 `Cube`）** 还原真实轮廓；勾选 `GeometryScript` 布尔/挤压开关时优先走真多边形拉伸 `DynamicMeshActor` 并保留自动降级。
