请你在实时运行中的 UE 5.8.4 编辑器里，围绕分区原点 `origin = (0, 6000, 0)`（Zone A，Actor 命名统一带前缀 `ExpA_Text_`），从零编写 Python 脚本建造一栋【双层战术哨所】。

### 关卡功能需求（纯文字口述）
1. **建筑体量与方向**：整体约 10m × 8m（东西宽约 10m 沿 X 轴，南北深约 8m 沿 Y 轴；北为 `-Y`、南为 `+Y`、东为 `+X`、西为 `-X`），两层结构，1F 层高约 3.6m，2F 为开放式屋顶战术露台，四周设约 1.2m 高的低矮女儿墙/护栏。
2. **门窗与垂直交通**：
   - 1F 北墙中段开一扇宽敞主入口门洞（必须真实打通可走人）；
   - 1F 东墙与西墙中段各开一扇离地约 1m 的战术射击窗（窗洞必须真实透空）；
   - 1F 南墙为完整实墙；
   - 1F 东南角设一段向南爬升至 2F 的直跑实体楼梯，2F 楼板在东南楼梯上方必须留出真实镂空的楼梯井洞口，井口边缘加护栏防坠落。
3. **掩体与语义功能道具**（均需贴地放置、四周留绕行净空）：
   - 1F 西侧区域：一座 U 型凹形混凝土掩体（凹口朝南护住守军，齐胸高度约 1.2m）；
   - 1F 偏中东区域：一道弧形战术沙袋掩体（弧面朝北门入口挡直火力，约 1.05m 高）；
   - 1F 偏南中区域：一张全息战术台（带桌面或屏幕发光细部）；
   - 1F 东北角：一台补给终端机（带状态屏细部）；
   - 2F 露台西北角：一座屋顶通信塔（底座 + 桅杆天线与警示灯）；
   - 1F 北门内侧：放置一个 `PlayerStart` 出生点，面朝南。
4. **视觉与照明要求**：
   - 不要停留在素灰白模！请为地板、墙体、掩体、沙袋、霓虹/屏幕分别赋予不同质感或色彩的材质（注意：严禁保存 `.uasset` 或 `.umap` 到磁盘），并布置 1F/2F 分层冷暖局部 `PointLight`（严禁创建 DirectionalLight / SkyLight / ExponentialHeightFog 等全局光）。

### UE 5.8.4 实机连接信息
- 本机 Python：`python`
- 实时 UE Web Remote Control：`PUT http://127.0.0.1:30010/remote/object/call`
  - `objectPath`: `"/Script/PythonScriptPlugin.Default__PythonScriptLibrary"`
  - `functionName`: `"ExecutePythonCommandEx"`
  - `parameters`: `{"PythonCommand": "<ue_script>", "ExecutionMode": "ExecuteFile", "FileExecutionScope": "Private"}`
  - `generateTransaction`: `False`
- 你的脚本请存放在：`packages/gah_evals/legacy_judges/ue/four_input_exp/agent_a/build_zone_a.py`
- 请直接在沙盒里运行该脚本完成实时 UE 5.8.4 建造（脚本开头先幂等清理 Zone A `abs(x)<=1800 and 4200<=y<=7800` 内你自己的旧 Actor，不要碰其他分区，不要保存关卡）。

完成后请返回：
1. 脚本路径与代码总行数；
2. 实际创建的 Actor 数量、材质/灯光策略；
3. 实机执行轮次、是否遇到 UE 报错及修复过程、总耗时。