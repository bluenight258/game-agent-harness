# 跨引擎 Agent Harness 合并设计（草案 v0.2）

- 日期：2026-12-10
- 状态：**v1.0，待主人批准**。已经过独立审阅员的"实现者视角"检查，审阅提出的 5 个问题已全部处理（见第 11、12 节）；批准后写实施计划
- 涉及仓库（均已提交并打 tag，工作区干净）：
  - UE5 版：`packages\gah_ue`，tag `v0.5.0`（提交 `8d91130`）
  - Godot 版：`packages\gah_godot`，tag `v0.5.0-paper-baseline`（提交 `62c4485`）、`v0.5.1-modality-multirun`（提交 `8fd7826`）

> 标注说明：**【已定】** 是主人在对话里明确说过的；**【提议】** 是奈奈代定的默认值，可以直接改；**【待定】** 必须主人拍板。

**v0.2 相对 v0.1 的变化**：两边基线已冻结（P0 的前半已完成）；新增第 7 节"共享精修协议规范"；补入 UE 的资产检索、Godot 的多轮实验与人工计时工具；补入一条新的实验教训（锁只能守住既有结构，守不住新增内容）。

---

## 1. 为什么要合并

1. **两边本来就是同一套骨架**：`gateway / scheduler / state / transactions / mcp_host / evals / workbench / adapters` 一一对应，`models.py` 里的 `RiskTier`、`ToolCallRequest`、`BudgetConfig` 几乎逐字相同。每改一处护栏要改两遍，并且已经在分叉。
2. **核心卖点两边各写了一份，口径还不同**：
   - UE：`structure_lock.py`（三级锁，厘米）、`ue_lookdev.py`、`gameplay_qa.py`（17 条物理射线）、`asset_catalog.py`（资产库语义加尺寸检索与替换）、`Scripts/ue_refine_cli.py`
   - Godot：`studio/refinement.py`（锁定审计、布局还原、5 项清单，米）、`studio/lookdev.py`、`studio/hud_audit.py`、`Scripts/harness_preflight.py`、`evals/time_human_graybox.py`

   同一个指标两边名字不同，5 项清单的条目名和判定方式也不同（见第 7.1 节）。
3. **论文价值**【已定：项目要出论文】：合并后可以写"同一套 Harness 核心不改，跨 UE5 与 Godot 两个引擎成立"。目前 UE 附录里四种输入的跨引擎数据要分别引用两个仓库，口径还得逐条注释，合并后可以由同一份代码在两个引擎上产出。

## 2. 目标、非目标、反目标

### 2.1 目标
1. 一个引擎无关的**核心包**：五层护栏、串行调度、事务回读框架、Tool Search、状态存储、评测框架、LLM 客户端。
2. 一份引擎无关的**场景中间表示（Scene IR）**：语义图元、三级锁、分区与标注、精修意图。锁定审计、布局还原、双向同步 Diff 都在 IR 上计算。
3. 一份**共享精修协议规范**：统一的指标名、5 项清单、命令行子命令（第 7 节）。
4. 两个**引擎包**（UE、Godot），各自负责适配器、工具目录、校验规则、坐标换算、几何编译、lookdev、资产扫描。
5. 一个**统一工作台**，可以切换引擎。
6. 一套**跨引擎评测**：同一道任务、同一份 IR，在两个引擎上各跑一遍。

### 2.2 非目标
- 不重写引擎端插件（UE 的 Remote Control / Python 翻译层、Godot 的 GDScript `EditorPlugin`），最多调整协议字段。
- 不强行统一两边全部规范工具，只统一"白模 / 同步 / 锁审计 / 精修 / 资产"这一组。
- 不在本次支持第三个引擎（但设计要经得起"加 Unity 会怎样"的思想实验）。
- 不改动两个旧仓库，包括其中已锁定的消融基线文件与历史报告。
- 不由 AI 代做需要真人的实验（人工搭白模计时、多人盲评），只提供工具和表格。

