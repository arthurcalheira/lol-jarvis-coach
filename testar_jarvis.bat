@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Ambiente nao instalado ainda. Execute "instalar.bat" primeiro!
    pause
    exit /b 1
)

echo ========================================================
echo   Diagnostico Completo - LoL Jarvis Coach v4.2
echo ========================================================
echo.
echo [1/4] Benchmark local de CPU/ms (confere impacto zero nos FPS)...
".venv\Scripts\python.exe" -m jarvis_coach --benchmark
echo.
echo [2/4] Testando a captura da tela e o tamanho do minimapa...
echo       (para testar em Tela Cheia, deixe uma partida de treino aberta agora)
".venv\Scripts\python.exe" -m jarvis_coach --test-capture
echo.
echo [3/4] Testando Gemini Live 1 (voz nativa instantanea ~0,4s)...
".venv\Scripts\python.exe" -m jarvis_coach --test-live
if errorlevel 1 (
    echo [AVISO] Live indisponivel agora; testando voz fallback em RAM...
    ".venv\Scripts\python.exe" -m jarvis_coach --test-voice
)
echo.
echo [4/4] Rodando simulacao Mid (Irelia vs Yasuo) com failover automatico...
".venv\Scripts\python.exe" -m jarvis_coach --simulate
echo.
echo Diagnostico finalizado!
pause
