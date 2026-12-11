# Environment setup for the black-box test suite.
# Starts LibreTranslate (if not running), waits for model load, creates tenant API keys,
# and writes them to .env (gitignored). Keys are random per run and never committed.
param(
    [string]$Container = "lt-qe",
    [string]$Url = "http://localhost:5000",
    [int]$TimeoutSec = 600
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

# 1. Start the container if needed (model + key DB volumes persist between runs)
$running = docker ps --filter "name=^$Container$" --format "{{.Names}}"
if (-not $running) {
    $exists = docker ps -a --filter "name=^$Container$" --format "{{.Names}}"
    if ($exists) { docker start $Container | Out-Null }
    else {
        docker run -d --name $Container -p 5000:5000 `
            -v lt-models:/home/libretranslate/.local -v lt-db:/app/db `
            libretranslate/libretranslate `
            --load-only en,es --api-keys --req-limit 100 --char-limit 500 | Out-Null
    }
}

# 2. Wait for readiness: /languages must list en and es (models loaded)
$deadline = (Get-Date).AddSeconds($TimeoutSec)
while ($true) {
    try {
        $langs = Invoke-RestMethod "$Url/languages" -TimeoutSec 10
        if (($langs.code -contains "en") -and ($langs.code -contains "es")) { break }
    } catch { }
    if ((Get-Date) -gt $deadline) { throw "LibreTranslate not ready after $TimeoutSec s" }
    Write-Host "Waiting for LibreTranslate models to load..."
    Start-Sleep -Seconds 10
}
Write-Host "LibreTranslate ready at $Url"

# 3. Create tenant keys (random values, generated locally)
function New-Key { [guid]::NewGuid().ToString() }
# ltmanage prints a harmless dependency warning on stderr; PS 5.1 would treat it as an error,
# so judge success by exit code only.
function Invoke-LtManage {
    $ErrorActionPreference = "Continue"
    docker exec $Container ltmanage keys @args 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "ltmanage keys $args failed ($LASTEXITCODE)" }
}
$keyA = New-Key; $keyB = New-Key; $keyRevoked = New-Key

Invoke-LtManage add 5 --key $keyA            # tenant-A: 5 req/min
Invoke-LtManage add 100 --key $keyB          # tenant-B: 100 req/min
Invoke-LtManage add 100 --key $keyRevoked    # issued, then revoked
Invoke-LtManage remove $keyRevoked

# 4. Write .env for the tests
@"
LT_URL=$Url
LT_KEY_A=$keyA
LT_KEY_B=$keyB
LT_KEY_REVOKED=$keyRevoked
LT_WORKERS=4
"@ | Set-Content -Encoding ascii (Join-Path $root ".env")

Write-Host "Created tenant keys (A=5/min, B=100/min, 1 revoked) -> .env"
