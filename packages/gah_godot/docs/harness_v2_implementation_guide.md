# Godot Agent Harness v2 代码实现原理解释文档

本文档面向工程审阅与论文方法论拆解，逐模块解释我们在 Round 1 实测暴露出「**白盒材质天花板**」「**2D HUD 视口越界盲区**」「**高 Token / 轮次税**」三大短板后，如何通过 5 项通用架构升级（零特化硬编码、不破坏原 58 工具契约）在 Round 2 盲测中让 B-v2 实现**地面与墙面纹理追平/超越无 Harness 组、2D HUD 零裁切零重叠、31/31 真机满贯、且有效 Token 较初版直降 30%**。

---

## 一、整体架构演进：为什么初版 Harness 会出现“白盒退化”？

在 Round 1 对比中，无 Harness 裸写组（A）手写了 50 行程序化地板 `ShaderMaterial` 与多层墙面护墙板/灯带，而初版 Harness 组（B-v1）虽然 3D 构图更清晰、功能 31/31 全绿，却在地面/墙面材质上呈现“纯色白盒样板间”观感，且右下 2D HUD 溢出 24px、有效 Token 高出 `+73.9%`。

根因不在 LLM 审美退化，而在 **Harness 自身的四层结构性设计偏差**：

```mermaid
flowchart LR
    R1["Round 1 暴露的 4 大根因"] --> C1["白盒抽象天花板\n仅有纯色 StandardMaterial3D"]
    R1 --> C2["Sim 渲染图白盒锚定\n且不渲染 2D CanvasLayer HUD"]
    R1 --> C3["无仓库级 AGENTS.md 与 Preflight CLI\nAgent 反复读源码+写长胶水脚本"]
    R1 --> C4["L4 每次写操作返回完整\n前后 __node_snapshot__ 树"]

    C1 --> F1["lookdev.py\n程序化地板/墙面/吊顶 Spatial Shader\n+ Look-Dev 门禁审计"]
    C2 --> F2["hud_audit.py\n2D 锚点防溢出静态审计\n+ 3D 透视与立柱 Slab 遮挡检验"]
    C3 --> F3["AGENTS.md + harness_preflight.py\n三阶段低开销闭环（2 图 QA）"]
    C4 --> F4["tool_search.py\ncompact_readback=True\n保留 L4 校验同时裁剪 80%+ 回显"]
```

---

## 二、模块 1：零外部资产程序化 Look-Dev 材质库（`lookdev.py`）

源码位置：[lookdev.py](../src/godot_harness/studio/lookdev.py)

### 2.1 地板赛博网格 Spatial Shader 原理（[L17-L94](../src/godot_harness/studio/lookdev.py#L17-L94)）
不依赖任何外部 `.png` 贴图，直接输出 Godot 4.6 原生 `shader_type spatial;`：
1. **世界空间法线防视角闪烁**：在 `vertex()` 中用 `MODEL_MATRIX` 计算 `v_world_pos` 与 `v_world_normal`。Godot 片段着色器内置 `NORMAL` 默认处于视图空间（View Space），直接拿 `NORMAL.y` 做顶面遮罩会在玩家抬头/低头时导致地板网格闪烁消失，改用 `v_world_normal.y` 彻底消除该陷阱。
2. **周期折叠零贴图网格算法**：
   ```glsl
   float grid_line(float coord, float step_size, float width) {
       float m = abs(fract(coord / step_size + 0.5) - 0.5) * step_size;
       return 1.0 - smoothstep(width * 0.35, width, m);
   }
   ```
   将任意米制世界坐标折叠到 `[-step/2, +step/2]` 周期区间求到网格线的真实物理距离，再通过 `smoothstep` 平滑抗锯齿叠加 `2.0m` 主网格、`0.5m` 次网格、中轴线、边线与可配置的 `distance_markers_z`（`10m/18m/24m`）交替冷暖标线。
3. **真实 PBR 粗糙度与金属度反差**：用 `mod(floor(x/step) + floor(z/step), 2.0)` 做微妙底砖棋盘微色差，同时把主网格线处 `ROUGHNESS` 压低至 `0.14`、`METALLIC` 抬高至 `0.52`，配合顶棚与通道灯光形成真实的镜面高光拖尾。

