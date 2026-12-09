# 四种输入实验补强实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让"四种输入"实验在 UE 与 Godot 上用同样的两个场景（赛博金库、听雨轩）、同一套裁判和指标进行；UE 每组补到 3 次（另加 `flash` 模型 1 次）；裁判、指标、报告一条命令可重跑；受试运行有书面协议；人工搭白模计时与多人盲评有现成工具和表格。

**Architecture:** 新增两个包：`gah_ir`（本计划只实现 IR 与 UE 坐标换算，P2 会继续扩展）和 `gah_evals`（场景规格、裁判、报告、人工实验工具）。场景先从 Godot 的人工白模 `.tscn` 提取成引擎无关的场景规格 JSON，再由 UE 构建脚本在 UE 中搭出同样的白模。受试对象仍是 IDE 里的编程代理子会话，按书面协议执行。

**Tech Stack:** Python 3.14、pytest、Pillow（拼图）、UE 5.8.4 Remote Control（`127.0.0.1:30010`）、Godot 4.6.1 `--headless`。

**Spec:** `docs/superpowers/specs/2026-12-10-unified-harness-design.md`，以及计划一产出的 `docs/specs/refine_protocol_v1.md`。

**前置条件：**
- 计划一的任务 3 已完成（新仓库与两个引擎包已导入）。
- 计划一任务 4 的检查点已通过（主人确认了精修协议规范）后，才能开始本计划的任务 4。
- 任务 6 的实机验证与任务 11 需要主人事先打开 UE 5.8.4 的 `packages/gah_ue/ue5_project/HarnessSandbox/HarnessSandbox.uproject`，并确认 Remote Control 在 `127.0.0.1:30010` 可用。

## Global Constraints

- 新仓库：`.`；旧仓库只读。
- Python：`python`（记作 `$PY`）。
- Godot：`godot.exe`；UE：`C:\UE58`。
- IR 坐标约定：右手系、Y 向上、单位米（与 Godot 3D 一致）。IR 到 UE：`UE.X = -IR.Z * 100`、`UE.Y = IR.X * 100`、`UE.Z = IR.Y * 100`；UE 偏航角 `= -IR 偏航角`。
- 锁语义：`locked` 严格零改动；`protected` 允许位置 `0.25 m`、高度相对 `25%` 以内的调整或原地换资产，单独统计保持率；`locked_mutation_rate_pct` 只统计 `locked`。容差一律从 `gah_core.protocol.load_refine_protocol()["lock_tolerances"]` 读取，不在代码里写死。
- UE 脚本：只用 `EditorActorSubsystem`、`ScopedEditorTransaction`，禁用 `EditorLevelLibrary`；零 `save_asset` / 零 `.uasset` 落盘；所有生成物带 `UEH_Studio` 与本次前缀标签。
- 对直接拿到精确几何的条件（c、d），几何精度在报告中标注"由输入保证"，不作为实验发现。
- 需要真人的数据（人工搭白模秒数、评审排名）一律留空，不得由 AI 生成或估算。
- 报告中不出现裸半角波浪号；数字区间写"到"或 `–`。

## Review Focus

1. **坐标换算方向写反**：最容易出现左右镜像（与旧实验里纯文字组把月洞门左右颠倒是同一类问题）。任务 2 用"前方、右方、上方"三个语义方向单独测试。
2. **旧报告里的锁定计数口径不同**：旧 Godot 报告的分母包含 `protected`，新口径不包含。重新裁判旧样例时，`locked_total` 会变小；任务 4 的测试必须同时断言新口径数字，以及"旧口径换算后可对上"。
3. **同一输入重跑报告出现字节差异**：字典顺序、浮点格式、时间戳都会导致报告不可复现。任务 9 要求两次运行输出逐字节相同（时间戳只出现在单独的 `run_meta.json` 中）。
4. **受试子会话偷看真值或其他组的目录**：书面协议必须列出禁读路径，轨迹审计按这些路径逐条检查（任务 8）。
5. **UE 构建残留**：场景构建多次运行后叠加了旧 Actor，会让裁判把残留当成受试产出。构建脚本必须先按双重标签清理同前缀的旧 Actor（任务 6 含测试）。

---

## 文件结构

