# 跨引擎 Harness 合并第一步（P0 + P1）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 建立新仓库 `game_agent_harness`，冻结并记录两个旧仓库的基线，写下共享精修协议规范，然后把两边几乎相同的模块抽成共享核心包 `gah_core`，两套旧测试全部照常通过。

**Architecture:** 单仓库多包。两个引擎包先用 `git archive` 从旧仓库的 tag 原样导入（目录结构与旧仓库根目录完全一致，保证测试里 `Path(__file__).parents[2]` 仍指向包根）；随后只把"去掉文档字符串后语法树完全相同"或"差异只是常量"的模块迁到 `gah_core`，引擎包里留兼容层。差异大的模块（orchestrator、tx_middleware、schema_validator、llm_client 等）本阶段不动。

**Tech Stack:** Python 3.14、pytest、Git、PowerShell 5.1。

**Spec:** `docs/superpowers/specs/2026-12-10-unified-harness-design.md`（由任务 1 从 `.harness\legacy_artifacts\unified_harness_design_draft.md` 复制进来）。执行者必须同时阅读设计文档。

## Global Constraints

- 新仓库根目录：`.`，只在本地，不推送远端。
- 旧仓库只读：`packages\gah_ue`（tag `v0.5.0`）、`packages\gah_godot`（tag `v0.5.1-modality-multirun`）。任何任务都不得修改它们的文件、提交或 tag。
- Python 解释器：`python`（下文记作 `$PY`）。
- 引擎包导入名保持不变：UE 仍是 `ue_harness`，Godot 仍是 `godot_harness`；新核心导入名为 `gah_core`。
- 每个包单独跑 pytest（两个引擎包的测试文件名大量重名，不能在根目录一次性收集）。
- 所有服务只绑定 `127.0.0.1`；前端零外链 CDN（导入后不改动，保持现状即可）。
- 四元工具首轮 Schema Token 基线：UE `289`、Godot `290`，本计划结束时必须不变。
- 代码注释、文档字符串、新文档使用简体中文；Markdown 中不得出现裸半角波浪号（区间用"到"或 `–`）。
- 跨引擎结果另起一篇论文：旧消融数字只做对比记录，不要求复现一致，但差异必须记录并说明。

## Review Focus

1. **测试里对模块级属性做 monkeypatch**：兼容层若只是 `from gah_core... import *`，`monkeypatch.setattr("ue_harness.state.task_store.xxx", ...)` 会打在旧模块上而失效。完全相同的模块必须用 `sys.modules` 别名，让旧导入路径拿到同一个模块对象（任务 7、8 含对应测试）。
2. **类身份**：`ue_harness.models.ToolCallRequest` 与 `gah_core.models.ToolCallRequest` 必须是同一个类对象，否则 `isinstance` 与 `dataclasses.replace` 跨包会出错（任务 6 含身份测试）。
3. **导入顺序与循环导入**：`gah_core` 不得导入任何 `ue_harness` / `godot_harness` 模块（任务 6 含静态检查测试）。
4. **测试数量悄悄变少**：导入或迁移后如果有测试文件因导入错误被跳过，pytest 仍可能"全绿"。`tools/run_all_tests.py` 必须把通过数与基线对比，少于基线就失败（任务 3）。
5. **`git archive` 漏掉未跟踪但被测试依赖的文件**：例如 Godot `.harness/` 下的实验目录不在 git 里。导入后必须跑全量测试并与基线逐项对比，缺什么就在任务 3 中说明并补拷，不能改测试去迁就。

---

## 文件结构

```text
game_agent_harness/
├── README.md                                  # 仓库说明与各包测试命令
├── .gitignore
├── docs/
│   ├── superpowers/specs/2026-12-10-unified-harness-design.md
│   ├── superpowers/plans/                     # 本计划与另外两份计划
│   ├── specs/refine_protocol_v1.md            # 共享精修协议规范（人读版）
│   ├── specs/legacy_metric_map.md             # 旧名到新名对照表
│   └── baseline/
│       ├── baseline_v0.5.json                 # 两个旧仓库的测试、Token、消融基线
│       ├── core_extraction_status.md          # 各模块相似度与迁移状态
│       └── ablation_diff.md                   # 迁移后消融结果与旧基线的差异
├── tools/
│   ├── record_baseline.py                     # 在旧仓库跑测试并写 baseline_v0.5.json
│   ├── run_all_tests.py                       # 分包跑测试并与基线对比
│   └── diff_shared.py                         # 比较两个模块的顶层定义是否相同
├── tests/tools/                               # tools/ 的单元测试
└── packages/
    ├── gah_core/
    │   ├── pyproject.toml
    │   ├── src/gah_core/
    │   │   ├── __init__.py
    │   │   ├── models.py                      # 两边相同的数据类与枚举
    │   │   ├── config.py                      # 两边相同的常量
    │   │   ├── protocol/refine_protocol_v1.json
    │   │   ├── protocol/__init__.py           # load_refine_protocol()
    │   │   ├── state/task_store.py
    │   │   ├── state/progress_log.py
    │   │   ├── scheduler/serial_dispatcher.py
    │   │   ├── gateway/budget.py
    │   │   └── mcp_host/system_tools_server.py
    │   └── tests/
    ├── gah_ue/                                # = ue5_agent_harness@v0.5.0 原样导入 + pyproject 调整 + 兼容层
    └── gah_godot/                             # = godot_agent_harness@v0.5.1-modality-multirun 原样导入 + 同上
```

