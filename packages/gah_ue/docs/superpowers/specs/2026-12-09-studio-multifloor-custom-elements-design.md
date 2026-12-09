# 「创作工坊」多楼层建筑、层高联动与自定义语义元素 — 简明设计文档

- **日期**：2026-12-09
- **状态**：用户已批准（采纳全部优化，自定义元素默认生成带标签占位块且可开关）
- **基线规格**：[2026-12-08-creative-prompt-sketch-studio-design.md](packages/gah_ue/docs/superpowers/specs/2026-12-08-creative-prompt-sketch-studio-design.md)

## 1. 意图与范围
在**零破坏既有单层预设、示例草图与全部 71 个工作台测试**的前提下，为「创作工坊」增加：
1. **多楼层（`floors[]`，上限 `8` 层，含地下室负标高）与层高设置**，支持自动顺延堆叠或手动错层/夹层；
2. **楼层范围直出**（`all` 全部楼层 / `active` 仅当前层），保持单次 `max_actors = 200` 安全上限并通过独立子标签 `UEH_Studio_<prefix>_<floor_id>` 隔离清理，防止误删其他楼层；
3. **画板「洋葱皮透视」+「复制下层墙/柱」**，立面 `XZ` 模式下自动渲染水平楼层标高虚线；
4. **多层平铺分镜 PNG（2×N 宫格，仍只占 1 张附件配额）+ 按楼层分段 `36×18` ASCII 摘要**；
5. **自定义语义元素（`kind: "custom"`）**：极简取名即可摆放（常用历史名快捷胶囊），ASCII 符号 `@`，默认直出带标签 `UEH_Custom_<safe_name>` 的轻量方块占位 Actor（提供 `spawn_custom_placeholders` 布尔开关，默认 `True`）。

## 2. 数据契约（向后兼容 v1 单层草图）

### 2.1 `SketchDocument` 扩展字段（均可选，缺省自动补默认 1F）
```json
{
  "version": 1,
  "mode": "topdown_xy",
  "active_floor_id": "F1",
  "auto_stack_floors": true,
  "floors": [
    {"id": "F1", "name": "1F · 底层", "elevation_cm": 0, "height_cm": 360, "visible": true, "has_slab": true},
    {"id": "F2", "name": "2F · 二层", "elevation_cm": 360, "height_cm": 340, "visible": true, "has_slab": true}
  ]
}
```
- `STUDIO_LIMITS["max_floors"] = 8`；`STUDIO_LIMITS["max_actors"]` **保持 `200` 不变**（兼容既有单测 `test_actor_cap_enforced_at_200`）；`max_primitives` 保持 `160` 或按多楼层适度放宽至 `320`（单次执行仍硬卡 `200` Actor！核对无旧测试硬断言 `160` 再放宽，否则保持 `160`）。
- 每个 `primitive`、`stroke`、`zone`、`label` 新增可选 `floor_id: str`（缺省或未命中已知楼层时归入 `floors[0]["id"]` 即 `"F1"` 并按需提示告警）。
- 楼层 `id` 正则 `^[A-Za-z0-9_]{1,16}$`，`elevation_cm` 范围 `[-20000, 20000]`，`height_cm` 范围 `(0, 5000]`（默认跟随 `default_wall_height_cm`）。
- 仅单层且未显式传 `floors` 时，`F1.height_cm = default_wall_height_cm`（保证既有 `default_wall_height_cm` 滑块测试 100% 不变）；多层下某层 `wall` 缺省 `height_cm` 时优先跟随**所在楼层的 `height_cm`**。

