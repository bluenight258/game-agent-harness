# 快速开始指南（Quickstart）

本指南介绍如何在 **纯仿真模式（Sim）**、**Godot 4.x 无头模式（Headless CLI）**、**Godot 4.x 活体编辑器模式（Live EditorPlugin）** 以及 **离线桌面工作台（Workbench & Studio）** 下运行 `godot_agent_harness`。

---

## 一、环境准备

- **Python**：需要 **Python 3.11+**（推荐在 Windows 上显式使用 Python 可执行文件路径，避免触发 `WindowsApps` 别名问题）。
- **核心依赖**：`Flask`、`requests`、`aiohttp`、`jsonschema`、`PyYAML`、`pillow`、`numpy`（无需 `fastapi`、`uvicorn` 或 `websockets`）。
- **可选依赖**：`PySide6`（原生桌面窗口壳）、`ImageIO` / `opencv-python-headless`（增强图像与视频辅助）、`pytest`（测试套件）。
- **可选引擎**：**Godot 4.2+**（推荐 4.3+ 或 4.6.1，支持 `TileMapLayer` 与 `CSGCombiner3D`；无需 Mono/.NET，也无需编译任何 C++ GDExtension）。

```powershell
# 从仓库根目录进入本包
Set-Location .\packages\gah_godot

# 若 python 指向商店别名，请将 GAH_PYTHON 设为有效的 Python 3.11+ 路径。
# $env:GAH_PYTHON = Join-Path $env:LOCALAPPDATA "Python\bin\python.exe"
$PY = if ($env:GAH_PYTHON) { $env:GAH_PYTHON } else { "python" }
& $PY -m pip install -e ../gah_core -e ".[all]"
```

---

## 二、模式 1：纯 Sim 离线仿真模式（无需 Godot）

即使本机未安装 Godot 4.x，或处于无网络/受限沙盒环境中，也可以 100% 运行全套五层护栏、2D/3D 创作工坊、软件 3D 预览、视觉 QA 渲染与双向同步。

```powershell
$PY = if ($env:GAH_PYTHON) { $env:GAH_PYTHON } else { "python" }

# 1. 运行文档与工程结构验证
& $PY -m pytest tests/unit/test_docs_and_project.py -q

# 2. 运行全量单元、工作台与端到端对抗测试
& $PY -m pytest tests/unit tests/workbench tests/e2e -q

# 3. 运行确定性消融实验（--seed 42）
& $PY evals/run_reproducible_evals.py --seed 42

# 4. 运行纯 Sim 10 项端到端基准
& $PY evals/run_dual_track_benchmark.py --mode sim
```

---

## 三、模式 2：启动纯离线桌面工作台（Prompt & Sketch Studio）

桌面工作台通过 Flask（`127.0.0.1:8776`）提供 Web UI 与 Streamable HTTP MCP，并默认使用 PySide6 `QWebEngineView` 打开原生桌面壳（支持零外网、零 CDN 离线运行）：

```powershell
$PY = if ($env:GAH_PYTHON) { $env:GAH_PYTHON } else { "python" }

# 方式 A：启动 PySide6 原生桌面工作台
& $PY Scripts/launch_workbench.py

# 方式 B：仅启动无头 HTTP/MCP 服务端（使用浏览器访问 http://127.0.0.1:8776）
& $PY Scripts/launch_workbench.py --headless-server
```

### 外部 MCP 客户端接入（Antigravity / Claude Code / Cursor / agy）

工作台启动后默认暴露 Streamable HTTP MCP 端点 `http://127.0.0.1:8776/mcp`；若客户端使用 `stdio` MCP 传输，可直接将内置桥接脚本配置到 MCP 配置文件（支持未启动工作台时进程内离线降级，启动工作台或活体 Godot 编辑器后自动转发）：

下例假设客户端工作目录为 `packages/gah_godot`。其他目录请使用工作台生成的 MCP 配置，或将 `command` 和脚本路径改为本地完整路径。工作台默认沿用当前 Python 解释器，`GAH_PYTHON` 可覆盖配置中的命令。

```json
{
  "mcpServers": {
    "godot-agent-harness": {
      "command": "python",
      "args": [
        "Scripts/mcp_stdio_bridge.py",
        "--backend",
        "auto"
      ]
    }
  }
}
```

配置并刷新客户端 MCP 列表后，模型将仅看到 4 个渐进式 Tool Search 元工具（`list_toolsets`、`describe_toolsets`、`describe_tools`、`call_tool`），按需调用全部 58 个 Godot 4.x 工具。

