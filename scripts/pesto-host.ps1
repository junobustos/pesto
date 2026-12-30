# Short commands for an installed Pesto host on Windows (project pesto-host).
# Linux and macOS use scripts/pesto-host.sh. WSL can use that script too.
#Requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [string]$Command = 'help',
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$Rest = @()
)

$ErrorActionPreference = 'Stop'
if (Get-Variable -Name PSNativeCommandUseErrorActionPreference -ErrorAction SilentlyContinue) {
    $PSNativeCommandUseErrorActionPreference = $false
}
$root = if ($env:PESTO_HOST_DIR) { $env:PESTO_HOST_DIR } else { Join-Path $env:USERPROFILE '.local\share\pesto\host' }
$File = if ($env:PESTO_COMPOSE_FILE) { $env:PESTO_COMPOSE_FILE } else { Join-Path $root 'src\docker-compose.yml' }
$KeyFile = if ($env:PESTO_HOST_KEY) { $env:PESTO_HOST_KEY } else { Join-Path $env:USERPROFILE '.config\pesto\host-api-key' }

if ($Command -eq 'uninstall') {
    $helper = $null
    foreach ($candidate in @(
        (Join-Path $root 'src\scripts\uninstall-host.ps1'),
        (Join-Path $PSScriptRoot 'uninstall-host.ps1'),
        (Join-Path (Get-Location) 'scripts\uninstall-host.ps1')
    )) {
        if (Test-Path -LiteralPath $candidate) { $helper = $candidate; break }
    }
    if ($null -eq $helper) {
        Write-Error "Could not find the uninstall helper." -ErrorAction Continue
        exit 1
    }
    $delete = $false
    foreach ($item in @($Rest)) {
        if ($item -eq '--delete-memories' -or $item -eq '-DeleteMemories') { $delete = $true }
    }
    if ($delete) {
        & $helper -DeleteMemories
    } else {
        & $helper
    }
    exit $LASTEXITCODE
}

if (-not (Test-Path -LiteralPath $File)) {
    Write-Error "No installed host at $File. Run the host installer first." -ErrorAction Continue
    exit 1
}

function Invoke-PestoCompose {
    param([Parameter(ValueFromRemainingArguments = $true)][string[]]$ComposeArgs)
    & docker compose -p pesto-host -f $File @ComposeArgs
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

switch ($Command) {
    'status' { Invoke-PestoCompose ps }
    'logs' { Invoke-PestoCompose logs --tail 100 @Rest }
    'doctor' { Invoke-PestoCompose exec -T server python scripts/doctor.py }
    'start' { Invoke-PestoCompose start }
    'stop' { Invoke-PestoCompose stop }
    'backup' {
        $backupDir = Join-Path $env:USERPROFILE 'backups'
        New-Item -ItemType Directory -Force -Path $backupDir | Out-Null
        $out = Join-Path $backupDir ("pesto-" + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.dump')
        Invoke-PestoCompose stop server
        $dumpOk = $false
        $process = $null
        $stream = $null
        try {
            $psi = New-Object System.Diagnostics.ProcessStartInfo
            $psi.FileName = 'docker'
            $psi.Arguments = "compose -p pesto-host -f `"$File`" exec -T postgres pg_dump -U pesto -d pesto -Fc"
            $psi.RedirectStandardOutput = $true
            $psi.UseShellExecute = $false
            $psi.CreateNoWindow = $true
            $process = [System.Diagnostics.Process]::Start($psi)
            $stream = [System.IO.File]::Create($out)
            $process.StandardOutput.BaseStream.CopyTo($stream)
            $stream.Close()
            $stream = $null
            $process.WaitForExit()
            $dumpOk = ($process.ExitCode -eq 0)
        } finally {
            if ($null -ne $stream) { $stream.Dispose() }
            if ($null -ne $process) { $process.Dispose() }
            if (-not $dumpOk -and (Test-Path -LiteralPath $out)) {
                Remove-Item -LiteralPath $out -Force
            }
            & docker compose -p pesto-host -f $File start server *> $null
        }
        if (-not $dumpOk) {
            Write-Error "Could not back up the database." -ErrorAction Continue
            exit 1
        }
        & icacls $out /inheritance:r /grant:r "${env:USERNAME}:(R,W)" | Out-Null
        Write-Output "Wrote $out"
    }
    'rotate-key' {
        $created = (& docker compose -p pesto-host -f $File exec -T server python scripts/create_api_key.py local host --replace-label | Out-String)
        if ($created -notmatch '(?m)^API Key: (lk_\S+)') {
            Write-Error "Could not rotate the host key." -ErrorAction Continue
            exit 1
        }
        $key = $Matches[1]
        $configDir = Split-Path -Parent $KeyFile
        New-Item -ItemType Directory -Force -Path $configDir | Out-Null
        $utf8 = New-Object System.Text.UTF8Encoding $false
        [System.IO.File]::WriteAllText($KeyFile, "$key`n", $utf8)
        & icacls $KeyFile /inheritance:r /grant:r "${env:USERNAME}:(R,W)" | Out-Null
        Write-Output "API key: $key"
        Write-Output "Saved to $KeyFile. Clients still using the previous key must be updated."
    }
    'upgrade' {
        Write-Output "Download the new install-host.ps1 for the release tag and run it again."
        Write-Output "Inside WSL, rerun install-host.sh."
        Write-Output "A rerun keeps a working key and updates project pesto-host."
    }
    default {
        Write-Output "Usage: pesto-host status|logs|doctor|start|stop|backup|rotate-key|upgrade|uninstall [--delete-memories]"
    }
}
