# Detect, install, and start the container runtime Pesto needs on Windows.
# Uses the official Docker Desktop installer, pinned and checksum-verified.
# Safe to rerun. -DryRun prints the plan and does not install anything.
#Requires -Version 5.1
[CmdletBinding()]
param(
    [switch]$DryRun,
    [switch]$NoInstallRuntime
)

$ErrorActionPreference = 'Stop'
if (Get-Variable -Name PSNativeCommandUseErrorActionPreference -ErrorAction SilentlyContinue) {
    $PSNativeCommandUseErrorActionPreference = $false
}

$DesktopVersion = '4.103.0'
$DesktopBuild = '249122'
$DesktopSha256 = 'f4466956220afa71a3faaba6ee37b695dba9ec5e26f8e59081556f107dd9f81a'
$DesktopUrl = "https://desktop.docker.com/win/main/amd64/$DesktopBuild/Docker%20Desktop%20Installer.exe"

if ($env:PESTO_RUNTIME_DRY_RUN -eq '1' -or $env:PESTO_HOST_DRY_RUN -eq '1') { $DryRun = $true }
if ($env:PESTO_NO_INSTALL_RUNTIME -eq '1') { $NoInstallRuntime = $true }

function Write-PestoLog {
    param([string]$Message)
    Write-Output $Message
    if ($env:PESTO_SETUP_LOG) {
        Add-Content -LiteralPath $env:PESTO_SETUP_LOG -Value $Message
    }
}

function Write-PestoFail {
    param([string]$Message)
    if ($env:PESTO_SETUP_LOG) {
        Add-Content -LiteralPath $env:PESTO_SETUP_LOG -Value $Message
    }
    Write-Error $Message -ErrorAction Continue
    exit 1
}

function Get-PestoResumePath {
    $dir = Join-Path $env:LOCALAPPDATA 'Pesto'
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    return (Join-Path $dir 'setup-resume.txt')
}

function Test-PestoDockerReady {
    $docker = Get-Command docker -ErrorAction SilentlyContinue
    if ($null -eq $docker) { return $false }
    & docker info *> $null
    if ($LASTEXITCODE -ne 0) { return $false }
    & docker compose version *> $null
    return ($LASTEXITCODE -eq 0)
}

function Test-PestoWslReady {
    $wsl = Get-Command wsl.exe -ErrorAction SilentlyContinue
    if ($null -eq $wsl) { return $false }
    $null = & wsl.exe --status 2>&1
    if ($LASTEXITCODE -ne 0) { return $false }
    return $true
}

function Test-PestoRebootPending {
    $paths = @(
        'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending',
        'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired'
    )
    foreach ($path in $paths) {
        if (Test-Path -LiteralPath $path) { return $true }
    }
    return $false
}

