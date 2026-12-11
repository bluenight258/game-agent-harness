@echo off
setlocal
chcp 65001 >nul
set "PYTHONPATH=%~dp0..\..\..\gah_core\src;%~dp0..\..\src"
"python.exe" "%~dp0launch_workbench.py" %*
exit /b %ERRORLEVEL%
