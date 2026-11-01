@echo off
chcp 65001 >nul
title Immersion Nexus Gallery (Stable Classic)
color 0C

echo ===================================================
echo     IMMERSION NEXUS 2.0 (STABLE CLASSIC)
echo ===================================================
echo.

cd /d "%~dp0"

:: 1. Locate Python
set "PY=python"
python --version >nul 2>&1
if %errorlevel% neq 0 (
    if exist "C:\Users\Admin\AppData\Local\Programs\Python\Python313\python.exe" (
        set "PY=C:\Users\Admin\AppData\Local\Programs\Python\Python313\python.exe"
    ) else (
        echo [ОШИБКА] Python не найден!
        pause
        exit /b 1
    )
)

:: 2. Check if already running on port 5000
curl.exe -s -m 1 http://127.0.0.1:5000/api/config >nul 2>&1
if %errorlevel% equ 0 (
    echo [*] Сервер уже активен на http://127.0.0.1:5000
    echo [*] Открываем браузер...
    start http://127.0.0.1:5000
    exit /b 0
)

echo [*] Запуск локального сервера (V:\Amazing_Stray_3.4_final)...
echo [*] Браузер откроется автоматически через пару секунд.
echo.
echo ===================================================
echo   ДЛЯ ВЫХОДА ПРОСТО ЗАКРОЙ ЭТО ОКНО
echo ===================================================
echo.

start cmd /c "timeout /t 2 >nul & start http://127.0.0.1:5000"

"%PY%" app.py

pause