### 2.2 自定义元素图元（`kind: "custom"`）
```json
{
  "id": "c1",
  "kind": "custom",
  "floor_id": "F1",
  "name": "旋转楼梯",
  "note": "连接 1F 中庭到 2F 平台",
  "x": 200,
  "y": 100,
  "z_cm": 0,
  "width_cm": 160,
  "depth_cm": 160,
  "height_cm": 180,
  "angle_deg": 0,
  "color_hex": "#f59e0b",
  "tag": ""
}
```
- **唯一必填语意字段**：`name`（1–64 字符单行清洗；若前端/请求为空则拒绝返回 `INVALID_CUSTOM_NAME`）。其余尺寸/角度/颜色/备注全部有安全默认值（`120 × 120 × 120 cm`, `z_cm = 0`, `angle_deg = 0`, `color_hex = "#f59e0b"`）。
- `sketch_blockout` 配方新增 2 个参数（带向后兼容默认值）：
  - `floor_scope`: `"all" | "active"`（默认 `"all"`）；
  - `spawn_custom_placeholders`: `bool`（默认 `True`）。
- 直出 UE Actor 规则：
  - 每个 Actor 挂载 `extra_tags` 含 `UEH_Floor_<floor_id>` 与 `UEH_Studio_<prefix>_<floor_id>`；
  - `clean_previous=True` 时：当 `floor_scope == "all"` 清理同时含 `UEH_Studio` 与 `UEH_Studio_<prefix>` 的 Actor；当 `floor_scope == "active"` **仅**清理同时含 `UEH_Studio`、`UEH_Studio_<prefix>` 与 `UEH_Floor_<active_floor_id>` 的 Actor（绝不误删其他楼层！）；
  - `topdown_xy` 下 `door` 仅匹配**同一 `floor_id`** 的 `wall`；每层 `has_slab=True` 且 `floor_enabled=True` 时在该层 `elevation_cm - 10` 铺设 `20 cm` 厚楼板（仅对有图元的楼层，或单层空画布保持原 1 块参考板兼容）；
  - `custom` 图元在 `spawn_custom_placeholders=True` 时生成 `/Engine/BasicShapes/Cube` 占位块，`label = f"Custom_{safe_label}"`，`extra_tags` 含 `"UEH_Custom"` 与 `f"UEH_Custom_{name}"`（经单行清洗 + Base64-JSON 安全注入，绝不代码拼接！）；关闭开关时仅写入提示词与草图摘要，不占 Actor 名额。

### 2.3 摘要与分镜 PNG 导出
- **ASCII 字符集**：`· # D O = * S T @ : +`（新增 `@` 代表自定义元素，零半角波浪号）。
- **单层草图**：与既有摘要/PNG 格式保持一致，若有自定义元素则追加 `### 自定义语义元素清单（请 AI 按名称理解并细化）`（含名称、所在楼层、画布坐标、UE 世界坐标、包围尺寸、占位标签与备注）。
- **多层草图（`len(floors) >= 2`）**：
  - `summarize_sketch` 输出 `floors_summary[]`，并在 Markdown 中**按楼层从低到高分段**打印每层 `elevation_cm`、`height_cm`、`Z` 区间、图元计数、自定义元素与独立 `36×18` ASCII 缩略图；
  - 前端导出 `1200×800`（或 5–8 层自动 `1400×900`）PNG 时，若 `topdown_xy` 下存在 `>= 2` 个非空楼层，自动排布为 **2 列分镜宫格图（Contact Sheet）**，每格顶部标 `名称 · Z=[elev, elev+h] cm` 与该层坐标轴；立面 `XZ` 模式保持单幅高清图并绘出全部水平楼层标高虚线；
  - 新增第 4 个内置示例草图 `duplex_neon_tower`（双层复式霓虹哨站：`1F` + `2F`，含 `旋转楼梯`、`全息战术台`、`屋顶天窗` 等自定义元素！注意先核对既有单测是否硬断言 `len(SAMPLE_SKETCHES) == 3`，若硬断言则同步确认）。

## 3. 改动文件清单
- `src/ue_harness/workbench/studio.py`
- `src/ue_harness/workbench/static/index.html`
- `src/ue_harness/workbench/static/app.css`
- `src/ue_harness/workbench/static/studio.js`
- `tests/workbench/test_workbench_studio.py`
- `tests/workbench/test_workbench_ui_assets.py`
（零新增依赖、零外链、零 `innerHTML`、不动 `tool_search.py` / `evals/results/*` / `ue5_live_bridge.py`。）
