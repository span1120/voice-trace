param(
    [switch]$AllowNoGpu,
    [switch]$NoBrowser,
    [switch]$NoLaunch,
    [switch]$NoShortcut,
    [switch]$SkipModels,
    [switch]$ForceDeps,
    [string]$InstallDir = ""
)
# 声鉴 VoiceTrace · Windows 一键安装并启动（v1.32）
# 适用：Windows 10/11 64 位 + NVIDIA 显卡（仅音频 8GB 显存起；视频全功能 12GB 起、推荐 16GB）
# 自动完成：确定安装目录（默认 D:\VoiceTrace）→ 复制源码 → 检查显卡与磁盘 →
#           安装 Python 3.12 / 依赖 / FFmpeg / 模型（多镜像+断点续传）→ 编译启动器 exe →
#           创建桌面快捷方式 → 启动并打开浏览器。重复运行可续传缺失部分。
$ErrorActionPreference = 'Stop'
$sourceRoot = (Split-Path -Parent $PSScriptRoot).TrimEnd('\')
Set-Location -LiteralPath $sourceRoot

$configText = Get-Content -LiteralPath (Join-Path $sourceRoot 'core\config.py') -Raw -Encoding UTF8
if ($configText -match 'APP_VERSION\s*=\s*["'']([^"'']+)["'']') { $appVersion = $Matches[1] } else { $appVersion = '1.32.0' }

function Fail([string]$msg) {
    Write-Host ""
    Write-Host "[声鉴] 安装未完成：$msg" -ForegroundColor Red
    Write-Host "[声鉴] 解决后重新双击「一键安装并启动.bat」即可继续；已下载完成的分块和模型不会重复下载。" -ForegroundColor Yellow
    exit 1
}

function Get-TargetDir([string]$src) {
    if ($InstallDir) {
        $p = $InstallDir.Trim().Trim('"')
        if (-not [IO.Path]::IsPathRooted($p)) { $p = Join-Path (Get-Location).Path $p }
        return [IO.Path]::GetFullPath($p).TrimEnd('\')
    }
    if ($src.TrimEnd('\') -ieq 'D:\VoiceTrace') { return $src }
    $dDrive = Get-PSDrive -Name D -PSProvider FileSystem -ErrorAction SilentlyContinue
    if ($dDrive) {
        $dRoot = 'D:\'
        try {
            $di = New-Object System.IO.DriveInfo($dRoot)
            if ($di.IsReady -and $di.AvailableFreeSpace -ge 20GB) {
                return 'D:\VoiceTrace'
            }
        } catch { }
    }
    return $src
}

function Copy-ProjectSource([string]$src, [string]$dst) {
    if ($src.TrimEnd('\') -ieq $dst.TrimEnd('\')) { return }
    Write-Host "[声鉴] 正在把程序源码复制到安装目录：$dst" -ForegroundColor Cyan
    New-Item -ItemType Directory -Path $dst -Force | Out-Null
    # 保留目标目录里已有的 .venv / models / tools / .cache / data，只更新源码与脚本
    $exclude = @('.git', '.venv', 'models', 'runtime', 'tools', '.cache', 'dist', 'logs', '__pycache__', 'jobs')
    $rcArgs = @($src, $dst, '/E', '/NFL', '/NDL', '/NJH', '/NJS', '/NP', '/R:2', '/W:1', '/XD') + $exclude
    & robocopy.exe @rcArgs | Out-Null
    $rc = $LASTEXITCODE
    if ($rc -ge 8) {
        throw "复制源码到安装目录失败（robocopy 退出码 $rc）。可尝试手动把项目文件夹复制到 D:\VoiceTrace 后再双击一键安装。"
    }
    if (-not (Test-Path -LiteralPath (Join-Path $dst 'app.py'))) {
        throw "复制后未找到 $dst\app.py，请检查磁盘权限"
    }
    # 整合包里自带的小体积必需模型（SOFIA / MediaPipe）不在排除范围内单独复制；
    # 大模型与 .venv 仍保留目标目录中已下载好的文件，不重复复制。
    foreach ($sub in @('SOFIA', 'mediapipe')) {
        $srcSub = Join-Path $src "models\$sub"
        if (Test-Path -LiteralPath $srcSub) {
            $dstSub = Join-Path $dst "models\$sub"
            New-Item -ItemType Directory -Path $dstSub -Force | Out-Null
            Copy-Item -Path (Join-Path $srcSub '*') -Destination $dstSub -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

function Test-Gpu {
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
}

Write-Host "========================================================" -ForegroundColor Cyan
Write-Host "  声鉴 VoiceTrace · 一键安装并启动（v$appVersion）" -ForegroundColor Cyan
Write-Host "  默认安装到 D:\VoiceTrace，并创建桌面快捷方式" -ForegroundColor Cyan
Write-Host "========================================================" -ForegroundColor Cyan

# 0) 先确定安装目录并复制源码（默认 D 盘，避免占满 C 盘；也方便 AI 助手指定目录）
$target = Get-TargetDir $sourceRoot
try { Copy-ProjectSource $sourceRoot $target } catch { Fail $_.Exception.Message }
Set-Location -LiteralPath $target
Write-Host "[声鉴] 安装目录：$target" -ForegroundColor Cyan

# 1) 显卡检查（在下载任何大文件之前先告诉用户能不能跑）
Test-Gpu

# 2) 磁盘检查（看安装目标盘）
try {
    $qualifier = [IO.Path]::GetPathRoot($target)
    $drive = New-Object System.IO.DriveInfo($qualifier)
    $freeGB = [math]::Round($drive.AvailableFreeSpace / 1GB, 1)
    Write-Host "[声鉴] 安装盘可用空间：$freeGB GB（首次安装约需 20–25 GB；纯源码约 30 MB）"
    if ($freeGB -lt 18 -and -not $AllowNoGpu) {
        Fail "磁盘 $qualifier 可用空间只剩 $freeGB GB，至少需要约 25 GB 可用空间。请清理磁盘，或把源码移动到其它空间充足的盘后再双击一键安装。"
    }
} catch {
    Write-Host "[声鉴] 磁盘空间检查跳过：$($_.Exception.Message)" -ForegroundColor Yellow
}

# 3) 安装环境、依赖、FFmpeg、模型，并创建桌面快捷方式
Write-Host ""
Write-Host "[声鉴] 开始安装（首次约 10–40 分钟，取决于网速；中断后重跑自动续传）..." -ForegroundColor Cyan
$setupArgs = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $target 'scripts\setup_windows.ps1'))
if ($SkipModels) { $setupArgs += '-SkipModels' }
if ($ForceDeps) { $setupArgs += '-ForceDeps' }
if (-not $NoShortcut) { $setupArgs += '-CreateShortcut' }
& powershell @setupArgs
if ($LASTEXITCODE -ne 0) {
    Fail "环境或模型未安装完整（详情见上方提示）。修复网络后重新运行会自动续传。"
}

if ($NoLaunch) {
    Write-Host ""
    Write-Host "========================================================" -ForegroundColor Green
    Write-Host "  安装完成！（已安装到 $target）" -ForegroundColor Green
    Write-Host "  · 桌面已创建「声鉴 VoiceTrace」快捷方式（未禁用时）" -ForegroundColor Green
    Write-Host "========================================================" -ForegroundColor Green
    exit 0
}

# 4) 优先用安装时编译的启动器 exe（关闭窗口即停止本机服务），否则回退到 bat 启动脚本
Write-Host ""
Write-Host "[声鉴] 安装完成，正在启动服务..." -ForegroundColor Cyan
$launcherExe = Join-Path $target '声鉴VoiceTrace.exe'
if (Test-Path -LiteralPath $launcherExe) {
    $launchArgs = @()
    if ($NoBrowser) { $launchArgs += '--no-browser' }
    Start-Process -FilePath $launcherExe -WorkingDirectory $target -ArgumentList $launchArgs | Out-Null
    Write-Host ""
    Write-Host "========================================================" -ForegroundColor Green
    Write-Host "  安装并启动成功！" -ForegroundColor Green
    Write-Host "  · 已打开「声鉴 VoiceTrace」启动窗口，就绪后自动打开浏览器" -ForegroundColor Green
    Write-Host "  · 以后每次使用：双击桌面「声鉴 VoiceTrace」图标" -ForegroundColor Green
    Write-Host "  · 关闭启动窗口即停止本机检测服务" -ForegroundColor Green
    Write-Host "========================================================" -ForegroundColor Green
    exit 0
}

$startArgs = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $target 'scripts\start_voicetrace.ps1'))
if ($NoBrowser) { $startArgs += '-NoBrowser' }
& powershell @startArgs
if ($LASTEXITCODE -ne 0) {
    Fail "服务启动失败，请查看 $target\data\server.err.log。"
}
Write-Host ""
Write-Host "========================================================" -ForegroundColor Green
Write-Host "  安装并启动成功！" -ForegroundColor Green
Write-Host "  · 浏览器已自动打开：http://127.0.0.1:8765" -ForegroundColor Green
Write-Host "  · 以后每次使用：双击桌面「声鉴 VoiceTrace」图标（当前回退为脚本启动）" -ForegroundColor Green
Write-Host "  · 停止服务：双击安装目录里的「停止声鉴.bat」" -ForegroundColor Green
Write-Host "========================================================" -ForegroundColor Green
exit 0