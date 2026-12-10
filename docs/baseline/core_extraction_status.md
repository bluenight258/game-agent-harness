# 核心模块跨引擎相似度与迁移状态表

- 生成日期：2026-12-10
- 比较基线：
  - 模块 A（UE 侧）：`packages/gah_ue/src/ue_harness`（原样导入自 `ue5_agent_harness` tag `v0.5.0`，提交 `8d91130a035171fc4f4b18d697152fb97db3ef4d`）
  - 模块 B（Godot 侧）：`packages/gah_godot/src/godot_harness`（原样导入自 `godot_agent_harness` tag `v0.5.1-modality-multirun`，提交 `8fd7826766fb21e8afeb1fccdcf22bfd46e7146d`）
- 比较工具：`tools/diff_shared.py`（计划一任务 5 产出）

---

## 1. 比较方法与复现命令

### 1.1 AST 归一化比较口径

`tools/diff_shared.py` 的 `compare_modules(path_a, path_b, aliases=...)` 按以下规则比较两个模块的顶层定义（`ClassDef`、`FunctionDef`、`AsyncFunctionDef`、模块级 `Assign` / `AnnAssign`、`TypeAlias`）：

1. `ast.parse` 解析源码后，递归剥离模块、类、函数与异步函数体首条字符串常量文档字符串；若剥离后类体或函数体为空，则补入 `ast.Pass()`（从而消除纯文档字符串异常类或抽象方法与 `pass` 写法之间的表面差异）。
2. 按默认别名映射表统一替换标识符、`ImportFrom.module`（按 `.` 分段映射）、`alias.name`（按 `.` 分段映射）以及非 `Literal` / 非 `Annotated` 元数据位置的前向引用类型注解字符串，同时严格保留普通业务字符串字面量不作替换：
   - `"ue_harness" -> "PKG"`
   - `"godot_harness" -> "PKG"`
   - `"UEEngineAdapter" -> "EngineAdapter"`
   - `"GodotEngineAdapter" -> "EngineAdapter"`
3. 对每个顶层定义生成不含行号与列号属性的 `ast.dump(stmt, include_attributes=False)`（同一名称若在单文件顶层多次定义或重载，按出现顺序合并序列比对并稳定去重），输出四组列表：
   - `identical`：两边同名（或经别名映射后同名）且归一化 AST 完全一致；
   - `different`：两边均定义但归一化 AST 存在实质差异（如常量值、参数默认值、业务字符串或分支逻辑不同）；
   - `only_a`（下文记作 `only_ue`）：仅在 `ue_harness` 中定义的顶层符号；
   - `only_b`（下文记作 `only_godot`）：仅在 `godot_harness` 中定义的顶层符号。

### 1.2 复现命令

在仓库根目录执行（`$PY` 为 Python 3.14 解释器）：

```powershell
& $PY tools/diff_shared.py packages/gah_ue/src/ue_harness/<相对路径> packages/gah_godot/src/godot_harness/<相对路径>
```

如需机器可读 JSON 输出，可附加 `--json` 参数。

---

## 2. 计划一参考相似度与本阶段处理计划

下表为计划一给出的协调方参考文本 `difflib` 相似度与 P1 阶段处理边界（区间统一以“到”表示）：

| 模块 | 参考相似度 | 本阶段处理 | 当前状态 |
| --- | ---: | --- | --- |
| `state/task_store.py` | 1.00 | 迁移（任务 7） | **已完成迁移**（`92fd669`：显式 `ImportFrom` + `sys.modules` 模块对象别名） |
| `state/progress_log.py` | 0.99 | 迁移（任务 7） | **已完成迁移**（`92fd669`：显式 `ImportFrom` + `sys.modules` 模块对象别名） |
| `gateway/budget.py` | 0.97 | 迁移（任务 8） | **已完成迁移**（`17d47d6`：显式 `ImportFrom` + 具名子类参数化 `heavy_op_tools`） |
| `mcp_host/system_tools_server.py` | 0.95 | 迁移（任务 9） | **已完成迁移**（`6804f5e`：显式 `ImportFrom` + 具名子类参数化端口/应用名/动作清单/受保护路径前缀与租约标签） |
| `scheduler/serial_dispatcher.py` | 0.93 | 迁移（任务 8） | **已完成迁移**（`17d47d6`：显式 `ImportFrom` + 具名子类参数化工作线程名与批处理建议策略） |
| `models.py` | 0.81 | 只迁相同的定义（任务 6） | **已完成迁移**（`8f7ed48`：31 项共享定义迁入 `gah_core.models`，引擎侧显式 `ImportFrom` 重导出） |
| `config.py` | 0.67（行级实测） | 只迁相同的安全与阈值常量（任务 6） | **已完成迁移**（`8f7ed48`：7 项安全与阈值常量迁入 `gah_core.config`，引擎侧显式 `ImportFrom` 重导出） |
| `transactions/readback.py`、`mcp_host/tool_search.py`、`evals/golden_suite.py`、`workbench/desktop_shell.py` | 0.71 到 0.88 | 本阶段不动，记入后续 | 保持原位（P2–P4 规划） |
| `gateway/orchestrator.py`、`transactions/tx_middleware.py`、`gateway/schema_validator.py`、`workbench/llm_client.py`、`gateway/risk_gate.py` 等 | 0.11 到 0.61 | 本阶段不动，P2 以后按引擎钩子重构 | 保持原位（P2–P4 规划） |

