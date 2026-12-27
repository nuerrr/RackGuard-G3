@echo off
setlocal
title RackGuard - cooling cost test (live racks)
call "%~dp0..\03 Software\RackGuard-Team\runtime.cmd"
if errorlevel 1 goto :end
set "STACK="
for /f "delims=" %%D in ('runtime\python\python.exe -B state_paths.py --live-dir') do set "STACK=%%D" 
if not defined STACK (echo Could not locate the live profile. & goto :end)
if not exist "%STACK%\.env" (echo Run START-LIVE.cmd once first, then run this again.& goto :end)
echo This measures how much cooling power the smart mode saves against full speed.
echo It takes about 30 to 60 minutes. Before you start:
echo   - START-LIVE is running and all four nodes are Online.
echo   - Both racks are armed: type  arm  in each rack's Serial Monitor.
echo   - The racks are cool, there is no ice, and SOMEONE STAYS BESIDE THE HEATERS.
choice /C YN /N /M "Everything ready? Y or N: "
if not "%ERRORLEVEL%"=="1" goto :end
set "ROOM="
set /p "ROOM=Room temperature in C, for example 22: "
set "PRICE=2.79"
set /p "PRICE=Electricity price in EGP per kWh [2.79]: "
for /f %%T in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd-HHmm"') do set "STAMP=%%T"
"%pythonExe%" -B "rackguard\tests\three_way_test.py" --host 127.0.0.1 --live-stack "%STACK%" --ambient-c "%ROOM%" --price-egp "%PRICE%" --settle-min 3 --measure-min 10 --skip-fixed-low --output "%USERPROFILE%\Desktop\cost-test-%STAMP%.csv" --confirm-supervision --confirm-no-ice
if errorlevel 1 goto :end
echo.
echo Take a photo of these lines for the report. The full data is on the Desktop.
echo Close START-LIVE and start it again, so the app shows the savings.
:end
pause
