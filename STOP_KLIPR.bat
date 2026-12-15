@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo Stopping Klipr windows...
for %%T in ("Klipr Engine API" "Klipr Dashboard" "Klipr n8n") do (
  taskkill /FI "WINDOWTITLE eq %%~T*" /T /F >nul 2>nul
)

echo Done. (If ports are still in use, close the Klipr terminal windows.)
exit /b 0