---

## 3. 全量配对模块实测汇总表

### 3.1 同相对路径配对业务模块（24 对）

> 说明：下表中的行级 `difflib` 与 AST 分类计数均为核心抽取前（v0.5 导入基线 `da02bca`）对双引擎原始源码的实测快照；前 7 项已在 P1 任务 6 到任务 9 完成迁移。

| 相对路径 | 行级 `difflib` | `identical` 数 | `different` 数 | `only_ue` 数 | `only_godot` 数 | 阶段归属 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `state/task_store.py` | 1.00 | 10 | 0 | 0 | 0 | **已完成迁移**（P1 任务 7，`92fd669`：显式 `ImportFrom` + `sys.modules` 模块别名） |
| `state/progress_log.py` | 0.98 | 6 | 0 | 0 | 0 | **已完成迁移**（P1 任务 7，`92fd669`：显式 `ImportFrom` + `sys.modules` 模块别名） |
| `gateway/budget.py` | 0.97 | 1 | 1 | 0 | 0 | **已完成迁移**（P1 任务 8，`17d47d6`：显式 `ImportFrom` + 具名子类参数化重型工具集合） |
| `mcp_host/system_tools_server.py` | 0.95 | 3 | 2 | 0 | 0 | **已完成迁移**（P1 任务 9，`6804f5e`：显式 `ImportFrom` + 具名子类参数化端口、应用名与动作清单） |
| `scheduler/serial_dispatcher.py` | 0.93 | 3 | 1 | 0 | 0 | **已完成迁移**（P1 任务 8，`17d47d6`：显式 `ImportFrom` + 具名子类参数化线程名与批处理建议策略） |
| `models.py` | 0.80 | 31 | 3 | 8 | 5 | **已完成迁移**（P1 任务 6，`8f7ed48`：抽出 31 个相同数据类/枚举/异常，显式 `ImportFrom` 重导出） |
| `config.py` | 0.67 | 8 | 4 | 4 | 3 | **已完成迁移**（P1 任务 6，`8f7ed48`：抽出 7 个跨引擎安全与阈值常量，显式 `ImportFrom` 重导出） |
| `evals/golden_suite.py` | 0.89 | 2 | 5 | 0 | 0 | 暂不迁移（P4 评测包统一） |
| `workbench/desktop_shell.py` | 0.84 | 11 | 5 | 0 | 2 | 暂不迁移（P3 工作台包统一） |
| `transactions/readback.py` | 0.72 | 9 | 0 | 7 | 3 | 暂不迁移（核心数值 diff 9 项已完全相同，P2 抽入核心） |
| `mcp_host/tool_search.py` | 0.71 | 9 | 4 | 0 | 2 | 暂不迁移（含四元工具 Token 基线敏感文案，P2 以后按引擎注入） |
| `evals/ablation_runner.py` | 0.67 | 7 | 4 | 1 | 0 | 暂不迁移（P4 评测包统一） |
| `workbench/runtime.py` | 0.61 | 11 | 7 | 2 | 6 | 暂不迁移（P3 工作台包统一） |
| `gateway/risk_gate.py` | 0.59 | 2 | 11 | 4 | 7 | 暂不迁移（P2 以后按 `EnginePack` 规则钩子重构） |
| `adapters/base.py` | 0.59 | 0 | 1 | 0 | 0 | 暂不迁移（P2 建立统一 `EngineAdapter` + `capabilities()`） |
| `evals/report_generator.py` | 0.54 | 2 | 1 | 1 | 2 | 暂不迁移（P4 评测包统一） |
| `workbench/server.py` | 0.51 | 5 | 5 | 0 | 0 | 暂不迁移（P3 工作台包统一） |
| `transactions/tx_middleware.py` | 0.39 | 0 | 4 | 3 | 7 | 暂不迁移（P2 以后抽事务框架，快照策略留引擎包） |
| `evals/__main__.py` | 0.27 | 0 | 1 | 1 | 0 | 暂不迁移（P4 评测入口统一） |
| `gateway/orchestrator.py` | 0.25 | 0 | 1 | 0 | 0 | 暂不迁移（依赖五层引擎钩子，P2 以后重构） |
| `workbench/llm_client.py` | 0.17 | 20 | 5 | 13 | 1 | 暂不迁移（含 20 项完全相同的安全清洗/超时辅助，P3 抽入工作台核心） |
| `workbench/tool_zh_catalog.py` | 0.12 | 3 | 3 | 0 | 2 | 暂不迁移（工具中文目录属引擎包 `tool_catalog()`） |
| `gateway/schema_validator.py` | 0.11 | 6 | 5 | 22 | 49 | 暂不迁移（信封与回环正则 6 项相同，AST/GDScript 规则留引擎包） |
| `adapters/sim_adapter.py` | 0.09 | 0 | 0 | 3 | 6 | 不迁移（各引擎纯 Python 仿真后端，永久留引擎包） |

