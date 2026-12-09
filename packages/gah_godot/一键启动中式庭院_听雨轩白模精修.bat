@echo off
chcp 65001 >nul
set "GODOT_BIN=godot.exe"
set "PROJ_DIR=%~dp0.harness\chinese_courtyard_demo"

if not exist "%GODOT_BIN%" (
    echo [错误] 未找到本机 Godot 4.6.1 可执行文件：%GODOT_BIN%
    pause
    exit /b 1
)
if not exist "%PROJ_DIR%\project.godot" (
    echo [错误] 未找到中式庭院工程：%PROJ_DIR%
    pause
    exit /b 1
)

echo 正在启动中式古典庭院「听雨轩 · 栖云小院」（WASD 漫步 / 左键视角 / 1-4 切换园林机位）...
"%GODOT_BIN%" --path "%PROJ_DIR%"
