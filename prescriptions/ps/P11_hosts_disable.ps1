# P11 Comment out (not delete) hosts lines that pin the given domains. Bytes are kept as-is (Latin-1 round trip).
# backup: copy hosts to hosts.netdoc-<time>.bak in the same folder. restore: copy that file back.
param(
    [Parameter(Mandatory = $true)][ValidateSet('backup', 'apply', 'restore')][string]$Action,
    [string]$Lines = '',
    [string]$Domains = '',
    [string]$BackupFile = ''
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_common.ps1')   # Done, New-BackupFile, Read-BackupFile
$dir = Join-Path $env:SystemRoot 'System32\drivers\etc'
$path = Join-Path $dir 'hosts'
$latin1 = [System.Text.Encoding]::GetEncoding(28591)
try {
    switch ($Action) {
        'backup' {
            $bak = Join-Path $dir ('hosts.netdoc-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.bak')
            Copy-Item -Path $path -Destination $bak -Force
            Done $true ([ordered]@{ backup_file = $bak; bytes = (Get-Item $path).Length }) ''
        }
        'apply' {
            $nums = @($Lines -split ',' | Where-Object { $_ } | ForEach-Object { [int]$_ })
            $doms = @($Domains -split ',' | Where-Object { $_ })
            $text = [System.IO.File]::ReadAllText($path, $latin1)
            $nl = "`n"; if ($text -match "`r`n") { $nl = "`r`n" }
            $arr = $text -split "`r?`n"
            $done = @()
            foreach ($n in $nums) {
                $i = $n - 1
                if ($i -lt 0 -or $i -ge $arr.Count) { continue }
                $line = $arr[$i]
                if ($line.TrimStart().StartsWith('#')) { continue }
                $low = $line.ToLower()
                $hit = $false
                foreach ($d in $doms) { if ($low.Contains($d.ToLower())) { $hit = $true } }
                if (-not $hit) { continue }     # safety: only touch lines that really mention the domain
                $arr[$i] = '# NetDoc-disabled ' + $line
                $done += $n
            }
            if ($done.Count -eq 0) { throw 'no matching hosts lines' }
            [System.IO.File]::WriteAllText($path, ($arr -join $nl), $latin1)
            Clear-DnsClientCache
            Done $true ([ordered]@{ disabled_lines = $done }) ''
        }
        'restore' {
            $leaf = Split-Path $BackupFile -Leaf
            $parent = Split-Path $BackupFile -Parent
            if ($leaf -notmatch '^hosts\.netdoc-\d{8}-\d{6}\.bak$' -or $parent -ne $dir) { throw "not a NetDoc hosts backup: $BackupFile" }
            Copy-Item -Path $BackupFile -Destination $path -Force
            Clear-DnsClientCache
            Done $true $null ''
        }
    }
} catch { Done $false $null $_.Exception.Message }
