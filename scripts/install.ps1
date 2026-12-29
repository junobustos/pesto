# One-line Windows host install. Downloads install-host.ps1 from the GitHub
# release and runs it. Does not install Docker.
$ErrorActionPreference = 'Stop'
$repo = if ($env:PESTO_REPO) { $env:PESTO_REPO } else { 'junobustos/pesto' }
$dest = Join-Path $env:TEMP 'pesto-install-host.ps1'
if ($env:PESTO_RELEASE_TAG) {
    $url = "https://github.com/$repo/releases/download/$($env:PESTO_RELEASE_TAG)/install-host.ps1"
} else {
    $url = "https://github.com/$repo/releases/latest/download/install-host.ps1"
}
Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $dest
& $dest
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}
