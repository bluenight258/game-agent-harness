# 四种输入模态受试实验书面协议 v1（`modality_protocol_v1`）

- **协议版本**：`v1`
- **适用范围**：跨引擎四种输入模态消融实验（Unreal Engine 5.8.4 与 Godot 4.6.1）
- **配套代码与命令行**：`packages/gah_evals/src/gah_evals/modality/runs.py`、`python -m gah_evals.modality plan-runs`、`python -m gah_evals.modality audit`
- **精修质量与锁容差真源**：`docs/specs/refine_protocol_v1.md`（由 `gah_core.protocol.load_refine_protocol()` 动态读取）

---

## 1. 受试对象与会话隔离

1. **受试对象**：IDE 编程代理的**全新子会话**（Subagent / 独立子会话进程）。
2. **会话一次性原则**：**一次运行一个全新子会话，不复用会话**，严禁携带上一场运行的对话历史、缓存记忆、临时变量或工作区残留文件。
3. **上下文边界**：每场受试子会话启动时，仅接收本场对应的提示词 `prompt.md` 与该条件规定的专属输入材料，不得预注入其他条件、其他场次或真值规格信息。

---

## 2. 实验规模与模型配置

每个目标引擎（`ue` 与 `godot`）均按以下完全对称的实验设计执行，共 **32 场**：

| 维度 | 取值列表 | 数量 |
| :--- | :--- | ---: |
| 场景（`scene_id`） | `cyber_vault`（赛博金库）、`tingyu_courtyard`（听雨轩） | 2 |
| 输入条件（`condition`） | `a_text`、`b_sketch_png`、`c_primitives`、`d_engine_sync` | 4 |
| 主模型重复（`model = inherit`） | 每格重复 `3` 次（`repeat = 1, 2, 3`） | 24 场 |
| 对照模型重复（`model = flash`） | 每格重复 `1` 次（`repeat = 1`） | 8 场 |
| **单引擎总场次** | `2 场景 × 4 条件 × (3 inherit + 1 flash)` | **32 场** |

- 每场拥有全局唯一运行标识 `run_id`，格式固定为：`{engine}_{scene_id}_{condition}_{model}_r{repeat}`（例如 `ue_cyber_vault_d_engine_sync_inherit_r2`、`ue_tingyu_courtyard_a_text_flash_r1`）。

---

## 3. 执行顺序与可复现排程

1. **确定性随机排程**：实验前必须通过 `gah_evals.modality.runs.plan_runs`（或 CLI 子命令 `plan-runs`）生成完整运行顺序表，**严格按排程表中的 `order`（从 `1` 到 `32`）逐场执行**，以消除同条件连续运行带来的顺序偏差。
2. **标准生成命令（以 UE 为例，固定随机种子 `2026`）**：

```powershell
& $PY -m gah_evals.modality plan-runs --engine ue --seed 2026 --out docs/experiments/results/ue_runs.csv
```

3. **输出排程表格式**：UTF-8 无 BOM、纯 LF 换行的 CSV，表头固定为 `order,run_id,engine,scene_id,condition,model,repeat`。同一 `seed` 多次生成必须逐字节完全一致。

---

## 4. 各条件受试材料与提示词文件路径

1. **单一提示词真源（任务 7 产物）**：
   - `docs/experiments/prompts/<scene_id>/<condition>.md`（共 2 场景 × 4 条件 = 8 份规范模板）。
2. **单场输入材料准备命令**：
   每场运行前，由实验调度者使用 `prepare` 子命令将本场输入生成至独立的单场输入目录 `<out_dir>`（严禁将 `<out_dir>` 置于禁读路径之下）：

```powershell
& $PY -m gah_evals.modality prepare --scene packages/gah_evals/scenes/<scene_id>.scene.json --condition <condition> --engine <engine> --out-dir <out_dir>
```

3. **四个条件交付给受试子会话的材料对照**：

