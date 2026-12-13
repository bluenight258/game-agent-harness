@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
rem The five launchers pass a project subdirectory, a window mode and an optional flag.
set "engine=%GAH_GODOT_EXE%"
if not defined engine set "engine=%GODOT_EXE%"
if not defined engine if exist "%GODOT_BIN%" set "engine=%GODOT_BIN%"
for %%G in (godot4.exe godot4_console.exe godot.exe godot-mono.exe Godot_v4.6.1-stable_mono_win64_console.exe Godot_v4.6.1-stable_mono_win64.exe) do if not defined engine set "engine=%%~$PATH:G"
for /d %%D in ("%ProgramFiles%\Godot" "%LOCALAPPDATA%\Programs\Godot" "%~d0\Godot_v4.*-stable*") do (
    for %%G in ("%%~D\Godot_v4.*_console.exe" "%%~D\Godot_v4.*.exe" "%%~D\Godot.exe") do if not defined engine if exist "%%~G" set "engine=%%~fG"
)
if not exist "%engine%" (
    echo [ERROR] Set GAH_GODOT_EXE to the path of your Godot 4 executable.
    if /i not "%~3"=="--check" pause
    exit /b 1
)

set "demoRoot=%GAH_GODOT_DEMOS%"
if not defined demoRoot if exist "%~dp0..\.harness\%~1\project.godot" set "demoRoot=%~dp0..\.harness"
rem Also support an existing standalone checkout beside the monorepo.
if not defined demoRoot set "demoRoot=%~dp0..\..\..\..\godot_agent_harness\.harness"
for %%D in ("%demoRoot%\%~1") do set "project=%%~fD"
if not exist "%project%\project.godot" (
    echo [ERROR] Cannot find "%~1\project.godot". Set GAH_GODOT_DEMOS to the demo directory.
    if /i not "%~3"=="--check" pause
    exit /b 1
)
if /i "%~3"=="--check" (
    echo Godot: "%engine%"
    echo Project: "%project%"
    exit /b 0
)
if /i "%~3"=="--editor" (
    start "" "%engine%" --editor --path "%project%"
    exit /b
)
if /i "%~2"=="windowed" (
    start "" "%engine%" --path "%project%" --windowed --resolution 1280x720
    exit /b
)
"%engine%" --path "%project%"
