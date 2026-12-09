@echo off
setlocal
set "UE_EXE=C:\UE58\Engine\Binaries\Win64\UnrealEditor.exe"
set "PROJ=%~dp0ue5_project\NeonRangeDemo\NeonRangeDemo.uproject"
if not exist "%UE_EXE%" (
  echo [ERROR] UnrealEditor.exe not found at %UE_EXE%
  pause
  exit /b 1
)
if not exist "%PROJ%" (
  echo [ERROR] NeonRangeDemo.uproject not found at %PROJ%
  pause
  exit /b 1
)
if /I "%~1"=="--editor" (
  start "" "%UE_EXE%" "%PROJ%" -NoSplash
  exit /b 0
)
start "" "%UE_EXE%" "%PROJ%" /Game/NeonRange/Maps/Lvl_NeonRange -game -ResX=1280 -ResY=720 -windowed -NoSplash
exit /b 0
