@echo off
setlocal
call "%~dp0Scripts\harness\start_workbench.bat" %*
set "EXIT_CODE=%ERRORLEVEL%"
if "%~1"=="" if not "%EXIT_CODE%"=="0" pause
exit /b %EXIT_CODE%
