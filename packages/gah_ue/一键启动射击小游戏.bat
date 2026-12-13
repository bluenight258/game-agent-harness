@echo off
setlocal EnableExtensions DisableDelayedExpansion
call "%~dp0Scripts\harness\start_workbench.bat" --neon-demo %*
set "result=%ERRORLEVEL%"
if "%~1"=="" if not "%result%"=="0" pause
exit /b %result%
