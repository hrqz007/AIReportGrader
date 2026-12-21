$ErrorActionPreference = "Stop"
$Root = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$Server = Join-Path $Root "scripts\run_server.py"
$Python = Join-Path $Root "runtime\python\python.exe"
$VenvPython = Join-Path $Root "backend\.venv\Scripts\python.exe"

# Only stop a server whose executable and entry script belong to this copy.
$Servers = @(Get-CimInstance Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe'" |
    Where-Object {
        ($_.ExecutablePath -ieq $Python -or $_.ExecutablePath -ieq $VenvPython) -and
        ($_.CommandLine -and $_.CommandLine.IndexOf($Server, [StringComparison]::OrdinalIgnoreCase) -ge 0)
    })
foreach ($Process in $Servers) {
    Stop-Process -Id $Process.ProcessId -ErrorAction Stop
}
if ($Servers.Count -gt 0) {
    Write-Host "实验智评 V2 已关闭。"
} else {
    Write-Host "没有发现从当前目录启动的实验智评 V2 服务；其他程序不会被关闭。"
}
