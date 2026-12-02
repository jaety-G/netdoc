# Shared by every prescription script (dot-sourced right after $ErrorActionPreference):
#   Done            print the one JSON line NetDoc reads ({ok, action, data, error}) and exit
#   New-BackupFile  save a backup as C:\ProgramData\NetDoc\backup\Pxx-yyyyMMdd-HHmmss.json
#   Read-BackupFile read one back, refusing any path that is not a NetDoc backup file
# Uses $Action from the calling script.
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$bdir = Join-Path $env:ProgramData 'NetDoc\backup'
function Done($ok, $data, $err) { [ordered]@{ ok = $ok; action = $Action; data = $data; error = $err } | ConvertTo-Json -Depth 8 -Compress; exit 0 }
function New-BackupFile([string]$rx, $obj) {
    $created = -not (Test-Path $bdir)
    New-Item -ItemType Directory -Force -Path $bdir | Out-Null
    if ($created) {
        # Restrict backup folder to SYSTEM and Administrators so unprivileged processes cannot tamper with backup JSON
        & icacls.exe $bdir /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' 2>&1 | Out-Null
    }
    $f = Join-Path $bdir ($rx + '-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.json')
    # -InputObject: an empty list must still be written as [] (piping @() writes nothing and no file is made)
    ConvertTo-Json -InputObject $obj -Depth 8 | Set-Content -Path $f -Encoding UTF8
    return $f
}
function Read-BackupFile([string]$f) {
    $leaf = Split-Path $f -Leaf
    if ((Split-Path $f -Parent) -ne $bdir -or $leaf -notmatch '^P\d{2}-\d{8}-\d{6}\.json$') { throw "not a NetDoc backup file: $f" }
    return Get-Content -Path $f -Raw -Encoding UTF8 | ConvertFrom-Json
}