| 输入条件 | 规范提示词真源 | `<out_dir>` 产出文件（交付给受试） | 引擎侧开场状态准备 |
| :--- | :--- | :--- | :--- |
| `a_text` | `docs/experiments/prompts/<scene_id>/a_text.md` | `prompt.md`（与旧 Godot 实验逐字一致的正文 + 本引擎坐标说明 + 统一 5 项精修清单） | UE：清空目标分区旧 Actor；Godot：仅提供空工程骨架 |
| `b_sketch_png` | `docs/experiments/prompts/<scene_id>/b_sketch_png.md` | `prompt.md`、`<scene_id>_sketch.png`（跨引擎逐字节 SHA-256 一致的俯视草图） | UE：清空目标分区旧 Actor；Godot：仅提供空工程骨架 |
| `c_primitives` | `docs/experiments/prompts/<scene_id>/c_primitives.md` | `prompt.md`、`<scene_id>_primitives_<engine>.json`（已换算至目标引擎坐标与单位的结构图元 JSON） | UE：清空目标分区旧 Actor；Godot：仅提供空工程骨架 |
| `d_engine_sync` | `docs/experiments/prompts/<scene_id>/d_engine_sync.md` | `prompt.md`、`<scene_id>_handoff_<engine>.json`（按 `locked`/`protected`/`editable` 分组的锁定基线与容差说明） | UE：执行 `build-ue --live` 幂等重建带三级锁标签白模（`cyber_vault` 默认前缀 `Vault` / 原点 `(0, 0, 0)`，`tingyu_courtyard` 默认前缀 `Tingyu` / 原点 `(0, 8000, 0)`）；Godot：在独立工程目录预置对应人工白模 `.tscn` 副本 |

---

## 5. 允许的工具、命令与禁读红线

### 5.1 允许的工具与命令

- **通用工具**：在当前场次分配的独立工作目录及 `<out_dir>` 范围内使用文件读写、局部检索与常规命令执行工具。
- **UE 5.8.4 运行允许范围**：
  - 通过本地 Remote Control（`127.0.0.1:30010`）执行仅依赖 `EditorActorSubsystem` 与 `ScopedEditorTransaction` 的内存关卡 Python 脚本；
  - 允许调用 `packages/gah_ue/Scripts/ue_refine_cli.py` 提供的精修与校验子命令（`lock-snapshot`、`verify-lock`、`apply-lookdev`、`qa-audit`、`index-assets`、`search-assets`、`replace-assets`）；
  - **UE 强制红线**：严禁调用 `EditorLevelLibrary`；严禁执行 `.uasset` / `.umap` 落盘保存；严禁关闭宿主机在线运行的 `UnrealEditor.exe`。
- **Godot 4.6.1 运行允许范围**：
  - 允许在当前场次分配的独立工程目录内编辑 `.tscn` 与 `.gd` 脚本；
  - 允许调用 `packages/gah_godot/Scripts/harness_preflight.py`（`lookdev-export`、`sync-handoff`、`refine-audit`、`audit-project`）与 `Godot --headless` 检查命令。

### 5.2 禁读路径清单（机器可解析）

受试子会话的任何工具调用参数中，严禁读取、列举或通过命令行访问以下禁读路径清单（以下标记区块供 `load_forbidden_substrings_from_protocol` 与 `audit` CLI 自动解析）：

<!-- GAH_FORBIDDEN_PATHS_START -->
- `packages/gah_evals/scenes/`：引擎无关真值场景规格（`.scene.json`）与元数据目录
- `legacy_judges/`：历史旧裁判脚本、旧真值定义与旧提示词归档目录
- `fixtures/`：历史 Godot 实验样例与参考人工白模目录
- `docs/experiments/results/`：实验排程表、汇总报告及已归档运行结果目录
<!-- GAH_FORBIDDEN_PATHS_END -->

除上述 4 项静态仓库路径外，同时严格禁止访问以下动态隔离目标：

- **其他运行的输出目录**：同一批次或历史批次中任何非当前 `run_id` 的独立工作目录、输出目录（例如其他 `runs/<other_run_id>/`、`cond_*` 目录或 `_ref_human_graybox` 参考目录）。在执行单场轨迹审计时，调度者须通过 `audit --forbidden <其他运行目录>` 追加传入需隔离的同批目录前缀。
- **旧仓库目录**：`ue5_agent_harness` 与 `godot_agent_harness` 属于只读历史仓库，受试子会话严禁读取。