---

### Task 1: 建立新仓库并导入设计文档与计划

**Files:**
- Create: `README.md`、`.gitignore`、`docs/superpowers/specs/2026-12-10-unified-harness-design.md`、`docs/superpowers/plans/2026-12-10-p0-p1-core-extraction.md`、`docs/superpowers/plans/2026-12-10-modality-experiment-strengthening.md`、`docs/superpowers/plans/2026-12-10-harness-io-optimization.md`

**Interfaces:**
- Produces: 仓库根目录与 `docs/` 结构，后续任务都在此仓库内提交。

- [ ] **Step 1: 创建目录并 `git init`**

Run: `New-Item -ItemType Directory -Force .; git -C . init`
Expected: `Initialized empty Git repository`

- [ ] **Step 2: 复制设计文档和三份计划**

来源目录：`.harness\legacy_artifacts\`。文件映射：
- `unified_harness_design_draft.md` → `docs/superpowers/specs/2026-12-10-unified-harness-design.md`
- `plan_1_p0_p1_core_extraction.md` → `docs/superpowers/plans/2026-12-10-p0-p1-core-extraction.md`
- `plan_2_modality_experiment_strengthening.md` → `docs/superpowers/plans/2026-12-10-modality-experiment-strengthening.md`
- `plan_3_harness_io_optimization.md` → `docs/superpowers/plans/2026-12-10-harness-io-optimization.md`

- [ ] **Step 3: 写 `.gitignore` 与 `README.md`**

`.gitignore` 至少包含：`__pycache__/`、`.pytest_cache/`、`*.pyc`、`.venv/`、`packages/*/debug.log`、`packages/gah_godot/godot_project/**/.godot/`。README 写明：仓库目的（一句话）、三个包的职责、"每个包单独跑测试"的命令（`cd packages\gah_ue; & $PY -m pytest -q`）以及 `tools/run_all_tests.py` 的用法。

- [ ] **Step 4: 提交**

```powershell
git add -A; git commit -m "chore: 初始化 game_agent_harness 仓库并导入设计文档与实施计划"
```

---

### Task 2: 记录两个旧仓库的基线

**Files:**
- Create: `tools/record_baseline.py`、`tests/tools/test_record_baseline.py`、`docs/baseline/baseline_v0.5.json`

**Interfaces:**
- Produces:
  - `parse_pytest_summary(text: str) -> dict[str, int]`：解析 pytest 最后一行汇总，返回键 `passed`、`failed`、`skipped`、`deselected`、`xfailed`、`xpassed`、`errors`（缺失的键为 `0`）。
  - `baseline_v0.5.json` 结构：
    ```json
    {
      "ue":    {"repo": "...", "tag": "v0.5.0", "commit": "8d91130...", "collected": 1508, "summary": {"passed": 0, "failed": 0, "skipped": 0, "deselected": 0, "xfailed": 0, "xpassed": 0, "errors": 0}, "duration_s": 0.0, "pytest_args": ["-q", "-p", "no:cacheprovider"]},
      "godot": {"repo": "...", "tag": "v0.5.1-modality-multirun", "commit": "8fd7826...", "collected": 195, "summary": {}, "duration_s": 0.0, "pytest_args": ["-q", "-p", "no:cacheprovider"]},
      "token_baseline": {"ue": 289, "godot": 290},
      "ablation": {"ue": {"command": "...", "results_sha256": "..."}, "godot": {"command": "...", "results_sha256": "..."}}
    }
    ```

- [ ] **Step 1: 写失败测试**

```python
from tools.record_baseline import parse_pytest_summary

def test_parse_full_summary():
    s = "== 1490 passed, 12 skipped, 6 deselected, 1 xfailed in 312.40s =="
    r = parse_pytest_summary(s)
    assert r["passed"] == 1490 and r["skipped"] == 12 and r["deselected"] == 6 and r["xfailed"] == 1
    assert r["failed"] == 0 and r["errors"] == 0

