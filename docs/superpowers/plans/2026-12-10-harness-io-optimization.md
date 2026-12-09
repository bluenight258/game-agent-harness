# Harness 输入输出开销优化实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 降低 Full Harness 相对裸工具的额外 Token 开销（Godot 真实 LLM 盲测中为 `+33.7%`：`668,933` 对 `500,215`），而不削弱任何护栏：L4 写后回读与静默空操作检测照常完整执行，只压缩返回给模型的内容。

**Architecture:** 先测量后优化。用旧会话记录做开销剖析，用黄金任务在 Sim 后端上做可重复的确定性测量；然后在 `gah_core` 中实现三项共享优化（回读压缩三档、发现往返提示、看图附件降分辨率），接入两个引擎包；最后回归测试并出前后对比报告。所有优化默认只在 MCP / 工作台入口开启，库默认行为不变，因此旧测试不受影响。

**Tech Stack:** Python 3.14、pytest、Pillow。

**Spec:** `docs/superpowers/specs/2026-12-10-unified-harness-design.md`；问题来源见 `packages/gah_godot/README.md`"真实 LLM 端到端盲测实测摘要"与 `packages/gah_godot/evals/results/ab_shooter_comparison.md`。

**前置条件：** 计划一的任务 6 已完成（`gah_core` 已存在且两个引擎包可从中导入）。任务 3 的 `diff` 档字段名需与计划一任务 4 确认后的规范一致。

## Global Constraints

- 新仓库：`.`；旧仓库只读。
- Python：`python`（记作 `$PY`）。
- 不改四元工具与规范工具的 Schema：首轮 Schema Token 必须保持 UE `289`、Godot `290`。
- 压缩只作用于"返回给模型的内容"；L4 回读断言、`SilentNoOpError` 回滚、审计事件环中记录的完整数据一律不变。
- 库默认 `readback_level = "full"`（与旧行为一致）；MCP 与工作台入口默认 `"diff"`，可用环境变量 `GAH_READBACK_LEVEL`（取值 `full` / `compact` / `diff`）覆盖，非法值报错并拒绝启动。
- 截图原图（PNG）照常落盘，视觉 QA 的亮度等指标在原图上计算；只有发给模型的附件做降分辨率。
- 验收目标没达到时，如实报告并停下来交主人决定，不得改测试或改口径凑数。

## Review Focus

1. **静默空操作的错误信息被一并压缩掉**：`SILENT_NO_OP_DETECTED` 等错误码与说明必须原样保留（任务 3、4 含测试）。
2. **`diff` 档在前后快照缺失时崩溃**：有些工具只有 `after` 没有 `before`，或者快照是列表而非字典；必须退化为不输出 `changes` 而不是抛异常（任务 3 含测试）。
3. **浮点舍入后把"有变化"变成"无变化"**：例如 `0.00004` 的改动在保留 4 位后看起来为零。`changes` 的判定在舍入前做，舍入只影响显示（任务 3 含测试）。
4. **图片降分辨率后变大**：简单的白模截图 PNG 很小，转 JPEG 反而更大。必须在 PNG 与 JPEG 中取字节更小者（任务 6 含测试）。
5. **环境变量写错导致悄悄退回 `full`**：非法取值必须报错（任务 4 含测试）。

---

## 文件结构

```text
packages/gah_core/src/gah_core/
├── readback/__init__.py
├── readback/compaction.py          # 回读压缩三档
├── mcp_host/hints.py               # 发现往返提示：相近工具名、期望参数结构
└── vision/__init__.py
    vision/encode.py                # 看图附件降分辨率与编码
packages/gah_core/tests/
├── test_compaction.py  test_hints.py  test_vision_encode.py
packages/gah_evals/src/gah_evals/perf/
├── __init__.py
├── io_profile.py                   # 旧会话开销剖析
└── golden_io.py                    # 黄金任务确定性测量
packages/gah_evals/fixtures/llm_e2e_sessions/   # 复制来的旧会话 session.json（不含 PNG）+ 哈希清单
docs/perf/
├── io_profile_baseline.md
└── io_optimization_report.md
```

修改：`packages/gah_godot/src/godot_harness/mcp_host/tool_search.py`、`packages/gah_ue/src/ue_harness/mcp_host/tool_search.py`、两个引擎包中构造工具检索对象的工作台运行时与 MCP 入口、两个引擎包的 `workbench/llm_client.py`。

---

### Task 1: 旧会话开销剖析

