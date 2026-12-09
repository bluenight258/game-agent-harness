# 架构决策汇编（Architecture Decision Records）

本文档以结构化 ADR（Architecture Decision Record）形式记录 **`ue5_agent_harness`** 构建过程中的六项关键架构抉择，明确每项决策的背景、备选方案（Alternatives）与权衡后果（Trade-offs & Consequences）。

---

## ADR-01：混合三路由引擎接入架构（Sim + Headless + Live Bridge）

### 背景（Context）
研究原型需要同时满足两个冲突目标：一方面必须在毫秒级速度下完成数百次可重复消融实验与边界对抗测试；另一方面必须验证真实 **Unreal Engine 5.8.4**（`C:\UE58`）对 `.uproject`、Python `3.11.8` 子系统及 `127.0.0.1` 网络端点的真实兼容性。

### 决策（Decision）
在 `ue_harness.adapters.base.UEEngineAdapter` 抽象基类下并行实现三条适配路线：
1. `ue_harness.adapters.sim_adapter.SimUEAdapter`：高保真内存/JSON 确定性仿真器，精确建模 PIE 隔离（`UEDPIE_X_`）、OFPA/Source Control 锁、LIFO Undo 栈及静默空操作注入；
2. `ue_harness.adapters.ue5_headless.UE5HeadlessAdapter`：驱动 `C:\UE58\Engine\Binaries\Win64\UnrealEditor-Cmd.exe` 运行零 C++ 最小工程 `ue5_project/HarnessSandbox/HarnessSandbox.uproject`；
3. `ue_harness.adapters.ue5_live_bridge.UE5LiveBridgeAdapter`：支持 UE 5.8 官方 MCP（`127.0.0.1:8000`）、Remote Control（`127.0.0.1:30010` / WS `30020`）及 Python Remote Execution（`127.0.0.1:6776`）。

### 备选方案（Alternatives）
- **备选 A — 纯 C++ 自研编辑器插件**：所有实验依赖实时启动重型 UE 编辑器并编写自定义 C++ UMG/HTTP 模块，编译周期长且难以在不触发进程状态漂移下完成可复现消融。
- **备选 B — 仅 Remote Control HTTP**：缺乏统一事务/回读抽象层与离线快速回归能力，且在无头 CI 或受限沙盒环境无法独立运行。

### 权衡与后果（Trade-offs & Consequences）
- **正向后果**：消融实验与 Tier 1–4 回归可在数秒内确定性完成，同时通过统一 ABC 契约保证仿真语义与 UE 5.8.4 实机行为同构。
- **代价与约束**：需额外维护 `SimUEAdapter` 与真实 UE5 Python 载荷（`ue5_project/HarnessSandbox/Scripts/harness_ue_payloads.py`）的语义对齐，并遵循 `ue5_project/HarnessSandbox` 零 C++ MVP 边界（复杂 `UK2Node` 高频图操作未来仍需下沉至 `Plugins/` C++ 模块）。

---

## ADR-02：Game Thread 单通道 FIFO 串行调度与 `>= 5` 批量路由建议

### 背景（Context）
支持工具并行调用（Parallel Tool Calling）的现代 LLM 常在单轮响应中同时发出多个场景或蓝图写请求；而 UE5 `UObject`、`ScopedEditorTransaction` 及 `EditorActorSubsystem` 严格要求在 Game Thread 上串行修改，否则极易触发崩溃或撤销栈错乱。

### 决策（Decision）
在 Layer 3 引入 `ue_harness.scheduler.serial_dispatcher.SerialDispatcher`：
- 内部维护单一守护线程 `ue-game-thread-dispatcher` 与 FIFO 队列，强制保持 `max_concurrent_executions == 1`；
- 同时支持 `SERIALIZE`（透明排队屏蔽并发）与 `REJECT`（抛出 `ConcurrentCallViolationError`）两种碰撞策略；
- 当检测到显式 `is_homogeneous=True` 且 `batch_count >= 5`，或连续 `>= 5` 次同类写操作时，在返回中注入 `BATCH_USE_EXECUTE_PYTHON` 建议，引导模型收敛为单次 `execute_python` 批处理执行。

### 备选方案（Alternatives）
- **备选 A — 允许上层直接并发调用并依赖锁粒度微调**：UE5 编辑器内部状态耦合极高，细粒度锁无法消除跨系统事务交错与撤销顺序污染。
- **备选 B — 对所有并发请求一律直接报错拒绝**：虽能防竞态，但会频繁打断模型正常的多步规划节奏并消耗重试预算。