此外，9 对同路径 `__init__.py` 的比较结果如下：
- `state/__init__.py`、`scheduler/__init__.py`、`gateway/__init__.py`：`identical (1): __all__`（导出列表完全一致）。
- `__init__.py`、`mcp_host/__init__.py`、`transactions/__init__.py`、`adapters/__init__.py`、`evals/__init__.py`、`workbench/__init__.py`：`different (1): __all__`（导出各自的引擎专属类名或子模块）。

### 3.2 跨目录语义配对模块（设计文档第 3 节对应项，10 对）

Godot 包将创作工坊、精修审计、视口截图与双向同步独立在 `studio/` 子包，而 UE 包位于 `workbench/` 子包；适配器层各自命名了无头与在线桥模块：

| UE 模块路径 | Godot 模块路径 | `identical` 数 | `different` 数 | `only_ue` 数 | `only_godot` 数 | 后续阶段归属 |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| `workbench/level_sync.py` | `studio/level_sync.py` | 4 | 0 | 17 | 13 | P2：IR 双向同步 Diff 进 `gah_ir`，节点探查留引擎包 |
| `workbench/orbit_capture.py` | `studio/orbit_capture.py` | 3 | 4 | 7 | 3 | P2/P3：四宫格拼图与 GIF 编码统一，取景脚本留引擎包 |
| `workbench/viewport_capture.py` | `studio/viewport_capture.py` | 2 | 2 | 15 | 16 | P2/P3：亮度统计与 PNG 校验进核心，视口抓取留引擎包 |
| `workbench/ue_lookdev.py` | `studio/lookdev.py` | 0 | 0 | 3 | 11 | P2：`EnginePack.lookdev_recipes()` 各引擎独立配方 |
| `workbench/studio_recipes.py` | `studio/recipes.py` | 1 | 0 | 10 | 8 | P3：参数滑块描述共享，几何编译脚本留引擎包 |
| `workbench/studio.py` | `studio/studio_core.py` | 0 | 4 | 58 | 8 | P3：创作工坊统一输出 Scene IR |
| `workbench/structure_lock.py` | `studio/refinement.py` | 0 | 0 | 15 | 10 | P2：按共享精修协议 v1 在 `gah_ir` 统一三级锁与布局还原 |
| `workbench/gameplay_qa.py` | `studio/refinement.py` | 0 | 0 | 2 | 10 | P2：按共享精修协议 v1 统一 5 项清单硬判据与 0 到 20 分计分 |
| `adapters/ue5_headless.py` | `adapters/godot_headless.py` | 0 | 0 | 3 | 1 | 永久留各引擎包 |
| `adapters/ue5_live_bridge.py` | `adapters/godot_live_bridge.py` | 2 | 1 | 4 | 5 | 回环端口/主机解析可复用，桥接传输协议留各引擎包 |

---

## 4. P1 已完成迁移模块（Task 6–9）顶层符号明细与兼容层落地记录

本节完整记录计划一任务 6 到任务 9 已迁入 `packages/gah_core` 的 7 个模块在抽取前的顶层定义分类结果、代码级差异根因，以及实际落地的提交短 SHA 与双引擎兼容层机制。

### 4.1 `models.py`（任务 6：只迁相同的定义）

- **`identical`（共 31 项，全部迁入 `gah_core.models`）**：
  - 枚举与核心请求/配置数据类（9 项）：`RiskTier`、`ToolCallRequest`、`BudgetConfig`、`TaskEntry`、`HealthStatus`、`AdapterResult`、`SaveResult`、`StructuredError`、`GatewayResponse`
  - 统一异常基类与各层共享异常（22 项）：`HarnessError`、`SchemaValidationError`、`RiskGateError`、`SourceLockError`、`DestructiveApprovalRequiredError`、`BudgetError`、`BudgetExceededError`、`CircuitBreakerOpenError`、`InvalidTimeoutError`、`SerialSchedulerError`、`ConcurrentCallViolationError`、`TransactionError`、`TransactionWriteError`、`PersistenceError`、`StateIntegrityError`、`TaskStoreError`、`TaskNotFoundError`、`TaskValidationError`、`TaskTamperError`、`InvalidTaskTransitionError`、`ProgressLogError`、`ProgressLogCorruptedError`
- **`different`（共 3 项，保留在各引擎包 `models.py`）**：
  - `WriteVerificationResult`：UE 含 `object_path: str = ""` 与 `checked_out_paths: list[str]`；Godot 含 `node_path: str = ""`、`verification_tier: Literal["property", "node_snapshot", "file_sha256"] = "property"` 以及 `@property def object_path(self) -> str`。
  - `EngineRuntimeState`：UE 面向编辑器 PIE 与关卡包（`is_pie_active`、`open_level`、`dirty_packages`、`pie_instance_index`、`live_coding_enabled`、`pie_instance_id` 属性）；Godot 面向 Playtest 与场景树（`is_playtest_active`、`open_scene`、`dirty_scenes`、`editor_connected`、`godot_version`）。
  - `SilentNoOpError`：UE 构造关键字与字典键为 `object_path`；Godot 为 `node_path` 并提供 `object_path` 兼容只读属性。
- **`only_ue`（共 8 项，保留在 `ue_harness.models`）**：
  - `CompileDiagnostic`、`SourceControlState`、`CheckoutResult`、`PiePersistenceBlockedError`、`SourceControlLockError`、`SourceControlCheckoutError`、`PiePathMismatchError`、`ModifyObjectError`