**Files:**
- Create: `packages/gah_evals/src/gah_evals/perf/io_profile.py`、`packages/gah_evals/tests/test_io_profile.py`、`packages/gah_evals/fixtures/llm_e2e_sessions/**`、`docs/perf/io_profile_baseline.md`

**Interfaces:**
- Consumes: `gah_evals.hash_manifest`（计划二任务 1；若计划二尚未执行，本任务一并创建该模块，接口相同）
- Produces: `profile_sessions(root: Path) -> dict`。读取 `root/*/session.json`，按 `arm`（目录名 `__` 后半部分）汇总，返回：
  ```text
  {"arms": {arm: {"sessions": int, "cumulative_io_tokens": int, "discovery_io_tokens": int,
                  "by_tool": {"<tool>:<inner_tool>": {"calls": int, "io_tokens": int, "mean": float, "p95": float}},
                  "adapter_state_bytes_mean": float}}}
  ```
  `discovery_io_tokens` 为 `tool_trace` 中 `is_discovery == true` 的 `io_tokens` 之和。
- 命令行：`& $PY -m gah_evals.perf.io_profile --root fixtures/llm_e2e_sessions --out ../../docs/perf/io_profile_baseline.md`

- [ ] **Step 1: 复制旧会话**：从 `packages\gah_godot\.harness\llm_e2e_sessions\` 复制所有 `session.json`（保持子目录名，不复制 `captures/`），生成 `MANIFEST.sha256.json`。
- [ ] **Step 2: 写失败测试**

```python
def test_totals_match_session_fields():
    r = profile_sessions(FX)
    for arm, a in r["arms"].items():
        expected = sum(json.loads(p.read_text(encoding="utf-8"))["cumulative_io_tokens"]
                       for p in FX.glob(f"*__{arm}/session.json"))
        assert a["cumulative_io_tokens"] == expected

def test_both_arms_present_with_six_sessions():
    r = profile_sessions(FX)
    assert set(r["arms"]) == {"baseline", "full_harness"}
    assert all(a["sessions"] == 6 for a in r["arms"].values())

def test_by_tool_sums_to_trace_total(): ...   # by_tool 的 io_tokens 之和 == 所有 tool_trace io_tokens 之和
```

- [ ] **Step 3 到 4: 确认失败、实现、确认通过**
- [ ] **Step 5: 生成剖析报告**：`io_profile_baseline.md` 列出两组的总量、发现调用占比、按工具排名前 10 的开销与均值。
- [ ] **Step 6: 提交**

```powershell
git add -A; git commit -m "perf(evals): 旧 LLM 盲测会话的输入输出开销剖析"
```

---

### Task 2: 黄金任务确定性测量

**Files:**
- Create: `packages/gah_evals/src/gah_evals/perf/golden_io.py`、`packages/gah_evals/tests/test_golden_io.py`

**Interfaces:**
- Produces: `measure_golden_io(engine: Literal["ue", "godot"], *, readback_level: Literal["full", "compact", "diff"]) -> dict`。
  - 两个引擎的 `evals/golden_tasks.json` 各有 18 个任务，每个任务定义一次调用（`toolset`、`action`、`arguments`）以及 `seed_state` 与 `inject_silent_noop`。按文件顺序，每个任务新建一个 Sim 适配器与 `ToolSearchHost`，用引擎包 `evals/ablation_runner.py` 里现有的播种与静默空操作注入逻辑准备状态（直接调用其函数，不重写），再通过 `ToolSearchHost` 的 `call_tool` 元工具发起这次调用；
  - 返回体计数沿用 `tool_search.py` 中 `estimate_schema_tokens` 的同一公式：`ceil(len(json.dumps(返回体, sort_keys=True, ensure_ascii=False)) / 4)`，封装为 `estimate_json_tokens(obj: Any) -> int` 放在 `golden_io.py`；
  - `passed` 的判定与 `ablation_runner` 对该任务 `assertions` 的判定一致；
  - 返回 `{"engine", "readback_level", "tasks": {task_id: {"calls": int, "response_tokens": int, "passed": bool}}, "total_response_tokens": int, "all_passed": bool}`。
  - 本任务在任务 4 之前完成，此时只支持 `readback_level="full"`；其他取值在任务 4 后生效，之前传入时抛 `NotImplementedError`。

- [ ] **Step 1: 写失败测试**

```python
def test_full_level_is_deterministic():
    a = measure_golden_io("godot", readback_level="full")
    b = measure_golden_io("godot", readback_level="full")
    assert a == b and a["all_passed"]