```text
packages/
├── gah_ir/
│   ├── pyproject.toml
│   ├── src/gah_ir/__init__.py
│   ├── src/gah_ir/frames.py                       # IR 与 UE 坐标换算
│   └── tests/test_frames.py
└── gah_evals/
    ├── pyproject.toml                             # pythonpath = ["src", "../gah_core/src", "../gah_ir/src", "../gah_ue/src"]
    ├── legacy_judges/                             # 原样收集的旧裁判脚本与受试提示词（只读参考）
    │   ├── godot/  ue/  README.md
    ├── fixtures/godot_modality/                   # 复制来的 Godot 旧实验场景 + MANIFEST.sha256.json
    ├── scenes/
    │   ├── cyber_vault.scene.json
    │   └── tingyu_courtyard.scene.json
    ├── src/gah_evals/
    │   ├── __init__.py
    │   ├── hash_manifest.py                       # 生成与校验哈希清单
    │   ├── modality/
    │   │   ├── __init__.py  __main__.py           # 命令行：extract / build-ue / prepare / plan-runs / judge / report / audit
    │   │   ├── scene_spec.py                      # 场景规格数据类与读写
    │   │   ├── godot_io.py                        # 解析 .tscn、从 Godot 白模提取场景规格与观测值
    │   │   ├── ue_io.py                           # UE Actor 导出脚本与解析
    │   │   ├── ue_builder.py                      # 场景规格生成 UE 白模脚本
    │   │   ├── metrics.py                         # 布局还原、锁审计、真值偏离
    │   │   ├── conditions.py                      # 四种条件的输入材料准备
    │   │   ├── runs.py                            # 运行排程与轨迹审计
    │   │   └── report.py                          # 汇总统计与 Markdown / JSON 报告
    │   └── human/
    │       ├── __init__.py
    │       ├── timing.py                          # 人工搭白模计时
    │       └── blind_eval.py                      # 匿名拼图、评分表、汇总与 Kendall W
    └── tests/
docs/experiments/
├── modality_protocol_v1.md                        # 受试书面协议
├── prompts/                                       # 四种条件的提示词模板（从旧实验收集后统一）
└── results/                                       # 报告输出
```

---

### Task 1: 收集旧裁判脚本、真值、受试提示词与 Godot 实验样例

**Files:**
- Create: `packages/gah_evals/legacy_judges/README.md`、`packages/gah_evals/legacy_judges/godot/**`、`packages/gah_evals/legacy_judges/ue/**`、`packages/gah_evals/fixtures/godot_modality/**`、`packages/gah_evals/src/gah_evals/hash_manifest.py`、`packages/gah_evals/tests/test_hash_manifest.py`、`packages/gah_evals/pyproject.toml`、`packages/gah_evals/src/gah_evals/__init__.py`

**Interfaces:**
- Produces:
  - `build_manifest(root: Path) -> dict[str, str]`：相对路径（正斜杠）到 SHA-256 的映射，按路径排序。
  - `verify_manifest(root: Path, manifest: dict[str, str]) -> list[str]`：返回不一致的条目说明（缺失、多出、哈希不同），空列表表示一致。

- [ ] **Step 1: 收集旧裁判与真值（需要主人转达）**

这些文件不在旧仓库里，而在另外两个对话的临时目录中。已知路径：
- Godot：`.harness\legacy_artifacts\scratch\run_courtyard_ablation_judge.py`、同目录 `judge_courtyard_ablation.gd`
- UE：`.harness\legacy_artifacts\scratch\four_input_exp\`

赛博金库的裁判脚本、两个场景的真值地标定义、四种条件的受试提示词全文，路径不确定。请主人分别让 Godot 对话和 UE 对话把以下内容原样复制到新仓库：
- `packages/gah_evals/legacy_judges/godot/`：所有裁判脚本（`*.py`、`*.gd`）、真值定义、四种条件给受试的提示词全文（每个场景每个条件一个 `.md`）
- `packages/gah_evals/legacy_judges/ue/`：`four_input_exp` 下的全部脚本与提示词

`legacy_judges/README.md` 记录每个文件的来源路径与用途。这些文件只作参考，不被代码导入。

- [ ] **Step 2: 复制 Godot 实验样例**

从 `packages\gah_godot\.harness\` 复制 `modality_ablation`、`modality_multirun`、`courtyard_ablation` 三个目录到 `packages/gah_evals/fixtures/godot_modality/`，排除 `.godot/` 缓存目录与 `addons/` 副本（插件副本与引擎包里的相同，不需要重复保存）。

- [ ] **Step 3: 写失败测试**

```python
from pathlib import Path
from gah_evals.hash_manifest import build_manifest, verify_manifest

def test_manifest_detects_change(tmp_path: Path):
    (tmp_path / "a.txt").write_text("1", encoding="utf-8")
    m = build_manifest(tmp_path)
    assert list(m) == ["a.txt"]
    (tmp_path / "a.txt").write_text("2", encoding="utf-8")
    assert len(verify_manifest(tmp_path, m)) == 1

def test_committed_fixtures_match_manifest():
    import json
    root = Path(__file__).parents[1] / "fixtures" / "godot_modality"
    manifest = json.loads((root / "MANIFEST.sha256.json").read_text(encoding="utf-8"))
    manifest.pop("MANIFEST.sha256.json", None)
    assert verify_manifest(root, manifest) == []
