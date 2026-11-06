# P02 Clear the DNS cache. Nothing to back up or restore.
param([Parameter(Mandatory = $true)][ValidateSet('backup', 'apply', 'restore')][string]$Action)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_common.ps1')   # Done, New-BackupFile, Read-BackupFile
try {
    if ($Action -ne 'apply') { Done $true $null '' }
    Clear-DnsClientCache
    & ipconfig.exe /flushdns | Out-Null
    Done $true $null ''
} catch { Done $false $null $_.Exception.Message }
