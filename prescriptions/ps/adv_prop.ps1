# P09 / P10 Driver advanced property by registry keyword (language independent).
#   P09: RoamingPreferredBandType -> the value whose name says 5GHz
#   P10: MIMOPowerSaveMode        -> the value whose name says "No SMPS" (Korean driver: "SMPS eopseum" / "SMPS an ham")
param(
    [Parameter(Mandatory = $true)][ValidateSet('backup', 'apply', 'restore')][string]$Action,
    [Parameter(Mandatory = $true)][int]$Index,
    [Parameter(Mandatory = $true)][ValidateSet('RoamingPreferredBandType', 'MIMOPowerSaveMode')][string]$Keyword,
    [string]$Value = ''
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_common.ps1')   # Done, New-BackupFile, Read-BackupFile
try {
    $a = Get-NetAdapter -InterfaceIndex $Index
    $p = Get-NetAdapterAdvancedProperty -Name $a.Name -RegistryKeyword $Keyword
    $names = @($p.ValidDisplayValues)
    $vals = @($p.ValidRegistryValues)
    switch ($Action) {
        'backup' {
            Done $true ([ordered]@{ display = [string]$p.DisplayValue; value = [string]$p.RegistryValue; choices = $names }) ''
        }
        'apply' {
            # Korean drivers: 'SMPS eopseum' or 'SMPS an ham' (built from char codes to keep this file ASCII)
            $ko1 = -join ([char[]](0xC5C6, 0xC74C))
            $ko2 = ([string][char]0xC548) + '\s*' + ([string][char]0xD568)
            if ($Keyword -eq 'RoamingPreferredBandType') { $rx = '5\s*GHz' } else { $rx = "(?i)no\s*smps|smps\s*(off|disabled)|$ko1|$ko2" }
            $pick = $null
            for ($i = 0; $i -lt $names.Count; $i++) {
                if ($names[$i] -match $rx -and $names[$i] -notmatch '2\.4') { $pick = $i; break }
            }
            if ($pick -eq $null) { throw "no matching value in: $($names -join ' | ')" }
            Set-NetAdapterAdvancedProperty -Name $a.Name -RegistryKeyword $Keyword -RegistryValue $vals[$pick]
            Done $true ([ordered]@{ display = $names[$pick]; value = [string]$vals[$pick] }) ''
        }
        'restore' {
            if ($vals -notcontains $Value) { throw "value $Value is not valid for $Keyword" }
            Set-NetAdapterAdvancedProperty -Name $a.Name -RegistryKeyword $Keyword -RegistryValue $Value
            Done $true $null ''
        }
    }
} catch { Done $false $null $_.Exception.Message }