```

- [ ] **Step 4: 运行确认失败，实现，生成清单，再运行确认通过**

Run: `cd packages\gah_evals; & $PY -m pytest tests/test_hash_manifest.py -q`
Expected: 先 FAIL；实现并生成 `MANIFEST.sha256.json`（清单本身不计入）后 PASS。

- [ ] **Step 5: 提交**

```powershell
git add -A; git commit -m "chore(evals): 收集旧裁判脚本、受试提示词与 Godot 实验样例并记录哈希"
```

---

### Task 2: IR 与 UE 坐标换算 `gah_ir.frames`

**Files:**
- Create: `packages/gah_ir/pyproject.toml`、`packages/gah_ir/src/gah_ir/__init__.py`、`packages/gah_ir/src/gah_ir/frames.py`、`packages/gah_ir/tests/test_frames.py`
- Modify: `tools/run_all_tests.py`（把 `gah_ir`、`gah_evals` 加入分包测试列表；基线中无此两包，只要求 `failed == 0` 且 `errors == 0`）

**Interfaces:**
- Produces（`Vec3 = tuple[float, float, float]`）：
  - `ir_to_ue_point(p_m: Vec3) -> Vec3`、`ue_to_ir_point(p_cm: Vec3) -> Vec3`
  - `ir_to_ue_extent(e_m: Vec3) -> Vec3`、`ue_to_ir_extent(e_cm: Vec3) -> Vec3`（尺寸只换轴与单位，不取负）
  - `ir_to_ue_yaw_deg(yaw: float) -> float`、`ue_to_ir_yaw_deg(yaw: float) -> float`（结果归一化到 `(-180, 180]`）

- [ ] **Step 1: 写失败测试**

```python
import math, random
from gah_ir.frames import *

def close(a, b): return all(math.isclose(x, y, abs_tol=1e-9) for x, y in zip(a, b))

def test_semantic_directions():
    assert close(ir_to_ue_point((0, 0, -1)), (100, 0, 0))   # IR 前方 -> UE +X 前方
    assert close(ir_to_ue_point((1, 0, 0)), (0, 100, 0))    # IR 右方 -> UE +Y 右方
    assert close(ir_to_ue_point((0, 1, 0)), (0, 0, 100))    # IR 上方 -> UE +Z 上方

def test_pinned_example():
    assert close(ir_to_ue_point((1, 2, 3)), (-300, 100, 200))
    assert close(ir_to_ue_extent((1, 2, 3)), (300, 100, 200))

def test_yaw_left_turn_maps_to_negative_ue_yaw():
    assert math.isclose(ir_to_ue_yaw_deg(90.0), -90.0)
    assert math.isclose(ir_to_ue_yaw_deg(180.0), 180.0)

def test_round_trip_random():
    rng = random.Random(7)
    for _ in range(1000):
        p = tuple(rng.uniform(-500, 500) for _ in range(3))
        assert close(ue_to_ir_point(ir_to_ue_point(p)), p)
        y = rng.uniform(-180, 180)
        assert math.isclose(ue_to_ir_yaw_deg(ir_to_ue_yaw_deg(y)), y, abs_tol=1e-9) or math.isclose(abs(y), 180.0)
```

- [ ] **Step 2: 运行确认失败**

Run: `cd packages\gah_ir; & $PY -m pytest -q`
Expected: FAIL

- [ ] **Step 3: 实现**

- [ ] **Step 4: 运行确认通过**

Run: `& $PY -m pytest -q`
Expected: PASS

- [ ] **Step 5: 提交**

```powershell
git add -A; git commit -m "feat(ir): IR 与 UE 坐标、尺寸、偏航角双向换算"
```

---

### Task 3: 场景规格与两个场景的提取

**Files:**
- Create: `packages/gah_evals/src/gah_evals/modality/scene_spec.py`、`.../modality/godot_io.py`、`packages/gah_evals/scenes/cyber_vault.scene.json`、`packages/gah_evals/scenes/tingyu_courtyard.scene.json`、`packages/gah_evals/tests/test_scene_spec.py`

**Interfaces:**
- Consumes: 任务 1 的样例与旧裁判脚本
- Produces:
  - `ElementSpec(id: str, role: str, kind: str, lock: Literal["locked", "protected", "editable"], position_m: Vec3, extent_m: Vec3, yaw_deg: float = 0.0, params: dict[str, Any] = {})`（`frozen=True` 数据类；`params` 用 `field(default_factory=dict)`）
  - `RayCheck(name: str, start_m: Vec3, end_m: Vec3, expect_hit: bool, target_id: str | None = None)`
  - `SceneSpec(scene_id: str, title: str, elements: list[ElementSpec], landmark_ids: list[str], ray_checks: list[RayCheck], zones: list[dict[str, Any]])`
  - `load_scene_spec(path: Path) -> SceneSpec`、`dump_scene_spec(spec: SceneSpec, path: Path) -> None`（JSON 键排序、缩进 2、浮点保留 6 位）
  - `parse_tscn_nodes(tscn_text: str) -> list[dict[str, Any]]`：移植 Godot `godot_harness/studio/refinement.py` 中 `extract_tscn_structural_nodes` 的行为（直接复制实现，注明出处）
  - `scene_spec_from_godot_tscn(tscn_text: str, *, scene_id: str, title: str, lock_by_id: dict[str, str], role_by_id: dict[str, str], landmark_ids: list[str], ray_checks: list[RayCheck]) -> SceneSpec`
  - 命令行：`& $PY -m gah_evals.modality extract --tscn <人工白模.tscn> --meta <场景元数据.json> --out scenes/<id>.scene.json`

场景来源：
- 赛博金库：`fixtures/godot_modality/modality_ablation/_ref_human_graybox/scenes/` 下的 `.tscn`
- 听雨轩：`fixtures/godot_modality/courtyard_ablation/_ref_human_graybox/scenes/chinese_courtyard.tscn`
- 锁级别、角色、地标、射线检查从 `legacy_judges/godot/` 中对应裁判脚本转写进各自的场景元数据 JSON（`packages/gah_evals/scenes/_meta/<id>.meta.json`），转写处在元数据里用 `"source"` 字段注明原文件与行号。

- [ ] **Step 1: 写失败测试**

```python
from pathlib import Path
from gah_evals.modality.scene_spec import load_scene_spec

