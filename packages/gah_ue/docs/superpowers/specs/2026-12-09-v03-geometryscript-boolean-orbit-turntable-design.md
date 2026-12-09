# UE5 Agent Harness v0.3 设计规格书：GeometryScript 布尔建模与 360° 环拍巡检

- **日期**：2026-12-09
- **基线提交**：`79e8af1` (`v0.2.0`)
- **目标版本**：`v0.3.0`
- **硬约束**：
  - 零第三方 C++ 插件（仅使用 UE 5.8.4 原生挂载的 `GeometryScripting`、`PythonScriptPlugin`、`RemoteControl`）。
  - 严禁改动 `src/ue_harness/mcp_host/tool_search.py`（保持 4 元工具 = 289 tokens / 节省 91.94%）。
  - 严禁改动 SHA-256 锁定论文消融基线（`evals/results/ablation_results.json`、`evals/results/ablation_report.md`、`src/ue_harness/evals/report_generator.py`、`src/ue_harness/config.py`、`Scripts/harness/start_workbench.bat`）。
  - `STUDIO_LIMITS` 保持原 15 个键与值完全不变（`max_actors: 200`、`max_floors: 8`、`max_chat_sketches: 2` 等）。
  - `RECIPE_DEFINITIONS` 保持 9 套配方总数不变（原地增强 `geometry_sculpt_pack` 与 `sketch_blockout`）。
  - 前端严格零 CDN、零 `http(s)://`、零禁用 DOM 写入字面量（含注释）、零 inline `<script>`、零 `window.prompt`/`window.confirm`、零新增 `backdrop-filter`、零裸半角波浪号。
  - 实机测试全程隔离在 `[0, 6000, 0]` 并于 `finally:` 自动清理回 104 个基线 Actor，绝不保存 `Lvl_NeonRange.umap`。

## 1. 模块 A：GeometryScript 布尔挖洞 DynamicMeshActor 引擎

- **新模块**：`src/ue_harness/workbench/studio_geometry_script.py`
- **能力范围**：
  1. **`geometry_sculpt_pack` 真双轨执行**：
     - 保留 `archway`、`window_frame`、`colonnade`、`grand_stair` 4 种造型，新增第 5 种 **`boolean_portal_wall`（圆拱门洞 + 左右双圆形舷窗布尔幕墙）**。
     - 当 `prefer_geometry_script=True` 且 UE 运行时存在 `DynamicMeshActor` 及 `GeometryScript` 原语/布尔函数库时，构建单体水密 `unreal.DynamicMeshActor`（含法线重算、盒式 UV 投影与碰撞刷新），执行真实 CSG 布尔差集（`SUBTRACT`）与并集（`UNION`）。
     - 任何 API 缺失或运行时异常时，**自动销毁半成品 `DynamicMeshActor`** 并无缝降级至既有 `static_mesh_compound`（多部件 `StaticMeshActor`）。
     - 如实上报 `backend_path`（`"geometry_script_boolean"` 或 `"static_mesh_compound"`）、`geometry_script_detected`、`triangle_count`、`vertex_count`、`boolean_ops_applied`、`fallback_reason`。
     - 可选参数 `bake_to_static_mesh: bool = False` + `target_dir: str = "/Game/StudioMeshes"`（默认 `False` 不写盘；开启时受 `/Game/` 路径穿越校验与 L2A PIE 禁存盘门禁保护）。
  2. **`sketch_blockout` 可选布尔楼板开关**：
     - 新增参数 `use_geometry_script_slabs: bool = False`（默认 `False` 向后兼容 2D AABB 断头台切片）。
     - 开启后，针对含 `opening` 开洞（支持任意旋转角 `angle_deg`）的楼层，优先使用 `GeometryScript` 布尔差集将整块楼板挖成单体 `DynamicMeshActor`（挂载 `UEH_Studio` / `UEH_Studio_<prefix>` / `UEH_Floor_<floor_id>` / `FloorSlab` 标签），无插件或异常时逐层安全回退到断头台 `StaticMeshActor` 切片。
- **UE 5.8.4 Python 规范**：
  - 全部旋转/颜色显式使用关键字参数 `unreal.Rotator(pitch=..., yaw=..., roll=...)`、`unreal.Color(r=..., g=..., b=..., a=255)`。
  - 所有脚本走 Base64-JSON 载荷注入，通过 L1 `SchemaValidator` AST 门禁，严禁 `EditorLevelLibrary` / `os` / `subprocess` / `eval` / `exec`。

## 2. 模块 B：多视角 360° 连续环拍 GIF 与 2×2 四视图巡检 PNG 引擎

