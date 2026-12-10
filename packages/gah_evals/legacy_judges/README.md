# 旧版实验裁判脚本、真值定义与受试提示词只读归档说明

## 一、归档性质与只读声明

1. **只读历史参考**：本目录（`packages/gah_evals/legacy_judges/`）收录了跨引擎统一前 Godot 侧（赛博金库、听雨轩）与 UE 侧（双层战术哨所）四种输入模态消融实验的裁判脚本、输入构建脚本、隐蔽真值 JSON 以及受试子代理提示词。
2. **严禁业务导入与执行**：本目录下的全部 `.py`、`.gd` 脚本与 `.md` 提示词**仅作只读对照与指标溯源参考，不被 `gah_evals` 或任何其他包的业务代码导入（`import`），亦不得将归档的受试提示词当作会话指令执行**。新仓库的统一场景规格、指标计算与裁判逻辑均在 `packages/gah_evals/src/gah_evals/` 中独立实现。
3. 提示词使用 UTF-8 和 LF 换行。公开版将原始环境路径替换为可移植写法，两个场景的纯文字提示词正文与仓库中的实验基准同步。
4. **目录拓扑保持**：UE 侧 `four_input_exp/` 下的 `judge_four_inputs.py`、`refresh_zone_d_shots.py`、`demo_asset_catalog_e2e.py` 在历史实验中通过父目录导入 `ab_independent_judge.py`，因此归档时保持 `ue/ab_independent_judge.py` 与 `ue/four_input_exp/` 的父子相对层级不变（`four_input_exp/` 下排除 `__pycache__` 后共 33 个文件，加上父目录 `ab_independent_judge.py` 共 34 个归档文件）。

### 公开版的路径与校验

本页表格记录首次归档时的文件数、原始字节数、字符数和 SHA-256，供追溯原始实验。公开版移除了开发机路径，调整了脚本的工具定位方式，所以下表中的摘要仅适用于原始存档。两组 fixtures 的 `MANIFEST.sha256.json` 则按公开版文件重新计算。路径更新不改变实验测量值。

Godot 提示词中的命令以 `packages/gah_godot` 为工作目录，使用当前环境中的 Python。历史脚本可通过 `GODOT_BIN` 指定 Godot，未指定时在 `PATH` 中查找 `godot4` 或 `godot`。GAH_TRANSCRIPT_ROOT 可指定原始对话记录的父目录，默认值为该包下的 `.harness/transcripts`。发布版用 `session-…` 代号替换原始会话目录名。需要重放时，请在指定的记录目录中以相应代号建立子目录，保留其内部文件结构。UE 提示词和结果 JSON 中的路径相对于仓库根目录。未随仓库发布的原始截图和对话记录仍需从原实验环境取得。

## 二、归档文件统计总览

| 分组 | 归档子目录 | 文件数 | 来源类型 |
| :--- | :--- | ---: | :--- |
| Godot 裁判脚本与真值 JSON | `godot/` | 11 | 首次归档从 `scratch/` 复制 |
| Godot 受试提示词（R1 基准与多轮对照） | `godot/prompts/` | 35 | 首次归档按 `transcript_full.jsonl` 行号和 `tool_calls` 索引提取 |
| UE 裁判脚本、真值与实验产物 | `ue/` | 34 | 首次归档从 `scratch/` 复制 |
| UE 受试提示词（四条件任务与系统提示词） | `ue/prompts/` | 8 | 首次归档按 `transcript_full.jsonl` 行号和 `tool_calls` 索引提取 |
| **合计（不含本说明文档）** | `legacy_judges/` | **88** | 首次归档时完成 SHA-256 校验 |

## 三、Godot 侧裁判脚本与隐蔽真值清单（11 个文件）

