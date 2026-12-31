param(
    [switch]$SkipDeps,
    [switch]$SkipModels,
    [switch]$CheckOnly,
    [switch]$CreateShortcut,
    [switch]$ForceDeps,
    [switch]$SkipLauncher,
    [ValidateSet('all', 'python', 'venv', 'deps', 'ffmpeg', 'models', 'shortcut')]
    [string]$Phase = 'all',
    [string[]]$ModelGroups = @(),
    [ValidateSet('full', 'audio', 'lite')]
    [string]$Profile = 'full',
    [string]$PipIndexUrl = "https://pypi.tuna.tsinghua.edu.cn/simple",
    [string]$FfmpegZipUrl = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
    [string]$LauncherName = "启动声鉴.bat"
)
# 声鉴 VoiceTrace — Windows 从零安装脚本（v1.32 可靠多源版）
# 自动完成：Python 3.12（缺失时从国内镜像安装）→ .venv → 依赖 → MediaPipe →
#           FFmpeg（优先复用 pip 自带的 imageio-ffmpeg）→ 模型（多镜像+断点续传）→
#           编译启动器 声鉴VoiceTrace.exe → 桌面快捷方式。
# 用法：
#   powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1 -CheckOnly
#   powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1 -CreateShortcut
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$venvPy = Join-Path $root '.venv\Scripts\python.exe'
$ok = $true
# 供图形化客户端安装器逐阶段调用：stdout 强制 UTF-8，避免中文日志乱码
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }
try { $OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }

$doAll = ($Phase -eq 'all')
$doPython = $doAll -or ($Phase -eq 'python')
$doVenv = $doAll -or ($Phase -eq 'venv')
$doDeps = $doAll -or ($Phase -eq 'deps')
$doFfmpeg = $doAll -or ($Phase -eq 'ffmpeg')
$doModels = $doAll -or ($Phase -eq 'models')
$doShortcut = $doAll -or ($Phase -eq 'shortcut')
$isLite = ($Profile -eq 'lite')
$reqFile = if ($isLite) { 'requirements-lite.txt' } else { 'requirements.txt' }

$configText = Get-Content -LiteralPath (Join-Path $root 'core\config.py') -Raw -Encoding UTF8
if ($configText -match 'APP_VERSION\s*=\s*["'']([^"'']+)["'']') { $appVersion = $Matches[1] } else { $appVersion = '1.41.0' }

function Write-Step([string]$msg) { Write-Host "`n[声鉴] $msg" -ForegroundColor Cyan }
function Write-Warn([string]$msg) { Write-Host "[声鉴] $msg" -ForegroundColor Yellow }
function Write-Ok([string]$msg) { Write-Host "[声鉴] $msg" -ForegroundColor Green }

# 运行可能失败的 python 探针并返回退出码：临时把 stderr 从终止错误降为普通输出，
# 避免全新 .venv 尚未装依赖时 “& $venvPy -c ... 2>$null” 触发 NativeCommandError 中断整个阶段
function Invoke-QuietProbe([string]$exe, [string[]]$probeArgs) {
    $savedEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $exe @probeArgs 2>$null | Out-Null
        return $LASTEXITCODE
    } catch {
        return 1
    } finally {
        $ErrorActionPreference = $savedEap
    }
}

function Get-IndexUrls {
    $list = @()
    if ($PipIndexUrl) { $list += $PipIndexUrl }
    foreach ($u in @(
        "https://pypi.tuna.tsinghua.edu.cn/simple",
        "https://mirrors.aliyun.com/pypi/simple",
        "https://pypi.mirrors.ustc.edu.cn/simple",
        "https://pypi.org/simple"
    )) {
        if ($list -notcontains $u) { $list += $u }
    }
    return $list
}

