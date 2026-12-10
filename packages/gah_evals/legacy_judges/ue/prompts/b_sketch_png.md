请你在实时运行中的 UE 5.8.4 编辑器里，围绕分区原点 `origin = (0, 10500, 0)`（Zone B，Actor 命名统一带前缀 `ExpB_Sketch_`），根据人类手绘的双层俯视草图 PNG 编写完整 Python 建造脚本。

### 第一步：必须先看草图
请立即使用 `read_file` 查看人类手绘草图：
`packages/gah_evals/legacy_judges/ue/four_input_exp/input_sketch_b.png`

### 任务要求（手绘草图 PNG + 简短说明，无坐标表、无 Harness）
1. 请尽量忠实还原草图中的 1F 与 2F 平面比例、门洞、射击窗、东南楼梯与 2F 镂空楼梯井、2F 女儿墙/护栏、U 型混凝土掩体、弧形沙袋掩体、全息战术台、补给终端、2F 西北屋顶通信塔与 `PlayerStart` 出生点。
2. 请为地板、墙体、掩体、沙袋、全息/霓虹分别创建纯内存 PBR / 发光材质（注意：严禁保存 `.uasset` 或 `.umap` 到磁盘），并布置 1F/2F 分层冷暖局部 `PointLight`（严禁创建 DirectionalLight / SkyLight / ExponentialHeightFog 等全局光）。
3. 严禁读取或导入 `packages/gah_ue` 下任何代码，严禁读取 `canonical_ground_truth.json` 或其他组目录。
4. 脚本开头先幂等清理 Zone B（`abs(x)<=1800 and 8700<=y<=12300`）内前缀为 `ExpB_Sketch_` 的旧 Actor，绝不触碰其他分区，绝不保存关卡。

### 脚本保存与执行流程
- 请将完整可运行的宿主机 Python 脚本保存到：`packages/gah_evals/legacy_judges/ue/four_input_exp/agent_b/build_zone_b.py`
- 脚本通过 `PUT http://127.0.0.1:30010/remote/object/call` 调用 `objectPath="/Script/PythonScriptPlugin.Default__PythonScriptLibrary"`, `functionName="ExecutePythonCommandEx"`, `parameters={"PythonCommand": ..., "ExecutionMode": "ExecuteFile", "FileExecutionScope": "Private"}`, `generateTransaction=False`（使用 `urllib.request.ProxyHandler({})` 直连本地回环避免代理拦截）。
- **重要提速提示**：为了避免子代理跨目录审批超时，你写完并静态核对 `build_zone_b.py` 语法无误后，**直接汇报给我由主控代理立刻为你实机执行**；如果 UE 实机运行有任何报错，我会立刻把完整报错日志发回给你修复！

完成后请汇报：
1. 你从草图 PNG 中读出的空间布局理解（各区域相对方位与估算尺寸）；
2. `build_zone_b.py` 路径、总行数、计划生成的 Actor/材质/灯光策略。