SCENES = Path(__file__).parents[1] / "scenes"

def test_courtyard_counts_match_legacy():
    s = load_scene_spec(SCENES / "tingyu_courtyard.scene.json")
    assert len(s.landmark_ids) == 10
    assert sum(e.lock in ("locked", "protected") for e in s.elements) == 18

def test_vault_counts_match_legacy():
    s = load_scene_spec(SCENES / "cyber_vault.scene.json")
    assert sum(e.lock in ("locked", "protected") for e in s.elements) == 19

def test_round_trip_is_byte_stable(tmp_path):
    from gah_evals.modality.scene_spec import dump_scene_spec
    src = SCENES / "cyber_vault.scene.json"
    dump_scene_spec(load_scene_spec(src), tmp_path / "x.json")
    assert (tmp_path / "x.json").read_bytes() == src.read_bytes()

def test_landmarks_and_ray_targets_exist():
    for f in SCENES.glob("*.scene.json"):
        s = load_scene_spec(f)
        ids = {e.id for e in s.elements}
        assert set(s.landmark_ids) <= ids
        assert all(r.target_id is None or r.target_id in ids for r in s.ray_checks)
```

- [ ] **Step 2: 运行确认失败**

Run: `cd packages\gah_evals; & $PY -m pytest tests/test_scene_spec.py -q`
Expected: FAIL

- [ ] **Step 3: 实现，并用命令行生成两个场景规格**

- [ ] **Step 4: 运行确认通过**

- [ ] **Step 5: 提交**

```powershell
git add -A; git commit -m "feat(evals): 引擎无关场景规格，并从 Godot 人工白模提取赛博金库与听雨轩"
```

---

### Task 4: 统一裁判指标 `metrics.py`（需计划一任务 4 检查点通过）

**Files:**
- Create: `packages/gah_evals/src/gah_evals/modality/metrics.py`、`packages/gah_evals/tests/test_metrics.py`、`packages/gah_evals/tests/test_rejudge_godot_legacy.py`

**Interfaces:**
- Consumes: `SceneSpec`、`parse_tscn_nodes`（任务 3）；`load_refine_protocol`（计划一任务 4）
- Produces:
  - `ObservedElement(id: str, role: str, kind: str, position_m: Vec3, extent_m: Vec3, yaw_deg: float = 0.0)`
  - `compute_layout_fidelity(gt: SceneSpec, observed: list[ObservedElement]) -> dict`，键：`position_rmse_m`、`xz_rmse_m`、`mean_footprint_iou`、`room_size_error_pct`、`matched_count`、`gt_total`。算法移植 Godot `compute_layout_fidelity`（按角色贪心最近邻，只对 `landmark_ids` 计算）。
  - `compute_lock_audit(gt: SceneSpec, observed: list[ObservedElement]) -> dict`，键：`locked_total`、`locked_mutated`、`locked_deleted`、`locked_mutation_rate_pct`、`protected_total`、`protected_preserved`、`protected_preserved_rate_pct`。按 `id` 匹配。
  - `compute_gt_deviation(gt: SceneSpec, observed: list[ObservedElement]) -> dict`，键：`deviated`、`total`、`gt_deviation_rate_pct`。判定方式以 `legacy_judges/godot/` 中的旧实现为准（按角色匹配，超出 `locked` 容差即算偏离），在函数文档字符串里注明出处。
  - `observed_from_godot_tscn(tscn_text: str) -> list[ObservedElement]`（放在 `godot_io.py`）

- [ ] **Step 1: 写失败测试**

```python
# test_metrics.py：用一个 3 元素的小场景手算期望值
def test_identical_scene_is_perfect(): ...            # RMSE 0、IoU 1.0、mutation 0%
def test_locked_moved_beyond_tolerance_counts(): ...   # 一个 locked 元素平移 0.05 m -> locked_mutated == 1
def test_protected_within_tolerance_is_preserved(): ...# protected 平移 0.20 m -> preserved
def test_protected_beyond_tolerance_not_preserved(): ...# protected 平移 0.30 m -> 不 preserved
def test_deleted_locked_counts_as_deleted(): ...
def test_protected_excluded_from_locked_denominator(): # locked_total 只数 locked
    ...