- **`only_godot`（共 5 项，保留在 `godot_harness.models`）**：
  - `ScriptDiagnostic`、`PlaytestPersistenceBlockedError`、`NodeLockError`、`AdapterError`、`HeadlessRenderingUnavailableError`
- **任务 6 实施注意点**：
  1. 计划一要求核验的 `RiskTier`、`ToolCallRequest`、`BudgetConfig` 三者经 AST 比对均为 **100% `identical`**，无需做字段并集拆分。
  2. `GatewayResponse` 虽然两边 AST 完全一致，但其字段注解 `verification: WriteVerificationResult | None = None` 引用了留在引擎层的 `WriteVerificationResult`。由于 `gah_core.models` 启用 `from __future__ import annotations`，运行时实例化与 `dataclasses` 反射不受影响；若需兼容 `typing.get_type_hints(GatewayResponse)`，可在 `gah_core.models` 的 `if TYPE_CHECKING:` 块中声明 `WriteVerificationResult: TypeAlias = Any`（不形成任何引擎包导入，且不影响 `compare_modules` 判定的运行时类身份）。
- **P1 落地记录**：**已完成迁移**（提交 `8f7ed48`）。全部 31 项共享定义迁入 `gah_core.models`；`ue_harness.models` 与 `godot_harness.models` 均采用括号显式列名 `ImportFrom`（零 `import *`，兼容 `PaperConsistencyChecker` 静态 AST 扫描）重导出共享符号并保留各自差异/独有定义，跨三包类对象身份（`is`）完全一致；同时在双引擎顶层 `__init__.py` 补充了未全局安装态下定位同级 `../gah_core/src` 的路径兜底。

### 4.2 `config.py`（任务 6：抽出跨引擎安全与阈值常量）

- **`identical`（共 8 项）**：
  - 迁入 `gah_core.config` 的 7 个跨引擎安全与护栏阈值常量：
    `ALLOWED_LOOPBACK_HOST`（`"127.0.0.1"`）、`BANNED_LOCAL_HOSTS`（`frozenset({"localhost", "::1", "[::1]", "0.0.0.0"})`）、`DEFAULT_TIMEOUT_FLOOR_S`（`30.0`）、`HEAVY_TIMEOUT_FLOOR_S`（`120.0`）、`CIRCUIT_BREAKER_FAILURE_THRESHOLD`（`3`）、`BATCH_HOMOGENEOUS_THRESHOLD`（`5`）、`DESTRUCTIVE_ASSET_COUNT_THRESHOLD`（`10`）
  - 虽两边字面相同但属宿主本机环境路径、宜留在各引擎包（或作为非核心环境默认值）的常量（1 项）：`HOST_PYTHON_EXE`
- **`different`（共 4 项，保留在各引擎包 `config.py`）**：
  - `DEFAULT_ENDPOINTS`、`SOURCE_CODE_EXTENSIONS`、`DESTRUCTIVE_CONFIG_EXTENSIONS`、`HarnessConfig`
- **`only_ue`（共 4 项，保留在 `ue_harness.config`）**：
  - `UE_ROOT`、`UE_CMD_EXE`、`UE_PYTHON_EXE`、`ALLOWED_SOURCE_SUBDIR`
- **`only_godot`（共 3 项，保留在 `godot_harness.config`）**：
  - `PROTECTED_HARNESS_ADDON_PREFIX`、`DESTRUCTIVE_CONFIG_FILES`、`DESTRUCTIVE_INTERNAL_DIRS`
- **P1 落地记录**：**已完成迁移**（提交 `8f7ed48`）。7 个跨引擎安全与护栏阈值常量迁入 `gah_core.config`；`ue_harness.config` 与 `godot_harness.config` 采用显式列名 `ImportFrom`（零 `import *`）重导出，`HOST_PYTHON_EXE`、`HarnessConfig` 及各引擎专属配置项保留在各引擎包。

### 4.3 `state/task_store.py`（任务 7：`sys.modules` 模块别名迁移）

- **`identical`（共 10 项，占比 100%）**：
  `VALID_STATUSES`、`_LOCK_REGISTRY_GUARD`、`_TASK_STORE_LOCKS`、`_get_task_store_lock`、`_MissingTaskManifestError`、`_compute_immutable_hash`、`_compute_chain_hash`、`_atomic_write_json`、`_clone_entry`、`TaskStore`
- **`different`（0 项）**、**`only_ue`（0 项）**、**`only_godot`（0 项）**。
- **差异说明与迁移方案**：两边唯一区别是文件首行模块文档字符串（“双层防篡改封印”与“双层 SHA-256 防篡改封印”）及 `from <pkg>.models import ...`。内部依赖的 6 个模型/异常符号全部在 4.1 节 `gah_core.models` 的 `identical` 清单内，因此迁入 `gah_core.state.task_store` 后，两边引擎包均可直接使用 `sys.modules[__name__] = _impl` 模块对象别名，完美保持 `monkeypatch.setattr` 穿透语义。
- **P1 落地记录**：**已完成迁移**（提交 `92fd669`）。核心实现位于 `gah_core.state.task_store`；双引擎旧路径兼容层先通过显式列名 `from gah_core.state.task_store import VALID_STATUSES, TaskStore` 暴露静态 AST 符号（零 `import *`），再执行 `sys.modules[__name__] = _impl`，确保模块身份唯一、`monkeypatch` 穿透与进程内目录级 `RLock` 锁表共享。

