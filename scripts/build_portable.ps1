#requires -Version 5.1
<#
.SYNOPSIS
  构建声鉴 VoiceTrace Windows 绿色便携版（双击 exe 即用的完整文件夹）。
.DESCRIPTION
  把本机已验证的 .venv 运行库、独立 Python 3.12、模型权重、FFmpeg、MediaPipe 库与项目源码
  封装到 dist\声鉴VoiceTrace-v1.4.1-便携版（目录名沿用旧版以兼容桌面快捷方式；版本号自动读取 core\config.py 的 APP_VERSION）；目标电脑不需要安装 Python / pip / 模型，也不需要联网。
  不包含 data\jobs 历史任务、data 日志和 .cache\uv 缓存；排除 site-packages 中 pip/uv 升级残留的 ~orch 目录。
.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build_portable.ps1
#>
param(
    [string]$OutDir = '',
    [switch]$Force
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$configText = Get-Content -LiteralPath (Join-Path $root 'core\config.py') -Raw -Encoding UTF8
if ($configText -notmatch 'APP_VERSION\s*=\s*["'']([^"'']+)["'']') { throw '无法从 core\config.py 解析 APP_VERSION' }
$appVersion = $Matches[1]
Write-Host "声鉴 VoiceTrace 便携版构建：版本号 $appVersion"

if (-not $OutDir) { $OutDir = Join-Path $root 'dist\声鉴VoiceTrace-v1.4.1-便携版' }
$outFull = [IO.Path]::GetFullPath($OutDir)
$distRoot = [IO.Path]::GetFullPath((Join-Path $root 'dist'))
if (-not $outFull.StartsWith($distRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
    throw "输出目录必须位于项目的 dist 目录内：$outFull"
}
if (Test-Path -LiteralPath $outFull) {
    if (-not $Force) { throw "输出目录已存在：$outFull。确认要重建时加 -Force。" }
    Remove-Item -LiteralPath $outFull -Recurse -Force
}
New-Item -ItemType Directory -Path $outFull -Force | Out-Null

function Invoke-Robo([string]$Src, [string]$Dst, [string[]]$Extra = @()) {
    if (-not (Test-Path -LiteralPath $Src)) { throw "缺少源文件/目录：$Src" }
    $rcArgs = @($Src, $Dst, '/E', '/NFL', '/NDL', '/NJH', '/NJS', '/NP', '/MT:16') + $Extra
    & robocopy @rcArgs | Out-Null
    $code = $LASTEXITCODE
    if ($code -ge 8) { throw "robocopy 失败（$code）：$Src -> $Dst" }
}

Write-Host '[1/7] 复制项目源码、模型、FFmpeg、MediaPipe 与 Demucs 离线缓存…'
Copy-Item -LiteralPath (Join-Path $root 'app.py') -Destination $outFull
foreach ($f in 'VERSION', 'LICENSE', 'THIRD_PARTY_NOTICES.md', 'MODELS.md', 'README.md') {
    if (Test-Path -LiteralPath (Join-Path $root $f)) { Copy-Item -LiteralPath (Join-Path $root $f) -Destination $outFull }
}
Invoke-Robo (Join-Path $root 'core') (Join-Path $outFull 'core') @('/XD', '__pycache__')
Invoke-Robo (Join-Path $root 'static') (Join-Path $outFull 'static')
Invoke-Robo (Join-Path $root 'models') (Join-Path $outFull 'models')
Invoke-Robo (Join-Path $root 'tools\ffmpeg') (Join-Path $outFull 'tools\ffmpeg')
Invoke-Robo (Join-Path $root 'tools\mp_libs') (Join-Path $outFull 'tools\mp_libs') @('/XD', '__pycache__')
Invoke-Robo (Join-Path $root '.cache\demucs_repo') (Join-Path $outFull '.cache\demucs_repo')
if (Test-Path -LiteralPath (Join-Path $root '.cache\sofia_src')) {
    Invoke-Robo (Join-Path $root '.cache\sofia_src') (Join-Path $outFull '.cache\sofia_src')
}
Invoke-Robo (Join-Path $root 'data\demos') (Join-Path $outFull 'data\demos')
Invoke-Robo (Join-Path $root 'scripts\float_host') (Join-Path $outFull 'scripts\float_host')
New-Item -ItemType Directory -Path (Join-Path $outFull 'data\jobs') -Force | Out-Null
New-Item -ItemType Directory -Path (Join-Path $outFull '.cache\hf') -Force | Out-Null
New-Item -ItemType Directory -Path (Join-Path $outFull '.cache\torch') -Force | Out-Null

Write-Host '[2/7] 复制独立 Python 3.12 运行时（来自 .venv 的 home，不依赖本机 Python）…'
$cfg = Get-Content -LiteralPath (Join-Path $root '.venv\pyvenv.cfg') -Encoding UTF8
$homeLine = $cfg | Where-Object { $_ -match '^\s*home\s*=' } | Select-Object -First 1
if (-not $homeLine) { throw '无法从 .venv\pyvenv.cfg 读取 home（基础 Python 路径）' }
$basePython = ($homeLine -replace '^\s*home\s*=\s*', '').Trim()
if (-not (Test-Path -LiteralPath (Join-Path $basePython 'python.exe'))) { throw "基础 Python 不存在：$basePython" }
$pyDst = Join-Path $outFull 'runtime\python'
Invoke-Robo $basePython $pyDst

Write-Host '[3/7] 复制 site-packages（排除 ~orch 升级残留目录）…'
$sp = Join-Path $root '.venv\Lib\site-packages'
$tilde = @(Get-ChildItem -LiteralPath $sp -Directory -Force | Where-Object { $_.Name -like '~*' } | ForEach-Object { $_.Name })
$spDst = Join-Path $pyDst 'Lib\site-packages'
New-Item -ItemType Directory -Path $spDst -Force | Out-Null
$extra = @()
if ($tilde.Count -gt 0) { $extra = @('/XD') + $tilde }
Invoke-Robo $sp $spDst $extra

Write-Host '[4/7] 写入使用说明…'
$readme = (Get-Content -LiteralPath (Join-Path $root 'scripts\portable_readme.txt') -Raw -Encoding UTF8).Replace('{{APP_VERSION}}', $appVersion)
$utf8Bom = New-Object System.Text.UTF8Encoding($true)
[IO.File]::WriteAllText((Join-Path $outFull '使用说明.txt'), $readme, $utf8Bom)

Write-Host '[5/7] 编译便携版启动器 声鉴VoiceTrace.exe…'
$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $csc)) { throw "未找到 C# 编译器：$csc" }
$exe = Join-Path $outFull '声鉴VoiceTrace.exe'
$launcherTmp = Join-Path ([IO.Path]::GetTempPath()) ("VoiceTracePortableLauncher_{0}.cs" -f $PID)
$floatTmp = Join-Path ([IO.Path]::GetTempPath()) ("VoiceTraceFloatWindow_{0}.cs" -f $PID)
try {
    $launcherSrc = (Get-Content -LiteralPath (Join-Path $root 'scripts\portable_launcher.cs') -Raw -Encoding UTF8).Replace('{{APP_VERSION}}', $appVersion)
    [IO.File]::WriteAllText($launcherTmp, $launcherSrc, $utf8Bom)
    $floatSrc = Get-Content -LiteralPath (Join-Path $root 'scripts\float_window.cs') -Raw -Encoding UTF8
    [IO.File]::WriteAllText($floatTmp, $floatSrc, $utf8Bom)
    $wvCore = Join-Path $root 'scripts\float_host\Microsoft.Web.WebView2.Core.dll'
    $wvForms = Join-Path $root 'scripts\float_host\Microsoft.Web.WebView2.WinForms.dll'
    & $csc /nologo /target:winexe /platform:anycpu /optimize+ /codepage:65001 "/out:$exe" "/win32icon:$(Join-Path $root 'scripts\portable_icon.ico')" /r:System.dll /r:System.Core.dll /r:System.Drawing.dll /r:System.Windows.Forms.dll /r:System.Management.dll "/r:$wvCore" "/r:$wvForms" $launcherTmp $floatTmp
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $exe)) { throw '启动器编译失败' }
} finally {
    if (Test-Path -LiteralPath $launcherTmp) { Remove-Item -LiteralPath $launcherTmp -Force -ErrorAction SilentlyContinue }
    if (Test-Path -LiteralPath $floatTmp) { Remove-Item -LiteralPath $floatTmp -Force -ErrorAction SilentlyContinue }
}

