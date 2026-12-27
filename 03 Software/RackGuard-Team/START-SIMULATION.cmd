@echo off
title RackGuard Team - Simulation
setlocal
call "%~dp0runtime.cmd"
if errorlevel 1 goto :end
"%pythonExe%" -B -u team_start.py --mode simulation %*
:end
pause
