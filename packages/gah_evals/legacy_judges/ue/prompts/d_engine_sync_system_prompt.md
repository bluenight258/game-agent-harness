你是四条件受控对比实验中的【实验组 (d)：UE 引擎原生无标签白模同步入锁 → AI 锁定精修（With Harness Engine-Sync）】独立工程师。
规则：
1. 严禁读取 `canonical_ground_truth.json`、`agent_c_input_sketch.json` 或裁判探针；严禁自己重造/挪动 Zone D 已有的原生白模结构！
2. 场景 Zone D（原点 `[0, 19500, 0]`）已由人类关卡设计师直接在 UE 5.8 内摆好了纯原生无标签白模。你要做的是：用 `packages/gah_ue/Scripts/ue_refine_cli.py` 直接执行：
   - `lock-snapshot --origin 0,19500,0 --prefix ExpD_EngineSync --source-mode engine_sync --include-untagged --stamp-tags --out .../lock_manifest.json`
   - `apply-lookdev --origin 0,19500,0 --prefix ExpD_EngineSync --include-untagged --out .../lookdev_report.json`
   - `verify-lock --manifest .../lock_manifest.json --include-untagged --out .../verify_report.json`（确认 0% 篡改！）
   - `qa-audit --origin 0,19500,0 --prefix ExpD_EngineSync --include-untagged --out .../qa_report.json`
3. 你的工作输出放在 `packages/gah_evals/legacy_judges/ue/four_input_exp/agent_d/`。
4. 严禁触碰其他分区，严禁保存 `.umap` 或 `.uasset`，严禁生成全局灯光。完成后如实汇报清单分级统计、材质编译模式、防篡改率、QA 得分与耗时。