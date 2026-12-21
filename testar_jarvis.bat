@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Ambiente nao instalado ainda. Execute "instalar.bat" primeiro!
    pause
    exit /b 1
)

echo ========================================================
echo   Diagnostico Rapido - LoL Jarvis Coach
echo ========================================================
echo.
echo [1/3] Testando voz PT-BR no seu fone...
".venv\Scripts\python.exe" -m jarvis_coach --test-voice
echo.
echo [2/3] Testando captura leve de tela e recorte do minimapa...
".venv\Scripts\python.exe" -m jarvis_coach --test-capture
echo.
echo [3/3] Rodando simulacao Mid (Ahri vs Yasuo) com Gemini Helium...
".venv\Scripts\python.exe" -m jarvis_coach --simulate
echo.
echo Diagnostico finalizado!
pause
