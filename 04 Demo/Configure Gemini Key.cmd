@echo off
setlocal
title RackGuard - Gemini settings
call "%~dp0..\03 Software\RackGuard-Team\runtime.cmd"
if errorlevel 1 goto :end
"%pythonExe%" -B -u "configure_gemini.py"
:end
if errorlevel 1 pause
