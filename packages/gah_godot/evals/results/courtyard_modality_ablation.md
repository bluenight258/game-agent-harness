# 中式古典庭院「听雨轩 · 栖云小院」四路输入模态消融实验报告（Scene 2 跨风格复现）

> **实验日期**：2026-12-10（已按复核意见校准指标口径与归因表述）  
> **实机验证环境**：本机真实 **Godot 4.6.1-stable (official)**（Forward+ GPU 渲染 + `--headless` 几何与视线裁判）  
> **研究目的**：检验「引擎原生锁定白模同步 → 受约束 AI 精修」的三项可验证优势（相比 `(c)` 减少场景树重写开销、在锁定结构零破坏前提下 5 项精修达标、由 Harness 确定性校验锁定约束）能否从室内暗调赛博场景（Scene 1 `CYBER VAULT`）泛化到**露天黄昏江南古典建筑园林**（Scene 2 `听雨轩 · 栖云小院`）。

---

## 一、四路明牌实机对比图

![中式古典庭院四路输入模态实机对比](assets/courtyard_labeled_quad.png)

---

## 二、四路实机校准评测结果（完整原始数据见 [`courtyard_ablation_summary.json`](courtyard_ablation_summary.json)）

四路子代理均在空白独立会话下执行，统一开放 `lookdev-export --theme chinese_courtyard` 与 `audit-project`，全程通过防泄题轨迹审计（`blind_audit_clean = True`）：

| 评测指标（R1 单轮锁定基线） | (a) 纯文字描述 | (b) 规范草图 PNG (VLM) | (c) 结构图元 JSON | (d) 引擎锁定白模同步 |
| --- | ---: | ---: | ---: | ---: |
| **Godot 4.6.1 运行报错 / 警告** | `0 / 0` | `0 / 0` | `0 / 0` | **`0 / 0`** |
| **5 项精修清单 / HUD 裁切重叠** | `5/5` · `0/0` | `5/5` · `0/0` | `5/5` · `0/0` | **`5/5` · `0/0`** |
| **院落净尺寸误差** | `2.69%` | `1.21%` | 由输入保证（`0.00%`） | 由输入保证（`0.00%`） |
| **三维位置误差 (3D RMSE，10 地标)** | `0.8675 m` | `0.1546 m` | 由输入保证（`0.0000 m`） | 由输入保证（`0.0000 m`） |
| **二维平面误差 (XZ RMSE) / Mean IoU** | `0.8379 m` / `0.2638` | `0.0045 m` / `0.9588` | 由输入保证（`0.0000 m` / `1.0000`） | 由输入保证（`0.0000 m` / `1.0000`） |
| **真值几何偏离率 (`gt_deviation_rate_pct`，18 项)** | `100.0%（偏离 18 / 共 18）` | `88.89%（偏离 16 / 共 18）` | 由输入保证（`偏离 0 / 共 18`） | 由输入保证（`偏离 0 / 共 18`） |
| **锁定结构改动率 (`locked_mutation_rate_pct`，18 项)** | `N/A（未提供锁定基线）` | `N/A（未提供锁定基线）` | `N/A（仅输入图元 JSON）` | **`0.00%（被改动 0 / 共 18）`** |
| **LLM 推理轮次 (Turns)** | `11` | `18`（最多） | `13` | **`11`（比 b 省 38.9%，比 c 省 15.4%）** |
| **AI 阶段耗时（不含人类前期准备耗时）** | `723.0 s` | `737.0 s` | `790.0 s`（最慢） | **`633.0 s`（比 c 快 19.9%，比 b 快 14.1%）** |
| **有效 Token (`uncached_in + out`)** | `233,423` | `239,751` | `263,818`（最高） | **`211,369`（比 c 省 19.9%，比 b 省 11.8%）** |
| **总计 Token（含缓存读取）** | `999,375` | `1,329,177`（最高） | `1,285,226` | **`970,621`（比 b 省 27.0%，比 c 省 24.5%）** |
| **盲测无泄题轨迹审计** | `CLEAN` | `CLEAN` | `CLEAN` | **`CLEAN`** |