### 4.4 `state/progress_log.py`（任务 7：`sys.modules` 模块别名迁移）

- **`identical`（共 6 项，占比 100%）**：
  `VALID_PROGRESS_EVENTS`、`_LOCK_REGISTRY_GUARD`、`_PROGRESS_LOG_LOCKS`、`_get_progress_log_lock`、`ProgressLogEntry`、`ProgressLog`
- **`different`（0 项）**、**`only_ue`（0 项）**、**`only_godot`（0 项）**。
- **差异说明与迁移方案**：行级 `difflib` 为 `0.98`（字符级 `0.99`）的原因仅是 `ProgressLog` 类文档字符串多了“单调”二字，以及 `tail()` 中 `raise ValueError(...)` 一行折为三行；剥离文档字符串后语法树 **100% 相同**。内部依赖仅 `ProgressLogCorruptedError`、`ProgressLogError` 与 `TaskStore`，同样可直接使用 `sys.modules[__name__] = _impl` 模块对象别名。
- **P1 落地记录**：**已完成迁移**（提交 `92fd669`）。核心实现位于 `gah_core.state.progress_log`；双引擎旧路径兼容层采用显式列名 `from gah_core.state.progress_log import VALID_PROGRESS_EVENTS, ProgressLog, ProgressLogEntry`（零 `import *`）配合 `sys.modules[__name__] = _impl` 模块对象别名。

### 4.5 `gateway/budget.py`（任务 8：参数化重型工具集合）

- **`identical`（共 1 项）**：`BudgetGuard`
- **`different`（共 1 项）**：`HEAVY_OP_TOOLS`
  - UE 值（7 项）：`{"compile_live_coding", "ubt_build", "clean_ubt_rebuild", "run_automation_tests", "run_data_validation", "render_offscreen_capture", "generate_project_files"}`
  - Godot 值（5 项）：`{"run_godot_tests", "run_godot_headless_check", "capture_orbit_turntable", "build_csg_boolean", "bake_navigation_mesh"}`
- **`only_ue`（0 项）**、**`only_godot`（0 项）**。
- **任务 8 关键警示（隐式模块级全局引用）**：
  虽然 `BudgetGuard` 类的归一化 AST 在两边完全一致，但 `BudgetGuard.resolve_timeout()` 内部通过词法作用域引用了模块级全局变量 `HEAVY_OP_TOOLS`（`if is_heavy or norm_tool in HEAVY_OP_TOOLS`）。若直接把 `BudgetGuard` 搬到 `gah_core.gateway.budget` 而不把 `heavy_op_tools` 参数化，所有通过核心类执行的调用都会绑定到核心模块自身的 `HEAVY_OP_TOOLS`，导致 Godot（或 UE）的重型工具丢失 `120.0s` 强制超时下限提升！因此任务 8 必须在 `BudgetGuard.__init__` 中增加关键字参数 `heavy_op_tools: frozenset[str] | set[str] | None = None`（实例保存 `self.heavy_op_tools`），并在各引擎兼容层注入本引擎的 `HEAVY_OP_TOOLS`（同时核查旧测试是否对 `budget` 做过模块级 `monkeypatch`）。
- **P1 落地记录**：**已完成迁移**（提交 `17d47d6`）。`gah_core.gateway.budget.BudgetGuard` 通过构造关键字参数 `heavy_op_tools` 参数化实例级重型工具集（非 `__init__` 方法零模块级词法引用）；双引擎兼容层采用显式 `ImportFrom`（零 `import *`）、保留各自模块级 `HEAVY_OP_TOOLS`（UE 7 项 / Godot 5 项），并定义显式具名签名同名子类 `class BudgetGuard(_CoreBudgetGuard)` 默认绑定本引擎 `HEAVY_OP_TOOLS`（经静态 AST 守卫扫描确认双引擎 85 个测试文件零模块级打桩）。

### 4.6 `scheduler/serial_dispatcher.py`（任务 8：参数化调度线程名与批处理建议策略）

