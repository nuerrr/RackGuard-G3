@echo off
setlocal
title RackGuard - AI learning (live racks)
call "%~dp0..\03 Software\RackGuard-Team\runtime.cmd"
if errorlevel 1 goto :end
echo What the AI has learned from the live racks:
echo.
"%pythonExe%" -B "rackguard\backend\predict\retrain.py" --windows-live status
if errorlevel 1 goto :end
echo.
echo   1 = learn Rack 1 again
echo   2 = learn Rack 2 again
echo   3 = go back to the previous learning of Rack 1
echo   4 = go back to the previous learning of Rack 2
echo   Q = close without any change
choice /C 1234Q /N /M "Your choice: "
if errorlevel 5 exit /b 0
if errorlevel 4 (set "job=undo rack_02") else if errorlevel 3 (set "job=undo rack_01") else if errorlevel 2 (set "job=learn rack_02") else (set "job=learn rack_01")
"%pythonExe%" -B "rackguard\backend\predict\retrain.py" --windows-live %job%
:end
set "result=%ERRORLEVEL%"
pause
exit /b %result%
