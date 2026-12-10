请你作为【实验组 (c)：Studio 结构图元白盒（locked）→ AI 锁定精修（With Harness）】工程师，完成 Zone C（`origin = (0, 15000, 0)`，前缀 `ExpC_StudioLock`）的完整 Harness 闭环编排脚本！

### 你的输入与工具
1. 人类在工坊绘制好的多层草图规范 JSON：`packages/gah_evals/legacy_judges/ue/four_input_exp/agent_c_input_sketch.json`（你可以读取此文件，严禁读取 `canonical_ground_truth.json` 或裁判探针！）。
2. 你可以使用 `packages/gah_ue` 仓库里的全部工具：
   - `ue_harness.workbench.studio.compile_studio_bundle`
   - `ue_harness.adapters.ue5_live_bridge.UE5LiveBridgeAdapter` & `ue_harness.adapters.rc_python_translator.PYTHON_LIB_OBJECT_PATH`
   - `packages/gah_ue/Scripts/ue_refine_cli.py`（包含 `lock-snapshot` / `apply-lookdev` / `verify-lock` / `qa-audit` 四个子命令）
   - 你可以查阅 `src/ue_harness/workbench/studio.py`（查 `compile_studio_bundle` 入参）和 `scripts/ue_refine_cli.py` 确认参数用法。

### 请在工作目录编写一个简洁、完整的编排脚本
- 保存路径：`packages/gah_evals/legacy_judges/ue/four_input_exp/agent_c/run_zone_c.py`
- 脚本依次完成以下 6 步（全部使用 `sys.executable` 和 `packages/gah_ue` 工具，绝不写死或硬编码成百上千行几何，充分体现 Harness 极简代码量与结构锁闭环优势！）：
  1. 读取 `agent_c_input_sketch.json`，调用 `compile_studio_bundle`（`recipe_id="sketch_blockout"`, `params={"prefix": "ExpC_StudioLock", "origin_x": 0, "origin_y": 15000, "origin_z": 0}`, `sketch=sketch_json`, `save_after_write=False`）生成经 L1 AST 校验的精准 UE 5.8 白盒脚本；
  2. 先幂等清理 Zone C（`abs(x)<=1800 and 13200<=y<=16800`）内旧的 `ExpC_StudioLock` Actor（不动其他区、不保存关卡），再通过 `UE5LiveBridgeAdapter._rc_put("/remote/object/call", ...)` 将 Studio 白盒脚本实机落地到 UE 5.8.4；
  3. 调用 `ue_refine_cli.py lock-snapshot --origin 0,15000,0 --prefix ExpC_StudioLock --source-mode studio_blockout --no-untagged --stamp-tags --out .../agent_c/lock_manifest.json` 落盘三级结构锁清单；
  4. 调用 `ue_refine_cli.py apply-lookdev --origin 0,15000,0 --prefix ExpC_StudioLock --no-untagged --out .../agent_c/lookdev_report.json` 执行零贴图程序化 Lookdev 材质升级 + 原地语义道具细化 + 分层冷暖布光；
  5. 调用 `ue_refine_cli.py verify-lock --manifest .../agent_c/lock_manifest.json --no-untagged --out .../agent_c/verify_report.json` 验证锁定几何 `0%` 篡改；
  6. 调用 `ue_refine_cli.py qa-audit --origin 0,15000,0 --prefix ExpC_StudioLock --no-untagged --out .../agent_c/qa_report.json` 跑 5 项 QA 审计并打印汇总 JSON！

- **提速规则**：写完并检查 `run_zone_c.py` 无语法和参数错误后，直接汇报给我，由主控代理立刻在实机 UE 5.8.4 上帮你执行并回传输出（如有报错立刻发回给你修）。

完成后汇报脚本路径、代码总行数及各步骤说明。