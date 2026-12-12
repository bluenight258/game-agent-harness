@echo off
setlocal
chcp 65001 >nul
title UE5 Agent Harness - 前台实机编辑器与工作台一键启动器

set "ROOT_DIR=%~dp0"
set "UE_EXE=C:\UE58\Engine\Binaries\Win64\UnrealEditor.exe"
set "UE_PROJ=%ROOT_DIR%packages\gah_ue\ue5_project\HarnessSandbox\HarnessSandbox.uproject"
set "PY_EXE=python.exe"
set "LAUNCH_PY=%ROOT_DIR%packages\gah_ue\Scripts\harness\launch_workbench.py"
set "PYTHONPATH=%ROOT_DIR%packages\gah_core\src;%ROOT_DIR%packages\gah_ue\src"

echo ============================================================
echo   UE5 Agent Harness 前台桌面一键启动器
echo   1) 在你的交互桌面打开可见的 UE 5.8.4 编辑器窗口（启用 30010）
echo   2) 启动 8766 工作台后端并自动打开浏览器页面
echo ============================================================
echo.

if not exist "%UE_EXE%" (
    echo [提示] 默认路径未找到 UnrealEditor.exe：%UE_EXE%
    echo        将仅启动 8766 工作台（你可手动打开 UE5 工程后再切实机模式）。
) else (
    echo [1/2] 正在前台桌面启动 UE 5.8.4 编辑器（将弹出 UE 启动画面，请勿重复双击）...
    start "UE5 HarnessSandbox" "%UE_EXE%" "%UE_PROJ%" -RCWebControlEnable -RCWebInterfaceEnable
)

echo [2/2] 正在启动 8766 实机工作台，服务就绪后自动打开浏览器 http://127.0.0.1:8766/ ...
"%PY_EXE%" "%LAUNCH_PY%" --backend ue5_live --headless-server --open-browser --port 8766
pause
