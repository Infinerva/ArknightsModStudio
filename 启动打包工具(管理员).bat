@echo off
chcp 65001 >nul
cd /d "%~dp0"

:: Request UAC Administrator elevation so global Privacy Shield hotkeys work inside elevated Arknights.exe
net session >nul 2>&1
if %errorlevel% neq 0 (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw "%~dp0main.py"
) else (
    python "%~dp0main.py"
    if errorlevel 1 pause
)