---

<a id="godot-discovery"></a>

## 四、模式 3：Headless CLI 模式（连接 Godot 4.x 无头校验）

指定 Godot 时，命令行 `--godot-bin` 优先，其次是 `GAH_GODOT_EXE` 和 `GODOT_EXE`。请传入完整可执行文件路径。未指定时，自动探测会依次尝试旧版 `GODOT_BIN`、PATH 以及 Windows 安装目录（Program Files、当前用户的 Programs、仓库所在盘根目录的 Godot 4 便携版）。双轨评测在自动模式下可降级到 Sim。

五个 Windows 演示启动器沿用相同的环境变量，无需 Python。演示工程独立存放，未随 Git 分发。可设置 `GAH_GODOT_DEMOS` 指向包含 `ab_shooter`、`chinese_courtyard_demo` 和 `modality_ablation` 的目录。默认先检查本包的 `.harness`，再检查仓库旁的 `godot_agent_harness/.harness`。传入 `--check` 只核对路径，`--editor` 打开编辑器。

```powershell
# 可选，示例使用已添加到 PATH 的 Godot
# $env:GAH_GODOT_EXE = (Get-Command godot4.exe).Source
$PY = if ($env:GAH_PYTHON) { $env:GAH_PYTHON } else { "python" }

# 自动探测双轨基准：可用时同步运行真实 Godot 校验并零残留清理，受限/不可用时自动降级 Sim
& $PY evals/run_dual_track_benchmark.py --mode auto
```

---

## 五、模式 4：连接 Godot 4.x 活体编辑器（Live EditorPlugin）

示例工程 `godot_project/HarnessSandbox/` 已在 `project.godot` 中预置启用插件：

```ini
[editor_plugins]

enabled=PackedStringArray("res://addons/godot_agent_harness/plugin.cfg")
```

### 连接步骤

1. **打开示例工程**：使用 Godot 4.x 编辑器打开 `godot_project/HarnessSandbox/project.godot`（主场景默认 `res://scenes/demo_3d.tscn`，也可在 `scenes/demo_2d.tscn` 中体验 2D 场景）。
2. **确认插件启用**：首次打开后，插件自动在本地环回地址启动双独立 `TCPServer`：
   - HTTP 控制端口：`127.0.0.1:19090`（可通过环境变量 `GODOT_HARNESS_PORT` 覆盖）
   - WebSocket 事件端口：`127.0.0.1:19091`（可通过环境变量 `GODOT_HARNESS_WS_PORT` 覆盖）
3. **健康探活验证**：
   ```powershell
   Invoke-RestMethod -Uri "http://127.0.0.1:19090/health"
   ```
   预期返回 `{"ok": true, "engine": "godot", "editor_mode": true, "ws_port": 19091, ...}`。
4. **在工作台中切换至 Live 轨道**：在工作台顶栏选择引擎轨道为 `Live (127.0.0.1:19090)`，即可直接将 2D/3D 创作工坊白盒编译到活体 Godot 视口、触发真实 `SubViewport` 截图与 360° 环拍 GIF，并在 Godot 编辑器内手改节点后一键 **`从 Godot 同步`**。

---

## 六、模式 5：运行真实 LLM 端到端对比评测（2D / 3D 开放关卡）

除确定性 18 项消融与 10 项双轨基准外，仓库内置 6 道多步 2D / 3D 开放关卡构建与修缮任务（`LLM-01` 到 `LLM-06`），支持对比 `baseline`（55 扁平工具 / 无视觉 QA / 无回读护栏）与 `full_harness`（4 元工具 Tool Search + 五层回读护栏 + 视觉 QA 闭环），并可选调用本机 Godot 4.x `--headless` 做真机节点实例化校验：

```powershell
$PY = if ($env:GAH_PYTHON) { $env:GAH_PYTHON } else { "python" }

# 1. 直连本地 Ollama 或 OpenAI 兼容多模态模型
& $PY evals/run_llm_e2e_eval.py --provider openai_compat --base-url http://127.0.0.1:11434/v1 --model qwen2.5vl:7b --verify-godot-headless

# 2. 直连 Google Gemini 多模态接口
& $PY evals/run_llm_e2e_eval.py --provider gemini --model gemini-2.5-flash --api-key $env:GEMINI_API_KEY --verify-godot-headless
```

实测结果保存在 `evals/results/llm_e2e_report.md` 与 `evals/results/llm_e2e_report.json`。
