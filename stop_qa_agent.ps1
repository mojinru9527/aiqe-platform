$ErrorActionPreference = "SilentlyContinue"
foreach ($port in 8000, 5173) {
    $conns = Get-NetTCPConnection -LocalPort $port -State Listen
    foreach ($c in $conns) {
        if ($c.OwningProcess -gt 0) {
            Stop-Process -Id $c.OwningProcess -Force
            Write-Host "Stopped PID $($c.OwningProcess) on port $port"
        }
    }
}