- **`identical`（共 3 项）**：`T`、`DispatchResult`、`_QueuedTask`
- **`different`（共 1 项）**：`SerialDispatcher`
- **`only_ue`（0 项）**、**`only_godot`（0 项）**。
- **`SerialDispatcher` 内部全部 4 处 AST 差异明细**：
  1. **后台工作线程名**：UE 为 `"ue-game-thread-dispatcher"`；Godot 为 `"godot-main-thread-dispatcher"`。
  2. **免批处理提示并重置连续计数的批处理工具名集合**：UE 为 `{"execute_python"}`；Godot 为 `{"execute_gdscript", "batch_spawn_nodes_3d", "batch_spawn_nodes_2d"}`。
  3. **显式批量参数列表探测键**：UE 为 `("items", "actors", "asset_paths", "operations", "targets")`；Godot 为 `("items", "nodes", "node_paths", "resource_paths", "operations", "targets", "cells")`。
  4. **提示与异常文案模板**：
     - 批处理建议文案：UE 前缀为 `"BATCH_USE_EXECUTE_PYTHON"`、结尾建议 `"consolidate into a single 'execute_python' batch script."`；Godot 前缀为 `"BATCH_USE_GDSCRIPT_BATCH"`、结尾建议 `"consolidate into a batch tool or single 'execute_gdscript' script."`。
     - `REJECT` 并发碰撞异常文案：UE 为 `"Concurrent Game Thread call ..."`；Godot 为 `"Concurrent Godot main-thread call ..."`。
  - 以上 4 处均为纯常量配置差异，任务 8 可将其提炼为 `SerialDispatcher.__init__` 的关键字参数（默认取 UE 值，`batch_threshold` 默认从 `gah_core.config.BATCH_HOMOGENEOUS_THRESHOLD` 读取），两边引擎包兼容层以子类或包装绑定各自默认值。
- **P1 落地记录**：**已完成迁移**（提交 `17d47d6`）。`gah_core.scheduler.serial_dispatcher.SerialDispatcher` 从 `gah_core.config.BATCH_HOMOGENEOUS_THRESHOLD`（`5`）读取批处理阈值，并将 `worker_thread_name`、`batch_exempt_tools`、`batch_list_keys`、`batch_advisory_code`、`batch_advisory_guidance`、`thread_label` 全部提炼为仅限关键字参数；双引擎兼容层采用显式 `ImportFrom`（零 `import *`）重导出 `DispatchResult` 等共享符号，并通过显式具名签名同名子类 `class SerialDispatcher(_CoreSerialDispatcher)` 注入各自引擎默认值。

### 4.7 `mcp_host/system_tools_server.py`（任务 9：参数化端口、应用名与租约提示标签）

- **`identical`（共 3 项）**：`HIDDEN_SYSTEM_ACTIONS`、`MAX_LOG_TAIL_LINES`、`HiddenSystemToolsServer`
- **`different`（共 2 项）**：`SystemToolsServer`、`create_system_tools_app`
- **`only_ue`（0 项）**、**`only_godot`（0 项）**。
- **归一化 AST 逐行比对发现的全部差异（仅 4 处）**：
  1. **默认监听端口**：`SystemToolsServer.__init__` 与 `create_system_tools_app` 中 UE 默认 `port: int = 8765`，Godot 默认 `port: int = 8775`。
  2. **Flask 实例名称**：`_build_app()` 中 UE 为 `Flask("ue_harness.system_tools")`，Godot 为 `Flask("godot_harness.system_tools")`。
  3. **租约冲突/释放提示名词**：`_handle_acquire_lease()` 与 `_handle_release_lease()` 的错误字符串中 UE 使用 `"Build lease currently held by ..."` / `"No build lease is currently held."`，Godot 使用 `"Lease currently held by ..."` / `"No lease is currently held."`（`code` 字段两边完全一致，均为 `LEASE_HELD_BY_OTHER` / `LEASE_NOT_HELD`）。
  4. **一处等价条件表达式写法**：`ext.try_acquire(owner)` 分支 UE 写了临时变量 `ok = bool(...); if not ok:`，Godot 直接写 `if not bool(...):`，运行时语义完全等价。
- **任务 9 实施注意点**：
  - 按计划一任务 9 接口要求，核心模块新增 `validate_bind_host(host: str) -> str`（仅允许 `"127.0.0.1"`，拒绝 `"0.0.0.0"`、`"localhost"`、`"::1"` 等），将端口、应用名、允许动作集合 `allowed_actions`（默认 `HIDDEN_SYSTEM_ACTIONS`）、受保护路径前缀/租约名词等参数化；
  - 两个引擎包兼容层分别导出 `DEFAULT_SYSTEM_TOOLS_PORT = 8765`（UE）与 `DEFAULT_SYSTEM_TOOLS_PORT = 8775`（Godot），并注意同步重绑定 `HiddenSystemToolsServer = SystemToolsServer` 指向本引擎兼容子类/工厂。
- **P1 落地记录**：**已完成迁移**（提交 `6804f5e`）。`gah_core.mcp_host.system_tools_server` 导出 `validate_bind_host(host: str) -> str`（严格仅允许 `"127.0.0.1"`）与 `DEFAULT_SYSTEM_TOOLS_PORT = 8765`，并将 `port`、`app_name`、`allowed_actions`、`protected_path_prefixes` 与 `lease_label` 全面参数化；双引擎兼容层采用显式 `ImportFrom`（零 `import *`），分别导出 `DEFAULT_SYSTEM_TOOLS_PORT`（UE `8765` / Godot `8775`）与 `validate_bind_host`，通过显式具名签名子类 `class SystemToolsServer(_CoreSystemToolsServer)` 及工厂函数 `create_system_tools_app` 绑定引擎专属参数，并同步重绑定 `HiddenSystemToolsServer = SystemToolsServer`。

---

## 5. 本阶段不动的配对模块（P2–P4）顶层定义明细与独有模块盘点

### 5.1 中高相似度暂缓模块（0.71 到 0.89）