> **指标口径与样本量说明**：`(c)` 与 `(d)` 的几何零误差均由精确输入直接保证，不作为模型推理能力的实验发现；`gt_deviation_rate_pct` 衡量相对真值偏离比例（统一写明「偏离 X / 共 18」），`locked_mutation_rate_pct` 仅用于提供锁定白模基线的 `(d)` 组（写明「被改动 0 / 共 18」）。本表为锁定 R1 单轮数据（`n = 1`），多轮重复（每组 `n = 3` 均值 ± 标准差）与跨模型复现见独立报告 [`modality_multirun_report.md`](modality_multirun_report.md)；端到端总耗时须计入人类在引擎中搭白模的时间（计时工具：[`evals/time_human_graybox.py`](../time_human_graybox.py)）。

---

## 三、跨风格双场景复现分析（Scene 1 赛博金库 vs Scene 2 中式庭院）

1. **纯文字 `(a)` 在复杂多元素庭院中更易发生左右拓扑翻转**：除了 `0.8675 m` 位置漂移与 `0.2638` 低 IoU 外，肉眼可见其把东侧花墙上的**圆月洞门与方花窗左右颠倒**、九曲桥走向完全改道（`gt_deviation_rate_pct = 100.0%`，偏离 `18 / 共 18`），印证纯文字无法可靠传达精确空间拓扑意图。
2. **草图 PNG `(b)` 在 3D 高度/厚度维度偏离显著放大**：本场景包含院坪厚、池底深、台基高、九曲桥面高与围墙厚等更丰富的三维竖向层级；尽管模型再次靠像素采样把平面 `XZ` 对齐到 `IoU = 0.9588`，相对真值几何偏离率 (`gt_deviation_rate_pct`) 仍高达 **`88.89%`（偏离 `16 / 共 18`）**，且付出全场最多轮次（`18` 轮）与最高总 Token（`1.33M`）。
3. **结构图元 JSON `(c)` 两次蝉联「最高有效 Token」**：其零几何误差虽由输入保证，但从零把 JSON 编码为整棵 `.tscn` 的转译税在两场景下均最高（赛博金库 `267,045`、中式庭院 `263,818`），在中式庭院中 AI 阶段耗时也最慢（`790.0 s`）。
4. **引擎锁定白模同步 `(d)` 的三项可复现贡献**：两场景均稳定体现（1）相比 `(c)` 免去从零重写场景树开销，轮次与有效 Token/总 Token 更少；（2）在 `locked_mutation_rate_pct = 0.00%`（被改动 `0 / 共 18`）前提下 5 项精修全部达标；（3）锁定结构约束由 Harness `refine-audit` 确定性机检验证，不依赖模型自觉。需要指出的是，单次运行约 20% 左右的耗时/Token 差距需通过多轮重复统计波动区间，并且必须叠加「人类搭白模耗时」才能评估端到端总工效。

---

## 四、单图与盲评图板索引

- B 组输入规范草图：[`assets/courtyard_input_sketch.png`](assets/courtyard_input_sketch.png)
- D 组输入人类锁定白模：[`assets/courtyard_ablation_ref_graybox.png`](assets/courtyard_ablation_ref_graybox.png)
- 四路明牌对比四宫格：[`assets/courtyard_labeled_quad.png`](assets/courtyard_labeled_quad.png)
- 四路匿名盲评四宫格：[`assets/courtyard_blind_eval_quad.png`](assets/courtyard_blind_eval_quad.png)
- 四路高清原图：[`a_text`](assets/courtyard_ablation_a_text.png) · [`b_sketch`](assets/courtyard_ablation_b_sketch.png) · [`c_primitives`](assets/courtyard_ablation_c_primitives.png) · [`d_engine_sync`](assets/courtyard_ablation_d_engine_sync.png)