function Invoke-CurlDownload([string[]]$urls, [string]$outFile, [long]$minBytes, [int]$maxTimeSec = 900) {
    foreach ($u in $urls) {
        try {
            if (Test-Path -LiteralPath $outFile) { Remove-Item -LiteralPath $outFile -Force -ErrorAction SilentlyContinue }
            Write-Host "[声鉴] 下载：$u"
            if (Get-Command curl.exe -ErrorAction SilentlyContinue) {
                & curl.exe -L --fail --retry 3 --retry-delay 2 --connect-timeout 20 --max-time $maxTimeSec -o $outFile $u
                $code = $LASTEXITCODE
            } else {
                $old = $ProgressPreference
                $ProgressPreference = 'SilentlyContinue'
                try {
                    Invoke-WebRequest -Uri $u -OutFile $outFile -UseBasicParsing -TimeoutSec $maxTimeSec
                    $code = 0
                } catch {
                    $code = 1
                } finally {
                    $ProgressPreference = $old
                }
            }
            if ($code -eq 0 -and (Test-Path -LiteralPath $outFile)) {
                $len = (Get-Item -LiteralPath $outFile).Length
                if ($len -ge $minBytes) {
                    Write-Ok "下载完成（$([math]::Round($len / 1MB, 1)) MB）"
                    return $true
                }
                Write-Warn "文件过小（$len 字节），换下一个下载源..."
            } else {
                Write-Warn "下载失败（退出码 $code），换下一个下载源..."
            }
        } catch {
            Write-Warn "下载异常：$($_.Exception.Message)，换下一个下载源..."
        }
    }
    return $false
}

function Test-Python312Exe([string]$exe) {
    if (-not $exe) { return $false }
    if (-not (Test-Path -LiteralPath $exe)) { return $false }
    & $exe -c "import sys, struct, venv, ensurepip; assert sys.version_info[:2] == (3, 12) and struct.calcsize('P') == 8" 2>$null
    return ($LASTEXITCODE -eq 0)
}

function Test-Python312Kind([string]$kind) {
    if (-not $kind) { return $false }
    if ($kind.StartsWith('path:')) { return (Test-Python312Exe $kind.Substring(5)) }
    try {
        if ($kind -eq 'py') {
            $exeOut = & py -3.12 -c "import sys;print(sys.executable)" 2>$null | Select-Object -Last 1
        } else {
            $exeOut = & python -c "import sys;print(sys.executable)" 2>$null | Select-Object -Last 1
        }
        if ($LASTEXITCODE -ne 0) { return $false }
        $exe = ([string]$exeOut).Trim().Trim('"')
        return (Test-Python312Exe $exe)
    } catch { return $false }
}