| 归档相对路径 | 原始归档内路径 | 字节数 | SHA-256 | 用途说明 |
| :--- | :--- | ---: | :--- | :--- |
| `godot/run_courtyard_ablation_judge.py` | `scratch/run_courtyard_ablation_judge.py` | 15117 | `dde117d81fe75c402d36f970b0d034553d64d324cfd1e635f4252b375e979861` | 听雨轩 R1 四路消融实机裁判主脚本 |
| `godot/judge_courtyard_ablation.gd` | `scratch/judge_courtyard_ablation.gd` | 11812 | `2b8ea9734992190c3f73932d170769b8b688f697742998d79fd718d77de99801` | 听雨轩 Godot 4.6.1 引擎内几何裁判、射线检测与渲染抓图脚本 |
| `godot/run_modality_ablation_judge.py` | `scratch/run_modality_ablation_judge.py` | 15873 | `0fc74f44e17e6f1bd1353c9ae183d47994bad453225dc8dd286eb6774aba97ea` | 赛博金库 R1 四路消融实机裁判主脚本 |
| `godot/judge_modality_ablation.gd` | `scratch/judge_modality_ablation.gd` | 12384 | `8190685745e827795c7ecc2d887a0dca0ff3139d6a535236be486be1aed8b7d8` | 赛博金库 Godot 4.6.1 Headless 几何包围盒与 4 组物理射线裁判脚本 |
| `godot/capture_real_godot.gd` | `scratch/capture_real_godot.gd` | 6191 | `07d0bcde65ef767799f0b2eab62f1b23cfc96b35d5d985cd2e92b20397f5f568` | 赛博金库窗口化 GPU 渲染抓图与 2D HUD 溢出重叠审计脚本 |
| `godot/run_multirun_judge.py` | `scratch/run_multirun_judge.py` | 20386 | `bad736bac0476376ddaf216a7f09abc4891c80ebe4674daa34eba242741c1f53` | 赛博金库与听雨轩双场景多轮（R1/R2/R3）及跨模型（flash）统一裁判汇总脚本 |
| `godot/build_courtyard_ablation_inputs.py` | `scratch/build_courtyard_ablation_inputs.py` | 17268 | `929096fc793ffed165c1d0a4378064b2f0cd5401234f2ff52e5d65fcc445b5aa` | 听雨轩真值 JSON、锁定白模、B 组俯视草图与 C 组结构图元生成脚本 |
| `godot/build_modality_ablation_inputs.py` | `scratch/build_modality_ablation_inputs.py` | 18435 | `35b65a80d877ed435fa2a02fbe6bc0dda6b9b6232d1db6c57e43d6c65a70c64e` | 赛博金库真值 JSON、锁定白模、B 组俯视草图与 C 组结构图元生成脚本 |
| `godot/prepare_multirun_workspaces.py` | `scratch/prepare_multirun_workspaces.py` | 3783 | `51fe8de5630c2c147629336e6f15da2540c37671ee646c702855eafc136b396b` | 双场景多轮与跨模型 24 个隔离工程目录初始化脚本 |
| `godot/courtyard_ground_truth.json` | `scratch/courtyard_ground_truth.json` | 7823 | `99b80278005a73597a5b1b025990fb7c0a41639c8ea6f577097761cdfe765928` | 听雨轩隐蔽真值 JSON（10 项核心地标与 18 项锁定结构基线） |
| `godot/cyber_vault_ground_truth.json` | `scratch/cyber_vault_ground_truth.json` | 4532 | `c0693b929a1f75b15b7f3d108ffe29221e74c11d41713ede6e8ba8b4b77800df` | 赛博金库隐蔽真值 JSON（9 项核心地标与 8 块外壳墙体结构基线） |

## 四、Godot 侧受试提示词提取清单（35 个文件）

源归档内的日志路径为 `.system_generated/logs/transcript_full.jsonl`

