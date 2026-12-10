请你作为【实验组 (d)：UE 引擎原生无标签白模同步入锁 → AI 锁定精修（With Harness Engine-Sync）】工程师，完成 Zone D（`origin = (0, 19500, 0)`，前缀 `ExpD_EngineSync`）的闭环精修编排脚本！

### 场景现状与任务目标
- 实时 UE 5.8.4 的 Zone D（`origin = [0, 19500, 0]`）已经由人类关卡设计师直接在 UE 编辑器内手摆好了一栋**纯原生无标签白模**（46 个 Actor，空 `tags`，素灰 `WorldGridMaterial`，无局部灯光，无语义细部）。
- **核心原则**：你**严禁**重造或挪动任何既有白模结构！你的职责是通过 `packages/gah_ue/Scripts/ue_refine_cli.py` 走通「引擎原生白模同步入锁 → 程序化 Lookdev 精修 → 防篡改核验 → 5 项 QA 审计」四步极简闭环。
- 严禁读取 `canonical_ground_truth.json`、`agent_c_input_sketch.json` 或裁判探针！

### 请编写极简编排脚本
- 保存路径：`packages/gah_evals/legacy_judges/ue/four_input_exp/agent_d/run_zone_d.py`
- 依次用 `subprocess.run`（带 `PYTHONUTF8=1`、`PYTHONIOENCODING=utf-8`）调用 `packages/gah_ue/Scripts/ue_refine_cli.py`：
  1. `lock-snapshot --origin 0,19500,0 --prefix ExpD_EngineSync --source-mode engine_sync --include-untagged --stamp-tags --rc-port 30010 --out .../agent_d/lock_manifest.json`
  2. `apply-lookdev --origin 0,19500,0 --prefix ExpD_EngineSync --include-untagged --rc-port 30010 --out .../agent_d/lookdev_report.json`
  3. `verify-lock --manifest .../agent_d/lock_manifest.json --include-untagged --rc-port 30010 --out .../agent_d/verify_report.json`（硬断言 `passed == True` 且 `locked_violation_rate_pct == 0.0`）
  4. `qa-audit --origin 0,19500,0 --prefix ExpD_EngineSync --include-untagged --rc-port 30010 --out .../agent_d/qa_report.json`
- 将 4 步汇总 JSON 写入 `agent_d/zone_d_summary.json` 并打印到 stdout。
- 绝不保存 `.umap` / `.uasset`，绝不触碰 Zone D 之外的区域。
- **提速规则**：写完并离线语法检查 `run_zone_d.py` 无误后，直接汇报给我由主控代理在实机 UE 5.8.4 上立即运行！

完成后请汇报脚本路径、代码总行数及流程设计。