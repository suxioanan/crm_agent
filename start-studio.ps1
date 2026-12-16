param([ValidateRange(1,65535)][int]$Port = 20349)
$ErrorActionPreference = "Stop"
Push-Location $PSScriptRoot
try {
    $cli = Join-Path $PSScriptRoot ".venv/Scripts/langgraph.exe"
    if (-not (Test-Path -LiteralPath $cli)) {
        throw "Install the Studio environment first. See README.md."
    }
    & $cli dev --host 127.0.0.1 --port $Port
    if ($LASTEXITCODE -ne 0) { throw "Studio exited with code $LASTEXITCODE" }
} finally {
    Pop-Location
}