### 2.2 工业护墙板与面板拼缝墙面 Shader 原理（[L97-L169](../src/godot_harness/studio/lookdev.py#L97-L169)）
专门解决初版 Harness “墙面是光秃纯色块”的问题：
1. **法线驱动的免 UV 方向自适应**：`horiz_coord = mix(v_world_pos.x, v_world_pos.z, step(0.5, abs(v_world_normal.x)))`。左右侧墙（法线沿 `±X`）自动取世界 `Z` 为水平轴，前后墙（法线沿 `±Z`）自动取世界 `X` 为水平轴，一套 Shader 直接贴遍四面围墙且完全免 UV 拉伸。
2. **上下分层工业质感**：`y < wainscot_height_m`（如 `1.32m`）渲染为暗金属护墙板（`METALLIC = 0.50`, `ROUGHNESS = 0.36`）加竖向细加强筋；上部渲染为交错微色差的哑光面板（`ROUGHNESS = 0.56`），拼缝凹槽压暗系数 `0.48` 模拟真实倒角阴影。
3. **双水平微发光饰槽**：在护墙板顶沿与墙体上沿内嵌青/金双色微发光槽，让墙面即使没有额外贴片也具备高对比工业建筑纵深。

### 2.3 Look-Dev 门禁审计器（[L311-L361](../src/godot_harness/studio/lookdev.py#L311-L361)）
`audit_tscn_lookdev_quality()` 扫描 `.tscn` 与 `.gd`，强制检查四项指标：
- 是否存在 `ShaderMaterial` / `shader_type spatial`（数量 `< 1` 直接硬失败，阻止把白盒直接交付）；
- 是否存在自发光焦点（`emission_enabled` / `EMISSION`）；
- 3D 灯光数量是否 `>= 3`（确保多光源烘托金属高光）；
- 若 `ambient_light_energy > 0.45` 且墙面无 Shader，直接报错拦截“灰平泛白环境光”。

---

## 三、模块 2：2D HUD 防裁切审计器与 3D 透视防遮挡数学校验（`hud_audit.py`）

源码位置：[hud_audit.py](../src/godot_harness/studio/hud_audit.py)

### 3.1 2D HUD 视口溢出与重叠静态推理（[L87-L220](../src/godot_harness/studio/hud_audit.py#L87-L220)）
复现并根治了 B-v1 右下武器框向右溢出 `24px` 且撞上底部横幅的缺陷：
1. 正则提取每个 HUD `Control` 变量上的 `set_anchors_preset`、`anchor_*`、`offset_*`、`custom_minimum_size`、`grow_horizontal/vertical`。
2. **捕获 Godot 4 右锚定经典陷阱**：Godot 4 `Control` 默认 `grow_horizontal = GROW_DIRECTION_END`（向右生长）。当控件右锚定（`anchor_left = anchor_right = 1.0`）且盒宽 `offset_right - offset_left < custom_minimum_size.x` 时，若未显式设为 `Control.GROW_DIRECTION_BEGIN`，多出的宽度会直接冲出屏幕右侧！审计器在沙盒静态阶段即可精确算出溢出像素并报错。
3. **像素级矩形交集校验**：对所有具名数值锚点控件按目标分辨率（如 `1280×720`）换算全局 `Rect2`，调用 `audit_hud_rects()` 检测任意边越界（`> 2px`）或任意两面板重叠（`w > 2px 且 h > 2px`）。

### 3.2 3D 透视投影与立柱 Slab 遮挡算法（[L223-L418](../src/godot_harness/studio/hud_audit.py#L223-L418)）
零 Godot 进程依赖，在纯 Python 中按 Godot 4.x 右手系 Y-up `Camera3D`（`KEEP_HEIGHT` 垂直 FOV）严格投影：
1. **靶标屏幕分离度**：将全部初始展示靶投至 `1280×720` 像素平面，计算两两最小欧氏距离，确保 `>= 42px` 防画面拥挤贴叠（B-v2 实测达到 `63.8px`，较 A 组 `31.8px` 翻倍）。
2. **3D 记分牌防遮挡**：比较靶标与记分牌的相机深度 `depth`，若靶标在记分牌前方且屏幕投影圆侵入记分牌水平投影包围盒，立即报警（直接消灭 A 组“金靶盖住记分牌文字”的瑕疵）。
3. **侧墙标牌“三点采样 + Kay-Kajiya Slab”立柱遮挡检验**：3D 墙标（如 `10M`）并非零宽度质点，而是沿墙展开约 `1.1m` 的文字条。算法对每个墙标沿墙采样**近端、中心、远端三点**，分别做玩家眼位到采样点线段与全部承重立柱 AABB 的精确 3D Slab 相交检测（`t ∈ (0.02, 0.98)`），精准捕获 A 组实机中“`10M` 被立柱截掉一半变成 `0M`”的半遮挡问题。