### 权衡与后果（Trade-offs & Consequences）
- **正向后果**：彻底消除了模型并发工具调用对 UE 主线程的竞态风险，同时通过 `>= 5` 阈值显著压缩批量场景摆件的交互轮次与 Token 消耗。
- **代价与约束**：长耗时命令会阻塞后续队列项等待，因此必须在 Layer 2B `ue_harness.gateway.budget.BudgetGuard` 中为重型操作强制设置 `>= 120s` 超时下限，并在编排器退出时通过 `close()` 优雅释放工作线程。

---

## ADR-03：`bEnableToolSearch=True` 元工具发现与 `8765` 隐藏系统通道隔离

### 背景（Context）
本原型共定义 16 个 UE5 语义子系统、50 项规范工具，且运行期还需高频执行健康探针、共享构建租约抢占与日志尾部拉取。若将全部工具与运维接口平铺进 MCP `tools/list`，不仅会一次性占用 14,343 字符（3,586 估算 Token）的上下文预算，还会诱导模型误调用底层租约与存活探针接口。

### 决策（Decision）
- 在 `ue_harness.mcp_host.tool_search.ToolSearchHost` 中默认开启 `bEnableToolSearch=True`，使 `tools/list` 仅暴露 4 个元工具（`list_toolsets`、`describe_toolsets`、`describe_tools`、`call_tool`），按需展开 16 个子系统；
- 对蓝图图谱提供 4 级序列化（`Minimal` / `Standard` / `Extended` / `Complete`）并设 5,000 节点硬上限（`ue_harness.mcp_host.blueprint_serializer.serialize_blueprint`）；
- 将 `health`、`acquire_lease`、`release_lease`、`tasks_snapshot`、`log_tail` 彻底隔离至 `ue_harness.mcp_host.system_tools_server.SystemToolsServer`（`POST http://127.0.0.1:8765/api/system-tools/`），在 MCP 层拦截任何对隐藏工具的调用（`HIDDEN_SYSTEM_TOOL_FORBIDDEN`）。

### 备选方案（Alternatives）
- **备选 A — 扁平暴露全部 50+5 项工具**：实现最简单，但每次会话初始上下文即承受全量 Schema 开销，且模型可能绕过网关直接操作构建租约。
- **备选 B — 拆分多个独立 MCP Server 进程**：增加端口管理与跨进程状态同步复杂度。

### 权衡与后果（Trade-offs & Consequences）
- **正向后果**：工具目录体积由 `14,343` 字符（`3,586` Token）降至 `1,156` 字符（`289` Token），Schema 占用削减 **`91.9%`**（字符比 `0.0806`），且系统管道达到 `0` MCP Token 零污染。
- **代价与约束**：正常发现流程在首次调用未知工具前会多出 1 到 2 轮 `describe_toolsets` / `describe_tools` 元调用开销；对于 5,200 节点级巨型蓝图，需优先引导使用 `Minimal`/`Standard` 深度以免响应体过大。

---

## ADR-04：基于 `git diff` 的 C++ 双轨编译路由与 5 步共享租约冷重建

### 背景（Context）
UE5 Live Coding 热重载仅能安全更新 `.cpp` 函数体内部逻辑；一旦改动涉及 `.h` 头文件、`UCLASS`/`UPROPERTY`/`UFUNCTION` 反射宏、构造函数 CDO（`CreateDefaultSubobject`）或新增/删除/重命名源码文件，继续使用 Live Coding 会导致隐蔽的 ABI 错位；同时若在 Live Coding 激活时运行 UBT，会触发 `MSB3073` 文件锁死失败。

### 决策（Decision）
在 `ue_harness.ops.build_router.BuildRouter` 中实现基于 `git status --porcelain -uall` 与 `git diff --unified=0` 的静态双轨分流器：
- 仅修改已有 `.cpp` 函数体时走 `LIVE_CODING`；
- 凡涉及 `.h`/`.hpp`/`.cs`/`.uproject`、反射宏、CDO 构造、新增/删除/重命名（`R`/`C`）文件时强制路由至 `COLD_UBT_REBUILD`，严格执行 5 步协议：保存并关闭编辑器 -> 清理僵尸 `UnrealEditor.exe`/`LiveCodingConsole.exe` -> 获取 `ue_harness.ops.lease.SharedBuildLease` 并按需执行 UBT `-projectfiles` + 完整构建 -> 重启编辑器并轮询 `/health` -> 运行 L2/L3 验证门禁。

