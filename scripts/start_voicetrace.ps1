param([switch]$NoBrowser)
# 声鉴 VoiceTrace 启动器：若本机 8765 端口尚未运行，则后台启动 FastAPI/Uvicorn 并等待就绪，然后打开浏览器。
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) {
    Write-Host '[VoiceTrace] .venv not found. Run: python -m venv .venv; .venv\Scripts\pip install -r requirements.txt'
    Read-Host 'Press Enter to exit'
    exit 1
}
$env:HF_HOME = Join-Path $root '.cache\hf'
$env:HF_HUB_DISABLE_XET = '1'
$env:PYTHONIOENCODING = 'utf-8'
$port = 8765
if ($env:VOICETRACE_PORT -match '^\d+$') { $port = [int]$env:VOICETRACE_PORT }
$base = "http://127.0.0.1:$port"
function Test-Health {
    try {
        $r = Invoke-WebRequest -Uri "$base/api/health" -UseBasicParsing -TimeoutSec 2
        return ($r.StatusCode -eq 200)
    } catch { return $false }
}
if (-not (Test-Health)) {
    $logDir = Join-Path $root 'data'
    if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir | Out-Null }
    $out = Join-Path $logDir 'server.out.log'
    $err = Join-Path $logDir 'server.err.log'
    Write-Host '[VoiceTrace] Starting local engine (first launch loads models, about 15-40 s)...'
    Start-Process -FilePath $py -ArgumentList @('-m', 'uvicorn', 'app:app', '--host', '127.0.0.1', '--port', "$port") -WorkingDirectory $root -WindowStyle Hidden -RedirectStandardOutput $out -RedirectStandardError $err | Out-Null
    $ok = $false
    for ($i = 0; $i -lt 90; $i++) {
        Start-Sleep -Seconds 1
        if (Test-Health) { $ok = $true; break }
    }
    if (-not $ok) {
        Write-Host '[VoiceTrace] Server did not respond within 90 s. Check data\server.err.log'
        Read-Host 'Press Enter to exit'
        exit 1
    }
    Write-Host '[VoiceTrace] Engine is up. Models finish warming up in the background.'
} else {
    Write-Host '[VoiceTrace] Engine already running.'
}
if (-not $NoBrowser) {
    Start-Process "$base/"
    Write-Host "[VoiceTrace] Opened $base/"
} else {
    Write-Host "[VoiceTrace] Ready at $base/"
}