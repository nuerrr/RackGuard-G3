@echo off
setlocal
title RackGuard - demo heat (live racks)
call "%~dp0..\03 Software\RackGuard-Team\runtime.cmd"
if errorlevel 1 goto :end
set "STACK="
for /f "delims=" %%D in ('runtime\python\python.exe -B state_paths.py --live-dir') do set "STACK=%%D" 
if not defined STACK (echo Could not locate the live profile. & goto :end)
if not exist "%STACK%\.env" (echo Run START-LIVE.cmd once first, then run this again.& goto :end)
echo This heats the racks like working servers, so the live demo has something to show.
echo SOMEONE MUST STAY BESIDE THE HEATERS the whole time.
choice /C YN /N /M "Is someone beside the heaters, with guard, fuse and cutoff verified? Y or N: "
if not "%ERRORLEVEL%"=="1" goto :end
"%pythonExe%" -B "rackguard\tests\demo_heat.py" --live-stack "%STACK%" --confirm-supervision
:end
pause
