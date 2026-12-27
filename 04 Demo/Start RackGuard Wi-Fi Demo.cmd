@echo off
setlocal
title RackGuard Wi-Fi Demo
call "%~dp0..\03 Software\RackGuard-Team\runtime.cmd"
if errorlevel 1 goto :end
echo Connect the phone and laptop to the same trusted private network.
"%pythonExe%" -B -u "%~dp0phone-preview.py" --wifi
:end
pause