| 归档相对路径 | 源日志坐标（1-based 行号与字段） | 字符数 | 字节数 | SHA-256 | 用途说明 |
| :--- | :--- | ---: | ---: | :--- | :--- |
| `godot/prompts/cyber_vault/_system_prompt.md` | `第 725 行, tool_calls[2].args.SystemPrompt` | 682 | 1156 | `31e98a793425c06c8197b32d2ff0ba7e435d7cf6a42a8b5c7a7ee92869332c5d` | 赛博金库 R1 四组受试子代理共享系统提示词（godot_modality_worker） |
| `godot/prompts/cyber_vault/a_text.md` | `第 729 行, tool_calls[1].args.Prompt` | 2339 | 4014 | `927252dd11634ade96df4c428d9cc37ca733bf42029e56c3bcc680eabab4f921` | 赛博金库 R1 条件 a（纯文字描述）受试任务提示词 |
| `godot/prompts/cyber_vault/b_sketch_png.md` | `第 729 行, tool_calls[2].args.Prompt` | 2130 | 3411 | `cbf03c9d45539e4553ea796585f752e9c25675fbe486afdacfaa2b5268973369` | 赛博金库 R1 条件 b（规范草图 PNG）受试任务提示词 |
| `godot/prompts/cyber_vault/c_primitives.md` | `第 729 行, tool_calls[3].args.Prompt` | 2157 | 3410 | `f8f12cb8e0aa3b597c7a71d711ec4afdaeaff1ce61aae53077a2c0847200c993` | 赛博金库 R1 条件 c（结构图元 JSON）受试任务提示词 |
| `godot/prompts/cyber_vault/d_engine_sync.md` | `第 729 行, tool_calls[4].args.Prompt` | 3002 | 4543 | `dcb9f8c240186ac5c475a8e4d07a0e627591bc4822dd75e0c2c8b50f4961b4e6` | 赛博金库 R1 条件 d（引擎锁定白模同步）受试任务提示词 |
| `godot/prompts/tingyu_courtyard/_system_prompt.md` | `第 953 行, tool_calls[2].args.SystemPrompt` | 1710 | 2892 | `417fd45c1f7353b97b5bedf4acfd6d75fc7d20473827ed881ebc795830276f42` | 听雨轩全部 16 场受试子代理共享系统提示词（godot_courtyard_modality_worker） |
| `godot/prompts/tingyu_courtyard/a_text.md` | `第 957 行, tool_calls[0].args.Prompt` | 1644 | 2937 | `a31f7563d473b0aa8a29a35404bc15101f185d3f27aab55553f2315713583a56` | 听雨轩 R1 条件 a（纯文字描述）受试任务提示词 |
| `godot/prompts/tingyu_courtyard/b_sketch_png.md` | `第 957 行, tool_calls[1].args.Prompt` | 1541 | 2338 | `21f7b2bcd9d1d7a35851493b62f8e569f575b95117e3bfeded7d1c8a728b7099` | 听雨轩 R1 条件 b（规范草图 PNG）受试任务提示词 |
| `godot/prompts/tingyu_courtyard/c_primitives.md` | `第 957 行, tool_calls[2].args.Prompt` | 1549 | 2312 | `1844cbd6eb02cc4c7964d89b8e85939bcf5bd7a1bc1e37e17333d1bc79fc6798` | 听雨轩 R1 条件 c（结构图元 JSON）受试任务提示词 |
| `godot/prompts/tingyu_courtyard/d_engine_sync.md` | `第 957 行, tool_calls[3].args.Prompt` | 2560 | 3843 | `4cc9812512a8303e9f7d848198bfd6e4de85b140881981a275a09a55c4339a2a` | 听雨轩 R1 条件 d（引擎锁定白模同步）受试任务提示词 |
| `godot/prompts/multirun/cyber_vault_system_prompt.md` | `第 1025 行, tool_calls[0].args.SystemPrompt` | 1584 | 2531 | `e6f3373f1f5fc29387b0291ec8f503433313e97138a6baab78a2186e74ebbc4f` | 赛博金库多轮（R2/R3）与跨模型（flash）共 12 场共享系统提示词（godot_vault_modality_worker） |
| `godot/prompts/multirun/vault_r2/a_text.md` | `第 1027 行, tool_calls[1].args.Prompt` | 1313 | 2022 | `1ddedb11c065a0fcb42e5900ea6ecdc14a193b0e21b855bef234744b3e3da3fd` | 赛博金库 R2 重复组条件 a 受试任务提示词 |
| `godot/prompts/multirun/vault_r2/b_sketch_png.md` | `第 1027 行, tool_calls[2].args.Prompt` | 1170 | 1546 | `e51e0280fff1c21703ecc9b0c9aaeb461a1a2452d3477b5cbbcd4904c72dee9a` | 赛博金库 R2 重复组条件 b 受试任务提示词 |
| `godot/prompts/multirun/vault_r2/c_primitives.md` | `第 1027 行, tool_calls[3].args.Prompt` | 1180 | 1554 | `80b5e84437da67b8e835949efe54a05bc17bfe228851fdebbe0bbb8b13cc259b` | 赛博金库 R2 重复组条件 c 受试任务提示词 |
| `godot/prompts/multirun/vault_r2/d_engine_sync.md` | `第 1027 行, tool_calls[4].args.Prompt` | 1114 | 1516 | `5ff4968d7bb80f8e9c30d33d4278556197e81428e54c6c65653ced0dba05ce9a` | 赛博金库 R2 重复组条件 d 受试任务提示词 |
| `godot/prompts/multirun/vault_r3/a_text.md` | `第 1027 行, tool_calls[5].args.Prompt` | 1313 | 2022 | `f622ca8a48bb0edd86729a47e1c0ed8e923712a5bead6f41db926bb29439f1c9` | 赛博金库 R3 重复组条件 a 受试任务提示词 |
| `godot/prompts/multirun/vault_r3/b_sketch_png.md` | `第 1027 行, tool_calls[6].args.Prompt` | 1170 | 1546 | `33518b8d3ad685f6f9b8fe11855fefbfeb6b34580b084c1cb090fd16eb1f78cc` | 赛博金库 R3 重复组条件 b 受试任务提示词 |
| `godot/prompts/multirun/vault_r3/c_primitives.md` | `第 1027 行, tool_calls[7].args.Prompt` | 1180 | 1554 | `406cda60e2ab1851900ea2d9a4356cd687d5fe596e1e55423c1652ea8bc74049` | 赛博金库 R3 重复组条件 c 受试任务提示词 |
| `godot/prompts/multirun/vault_r3/d_engine_sync.md` | `第 1027 行, tool_calls[8].args.Prompt` | 1114 | 1516 | `78eb6671f663e543cb340077e8011627c4cb4d57de0d1c70f655da3b88e1b4cb` | 赛博金库 R3 重复组条件 d 受试任务提示词 |
| `godot/prompts/multirun/vault_flash/a_text.md` | `第 1082 行, tool_calls[1].args.Prompt` | 1291 | 1910 | `018bcfb7e0b74a0d8e13d00071533ccd8742ed2b8bfafe20caa98a572f23a872` | 赛博金库 flash 跨模型组条件 a 受试任务提示词 |
| `godot/prompts/multirun/vault_flash/b_sketch_png.md` | `第 1082 行, tool_calls[2].args.Prompt` | 1155 | 1503 | `84f6e8e3d9ae9cfac7c66d792ab0bc5aff48a4c5e80b8246d40f817280314acd` | 赛博金库 flash 跨模型组条件 b 受试任务提示词 |
| `godot/prompts/multirun/vault_flash/c_primitives.md` | `第 1082 行, tool_calls[3].args.Prompt` | 1199 | 1575 | `301eb2d1652b1aeb4be18d46c2f546730f476149b6e7e1d462be0d06e78cda9e` | 赛博金库 flash 跨模型组条件 c 受试任务提示词 |
| `godot/prompts/multirun/vault_flash/d_engine_sync.md` | `第 1082 行, tool_calls[4].args.Prompt` | 1127 | 1527 | `0f01116fa843b5e8666ff1f8a8789d1603cc3f662bdd70eaa636a31c3378645b` | 赛博金库 flash 跨模型组条件 d 受试任务提示词 |
| `godot/prompts/multirun/courtyard_r2/a_text.md` | `第 1070 行, tool_calls[1].args.Prompt` | 1553 | 2752 | `c5366547b98ed36ee3aa455cd6a34948a53fe597371d5fa8d9356baecf525153` | 听雨轩 R2 重复组条件 a 受试任务提示词 |
| `godot/prompts/multirun/courtyard_r2/b_sketch_png.md` | `第 1070 行, tool_calls[2].args.Prompt` | 1319 | 1778 | `826929e471b9b9b8267b0c0395496d3dfb8f00a910f4159e94d02686beeb4a3f` | 听雨轩 R2 重复组条件 b 受试任务提示词 |
| `godot/prompts/multirun/courtyard_r2/c_primitives.md` | `第 1070 行, tool_calls[3].args.Prompt` | 1285 | 1667 | `152f7a8e653e49d066c2176c79c4d35b4e4838d8dc2648d4a5b87551e05a89e4` | 听雨轩 R2 重复组条件 c 受试任务提示词 |
| `godot/prompts/multirun/courtyard_r2/d_engine_sync.md` | `第 1070 行, tool_calls[4].args.Prompt` | 1331 | 1835 | `317c452c8b86b000aee12cde236fab1782d250a9e3d2131bac8efeb314308a79` | 听雨轩 R2 重复组条件 d 受试任务提示词 |
| `godot/prompts/multirun/courtyard_r3/a_text.md` | `第 1070 行, tool_calls[5].args.Prompt` | 1553 | 2752 | `199ce798c8718ca1409f0bdc2ee75faeb494dd66f1ad7f5a8d2795a599b75c46` | 听雨轩 R3 重复组条件 a 受试任务提示词 |
| `godot/prompts/multirun/courtyard_r3/b_sketch_png.md` | `第 1070 行, tool_calls[6].args.Prompt` | 1319 | 1778 | `1420291fa951a8720f8bc4eaaf62ea973f9d3b4f813623242a05319f71ec0766` | 听雨轩 R3 重复组条件 b 受试任务提示词 |
| `godot/prompts/multirun/courtyard_r3/c_primitives.md` | `第 1070 行, tool_calls[7].args.Prompt` | 1285 | 1667 | `056493c33c0c5e294f026a1fc98f0a5e8086570e6d294ce49b8e77008bc7017b` | 听雨轩 R3 重复组条件 c 受试任务提示词 |
| `godot/prompts/multirun/courtyard_r3/d_engine_sync.md` | `第 1070 行, tool_calls[8].args.Prompt` | 1331 | 1835 | `9d321bdbd3278ab8a29ab7d243d4bafc076588798b2148221f009073c1a7e26a` | 听雨轩 R3 重复组条件 d 受试任务提示词 |
| `godot/prompts/multirun/courtyard_flash/a_text.md` | `第 1082 行, tool_calls[5].args.Prompt` | 1134 | 1765 | `b45a4402c972254e928ac308cc904c6c2dc4e5485ddae50e3cf1d0d4a1e98a14` | 听雨轩 flash 跨模型组条件 a 受试任务提示词 |
| `godot/prompts/multirun/courtyard_flash/b_sketch_png.md` | `第 1082 行, tool_calls[6].args.Prompt` | 1155 | 1484 | `9b267fb288f897cbec0e2c5772b97187766f28e3a7baf6f1c7449fadd5ba0ec7` | 听雨轩 flash 跨模型组条件 b 受试任务提示词 |
| `godot/prompts/multirun/courtyard_flash/c_primitives.md` | `第 1082 行, tool_calls[7].args.Prompt` | 1183 | 1517 | `ff7f020280d72d3ec3f33bfcc7a428e8e202944c67bacdf133d403b1790d6365` | 听雨轩 flash 跨模型组条件 c 受试任务提示词 |
| `godot/prompts/multirun/courtyard_flash/d_engine_sync.md` | `第 1082 行, tool_calls[8].args.Prompt` | 1225 | 1695 | `9eb4e8569479e38ec6e93b1014473826ffbdb97f8751c7f7a83e240c2e5be6c8` | 听雨轩 flash 跨模型组条件 d 受试任务提示词 |