function Get-Python312Kind {
    # v1.38：先查固定 64 位安装位置，再查 py/python；必须是 64 位且带 venv/ensurepip
    foreach ($cand in @((Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'), (Join-Path $env:ProgramFiles 'Python312\python.exe'))) {
        if (Test-Python312Exe $cand) { return "path:$cand" }
    }
    if (Test-Python312Kind 'py') { return 'py' }
    foreach ($cmd in @(Get-Command python -All -ErrorAction SilentlyContinue)) {
        if ($cmd -and $cmd.Source -and (Test-Python312Exe $cmd.Source)) {
            return "path:$($cmd.Source)"
        }
    }
    return $null
}

function Test-VenvHealthy {
    $vpy = Join-Path $root '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $vpy)) { return $false }
    try {
        $expect = [IO.Path]::GetFullPath((Join-Path $root '.venv')).TrimEnd('\')
        $out = & $vpy -c "import sys, struct, os; assert sys.version_info[:2] == (3, 12); assert struct.calcsize('P') == 8; print(os.path.abspath(sys.prefix))" 2>$null
        if ($LASTEXITCODE -ne 0) { return $false }
        $got = ([string]($out | Select-Object -Last 1)).Trim()
        if (-not $got) { return $false }
        $got = [IO.Path]::GetFullPath($got).TrimEnd('\')
        return ($got -ieq $expect)
    } catch { return $false }
}

function Remove-BrokenVenv {
    $venvDir = Join-Path $root '.venv'
    if (-not (Test-Path -LiteralPath $venvDir)) { return $true }
    try {
        $prefix = [IO.Path]::GetFullPath($venvDir).TrimEnd('\') + '\'
        Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | ForEach-Object {
            $exe = [string]$_.ExecutablePath
            if ($exe -and $exe.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) {
                try { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue } catch { }
            }
        }
    } catch { }
    Start-Sleep -Milliseconds 300
    for ($i = 0; $i -lt 3; $i++) {
        try {
            if (-not (Test-Path -LiteralPath $venvDir)) { return $true }
            Get-ChildItem -LiteralPath $venvDir -Recurse -Force -ErrorAction SilentlyContinue | ForEach-Object {
                if (-not $_.PSIsContainer) { try { $_.Attributes = 'Normal' } catch { } }
            }
            Remove-Item -LiteralPath $venvDir -Recurse -Force -ErrorAction Stop
            if (-not (Test-Path -LiteralPath $venvDir)) { return $true }
        } catch {
            Write-Warn "清理旧虚拟环境第 $($i + 1) 次未成功：$($_.Exception.Message)"
            Start-Sleep -Milliseconds 600
        }
    }
    return (-not (Test-Path -LiteralPath $venvDir))
}

function Test-FfmpegExe([string]$exe) {
    if (-not $exe -or -not (Test-Path -LiteralPath $exe)) { return $false }
    try {
        & $exe -version 2>$null | Out-Null
        return ($LASTEXITCODE -eq 0)
    } catch { return $false }
}

function Invoke-Pip([string[]]$pipArgs) {
    $common = @('--disable-pip-version-check', '--timeout', '60', '--retries', '3')
    foreach ($idx in (Get-IndexUrls)) {
        Write-Host "[声鉴] pip 源：$idx"
        & $venvPy -m pip @pipArgs @common -i $idx
        if ($LASTEXITCODE -eq 0) { return $true }
        Write-Warn "当前 pip 源失败，自动切换下一个源重试（已下载的缓存不会丢失）..."
    }
    return $false
}

function Invoke-UvDeps([string]$probeCode, [string]$requirementsFile) {
    # v1.37：优先用 uv 并行下载/安装依赖（多连接并发），任何一步失败都回退到 pip
    if (-not (Test-Path -LiteralPath $venvPy)) { return $false }
    $uvExe = $null
    $cmd = Get-Command uv -ErrorAction SilentlyContinue
    if ($cmd) { $uvExe = $cmd.Source }
    if (-not $uvExe) {
        $cand = Join-Path $root '.venv\Scripts\uv.exe'
        if (Test-Path -LiteralPath $cand) { $uvExe = $cand }
    }
    if (-not $uvExe) {
        Write-Step "准备并行依赖加速器 uv（约 20 MB，仅用于加速依赖下载）"
        $okUvPkg = Invoke-Pip @('install', '--prefer-binary', 'uv')
        if ($okUvPkg) {
            $cand = Join-Path $root '.venv\Scripts\uv.exe'
            if (Test-Path -LiteralPath $cand) { $uvExe = $cand }
        }
    }
    if (-not $uvExe) {
        Write-Warn "未获取到 uv，继续使用 pip 安装依赖"
        return $false
    }
    $uvCache = Join-Path $root 'data\.uv-cache'
    try { New-Item -ItemType Directory -Path $uvCache -Force | Out-Null } catch { }
    $env:UV_CONCURRENT_DOWNLOADS = '16'
    $env:UV_HTTP_TIMEOUT = '120'
    $env:UV_NO_PROGRESS = '1'
    if (Test-Path -LiteralPath $uvCache) { $env:UV_CACHE_DIR = $uvCache }
    foreach ($idx in (Get-IndexUrls)) {
        Write-Host "[声鉴] uv 并行下载源：$idx"
        & $uvExe pip install --python $venvPy --index-url $idx -r $requirementsFile
        if ($LASTEXITCODE -eq 0) {
            if ((Invoke-QuietProbe $venvPy @('-c', $probeCode)) -eq 0) { return $true }
            Write-Warn "uv 安装后导入自检未通过，切换回 pip 修复..."
            return $false
        }
        Write-Warn "当前 uv 源失败，自动切换下一个源重试（已下载的缓存不会丢失）..."
    }
    return $false
}

function Build-VoiceTraceLauncher {
    if ($SkipLauncher) { return $false }
    $csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    if (-not (Test-Path -LiteralPath $csc)) { Write-Warn "未找到系统 C# 编译器，跳过启动器编译（不影响使用）"; return $false }
    $srcPath = Join-Path $root 'scripts\portable_launcher.cs'
    $floatPath = Join-Path $root 'scripts\float_window.cs'
    $wvCore = Join-Path $root 'scripts\float_host\Microsoft.Web.WebView2.Core.dll'
    $wvForms = Join-Path $root 'scripts\float_host\Microsoft.Web.WebView2.WinForms.dll'
    $iconPath = Join-Path $root 'scripts\portable_icon.ico'
    if (-not (Test-Path -LiteralPath $srcPath)) { return $false }
    if (-not (Test-Path -LiteralPath $floatPath) -or -not (Test-Path -LiteralPath $wvCore) -or -not (Test-Path -LiteralPath $wvForms)) {
        Write-Warn "缺少悬浮窗宿主文件（scripts\float_window.cs 或 scripts\float_host），跳过启动器编译（不影响核心功能）"
        return $false
    }
    $exe = Join-Path $root '声鉴VoiceTrace.exe'
    $sid = [guid]::NewGuid().ToString('N')
    $tmp = Join-Path $env:TEMP ('voicetrace_launcher_' + $sid + '.cs')
    $tmpFloat = Join-Path $env:TEMP ('voicetrace_float_' + $sid + '.cs')
    $bom = New-Object System.Text.UTF8Encoding($true)
    try {
        $src = (Get-Content -LiteralPath $srcPath -Raw -Encoding UTF8).Replace('{{APP_VERSION}}', $appVersion)
        [IO.File]::WriteAllText($tmp, $src, $bom)
        $floatSrc = Get-Content -LiteralPath $floatPath -Raw -Encoding UTF8
        [IO.File]::WriteAllText($tmpFloat, $floatSrc, $bom)
        $cscArgs = @('/nologo', '/target:winexe', '/platform:anycpu', '/optimize+', '/codepage:65001', "/out:$exe")
        if (Test-Path -LiteralPath $iconPath) { $cscArgs += "/win32icon:$iconPath" }
        $cscArgs += @('/r:System.dll', '/r:System.Core.dll', '/r:System.Drawing.dll', '/r:System.Windows.Forms.dll', '/r:System.Management.dll', "/r:$wvCore", "/r:$wvForms", $tmp, $tmpFloat)
        & $csc @cscArgs 2>&1 | Out-Null
        if ($LASTEXITCODE -eq 0 -and (Test-Path -LiteralPath $exe)) {
            Write-Ok "已生成启动器：声鉴VoiceTrace.exe"
            return $true
        }
        Write-Warn "启动器编译失败，将改用 启动声鉴.bat（不影响核心功能）"
        return $false
    } catch {
        Write-Warn "启动器编译异常：$($_.Exception.Message)"
        return $false
    } finally {
        Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $tmpFloat -Force -ErrorAction SilentlyContinue
    }
}

function New-DesktopShortcut {
    try {
        $desktop = [Environment]::GetFolderPath('Desktop')
        $lnk = Join-Path $desktop '声鉴 VoiceTrace.lnk'
        $ws = New-Object -ComObject WScript.Shell
        $sc = $ws.CreateShortcut($lnk)
        $launcherExe = Join-Path $root '声鉴VoiceTrace.exe'
        if (Test-Path -LiteralPath $launcherExe) {
            $sc.TargetPath = $launcherExe
        } else {
            $sc.TargetPath = Join-Path $root $LauncherName
        }
        $sc.WorkingDirectory = $root
        $iconPath = Join-Path $root 'static\assets\favicon.ico'
        if (Test-Path -LiteralPath $iconPath) { $sc.IconLocation = $iconPath }
        else { $sc.IconLocation = "$env:SystemRoot\System32\shell32.dll,138" }
        $sc.Description = '声鉴 VoiceTrace — AI 假唱 / 修音 / 画面取证'
        $sc.Save()
        Write-Ok "已创建桌面快捷方式：声鉴 VoiceTrace"
        return $true
    } catch {
        Write-Warn "创建桌面快捷方式失败（不影响使用）：$($_.Exception.Message)"
        return $false
    }
}

if ($doPython) {
Write-Step "检查 Python 3.12"
$bootKind = Get-Python312Kind
if (-not $CheckOnly -and -not $bootKind -and (-not (Test-Path -LiteralPath $venvPy) -or -not (Test-VenvHealthy))) {
    Write-Step "未找到可用的 Python 3.12（64 位），自动安装（从国内镜像下载约 25 MB）"
    $pyInstaller = Join-Path $env:TEMP 'python-3.12.10-amd64.exe'
    $pyUrls = @(
        'https://mirrors.huaweicloud.com/python/3.12.10/python-3.12.10-amd64.exe',
        'https://registry.npmmirror.com/-/binary/python/3.12.10/python-3.12.10-amd64.exe',
        'https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe'
    )
    $downloaded = $false
    foreach ($u in $pyUrls) {
        if (Invoke-CurlDownload @($u) $pyInstaller 20000000 600) {
            try {
                $sig = Get-AuthenticodeSignature -LiteralPath $pyInstaller
                if ($sig.Status -ne 'Valid') {
                    Write-Warn "Python 安装包数字签名校验未通过（$($sig.Status)），丢弃并换下一个源"
                    Remove-Item -LiteralPath $pyInstaller -Force -ErrorAction SilentlyContinue
                    continue
                }
            } catch {
                Write-Warn "无法校验安装包签名，继续尝试安装"
            }
            $downloaded = $true
            break
        }
    }
    if ($downloaded) {
        Write-Host "[声鉴] 正在静默安装 Python 3.12.10（约 1–2 分钟）..."
        $pyAttempts = @(
            @('/quiet', 'InstallAllUsers=0', 'PrependPath=1', 'Include_pip=1', 'Include_test=0'),
            @('/repair', '/quiet', 'InstallAllUsers=0')
        )
        foreach ($pyArgs in $pyAttempts) {
            try {
                Start-Process -FilePath $pyInstaller -ArgumentList $pyArgs -Wait | Out-Null
            } catch {
                Write-Warn "Python 安装程序执行异常：$($_.Exception.Message)"
            }
            $bootKind = Get-Python312Kind
            if ($bootKind) { break }
            Write-Warn "Python 3.12 静默安装后仍不可用，自动尝试修复安装..."
            Start-Sleep -Seconds 1
        }
        Remove-Item -LiteralPath $pyInstaller -Force -ErrorAction SilentlyContinue
        $bootKind = Get-Python312Kind
    }
    if (-not $bootKind -and (Get-Command winget -ErrorAction SilentlyContinue)) {
        Write-Step "改用 winget 安装 Python 3.12"
        try {
            & winget install -e --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements 2>$null | Out-Null
        } catch { }
        $bootKind = Get-Python312Kind
    }
    if (-not $bootKind -and -not $CheckOnly) {
        Write-Host "[声鉴] 自动安装 Python 3.12 未成功。请手动安装 Python 3.12（64 位，勾选 Add python.exe to PATH）后重新双击一键安装：https://www.python.org/downloads/windows/" -ForegroundColor Red
        exit 1
    }
    if ($bootKind) { Write-Ok "Python 3.12 已安装" }
}
}  # end doPython

if ($CheckOnly) {
    if (-not $doPython) { $bootKind = Get-Python312Kind }
    if (-not (Test-Path -LiteralPath $venvPy) -and -not $bootKind) {
        Write-Host "[声鉴] 未找到 Python 3.12。双击「一键安装并启动.bat」可自动安装。" -ForegroundColor Red
        exit 1
    }
}

if ($doVenv) {
    if (Test-VenvHealthy) {
        Write-Host "[声鉴] 虚拟环境 .venv 已就绪" -ForegroundColor Green
    } elseif ($CheckOnly) {
        Write-Warn "虚拟环境 .venv 缺失、损坏或来自其它目录"
        $ok = $false
    } else {
        if (Test-Path -LiteralPath $venvPy) {
            Write-Warn "检测到已有 .venv 损坏、来自其它目录或 Python 版本/位数不符，自动删除并重建..."
        }
        if (-not (Remove-BrokenVenv)) { throw "无法清理损坏的旧 .venv；请关闭占用程序后重试" }
        $bootKind = Get-Python312Kind
        if (-not $bootKind) { throw "未找到 Python 3.12（64 位），无法创建 .venv。请先完成 python 阶段。" }
        $venvOk = $false
        for ($attempt = 1; $attempt -le 2; $attempt++) {
            Write-Step "创建虚拟环境 .venv（第 $attempt 次）"
            if ($bootKind -eq 'py') { & py -3.12 -m venv .venv }
            elseif ($bootKind -eq 'python') { & python -m venv .venv }
            else { $bootExe = $bootKind.Substring(5); & $bootExe -m venv .venv }
            if ($LASTEXITCODE -eq 0 -and (Test-VenvHealthy)) { $venvOk = $true; break }
            Write-Warn "创建虚拟环境失败（退出码 $LASTEXITCODE），自动清理半成品后重试..."
            Remove-BrokenVenv | Out-Null
            Start-Sleep -Seconds 1
        }
        if (-not $venvOk) { throw "创建 .venv 失败（已自动清理并重试 2 次）。请检查杀毒软件是否拦截 python.exe，或点击重试。" }
        Write-Host "[声鉴] 虚拟环境 .venv 已创建并通过 64 位 Python 3.12 校验" -ForegroundColor Green
    }
}

if ($doDeps) {
if ($isLite) {
    $depProbe = "import torch, torchaudio, transformers, huggingface_hub, safetensors, fastapi, uvicorn, soundfile, imageio_ffmpeg, websockets, numpy, requests, demucs, scipy; print('torch=' + torch.__version__)"
} else {
    $depProbe = "import torch, fastapi, uvicorn, transformers, librosa, soundfile, demucs, torchcrepe, timm, sentence_transformers, imageio_ffmpeg"
}
$depsReady = $false
if (Test-Path -LiteralPath $venvPy) {
    if ((Invoke-QuietProbe $venvPy @('-c', $depProbe)) -eq 0) { $depsReady = $true }
}
if ((Test-Path -LiteralPath $venvPy) -and -not $CheckOnly) {
    if ((Invoke-QuietProbe $venvPy @('-m', 'pip', '--version')) -ne 0) {
        Write-Warn "虚拟环境缺少可用的 pip，自动执行 ensurepip 修复..."
        if ((Invoke-QuietProbe $venvPy @('-m', 'ensurepip', '--upgrade')) -ne 0) { throw "虚拟环境缺少 pip 且 ensurepip 修复失败；点击重试会自动重建 .venv" }
    }
}

if ($CheckOnly -and -not $depsReady) {
    Write-Warn "Python 依赖尚未安装完整（运行「一键安装并启动.bat」可自动补齐）"
    $ok = $false
}

if (-not $CheckOnly -and -not (Test-Path -LiteralPath $venvPy)) { throw "缺少 .venv，无法安装依赖（请先完成 venv 阶段）" }
if (-not $SkipDeps -and -not $CheckOnly -and (-not $depsReady -or $ForceDeps)) {
    if (-not (Test-Path -LiteralPath $venvPy)) { throw "缺少 .venv，无法安装依赖" }
    $env:PIP_DISABLE_PIP_VERSION_CHECK = '1'
    $usedUv = $false
    Write-Step "并行安装 Python 依赖（优先 uv 多连接并发，失败自动回退 pip）"
    try { $usedUv = Invoke-UvDeps $depProbe $reqFile } catch { Write-Warn "uv 加速异常：$($_.Exception.Message)，回退 pip"; $usedUv = $false }
    if (-not $usedUv) {
        Write-Step "安装 Python 依赖（首次约 3–8 分钟，取决于网速；大文件会自动重试）"
        Invoke-Pip @('install', '--upgrade', 'pip') | Out-Null
        if (-not (Invoke-Pip @('install', '--prefer-binary', '-r', $reqFile))) {
            throw "pip install -r $reqFile 失败（已尝试所有 PyPI 镜像）"
        }
    } else {
        Write-Host "[声鉴] Python 依赖（uv 并行下载/安装）已完成并通过导入自检" -ForegroundColor Green
    }
    if (-not $isLite -and -not (Test-Path -LiteralPath (Join-Path $root 'tools\mp_libs\mediapipe'))) {
        Write-Step "安装 MediaPipe 1.5.0 到 tools\mp_libs（声画一致性模块使用）"
        if (-not (Invoke-Pip @('install', '--prefer-binary', '--target', 'tools\mp_libs', 'mediapipe==1.5.0'))) {
            throw "MediaPipe 安装失败（已尝试所有 PyPI 镜像）"
        }
    }
    if ((Invoke-QuietProbe $venvPy @('-c', $depProbe)) -ne 0) { throw "依赖安装后自检仍失败，请查看上方 pip 输出" }
} elseif ($depsReady -and -not $CheckOnly) {
    Write-Host "[声鉴] Python 依赖已就绪，跳过重复安装" -ForegroundColor Green
}
}  # end doDeps

if ($doFfmpeg) {
Write-Step "检查 FFmpeg"
$ffmpegExe = Join-Path $root 'tools\ffmpeg\bin\ffmpeg.exe'
$ffmpegReady = $false
if (Test-Path -LiteralPath $ffmpegExe) {
    if (Test-FfmpegExe $ffmpegExe) {
        $ffmpegReady = $true
    } else {
        Write-Warn "检测到损坏的 FFmpeg（无法运行），自动删除并重新准备..."
        Remove-Item -LiteralPath $ffmpegExe -Force -ErrorAction SilentlyContinue
    }
}
if (-not $ffmpegReady -and -not $CheckOnly) {
    # 优先复用 pip 依赖 imageio-ffmpeg 自带的静态 ffmpeg，彻底去掉 gyan.dev 单点下载
    $ffCandidates = @()
    $ffBinDir = Join-Path $root '.venv\Lib\site-packages\imageio_ffmpeg\binaries'
    if (Test-Path -LiteralPath $ffBinDir) {
        $ffCandidates = @(Get-ChildItem -LiteralPath $ffBinDir -Filter 'ffmpeg-*.exe' -ErrorAction SilentlyContinue | Sort-Object Length -Descending)
    }
    if ($ffCandidates.Count -gt 0) {
        New-Item -ItemType Directory -Path (Split-Path -Parent $ffmpegExe) -Force | Out-Null
        Copy-Item -LiteralPath $ffCandidates[0].FullName -Destination $ffmpegExe -Force
        $ffmpegReady = Test-FfmpegExe $ffmpegExe
        if ($ffmpegReady) { Write-Ok "已复用依赖内置 FFmpeg：$($ffCandidates[0].Name)" }
        else { Write-Warn "依赖内置的 FFmpeg 也无法运行，已删除并改用网络下载"; Remove-Item -LiteralPath $ffmpegExe -Force -ErrorAction SilentlyContinue }
    }
}
if (-not $ffmpegReady -and -not $CheckOnly) {
    Write-Step "下载 FFmpeg（约 90 MB，多源回退）"
    $zip = Join-Path $env:TEMP 'voicetrace-ffmpeg.zip'
    $tmp = Join-Path $env:TEMP ('voicetrace-ffmpeg-' + [guid]::NewGuid().ToString('N'))
    $ffUrls = @(
        $FfmpegZipUrl,
        'https://github.com/GyanD/codexffmpeg/releases/download/7.1.1/ffmpeg-7.1.1-essentials_build.zip',
        'https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip'
    ) | Select-Object -Unique
    if (Invoke-CurlDownload $ffUrls $zip 30000000 600) {
        New-Item -ItemType Directory -Path $tmp -Force | Out-Null
        try {
            Expand-Archive -LiteralPath $zip -DestinationPath $tmp -Force
            $found = Get-ChildItem -LiteralPath $tmp -Recurse -Filter 'ffmpeg.exe' | Select-Object -First 1
            if ($found) {
                New-Item -ItemType Directory -Path (Split-Path -Parent $ffmpegExe) -Force | Out-Null
                Copy-Item -LiteralPath $found.FullName -Destination $ffmpegExe -Force
                $ffmpegReady = Test-FfmpegExe $ffmpegExe
                if (-not $ffmpegReady) {
                    Write-Warn "下载的 FFmpeg 无法运行，自动删除"
                    Remove-Item -LiteralPath $ffmpegExe -Force -ErrorAction SilentlyContinue
                }
            }
        } finally {
            Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
            Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue
        }
    }
}
if ($ffmpegReady) {
    Write-Host "[声鉴] FFmpeg 已就绪并通过运行校验" -ForegroundColor Green
} elseif ($CheckOnly) {
    Write-Warn "未找到可用的 FFmpeg（tools\ffmpeg\bin\ffmpeg.exe 或 PATH）"
    $ok = $false
} else {
    throw "FFmpeg 安装失败（已自动尝试依赖内置版本与多个镜像）；点击重试会自动重新准备，或手动放置 ffmpeg.exe 到 tools\ffmpeg\bin\ffmpeg.exe"
}
}  # end doFfmpeg

if ($doModels -and -not $SkipModels) {
    if (-not (Test-Path -LiteralPath $venvPy)) { throw "缺少 .venv，无法下载模型（请先完成 venv / deps 阶段）" }
    $modelArgs = @()
    if ($ModelGroups -and $ModelGroups.Count -gt 0) { $modelArgs = @($ModelGroups) }
    $groupLabel = if ($modelArgs.Count -gt 0) { ($modelArgs -join ",") } else { "全部" }
    Write-Step ($(if ($CheckOnly) { "检查模型文件（$groupLabel）" } else { "下载模型文件（$groupLabel；自动探测镜像 + 分块断点续传）" }))
    if ($CheckOnly) {
        & $venvPy -u scripts\setup_models.py @modelArgs --check
        if ($LASTEXITCODE -ne 0) { $ok = $false }
    } else {
        & $venvPy -u scripts\setup_models.py @modelArgs
        if ($LASTEXITCODE -ne 0) {
            Write-Warn "模型下载尚有失败项，正在做本地核对并准备重试..."
            & $venvPy -u scripts\setup_models.py @modelArgs --check
            if ($LASTEXITCODE -ne 0) { $ok = $false }
            else { $ok = $true }
        }
    }
}

if ($doAll) {
    Write-Step "检查 GPU"
    if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
        $gpuLine = & nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader 2>$null
        $gpuLine | ForEach-Object { Write-Host "[声鉴] $_" }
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
}

if ($doAll -and -not $CheckOnly) {
    Write-Step "生成桌面启动器"
    $hasExe = Build-VoiceTraceLauncher
    if ($CreateShortcut) {
        $null = New-DesktopShortcut
    }
} elseif ($Phase -eq 'shortcut' -and $CreateShortcut) {
    Write-Step "创建桌面快捷方式"
    $null = New-DesktopShortcut
}

Write-Host ""
if ($CheckOnly) {
    if ($ok) { Write-Host "[声鉴] 环境检查通过，可以运行 $LauncherName（或 声鉴VoiceTrace.exe）" -ForegroundColor Green; exit 0 }
    Write-Host "[声鉴] 环境检查发现缺失项，请按上面提示补齐" -ForegroundColor Red; exit 1
}
if (-not $doAll) {
    if ($ok) { Write-Host "[声鉴] 阶段 [$Phase] 完成" -ForegroundColor Green; exit 0 }
    Write-Host "[声鉴] 阶段 [$Phase] 未完成，请查看上方日志" -ForegroundColor Red; exit 1
}
if ($ok) {
    Write-Host "[声鉴] 安装完成。双击桌面「声鉴 VoiceTrace」或目录里的 声鉴VoiceTrace.exe 即可使用。" -ForegroundColor Green
    exit 0
}
Write-Warn "依赖检查完成但模型下载仍有失败项；重新运行本脚本即可续传缺失文件（不会重复下载已完成分块）。"
exit 1