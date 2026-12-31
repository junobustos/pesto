# Remove a Pesto host on Windows. Does not uninstall Docker Desktop.
#Requires -Version 5.1
[CmdletBinding()]
param(
    [switch]$DeleteMemories,
    [switch]$DryRun,
    [switch]$FromApp,
    [switch]$KeepApp
)

$ErrorActionPreference = 'Stop'
if (Get-Variable -Name PSNativeCommandUseErrorActionPreference -ErrorAction SilentlyContinue) {
    $PSNativeCommandUseErrorActionPreference = $false
}

$project = 'pesto-host'
$imageRepo = 'ghcr.io/junobustos/pesto-host'
$homeDir = $env:USERPROFILE
$share = Join-Path $homeDir '.local\share\pesto'
$root = if ($env:PESTO_HOST_DIR) { $env:PESTO_HOST_DIR } else { Join-Path $share 'host' }
$file = if ($env:PESTO_COMPOSE_FILE) { $env:PESTO_COMPOSE_FILE } else { Join-Path $root 'src\docker-compose.yml' }
$configDir = Join-Path $homeDir '.config\pesto'
$bin = Join-Path $homeDir '.local\bin'
$appConfig = Join-Path $env:APPDATA 'app.pesto.desktop'

function Write-PestoLog {
    param([string]$Message)
    Write-Output $Message
    if ($env:PESTO_SETUP_LOG) {
        Add-Content -LiteralPath $env:PESTO_SETUP_LOG -Value $Message
    }
}

function Test-PestoDocker {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { return $false }
    & docker info *> $null
    $ready = ($LASTEXITCODE -eq 0)
    # A stopped runtime is a normal uninstall state. Do not leave that probe
    # failure as the script exit code.
    $global:LASTEXITCODE = 0
    return $ready
}

function Test-PestoHostFile {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return $false }
    $text = Get-Content -Raw -LiteralPath $Path -ErrorAction SilentlyContinue
    return ($text -match 'pesto-host')
}

if ($DryRun) {
    Write-PestoLog "dry-run: project=$project"
    Write-PestoLog "dry-run: compose=$file"
    Write-PestoLog "dry-run: share=$share"
    Write-PestoLog "dry-run: config=$configDir"
    if ($DeleteMemories) { Write-PestoLog 'dry-run: delete memories' } else { Write-PestoLog 'dry-run: keep memories' }
}

Write-PestoLog 'pesto-uninstall: getting-ready'
Write-PestoLog 'Getting things ready'

if (Test-PestoDocker) {
    if (Test-Path -LiteralPath $file) {
        if ($DeleteMemories) {
            if ($DryRun) {
                Write-PestoLog "dry-run: docker compose -p $project -f $file down -v"
            } else {
                & docker compose -p $project -f $file down -v
            }
        } else {
            if ($DryRun) {
                Write-PestoLog "dry-run: docker compose -p $project -f $file down"
                Write-PestoLog "dry-run: keep memories in project $project volumes"
            } else {
                & docker compose -p $project -f $file down
            }
        }
    } elseif ($DeleteMemories) {
        $volumes = & docker volume ls -q --filter "label=com.docker.compose.project=$project"
        foreach ($name in @($volumes)) {
            if ($name -like 'pesto-host_*') {
                if ($DryRun) { Write-PestoLog "dry-run: would remove volume $name" }
                else { & docker volume rm $name | Out-Null }
            }
        }
    }
    $images = & docker images --format '{{.Repository}}:{{.Tag}}'
    foreach ($image in @($images)) {
        if ($image -like "$imageRepo*") {
            if ($DryRun) { Write-PestoLog "dry-run: would remove image $image" }
            else { & docker rmi $image | Out-Null }
        }
    }
}

Write-PestoLog 'pesto-uninstall: removing'
Write-PestoLog 'Removing Pesto'

foreach ($name in @('pesto-host.ps1', 'pesto-host.cmd')) {
    $path = Join-Path $bin $name
    if (Test-PestoHostFile $path) {
        if ($DryRun) { Write-PestoLog "dry-run: would remove $path" }
        elseif (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Force }
    }
}

foreach ($path in @($configDir, $share, $appConfig)) {
    if (Test-Path -LiteralPath $path) {
        if ($DryRun) { Write-PestoLog "dry-run: would remove $path" }
        else { Remove-Item -LiteralPath $path -Recurse -Force }
    }
}

Write-PestoLog 'If you do not use the helper Pesto set up for anything else, you can remove it from Settings.'
if (-not $FromApp -and -not $KeepApp) {
    Write-PestoLog 'Remove Pesto from Apps in Settings.'
}
Write-PestoLog 'pesto-uninstall: done'
Write-PestoLog 'Pesto is removed from this computer.'
exit 0
