@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Ambiente nao instalado ainda. Execute "instalar.bat" primeiro!
    pause
    exit /b 1
)

".venv\Scripts\python.exe" -m jarvis_coach
pause