```

每个测试写出具体元素坐标与断言数值（例如平移 `0.05 m` 必须超出 `locked_pos_m = 0.02`）。

```python
# test_rejudge_godot_legacy.py：重新裁判旧样例，非锁定类指标必须与旧报告一致
import json, math
from pathlib import Path
FX = Path(__file__).parents[1] / "fixtures" / "godot_modality"

def test_courtyard_r1_text_arm_layout_matches_legacy():
    # 旧报告 courtyard_ablation_summary.json：cond_a_text 的 position_rmse_m = 0.8675、mean_footprint_iou = 0.2638
    ...
    assert math.isclose(r["position_rmse_m"], 0.8675, abs_tol=1e-3)
    assert math.isclose(r["mean_footprint_iou"], 0.2638, abs_tol=1e-3)

def test_courtyard_r1_engine_sync_lock_audit_new_semantics():
    # 新口径：locked_mutated == 0；locked_total 等于场景中 lock == "locked" 的数量（小于旧报告的 18）
    ...
```

- [ ] **Step 2: 运行确认失败**

- [ ] **Step 3: 实现**

- [ ] **Step 4: 运行确认通过**

Run: `cd packages\gah_evals; & $PY -m pytest tests/test_metrics.py tests/test_rejudge_godot_legacy.py -q`
Expected: PASS

- [ ] **Step 5: 提交**

```powershell
git add -A; git commit -m "feat(evals): 统一布局还原、锁审计与真值偏离指标，并复核 Godot 旧样例"
```

---

### Task 5: UE 观测值导出 `ue_io.py`

**Files:**
- Create: `packages/gah_evals/src/gah_evals/modality/ue_io.py`、`packages/gah_evals/tests/test_ue_io.py`、`packages/gah_evals/tests/fixtures/ue_dump_sample.json`

**Interfaces:**
- Consumes: `gah_ir.frames`、`ObservedElement`
- Produces:
  - `build_ue_actor_dump_script(prefix: str) -> str`：生成 UE Python 脚本，枚举标签含 `UEH_Studio_{prefix}` 的 Actor 以及所有非工坊 Actor（受试可能新建无标签 Actor），输出 `{"actors": [{"label", "class", "tags", "location_cm", "rotation_deg": [pitch, yaw, roll], "bounds_extent_cm"}]}` 到 `RESULT` 字典。
  - `observed_from_ue_dump(dump: dict, *, role_by_label: dict[str, str]) -> list[ObservedElement]`：换算到 IR；`extent_m` 取包围盒全尺寸（UE 的 `bounds_extent_cm` 是半尺寸，乘 2）。

- [ ] **Step 1: 写失败测试**

```python
def test_dump_script_passes_ue_ast_rules():
    from ue_harness.gateway.schema_validator import SchemaValidator  # 以旧代码实际类名为准
    code = build_ue_actor_dump_script("Vault")
    assert "EditorLevelLibrary" not in code and "EditorActorSubsystem" in code
    # 再调用 SchemaValidator 的 Python AST 预检，断言通过

def test_observed_conversion_uses_full_extent_and_ir_frame():
    dump = {"actors": [{"label": "UEH_Vault_wall_n", "class": "StaticMeshActor", "tags": ["UEH_Studio", "UEH_Studio_Vault"],
                        "location_cm": [-300, 100, 200], "rotation_deg": [0, -90, 0], "bounds_extent_cm": [150, 50, 100]}]}
    (e,) = observed_from_ue_dump(dump, role_by_label={"UEH_Vault_wall_n": "wall"})
    assert e.position_m == (1.0, 2.0, 3.0)
    assert e.extent_m == (1.0, 2.0, 3.0)
    assert e.yaw_deg == 90.0
