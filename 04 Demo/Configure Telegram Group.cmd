@echo off
setlocal
title RackGuard - private Telegram group setup
call "%~dp0..\03 Software\RackGuard-Team\runtime.cmd"
if errorlevel 1 goto :end
"%pythonExe%" -B -u configure_telegram.py
:end
pause