function Register-PestoResume {
    $resume = Get-PestoResumePath
    Set-Content -LiteralPath $resume -Value 'resume' -Encoding Ascii
    $runOnce = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\RunOnce'
    $command = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`""
    New-ItemProperty -Path $runOnce -Name 'PestoSetup' -Value $command -PropertyType String -Force | Out-Null
}

function Open-PestoRuntime {
    [CmdletBinding(SupportsShouldProcess = $true)]
    param()
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA 'Programs\DockerDesktop\Docker Desktop.exe'),
        (Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe')
    )
    foreach ($path in $candidates) {
        if (Test-Path -LiteralPath $path) {
            if ($PSCmdlet.ShouldProcess($path, 'Start')) {
                Start-Process -FilePath $path | Out-Null
            }
            return
        }
    }
}

function Wait-PestoDocker {
    for ($i = 0; $i -lt 90; $i++) {
        if (Test-PestoDockerReady) { return $true }
        Start-Sleep -Seconds 2
    }
    return $false
}

function Install-PestoWsl {
    Write-PestoLog 'pesto-setup: getting-ready'
    Write-PestoLog 'Windows needs one extra approval and may ask you to restart. After that, Pesto will continue setup.'
    $wsl = Get-Command wsl.exe -ErrorAction SilentlyContinue
    if ($null -eq $wsl) {
        Write-PestoFail 'Pesto could not finish setup. Try again.'
    }
    $process = Start-Process -FilePath 'wsl.exe' -ArgumentList '--install','--no-distribution' -Wait -PassThru -Verb RunAs
    if ($process.ExitCode -eq 3010 -or (Test-PestoRebootPending)) {
        Register-PestoResume
        Write-PestoFail 'Setup needs a restart. Restart this computer, then open Pesto again.'
    }
    if ($process.ExitCode -ne 0 -and -not (Test-PestoWslReady)) {
        Write-PestoFail 'Pesto needs permission to finish setup. Try again and allow the prompt.'
    }
}

function Install-PestoDesktop {
    Write-PestoLog 'pesto-setup: getting-ready'
    $work = Join-Path ([System.IO.Path]::GetTempPath()) ("pesto-runtime-" + [guid]::NewGuid().ToString())
    New-Item -ItemType Directory -Force -Path $work | Out-Null
    $installer = Join-Path $work 'PestoRuntimeInstaller.exe'
    try {
        Invoke-WebRequest -UseBasicParsing -Uri $DesktopUrl -OutFile $installer
        $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $installer).Hash.ToLowerInvariant()
        if ($actual -ne $DesktopSha256) {
            Write-PestoFail 'The downloaded file did not match its checksum.'
        }
        $installArgs = @('install', '--user', '--quiet', '--accept-license', '--backend=wsl-2')
        $process = Start-Process -FilePath $installer -ArgumentList $installArgs -Wait -PassThru
        if ($process.ExitCode -eq 3010 -or (Test-PestoRebootPending)) {
            Register-PestoResume
            Write-PestoFail 'Setup needs a restart. Restart this computer, then open Pesto again.'
        }
        if ($process.ExitCode -ne 0) {
            Write-PestoFail 'Pesto could not finish setup. Try again.'
        }
        $share = Join-Path $env:USERPROFILE '.local\share\pesto'
        $config = Join-Path $env:USERPROFILE '.config\pesto'
        New-Item -ItemType Directory -Force -Path $share, $config | Out-Null
        Set-Content -LiteralPath (Join-Path $share 'runtime-owner') -Value 'pesto' -Encoding Ascii
        Set-Content -LiteralPath (Join-Path $config 'runtime-owner') -Value 'pesto' -Encoding Ascii
    } finally {
        Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
    }
}

if ($DryRun) {
    Write-PestoLog 'dry-run: os=Windows'
    Write-PestoLog "dry-run: runtime=docker-desktop"
    Write-PestoLog "dry-run: version=$DesktopVersion"
    Write-PestoLog "dry-run: installer-url=$DesktopUrl"
    Write-PestoLog "dry-run: installer-sha256=$DesktopSha256"
    if (Test-PestoDockerReady) {
        Write-PestoLog 'dry-run: runtime is ready'
    } elseif (Get-Command docker -ErrorAction SilentlyContinue) {
        Write-PestoLog 'dry-run: runtime is installed but not running'
    } else {
        Write-PestoLog 'dry-run: runtime is not installed'
    }
    if ($NoInstallRuntime) {
        Write-PestoLog 'dry-run: would not install a runtime'
    } else {
        Write-PestoLog 'dry-run: would install the runtime if it is missing'
    }
    if (Test-PestoWslReady) {
        Write-PestoLog 'dry-run: windows-subsystem is ready'
    } else {
        Write-PestoLog 'dry-run: windows-subsystem needs approval'
    }
    if ($env:PESTO_RUNTIME_VERIFY_DOWNLOAD -eq '1') {
        $work = Join-Path ([System.IO.Path]::GetTempPath()) ("pesto-runtime-verify-" + [guid]::NewGuid().ToString())
        New-Item -ItemType Directory -Force -Path $work | Out-Null
        $installer = Join-Path $work 'PestoRuntimeInstaller.exe'
        try {
            Invoke-WebRequest -UseBasicParsing -Uri $DesktopUrl -OutFile $installer
            $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $installer).Hash.ToLowerInvariant()
            if ($actual -ne $DesktopSha256) {
                Write-PestoFail 'The downloaded file did not match its checksum.'
            }
            Write-PestoLog 'dry-run: checksum verified'
        } finally {
            Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
    exit 0
}

if (Test-PestoDockerReady) {
    $resume = Get-PestoResumePath
    if (Test-Path -LiteralPath $resume) { Remove-Item -LiteralPath $resume -Force }
    Write-PestoLog 'pesto-setup: runtime-ready'
    exit 0
}

if ($NoInstallRuntime) {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Write-PestoFail 'The container runtime is not installed.'
    }
    Write-PestoFail 'The container runtime is not running.'
}

if (-not (Test-PestoWslReady)) {
    Install-PestoWsl
}

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Install-PestoDesktop
}

Open-PestoRuntime
if (-not (Wait-PestoDocker)) {
    Write-PestoFail 'Pesto could not start. Try again.'
}

$resume = Get-PestoResumePath
if (Test-Path -LiteralPath $resume) { Remove-Item -LiteralPath $resume -Force }
Write-PestoLog 'pesto-setup: runtime-ready'
exit 0
