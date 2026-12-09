# 工程排障与迭代演进实录（Troubleshooting & Evolution Log）

本文档严格依据本机 M1–M5 真实构建记录、审查报告与源码修复历史，梳理构建 UE5 Agent Harness 过程中遭遇的环境陷阱、跨模块边界漏洞及其系统性收敛过程。

---

## 1. 宿主机与引擎基础设施关键陷阱（M1–M4 实证）

### 1.1 `WindowsApps` 裸 `python` / `py` `os error 1920` 陷阱
- **问题现象**：在宿主机 PowerShell 或子进程中直接调用裸 `python` 或 `py` 时，Windows 默认 PATH 会命中 `Microsoft\WindowsApps\python.exe` 空壳别名，直接报错 `The file cannot be accessed by the system (os error 1920)`。
- **根因定位**：宿主机真实 Python `3.14.0` 位于 `.\.venv\Scripts\python.exe`（且全局未安装 `setuptools`，`ue_harness` 未注册进 `site-packages`），而 UE 5.8.4 内置 Python `3.11.8` 位于 `C:\UE58\Engine\Binaries\ThirdParty\Python3\Win64\python.exe`。
- **工程固化**：在 `ue_harness.config.HOST_PYTHON_EXE`、`ue_harness.config.UE_PYTHON_EXE`、`evals/run_reproducible_evals.py`（自注入 `REPO_ROOT / "src"` 到 `sys.path`）及所有文档代码块中严禁出现裸 `python ` 调用；`PaperConsistencyChecker` 将代码围栏中的裸 `python ` 列为硬性阻断缺陷。

### 1.2 中文/空格路径与 `C:\UE58` Junction 隔离及启动地图优化
- **问题现象**：本机 UE 5.8.4 实际安装于含空格与中文字符的目录，直接用于 UBT 与命令行拼接极易因引号转义失效而异常；同时工作区所在父目录 `packages\gah_ue` 亦包含中文字符。此外，模板默认 `OpenWorld` 地图携带约 `30.8 MB` ExternalActors，显著拖慢无头冷启动。
- **解决演进**：
  1. 通过既有 NTFS Junction **`C:\UE58`**（`ue_harness.config.UE_ROOT`）消除引擎安装路径中的空格与非 ASCII 字符；
  2. 修改 `ue5_project/HarnessSandbox/Config/DefaultEngine.ini`，将编辑器与游戏默认地图切换为轻量化的 `/Engine/Maps/Templates/Template_Default`（`48.8 KB`）；
  3. 在中文工作区路径下实测启动 `C:\UE58\Engine\Binaries\Win64\UnrealEditor-Cmd.exe` 执行 `ue5_project/HarnessSandbox/Scripts/smoke_ping.py`：在 20.23 秒内正常退出（返回码 `0`，日志共 `2,016` 行），实测 `EditorActorSubsystem=true`、`LevelEditorSubsystem=true`、UE 版本 `5.8.4-58902052+++UE5+Release-5.8` 与 Python `3.11.8` 完整就绪。

### 1.3 工作区迁移事件（60s 权限超时与零差异迁移）
- **问题现象**：在 M1 第一轮迭代中，工程初始根目录位于活动工作区之外的临时路径，导致向 `.gitignore` 及单元测试文件写入时反复触发人工权限确认弹窗并出现 2 次 60s 超时阻塞（`21/22` 文件阶段卡住）。
- **解决演进**：经决策将全部资产迁回活动工作区 `packages\gah_ue`。迁移过程逐字节核对全部 `62` 个非缓存文件（1 份 `pyproject.toml`、18 份 `src/ue_harness/`、2 份 `tests/unit/`、41 份 `tests/e2e/`），SHA-256 校验失配数为 `0`，残留旧路径引用为 `0`，随后在 M1 第二轮迅速完成收尾与 100% 回归。

### 1.4 宿主机 `HTTP_PROXY` 劫持 `127.0.0.1` 与无控制台 `stdin` 句柄异常
- **问题现象**：宿主机环境变量默认配置了本地代理 `HTTP_PROXY` 而 `NO_PROXY` 为空，导致 `requests` 访问 `127.0.0.1:8000` / `30010` / `8765` 时被错误转发到外部代理端口；同时在无控制台句柄的子进程环境下执行 `git init` 可能触发 Windows `WinError 6`/`WinError 50`。
- **解决演进**：在 `ue_harness.adapters.ue5_live_bridge.UE5LiveBridgeAdapter` 与 `ue_harness.ops.watchdog.ProcessWatchdog` 中为 `requests.Session` 显式设置 `trust_env = False` 彻底免疫系统代理；在 `evals/run_reproducible_evals.py` 与各验证脚本中启动即清除 `HTTP_PROXY`/`HTTPS_PROXY` 并设 `NO_PROXY=127.0.0.1`，全部 `subprocess.run` 统一传递 `stdin=subprocess.DEVNULL`。

---

