@echo off
setlocal
title RackGuard 1.5.1 - Live hardware only
call "%~dp0..\03 Software\RackGuard-Team\runtime.cmd"
if errorlevel 1 goto :end
"%pythonExe%" -B -u "%~dp0phone-usb.py" live
:end
pause
