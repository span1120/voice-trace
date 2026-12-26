param([switch]$AllowNoGpu, [switch]$NoBrowser)
# 声鉴 VoiceTrace · Windows 一键安装并启动
# 适用：Windows 10/11 64 位 + NVIDIA 显卡（仅音频 8GB 显存起；视频全功能 12GB 起、推荐 16GB）
# 它会自动完成：检查显卡与磁盘 → 安装 Python 3.12（如缺失）→ 创建虚拟环境并装依赖 → 下载 FFmpeg 与约 6GB 模型 → 创建桌面快捷方式 → 启动并打开浏览器
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root

$configText = Get-Content -LiteralPath (Join-Path $root 'core\config.py') -Raw -Encoding UTF8
if ($configText -match 'APP_VERSION\s*=\s*["'']([^"'']+)["'']') { $appVersion = $Matches[1] } else { $appVersion = '1.10.0' }

function Fail([string]$msg) {
    Write-Host ""
    Write-Host "[声鉴] 安装未完成：$msg" -ForegroundColor Red
    Write-Host "[声鉴] 解决后重新双击「一键安装并启动.bat」即可继续，已下载完成的文件不会重复下载。" -ForegroundColor Yellow
    exit 1
}

Write-Host "========================================================" -ForegroundColor Cyan
Write-Host "  声鉴 VoiceTrace · 一键安装并启动（v$appVersion）" -ForegroundColor Cyan
Write-Host "  自动装好运行环境与模型，完成后浏览器自动打开检测台" -ForegroundColor Cyan
Write-Host "========================================================" -ForegroundColor Cyan

# 1) 显卡检查（在下载任何大文件之前先告诉用户能不能跑）
$smi = $null
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) { $smi = 'nvidia-smi' }
elseif (Test-Path -LiteralPath "$env:SystemRoot\System32\nvidia-smi.exe") { $smi = "$env:SystemRoot\System32\nvidia-smi.exe" }

if (-not $smi) {
    if (-not $AllowNoGpu) {
        Fail "未检测到 NVIDIA 显卡驱动（nvidia-smi）。本机完整版需要 NVIDIA 独立显卡：仅音频检测至少 8GB 显存，视频全功能至少 12GB 显存（推荐 16GB）。没有 NVIDIA 显卡的电脑无法本地运行，请改用在线版或换一台带独显的电脑。"
    }
    Write-Host "[声鉴] 未检测到 NVIDIA 显卡，已按 -AllowNoGpu 继续（可能极慢或无法完成视频检测）" -ForegroundColor Yellow
} else {
    $gpuInfo = & $smi --query-gpu=name,memory.total,driver_version --format=csv,noheader 2>$null | Select-Object -First 1
    $memTxt = & $smi --query-gpu=memory.total --format=csv,noheader,nounits 2>$null | Select-Object -First 1
    $memMiB = 0
    [void][int]::TryParse(($memTxt -replace '[^0-9]', ''), [ref]$memMiB)
    Write-Host "[声鉴] 检测到显卡：$gpuInfo" -ForegroundColor Green
    if ($memMiB -gt 0 -and $memMiB -lt 11000) {
        Write-Host "[声鉴] 提示：显存约 $([math]::Round($memMiB / 1024, 1)) GB，可正常跑音频检测；视频全功能（画面+修音+声画）建议 12GB 以上，8GB 显卡可能显存不足。" -ForegroundColor Yellow
    }
}

# 2) 磁盘检查
try {
    $qualifier = Split-Path -Qualifier $root
    $drive = New-Object System.IO.DriveInfo($qualifier)
    $freeGB = [math]::Round($drive.AvailableFreeSpace / 1GB, 1)
    Write-Host "[声鉴] 安装盘可用空间：$freeGB GB（首次安装约需 20–25 GB）"
    if ($freeGB -lt 18 -and -not $AllowNoGpu) {
        Fail "磁盘可用空间只剩 $freeGB GB，至少需要约 25 GB 可用空间。请清理磁盘或把整个文件夹放到空间充足的盘后再双击。"
    }
} catch {
    Write-Host "[声鉴] 磁盘空间检查跳过：$($_.Exception.Message)" -ForegroundColor Yellow
}

# 3) 安装环境、依赖、FFmpeg、模型，并创建桌面快捷方式
Write-Host ""
Write-Host "[声鉴] 开始安装（首次约 10–40 分钟，取决于网速；可中断后重跑续传）..." -ForegroundColor Cyan
& powershell -NoProfile -ExecutionPolicy Bypass -File "$PSScriptRoot\setup_windows.ps1" -CreateShortcut
if ($LASTEXITCODE -ne 0) {
    Fail "环境或模型未安装完整（详情见上方黄色/红色提示）。"
}

# 4) 启动服务并打开浏览器
Write-Host ""
Write-Host "[声鉴] 安装完成，正在启动服务并打开浏览器..." -ForegroundColor Cyan
if ($NoBrowser) {
    & powershell -NoProfile -ExecutionPolicy Bypass -File "$PSScriptRoot\start_voicetrace.ps1" -NoBrowser
} else {
    & powershell -NoProfile -ExecutionPolicy Bypass -File "$PSScriptRoot\start_voicetrace.ps1"
}
if ($LASTEXITCODE -ne 0) {
    Fail "服务启动失败，请查看 data\server.err.log。"
}

Write-Host ""
Write-Host "========================================================" -ForegroundColor Green
Write-Host "  安装并启动成功！" -ForegroundColor Green
Write-Host "  · 浏览器已自动打开：http://127.0.0.1:8765" -ForegroundColor Green
Write-Host "  · 以后每次使用：双击桌面「声鉴 VoiceTrace」图标即可" -ForegroundColor Green
Write-Host "  · 停止服务：双击项目里的「停止声鉴.bat」" -ForegroundColor Green
Write-Host "========================================================" -ForegroundColor Green
exit 0