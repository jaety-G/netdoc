# P05 Turn off proxies that break the internet: WinINet (browsers), WinHTTP (Windows services), proxy env vars (git, pip ...).
# backup: everything to a file. restore: put everything back from that file.
param(
    [Parameter(Mandatory = $true)][ValidateSet('backup', 'apply', 'restore')][string]$Action,
    [string]$Targets = 'wininet,winhttp,env',
    [string]$BackupFile = ''
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_common.ps1')   # Done, New-BackupFile, Read-BackupFile

$key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings'
$conn = "$key\Connections"
$whKey = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Internet Settings\Connections'
$envNames = 'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'
function Refresh-WinInet {
    if (-not ('NetDoc.WinInet' -as [type])) {
        Add-Type -Namespace NetDoc -Name WinInet -MemberDefinition '[DllImport("wininet.dll", SetLastError = true)] public static extern bool InternetSetOption(IntPtr h, int opt, IntPtr buf, int len);'
    }
    [NetDoc.WinInet]::InternetSetOption([IntPtr]::Zero, 39, [IntPtr]::Zero, 0) | Out-Null
    [NetDoc.WinInet]::InternetSetOption([IntPtr]::Zero, 37, [IntPtr]::Zero, 0) | Out-Null
}
function Get-Bytes($path, $name) {
    try { return (Get-ItemProperty -Path $path -Name $name -ErrorAction Stop).$name } catch { return $null }
}
try {
    $t = @($Targets -split ',' | Where-Object { $_ })
    switch ($Action) {
        'backup' {
            $is = Get-ItemProperty -Path $key
            $blob = Get-Bytes $conn 'DefaultConnectionSettings'
            $wh = Get-Bytes $whKey 'WinHttpSettings'
            $envs = @()
            foreach ($scope in 'Machine', 'User') { foreach ($n in $envNames) {
                $v = [Environment]::GetEnvironmentVariable($n, $scope)
                if ($v) { $envs += [ordered]@{ scope = $scope; name = $n; value = $v } }
            } }
            $obj = [ordered]@{
                enable = [int]$is.ProxyEnable; server = [string]$is.ProxyServer; pac = [string]$is.AutoConfigURL
                blob = $(if ($blob) { [Convert]::ToBase64String($blob) } else { '' })
                winhttp = $(if ($wh) { [Convert]::ToBase64String($wh) } else { '' })
                env = $envs
            }
            $f = New-BackupFile 'P05' $obj
            Done $true ([ordered]@{ backup_file = $f; env_count = $envs.Count }) ''
        }
        'apply' {
            $done = @()
            if ($t -contains 'wininet') {
                Set-ItemProperty -Path $key -Name ProxyEnable -Value 0 -Type DWord
                Remove-ItemProperty -Path $key -Name AutoConfigURL -ErrorAction SilentlyContinue
                $blob = Get-Bytes $conn 'DefaultConnectionSettings'
                if ($blob -and $blob.Length -gt 8) {
                    $b = [byte[]]$blob.Clone()
                    $b[8] = ($b[8] -band 0xF9) -bor 0x01
                    $b[4] = [byte](($b[4] + 1) % 256)
                    Set-ItemProperty -Path $conn -Name DefaultConnectionSettings -Value $b -Type Binary
                }
                Refresh-WinInet
                $done += 'wininet'
            }
            if ($t -contains 'winhttp') { & netsh.exe winhttp reset proxy | Out-Null; $done += 'winhttp' }
            if ($t -contains 'env') {
                foreach ($scope in 'Machine', 'User') { foreach ($n in $envNames) {
                    if ([Environment]::GetEnvironmentVariable($n, $scope)) { [Environment]::SetEnvironmentVariable($n, $null, $scope) }
                } }
                $done += 'env'
            }
            Done $true ([ordered]@{ turned_off = $done }) ''
        }
        'restore' {
            $s = Read-BackupFile $BackupFile
            Set-ItemProperty -Path $key -Name ProxyEnable -Value ([int]$s.enable) -Type DWord
            if ($s.pac) { Set-ItemProperty -Path $key -Name AutoConfigURL -Value $s.pac -Type String }
            if ($s.blob) { Set-ItemProperty -Path $conn -Name DefaultConnectionSettings -Value ([Convert]::FromBase64String($s.blob)) -Type Binary }
            if ($s.winhttp) { Set-ItemProperty -Path $whKey -Name WinHttpSettings -Value ([Convert]::FromBase64String($s.winhttp)) -Type Binary }
            else { & netsh.exe winhttp reset proxy | Out-Null }
            foreach ($e in @($s.env)) {
                if ($e -and ($e.name -in $envNames) -and ($e.scope -in 'Machine', 'User')) {
                    [Environment]::SetEnvironmentVariable([string]$e.name, [string]$e.value, [string]$e.scope)
                }
            }
            Refresh-WinInet
            Done $true $null ''
        }
    }
} catch { Done $false $null $_.Exception.Message }