### 2.3 反目标（技术上跑通也算失败）
- 核心包里出现 `if engine == "ue"` 这类分支。
- 加一个引擎专属功能（比如 UE 的 C++ 编译租约）需要改核心包。
- 迁移后测试数量少于基线，或者四元工具 Token 数（UE `289` / Godot `290`）变化且没有解释。（跨引擎结果另起一篇论文【已定】，所以不要求逐个数字复现旧消融结果，但差异要记录并说明原因。）
- 论文里的跨引擎数字不是由合并后的代码真实跑出来的；或者把 (c)(d) 的"由输入保证"的几何精度当成实验发现。

## 3. 现状差异（决定了哪些能共享）

| 模块 | UE5 版 | Godot 版 | 归属 |
| :--- | :--- | :--- | :--- |
| `models.py` 风险等级 / 请求 / 预算 | 有 | 几乎相同 | 核心 |
| `gateway`：orchestrator / risk_gate / budget | 有 | 有 | 核心 |
| `gateway/schema_validator.py` | 6325 行（大量 UE API AST 规则） | 1447 行 | 核心出框架，规则进引擎包 |
| `scheduler`、`state` | 有 | 几乎相同 | 核心 |
| `transactions` | 快照、回读 | 多了分级快照 | 核心出流程，快照策略进引擎包 |
| `mcp_host/tool_search.py` | 有 | 有（多了 `compact_readback`） | 核心 |
| `ops/`（C++ 编译路由、租约、看门狗、日志环） | 有 | 无 | UE 包 |
| 2D 几何、TileMap、HUD 审计 | 无 | 有 | Godot 包（HUD 审计的判定逻辑可进核心） |
| 锁定审计、布局还原 | `structure_lock.py`（cm） | `refinement.py`（m） | **核心（基于 IR）** |
| 5 项精修清单 | `gameplay_qa.py` 百分制 | `refinement.py` 通过制 | 框架进核心，取证与阈值进引擎包 |
| 资产检索与替换 | `asset_catalog.py` | 无 | 打分与贴地计算进核心，资产扫描进引擎包 |
| 双向同步 | `workbench/level_sync.py` | `studio/level_sync.py` | Diff 进核心，节点读取进引擎包 |
| 视口截图、环拍、四视图 | 有 | 有 | 指标校验进核心，截图实现进引擎包 |
| 工作台服务端 / 前端 / `llm_client` | 端口 `8766` | 端口 `8776` | 核心（工作台包） |
| 四种输入实验 | UE 5.8.4 每组 `n = 1` | 两场景每组 `n = 3`，外加 `flash` 模型各 1 次，共 32 场 | 评测包统一跑法 |

**适配器接口对比**（两边的 `adapters/base.py`）：
- 共有 6 个：`connect`、`get_state`、`execute_serial`、`read_property`、`begin_transaction`、`end_transaction`
- 保存接口不同：UE 是 `save_assets` / `save_current_level`，Godot 是 `save_scene` / `save_resources`
- UE 独有：`modify_object`、`query_source_control`、`checkout_or_add`、`serialize_blueprint`
- Godot 独有：`query_node_lock`、`capture_viewport`、`probe_scene_nodes`

## 4. 三种合并方案

| 方案 | 做法 | 优点 | 缺点 |
| :--- | :--- | :--- | :--- |
| **A. 新建单仓库（核心 + 两个引擎包）** | 新仓库内分包，旧仓库冻结 | 跨引擎评测最容易，核心改一次两边生效；论文"同一份代码"最站得住 | 一次性迁移工作量最大 |
| **B. 抽出核心为独立 pip 包，旧仓库各自依赖** | 两个旧仓库保留，重复代码改为依赖核心包 | 对现有仓库扰动小 | 要动已冻结的旧仓库；三个仓库对齐版本；跨引擎评测要跨仓库拼装 |
| **C. 只统一规范，不合并代码** | 只写共享规范，两边各自实现 | 成本最低 | 代码继续两份，论文只能说"同一套设计" |

