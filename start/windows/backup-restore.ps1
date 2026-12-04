param(
    [Parameter(Mandatory = $true)]
    [string] $Source,
    [switch] $Force
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

# ASCII-only: this file must parse in Windows PowerShell 5.1 on code page 936.
$StartRoot = (Resolve-Path $PSScriptRoot).Path
$ProjectRoot = (Resolve-Path (Join-Path $StartRoot "..\..")).Path
$ComposeFile = Join-Path $ProjectRoot "deploy\app\compose.yaml"
$ComposeEnv = Join-Path $ProjectRoot "deploy\app\.env"

$ResolvedSrc = (Resolve-Path $Source).Path
$DbSrc = Join-Path $ResolvedSrc "db-volume"
if (-not (Test-Path -LiteralPath $DbSrc)) {
    throw "Missing db-volume directory in backup: $DbSrc"
}
if (-not (Test-Path -LiteralPath $ComposeEnv)) {
    $EnvSrc = Join-Path $ResolvedSrc ".env"
    if (Test-Path -LiteralPath $EnvSrc) {
        Copy-Item -LiteralPath $EnvSrc -Destination $ComposeEnv -Force
        Write-Host "Copied .env from migration bundle."
    } else {
        throw "Missing env file: $ComposeEnv"
    }
}

Write-Host "[1/4] Stopping running app services cleanly..."
& docker compose --env-file $ComposeEnv -f $ComposeFile stop zhouxu-web zhouxu-api
if ($LASTEXITCODE -ne 0) { throw "Failed to stop containers" }

Write-Host "[2/4] Restoring uploaded user files..."
$FilesSrc = Join-Path $ResolvedSrc "files"
if (Test-Path -LiteralPath $FilesSrc) {
    $FilesDst = Join-Path $ProjectRoot "data\files"
    New-Item -ItemType Directory -Path $FilesDst -Force | Out-Null
    foreach ($Sub in @("originals", "generated", "derived")) {
        $SubSrc = Join-Path $FilesSrc $Sub
        if (Test-Path -LiteralPath $SubSrc) {
            Copy-Item -LiteralPath $SubSrc -Destination (Join-Path $FilesDst $Sub) -Recurse -Force
        }
    }
}

Write-Host "[3/4] Restoring Linux dual-ledger DB volume (zhouxu.sqlite3 + runs.sqlite3)..."
if ($Force.IsPresent) {
    & docker compose --env-file $ComposeEnv -f $ComposeFile run --rm --no-deps --entrypoint python `
        zhouxu-api -c "import pathlib; [p.unlink() for p in pathlib.Path('/var/lib/zhouxu/db').glob('*') if p.is_file()]"
    if ($LASTEXITCODE -ne 0) { throw "Failed to clear existing /var/lib/zhouxu/db before restore" }
}
& docker compose --env-file $ComposeEnv -f $ComposeFile run --rm --no-deps --entrypoint python `
    -v "${DbSrc}:/app/import-src:ro" zhouxu-api `
    /app/start/common/runtime_volume.py import --source /app/import-src
if ($LASTEXITCODE -ne 0) { throw "Failed to restore dual-ledger DB volume" }

Write-Host "[4/4] Starting all services..."
& docker compose --env-file $ComposeEnv -f $ComposeFile up -d --wait
if ($LASTEXITCODE -ne 0) { throw "Failed to start restored stack" }

Write-Host "Restore complete and services are healthy."
