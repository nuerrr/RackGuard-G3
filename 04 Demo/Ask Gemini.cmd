@echo off
setlocal
title RackGuard - Ask Gemini
call "%~dp0..\03 Software\RackGuard-Team\runtime.cmd"
if errorlevel 1 goto :end
"%pythonExe%" -B -u "ask_gemini.py"
:end
if errorlevel 1 pause
