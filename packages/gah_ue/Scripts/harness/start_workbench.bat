@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
set "PYTHONPATH=%~dp0..\..\..\gah_core\src;%~dp0..\..\src"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%~dp0run_python.ps1" "%~dp0bootstrap.py" %*
exit /b %ERRORLEVEL%