def test_ue_full_level_runs_all_golden_tasks():
    r = measure_golden_io("ue", readback_level="full")
    assert len(r["tasks"]) == 18 and r["total_response_tokens"] > 0

def test_estimate_json_tokens_formula():
    assert estimate_json_tokens({"a": 1}) == 2   # len('{"a": 1}') == 8 -> ceil(8/4) == 2
```

- [ ] **Step 2 到 4: 确认失败、实现、确认通过**
- [ ] **Step 5: 把两个引擎 `full` 档的结果写进 `io_profile_baseline.md` 的"确定性基线"小节**
- [ ] **Step 6: 提交**

```powershell
git add -A; git commit -m "perf(evals): 黄金任务在 Sim 后端上的确定性返回体测量"
```

---

### Task 3: 共享回读压缩 `gah_core.readback.compaction`

**Files:**
- Create: `packages/gah_core/src/gah_core/readback/__init__.py`、`.../readback/compaction.py`、`packages/gah_core/tests/test_compaction.py`

**Interfaces:**
- Produces:
  - `ReadbackLevel = Literal["full", "compact", "diff"]`
  - `SNAPSHOT_DATA_KEYS = ("before", "after", "before_snapshot", "after_snapshot", "baseline_snapshot", "readback_snapshot")`
  - `SNAPSHOT_VERIFICATION_KEYS = ("baseline_value", "readback_value", "expected_value", "before_value", "after_value", "before_snapshot", "after_snapshot")`（两组常量取自 Godot `tool_search.py` 现有紧凑模式）
  - `parse_readback_level(raw: str | None, *, default: ReadbackLevel) -> ReadbackLevel`：`None` 或空串返回 `default`；大小写不敏感；非法值抛 `ValueError`（中文说明合法取值）。
  - `compact_tool_response(data: dict | None, verification: dict | None, *, level: ReadbackLevel, max_changes: int = 20, float_digits: int = 4) -> tuple[dict | None, dict | None]`：
    - `full`：原样返回（同一对象内容，不复制也可）。
    - `compact`：删除上述键，`verification["compact"] = True`。
    - `diff`：在 `compact` 基础上，若 `data` 同时有 `before` 与 `after` 且都是字典（或 `before_snapshot` / `after_snapshot` 都是字典），递归比较叶子，生成 `data["changes"] = [{"path": "a.b[2].c", "before": ..., "after": ...}]`，按路径排序；超过 `max_changes` 时截断并写 `data["changes_truncated"] = 剩余条数`；是否有变化在舍入前判定，输出时浮点按 `float_digits` 舍入；快照不是字典时不生成 `changes`。`verification` 中保留其余全部键，并写 `verification["readback_level"] = "diff"`。
    - 任何档位都不得删除或改写 `error`、`code`、`message`、`passed`、`status` 类字段。

- [ ] **Step 1: 写失败测试**

```python
def test_full_is_identity(): ...
def test_compact_drops_snapshots_keeps_error():
    d, v = compact_tool_response({"before": {"x": 1}, "after": {"x": 1}, "error": {"code": "SILENT_NO_OP_DETECTED"}},
                                 {"readback_value": 1, "passed": False}, level="compact")
    assert "before" not in d and d["error"]["code"] == "SILENT_NO_OP_DETECTED"
    assert v == {"passed": False, "compact": True}

def test_diff_lists_changed_leaves_only():
    d, _ = compact_tool_response({"before": {"pos": [0.0, 1.0, 2.0], "name": "a"},
                                  "after":  {"pos": [0.0, 1.5, 2.0], "name": "a"}}, {}, level="diff")
    assert d["changes"] == [{"path": "pos[1]", "before": 1.0, "after": 1.5}]

def test_diff_detects_tiny_change_before_rounding():
    d, _ = compact_tool_response({"before": {"x": 0.0}, "after": {"x": 0.00004}}, {}, level="diff")
    assert len(d["changes"]) == 1 and d["changes"][0]["after"] == 0.0

def test_diff_truncates():
    before = {f"k{i}": 0 for i in range(30)}; after = {f"k{i}": 1 for i in range(30)}
    d, _ = compact_tool_response({"before": before, "after": after}, {}, level="diff", max_changes=20)
    assert len(d["changes"]) == 20 and d["changes_truncated"] == 10

def test_diff_with_missing_or_non_dict_snapshot_does_not_raise():
    d, _ = compact_tool_response({"after": {"x": 1}}, {}, level="diff")
    assert "changes" not in d
    d, _ = compact_tool_response({"before": [1], "after": [2]}, {}, level="diff")
    assert "changes" not in d

