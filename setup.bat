@echo off
setlocal
cd /d "%~dp0"

echo ========================================================
echo   TriScan 3D Scanner - First-Time Setup (Windows)
echo ========================================================

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python 3.11+ not found on PATH. Install Python 3.11 and tick "Add to PATH".
    pause
    exit /b 1
)

where npm >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Node.js / npm not found on PATH. Install Node.js LTS from nodejs.org.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/5] Creating Python virtual environment in .venv ...
    python -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create Python virtual environment.
        pause
        exit /b 1
    )
) else (
    echo [1/5] Python .venv already exists.
)

echo [2/5] Installing Python packages from requirements.txt ...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Python dependency installation failed. Check internet connection.
    pause
    exit /b 1
)

echo [3/5] Downloading and caching SAM 2 weights (sam2_t.pt) ...
".venv\Scripts\python.exe" -c "from ultralytics import SAM; SAM('sam2_t.pt')"
if errorlevel 1 (
    echo [WARN] Could not pre-download sam2_t.pt now; TriScan will download it automatically on first mask run.
)

echo [4/5] Installing Node packages (Electron + local Three.js) ...
call npm install
if errorlevel 1 (
    echo [ERROR] npm install failed. Check internet connection.
    pause
    exit /b 1
)

echo [5/5] Creating calib\ and scans\ folders ...
if not exist "calib" mkdir "calib"
if not exist "scans" mkdir "scans"

echo.
echo Setup complete! Double-click start.bat to launch TriScan.
pause
