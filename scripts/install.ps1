# One-line Windows host install. Downloads install-host.ps1 from the GitHub
# release and runs it. The host installer installs the runtime when needed.
$ErrorActionPreference = 'Stop'
$repo = if ($env:PESTO_REPO) { $env:PESTO_REPO } else { 'junobustos/pesto' }
$dest = Join-Path $env:TEMP 'pesto-install-host.ps1'
$helper = Join-Path $env:TEMP 'ensure-runtime.ps1'
if ($env:PESTO_RELEASE_TAG) {
    $url = "https://github.com/$repo/releases/download/$($env:PESTO_RELEASE_TAG)/install-host.ps1"
    $helperUrl = "https://github.com/$repo/releases/download/$($env:PESTO_RELEASE_TAG)/ensure-runtime.ps1"
} else {
    $url = "https://github.com/$repo/releases/latest/download/install-host.ps1"
    $helperUrl = "https://github.com/$repo/releases/latest/download/ensure-runtime.ps1"
}
Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $dest
Invoke-WebRequest -UseBasicParsing -Uri $helperUrl -OutFile $helper
Copy-Item -LiteralPath $helper -Destination (Join-Path $env:TEMP 'ensure-runtime.ps1') -Force
& $dest
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}
