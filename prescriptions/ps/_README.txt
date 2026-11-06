NetDoc prescription scripts (write commands). Run only through gateway/ with user approval.
Every script: -Action backup | apply | restore, prints ONE JSON line {ok, action, data, error}.
Keep these files ASCII-only (Windows PowerShell 5.1 reads BOM-less scripts as ANSI).
