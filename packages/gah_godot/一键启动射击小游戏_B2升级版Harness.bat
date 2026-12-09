@echo off
setlocal
set "GODOT_EXE=godot.exe"
set "PROJ=%~dp0.harness\ab_shooter\with_harness_v2"
if not exist "%GODOT_EXE%" (
  echo [ERROR] Godot 4.6.1 executable not found at %GODOT_EXE%
  pause
  exit /b 1
)
if not exist "%PROJ%\project.godot" (
  echo [ERROR] Project not found at %PROJ%
  pause
  exit /b 1
)
if /I "%~1"=="--editor" (
  start "" "%GODOT_EXE%" --editor --path "%PROJ%"
  exit /b 0
)
start "" "%GODOT_EXE%" --path "%PROJ%" --windowed --resolution 1280x720
exit /b 0
