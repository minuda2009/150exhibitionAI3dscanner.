@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] Python environment .venv not found. Run setup.bat first!
    pause
    exit /b 1
)

if not exist "node_modules\electron" (
    echo [ERROR] Electron is not installed. Run setup.bat first!
    pause
    exit /b 1
)

echo Starting TriScan 3D Scanner Kiosk...
call npx --no-install electron .
