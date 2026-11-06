# P22 Last resort: reset Winsock and the TCP/IP stack. Takes effect after a reboot and cannot be undone.
param([Parameter(Mandatory = $true)][ValidateSet('backup', 'apply', 'restore')][string]$Action)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_common.ps1')   # Done, New-BackupFile, Read-BackupFile

try {
    if ($Action -ne 'apply') { Done $true $null '' }
    New-Item -ItemType Directory -Force -Path $bdir | Out-Null
    & netsh.exe winsock reset | Out-Null
    $w = $LASTEXITCODE
    & netsh.exe int ip reset (Join-Path $bdir ('P22-ipreset-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.log')) | Out-Null
    Done $true ([ordered]@{ winsock_rc = $w; ip_rc = $LASTEXITCODE; reboot_needed = $true }) ''
} catch { Done $false $null $_.Exception.Message }