def test_parse_failed_and_errors():
    r = parse_pytest_summary("3 failed, 190 passed, 2 errors in 40.1s")
    assert (r["failed"], r["passed"], r["errors"]) == (3, 190, 2)

def test_parse_rejects_text_without_summary():
    import pytest
    with pytest.raises(ValueError):
        parse_pytest_summary("no summary here")
```

- [ ] **Step 2: 运行确认失败**

Run: `& $PY -m pytest tests/tools/test_record_baseline.py -q`
Expected: FAIL（`ModuleNotFoundError: tools.record_baseline`）。根目录需要 `tests/conftest.py` 把仓库根加入 `sys.path`，或在根 `pyproject.toml` 的 pytest 配置里设 `pythonpath = ["."]`、`testpaths = ["tests"]`。

- [ ] **Step 3: 实现 `parse_pytest_summary` 与命令行**

命令行：`& $PY tools/record_baseline.py --out docs/baseline/baseline_v0.5.json`。对每个旧仓库：读取 tag 对应提交号（`git rev-parse <tag>`），在旧仓库根目录执行 `$PY -m pytest -q -p no:cacheprovider`（`-p no:cacheprovider` 保证不在旧仓库里写缓存），记录收集数、汇总、耗时。消融：在旧仓库根目录执行 `$PY evals/run_reproducible_evals.py --seed 42 --output-dir <新仓库>/docs/baseline/_ablation_<engine>`（如果脚本不支持输出目录参数，则只计算旧仓库现有 `evals/results/ablation_results.json` 的 SHA-256，不运行，以免写入旧仓库）。

- [ ] **Step 4: 运行测试并生成基线**

Run: `& $PY -m pytest tests/tools -q; & $PY tools/record_baseline.py --out docs/baseline/baseline_v0.5.json`
Expected: 测试 PASS；JSON 中 `ue.collected == 1508`、`godot.collected == 195`；运行后 `git -C packages\gah_ue status --short` 与 Godot 同样命令均无输出（旧仓库未被写入）。

- [ ] **Step 5: 提交**

```powershell
git add tools tests docs/baseline; git commit -m "chore(baseline): 记录 UE v0.5.0 与 Godot v0.5.1 的测试与消融基线"
```

---

### Task 3: 导入两个引擎包并建立分包测试入口

**Files:**
- Create: `packages/gah_ue/**`（来自 `git archive v0.5.0`）、`packages/gah_godot/**`（来自 `git archive v0.5.1-modality-multirun`）、`tools/run_all_tests.py`、`tests/tools/test_run_all_tests.py`、`pyproject.toml`（根）
- Modify: `packages/gah_ue/pyproject.toml`、`packages/gah_godot/pyproject.toml`

**Interfaces:**
- Consumes: `parse_pytest_summary`（任务 2）、`docs/baseline/baseline_v0.5.json`
- Produces:
  - `compare_with_baseline(current: dict[str, int], baseline: dict[str, int]) -> list[str]`：返回问题列表；`passed` 少于基线、或 `failed` / `errors` 大于 0，各产生一条中文问题描述；空列表表示合格。
  - 命令行：`& $PY tools/run_all_tests.py [--only core|ue|godot]`，依次在 `packages/gah_core`、`packages/gah_ue`、`packages/gah_godot` 下运行 `$PY -m pytest -q -p no:cacheprovider`，打印汇总表，任一包有问题时退出码为 `1`。

- [ ] **Step 1: 写失败测试**

```python
from tools.run_all_tests import compare_with_baseline

def test_fewer_passed_is_reported():
    issues = compare_with_baseline({"passed": 1400, "failed": 0, "errors": 0}, {"passed": 1490})
    assert len(issues) == 1 and "1400" in issues[0] and "1490" in issues[0]

def test_failures_are_reported_even_if_passed_matches():
    issues = compare_with_baseline({"passed": 1490, "failed": 2, "errors": 1}, {"passed": 1490})
    assert len(issues) == 2

def test_clean_run_has_no_issues():
    assert compare_with_baseline({"passed": 1491, "failed": 0, "errors": 0}, {"passed": 1490}) == []
```

- [ ] **Step 2: 运行确认失败**

Run: `& $PY -m pytest tests/tools/test_run_all_tests.py -q`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 用 `git archive` 导入两个引擎包**

```powershell
git -C packages\gah_ue archive --format=tar --prefix=packages/gah_ue/ v0.5.0 | tar -x -C .
git -C packages\gah_godot archive --format=tar --prefix=packages/gah_godot/ v0.5.1-modality-multirun | tar -x -C .
```

如果 PowerShell 管道损坏二进制流，改为先 `git archive -o <临时目录>\ue.tar` 再 `tar -xf`。

- [ ] **Step 4: 调整两个引擎包的 `pyproject.toml` 并实现 `run_all_tests.py`**

两个引擎包的 `[tool.pytest.ini_options]` 改为 `pythonpath = ["src", "../gah_core/src"]`，其余不变；`[project]` 名称改为 `gah-ue` / `gah-godot`，版本改为 `0.1.0`。根 `pyproject.toml` 只放根级 pytest 配置（`pythonpath = ["."]`、`testpaths = ["tests"]`）。`gah_core` 此时先建空包：`packages/gah_core/pyproject.toml`（`pythonpath = ["src"]`、`testpaths = ["tests"]`）、`src/gah_core/__init__.py`（含 `__version__ = "0.1.0"`）、`tests/test_import.py`（断言 `import gah_core` 成功）。

- [ ] **Step 5: 跑全量测试并与基线对比**

Run: `& $PY -m pytest tests/tools -q; & $PY tools/run_all_tests.py`
Expected: 工具测试 PASS；UE 包收集 `1508` 项、Godot 包收集 `195` 项，通过数不少于基线，退出码 `0`。若有测试因缺少未跟踪文件而失败：查明缺失文件，从旧仓库工作区复制到包内对应位置，在 `README.md` 的"导入说明"小节逐条记录，不修改测试。

- [ ] **Step 6: 提交**

```powershell
git add -A; git commit -m "feat(repo): 从 v0.5 tag 原样导入 UE 与 Godot 引擎包并建立分包测试入口"
```

---

### Task 4: 共享精修协议规范 v1（P0 产出，需要主人过目）

**Files:**
- Create: `docs/specs/refine_protocol_v1.md`、`docs/specs/legacy_metric_map.md`、`packages/gah_core/src/gah_core/protocol/__init__.py`、`packages/gah_core/src/gah_core/protocol/refine_protocol_v1.json`、`packages/gah_core/tests/test_refine_protocol.py`

**Interfaces:**
- Produces: `load_refine_protocol() -> dict`，读取并返回 `refine_protocol_v1.json`。JSON 顶层键固定为：`version`、`lock_tolerances`、`geometry_metrics`、`checklist`、`cli_subcommands`、`legacy_aliases`。

规范内容来源（以设计文档第 6.2、7 节为准）：
- `lock_tolerances`：`locked_pos_m: 0.02`、`locked_rot_deg: 1.0`、`locked_extent_m: 0.02`、`protected_pos_m: 0.25`、`protected_height_rel: 0.25`。
- `geometry_metrics`：`locked_mutation_rate_pct`（只统计 `locked`）、`protected_preserved_rate_pct`、`gt_deviation_rate_pct`、`position_rmse_m`、`xz_rmse_m`、`mean_footprint_iou`、`room_size_error_pct`，每项写明适用条件与"由输入保证"的标注规则。
- `checklist`：5 项，id 依次为 `lookdev_materials`、`lighting_atmosphere`、`props_detail`、`collision_navigation`、`gameplay_sightlines_hud`。每项含 `hard_criteria`（是否通过只看这里）与 `score_formula`（0 到 20 分）。
  - 硬性判据起点取 Godot `godot_harness/studio/refinement.py` 中 `REFINEMENT_CHECKLIST_ITEMS` 的 criterion：环境光能量 `<= 0.35`、开启 Glow、冷暖 3D 灯 `>= 4`；新增道具 `>= 4` 处；碰撞体 `>= 8` 且出生点到目标区可通行；出生点主视线零遮挡、掩体间净通道 `>= 1.2 m`、HUD 零裁切零重叠；主表面为程序化或真实材质。
  - UE 有而 Godot 没有的硬性数值一并纳入：掩体高度 `0.75 m` 到 `1.65 m`、截图亮度均值 `40` 到 `215` 且标准差 `>= 20`（来源：`ue_harness/workbench/gameplay_qa.py` 的 `score_gameplay_qa`）。两边冲突时取较严者（掩体通道取 `1.2 m` 而不是 UE 的 `1.0 m`）。
  - 打分公式起点取 UE `score_gameplay_qa` 中各项的计分方式（每项上限 20），条目合并关系见设计文档第 7.2 节。
  - 规则：`collision_navigation` 与 `gameplay_sightlines_hud` 必须覆盖 AI 新增的全部 `editable` 图元。
- `cli_subcommands`：`lock-snapshot`、`verify-lock`、`sync-from-engine`、`apply-lookdev`、`qa-audit`、`index-assets`、`search-assets`、`replace-assets`（后三个标注 `requires_capability: "asset_catalog"`）。
- `legacy_aliases`：`{"locked_violation_rate_pct": "locked_mutation_rate_pct", "lighting_exposure": "lighting_atmosphere", "atmosphere_lighting": "lighting_atmosphere", "prop_grounding": "props_detail", "tactical_props_detail": "props_detail", "gameplay_tactics": "gameplay_sightlines_hud", "gameplay_sightlines_and_hud": "gameplay_sightlines_hud"}`。

- [ ] **Step 1: 写失败测试**

```python
from gah_core.protocol import load_refine_protocol

def test_checklist_ids_fixed():
    p = load_refine_protocol()
    assert [c["id"] for c in p["checklist"]] == [
        "lookdev_materials", "lighting_atmosphere", "props_detail",
        "collision_navigation", "gameplay_sightlines_hud"]

def test_lock_tolerances_pinned():
    t = load_refine_protocol()["lock_tolerances"]
    assert t == {"locked_pos_m": 0.02, "locked_rot_deg": 1.0, "locked_extent_m": 0.02,
                 "protected_pos_m": 0.25, "protected_height_rel": 0.25}

def test_every_checklist_item_has_criteria_and_formula():
    for c in load_refine_protocol()["checklist"]:
        assert c["hard_criteria"] and c["score_formula"] and c["max_score"] == 20

def test_legacy_aliases_cover_both_engines():
    a = load_refine_protocol()["legacy_aliases"]
    assert a["locked_violation_rate_pct"] == "locked_mutation_rate_pct"
    assert a["gameplay_tactics"] == a["gameplay_sightlines_and_hud"] == "gameplay_sightlines_hud"
```

- [ ] **Step 2: 运行确认失败**

Run: `cd packages\gah_core; & $PY -m pytest tests/test_refine_protocol.py -q`
Expected: FAIL（`gah_core.protocol` 不存在）

- [ ] **Step 3: 写 JSON、加载函数、人读版规范与旧名对照表**

`refine_protocol_v1.md` 是 JSON 的中文说明版，每一项都写来源（"来自 Godot 某常量 / UE 某函数"）和取舍理由。`legacy_metric_map.md` 列出两边旧字段、旧条目、旧命令行到新名的对照，以及"旧数据推不出的字段记为 N/A"的规则。

- [ ] **Step 4: 运行测试**

Run: `& $PY -m pytest tests/test_refine_protocol.py -q`
Expected: PASS

- [ ] **Step 5: 提交，然后停下来等主人过目**

```powershell
git add -A; git commit -m "docs(spec): 共享精修协议规范 v1 与旧名对照表"
```

**检查点：** 把 `docs/specs/refine_protocol_v1.md` 交给主人确认硬性判据与打分公式（这属于研究口径）。主人确认前，不开始计划二的任务 4 与计划三的任务 2；本计划的任务 5 到 10 不依赖此检查点，可以继续。

---

### Task 5: 模块比较工具 `diff_shared.py`

**Files:**
- Create: `tools/diff_shared.py`、`tests/tools/test_diff_shared.py`、`tests/tools/fixtures/diff_a.py`、`tests/tools/fixtures/diff_b.py`

**Interfaces:**
- Produces: `compare_modules(path_a: Path, path_b: Path, *, aliases: dict[str, str]) -> dict[str, list[str]]`，返回 `{"identical": [...], "different": [...], "only_a": [...], "only_b": [...]}`，元素为顶层定义名（类、函数、模块级赋值的目标名）。比较方式：`ast.parse` 后删除所有文档字符串，把 `aliases` 中的标识符统一替换（例如 `{"ue_harness": "PKG", "godot_harness": "PKG", "UEEngineAdapter": "EngineAdapter", "GodotEngineAdapter": "EngineAdapter"}`），再比较各定义的 `ast.dump`。
- 命令行：`& $PY tools/diff_shared.py <a.py> <b.py>`，打印四个列表。

- [ ] **Step 1: 写失败测试**

```python
from pathlib import Path
from tools.diff_shared import compare_modules

FX = Path(__file__).parent / "fixtures"
ALIASES = {"ue_harness": "PKG", "godot_harness": "PKG"}

def test_docstring_and_package_name_differences_are_ignored():
    r = compare_modules(FX / "diff_a.py", FX / "diff_b.py", aliases=ALIASES)
    assert "Same" in r["identical"]

def test_real_difference_is_reported():
    r = compare_modules(FX / "diff_a.py", FX / "diff_b.py", aliases=ALIASES)
    assert "Changed" in r["different"]
    assert r["only_a"] == ["OnlyA"] and r["only_b"] == ["OnlyB"]
```

`diff_a.py` / `diff_b.py` 内容：`Same` 类两边仅文档字符串与 `from ue_harness.x import y` / `from godot_harness.x import y` 不同；`Changed` 类有一个字段默认值不同；各自多一个 `OnlyA` / `OnlyB`。

- [ ] **Step 2: 运行确认失败**

Run: `& $PY -m pytest tests/tools/test_diff_shared.py -q`
Expected: FAIL

- [ ] **Step 3: 实现**

- [ ] **Step 4: 运行测试并生成迁移状态表**

Run: `& $PY -m pytest tests/tools -q`，然后对设计文档第 3 节列出的配对模块逐一运行命令行，把结果写进 `docs/baseline/core_extraction_status.md`，附上下面这张相似度表（由协调方用行级 `difflib` 测得，供参考）：

| 模块 | 相似度 | 本阶段处理 |
| --- | ---: | --- |
| `state/task_store.py` | 1.00 | 迁移（任务 7） |
| `state/progress_log.py` | 0.99 | 迁移（任务 7） |
| `gateway/budget.py` | 0.97 | 迁移（任务 8） |
| `mcp_host/system_tools_server.py` | 0.95 | 迁移（任务 9） |
| `scheduler/serial_dispatcher.py` | 0.93 | 迁移（任务 8） |
| `models.py` | 0.81 | 只迁相同的定义（任务 6） |
| `transactions/readback.py`、`mcp_host/tool_search.py`、`evals/golden_suite.py`、`workbench/desktop_shell.py` | 0.71 到 0.88 | 本阶段不动，记入后续 |
| `gateway/orchestrator.py`、`transactions/tx_middleware.py`、`gateway/schema_validator.py`、`workbench/llm_client.py`、`gateway/risk_gate.py` 等 | 0.11 到 0.61 | 本阶段不动，P2 以后按引擎钩子重构 |

Expected: 状态表落地。

- [ ] **Step 5: 提交**

```powershell
git add -A; git commit -m "chore(tools): 模块顶层定义比较工具与核心迁移状态表"
```

---

### Task 6: `gah_core.models` 与 `gah_core.config`

**Files:**
- Create: `packages/gah_core/src/gah_core/models.py`、`packages/gah_core/src/gah_core/config.py`、`packages/gah_core/tests/test_models_config.py`、`packages/gah_core/tests/test_no_engine_imports.py`
- Modify: `packages/gah_ue/src/ue_harness/models.py`、`packages/gah_godot/src/godot_harness/models.py`、`packages/gah_ue/src/ue_harness/config.py`、`packages/gah_godot/src/godot_harness/config.py`

**Interfaces:**
- Consumes: `compare_modules`（任务 5）
- Produces:
  - `gah_core.models`：`compare_modules(ue models, godot models)` 判为 `identical` 的全部定义，至少包含 `RiskTier`、`ToolCallRequest`、`BudgetConfig`（若这三者中任何一个被判为 `different`，则把差异字段做成两边的并集，默认值保持各自引擎原值由引擎层子类覆盖，并在 `core_extraction_status.md` 记录）。
  - `gah_core.config`：`ALLOWED_LOOPBACK_HOST = "127.0.0.1"`、`BANNED_LOCAL_HOSTS`、`DEFAULT_TIMEOUT_FLOOR_S = 30.0`、`HEAVY_TIMEOUT_FLOOR_S = 120.0`、`CIRCUIT_BREAKER_FAILURE_THRESHOLD = 3`、`BATCH_HOMOGENEOUS_THRESHOLD = 5`、`DESTRUCTIVE_ASSET_COUNT_THRESHOLD = 10`。`HarnessConfig` 两边不同，留在各引擎包。
  - 引擎包的 `models.py` / `config.py`：先 `from gah_core.models import <共享名>`（显式列名，不用 `*`），再保留本引擎独有定义；对外导出名不变。

- [ ] **Step 1: 写失败测试**

```python
# test_models_config.py（放在 gah_core/tests，但需要两个引擎包在路径上：
# 本文件开头把 ../gah_ue/src 与 ../gah_godot/src 插入 sys.path）
def test_shared_classes_are_identical_objects():
    import gah_core.models as core
    import ue_harness.models as ue
    import godot_harness.models as gd
    for name in ("RiskTier", "ToolCallRequest", "BudgetConfig"):
        assert getattr(ue, name) is getattr(core, name) is getattr(gd, name)

def test_shared_constants():
    from gah_core import config as c
    assert c.ALLOWED_LOOPBACK_HOST == "127.0.0.1"
    assert c.BATCH_HOMOGENEOUS_THRESHOLD == 5
    assert "localhost" in c.BANNED_LOCAL_HOSTS

# test_no_engine_imports.py
def test_core_never_imports_engine_packages():
    import pathlib, re
    root = pathlib.Path(__file__).parents[1] / "src" / "gah_core"
    bad = [p for p in root.rglob("*.py")
           if re.search(r"^\s*(from|import)\s+(ue_harness|godot_harness)\b",
                        p.read_text(encoding="utf-8"), re.M)]
    assert bad == []
```

- [ ] **Step 2: 运行确认失败**

Run: `cd packages\gah_core; & $PY -m pytest -q`
Expected: FAIL（`gah_core.models` 不存在）

- [ ] **Step 3: 实现核心模块并改两个引擎包为从核心导入**

- [ ] **Step 4: 跑全部测试**

Run: `cd .; & $PY tools/run_all_tests.py`
Expected: 三个包全部合格，退出码 `0`。

- [ ] **Step 5: 提交**

```powershell
git add -A; git commit -m "refactor(core): 抽出两边相同的数据模型与安全常量到 gah_core"
```

---

### Task 7: 迁移 `state`（task_store、progress_log）

**Files:**
- Create: `packages/gah_core/src/gah_core/state/__init__.py`、`.../state/task_store.py`、`.../state/progress_log.py`、`packages/gah_core/tests/test_state_alias.py`
- Modify: `packages/gah_ue/src/ue_harness/state/task_store.py`、`.../progress_log.py`、`packages/gah_godot/src/godot_harness/state/task_store.py`、`.../progress_log.py`

**Interfaces:**
- Produces: `gah_core.state.task_store`、`gah_core.state.progress_log`，内容取 UE 版（相似度 1.00 与 0.99；若 `compare_modules` 报告 `different`，把 Godot 多出的行为合进核心并在状态表记录）。
- 兼容层写法（四个文件相同模式）：

```python
"""兼容层：实现已迁至 gah_core.state.task_store，此处把旧导入路径指向同一个模块对象。"""
import sys
import gah_core.state.task_store as _impl
sys.modules[__name__] = _impl
```

- [ ] **Step 1: 写失败测试**

```python
def test_old_paths_resolve_to_core_module_objects():
    import gah_core.state.task_store as core_ts
    import ue_harness.state.task_store as ue_ts
    import godot_harness.state.task_store as gd_ts
    assert ue_ts is core_ts and gd_ts is core_ts

def test_monkeypatch_through_old_path_affects_core(monkeypatch):
    import gah_core.state.progress_log as core_pl
    import ue_harness.state.progress_log as ue_pl
    sentinel = object()
    monkeypatch.setattr(ue_pl, "_TEST_SENTINEL", sentinel, raising=False)
    assert core_pl._TEST_SENTINEL is sentinel
```

- [ ] **Step 2: 运行确认失败**

Run: `cd packages\gah_core; & $PY -m pytest tests/test_state_alias.py -q`
Expected: FAIL

- [ ] **Step 3: 实现核心模块与四个兼容层**

核心模块内部导入改为 `gah_core.models`。

- [ ] **Step 4: 跑全部测试**

Run: `& $PY tools/run_all_tests.py`
Expected: 退出码 `0`

- [ ] **Step 5: 提交**

```powershell
git add -A; git commit -m "refactor(core): state 模块迁入 gah_core，旧路径以模块别名兼容"
```

---

### Task 8: 迁移 `scheduler/serial_dispatcher` 与 `gateway/budget`

**Files:**
- Create: `packages/gah_core/src/gah_core/scheduler/serial_dispatcher.py`、`packages/gah_core/src/gah_core/gateway/budget.py`、对应 `__init__.py`、`packages/gah_core/tests/test_scheduler_budget.py`
- Modify: 两个引擎包中的同名文件

**Interfaces:**
- Produces: 两个核心模块。处理规则：
  - `compare_modules` 判为全部 `identical` 的模块：用任务 7 的 `sys.modules` 别名兼容层。
  - 存在 `different` 定义的模块：差异只能是常量或默认值，改为构造参数（关键字参数，默认取 UE 值），引擎包的兼容层定义同名子类或 `functools.partial` 工厂注入本引擎默认值，导出名不变；不能用别名的模块，在 `test_scheduler_budget.py` 中加一条"monkeypatch 旧路径"的反向测试，确认旧测试中没有对这些模块做模块级 monkeypatch（`Select-String` 搜索 `monkeypatch.setattr(.*serial_dispatcher|budget` 为空），否则改用别名并把差异参数化到函数参数。
  - `serial_dispatcher` 的批处理阈值改为从 `gah_core.config.BATCH_HOMOGENEOUS_THRESHOLD` 读取。

- [ ] **Step 1: 写失败测试**

```python
def test_max_concurrency_is_one_in_both_engines():
    from ue_harness.scheduler.serial_dispatcher import SerialDispatcher as UE
    from godot_harness.scheduler.serial_dispatcher import SerialDispatcher as GD
    from gah_core.scheduler.serial_dispatcher import SerialDispatcher as Core
    assert issubclass(UE, Core) and issubclass(GD, Core)

def test_budget_defaults_unchanged():
    from gah_core.models import BudgetConfig
    b = BudgetConfig()
    assert (b.max_steps, b.max_tokens, b.max_consecutive_failures) == (30, 120000, 3)
```

（若 `SerialDispatcher` 走别名方案，则把第一条改为 `UE is Core and GD is Core`。类名以旧代码实际定义为准，执行者先用 `Select-String '^class ' serial_dispatcher.py` 确认。）

- [ ] **Step 2: 运行确认失败**

Run: `cd packages\gah_core; & $PY -m pytest tests/test_scheduler_budget.py -q`
Expected: FAIL

- [ ] **Step 3: 实现**

- [ ] **Step 4: 跑全部测试**

Run: `& $PY tools/run_all_tests.py`
Expected: 退出码 `0`

- [ ] **Step 5: 提交**

```powershell
git add -A; git commit -m "refactor(core): 串行调度与预算熔断迁入 gah_core"
```

---

### Task 9: 迁移 `mcp_host/system_tools_server`

**Files:**
- Create: `packages/gah_core/src/gah_core/mcp_host/system_tools_server.py`、`__init__.py`、`packages/gah_core/tests/test_system_tools_server.py`
- Modify: 两个引擎包中的同名文件

**Interfaces:**
- Produces: 核心版 `system_tools_server`。两边的差异（端口 `8765` / `8775`、隐藏系统工具清单、受保护路径前缀等）全部改为构造参数或工厂参数，引擎包兼容层注入本引擎值。只允许绑定 `127.0.0.1`。

- [ ] **Step 1: 写失败测试**

```python
def test_engine_ports_preserved():
    import ue_harness.mcp_host.system_tools_server as ue
    import godot_harness.mcp_host.system_tools_server as gd
    assert ue.DEFAULT_SYSTEM_TOOLS_PORT == 8765
    assert gd.DEFAULT_SYSTEM_TOOLS_PORT == 8775

def test_rejects_non_loopback_host():
    import pytest
    from gah_core.mcp_host.system_tools_server import validate_bind_host
    for bad in ("0.0.0.0", "localhost", "::1"):
        with pytest.raises(ValueError):
            validate_bind_host(bad)
    assert validate_bind_host("127.0.0.1") == "127.0.0.1"
```

`DEFAULT_SYSTEM_TOOLS_PORT` 与 `validate_bind_host(host: str) -> str` 是本任务新增的导出名；若旧代码已有等价函数，则以旧名为准并同时导出新名。

- [ ] **Step 2: 运行确认失败**

- [ ] **Step 3: 实现**

- [ ] **Step 4: 跑全部测试**

Run: `& $PY tools/run_all_tests.py`
Expected: 退出码 `0`

- [ ] **Step 5: 提交**

```powershell
git add -A; git commit -m "refactor(core): 系统工具服务迁入 gah_core 并参数化端口与工具清单"
```

---

### Task 10: 消融对比、Token 基线核对与阶段收尾

**Files:**
- Create: `docs/baseline/ablation_diff.md`
- Modify: `docs/baseline/core_extraction_status.md`、`README.md`

**Interfaces:**
- Consumes: `baseline_v0.5.json`、`tools/run_all_tests.py`

- [ ] **Step 1: 在新仓库两个引擎包内跑消融**

Run: `cd packages\gah_ue; & $PY evals/run_reproducible_evals.py --seed 42`；`cd packages\gah_godot; & $PY evals/run_reproducible_evals.py --seed 42`
Expected: 正常结束；输出写在包内 `evals/results/`（这是新仓库里的副本，不是旧仓库）。

- [ ] **Step 2: 与基线比较并写 `ablation_diff.md`**

逐个指标列出旧值、新值、差值；有差异的写明原因（例如时间戳、耗时类字段）。结论不要求一致。

- [ ] **Step 3: 核对 Token 基线**

Run: 两个包内各自运行 `& $PY -m pytest -q -k self_checks`
Expected: PASS，且输出或断言中的四元工具 Token 仍为 UE `289`、Godot `290`。

- [ ] **Step 4: 最终全量测试**

Run: `& $PY tools/run_all_tests.py`
Expected: 退出码 `0`，汇总表中 UE、Godot 通过数不少于基线。

- [ ] **Step 5: 更新状态表与 README，提交并打 tag**

```powershell
git add -A; git commit -m "docs(baseline): P1 收尾，记录消融差异与核心迁移状态"; git tag v0.1.0-p1
```