**【提议】选 A**。理由：主人要的是"少维护一份"和"论文能证明跨引擎"，B 和 C 各只解决一半；而且两边刚打好论文基线 tag，A 不需要再动旧仓库。第 7 节的共享规范其实就是 C 的内容，作为 A 的第一步先做。

## 5. 架构（方案 A）

```mermaid
flowchart TD
    WB["工作台：Flask 服务 + 前端 + 桌面壳 + 引擎切换"] --> CORE
    CLI["统一命令行 gah"] --> CORE
    MCP["MCP 网关 / stdio 桥"] --> CORE
    CORE["核心：L1-L5 护栏 / 串行调度 / 事务框架 / Tool Search / 状态 / LLM 客户端"] --> IR
    EV["评测：消融 / 黄金任务 / LLM 盲测 / 四种输入 / 跨引擎对比"] --> CORE
    IR["Scene IR + 精修协议：锁审计 / 布局还原 / 同步 Diff / 5 项清单框架 / 资产检索打分"] --> PACK
    PACK["EnginePack 接口"] --> UE["UE 包：RC 桥 / 无头 / Sim，AST 规则，GeometryScript，lookdev，资产扫描，C++ 编译租约"]
    PACK --> GD["Godot 包：EditorPlugin 桥 / 无头 / Sim，CSG 与 TileMap，lookdev，HUD 取证"]
```

### 5.1 【提议】仓库与包结构

```text
game_agent_harness/                 # 名字与位置待定（第 11 节）
├── packages/
│   ├── gah_core/        # models、gateway（含校验框架）、scheduler、transactions、state、mcp_host
│   ├── gah_ir/          # Scene IR、坐标框架接口、精修协议（锁审计 / 布局还原 / 同步 Diff / 清单框架 / 资产打分）
│   ├── gah_workbench/   # 服务端、前端静态资源、桌面壳、llm_client
│   ├── gah_evals/       # 消融、黄金任务、LLM 盲测、四种输入、跨引擎对比、人工计时与盲评表
│   ├── gah_ue/          # UE 引擎包（含 ops/）
│   └── gah_godot/       # Godot 引擎包
├── engines/
│   ├── ue5_project/HarnessSandbox/
│   └── godot_project/HarnessSandbox/
├── docs/                # 合并两边文档；每个引擎包保留自己的 gotchas；含共享精修协议规范
└── tests/               # core / ir / 每个引擎包 / 跨引擎
```

### 5.2 引擎适配器：公共接口 + 能力声明

- 公共接口：`connect`、`get_state`、`execute_serial`、`read_property`、`begin_transaction`、`end_transaction`、`save(scope)`（`scope` 取 `level` / `assets` / `scene` / `resources`）、`query_lock(ref)`、`capture_viewport(...)`、`read_scene_ir(prefix)`
- 独有功能通过 `capabilities()` 声明，例如 `source_control`、`blueprint`、`cpp_build`、`dim_2d`、`tilemap`、`asset_catalog`。Tool Search 和命令行自动隐藏当前引擎不支持的功能，核心不需要知道引擎名字。

### 5.3 `EnginePack` 接口（每个引擎包提供）

| 提供项 | 说明 |
| :--- | :--- |
| `adapter_factory(mode)` | `sim` / `headless` / `live` 三轨 |
| `tool_catalog()` | 本引擎的规范工具 Schema 与中文目录 |
| `validator_rules()` | 注入核心校验框架的规则 |
| `snapshot_strategy()` | 事务前态快照怎么取 |
| `coordinate_frame()` | IR 与引擎坐标双向换算 |
| `ir_compiler()` / `ir_reader()` | IR 生成引擎操作 / 从引擎读回 IR |
| `lookdev_recipes()` | 程序化材质与布光配方 |
| `checklist_evidence()` | 5 项清单在本引擎的取证方式（射线、HUD、材质统计等）与阈值 |
| `asset_scanner()`（可选） | 扫描本引擎资产库，输出统一的资产记录（名称、类别、包围盒、材质槽） |

## 6. 场景中间表示（Scene IR）