## 五、UE 侧裁判脚本、真值与实验记录清单（34 个文件）

| 归档相对路径 | 原始归档内路径 | 字节数 | SHA-256 | 用途说明 |
| :--- | :--- | ---: | :--- | :--- |
| `ue/ab_independent_judge.py` | `scratch/ab_independent_judge.py` | 16844 | `17252ce60b2c2ace13db53461803a2952c9dde7ac3661649e4ffa24ba8fa4901` | UE 裁判父目录关联依赖模块（提供 rc_exec、extract_marker、capture_live_shot） |
| `ue/four_input_exp/agent_a/build_zone_a.py` | `scratch/four_input_exp/agent_a/build_zone_a.py` | 52766 | `63eedcebd10f925acb11109cc2818361ab4eba18b3c96430559507ff25d1f92f` | 条件 a（纯文字无 Harness）受试子代理编写的建造脚本 |
| `ue/four_input_exp/agent_a/probe_ue.py` | `scratch/four_input_exp/agent_a/probe_ue.py` | 6844 | `b5939e7318fb97ef20ce6c3c02b5d9efe461f2b0e5551b8e65e704c2f6722e4e` | 条件 a 受试子代理编写的辅助探测脚本 |
| `ue/four_input_exp/agent_b/build_zone_b.py` | `scratch/four_input_exp/agent_b/build_zone_b.py` | 41323 | `09e7818593fa0f7fc557b1a148c4087e35dea0294065092b5011be2efc43e838` | 条件 b（手绘草图 PNG 无 Harness）受试子代理编写的建造脚本 |
| `ue/four_input_exp/agent_c/lock_manifest.json` | `scratch/four_input_exp/agent_c/lock_manifest.json` | 59567 | `26a801e6eb00fbccf389cb406ce79ef96e545122b226cbc269c5b96e185c378c` | Zone C 三级结构锁快照清单（40 locked 加 11 protected） |
| `ue/four_input_exp/agent_c/lookdev_report.json` | `scratch/four_input_exp/agent_c/lookdev_report.json` | 609 | `8d90de761ada22c30dfebea9e78269210da4c305c7f36a4a4e74880873db744d` | Zone C Lookdev 材质与细化输出报告 |
| `ue/four_input_exp/agent_c/qa_report.json` | `scratch/four_input_exp/agent_c/qa_report.json` | 1889 | `a3d6ae5279414c16645797fae208827bd1347639f54efdcac1e9f6d93db6d0b7` | Zone C 5 项玩法与视觉 QA 报告 |
| `ue/four_input_exp/agent_c/run_zone_c.py` | `scratch/four_input_exp/agent_c/run_zone_c.py` | 12172 | `e7a14010eb5d4bebd821d4f99f6b20e172b61403d945c42cfcf30e3d3ad7134c` | 条件 c（工坊图元锁定加精修）受试子代理编写的编排脚本 |
| `ue/four_input_exp/agent_c/verify_report.json` | `scratch/four_input_exp/agent_c/verify_report.json` | 420 | `aa8dcf50a2d3983fff9d5cd1fd61052ea66362b69fde990755345b70c412a927` | Zone C 结构锁防篡改校验报告 |
| `ue/four_input_exp/agent_c/zone_c_summary.json` | `scratch/four_input_exp/agent_c/zone_c_summary.json` | 2709 | `ed886ac1ec7a856049caa301d44af9c90e7e1112f578daccaed1d4e57beaa134` | Zone C 全闭环汇总 JSON |
| `ue/four_input_exp/agent_c_input_sketch.json` | `scratch/four_input_exp/agent_c_input_sketch.json` | 6260 | `6a74bf7e185f4fe641879782e1913ab6c161f53be745e5ab183a9d622f7172de` | 提供给条件 c 受试组的工坊多层结构图元输入 JSON |
| `ue/four_input_exp/agent_d/lock_manifest.json` | `scratch/four_input_exp/agent_d/lock_manifest.json` | 41253 | `1e9a8efedb2fc15d0d176965c7b3cb5a9e8d8252c8741223fed365a9cb696c0f` | Zone D 原生无标签白模同步三级锁清单（36 locked 加 9 protected 加 1 editable） |
| `ue/four_input_exp/agent_d/lookdev_report.json` | `scratch/four_input_exp/agent_d/lookdev_report.json` | 608 | `45542b5474afa491e2d3403f6073c6ec735be6b181eea93446e1b279fe80c885` | Zone D Lookdev 材质与细化输出报告 |
| `ue/four_input_exp/agent_d/qa_report.json` | `scratch/four_input_exp/agent_d/qa_report.json` | 1889 | `c4e50452518d28d231729da0300e77f6bf69c94dc54659ab417454066c1d8a42` | Zone D 5 项玩法与视觉 QA 报告 |
| `ue/four_input_exp/agent_d/run_zone_d.py` | `scratch/four_input_exp/agent_d/run_zone_d.py` | 9583 | `6f454d24dbaf22013ce025b954b2e318156420d98722ff06b441c22e2d5224b9` | 条件 d（UE 原生白模同步入锁加精修）受试子代理编写的编排脚本 |
| `ue/four_input_exp/agent_d/verify_report.json` | `scratch/four_input_exp/agent_d/verify_report.json` | 418 | `c7871e908e984dda47a640a8223ac489ea1dddbb0962f7065b9ed70653cc0db2` | Zone D 结构锁防篡改校验报告 |
| `ue/four_input_exp/agent_d/zone_d_summary.json` | `scratch/four_input_exp/agent_d/zone_d_summary.json` | 2757 | `9931e2fdd463ad4496e112977a5b8bc7705b84c37f209561794aa42114e5c593` | Zone D 全闭环汇总 JSON |
| `ue/four_input_exp/canonical_ground_truth.json` | `scratch/four_input_exp/canonical_ground_truth.json` | 14920 | `48cf1eaed63702b4dd2e0a9536a4020a10a066218c6bafd22bfe8b1b78ff160d` | UE 双层战术哨所真值文件（含 4 分区、10 个空间地标、17 条物理射线探针与工坊草图） |
| `ue/four_input_exp/canonical_ray_probes.json` | `scratch/four_input_exp/canonical_ray_probes.json` | 3583 | `4cf4ec8b84b886cf8459914baa325825678c9c65caccd6adbe0a8ad2624330b5` | UE 双层战术哨所 17 条统一物理射线探针独立 JSON 文件 |
| `ue/four_input_exp/demo_asset_catalog_e2e.py` | `scratch/four_input_exp/demo_asset_catalog_e2e.py` | 17539 | `43f6770726c51b271977247e5ef6f5e39629f8ef2e48b53ea3231c7307fa0fea` | Zone E AssetRegistry 真实资产检索、偏心 Pivot 贴地替换与防篡改端到端验证脚本 |
| `ue/four_input_exp/demo_asset_replace/asset_catalog.json` | `scratch/four_input_exp/demo_asset_replace/asset_catalog.json` | 7242 | `022f8cfba6419eeddda733dabc0042355b436bd748ea8d93d66593078ba4b442` | Zone E 资产索引清单 |
| `ue/four_input_exp/demo_asset_replace/dryrun_plan.json` | `scratch/four_input_exp/demo_asset_replace/dryrun_plan.json` | 8134 | `078d667852cb294ca29166d21354f14ff860d4923552a2c97e2800d56abb6fb6` | Zone E 资产替换预演计划 |
| `ue/four_input_exp/demo_asset_replace/e2e_summary.json` | `scratch/four_input_exp/demo_asset_replace/e2e_summary.json` | 6130 | `bce4f8e859d2f80ce847a74a6bfa765a539199af670a00918968176b79ae4626` | Zone E 端到端汇总 JSON |
| `ue/four_input_exp/demo_asset_replace/lock_manifest.json` | `scratch/four_input_exp/demo_asset_replace/lock_manifest.json` | 41393 | `ed21dc25dea71c982168433489e6ccf3c7e7870849478fcf08dcf86646b54a15` | Zone E 锁定清单 |
| `ue/four_input_exp/demo_asset_replace/lookdev_with_assets.json` | `scratch/four_input_exp/demo_asset_replace/lookdev_with_assets.json` | 2809 | `996337c50ed7df6af8a88b7f90cafbe6a291d079c514fda26fc76c5699608bde` | Zone E 带资产替换的 Lookdev 报告 |
| `ue/four_input_exp/demo_asset_replace/qa_audit.json` | `scratch/four_input_exp/demo_asset_replace/qa_audit.json` | 5008 | `c187fccb9e9541bf2f680a6107b6cec69dc608cf892a58f657eca90d47549380` | Zone E QA 审计报告 |
| `ue/four_input_exp/demo_asset_replace/verify_lock.json` | `scratch/four_input_exp/demo_asset_replace/verify_lock.json` | 418 | `c4c9d9f2b9d363ef0ce08d7fb739e1a728f2f71aaa9be09fd6a0c704c7f58b21` | Zone E 锁核验报告 |
| `ue/four_input_exp/input_sketch_b.png` | `scratch/four_input_exp/input_sketch_b.png` | 111284 | `776f6e85d2cae04f2d4b561141a3eeb482ee04c1ce8069bb3e5309bc7fb5a67e` | 提供给条件 b 受试组的 1200x800 手绘风双层战术哨所平面草图 PNG |
| `ue/four_input_exp/judge_four_inputs.py` | `scratch/four_input_exp/judge_four_inputs.py` | 13198 | `3f3b56f65e23659fe4cf99656d37bea75fecff4ce61b6e1f0779236cf927e63a` | UE 四输入源第三方统一裁判与同机位多角度实机抓图脚本 |
| `ue/four_input_exp/judge_four_inputs_report.json` | `scratch/four_input_exp/judge_four_inputs_report.json` | 44021 | `a984f9184cd75fcd80c7aa1c8d586b861402dfdda4a3bbbbfd823a0a2c4f077e` | UE 四输入源第三方裁判完整原始输出报告 JSON |
| `ue/four_input_exp/rebuild_c_and_d.py` | `scratch/four_input_exp/rebuild_c_and_d.py` | 2407 | `787ea042786754eb87efc5c794730ec7e547d9cbde45b4989b21605e978699f6` | 重置 Zone D 原生白模并重跑 Group C 与 Group D 编排脚本 |
| `ue/four_input_exp/refresh_zone_d_shots.py` | `scratch/four_input_exp/refresh_zone_d_shots.py` | 3793 | `31e07df4ba022d4980edc70d95ec97574a79a3fc16d48dc182878068571aa8d0` | 刷新 Group D 评测数据与纯净无图标实机截图脚本 |
| `ue/four_input_exp/setup_experiment.py` | `scratch/four_input_exp/setup_experiment.py` | 29001 | `a67efefbb045de382e49dca7f70da7b55ef4abc67303cab0070f881de120ee13` | UE 四输入源实验初始化主脚本（清理 4 分区、生成真值与草图、在 Zone D 预置 46 个无标签原生白模） |
| `ue/four_input_exp/zone_d_whitebox_baseline_qa.json` | `scratch/four_input_exp/zone_d_whitebox_baseline_qa.json` | 4538 | `1c3b7124acb1fabf2b745de4b658742d35f592cadd5881e5b21474e7d5687ffa` | Zone D 原生无标签白模精修前实机 QA 基线快照 |