---

## 四、模块 3：紧凑 L4 回显与一站式低开销 Preflight CLI（减 Token 税核心）

### 4.1 `ToolSearchHost(compact_readback=True)`（[tool_search.py](../src/godot_harness/mcp_host/tool_search.py#L340-L725)）
- **保留全部安全保障**：Layer 4 `TransactionMiddleware` 依然 100% 执行写前/写后 `__node_snapshot__` 完整比对与 `SILENT_NO_OP_DETECTED` 自动无痕回滚；
- **裁剪返回载荷**：在序列化返回给 LLM 前，剥离 `data` 与 `verification` 中的巨型 `before`/`after`/`baseline_value`/`readback_value` 整树快照，单次结构写回包体积从 `~3.5 KB` 降至 `< 0.6 KB`（缩减 **80%+**），且默认 `compact_readback=False` 保持对既有 181 项测试 100% 兼容。

### 4.2 一站式 CLI `Scripts/harness_preflight.py` 与 `AGENTS.md`
- 源码位置：[harness_preflight.py](../Scripts/harness_preflight.py) | [AGENTS.md](../AGENTS.md) | [SKILL.md](../.agents/skills/godot-game-build/SKILL.md)
- 将 B-v1 原本需要 Agent 反复读源码、手写 3 份胶水脚本、拍 5 张大图的工作流收敛为 **3 条标准子命令**：
  1. `blockout-qa`：一条命令跑完 4 元 Tool Search + Studio 3D 编译 + 紧凑 L1–L4 执行 + 仅抓 2 张高信息密度图（POV + 2×2 四视图）+ 3D 防遮挡投影审计；
  2. `lookdev-export`：一条命令导出 3 套 Godot 4.6 Spatial Shader 与高对比建筑细部/灯光方案；
  3. `audit-project`：一条命令完成全工程 `.gd` 的 L1 `SchemaValidator` 校验 + `.tscn` `load_steps`/引用/`Transform3D` 行列式审计 + 2D HUD 防溢出审查 + Look-Dev 材质品质门禁。

---

## 五、B-v2 盲测实证：升级前后硬指标对比

| 关键指标 | A 组（无 Harness 裸写） | B-v1（初版 Harness） | **B-v2（升级版 Harness v2）** | v2 相对 v1 改善 |
| :--- | :---: | :---: | :---: | :---: |
| 真机 31 项自动化试玩 | `30/31` (`96.8%`) | `31/31` (`100%`) | **`31/31` (`100%`)** | 保持满贯 |
| 地板 / 墙面材质 | 地板 Shader + 暗墙护墙板 | 纯色白盒（退化） | **3 套内嵌 Spatial Shader（地板网格 + 金属拼接墙板 + 吊顶）** | **彻底逆转白盒感** |
| 3D 记分牌 / `10M` 墙标遮挡 | 记分牌被挡、`10M` 被截半 | 无遮挡 | **0 遮挡（靶距 `63.8px`，翻倍领先 A 组）** | 更宽敞清晰 |
| 2D HUD 裁切 / 重叠 | `0 px` / `0` 对 | 右溢出 `24px` / 重叠 `1` 对 | **`0 px` / `0` 对** | **缺陷清零** |
| 静态 `.tscn` 可编辑规模 | `81` 行（脚本建场） | `636` 行 | **`899` 行（含 3 套 Shader 资源）** | 所见即所得更强 |
| 有效 Token（Uncached+Out） | `255,162` | `443,606` | **`310,465`**（Output `93,085` 低于 A 组 `-9.7%`） | **`-30.0%`** |
| 含缓存总 Token（Gross） | `2,351,623` | `5,224,767` | **`4,181,537`** | **`-20.0%`** |
| 墙钟耗时 | `856.0 s` | `1,139.0 s` | **`920.0 s`**（仅比 A 慢 `64s`） | **`-19.2%`** |