1. **`transactions/readback.py`**（行级 `difflib`：`0.72`）
   - `identical`（9 项）：`DEFAULT_ABS_TOL`、`DEFAULT_REL_TOL`、`UNSET`、`_is_numeric_non_bool`、`_validate_tolerance`、`values_equal`、`_scalar_diff`、`compute_diff`、`evaluate_write_readback`
   - `different`（0 项）：无
   - `only_ue`（7 项）：`_UEDPIE_PREFIX_RE`、`_OFPA_MARKERS`、`is_ofpa_path`、`is_level_actor_path`、`has_uedpie_prefix`、`strip_pie_prefix`、`resolve_runtime_object_path`
   - `only_godot`（3 项）：`NODE_SNAPSHOT_PROPERTY`、`FILE_SHA256_PROPERTY`、`compute_text_sha256`
   - 备注：全部 9 个通用数值容差比较与写后回读判定函数在两边 100% AST 相同，无任何 `different` 冲突，P2 抽事务框架时可零改动平移进核心。

2. **`mcp_host/tool_search.py`**（行级 `difflib`：`0.71`）
   - `identical`（9 项）：`HIDDEN_SYSTEM_TOOLS`、`_is_hidden_system_tool_ref`、`_tool`、`_to_plain_dict`、`_validate_batch_count`、`MCPHost`、`MCPToolSearchHost`、`ToolSearchServer`、`ToolSearchRegistry`
   - `different`（4 项）：`META_TOOLS`、`CANONICAL_TOOLSETS`、`_build_canonical_tool_schemas`、`ToolSearchHost`
   - `only_ue`（0 项）：无
   - `only_godot`（2 项）：`estimate_schema_tokens`、`compute_token_compression_stats`
   - 备注：`META_TOOLS` 描述文案直接决定四元工具首轮 Schema Token 基线（UE `289` / Godot `290`），后续合并时须由 `EnginePack` 注入引擎名以保持 Token 基线不变。

3. **`evals/golden_suite.py`**（行级 `difflib`：`0.89`）
   - `identical`（2 项）：`DEFAULT_GOLDEN_TASKS_REL`、`GoldenEvalSuite`
   - `different`（5 项）：`REQUIRED_DOMAIN_KEYWORDS`、`GoldenTask`、`validate_golden_task_list`、`load_golden_tasks`、`GoldenSuite`
   - `only_ue`（0 项）、`only_godot`（0 项）。

4. **`workbench/desktop_shell.py`**（行级 `difflib`：`0.84`）
   - `identical`（11 项）：`_WINDOW_BG_HEX`、`_STATIC_ICON_PATH`、`_INVALID_WIN_FILENAME_RE`、`_MAX_DOWNLOAD_FILENAME_LEN`、`_DARK_CHROME_QSS`、`_apply_windows_dark_titlebar`、`validate_loopback_ui_url`、`is_allowed_loopback_navigation_url`、`should_accept_loopback_download`、`_env_truthy`、`merge_chromium_flags`
   - `different`（5 项）：`DEFAULT_WINDOW_TITLE`、`sanitize_download_filename`、`ensure_qtwebengine_stability_flags`、`build_main_window`、`launch_desktop_shell`
   - `only_ue`（0 项）
   - `only_godot`（2 项）：`check_pyside6_webengine_available`、`run_embedded_desktop_app`

### 5.2 引擎强耦合暂缓模块（0.09 到 0.67）

- **`adapters/base.py`**（行级 `difflib`：`0.59`）
  - 经类名别名归一化后：`different`（1 项）：`EngineAdapter`。
  - 方法级核对（与设计文档第 3 节一致）：共有 `connect`、`get_state`、`execute_serial`、`read_property`、`begin_transaction`、`end_transaction` 6 个抽象方法；保存方法分别为 UE `save_assets` / `save_current_level` 与 Godot `save_scene` / `save_resources`；UE 独有 `modify_object`、`query_source_control`、`checkout_or_add`、`serialize_blueprint` 4 个方法；Godot 独有 `query_node_lock`、`capture_viewport`、`probe_scene_nodes` 3 个方法。
