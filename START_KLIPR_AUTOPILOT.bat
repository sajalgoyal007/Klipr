@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo.
echo  Klipr Autopilot starting...
echo.

where node >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Node.js not found. Install Node.js 18+ first.
  pause
  exit /b 1
)

if not exist "engine\.venv\Scripts\python.exe" (
  echo [ERROR] engine\.venv not found. Run: cd engine ^&^& python -m venv .venv ^&^& .venv\Scripts\pip install -r requirements.txt
  pause
  exit /b 1
)

if not exist "dashboard\node_modules" (
  echo [INFO] Installing dashboard dependencies...
  pushd dashboard
  call npm install
  popd
)

echo [1/3] Starting Engine API + Autopilot on http://127.0.0.1:8001 ...
start "Klipr Engine API" /D "%~dp0" cmd /k "set PYTHONIOENCODING=utf-8 && engine\.venv\Scripts\python.exe engine\api_server.py --host 127.0.0.1 --port 8001"

echo [2/3] Starting Dashboard on http://localhost:3000 ...
start "Klipr Dashboard" /D "%~dp0dashboard" cmd /k "npm run dev"

if /I "%~1"=="--with-n8n" (
  echo [3/3] Starting n8n on http://localhost:5678 ...
  where npx >nul 2>nul
  if errorlevel 1 (
    echo [WARN] npx not found; skipping n8n.
  ) else (
    start "Klipr n8n" /D "%~dp0" cmd /k "npx n8n"
  )
) else (
  echo [3/3] n8n skipped. Use START_KLIPR_AUTOPILOT.bat --with-n8n to start it.
)

timeout /t 5 /nobreak >nul
start "" "http://localhost:3000"

echo.
echo  Klipr is running.
echo  Dashboard:  http://localhost:3000
echo  Engine API: http://127.0.0.1:8001/health
echo  Stop:       STOP_KLIPR.bat
echo.
exit /b 0
