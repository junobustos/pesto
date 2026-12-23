# One-line Windows host install: irm .../scripts/install.ps1 | iex
# Downloads install-host.ps1 and runs it. Does not install Docker.
$ErrorActionPreference = 'Stop'
if (-not $env:PESTO_RELEASE_TAG) {
    $env:PESTO_RELEASE_TAG = 'v0.1.0'
}
$dest = Join-Path $env:TEMP 'pesto-install-host.ps1'
$url = 'https://raw.githubusercontent.com/junobustos/pesto/main/scripts/install-host.ps1'
Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $dest
& $dest
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}
