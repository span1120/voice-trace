# 停止本机 8765 端口上的声鉴 VoiceTrace 服务（仅结束监听该端口的进程）。
$port = 8765
if ($env:VOICETRACE_PORT -match '^\d+$') { $port = [int]$env:VOICETRACE_PORT }
$conn = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
if (-not $conn) {
    Write-Host "[VoiceTrace] Nothing is listening on port $port."
    exit 0
}
$conn | Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object {
    try {
        Stop-Process -Id $_ -Force -ErrorAction Stop
        Write-Host "[VoiceTrace] Stopped process $_ (port $port)."
    } catch {
        Write-Host "[VoiceTrace] Could not stop process $_ : $($_.Exception.Message)"
    }
}