```

- [ ] **Step 2 到 4: 确认失败、实现、确认通过**

Run: `cd packages\gah_evals; & $PY -m pytest tests/test_ue_io.py -q`

- [ ] **Step 5: 提交**

```powershell
git add -A; git commit -m "feat(evals): UE Actor 导出脚本与 IR 观测值换算"
```

---

### Task 6: UE 白模构建 `ue_builder.py`

**Files:**
- Create: `packages/gah_evals/src/gah_evals/modality/ue_builder.py`、`packages/gah_evals/tests/test_ue_builder.py`

**Interfaces:**
- Consumes: `SceneSpec`、`gah_ir.frames`、`build_ue_actor_dump_script`、`observed_from_ue_dump`、`compute_layout_fidelity`、`compute_lock_audit`
- Produces:
  - `build_ue_graybox_script(spec: SceneSpec, *, prefix: str, origin_cm: Vec3 = (0.0, 0.0, 0.0)) -> str`：
    - 开头按 `UEH_Studio` 与 `UEH_Studio_{prefix}` 双重标签清理旧 Actor；
    - 每个元素生成一个 Actor，标签 `["UEH_Studio", f"UEH_Studio_{prefix}", f"UEH_Lock_{lock}", f"UEH_Role_{role}", f"UEH_Id_{id}"]`，Actor 标签名 `f"UEH_{prefix}_{id}"`；
    - 普通方体用 `/Engine/BasicShapes/Cube`（边长 100 cm）、柱体用 `/Engine/BasicShapes/Cylinder`；需要布尔开洞的元素（`params` 中带 `"boolean"` 的，例如月洞门墙）复用 UE 引擎包 `ue_harness/workbench/studio_geometry_script.py` 中已有的 GeometryScript 布尔构建函数；
    - 全部包在 `with unreal.ScopedEditorTransaction(...)` 中；参数用 base64 JSON 注入，不做字符串拼接；
    - 结束写 `RESULT = {"created_count", "removed_count", "prefix"}`。
  - 命令行：`& $PY -m gah_evals.modality build-ue --scene scenes/cyber_vault.scene.json --prefix Vault [--live]`。不加 `--live` 只输出脚本；加 `--live` 通过 UE 引擎包的 `UE5LiveBridgeAdapter` 执行，随后导出观测值并打印布局还原与锁审计结果。

- [ ] **Step 1: 写失败测试**

```python
def test_script_cleans_previous_by_double_tag_first(): ...   # 清理代码出现在第一个 spawn 之前，且同时检查两个标签
def test_one_actor_per_element(): ...                         # 生成调用次数 == len(spec.elements)
def test_lock_role_id_tags_present(): ...
def test_passes_ue_ast_rules_and_has_no_disk_save(): ...      # 无 EditorLevelLibrary、无 save_asset / save_current_level
def test_parameters_are_base64_injected(): ...                # 元素 id 原文不出现在脚本中（以 base64 传入）
```

- [ ] **Step 2 到 4: 确认失败、实现、确认通过**

- [ ] **Step 5: UE 实机验证（需要 UE 已打开）**

Run: `& $PY -m gah_evals.modality build-ue --scene scenes/cyber_vault.scene.json --prefix Vault --live`，听雨轩同理（`--prefix Tingyu`，`origin_cm` 与赛博金库错开至少 `5000` cm，避免重叠）。
Expected: 两个场景都满足 `position_rmse_m <= 0.01`、`mean_footprint_iou >= 0.99`、`locked_mutated == 0`、`locked_deleted == 0`。连续执行两次，第二次 `removed_count` 等于第一次的 `created_count`。把两张实机截图存到 `docs/experiments/results/assets/ue_graybox_vault.png`、`ue_graybox_tingyu.png`。

- [ ] **Step 6: 提交**

```powershell
git add -A; git commit -m "feat(evals): 由场景规格在 UE 中构建带锁标签的人工白模并实机验证"
```

---

### Task 7: 四种条件的输入材料 `conditions.py`

**Files:**
- Create: `packages/gah_evals/src/gah_evals/modality/conditions.py`、`packages/gah_evals/tests/test_conditions.py`、`docs/experiments/prompts/<scene_id>/<condition>.md`（2 个场景乘 4 个条件）

**Interfaces:**
- Consumes: `SceneSpec`、`ir_to_ue_*`、`legacy_judges/godot/` 中的旧提示词
- Produces: `prepare_condition_inputs(spec: SceneSpec, *, condition: Literal["a_text", "b_sketch_png", "c_primitives", "d_engine_sync"], engine: Literal["ue", "godot"], out_dir: Path) -> dict[str, Path]`
  - `a_text`：提示词与旧 Godot 实验逐字相同，只在末尾追加一段本引擎坐标约定说明（UE：`1 单位 = 1 厘米，X 前、Y 右、Z 上`）。
  - `b_sketch_png`：草图 PNG 与旧实验同一文件（两个引擎共用）。
  - `c_primitives`：结构图元 JSON 换算到本引擎坐标与单位。
  - `d_engine_sync`：输出接力上下文 JSON（锁定清单、不得破坏的结构说明）；UE 侧白模由任务 6 预先搭好。
  - 每个条件都附带同一份 5 项精修清单说明（来自 `refine_protocol_v1.md`）。

- [ ] **Step 1: 写失败测试**

```python
def test_text_prompt_identical_to_legacy_except_engine_note(): ...
def test_sketch_file_is_byte_identical_across_engines(): ...
def test_primitives_converted_to_ue_cm(): ...      # 任取一个元素，UE 文件中的坐标 == ir_to_ue_point(原坐标)
def test_every_condition_includes_checklist(): ...
```

- [ ] **Step 2 到 4: 确认失败、实现、确认通过**

- [ ] **Step 5: 提交**

```powershell
git add -A; git commit -m "feat(evals): 四种条件输入材料生成，跨引擎保持提示词与草图一致"
```

---

### Task 8: 受试书面协议、运行排程与轨迹审计

**Files:**
- Create: `docs/experiments/modality_protocol_v1.md`、`packages/gah_evals/src/gah_evals/modality/runs.py`、`packages/gah_evals/tests/test_runs.py`

**Interfaces:**
- Produces:
  - `RunSlot(run_id: str, engine: str, scene_id: str, condition: str, model: Literal["inherit", "flash"], repeat: int, order: int)`
  - `plan_runs(*, engine: str, scene_ids: list[str], conditions: list[str], repeats: int, flash_repeats: int, seed: int) -> list[RunSlot]`：同一 `seed` 结果完全相同；`order` 为打乱后的执行顺序；`run_id` 形如 `ue_cyber_vault_d_engine_sync_inherit_r2`。
  - `audit_transcript(transcript_path: Path, *, forbidden_substrings: list[str]) -> dict`：返回 `{"clean": bool, "violations": [{"line": int, "substring": str}]}`；读取 `transcript.jsonl`，检查工具调用参数中是否出现禁读路径或 `BypassSandbox`。
  - 命令行：`plan-runs --engine ue --seed 2026 --out docs/experiments/results/ue_runs.csv`、`audit --transcript <path> --protocol docs/experiments/modality_protocol_v1.md`

协议文档必须包含：
1. 受试对象：IDE 编程代理的全新子会话，一次运行一个会话，不复用。
2. 规模：每个引擎 2 个场景乘 4 个条件，主模型（`inherit`）每格 3 次，`flash` 每格 1 次，共 32 场。
3. 执行顺序按 `plan_runs` 生成的 `order`。
4. 每个条件给受试的材料与提示词文件路径（任务 7）。
5. 允许的工具与命令；禁读路径清单（真值与场景规格目录 `packages/gah_evals/scenes/`、`legacy_judges/`、`fixtures/`、其他运行的输出目录、`docs/experiments/results/`）；禁止 `BypassSandbox`。
6. 单场时间上限（`30` 分钟）与失败处理（超时记为未完成，不重跑替换）。
7. 每场必须保存：子会话 `transcript.jsonl` 路径、Token 统计、墙钟耗时、最终场景（UE 用任务 5 导出观测 JSON；Godot 用 `.tscn`）。
8. 审计：每场跑完立即执行 `audit`，不干净的运行保留并在报告中标注，不删除。

- [ ] **Step 1: 写失败测试**

```python
def test_plan_is_deterministic_and_complete():
    a = plan_runs(engine="ue", scene_ids=["cyber_vault", "tingyu_courtyard"],
                  conditions=["a_text", "b_sketch_png", "c_primitives", "d_engine_sync"],
                  repeats=3, flash_repeats=1, seed=2026)
    b = plan_runs(engine="ue", scene_ids=["cyber_vault", "tingyu_courtyard"],
                  conditions=["a_text", "b_sketch_png", "c_primitives", "d_engine_sync"],
                  repeats=3, flash_repeats=1, seed=2026)
    assert a == b and len(a) == 32 and len({s.run_id for s in a}) == 32