Write-Host '[6/7] 写入版本标记并核对关键文件…'
$meta = [ordered]@{
    name = '声鉴 VoiceTrace'
    version = $appVersion
    edition = 'portable'
    built_at = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
    python = '3.12'
    entry = '声鉴VoiceTrace.exe'
}
$meta | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $outFull 'portable.json') -Encoding UTF8
$required = @(
    '声鉴VoiceTrace.exe', 'portable.json', '使用说明.txt',
    'scripts\float_host\Microsoft.Web.WebView2.Core.dll', 'scripts\float_host\Microsoft.Web.WebView2.WinForms.dll', 'scripts\float_host\WebView2Loader.dll',
    'static\float.html', 'static\float.css', 'static\float.js',
    'runtime\python\python.exe', 'runtime\python\Lib\site-packages\torch\__init__.py',
    'runtime\python\Lib\site-packages\fastapi\__init__.py', 'runtime\python\Lib\site-packages\uvicorn\__init__.py',
    'core\config.py', 'core\av_sync.py', 'core\updater.py', 'VERSION', 'static\index.html', 'static\app.js',
    'models\AASIST4\model.safetensors', 'models\Spectra-AASIST3\model.safetensors',
    'models\Smaug-AI-Image-Detector\model.safetensors', 'models\mediapipe\face_landmarker.task',
    'tools\ffmpeg\bin\ffmpeg.exe', 'data\demos\demos.json'
)
foreach ($rel in $required) {
    if (-not (Test-Path -LiteralPath (Join-Path $outFull $rel))) { throw "便携版缺少关键文件：$rel" }
}

Write-Host '[7/7] 统计体积…'
$total = (Get-ChildItem -LiteralPath $outFull -Recurse -File | Measure-Object Length -Sum).Sum
Write-Host ("便携版目录：{0}" -f $outFull)
Write-Host ("总大小：{0:N2} GB（{1:N0} 个文件）" -f ($total / 1GB), (Get-ChildItem -LiteralPath $outFull -Recurse -File | Measure-Object).Count)
Write-Host '构建完成。测试：先关闭占用 8765 的程序，再双击 声鉴VoiceTrace.exe。'