<#
.SYNOPSIS
    Mở SSH Tunnel an toàn từ máy Windows của bạn tới GPU server chạy vLLM 4B.
    Không mở port 8000 ra Internet -> CHỈ máy bạn kết nối được!

.EXAMPLE
    .\connect_tunnel.ps1 -ServerIp "123.45.67.89" -SshPort 22 -User "root"
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$ServerIp,

    [int]$SshPort = 22,
    [string]$User = "root",
    [int]$LocalPort = 8000,
    [int]$RemotePort = 8000,
    [string]$IdentityFile = ""
)

$sshArgs = @(
    "-N",
    "-L", "${LocalPort}:127.0.0.1:${RemotePort}",
    "-o", "ServerAliveInterval=30",
    "-o", "ServerAliveCountMax=3",
    "-p", "$SshPort"
)

if ($IdentityFile -ne "") {
    $sshArgs += @("-i", $IdentityFile)
}

$sshArgs += "${User}@${ServerIp}"

Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host " Dang mo SSH Tunnel: localhost:$LocalPort -> ${ServerIp}:127.0.0.1:$RemotePort" -ForegroundColor Green
Write-Host " Giu cua so nay mo trong luc chay BE local (Ctrl+C de dong)." -ForegroundColor Yellow
Write-Host "==========================================================" -ForegroundColor Cyan

& ssh @sshArgs
