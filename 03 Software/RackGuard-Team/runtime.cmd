@echo off
cd /d "%~dp0" || exit /b 1
set "RG_WINDOWS_RUNTIME=%CD%"
for %%F in (runtime\python\python.exe native\grafana\bin\grafana.exe native\influx\influxd.exe native\mosquitto\mosquitto.exe deps\python\requests\__init__.py) do if not exist "%RG_WINDOWS_RUNTIME%\%%F" goto :missing
set "PYTHONPATH=%RG_WINDOWS_RUNTIME%\deps\ml;%RG_WINDOWS_RUNTIME%\deps\python;%RG_WINDOWS_RUNTIME%\deps\numerical"
set "pythonExe=%RG_WINDOWS_RUNTIME%\runtime\python\python.exe"
set "PYTHONDONTWRITEBYTECODE=1"
set "OPENBLAS_NUM_THREADS=1"
set "OMP_NUM_THREADS=1"
set "NO_PROXY=127.0.0.1,localhost"
exit /b 0
:missing
echo The bundled runtime is missing. Extract the whole project before running a launcher.
exit /b 1