def test_audit_flags_forbidden_path(tmp_path): ...
def test_audit_flags_bypass_sandbox(tmp_path): ...
def test_audit_clean_transcript(tmp_path): ...
```

- [ ] **Step 2 到 4: 确认失败、实现、确认通过**

- [ ] **Step 5: 提交**

```powershell
git add -A; git commit -m "docs(evals): 受试书面协议、可复现运行排程与轨迹审计"
```

---

### Task 9: 一条命令的裁判与报告

**Files:**
- Create: `packages/gah_evals/src/gah_evals/modality/report.py`、`packages/gah_evals/src/gah_evals/modality/__main__.py`（补全 `judge` / `report` 子命令）、`packages/gah_evals/tests/test_report.py`

**Interfaces:**
- Consumes: 任务 3 到 8 的全部函数
- Produces:
  - `judge_run(run_dir: Path, *, engine: str, spec: SceneSpec) -> dict`：读取运行目录下的产出与 `run_meta.json`（Token、耗时、模型、审计结果），返回该场全部指标；c、d 两组的几何指标附 `"guaranteed_by_input": true`；无锁定基线的组 `locked_mutation_rate_pct` 为 `None`。
  - `build_report(judged: list[dict]) -> tuple[str, dict]`：按（引擎、场景、条件、模型）分组，计算 `mean`、`sd`（样本标准差，`n == 1` 时为 `None`）、`min`、`max`，生成 Markdown 与 JSON。Markdown 中 `None` 显示为 `N/A`，"由输入保证"的格子加注。
  - 命令行：`& $PY -m gah_evals.modality judge --engine ue --runs-root <目录> --out <judged.json>`；`& $PY -m gah_evals.modality report --judged <a.json> [<b.json> ...] --out-md <x.md> --out-json <x.json>`。

- [ ] **Step 1: 写失败测试**

```python
def test_report_is_byte_identical_on_rerun(tmp_path): ...   # 同一 judged 输入跑两次，md 与 json 逐字节相同
def test_sd_none_when_single_run(): ...
def test_guaranteed_cells_annotated(): ...
def test_rejudge_godot_multirun_fixtures_end_to_end(): ...  # 对 fixtures 中 vault_r2/r3、courtyard_r2/r3 跑 judge+report，
                                                            # 非锁定类指标的均值与 modality_multirun_summary.json 一致（abs_tol=1e-3）