### 6.1 【提议】坐标约定
- 采用 **glTF 约定**：右手系、Y 向上、单位米。Godot 3D 换算接近恒等；UE 包负责换轴、翻转手性、乘 100。
- 往返测试：IR 到引擎再回到 IR，位置误差小于 `1e-6` 米，角度误差小于 `1e-6` 度。
- 2D（Godot 独有）放 P4 再定，用 `dimension: "2d"` 区分。

### 6.2 文档结构（示意）

```json
{
  "ir_version": 1,
  "dimension": "3d",
  "units": "m",
  "elements": [
    {
      "id": "north_wall",
      "kind": "wall",
      "transform": {"position": [0, 1.8, -5], "rotation_deg": [0, 0, 0], "extent": [16, 3.6, 0.3]},
      "params": {"thickness": 0.3},
      "lock": "locked",
      "floor": 0,
      "tags": ["structure"],
      "engine_ref": {"ue": "UEH_Studio_Arena_north_wall", "godot": "/root/Level/north_wall"}
    }
  ],
  "zones": [{"id": "z1", "label": "交叉火力区", "aabb": [[-7, 0, 1], [-1, 4, 5]]}],
  "labels": [{"id": "l1", "position": [0, 2.8, -5], "text": "弧形赛博拱门"}],
  "refinement_intent": ["lookdev_materials", "lighting_atmosphere"]
}
```

- `kind` 用两边词表并集：`wall`、`wall_boolean`、`curved_wall`、`floor`、`stair`、`opening`、`door`、`window`、`pillar`、`cover`、`light`、`spawn`、`target`、`prop`、`custom`，各引擎包声明自己支持哪些。
- `lock` 三级语义采用 UE 的定义【已定】：`locked` 严格零改动；`protected` 允许小幅调整或原地换成真实资产；`editable` 自由修改。执行期护栏对 `locked` 拦截修改和删除，对 `protected` 只拦截删除，修改是否超出容差由事后审计判定。
- 锁容差统一用米：`locked` 位置 `0.02 m`、旋转 `1°`、尺寸 `0.02 m`（取两边较严者）；`protected` 位置 `0.25 m`、高度相对 `25%`。

## 7. 共享精修协议规范（新增，P0 后半的产出）

这一节在新仓库里会单独成为一份规范文件，两个引擎包都必须遵守。

### 7.1 现状分叉

| 概念 | UE5 版 | Godot 版 |
| --- | --- | --- |
| 锁定结构被改动的比例 | `locked_violation_rate_pct` | `locked_mutation_rate_pct` |
| 5 项清单判定 | 每项 20 分，总分 100 | 每项通过 / 不通过 |
| 清单条目 | `lookdev_materials` / `lighting_exposure` / `prop_grounding` / `collision_navigation` / `gameplay_tactics` | `lookdev_materials` / `atmosphere_lighting` / `tactical_props_detail` / `collision_navigation` / `gameplay_sightlines_and_hud` |
| 命令行 | `Scripts/ue_refine_cli.py` | `Scripts/harness_preflight.py` |

### 7.2 【提议】统一定义

**几何指标**
| 统一名称 | 适用范围 | 含义 |
| --- | --- | --- |
| `locked_mutation_rate_pct` | 只用于拿到锁定基线的条件 | **只统计 `locked` 图元**被改动或删除的比例；输出 `locked_mutated` / `locked_deleted` / `locked_total` 计数。沿用 Godot 名称。注意：Godot 旧报告的分母包含 protected，新口径不含 |
| `protected_preserved_rate_pct` | 同上 | `protected` 图元保持在容差内（或合规原地换资产）的比例 |
| `gt_deviation_rate_pct` | 所有条件 | 相对真值几何偏离的比例；输出 `deviated` / `total` 计数。判定容差与匹配方式以 Godot 的裁判脚本为准（收进 `gah_evals`，见第 12 节） |
| `position_rmse_m`、`xz_rmse_m`、`mean_footprint_iou`、`room_size_error_pct` | 所有条件 | 布局还原，采用 Godot `compute_layout_fidelity` 的算法（按角色贪心最近邻匹配，3D RMSE 加俯视 IoU），它能覆盖 UE 地标匹配的功能；对直接拿到精确几何的条件，报告时标注"由输入保证" |

