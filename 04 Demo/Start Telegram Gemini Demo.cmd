@echo off
setlocal
title RackGuard - Telegram and Gemini demo
call "%~dp0..\03 Software\RackGuard-Team\runtime.cmd"
if errorlevel 1 goto :end
"%pythonExe%" -B -u telegram_gemini_demo.py
:end
pause