## 2. M1–M4 多轮审阅与对抗性漏洞修复演进

在每轮实现完成后，独立的 Reviewer 与 Challenger 均针对边界与对抗输入进行了严苛探测，以下是经真实源码修补闭环的核心问题汇总：

| 里程碑 | 暴露的关键边界缺陷 / 漏洞 | 定位与修复措施 |
| --- | --- | --- |
| **M1** | 1) `SchemaValidator` 未拦截仅含空白或不可见格式符（`Cf`/`Cc`）的 `call_id`/`tool_name`；2) `RiskGate` 源码锁可被 UNC 路径（`//...`）、`NUL` 字节或 `pie_save_behavior="skip"` 绕过；3) L1 校验失败被误计入连续失败熔断计数器；4) `10**400` 超大整数引发 `OverflowError`；5) `ProgressLog` 使用 `splitlines()` 误切 `\u2028`/`\u2029`/`\x85`。 | 在 `SchemaValidator` 补充 `Cf`/`Cc` 过滤与有限浮点 `OverflowError` 捕获；在 `RiskGate` 封堵 UNC/设备路径与 `NUL` 字节；将 L1 预检异常从熔断计数中剥离；`ProgressLog` 改用 `\n` 严格按行解析。最终通过 `50` 条 M1 单测及 `125` 项对抗与 16 线程并发探针。 |
| **M2** | 1) `UE5HeadlessAdapter` 存在未分支捕获的载荷回退；2) PIE `remove_object` 世界隔离边界存在跨世界误删风险；3) `ToolSearchHost` 在 `batch_count=None`、非字典 `arguments` 或非字符串 `toolset` 下崩溃，且缺少 JSON-RPC `-32602` 错误码映射；4) `SimUEAdapter` 连续嵌套 `commit=True` 导致 Undo 栈指针跳变。 | 补全 `UE5HeadlessAdapter` 与 `ToolSearchHost` 全类型入参防护与 `-32602` 规范化映射；修复 `SimUEAdapter` `remove_object` 世界隔离与 LIFO Undo 栈快照深度；完成 19 份 UE Python `3.11.8` 脚本 AST 零报错与零 `EditorLevelLibrary` 审计。 |
| **M3** | 1) `BuildRouter` 调用 `git status` 未传 `-uall`，漏检嵌套目录新增未跟踪头文件；2) `git mv` 重命名（`R ` 状态）误走 `LIVE_CODING`；3) UHT `file(line): Error:` 诊断格式漏解析；4) L3 `index.json` 出现 `null` 计数字段或 UTF-8 BOM 时报错；5) L4 `-NullRHI=1` 变体绕过检查；6) PowerShell 5.1 `Write-Warning` 污染 stdout JSON。 | 为 `git status` 增加 `-uall` 并显式解析 `R `/`C ` 重命名行；扩展 `compiler_parser.py` 多格式正则；L3 使用 `utf-8-sig` 并严格校验整型计数器；L4 规范化参数前缀识别 `-NullRHI` 变体；重定位 `build_with_lease.ps1` 警告至独立流并妥善传递 `$LASTEXITCODE`。 |
| **M4** | 1) `AAIFValidator` 对引用式链接、图片链接与 `SKILL.md` 首行空 frontmatter 边界校验不严；2) UBT 默认路径与 `powershell` 命令片段存在拼写偏差；3) `run_cpp_gates.py` 对跨行逗号初始化列表中的指针/大括号成员默认值误报漏报。 | 在 `AAIFValidator` 中完善引用式链接解析、严格 frontmatter 正则锚定与 `evals.json` 元素字段校验；校正 `UE5` UBT `DotNET\UnrealBuildTool` 路径；升级 `run_cpp_gates.py` 为三态初始化检测器。 |
| **M5** | 1) 初次运行消融时 `GT-04` 误假定 `Minimal` 模式会清空 `nodes` 列表（实则保留 `{id, type}` 精简列表并省略 `pins`/`links`/`variables`），导致 `Full` 模式仅得 `17/18` (`94.4%`)；2) 在受限 AppContainer 沙盒内直接拉起 `UnrealEditor-Cmd.exe` 出现无日志空退出。 | 依据 `ue_harness.mcp_host.blueprint_serializer.serialize_blueprint` 真实契约修正 `GT-04` 断言，重跑全量 18 项达 `100.0%`；同时在 `evals/results/ue5_smoke/ue5_headless_smoke.json` 如实区分记录沙盒 CLI 检查与已落盘的真实 UE 5.8.4 烟雾产物，绝不混淆或造假。 |

---

## 3. 演进总结

从 M1 到 M5 的排障演进验证了一个关键规律：**Agent Harness 的工程鲁棒性并不来自理想路径的功能堆砌，而来自对宿主环境约束（路径编码、代理劫持、沙盒权限、进程句柄）与 LLM 非常规输入（格式符、空类型、并发写、静默空操作）的逐层显式建模与回归锁定**。
