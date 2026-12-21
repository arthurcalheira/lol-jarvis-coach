@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ========================================================
echo   Instalador - LoL Jarvis Coach v3.0 (Windows 11)
echo ========================================================
echo.

where py >nul 2>nul
if %errorlevel%==0 (
    set "PY_CMD=py -3"
) else (
    where python >nul 2>nul
    if %errorlevel%==0 (
        set "PY_CMD=python"
    ) else (
        echo [ERRO] Python 3.11+ nao encontrado no seu Windows!
        echo Baixe em: https://www.python.org/downloads/
        echo IMPORTANTE: marque a caixa "Add python.exe to PATH" ao instalar.
        pause
        exit /b 1
    )
)

echo [1/4] Verificando versao do Python (requer 3.11+)...
%PY_CMD% -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
if errorlevel 1 (
    echo [ERRO] Sua versao do Python e menor que 3.11!
    echo O SDK oficial google-genai exige Python 3.11 ou mais recente.
    echo Baixe o Python 3.12 em: https://www.python.org/downloads/
    pause
    exit /b 1
)

echo [2/4] Criando ambiente virtual leve (.venv)...
if not exist ".venv\Scripts\python.exe" (
    %PY_CMD% -m venv .venv
    if errorlevel 1 (
        echo [ERRO] Falha ao criar o ambiente virtual.
        pause
        exit /b 1
    )
)

echo [3/4] Instalando dependencias leves (0%% IA pesada local)...
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo [ERRO] Falha ao instalar dependencias. Verifique sua conexao com a internet.
    pause
    exit /b 1
)

echo [4/4] Preparando arquivo .env...
if not exist ".env" (
    copy ".env.example" ".env" >nul
    echo.
    echo Arquivo ".env" criado!
    echo Pegue sua chave GRATIS em: https://aistudio.google.com/apikey
    echo Vou abrir o .env no Bloco de Notas para voce colar sua GEMINI_API_KEY e salvar.
    notepad ".env"
)

echo.
echo ========================================================
echo   Pronto! Agora de duplo clique em "iniciar_jarvis.bat"
echo   (ou em "testar_jarvis.bat" para testar voz, Live e CPU).
echo ========================================================
pause
