# ==============================================================================
# Atualizador 1-Clique - LoL Jarvis Coach (Windows 11)
# Baixa a versao mais recente do GitHub e atualiza o codigo preservando
# integralmente .env, .venv, cache, logs e prints de debug.
# ==============================================================================

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$RepoOwner = "arthurcalheira"
$RepoName = "lol-jarvis-coach"
$Branch = "main"
$ZipUrl = "https://github.com/$RepoOwner/$RepoName/archive/refs/heads/$Branch.zip"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$TargetRoot = (Resolve-Path (Join-Path $ScriptDir "..")).Path
$ProtectedTopLevel = @(".env", ".venv", "cache", "logs", ".git", "debug_lane.jpg", "debug_minimap.jpg")

function Get-OptionalFileHash([string]$Path) {
    if (Test-Path -LiteralPath $Path) {
        return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash
    }
    return ""
}

function Get-InstalledVersion([string]$Root) {
    $initFile = Join-Path $Root "jarvis_coach\__init__.py"
    if (Test-Path -LiteralPath $initFile) {
        $match = Select-String -LiteralPath $initFile -Pattern '__version__\s*=\s*"([^"]+)"'
        if ($match -and $match.Matches.Count -gt 0) {
            return $match.Matches[0].Groups[1].Value
        }
    }
    return "desconhecida"
}

$OldVersion = Get-InstalledVersion $TargetRoot
$ReqPath = Join-Path $TargetRoot "requirements.txt"

Write-Host "Versao atual instalada : v$OldVersion"
Write-Host "Pasta do projeto       : $TargetRoot"
Write-Host ""

$UpdatedViaGit = $false
if ((Test-Path -LiteralPath (Join-Path $TargetRoot ".git")) -and (Get-Command git -ErrorAction SilentlyContinue)) {
    Write-Host "[1/3] Repositorio Git detectado -> executando git pull..."
    Push-Location $TargetRoot
    try {
        git pull --ff-only origin $Branch
        if ($LASTEXITCODE -eq 0) {
            $UpdatedViaGit = $true
        } else {
            Write-Host "[AVISO] git pull nao foi possivel; baixando pacote direto do GitHub..."
        }
    } finally {
        Pop-Location
    }
}

if (-not $UpdatedViaGit) {
    $Stamp = "$PID-$([DateTimeOffset]::UtcNow.ToUnixTimeSeconds())"
    $ZipPath = Join-Path $env:TEMP "lol-jarvis-coach-$Stamp.zip"
    $ExtractDir = Join-Path $env:TEMP "lol-jarvis-coach-extract-$Stamp"

    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

        Write-Host "[1/3] Baixando versao mais recente do GitHub..."
        Invoke-WebRequest -Uri $ZipUrl -OutFile $ZipPath -UseBasicParsing -TimeoutSec 30

        Write-Host "[2/3] Extraindo e validando arquivos..."
        Expand-Archive -LiteralPath $ZipPath -DestinationPath $ExtractDir -Force

        $SourceRoot = Join-Path $ExtractDir "$RepoName-$Branch"
        if (-not (Test-Path -LiteralPath (Join-Path $SourceRoot "jarvis_coach\__init__.py"))) {
            $firstDir = Get-ChildItem -LiteralPath $ExtractDir -Directory | Select-Object -First 1
            if ($firstDir -and (Test-Path -LiteralPath (Join-Path $firstDir.FullName "jarvis_coach\__init__.py"))) {
                $SourceRoot = $firstDir.FullName
            } else {
                throw "Pacote baixado nao contem a pasta jarvis_coach."
            }
        }

        Write-Host "[3/3] Aplicando atualizacao (preservando .env, .venv, cache e logs)..."
        $Files = Get-ChildItem -LiteralPath $SourceRoot -Recurse -File -Force
        $CopiedCount = 0
        foreach ($File in $Files) {
            $RelPath = $File.FullName.Substring($SourceRoot.Length).TrimStart('\', '/')
            $TopSegment = ($RelPath -split '[\\/]')[0]
            if ($ProtectedTopLevel -contains $TopSegment) {
                continue
            }
            $DestPath = Join-Path $TargetRoot $RelPath
            $DestDir = Split-Path -Parent $DestPath
            if (-not (Test-Path -LiteralPath $DestDir)) {
                New-Item -ItemType Directory -Path $DestDir -Force | Out-Null
            }
            Copy-Item -LiteralPath $File.FullName -Destination $DestPath -Force
            $CopiedCount++
        }
        Write-Host "      $CopiedCount arquivos atualizados com sucesso."
    } finally {
        if (Test-Path -LiteralPath $ZipPath) {
            Remove-Item -LiteralPath $ZipPath -Force -ErrorAction SilentlyContinue
        }
        if (Test-Path -LiteralPath $ExtractDir) {
            Remove-Item -LiteralPath $ExtractDir -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

$NewReqHash = Get-OptionalFileHash $ReqPath
$VenvPython = Join-Path $TargetRoot ".venv\Scripts\python.exe"
# A marca so e gravada quando o pip termina bem: se a internet cair no meio, a proxima
# atualizacao tenta instalar de novo em vez de achar que ja esta tudo certo.
$ReqMark = Join-Path $TargetRoot ".venv\jarvis_requirements.sha256"
$InstalledReqHash = ""
if (Test-Path -LiteralPath $ReqMark) {
    $InstalledReqHash = (Get-Content -LiteralPath $ReqMark -Raw).Trim()
}
if (($InstalledReqHash -ne $NewReqHash) -and (Test-Path -LiteralPath $VenvPython)) {
    Write-Host ""
    Write-Host "[DEPS] Conferindo e atualizando bibliotecas no .venv..."
    & $VenvPython -m pip install -q -r $ReqPath
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[AVISO] Nao foi possivel atualizar dependencias automaticamente. Rode instalar.bat se precisar." -ForegroundColor Yellow
    } else {
        Set-Content -LiteralPath $ReqMark -Value $NewReqHash
    }
}

$NewVersion = Get-InstalledVersion $TargetRoot
Write-Host ""
Write-Host "========================================================" -ForegroundColor Green
Write-Host "  Atualizado com sucesso: v$OldVersion -> v$NewVersion" -ForegroundColor Green
Write-Host "  (.env, .venv, cache e logs foram mantidos intactos!)" -ForegroundColor Green
Write-Host "========================================================" -ForegroundColor Green

$EnvFile = Join-Path $TargetRoot ".env"
if (Test-Path -LiteralPath $EnvFile) {
    $envContent = Get-Content -LiteralPath $EnvFile -Raw -ErrorAction SilentlyContinue
    if ($envContent -match "LIVE_VOICE_NAME\s*=\s*Charon") {
        Write-Host ""
        Write-Host "[DICA] Seu .env ainda esta com LIVE_VOICE_NAME=Charon." -ForegroundColor Yellow
        Write-Host "       Para usar a voz nova estilo Jarvis, troque para LIVE_VOICE_NAME=Orus." -ForegroundColor Yellow
    }
}