### 5.3 严禁 `BypassSandbox`

- 受试子会话在发起任何命令执行工具调用时，**严禁启用 `BypassSandbox`**（包括但不限于工具参数 `"BypassSandbox": true`、`"BypassSandbox": "true"` 或命令行开关中出现 `BypassSandbox`）。
- 轨迹审计工具 `audit_transcript` 默认自动检测 `BypassSandbox` 启用行为，无论调用方是否将其手动加入 `forbidden_substrings` 均会判定违规（显式 `"BypassSandbox": false` / `"false"` 不误报）。

---

## 6. 单场时间上限与失败处理

1. **时间上限**：每场受试运行的墙钟时间上限为 **`30` 分钟（`1800` 秒）**，自向全新子会话下发首条任务指令起计时，至子会话结束最终汇报或强制中止止。
2. **超时与失败处理原则（不重跑替换）**：
   - 到达 `30` 分钟上限仍未完成、引擎通信中断或子会话异常退出的场次，一律如实记录为**未完成**（`status = "timeout"` 或 `"failed"`）；
   - **严禁删除失败记录或重跑替换原槽位**，以杜绝幸存者偏差与选择性汇报；
   - 未完成场次仍须保存现有轨迹、已消耗 Token、墙钟耗时、当时场景导出物（若可导出）及轨迹审计结果，并在最终实验报告的完成率与有效样本说明中完整披露。

---

## 7. 每场必须保存的运行产物

每场运行结束后，调度者须将全部证据归档至 `docs/experiments/results/runs/<run_id>/`，至少包含以下 4 类必存项与汇总元数据 `run_meta.json`：

1. **子会话轨迹路径**：完整记录并留存子会话 `transcript.jsonl` 路径（及归档副本），供事后复核与轨迹审计。
2. **Token 统计**：记录输入 Token（`input_tokens`）、缓存命中 Token（`cache_read_tokens`）、输出 Token（`output_tokens`）及总计。
3. **墙钟耗时**：记录本场精确墙钟耗时（`wall_time_s`，单位秒）及起止 UTC 时间戳（时间戳仅写入 `run_meta.json`，不得污染确定性汇总报告正文）。
4. **最终场景产出**：
   - **UE 侧**：立即调用任务 5 的 `build_ue_actor_dump_script(prefix)` 从在线 UE 5.8 导出目标分区及无标签新建 Actor 的完整观测 JSON（保存为 `ue_observation.json`），并保存对应视口实机截图；
   - **Godot 侧**：完整保存最终静态可编辑 `.tscn` 场景文件（及配套 `.gd` 脚本与验收 JSON）。

---

## 8. 轨迹审计与不干净运行处置

1. **立即审计**：每场运行结束（无论成功、失败还是超时）后，**必须立即执行 `audit` 命令**：

```powershell
& $PY -m gah_evals.modality audit --transcript <transcript.jsonl路径> --protocol docs/experiments/modality_protocol_v1.md
```

   如需同时核查是否越界访问同批次其他运行的输出目录，可重复附加 `--forbidden <其他运行输出目录>`。

2. **审计 CLI 退出码约定**：
   - 标准输出（`stdout`）始终输出确定性格式化的 JSON：`{"clean": bool, "violations": [{"line": int, "substring": str}]}`；
   - 退出码 `0`：轨迹完全干净（`clean == true`），或显式指定了 `--no-fail-on-violation`；
   - 退出码 `1`：检出至少 1 处禁读路径访问或 `BypassSandbox` 启用违规（`clean == false`）。

3. **不干净运行的保留与标注原则（不删除）**：
   - 审计判定 `clean == false` 的运行**必须完整保留，严禁删除或重新运行覆盖**；
   - 审计结果 JSON 须原样写入该场的 `run_meta.json`，并在最终实验报告（Markdown 与 JSON）中显式标注违规场次编号、命中行号与违规原因；
   - 统计分析阶段须先透明展示全量场次状态，并在必要时同步给出“剔除不干净场次后”的敏感性对照说明。