def test_parse_level():
    assert parse_readback_level(None, default="full") == "full"
    assert parse_readback_level("DIFF", default="full") == "diff"
    with pytest.raises(ValueError):
        parse_readback_level("tiny", default="full")
```

- [ ] **Step 2 到 4: 确认失败、实现、确认通过**

Run: `cd packages\gah_core; & $PY -m pytest tests/test_compaction.py -q`

- [ ] **Step 5: 提交**

```powershell
git add -A; git commit -m "perf(core): 共享写后回读压缩，支持 full / compact / diff 三档"
```

---

### Task 4: 两个引擎接入回读压缩

**Files:**
- Modify: `packages/gah_godot/src/godot_harness/mcp_host/tool_search.py`、`packages/gah_ue/src/ue_harness/mcp_host/tool_search.py`、两个引擎包中构造工具检索对象的工作台运行时与 MCP 入口（执行者用 `Select-String "ToolSearch\(|compact_readback" -Path packages\gah_*\src -Recurse` 定位）、`packages/gah_evals/src/gah_evals/perf/golden_io.py`（解除 `NotImplementedError`）
- Test: `packages/gah_godot/tests/unit/test_readback_level.py`、`packages/gah_ue/tests/unit/test_readback_level.py`

**Interfaces:**
- Consumes: `compact_tool_response`、`parse_readback_level`（任务 3）
- Produces:
  - 两个引擎的工具检索类 `ToolSearchHost` 的构造函数新增关键字参数 `readback_level: ReadbackLevel = "full"`；Godot 保留旧参数 `compact_readback: bool = False`，为 `True` 且未显式给 `readback_level` 时等价于 `"compact"`。
  - 工作台运行时与 MCP 入口：`readback_level = parse_readback_level(os.environ.get("GAH_READBACK_LEVEL"), default="diff")`。

- [ ] **Step 1: 写失败测试（两个引擎各一份，内容对称）**

```python
def test_default_library_level_is_full(): ...          # 不传参数时返回体与旧版一致（含 before/after）
def test_diff_level_returns_changes_not_snapshots(): ...# 在 Sim 上改一个属性，返回体有 changes、无 before/after
def test_silent_noop_error_survives_diff(): ...        # 触发静默空操作（写入与原值相同的值），error.code 仍为 SILENT_NO_OP_DETECTED
def test_env_invalid_value_refuses_start(monkeypatch): # GAH_READBACK_LEVEL=tiny 时入口构造抛 ValueError
def test_schema_tokens_unchanged(): ...                # 四元工具首轮 Token：UE 289 / Godot 290
```

- [ ] **Step 2 到 4: 确认失败、实现、确认通过**

Run: `cd .; & $PY tools/run_all_tests.py`
Expected: 退出码 `0`

- [ ] **Step 5: 提交**

```powershell
git add -A; git commit -m "perf(engines): UE 与 Godot 工具检索接入回读压缩，入口默认 diff 档"
```

---

### Task 5: 减少发现往返的错误提示

**Files:**
- Create: `packages/gah_core/src/gah_core/mcp_host/hints.py`、`packages/gah_core/tests/test_hints.py`
- Modify: 两个引擎包的 `mcp_host/tool_search.py`（`UNKNOWN_TOOL` 分支与参数校验失败分支）
- Test: `packages/gah_godot/tests/unit/test_discovery_hints.py`、`packages/gah_ue/tests/unit/test_discovery_hints.py`

**Interfaces:**
- Produces:
  - `suggest_tool_names(name: str, catalog: list[str], *, k: int = 3, cutoff: float = 0.6) -> list[str]`：基于 `difflib.get_close_matches`，大小写不敏感，结果保持目录中的原始大小写。
  - `with_hint(error: dict, *, did_you_mean: list[str] | None = None, expected_schema: dict | None = None) -> dict`：返回新字典，在 `error["hint"]` 下写入非空的提示项；两项都为空时原样返回。
  - 接入：`UNKNOWN_TOOL` 错误附 `did_you_mean`；参数校验失败（错误码以旧代码实际值为准，执行者在 `orchestrator.py` 与 `schema_validator.py` 中确认）附该工具的 `inputSchema` 作为 `expected_schema`，让模型不必再调 `describe_tools`。

- [ ] **Step 1: 写失败测试**

```python
def test_suggest_close_names():
    assert suggest_tool_names("spawn_actr", ["spawn_actor", "set_actor_property", "delete_actor"])[0] == "spawn_actor"

