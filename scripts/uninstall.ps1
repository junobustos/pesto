# One-line uninstall for a Pesto host on Windows. Works when pesto-host is not on PATH.
#Requires -Version 5.1
[CmdletBinding()]
param(
    [switch]$DeleteMemories,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
$homeDir = $env:USERPROFILE
$repo = if ($env:PESTO_REPO) { $env:PESTO_REPO } else { 'junobustos/pesto' }
$hostFile = Join-Path $homeDir '.local\share\pesto\host\src\docker-compose.yml'
$localHelper = Join-Path $homeDir '.local\share\pesto\host\src\scripts\uninstall-host.ps1'
$repoHelper = Join-Path (Get-Location) 'scripts\uninstall-host.ps1'

function Get-PestoUninstallHelper {
    if (Test-Path -LiteralPath $repoHelper) { return $repoHelper }
    if (Test-Path -LiteralPath $localHelper) { return $localHelper }
    $dest = Join-Path ([System.IO.Path]::GetTempPath()) 'pesto-uninstall-host.ps1'
    if ($env:PESTO_RELEASE_TAG) {
        $url = "https://github.com/$repo/releases/download/$($env:PESTO_RELEASE_TAG)/uninstall-host.ps1"
    } else {
        $url = "https://github.com/$repo/releases/latest/download/uninstall-host.ps1"
    }
    Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $dest
    return $dest
}

if (Test-Path -LiteralPath $hostFile) {
    $helper = Get-PestoUninstallHelper
    if ($DryRun -and $DeleteMemories) {
        & $helper -DryRun -DeleteMemories
    } elseif ($DryRun) {
        & $helper -DryRun
    } elseif ($DeleteMemories) {
        & $helper -DeleteMemories
    } else {
        & $helper
    }
}

$client = Join-Path $homeDir '.config\pesto\client.json'
if (Test-Path -LiteralPath $client) {
    if ($DryRun) { Write-Output "dry-run: would remove $client" }
    else { Remove-Item -LiteralPath $client -Force }
}

if ($DryRun) { Write-Output 'dry-run: uninstall plan complete' }
else { Write-Output 'Pesto uninstall finished.' }
exit 0
