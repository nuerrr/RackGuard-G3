@echo off
setlocal
title RackGuard 1.5.2 - USB simulator
call "%~dp0..\03 Software\RackGuard-Team\runtime.cmd"
if errorlevel 1 goto :end
"%pythonExe%" -B -u "%~dp0phone-usb.py" simulation
:end
pause
