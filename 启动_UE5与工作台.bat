@echo off
setlocal EnableExtensions DisableDelayedExpansion
call "%~dp0packages\gah_ue\Scripts\harness\start_workbench.bat" --with-editor %*
set "result=%ERRORLEVEL%"
if "%~1"=="" if not "%result%"=="0" pause
exit /b %result%
