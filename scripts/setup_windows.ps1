param(
    [switch]$SkipDeps,
    [switch]$SkipModels,
    [switch]$CheckOnly,
    [switch]$CreateShortcut,
    [switch]$ForceDeps,
    [string]$PipIndexUrl = "https://pypi.tuna.tsinghua.edu.cn/simple",
    [string]$FfmpegZipUrl = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
    [string]$LauncherName = "启动声鉴.bat"
)
# 声鉴 VoiceTrace — Windows 从零安装脚本（自动安装 Python 3.12 + 依赖 + FFmpeg + 全部模型）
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

function Get-Python312Kind {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3.12 -c "import sys; assert sys.version_info[:2] == (3, 12)" 2>$null
        if ($LASTEXITCODE -eq 0) { return 'py' }
    }
    if (Get-Command python -ErrorAction SilentlyContinue) {
        & python -c "import sys; assert sys.version_info[:2] == (3, 12)" 2>$null
        if ($LASTEXITCODE -eq 0) { return 'python' }
    }
    foreach ($cand in @((Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'), (Join-Path $env:ProgramFiles 'Python312\python.exe'))) {
        if ($cand -and (Test-Path -LiteralPath $cand)) {
            & $cand -c "import sys; assert sys.version_info[:2] == (3, 12)" 2>$null
            if ($LASTEXITCODE -eq 0) { return "path:$cand" }
        }
    }
    return $null
}

function Invoke-Pip([string[]]$pipArgs, [string]$indexUrl) {
    & $venvPy -m pip @pipArgs -i $indexUrl
    if ($LASTEXITCODE -ne 0 -and $indexUrl -notmatch 'pypi\.org') {
        Write-Warn "镜像源下载失败，自动切换官方 PyPI 重试（可能较慢）..."
        & $venvPy -m pip @pipArgs -i "https://pypi.org/simple"
    }
    return ($LASTEXITCODE -eq 0)
}

Write-Step "检查 Python 3.12"
$bootKind = Get-Python312Kind
if (-not $CheckOnly -and -not (Test-Path -LiteralPath $venvPy) -and -not $bootKind) {
    Write-Step "未找到 Python 3.12，自动安装（约 25 MB，来自 python.org）"
    # 优先用 winget；没有 winget 或失败则直接下载官方安装包静默安装（无需管理员）
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        try {
            & winget install -e --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements 2>$null | Out-Null
        } catch { }
        $bootKind = Get-Python312Kind
    }
    if (-not $bootKind) {
        $pyInstaller = Join-Path $env:TEMP 'python-3.12.10-amd64.exe'
        Write-Host "[VoiceTrace] 正在下载 Python 3.12.10 官方安装包..."
        & curl.exe -L --fail --retry 3 --connect-timeout 20 -o $pyInstaller "https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe"
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $pyInstaller)) {
            Write-Host "[VoiceTrace] Python 安装包下载失败。请手动安装 Python 3.12（64 位，勾选 Add python.exe to PATH）后重试：https://www.python.org/downloads/windows/" -ForegroundColor Red
            exit 1
        }
        $proc = Start-Process -FilePath $pyInstaller -ArgumentList '/quiet', 'InstallAllUsers=0', 'PrependPath=1', 'Include_pip=1', 'Include_test=0' -Wait -PassThru
        Remove-Item -LiteralPath $pyInstaller -Force -ErrorAction SilentlyContinue
        $bootKind = Get-Python312Kind
    }
    if (-not $bootKind) {
        Write-Host "[VoiceTrace] 自动安装 Python 3.12 未成功。请手动安装 Python 3.12（64 位）后重新双击一键安装：https://www.python.org/downloads/windows/" -ForegroundColor Red
        exit 1
    }
    Write-Host "[VoiceTrace] Python 3.12 已安装" -ForegroundColor Green
}

if ($CheckOnly -and -not (Test-Path -LiteralPath $venvPy) -and -not $bootKind) {
    Write-Host "[VoiceTrace] 未找到 Python 3.12。双击「一键安装并启动.bat」可自动安装；或手动安装：https://www.python.org/downloads/windows/" -ForegroundColor Red
    exit 1
}

