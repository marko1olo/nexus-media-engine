@echo off
title Immersion Nexus Gallery (Stable Classic)
color 0C

echo ===================================================
echo     IMMERSION NEXUS CLASSIC (TURBO)
echo ===================================================
echo.

cd /d "%~dp0"

rem 1. Locate Python
set "PY=python"
python --version >nul 2>&1
if errorlevel 1 (
    if exist "C:\Users\Admin\AppData\Local\Programs\Python\Python313\python.exe" (
        set "PY=C:\Users\Admin\AppData\Local\Programs\Python\Python313\python.exe"
    ) else (
        echo [ERROR] Python not found!
        pause
        exit /b 1
    )
)

rem 2. Already running on port 5000?
curl.exe -s -m 1 http://127.0.0.1:5000/api/status >nul 2>&1
if not errorlevel 1 (
    echo [*] Server already active at http://127.0.0.1:5000
    start "" http://127.0.0.1:5000
    exit /b 0
)

echo [*] Starting local server...
echo [*] Browser will open as soon as server responds.
echo.
echo ===================================================
echo   CLOSE THIS WINDOW TO EXIT
echo ===================================================
echo.

start "" /b powershell -NoProfile -Command "$u='http://127.0.0.1:5000/api/status'; for($i=0;$i -lt 40;$i++){try{$r=Invoke-WebRequest -UseBasicParsing -TimeoutSec 1 $u -ErrorAction Stop; if($r.StatusCode -eq 200){Start-Process 'http://127.0.0.1:5000'; break}}catch{}; Start-Sleep -Milliseconds 200}"

"%PY%" app.py

pause
