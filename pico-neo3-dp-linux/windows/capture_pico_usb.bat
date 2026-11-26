@echo off
rem Lanza capture_pico_usb.ps1 como Administrador (USBPcap lo necesita).
net session >nul 2>&1
if %errorlevel% neq 0 (
    powershell -NoProfile -Command "Start-Process -Verb RunAs -FilePath '%~f0'"
    exit /b
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0capture_pico_usb.ps1"
echo.
pause