**5 项精修清单**（每项同时输出"通过 / 不通过"和"0 到 20 分"；是否通过只看硬性判据，分数用于细粒度比较。硬性判据以 Godot 现有阈值为起点，打分公式以 UE 现有公式为起点，具体数值在新仓库的规范文件里写死，并在 P0 结束时交主人过目，因为这属于研究口径）
| 统一 id | 含义 | 来源 |
| --- | --- | --- |
| `lookdev_materials` | 主表面不再是纯色白盒，有程序化或真实材质 | 两边同名 |
| `lighting_atmosphere` | 环境光受控、有后处理与主光 / 轮廓光 / 重点光 | 合并 `lighting_exposure` 与 `atmosphere_lighting` |
| `props_detail` | 在开放区域新增足够的道具与细节，不穿模、不堵路，贴地 | 合并 `prop_grounding` 与 `tactical_props_detail` |
| `collision_navigation` | 碰撞体完整，主动线与关键门洞射线通畅 | 两边同名 |
| `gameplay_sightlines_hud` | 视线无遮挡、掩体间距可通行、HUD 零裁切零重叠 | 合并 `gameplay_tactics` 与 `gameplay_sightlines_and_hud` |

**新增内容的合理性检查**：Godot 的 `flash` 实验里，(d) 组锁定结构零改动，但把新增的可编辑墙体转了 90°，挡住了门洞。这说明锁只能守住既有结构，新增内容还得靠清单和射线检查兜底。因此规范要求：`collision_navigation` 与 `gameplay_sightlines_hud` 必须覆盖 AI 新增的所有 `editable` 图元，不能只检查锁定结构。

**统一命令行**：`gah refine <子命令> --engine ue|godot`
`lock-snapshot`、`verify-lock`、`sync-from-engine`、`apply-lookdev`、`qa-audit`、`index-assets`、`search-assets`、`replace-assets`（后三个需要引擎声明 `asset_catalog` 能力）。

**旧报告兼容**：旧仓库不改。新仓库提供一张"旧名到新名"的对照表，并附一个转换脚本，把旧报告的 JSON 转成新口径。旧 JSON 里推不出来的字段（例如 UE 旧数据只有水平 `layout_rmse_cm`，推不出 3D RMSE、IoU、偏离率）一律记为 `N/A`，不估算。

## 8. 分阶段迁移与验收

| 阶段 | 内容 | 验收标准 |
| :--- | :--- | :--- |
| **P0 冻结基线与统一口径** | ~~两边提交并打 tag~~（已完成）；在新仓库写下第 7 节的共享规范与旧名对照表；记录两边测试数量、消融结果哈希、Token 基线 | 规范文件与基线记录文件落地 |
| **P1 抽核心** | 建新仓库；迁入 `gah_core`；两个引擎包先"原样搬入"，只把重复代码改为依赖核心 | 两套旧测试全部迁入并通过，数量不少于基线；Token 基线不变；同种子消融结果与旧基线对比并记录差异（不要求完全一致） |
| **P2 IR 与精修协议** | 实现 `gah_ir`、两个坐标框架、3D 白模读写；把 `structure_lock.py`、`refinement.py`、`gameplay_qa.py`、`asset_catalog.py` 中的通用部分按第 7 节的新口径实现；实现统一命令行 | 坐标往返测试通过；新口径有完整单元测试；在测试样例上与旧实现对比，**记录差异并说明原因，不要求一致**。测试样例：Godot 用从 `.harness/modality_ablation`、`.harness/modality_multirun`、`.harness/courtyard_ablation` 复制来的场景（记录哈希清单）；UE 没有留下实验场景，改用固定的 Sim 场景 |
| **P3 统一工作台** | 一个工作台，可切换引擎；创作工坊输出 IR | 两边旧工作台测试迁入并通过；同一张画板可以分别直出到两个引擎 |
| **P4 跨引擎评测** | 把 Godot 的赛博金库和听雨轩两个场景移植到 UE【已定】，两个引擎跑同样的两个场景；受试对象仍是 IDE 编程代理子会话【已定】，按书面协议执行并保存轨迹；仓库提供实验素材生成、裁判、指标、报告；补 2D；提供人工搭白模计时与多人盲评的工具和表格 | 书面协议文件落地；给定一组受试产出，**裁判、指标和报告能用一条命令重跑**并得到相同数字；需要真人的数据留空并注明，不由 AI 填写 |

