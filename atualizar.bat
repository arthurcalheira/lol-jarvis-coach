@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

(
    echo ========================================================
    echo   Atualizador 1-Clique - LoL Jarvis Coach
    echo ========================================================
    echo.
    echo Se o Jarvis estiver aberto, feche a janela dele antes de atualizar.
    echo Seus arquivos .env, .venv, cache e logs serao preservados!
    echo.
    if not exist "%~dp0scripts\atualizar.ps1" (
        echo [ERRO] Arquivo scripts\atualizar.ps1 nao encontrado nesta pasta.
        echo Baixe o ZIP completo uma vez no GitHub e substitua os arquivos.
    ) else (
        powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\atualizar.ps1"
        if errorlevel 1 (
            echo.
            echo [ERRO] Nao foi possivel concluir a atualizacao.
            echo Verifique sua internet ou feche o Jarvis se ele estiver rodando.
        )
    )
    echo.
    pause
    exit /b
)