if (-not $CheckOnly -and -not (Test-Path -LiteralPath $venvPy)) {
    Write-Step "创建虚拟环境 .venv"
    if ($bootKind -eq 'py') { & py -3.12 -m venv .venv }
    elseif ($bootKind -eq 'python') { & python -m venv .venv }
    else { $bootExe = $bootKind.Substring(5); & $bootExe -m venv .venv }
    if ($LASTEXITCODE -ne 0) { throw "创建 .venv 失败" }
}

$depsReady = $false
if (Test-Path -LiteralPath $venvPy) {
    & $venvPy -c "import torch, fastapi, uvicorn, transformers, librosa, soundfile, demucs, torchcrepe, timm, sentence_transformers" 2>$null
    if ($LASTEXITCODE -eq 0) { $depsReady = $true }
}

if (-not $SkipDeps -and -not $CheckOnly -and (-not $depsReady -or $ForceDeps)) {
    if (-not (Test-Path -LiteralPath $venvPy)) { throw "缺少 .venv，无法安装依赖" }
    Write-Step "安装 Python 依赖（首次约 3–8 分钟，取决于网速）"
    Invoke-Pip @('install', '--upgrade', 'pip') $PipIndexUrl | Out-Null
    if (-not (Invoke-Pip @('install', '-r', 'requirements.txt') $PipIndexUrl)) { throw "pip install -r requirements.txt 失败" }
    if (-not (Test-Path -LiteralPath (Join-Path $root 'tools\mp_libs\mediapipe'))) {
        Write-Step "安装 MediaPipe 1.5.0 到 tools\mp_libs（声画一致性模块使用）"
        if (-not (Invoke-Pip @('install', '--target', 'tools\mp_libs', 'mediapipe==1.5.0') $PipIndexUrl)) { throw "MediaPipe 安装失败" }
    }
} elseif ($depsReady -and -not $CheckOnly) {
    Write-Host "[VoiceTrace] Python 依赖已就绪，跳过重复安装" -ForegroundColor Green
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
    $gpuLine = & nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader 2>$null
    $gpuLine | ForEach-Object { Write-Host "[VoiceTrace] $_" }
    $memTxt = (& nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>$null | Select-Object -First 1)
    $memMiB = 0
    if ($memTxt -and [int]::TryParse(($memTxt -replace '[^0-9]', ''), [ref]$memMiB)) {
        if ($memMiB -lt 11000) {
            Write-Warn "显存约 $([math]::Round($memMiB / 1024, 1)) GB：可跑音频检测；视频全功能建议 12 GB 显存以上（推荐 16 GB），小显存可能显存不足"
        }
    }
} else {
    Write-Warn "未检测到 nvidia-smi：本机版需要 NVIDIA 显卡（仅音频 8 GB 显存起；视频全功能 12 GB 起、推荐 16 GB）；CPU 环境可运行但会极慢"
}

if (-not $CheckOnly -and $CreateShortcut) {
    try {
        $desktop = [Environment]::GetFolderPath('Desktop')
        $lnk = Join-Path $desktop '声鉴 VoiceTrace.lnk'
        $ws = New-Object -ComObject WScript.Shell
        $sc = $ws.CreateShortcut($lnk)
        $sc.TargetPath = Join-Path $root '启动声鉴.bat'
        $sc.WorkingDirectory = $root
        $iconPath = Join-Path $root 'static\assets\favicon.ico'
        if (Test-Path -LiteralPath $iconPath) {
            $sc.IconLocation = $iconPath
        } else {
            $sc.IconLocation = "$env:SystemRoot\System32\shell32.dll,138"
        }
        $sc.Description = '声鉴 VoiceTrace — AI 假唱 / 修音 / 画面取证'
        $sc.Save()
        Write-Host "[VoiceTrace] 已创建桌面快捷方式：声鉴 VoiceTrace" -ForegroundColor Green
    } catch {
        Write-Warn "创建桌面快捷方式失败（不影响使用）：$($_.Exception.Message)"
    }
}

Write-Host ""
if ($CheckOnly) {
    if ($ok) { Write-Host "[VoiceTrace] 环境检查通过，可以运行 $LauncherName" -ForegroundColor Green; exit 0 }
    Write-Host "[VoiceTrace] 环境检查发现缺失项，请按上面提示补齐" -ForegroundColor Red; exit 1
}
if ($ok) {
    Write-Host "[VoiceTrace] 安装完成。双击 $LauncherName 即可使用。" -ForegroundColor Green
    exit 0
}
Write-Warn "依赖检查完成但模型下载有失败项；重新运行本脚本即可续传缺失文件。"
exit 1