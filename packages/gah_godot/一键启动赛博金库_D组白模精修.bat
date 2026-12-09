@echo off
chcp 65001 >nul
set "GODOT_BIN=godot.exe"
set "PROJ_DIR=%~dp0.harness\modality_ablation\cond_d_engine_sync"

if not exist "%GODOT_BIN%" (
    echo [错误] 未找到本机 Godot 4.6.1 可执行文件：%GODOT_BIN%
    pause
    exit /b 1
)
if not exist "%PROJ_DIR%\project.godot" (
    echo [错误] 未找到 D 组引擎白模同步精修工程：%PROJ_DIR%
    pause
    exit /b 1
)

echo 正在启动 CYBER VAULT // SECTOR 04 (D 组：引擎锁定白模同步精修成品)...
"%GODOT_BIN%" --path "%PROJ_DIR%"
