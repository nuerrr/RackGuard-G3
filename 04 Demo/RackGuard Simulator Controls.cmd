@echo off
setlocal
title RackGuard Simulator Controls
call "%~dp0..\03 Software\RackGuard-Team\runtime.cmd"
if errorlevel 1 exit /b 1
:menu
echo.
echo RackGuard simulator
"%pythonExe%" -B state_paths.py --show-scenario
echo.
echo 1. Normal operation
echo 2. Rack 2 main fan failure
echo 3. AC1 failure
echo 4. Room Sensor door open
echo 5. Rack 2 offline
echo 6. Rack 2 overheating
echo Q. Close this menu
choice /C 123456Q /N /M "Pick a scenario: "
if errorlevel 7 exit /b
if errorlevel 6 (set "value=hot-rack2") else if errorlevel 5 (set "value=offline-rack2") else if errorlevel 4 (set "value=main-door") else if errorlevel 3 (set "value=ac1-fault") else if errorlevel 2 (set "value=fan-rack2") else (set "value=normal")
"%pythonExe%" -B state_paths.py --set-scenario "%value%"
if errorlevel 1 (
    echo Could not save the scenario.
    pause
    exit /b 1
)
echo Selected %value%. RackGuard will refresh automatically.
goto menu
