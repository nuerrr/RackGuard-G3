@echo off
setlocal
title RackGuard - Make Team ZIP
call "%~dp003 Software\RackGuard-Team\runtime.cmd"
if errorlevel 1 goto :end
"%pythonExe%" -B -u share_project.py
:end
set "result=%ERRORLEVEL%"
pause
exit /b %result%
