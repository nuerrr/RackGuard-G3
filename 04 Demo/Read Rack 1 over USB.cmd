@echo off
setlocal
title RackGuard - Rack 1 USB reader
powershell.exe -NoProfile -File "%~dp0rack1-usb-reader.ps1"
pause
