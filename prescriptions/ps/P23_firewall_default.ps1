# P23 Firewall profiles that block ALL outgoing connections by default -> back to the Windows default.
param(
    [Parameter(Mandatory = $true)][ValidateSet('backup', 'apply', 'restore')][string]$Action,
    [string]$BackupFile = ''
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_common.ps1')   # Done, New-BackupFile, Read-BackupFile

try {
    switch ($Action) {
        'backup' {
            $st = @(Get-NetFirewallProfile | ForEach-Object { [ordered]@{ name = [string]$_.Name; out = [string]$_.DefaultOutboundAction } })
            Done $true ([ordered]@{ backup_file = (New-BackupFile 'P23' $st); profiles = $st }) ''
        }
        'apply' {
            $fix = @(Get-NetFirewallProfile | Where-Object { [string]$_.DefaultOutboundAction -eq 'Block' } | ForEach-Object { [string]$_.Name })
            foreach ($n in $fix) { Set-NetFirewallProfile -Profile $n -DefaultOutboundAction NotConfigured }
            Done $true ([ordered]@{ fixed = $fix }) ''
        }
        'restore' {
            foreach ($e in @(Read-BackupFile $BackupFile)) { if ($e) { Set-NetFirewallProfile -Profile $e.name -DefaultOutboundAction $e.out } }
            Done $true $null ''
        }
    }
} catch { Done $false $null $_.Exception.Message }
