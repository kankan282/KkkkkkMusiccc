@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title SANA X MUSIC

echo ============================================
echo   SANA X MUSIC - Windows launcher
echo ============================================

set "PY="
py -3.11 -c "import sys" >nul 2>nul
if not errorlevel 1 set "PY=py -3.11"
if not defined PY (
    python -c "import sys; sys.exit(0 if sys.version_info[:2] == (3, 11) else 1)" >nul 2>nul
    if not errorlevel 1 set "PY=python"
)
if not defined PY goto :no_python

if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -c "import sys; sys.exit(0 if sys.version_info[:2] == (3, 11) else 1)" >nul 2>nul
    if errorlevel 1 (
        echo Existing .venv is not Python 3.11. Rebuilding...
        rmdir /s /q .venv
    )
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Creating Python 3.11 virtual environment...
    %PY% -m venv .venv
    if errorlevel 1 goto :fail
) else (
    echo [1/3] Virtual environment found.
)

echo [2/3] Installing dependencies...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --upgrade pip >nul
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto :fail

echo [3/3] Checking FFmpeg...
where ffmpeg >nul 2>nul
if not errorlevel 1 goto :run
set "PATH=%LOCALAPPDATA%\Microsoft\WinGet\Links;%PATH%"
where ffmpeg >nul 2>nul
if not errorlevel 1 goto :run
where winget >nul 2>nul
if errorlevel 1 goto :no_ffmpeg
choice /c YN /m "FFmpeg missing. Install it now with winget"
if errorlevel 2 goto :no_ffmpeg
winget install --id Gyan.FFmpeg -e --accept-source-agreements --accept-package-agreements
set "PATH=%LOCALAPPDATA%\Microsoft\WinGet\Links;%PATH%"
where ffmpeg >nul 2>nul
if errorlevel 1 goto :no_ffmpeg

:run
echo.
echo Starting SANA X MUSIC ... (Ctrl+C to stop)
".venv\Scripts\python.exe" main.py
echo.
echo Bot stopped. Exit code: %errorlevel%
pause
exit /b 0

:no_python
echo.
echo [ERROR] Python 3.11 is required.
echo tgcrypto only ships wheels up to Python 3.11.
where winget >nul 2>nul
if errorlevel 1 goto :no_python_manual
choice /c YN /m "Install Python 3.11 now with winget"
if errorlevel 2 goto :no_python_manual
winget install --id Python.Python.3.11 -e --accept-source-agreements --accept-package-agreements
echo Installed. Close this window and run START_WINDOWS.bat again.
pause
exit /b 1

:no_python_manual
echo Download Python 3.11 from: https://www.python.org/downloads/release/python-3119/
echo During setup tick "Add python.exe to PATH", then run this file again.
pause
exit /b 1

:no_ffmpeg
echo.
echo [ERROR] FFmpeg and FFprobe are required.
echo Install with: winget install --id Gyan.FFmpeg -e
echo or download from https://www.gyan.dev/ffmpeg/builds/ and add its bin folder to PATH.
pause
exit /b 1

:fail
echo.
echo [ERROR] Setup failed. Scroll up for the full log.
pause
exit /b 1