### 备选方案（Alternatives）
- **备选 A — 每次修改一律全量 UBT 冷重编**：安全但单次等待分钟级重启，严重拖慢常规 `.cpp` 逻辑迭代速度。
- **备选 B — 完全交由人工或模型口头判断何时重启**：极易因漏判头文件宏变更或忘记杀除 `LiveCodingConsole.exe` 而陷入循环编译失败。

### 权衡与后果（Trade-offs & Consequences）
- **正向后果**：既保留了纯 `.cpp` 修改的秒级 Live Coding 敏捷性，又通过确定性 AST/Diff 规则与进程清理消除了 `MSB3073` 与反射 ABI 漂移。
- **代价与约束**：构建路由器强依赖工作区 Git 状态清洁度（需 `-uall` 展开未跟踪子目录），且在多代理并发场景下需等待 `SharedBuildLease` 互斥锁释放。

---

## ADR-05：AAIF 资产跨工具双写镜像校验替代受限沙盒 `mklink`

### 背景（Context）
AAIF 规范与不同编码助手生态要求根上下文同时支持 `AGENTS.md` 与 `CLAUDE.md`，技能目录同时支持 `.agents/skills/` 与 `.claude/skills/`。但在 Windows 受限沙盒环境中执行 `mklink /J`（NTFS Junction）与 `mklink /H`（硬链接）均会触发 `Access is denied`。

### 决策（Decision）
放弃对运行期临时创建 NTFS 链接的硬依赖，改为在仓库中维护字节级完全一致的镜像文件（`AGENTS.md` 与 `CLAUDE.md`，`.agents/skills/` 与 `.claude/skills/`），并由纯 Python 校验器 `ue_harness.skill_validator.validator.AAIFValidator` 同时兼容真 Junction 与镜像目录，逐字节比对所有文件防止内容漂移。

### 备选方案（Alternatives）
- **备选 A — 仅保留单份文件并要求开发者手动以管理员权限执行 `mklink`**：会导致无管理员权限或沙盒自动化环境中 E2E 与克隆构建开箱即挂。
- **备选 B — 运行期脚本动态复制覆盖**：可能掩盖手工误改导致的双份分叉问题。

### 权衡与后果（Trade-offs & Consequences）
- **正向后果**：实现了受限 Windows 沙盒与普通权限宿主机的零障碍跨工具兼容，`AAIFValidator` 可在 0.1 秒内完成 30 个文件的字节一致性与死链审计。
- **代价与约束**：修改任意 `AGENTS.md` 或技能文件时，必须同步更新对应镜像副本，否则会立即被 `AAIFValidator` 与单元测试拦截报错。

---

## ADR-06：独立盲盒 E2E 轨道 + AST/数值一致性自动化审计

### 背景（Context）
研究原型的学术可信度要求“实验数据、文档描述与仓库实现三者严格一致”，防止实现者在论文文档中写入未实测的夸张结论、过期路径、失效端口或裸命令陷阱。

### 决策（Decision）
建立两级解耦校验机制：
1. 独立需求驱动的盲盒 E2E 测试轨道（`tests/e2e/` Tier 1–4 覆盖 `F-01` 至 `F-16`），与各阶段 Worker 实现代码解耦；
2. 在 `src/ue_harness/evals/consistency_checker.py` 中实现 `ue_harness.evals.consistency_checker.PaperConsistencyChecker`（`ue_harness.evals.paper_consistency.verify_paper_consistency`），自动扫描 `docs/paper/*.md` 中的仓库路径存在性、相对链接、禁用占位词、围栏代码块裸 `python ` 陷阱、ADR 备选与权衡章节、UE `5.8.4` / `C:\UE58` / 5 端口配置、Python AST 符号存在性、`evals/results/*.json` 数值同步及 `tests/unit/` AST 测试总数一致度。

### 备选方案（Alternatives）
- **备选 A — 人工审阅论文 Markdown 文档**：在多轮迭代修改测试数或消融数据后，极易遗漏局部数字漂移或代码符号重命名。
- **备选 B — 仅在文档中静态嵌入一次性实验快照**：无法保证重跑 `evals/run_reproducible_evals.py` 后结论依然成立。

### 权衡与后果（Trade-offs & Consequences）
- **正向后果**：将“文档-代码-实验数据一致性”转化为可自动回归的布尔门禁（`check-paper`），杜绝口头断言。
- **代价与约束**：文档撰写与代码重构必须同步更新并重跑一致性校验器，任何指标或测试数量变动都会即时阻断验收直至对齐。
