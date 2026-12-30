# Build VoiceTrace-Setup.exe (lightweight EXE installer + launcher, .NET Framework 4 WinForms)
# Usage: pwsh -NoProfile -ExecutionPolicy Bypass -File scripts/build_setup_client.ps1 [-SkipDetect]
param(
    [switch]$SkipDetect
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$dist = Join-Path $root 'dist'
$outExe = Join-Path $dist 'VoiceTrace-Setup.exe'
$configPath = Join-Path $root 'core\config.py'
$configText = [IO.File]::ReadAllText($configPath, [Text.Encoding]::UTF8)
$m = [regex]::Match($configText, 'APP_VERSION\s*=\s*"([0-9]+\.[0-9]+\.[0-9]+)"')
if (-not $m.Success) { throw 'Cannot read APP_VERSION from core/config.py' }
$version = $m.Groups[1].Value
Write-Host "Building VoiceTrace-Setup.exe for v$version"

$srcFiles = @('setup_client.cs', 'setup_doctor.cs', 'setup_client_ui.cs', 'client_launcher.cs', 'float_window.cs')
$buildDir = Join-Path $env:TEMP ("voicetrace_setup_build_" + [Guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Force -Path $buildDir | Out-Null
if (-not (Test-Path $dist)) { New-Item -ItemType Directory -Force -Path $dist | Out-Null }

try {
    $sources = @()
    foreach ($f in $srcFiles) {
        $srcPath = Join-Path $PSScriptRoot $f
        if (-not (Test-Path $srcPath)) { throw "Missing source: $srcPath" }
        $text = [IO.File]::ReadAllText($srcPath, [Text.Encoding]::UTF8)
        if ($f -eq 'setup_client.cs') {
            $text = $text.Replace('{{APP_VERSION}}', $version)
        }
        if ($f -eq 'client_launcher.cs') {
            $text = [regex]::Replace($text, 'return "\d+\.\d+\.\d+";', ('return "' + $version + '";'))
        }
        $dst = Join-Path $buildDir $f
        [IO.File]::WriteAllText($dst, $text, (New-Object System.Text.UTF8Encoding($true)))
        $sources += $dst
    }
    $icon = Join-Path $PSScriptRoot 'portable_icon.ico'
    $wvCore = Join-Path $PSScriptRoot 'float_host\Microsoft.Web.WebView2.Core.dll'
    $wvForms = Join-Path $PSScriptRoot 'float_host\Microsoft.Web.WebView2.WinForms.dll'
    if (-not (Test-Path -LiteralPath $wvCore) -or -not (Test-Path -LiteralPath $wvForms)) {
        throw 'Missing WebView2 assemblies under scripts\float_host (Core / WinForms / WebView2Loader.dll)'
    }
    $csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    if (-not (Test-Path $csc)) { $csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework\v4.0.30319\csc.exe' }
    if (-not (Test-Path $csc)) { throw 'csc.exe not found (.NET Framework 4 required on build machine)' }

    $argsList = @(
        '/nologo', '/target:winexe', '/platform:anycpu', '/optimize+', '/codepage:65001',
        '/main:VoiceTraceSetup.Program',
        ('/win32icon:' + $icon),
        ('/out:' + $outExe),
        '/reference:System.dll',
        '/reference:System.Core.dll',
        '/reference:System.Drawing.dll',
        '/reference:System.Windows.Forms.dll',
        '/reference:System.Management.dll',
        '/reference:System.IO.Compression.dll',
        '/reference:System.IO.Compression.FileSystem.dll',
        ('/reference:' + $wvCore),
        ('/reference:' + $wvForms)
    ) + $sources
    $compileOut = & $csc @argsList 2>&1
    if ($LASTEXITCODE -ne 0) {
        $compileOut | ForEach-Object { Write-Host $_ }
        throw "csc compile failed with exit code $LASTEXITCODE"
    }
    if ($compileOut) { $compileOut | ForEach-Object { Write-Host $_ } }
    if (-not (Test-Path $outExe)) { throw 'Build finished but exe not found' }

    $fi = Get-Item $outExe
    $hash = (Get-FileHash -Algorithm SHA256 -Path $outExe).Hash.ToLowerInvariant()
    $sidecar = $outExe + '.sha256'
    [IO.File]::WriteAllText($sidecar, ($hash + '  VoiceTrace-Setup.exe' + "`n"), [Text.Encoding]::ASCII)
    Write-Host ("Built: {0} ({1:N0} bytes, {2:N1} KB)" -f $outExe, $fi.Length, ($fi.Length / 1KB))
    Write-Host ("SHA256: {0}" -f $hash)

    if (-not $SkipDetect) {
        $report = Join-Path $buildDir 'detect_report.txt'
        $p = Start-Process -FilePath $outExe -ArgumentList @('--detect', '--report', $report) -Wait -PassThru -WindowStyle Hidden
        if ($p.ExitCode -ne 0) { throw "Detect smoke test failed with exit code $($p.ExitCode)" }
        if (-not (Test-Path $report)) { throw 'Detect smoke test did not write report' }
        Write-Host '--- detect smoke report ---'
        Get-Content -Path $report -Encoding UTF8 | ForEach-Object { Write-Host $_ }
        Write-Host '--- end detect report ---'
    }
}
finally {
    try { Remove-Item -Recurse -Force -Path $buildDir -ErrorAction SilentlyContinue } catch { }
}