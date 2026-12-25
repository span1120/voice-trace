param(
    [switch]$SkipDeps,
    [switch]$SkipModels,
    [switch]$CheckOnly,
    [string]$PipIndexUrl = "https://pypi.tuna.tsinghua.edu.cn/simple",
    [string]$FfmpegZipUrl = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
)
# 声鉴 VoiceTrace — Windows 从零安装脚本（Python 3.12 + NVIDIA GPU + 约 20 GB 磁盘）
# 用法：
#   powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1 -CheckOnly
#   powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1 -PipIndexUrl "https://pypi.org/simple"
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$venvPy = Join-Path $root '.venv\Scripts\python.exe'
$ok = $true

function Write-Step([string]$msg) { Write-Host "`n[VoiceTrace] $msg" -ForegroundColor Cyan }
function Write-Warn([string]$msg) { Write-Host "[VoiceTrace] $msg" -ForegroundColor Yellow }

Write-Step "检查 Python 3.12"
$bootKind = $null
if (Get-Command py -ErrorAction SilentlyContinue) {
    & py -3.12 -c "import sys; assert sys.version_info[:2] == (3, 12)" 2>$null
    if ($LASTEXITCODE -eq 0) { $bootKind = 'py' }
}
if (-not $bootKind -and (Get-Command python -ErrorAction SilentlyContinue)) {
    & python -c "import sys; assert sys.version_info[:2] == (3, 12)" 2>$null
    if ($LASTEXITCODE -eq 0) { $bootKind = 'python' }
}
if (-not (Test-Path -LiteralPath $venvPy) -and -not $bootKind) {
    Write-Host "[VoiceTrace] 未找到 Python 3.12。请先安装 Python 3.12（64 位，勾选 Add python.exe to PATH）：https://www.python.org/downloads/windows/" -ForegroundColor Red
    Write-Host "            或执行：winget install -e --id Python.Python.3.12"
    exit 1
}

if (-not $CheckOnly -and -not (Test-Path -LiteralPath $venvPy)) {
    Write-Step "创建虚拟环境 .venv"
    if ($bootKind -eq 'py') { & py -3.12 -m venv .venv } else { & python -m venv .venv }
    if ($LASTEXITCODE -ne 0) { throw "创建 .venv 失败" }
}

if (-not $SkipDeps -and -not $CheckOnly) {
    if (-not (Test-Path -LiteralPath $venvPy)) { throw "缺少 .venv，无法安装依赖" }
    Write-Step "安装 Python 依赖（首次约 3–8 分钟，取决于网速）"
    & $venvPy -m pip install --upgrade pip -i $PipIndexUrl
    & $venvPy -m pip install -r requirements.txt -i $PipIndexUrl
    if ($LASTEXITCODE -ne 0) { throw "pip install -r requirements.txt 失败" }
    if (-not (Test-Path -LiteralPath (Join-Path $root 'tools\mp_libs\mediapipe'))) {
        Write-Step "安装 MediaPipe 1.5.0 到 tools\mp_libs（声画一致性模块使用）"
        & $venvPy -m pip install --target tools\mp_libs mediapipe==1.5.0 -i $PipIndexUrl
        if ($LASTEXITCODE -ne 0) { throw "MediaPipe 安装失败" }
    }
}

Write-Step "检查 FFmpeg"
$ffmpegExe = Join-Path $root 'tools\ffmpeg\bin\ffmpeg.exe'
if ((Test-Path -LiteralPath $ffmpegExe) -or (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    Write-Host "[VoiceTrace] FFmpeg 已就绪"
} elseif ($CheckOnly) {
    Write-Warn "未找到 FFmpeg（tools\ffmpeg\bin\ffmpeg.exe 或 PATH）"
    $ok = $false
} else {
    Write-Step "下载 FFmpeg（约 90 MB，来自 gyan.dev）"
    $zip = Join-Path $env:TEMP 'voicetrace-ffmpeg.zip'
    $tmp = Join-Path $env:TEMP ('voicetrace-ffmpeg-' + [guid]::NewGuid().ToString('N'))
    & curl.exe -L --fail --retry 3 --connect-timeout 20 -o $zip $FfmpegZipUrl
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $zip)) {
        throw "FFmpeg 下载失败；可手动下载后把 ffmpeg.exe 放到 tools\ffmpeg\bin\ffmpeg.exe，或安装到系统 PATH"
    }
    New-Item -ItemType Directory -Path $tmp -Force | Out-Null
    Expand-Archive -LiteralPath $zip -DestinationPath $tmp -Force
    $found = Get-ChildItem -LiteralPath $tmp -Recurse -Filter 'ffmpeg.exe' | Select-Object -First 1
    if (-not $found) { throw "FFmpeg 压缩包内未找到 ffmpeg.exe" }
    New-Item -ItemType Directory -Path (Split-Path -Parent $ffmpegExe) -Force | Out-Null
    Copy-Item -LiteralPath $found.FullName -Destination $ffmpegExe -Force
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue
    Write-Host "[VoiceTrace] FFmpeg 已安装到 tools\ffmpeg\bin\ffmpeg.exe"
}

if (-not $SkipModels) {
    if (-not (Test-Path -LiteralPath $venvPy)) { throw "缺少 .venv，无法下载模型" }
    Write-Step ($(if ($CheckOnly) { "检查模型文件" } else { "下载模型文件（约 6 GB，首次较慢，支持断点重跑）" }))
    if ($CheckOnly) {
        & $venvPy -u scripts\setup_models.py --check
        if ($LASTEXITCODE -ne 0) { $ok = $false }
    } else {
        & $venvPy -u scripts\setup_models.py
        if ($LASTEXITCODE -ne 0) { $ok = $false }
    }
}

Write-Step "检查 GPU"
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    & nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader
} else {
    Write-Warn "未检测到 nvidia-smi：本机版需要 NVIDIA 显卡（建议显存 ≥8 GB）；CPU 环境可运行但会极慢或显存不足"
}

Write-Host ""
if ($CheckOnly) {
    if ($ok) { Write-Host "[VoiceTrace] 环境检查通过，可以运行 启动声鉴.bat" -ForegroundColor Green; exit 0 }
    Write-Host "[VoiceTrace] 环境检查发现缺失项，请按上面提示补齐" -ForegroundColor Red; exit 1
}
if ($ok) {
    Write-Host "[VoiceTrace] 安装完成。双击 启动声鉴.bat 即可启动并打开浏览器（http://127.0.0.1:8765）。" -ForegroundColor Green
    exit 0
}
Write-Warn "依赖检查完成但模型下载有失败项；重新运行本脚本即可续传缺失文件。"
exit 1