def test_no_hint_when_nothing_close():
    assert with_hint({"code": "UNKNOWN_TOOL"}, did_you_mean=[]) == {"code": "UNKNOWN_TOOL"}

# 引擎侧
def test_unknown_tool_error_has_did_you_mean(): ...
def test_invalid_args_error_has_expected_schema(): ...
def test_schema_tokens_unchanged(): ...
```

- [ ] **Step 2 到 4: 确认失败、实现、确认通过**
- [ ] **Step 5: 提交**

```powershell
git add -A; git commit -m "perf(core): 未知工具与参数错误附带相近名称和期望参数结构，减少发现往返"
```

---

### Task 6: 看图附件降分辨率

**Files:**
- Create: `packages/gah_core/src/gah_core/vision/__init__.py`、`.../vision/encode.py`、`packages/gah_core/tests/test_vision_encode.py`
- Modify: 两个引擎包 `workbench/llm_client.py` 中把截图编码为 base64 附件的位置（UE：`OpenAICompatProvider._format_messages`、`GeminiRestProvider._build_payload`；Godot：对应的同名或同职责函数）
- Modify: `packages/gah_core/pyproject.toml`（依赖加入 `pillow>=11.0`）

**Interfaces:**
- Produces: `encode_capture_for_llm(png_bytes: bytes, *, max_side: int = 960, jpeg_quality: int = 80) -> tuple[bytes, str]`
  - 长边大于 `max_side` 时等比缩小（`Image.LANCZOS`），否则不缩放；
  - 分别编码为 PNG（优化）与 JPEG（带透明通道时先合成到黑底），返回字节更小者及其 MIME（`"image/png"` 或 `"image/jpeg"`）；
  - 输入不是合法 PNG 时抛 `ValueError`。

- [ ] **Step 1: 写失败测试**

```python
def test_large_image_downscaled_to_max_side(): ...      # 1284x760 -> 长边 960，宽高比误差 < 1 像素
def test_small_image_not_upscaled(): ...                # 640x360 保持原尺寸
def test_never_larger_than_input(): ...                 # 用一张纯色 1280x720 PNG，输出字节 <= 输入字节
def test_alpha_image_jpeg_path_works(): ...
def test_invalid_input_raises(): ...
# 引擎侧：llm_client 构造的附件 MIME 与 encode_capture_for_llm 返回值一致，磁盘上的 PNG 未被改写
```

- [ ] **Step 2 到 4: 确认失败、实现、确认通过**
- [ ] **Step 5: 提交**

```powershell
git add -A; git commit -m "perf(core): 发给模型的截图附件按长边 960 降分辨率并选更小编码"
```

---

### Task 7: 回归测试与前后对比报告

**Files:**
- Create: `docs/perf/io_optimization_report.md`、`docs/perf/io_optimization_report.json`

- [ ] **Step 1: 全量回归**

Run: `& $PY tools/run_all_tests.py`
Expected: 退出码 `0`；UE、Godot 通过数不少于计划一记录的基线。

- [ ] **Step 2: 确定性对比**

对两个引擎分别运行 `measure_golden_io(..., readback_level="full")` 与 `"diff"`，报告每个任务与总量的返回体 Token，以及降幅百分比；`all_passed` 两档都必须为 `True`。
**验收目标：** `diff` 相对 `full` 的 `total_response_tokens` 降幅不低于 `40%`。未达到时如实写入报告，停下来交主人决定是否继续优化，不得修改测量方式。

- [ ] **Step 3: 真实 LLM 前后对比（需要主人确认模型与费用后执行）**

沿用 Godot 引擎包 `evals/run_llm_e2e_eval.py` 的 6 道任务，`full_harness` 组在 `GAH_READBACK_LEVEL=diff` 下每题跑 3 次，与 v0.5 的旧数字（新输入加输出 Token `668,933`、总通过率 `6/6`）对比。报告均值、标准差、通过率；通过率下降即判定为回退，需回报主人。

- [ ] **Step 4: 写报告并提交**

报告包含：剖析基线（任务 1）、确定性对比（Step 2）、真实 LLM 对比（Step 3，若未执行则写明原因）、每项优化各自的贡献（逐项开关测一次 `measure_golden_io`）、已知局限。

```powershell
git add -A; git commit -m "perf: 输入输出优化回归与前后对比报告"; git tag v0.1.1-io-opt
```