- **`gateway/orchestrator.py`**（行级 `difflib`：`0.25`）：`different`（1 项）：`HarnessOrchestrator`（`identical`、`only_ue`、`only_godot` 均为 0）。
- **`transactions/tx_middleware.py`**（行级 `difflib`：`0.39`）：`different` 4 项（`VALID_SAVE_POLICIES`、`_coerce_vector_for_readback`、`TransactionalWriteRequest`、`TransactionMiddleware`）；`only_ue` 3 项（`VALID_PIE_SAVE_BEHAVIORS`、`VALID_PIE_PATH_MODES`、`_VECTOR_PROPERTY_NAMES`）；`only_godot` 7 项（`VALID_PLAYTEST_SAVE_BEHAVIORS`、`TIER1_PROPERTY_TOOLS`、`TIER2_SNAPSHOT_TOOLS`、`TIER3_FILE_SHA256_TOOLS`、`_VECTOR_3D_PROP_NAMES`、`_VECTOR_2D_PROP_NAMES`、`infer_verification_tier`）。
- **`gateway/risk_gate.py`**（行级 `difflib`：`0.59`）：`identical` 2 项（`_normalize_tool_name`、`_default_approval_verifier`）；`different` 11 项（`READ_TOOLS`、`READ_PREFIXES`、`EXTERNAL_WRITE_TOOLS`、`DESTRUCTIVE_ASSET_TOOLS`、`DESTRUCTIVE_CONFIG_TOOLS`、`DESTRUCTIVE_ENGINE_TOOLS`、`SOURCE_WRITE_TOOLS`、`TRANSACTIONAL_WRITE_TOOLS`、`PATH_ARGUMENT_KEYS`、`DESTRUCTIVE_BATCH_PATH_KEYS`、`RiskGate`）；`only_ue` 4 项；`only_godot` 7 项。
- **`gateway/schema_validator.py`**（行级 `difflib`：`0.11`）：`identical` 6 项（`TOOL_CALL_ENVELOPE_SCHEMA`、`SCHEME_URL_RE`、`PROTO_REL_URL_RE`、`HOST_PORT_RE`、`_VERSION_TAG_HOST_RE`、`_LINE_SEPARATOR_CHARS`）；`different` 5 项（`ENDPOINT_KEYS`、`_has_control_or_format_chars`、`_NON_URL_FILE_EXTENSIONS`、`COORDINATE_META_KEYS`、`SchemaValidator`）；`only_ue` 22 项（UE Python AST 求值与禁用 API 规则）；`only_godot` 49 项（GDScript 静态折叠、禁用类与 `res://` 路径校验规则）。
- **`workbench/llm_client.py`**（行级 `difflib`：`0.17`）：`identical` 20 项（`_DEFAULT_OPENAI_BASE_URL`、`_DEFAULT_OPENAI_MODEL`、`_DEFAULT_GEMINI_BASE_URL`、`_DEFAULT_GEMINI_MODEL`、`_EXTERNAL_HTTP_TIMEOUT_S`、`_TEST_CONNECTION_TIMEOUT_S`、`_PNG_SIGNATURE`、`_MAX_ATTACHMENT_PNG_BYTES`、`LLMProviderError`、`ToolCallProposal`、`ProviderTurn`、`ChatTurnResult`、`_scrub_secret`、`_sanitize_tool_arguments`、`_is_loopback_http_url`、`_http_session_for_url`、`_strip_additional_properties`、`_extract_http_error_detail`、`_clamp_max_rounds`、`_clamp_temperature`）；`different` 5 项（`WORKBENCH_SYSTEM_PROMPT`、`_load_attachment_base64`、`OpenAICompatProvider`、`MockDemoProvider`、`WorkbenchChatEngine`）；`only_ue` 13 项（多图附件裁剪与 `GeminiRestProvider`）；`only_godot` 1 项（`GeminiProvider`）。
- **`workbench/runtime.py`**（行级 `difflib`：`0.61`）：`identical` 11 项、`different` 7 项、`only_ue` 2 项、`only_godot` 6 项。
- **`workbench/server.py`**（行级 `difflib`：`0.51`）：`identical` 5 项、`different` 5 项。
- **`workbench/tool_zh_catalog.py`**（行级 `difflib`：`0.12`）：`identical` 3 项、`different` 3 项、`only_godot` 2 项。
- **`evals/ablation_runner.py`**（行级 `difflib`：`0.67`）：`identical` 7 项、`different` 4 项、`only_ue` 1 项。
- **`evals/report_generator.py`**（行级 `difflib`：`0.54`）：`identical` 2 项、`different` 1 项、`only_ue` 1 项、`only_godot` 2 项。
- **`evals/__main__.py`**（行级 `difflib`：`0.27`）：`different` 1 项（`main`）、`only_ue` 1 项（`build_parser`）。
- **`adapters/sim_adapter.py`**（行级 `difflib`：`0.09`）：`only_ue` 3 项、`only_godot` 6 项。

### 5.3 单侧引擎独有模块清单（无跨引擎同名或语义配对，保留原包）

- **仅 `ue_harness` 拥有（18 个文件）**：
  - `ops/` 子包（7 个文件）：`__init__.py`、`build_router.py`、`compiler_parser.py`、`lease.py`、`log_ring.py`、`verification.py`、`watchdog.py`（C++ 编译路由、构建租约、日志环、进程看门狗）
  - `skill_validator/` 子包（3 个文件）：`__init__.py`、`__main__.py`、`validator.py`
  - `adapters/rc_python_translator.py`、`mcp_host/blueprint_serializer.py`
  - `workbench/asset_catalog.py`（打分算法与贴地偏移将在 P2 抽入 `gah_ir`，资产扫描留 UE 包）、`workbench/studio_geometry.py`、`workbench/studio_geometry_script.py`
  - `evals/consistency_checker.py`、`evals/live_ue_benchmark.py`、`evals/paper_consistency.py`
- **仅 `godot_harness` 拥有（11 个文件）**：
  - `adapters/godot_probe.py`
  - `studio/__init__.py`、`studio/models.py`、`studio/csg_builder.py`、`studio/geometry_2d.py`、`studio/geometry_3d.py`、`studio/hud_audit.py`（HUD 裁切/重叠纯几何判定可在 P2/P4 抽入核心）
  - `evals/dual_track_benchmark.py`、`evals/llm_e2e_runner.py`、`evals/llm_e2e_session.py`、`evals/llm_e2e_tasks.py`