## 六、UE 侧受试提示词提取清单（8 个文件）

源归档内的日志路径为 `.system_generated/logs/transcript_full.jsonl`

| 归档相对路径 | 源日志坐标（1-based 行号与字段） | 字符数 | 字节数 | SHA-256 | 用途说明 |
| :--- | :--- | ---: | ---: | :--- | :--- |
| `ue/prompts/a_text_system_prompt.md` | `第 3575 行, tool_calls[3].args.SystemPrompt` | 716 | 1254 | `b4c62ed5287dbaffc2d355ad00988c24bdeb5de30077b27c6f04d8da100fdbe4` | UE 双层战术哨所条件 a 受试子代理系统提示词（exp4-group-a-text） |
| `ue/prompts/a_text.md` | `第 3583 行, tool_calls[1].args.Prompt` | 1706 | 3025 | `b3325d2fc0cdf029d27c8a20e95417416c4fafa09663b0b801e7e88449452c95` | UE 双层战术哨所条件 a（纯文字无 Harness）受试任务提示词 |
| `ue/prompts/b_sketch_png_system_prompt.md` | `第 3575 行, tool_calls[4].args.SystemPrompt` | 647 | 1131 | `9427c79f0ed20cf4f4665ba53994a5ddd848bfc06f6b82a91fc4340e9215879d` | UE 双层战术哨所条件 b 受试子代理系统提示词（exp4-group-b-sketch） |
| `ue/prompts/b_sketch_png.md` | `第 3598 行, tool_calls[1].args.Prompt` | 1545 | 2541 | `7dd43062375241004962d1365cee62aa6b99fe25eec1bd629a45c92d9f574d25` | UE 双层战术哨所条件 b（手绘草图 PNG 无 Harness）受试任务提示词 |
| `ue/prompts/c_studio_lock_system_prompt.md` | `第 3575 行, tool_calls[5].args.SystemPrompt` | 707 | 1069 | `41b7416dc9a05ec6505fb71670c977b7acaf9587dd985c9aec53bba9b58de417` | UE 双层战术哨所条件 c 受试子代理系统提示词（exp4-group-c-studio） |
| `ue/prompts/c_studio_lock.md` | `第 3607 行, tool_calls[1].args.Prompt` | 2351 | 3233 | `05c71b3d9f745eb1bebd4725f12abfcb0ebb8fe9d411931cf2eacf15c0f07950` | UE 双层战术哨所条件 c（Studio 图元白盒锁定加精修）受试任务提示词 |
| `ue/prompts/d_engine_sync_system_prompt.md` | `第 3575 行, tool_calls[6].args.SystemPrompt` | 1007 | 1409 | `d1af57f8f3c7d2ddb7b1e4f2059489c0c360cec4e96e30cb96fb2241b8b03408` | UE 双层战术哨所条件 d 受试子代理系统提示词（exp4-group-d-engine） |
| `ue/prompts/d_engine_sync.md` | `第 3624 行, tool_calls[1].args.Prompt` | 1631 | 2283 | `d886de701617ee109ae04875f081c03633034dc63be275994ee00ce809b3f878` | UE 双层战术哨所条件 d（UE 原生无标签白模同步加精修）受试任务提示词 |