每个阶段结束都能停：P1 做完就消除了重复维护，后面按论文需要再决定。

## 9. 硬约束（沿用两边现有约定）

- 所有服务只绑定 `127.0.0.1`，前端零外链 CDN
- 引擎桥端口：UE `30010` / `8000`，Godot `19090` / `19091`
- 本机环境：UE 5.8.4（`C:\UE58`）、Godot 4.6.1、Python 3.14
- 旧仓库与其中锁定的基线文件不改动；新仓库产生的新基线另存
- 现有安全护栏（PIE / Playtest 期间禁止存盘、双重标签清理、原子落盘、防目录穿越、零 `.uasset` 落盘的演示资产）全部保留，不允许在迁移中削弱
- 不伪造需要真人的实验数据

## 10. 留给实现者的细节

- 包内具体模块拆分与命名
- 两套测试怎么迁移（目录映射、共享 fixture）
- 统一工作台前端怎么合并两边的样式和视图；用一个端口还是按引擎分端口
- 资产检索打分的具体权重（沿用 UE 现值：语义 `0.72`、尺寸 `0.28`）
- CI 怎么跑（无 UE / 无 Godot 时自动降级为 Sim）

## 11. 主人已拍板的决定

1. **【已定】跨引擎结果另起一篇论文**：旧数字留在旧仓库，新仓库只保证测试通过；旧消融结果做对比记录即可，不要求逐个数字复现。
2. **【已定】新仓库**：`.`，先只在本地，不公开。
3. **【已定】旧仓库冻结**：只修严重 bug，新功能只进新仓库。
4. **【已定】受试对象**：仍是 IDE 里的编程代理子会话（与旧实验可比）；仓库只把裁判、指标、报告做成一条命令可重跑，受试运行按书面协议执行并保存轨迹。
5. **【已定】跨引擎场景**：把 Godot 的赛博金库和听雨轩移植到 UE，两个引擎跑同样的两个场景。
6. **【已定】protected 语义**：采用 UE 的定义（见第 6.2 节）。

## 12. 审阅后奔奈代定的事项（可以推翻）

1. **验收基准**：新仓库以第 7 节的统一定义为新标准；与两边旧实现只做差异记录，不要求一致（源于"另起一篇论文"的决定）。
2. **布局还原算法**：采用 Godot 的 `compute_layout_fidelity`；UE 的地标关键词匹配作为角色匹配的一种写法兼容。
3. **尺寸容差**：取较严的 `0.02 m`。
4. **裁判脚本来源**：`gt_deviation_rate_pct`、`xz_rmse_m` 等指标在旧仓库里没有代码，是另外两个对话的临时目录里的裁判脚本算的（例如 `.harness\legacy_artifacts\scratch\run_courtyard_ablation_judge.py`，以及 UE 侧 `...\session-01bc148b6aa6\scratch\four_input_exp\`）。这些脚本可以读到，将整理后收进 `gah_evals`，并去掉写死的绝对路径。
5. **测试样例**：Godot 未纳入 git 的实验场景目录复制进新仓库并记录哈希；UE 侧用固定 Sim 场景。
6. **引擎专属东西的去处**：UE 的 `skill_validator`、NeonRangeDemo、各类一键启动 `.bat`，Godot 的 `blockout-qa` / `audit-project` 子命令，都留在各自的引擎包里。
7. **Token 基线**：四元工具描述里的引擎名字由引擎包注入，保住 UE `289` / Godot `290`。
