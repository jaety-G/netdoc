# P15 Start network services that were stopped or disabled (WLAN AutoConfig, DHCP Client, DNS Client).
param(
    [Parameter(Mandatory = $true)][ValidateSet('backup', 'apply', 'restore')][string]$Action,
    [string]$Services = 'WlanSvc,Dhcp',
    [string]$BackupFile = ''
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_common.ps1')   # Done, New-BackupFile, Read-BackupFile

try {
    $names = @($Services -split ',' | Where-Object { $_ -in 'WlanSvc', 'Dhcp', 'Dnscache' })
    switch ($Action) {
        'backup' {
            $st = @($names | ForEach-Object { $s = Get-Service -Name $_; [ordered]@{ name = $_; status = [string]$s.Status; start = [string]$s.StartType } })
            Done $true ([ordered]@{ backup_file = (New-BackupFile 'P15' $st); services = $st }) ''
        }
        'apply' {
            $res = @()
            foreach ($n in $names) {
                Set-Service -Name $n -StartupType Automatic -ErrorAction SilentlyContinue
                Start-Service -Name $n
                $res += [ordered]@{ name = $n; status = [string](Get-Service -Name $n).Status }
            }
            Done $true ([ordered]@{ services = $res }) ''
        }
        'restore' {
            foreach ($e in @(Read-BackupFile $BackupFile)) {
                if (-not $e -or ($e.name -notin 'WlanSvc', 'Dhcp', 'Dnscache')) { continue }
                if ($e.start -in 'Automatic', 'Manual', 'Disabled') {
                    Set-Service -Name $e.name -StartupType $e.start -ErrorAction SilentlyContinue
                }
                if ($e.status -eq 'Stopped') { Stop-Service -Name $e.name -Force -ErrorAction SilentlyContinue }
            }
            Done $true $null ''
        }
    }
} catch { Done $false $null $_.Exception.Message }