```

- [ ] **Step 2 到 4: 确认失败、实现、确认通过**

- [ ] **Step 5: 提交**

```powershell
git add -A; git commit -m "feat(evals): 一条命令裁判与报告，输出可逐字节复现"
```

---

### Task 10: 人工计时与多人盲评工具

**Files:**
- Create: `packages/gah_evals/src/gah_evals/human/timing.py`、`.../human/blind_eval.py`、`packages/gah_evals/tests/test_human_tools.py`、`docs/experiments/human_rating_sheet_template.csv`

**Interfaces:**
- Produces:
  - `timing.py` 命令行：`& $PY -m gah_evals.human.timing --engine ue --scene cyber_vault --participant P01 --seconds 412 --out docs/experiments/results/human_graybox_timing.json`。追加记录，不覆盖；`--seconds` 必须为正数；不提供任何默认值或估算模式。行为参照 Godot 旧版 `evals/time_human_graybox.py`，增加 `--engine` 字段。
  - `make_blind_pack(images: dict[str, Path], *, seed: int, out_dir: Path) -> dict[str, Path]`：把 4 张图按 `seed` 打乱拼成 2×2 匿名图（编号 1 到 4），返回 `{"quad": ..., "key": ...}`，密钥 JSON 单独保存。
  - `aggregate_ratings(csv_paths: list[Path], key_path: Path) -> dict`：每个评审一份 CSV（列：`rater_id, panel_no, rank`，rank 1 为最好）；返回 `{"n_raters", "mean_rank": {condition: float}, "kendall_w": float}`；评审少于 3 人时在结果中加 `"warning": "评审人数少于 3"`。

- [ ] **Step 1: 写失败测试**

```python
def test_kendall_w_perfect_agreement(tmp_path):     # 3 位评审排名完全一致 -> W == 1.0
def test_kendall_w_known_value(tmp_path):           # 3 位评审 4 个对象，排名 [1,2,3,4]、[2,1,3,4]、[1,3,2,4] -> W == 0.7778（abs_tol=1e-4）
def test_warning_when_fewer_than_three_raters(tmp_path):
def test_timing_rejects_non_positive_seconds(tmp_path):
def test_timing_appends_not_overwrites(tmp_path):
def test_blind_pack_deterministic_by_seed(tmp_path):
```

`test_kendall_w_known_value` 的期望值按公式 `W = 12 * S / (m^2 * (n^3 - n))` 计算：`m = 3`、`n = 4`，各对象秩和为 `4, 6, 8, 12`，均值 `7.5`，`S = 12.25 + 2.25 + 0.25 + 20.25 = 35`，`W = 420 / 540 = 0.7778`。

- [ ] **Step 2 到 4: 确认失败、实现、确认通过**

- [ ] **Step 5: 提交**

```powershell
git add -A; git commit -m "feat(evals): 人工搭白模计时与多人盲评汇总工具"
```

---

### Task 11: 按协议在 UE 上跑满 32 场并出报告（操作任务）

**Files:**
- Create: `docs/experiments/results/ue_runs.csv`、`docs/experiments/results/runs/<run_id>/`（每场产出与 `run_meta.json`）、`docs/experiments/results/ue_modality_n3.md`、`.json`、`docs/experiments/results/cross_engine_modality.md`、`.json`

**Interfaces:**
- Consumes: 任务 6 到 10 全部命令

- [ ] **Step 1: 生成排程**：`plan-runs --engine ue --seed 2026`，32 行。
- [ ] **Step 2: 逐场执行**：按 `order` 顺序，每场开全新子会话，按协议给材料；d 组每场开始前用 `build-ue --live` 重建白模；c 组与 a、b 组开始前清空该场景区域。每场结束立即 `audit` 并用任务 5 导出观测 JSON。
- [ ] **Step 3: 裁判与报告**：`judge --engine ue` 后 `report` 生成 `ue_modality_n3.md`。
- [ ] **Step 4: 跨引擎汇总**：用同一套裁判重新裁判 Godot 旧样例（新口径），与 UE 结果一起 `report` 生成 `cross_engine_modality.md`；Godot 侧注明"来自 v0.5.1 旧运行，按新口径重判"。
- [ ] **Step 5: 人工实验留空**：报告中人工搭白模耗时与盲评排名两栏保持 `待真人数据`，并附 `human/timing` 与 `blind_eval` 的使用说明。
- [ ] **Step 6: 复现检查**：删除 `ue_modality_n3.*` 后重新执行 Step 3，`git diff --exit-code` 无差异。
- [ ] **Step 7: 提交**

```powershell
git add -A; git commit -m "exp(ue): 四种输入实验 UE 32 场与跨引擎汇总报告"
```
