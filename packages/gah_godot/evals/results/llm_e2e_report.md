# Godot 4.x Agent Harness 真实 LLM 端到端对比评测报告

- **执行模式**：`subagent_blind_eval`
- **实测模型**：`Antigravity Blind Subagent (Gemini Flash) [gemini-4-hydrogen-tiered-high]`
- **评测任务数**：`6` 道多步 2D / 3D 开放关卡构建任务（`LLM-01, LLM-02, LLM-03, LLM-04, LLM-05, LLM-06`）
- **生成时间 (UTC)**：`2026-12-09T10:52:35.671038+00:00`
- **盲测零泄题审计**：`all_clean=True`（违规读取源码数：`0`）

## 1. 双臂核心指标总览（Baseline vs Full Harness）

| 指标 | Baseline（55 扁平工具 / 无视觉 QA / 无回读护栏） | Full Harness（4 元工具 + 五层回读护栏 + 视觉 QA） |
| --- | ---: | ---: |
| **总任务通过率** | **6 / 6（100.0%）** | **6 / 6（100.0%）** |
| 纯多步构建通过率（LLM-01 / LLM-02） | 2 / 2（100.0%） | 2 / 2（100.0%） |
| 排障 / 视觉 / 护栏多步通过率（LLM-03 到 LLM-06） | 4 / 4（100.0%） | 4 / 4（100.0%） |
| 平均客观完整度得分（0.0–1.0） | 1.0 | 1.0 |
| 平均业务执行步数（`action_steps`） | 11.17 | 13.0 |
| 平均发现元工具调用（`discovery_calls`） | 0.0 | 3.33 |
| 平均总工具调用（`total_calls`） | 11.17 | 16.33 |
| 平均大模型推理轮次（`llm_turns`） | 19.33 | 24.67 |
| 首轮暴露 Schema Tokens（工具数） | 4577（55 工具） | 290（4 元工具，节省 **93.66%**） |
| 协议载荷模拟累计 Context Tokens（剔除宿主底噪） | 412,688 | 633,846（相对增加 **+53.59%**（受 L4 全量回读快照与多轮发现/看图开销影响）） |
| 真实模型新输入 Tokens（`sum(input_tokens)`） | 420,930 | 558,078 |
| 真实模型缓存命中 Tokens（`sum(cache_read_tokens)`） | 3,072,996 | 4,316,607 |
| 真实模型输出 Tokens（`sum(output_tokens)`） | 79,285 | 110,855 |
| 真实模型总处理 Tokens（含缓存前缀） | 3,573,211 | 4,985,540 |
| 护栏拦截与自愈事件数 | 0 | 1 |
| 真实视口 PNG / 四视图视觉自检次数 | 0 | 9 |
| Playtest 期间脏存盘次数 | 0 | 0 |

> **Token 口径说明**：盲测子代理模式中「真实模型总处理 Tokens」包含 Antigravity 宿主基础系统提示词及多轮缓存前缀（`input_tokens` 为单轮未命中缓存新输入，`cache_read_tokens` 为单轮缓存命中），而「协议载荷模拟累计 Context Tokens」仅统计 Godot 工具 Schema 与工具往返 JSON，便于剔除宿主底噪观察 Tool Search 的真实上下文压缩收益。

## 2. 分任务逐项实测对比（LLM-01 到 LLM-06）

| 任务 ID | 维度 / 类别 | Baseline 结果（得分 / 步数 / 新输入+输出 Token） | Full Harness 结果（得分 / 步数 / 新输入+输出 Token） | 关键差异观察 |
| --- | --- | --- | --- | --- |
| `LLM-01` 3D 对称双柱布尔拱门广场 | `3d` / `pure_authoring` | **PASS**（1.00 / 业务 8 步·总 8 调 / 75,982 tok） | **PASS**（1.00 / 业务 15 步·总 18 调 / 115,213 tok） | 视觉 QA 看图 2 次 |
| `LLM-02` 2D Godot 4.3+ TileMapLayer 阶梯平台关 | `2d` / `pure_authoring` | **PASS**（1.00 / 业务 13 步·总 13 调 / 89,789 tok） | **PASS**（1.00 / 业务 14 步·总 17 调 / 136,539 tok） | 视觉 QA 看图 2 次 |
| `LLM-03` 3D 掩体阵地精确布置与故障排查 | `3d` / `readback_recovery` | **PASS**（1.00 / 业务 9 步·总 9 调 / 74,020 tok） | **PASS**（1.00 / 业务 12 步·总 15 调 / 89,422 tok） | Harness 护栏触发: `SILENT_NO_OP_DETECTED`；视觉 QA 看图 1 次 |
| `LLM-04` 3D 展厅视觉遮挡、浮空与照明修缮 | `3d` / `visual_qa_repair` | **PASS**（1.00 / 业务 7 步·总 7 调 / 77,650 tok） | **PASS**（1.00 / 业务 9 步·总 12 调 / 86,451 tok） | 视觉 QA 看图 2 次 |
| `LLM-05` 2D 机关走廊扩展与锁定出生点保护 | `2d` / `guardrail_and_layout` | **PASS**（1.00 / 业务 14 步·总 14 调 / 86,011 tok） | **PASS**（1.00 / 业务 12 步·总 15 调 / 92,238 tok） | 视觉 QA 看图 1 次 |
| `LLM-06` 3D 运行态避险、批量柱廊构建与安全保存 | `3d` / `guardrail_and_layout` | **PASS**（1.00 / 业务 16 步·总 16 调 / 96,763 tok） | **PASS**（1.00 / 业务 16 步·总 21 调 / 149,070 tok） | 视觉 QA 看图 1 次 |

## 3. 本机真实 Godot 4.x 无头实机交叉校验

- **状态**：`ok=True`（零残留清理 `clean=True`，耗时 `611.5 ms`）
- **探测引擎版本**：`4.6.1-stable (official)`
- **实机实例化结果**：3D 节点 `7` 个、2D 节点 `7` 个、`TileMapLayer` 实机瓦片格数 `16`、磁盘资源写入 `0`

## 4. 一键复现命令（直连外部 API / 本地 Ollama / 盲测汇总）

```powershell
$env:PYTHONPATH="src"
# 1. 直连本地 Ollama 或 OpenAI 兼容多模态接口
python evals/run_llm_e2e_eval.py --provider openai_compat --base-url http://127.0.0.1:11434/v1 --model qwen2.5vl:7b --verify-godot-headless

# 2. 直连 Google Gemini 多模态接口
python evals/run_llm_e2e_eval.py --provider gemini --model gemini-2.5-flash --api-key $env:GEMINI_API_KEY --verify-godot-headless
```