- **新模块**：`src/ue_harness/workbench/orbit_capture.py`
- **接口**：`POST /api/workbench/studio/capture-orbit`
  - 请求参数：
    - `preset`：`"turntable_360"`（默认，360° 等距轨道）或 `"quad_inspection"`（SW/SE/NE + 正顶视 4 视角）
    - `frames`：整数 `4–16`（默认 `8`；`quad_inspection` 强制 `4` 帧）
    - `width` / `height`：`320–1280` × `200–720`（默认 `640×360`）
    - `elevation_deg`：`15–65`（默认 `32°`）
    - `frame_duration_ms`：`120–1200`（默认 `280 ms`）
    - `export_gif`（默认 `True`）、`export_quad_sheet`（默认 `True`）、`restore_camera`（默认 `True`）
    - 可附带 `recipe_id` / `params` / `sketch` 供服务端实时编译 `bounds_cm` 与 Sim 3D `actors`（非法草图返回 `400`）。
  - 产出物（安全持久化于 `StudioStore.sketches_dir`）：
    1. **2×2 四视图巡检 PNG**（`source="orbit_quad"`，单段文件名 `sketch_*.png`）：自动挑选 4 个方位代表帧拼成带方位角水印的 2×2 高清网格图，仅占 1 个对话附件名额，可直接与 2D 草图分镜 PNG 组成双图 VLM 视觉自检（契合 `max_chat_sketches == 2`）。
    2. **360° 连续环拍动图 GIF**（`source="orbit_gif"`，单段文件名 `orbit_<ts>_<hex>.gif`）：校验 `GIF89a`/`GIF87a` 魔数与 `<= 8 MiB` 上限，自适应量化调色板控制体积（优先 `< 2.5 MiB`），顶部叠加方位角与帧进度条 HUD；`GET /api/workbench/studio/sketches/<filename>` 按 `.gif` 返回 `image/gif` + `X-Content-Type-Options: nosniff`。无 Pillow 时清晰返回 `gif_skipped_reason`，不阻断 PNG 产出。
  - **实机与仿真双轨**：
    - `ue5_live`：先保存 `orig_camera`，逐帧切机位 + `editor_invalidate_viewports()` + `take_high_res_screenshot`，暗帧/超时单帧降级瞬态 `SceneCapture2D`（含 `release_render_target2d` 与 actor 销毁），`finally:` 恢复 `orig_camera` 并清理临时目录。
    - `sim`：扩展 `render_sim_viewport_png` 支持显式 `yaw_deg` / `pitch_deg` 覆盖，严格遵循 UE5 左手系正交基与背面剔除，离线秒出 360° 旋转 GIF 与 2×2 四视图 PNG。
  - **四视图巡检提示词**：`build_orbit_visual_review_prompt(...)` 引导多模态模型交叉审查背面墙体闭合、开洞楼梯贯通、悬空错位、布尔挖洞破面与光照死角；`MockDemoProvider` 同步支持 360° 四视图巡检演练回复。

## 3. 模块 C：前端创作工坊交互升级

- 顶栏版本号更新为 `v0.3 · UE 5.8.4 · 127.0.0.1`。
- 右栏新增：
  - `#studio-gs-slab-toggle`（「布尔楼板」），双向同步 `sketch_blockout.params.use_geometry_script_slabs`。
  - `#studio-orbit-frames`（`4` / `8` / `12` 帧）与 `#btn-studio-capture-orbit`（「360° 环拍」）。
  - `#studio-orbit-preview-card`（零 `backdrop-filter`）：内含可动缩略图 `#studio-orbit-thumb`（点击灯箱放大播放 GIF）、元信息 `#studio-orbit-meta`、`#btn-studio-view-orbit-quad`（灯箱查看 2×2 四视 PNG）、`#btn-studio-download-orbit-gif`（下载 GIF）及 `#btn-studio-orbit-review`（「四视图 AI 巡检」，带状态键防过期校验与互斥锁）。

## 4. 模块 D：实机端到端评测基准扩展（6 → 8 项）

- 保留 `LT-01..LT-06`，新增：
  - **`LT-07`**：`GeometryScript` 布尔 `DynamicMeshActor`（`boolean_portal_wall` + `use_geometry_script_slabs=True` 旋转开洞楼板）实机校验（面数、布尔次数、后端路径、开洞无遮挡）。
  - **`LT-08`**：360° 多视角连续环拍 GIF + 2×2 四视图巡检 PNG 实机校验（帧数、GIF89a 魔数、每帧非黑亮度与方差、2×2 分辨率），CLI 新增 `--save-orbit-gif` 与 `--save-orbit-quad`。

## 5. 发布与文档交付

- 实机生成的 360° 环拍 GIF（`docs/assets/ue5_live_orbit_turntable.gif`）、2×2 四视图巡检图（`docs/assets/ue5_live_orbit_quad.png`）与布尔拱窗实机特写（`docs/assets/ue5_live_boolean_sculpt.png`）全部控制在 `< 2 MB`。
- 更新 `README.md` 与 `README_EN.md`，推送 `main` 分支与 `v0.3.0` 标签，并在 GitHub 发布 `v0.3.0` Release。
