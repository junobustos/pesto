# Install a Pesto host with Docker Compose on Windows.
# When the container runtime is missing, this installer installs and starts it.
# Pass -NoInstallRuntime to keep the older check-only behavior.
# WSL is Linux. scripts/install-host.sh stops there before it downloads anything.
# In WSL, start the host from a source checkout with Docker Compose.
# Safe to rerun: an existing working key is kept.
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
try {
    $protocols = [Net.ServicePointManager]::SecurityProtocol
    [Net.ServicePointManager]::SecurityProtocol = $protocols -bor [Net.SecurityProtocolType]::Tls12
} catch {
    Write-Error "Could not enable TLS 1.2." -ErrorAction Continue
    exit 1
}

function Write-PestoFailure {
    param([string]$Message)
    Write-Error $Message -ErrorAction Continue
    exit 1
}

function Get-PestoToken {
    if ($env:GITHUB_TOKEN) { return $env:GITHUB_TOKEN.Trim() }
    if ($env:GH_TOKEN) { return $env:GH_TOKEN.Trim() }
    $gh = Get-Command gh -ErrorAction SilentlyContinue
    if ($null -eq $gh) { return '' }
    $token = & gh auth token 2>$null
    if ($LASTEXITCODE -ne 0 -or $null -eq $token) { return '' }
    return (($token | Out-String).Trim())
}

function Save-PestoHttp {
    param(
        [string]$Uri,
        [string]$Destination,
        [hashtable]$Headers,
        [switch]$StripAuthorizationOnRedirect
    )
    $request = [System.Net.HttpWebRequest]::Create($Uri)
    $request.Method = 'GET'
    $request.AllowAutoRedirect = -not $StripAuthorizationOnRedirect
    $request.UserAgent = 'pesto-install'
    $request.Timeout = 120000
    if ($null -ne $Headers) {
        foreach ($name in @($Headers.Keys)) {
            if ($name -eq 'Accept') {
                $request.Accept = [string]$Headers[$name]
            } else {
                $request.Headers[[string]$name] = [string]$Headers[$name]
            }
        }
    }
    $response = $null
    try {
        try {
            $response = $request.GetResponse()
        } catch [System.Net.WebException] {
            $response = $_.Exception.Response
            if ($null -eq $response) { Write-PestoFailure "Could not reach GitHub." }
        }
        $status = [int]$response.StatusCode
        $redirect = @(301, 302, 303, 307, 308)
        if ($StripAuthorizationOnRedirect -and $redirect -contains $status) {
            $location = [string]$response.Headers['Location']
            $response.Close()
            $response = $null
            if ([string]::IsNullOrWhiteSpace($location)) {
                Write-PestoFailure "GitHub returned HTTP $status."
            }
            $next = @{}
            if ($null -ne $Headers -and $Headers.ContainsKey('Accept')) {
                $next['Accept'] = $Headers['Accept']
            }
            Save-PestoHttp -Uri $location -Destination $Destination -Headers $next
            return
        }
        if ($status -ne 200) {
            Write-PestoFailure (Get-PestoHttpMessage $status)
        }
        $stream = $response.GetResponseStream()
        $file = [System.IO.File]::Open($Destination, [System.IO.FileMode]::Create, [System.IO.FileAccess]::Write)
        try {
            $stream.CopyTo($file)
        } finally {
            $file.Close()
            $stream.Close()
        }
    } finally {
        if ($null -ne $response) { $response.Close() }
    }
}

function Get-PestoHttpMessage {
    param([int]$Status)
    switch ($Status) {
        401 { return "GitHub rejected the token (401). Create a fine-grained token with Contents: Read-only for junobustos/pesto, then set GITHUB_TOKEN." }
        404 { return "GitHub returned 404. That release or file was not found. Check PESTO_RELEASE_TAG and PESTO_REPO (default junobustos/pesto)." }
        default { return "GitHub returned HTTP $Status." }
    }
}

function Save-PestoAsset {
    param([string]$Name, [string]$Destination)
    if ($env:PESTO_LOCAL_ASSETS) {
        Copy-Item -LiteralPath (Join-Path $env:PESTO_LOCAL_ASSETS $Name) -Destination $Destination -Force
        return
    }
    $repo = if ($env:PESTO_REPO) { $env:PESTO_REPO } else { 'junobustos/pesto' }
    $token = Get-PestoToken
    if ($token) {
        if ($env:PESTO_RELEASE_TAG) {
            $api = "https://api.github.com/repos/$repo/releases/tags/$($env:PESTO_RELEASE_TAG)"
        } else {
            $api = "https://api.github.com/repos/$repo/releases/latest"
        }
        $meta = Join-Path ([System.IO.Path]::GetTempPath()) ("pesto-release-" + [guid]::NewGuid().ToString() + ".json")
        Save-PestoHttp -Uri $api -Destination $meta -Headers @{
            Authorization = "Bearer $token"
            Accept        = 'application/vnd.github+json'
        }
        $release = Get-Content -Raw -LiteralPath $meta | ConvertFrom-Json
        Remove-Item -LiteralPath $meta -Force
        $asset = $release.assets | Where-Object { $_.name -eq $Name } | Select-Object -First 1
        if ($null -eq $asset) {
            Write-PestoFailure "The release did not include ${Name}. The token can read the repository, but this release has no such asset."
        }
        Save-PestoHttp -Uri "https://api.github.com/repos/$repo/releases/assets/$($asset.id)" -Destination $Destination -Headers @{
            Authorization = "Bearer $token"
            Accept        = 'application/octet-stream'
        } -StripAuthorizationOnRedirect
        return
    }
    if ($env:PESTO_RELEASE_TAG) {
        $url = "https://github.com/$repo/releases/download/$($env:PESTO_RELEASE_TAG)/$Name"
    } else {
        $url = "https://github.com/$repo/releases/latest/download/$Name"
    }
    try {
        Save-PestoHttp -Uri $url -Destination $Destination -Headers @{ Accept = 'application/octet-stream' }
    } catch {
        Write-PestoFailure "Download failed. If the repository is private, set GITHUB_TOKEN to a fine-grained read-only token."
    }
}

function Test-PestoChecksum {
    param([string]$Work, [string]$Name)
    $sums = Get-Content -LiteralPath (Join-Path $Work 'SHA256SUMS')
    $line = $sums | Where-Object { $_ -match "  $([regex]::Escape($Name))$" } | Select-Object -First 1
    if ([string]::IsNullOrWhiteSpace($line)) { Write-PestoFailure "No checksum for $Name" }
    $expected = ($line -split '\s+', 2)[0].ToLowerInvariant()
    $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $Work $Name)).Hash.ToLowerInvariant()
    if ($expected -ne $actual) { Write-PestoFailure "Checksum mismatch for $Name" }
}

function Test-PestoDocker {
    $docker = Get-Command docker -ErrorAction SilentlyContinue
    if ($null -eq $docker) {
        return 'missing'
    }
    & docker info *> $null
    if ($LASTEXITCODE -ne 0) { return 'stopped' }
    & docker compose version *> $null
    if ($LASTEXITCODE -ne 0) { return 'no-compose' }
    return 'ok'
}

function Get-PestoRuntimeHelper {
    if ($PSScriptRoot) {
        $beside = Join-Path $PSScriptRoot 'ensure-runtime.ps1'
        if (Test-Path -LiteralPath $beside) { return $beside }
    }
    $local = Join-Path (Get-Location) 'scripts\ensure-runtime.ps1'
    if (Test-Path -LiteralPath $local) { return $local }
    if ($env:PESTO_LOCAL_ASSETS) {
        $asset = Join-Path $env:PESTO_LOCAL_ASSETS 'ensure-runtime.ps1'
        if (Test-Path -LiteralPath $asset) { return $asset }
    }
    $repo = if ($env:PESTO_REPO) { $env:PESTO_REPO } else { 'junobustos/pesto' }
    $dest = Join-Path $env:TEMP 'pesto-ensure-runtime.ps1'
    if ($env:PESTO_RELEASE_TAG) {
        $url = "https://github.com/$repo/releases/download/$($env:PESTO_RELEASE_TAG)/ensure-runtime.ps1"
    } else {
        $url = "https://github.com/$repo/releases/latest/download/ensure-runtime.ps1"
    }
    try {
        Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $dest
        return $dest
    } catch {
        Write-PestoFailure "This installer cannot find the runtime helper."
    }
}

if ($NoInstallRuntime) { $env:PESTO_NO_INSTALL_RUNTIME = '1' }
$runtimeHelper = Get-PestoRuntimeHelper
$dockerState = Test-PestoDocker
if ($DryRun -or $env:PESTO_HOST_DRY_RUN -eq '1') {
    $release = if ($env:PESTO_RELEASE_TAG) { $env:PESTO_RELEASE_TAG } else { 'latest' }
    Write-Output "dry-run: os=Windows"
    Write-Output "dry-run: release=$release"
    Write-Output "dry-run: docker is $dockerState"
    if ($NoInstallRuntime -or $env:PESTO_NO_INSTALL_RUNTIME -eq '1') {
        & $runtimeHelper -DryRun -NoInstallRuntime
        Write-Output "dry-run: would not install a runtime"
    } else {
        & $runtimeHelper -DryRun
        Write-Output "dry-run: would install the runtime if it is missing"
    }
    Write-Output "dry-run: would install the host with Docker Compose"
    Write-Output "In WSL, use install-host.sh or a source checkout."
    exit 0
}

if ($NoInstallRuntime -or $env:PESTO_NO_INSTALL_RUNTIME -eq '1') {
    switch ($dockerState) {
        'missing' {
            if ($env:PESTO_HOST_FROM_APP -eq '1') {
                Write-PestoFailure "Pesto could not finish setup. Try again."
            }
            Write-PestoFailure "The container runtime is not installed. Rerun without -NoInstallRuntime, or install a Docker-compatible runtime first."
        }
        'stopped' {
            if ($env:PESTO_HOST_FROM_APP -eq '1') {
                Write-PestoFailure "Pesto could not start. Try again."
            }
            Write-PestoFailure "The container runtime is not running. Start it, then rerun this installer."
        }
        'no-compose' {
            Write-PestoFailure "The container runtime is missing Compose."
        }
    }
} else {
    Write-Output "pesto-setup: getting-ready"
    & $runtimeHelper
    if ($LASTEXITCODE -ne 0) {
        Write-PestoFailure "Pesto could not finish setup. Try again."
    }
    $dockerState = Test-PestoDocker
    if ($dockerState -ne 'ok') {
        Write-PestoFailure "Pesto could not start. Try again."
    }
}

$bytesText = (& docker info --format '{{.MemTotal}}' | Out-String).Trim()
$model = 'qwen2.5:7b'
$timeout = '300'
if ([int64]$bytesText -lt 10737418240) {
    $model = 'qwen2.5:3b'
    $timeout = '600'
    Write-Output "This computer has under 10 GiB of memory. Using $model."
}

$root = if ($env:PESTO_HOST_DIR) { $env:PESTO_HOST_DIR } else { Join-Path $env:USERPROFILE '.local\share\pesto\host' }
$work = Join-Path ([System.IO.Path]::GetTempPath()) ("pesto-host-install-" + [guid]::NewGuid().ToString())
New-Item -ItemType Directory -Force -Path $work, $root | Out-Null
Save-PestoAsset -Name 'SHA256SUMS' -Destination (Join-Path $work 'SHA256SUMS')
Save-PestoAsset -Name 'pesto-source.tar.gz' -Destination (Join-Path $work 'pesto-source.tar.gz')
Test-PestoChecksum -Work $work -Name 'pesto-source.tar.gz'

$src = Join-Path $root 'src'
if (Test-Path -LiteralPath $src) { Remove-Item -LiteralPath $src -Recurse -Force }
New-Item -ItemType Directory -Force -Path $src | Out-Null
& tar -xzf (Join-Path $work 'pesto-source.tar.gz') -C $src
if ($LASTEXITCODE -ne 0) { Write-PestoFailure "Could not unpack the host source." }

$bin = Join-Path $env:USERPROFILE '.local\bin'
New-Item -ItemType Directory -Force -Path $bin | Out-Null
Copy-Item -LiteralPath (Join-Path $src 'scripts\pesto-host.ps1') -Destination (Join-Path $bin 'pesto-host.ps1') -Force
$shim = @'
@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%USERPROFILE%\.local\bin\pesto-host.ps1" %*
'@
Set-Content -LiteralPath (Join-Path $bin 'pesto-host.cmd') -Value $shim -Encoding Ascii
$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
if ($null -eq $userPath) { $userPath = '' }
$known = $false
foreach ($part in ($userPath -split ';')) {
    if ($part.TrimEnd('\') -eq $bin.TrimEnd('\')) { $known = $true }
}
if (-not $known) {
    $updated = if ($userPath) { "$userPath;$bin" } else { $bin }
    [Environment]::SetEnvironmentVariable('Path', $updated, 'User')
}

if (-not $env:PESTO_COMPOSE_PROJECT) { $env:PESTO_COMPOSE_PROJECT = 'pesto-host' }
$project = $env:PESTO_COMPOSE_PROJECT
if ($project -notmatch '^[A-Za-z0-9][A-Za-z0-9_-]*$') {
    Write-PestoFailure "Invalid compose project."
}
$env:PESTO_PORT = '18080'
$env:PESTO_LLM_PROVIDER = 'local'
$env:PESTO_LLM_BASE_URL = 'http://ollama:11434/v1'
$env:PESTO_LLM_MODEL = $model
$env:PESTO_LLM_TIMEOUT = $timeout
$env:PESTO_RF_CONCURRENCY = '1'
Remove-Item Env:\PESTO_LLM_API_KEY -ErrorAction SilentlyContinue
Remove-Item Env:\GEMINI_API_KEY -ErrorAction SilentlyContinue

$compose = Join-Path $src 'docker-compose.yml'
if (-not $env:PESTO_IMAGE) {
    $imageTag = if ($env:PESTO_RELEASE_TAG) { $env:PESTO_RELEASE_TAG } else { 'latest' }
    $env:PESTO_IMAGE = "ghcr.io/junobustos/pesto-host:$imageTag"
}
Write-Output "pesto-setup: downloading"
Write-Output "Pulling $($env:PESTO_IMAGE)."
& docker pull $env:PESTO_IMAGE
if ($LASTEXITCODE -eq 0) {
    # Older release Compose files still name the image pesto:local.
    & docker tag $env:PESTO_IMAGE pesto:local
    if ($LASTEXITCODE -ne 0) { Write-PestoFailure "Could not tag the pulled host image." }
    Write-Output "pesto-setup: starting"
    Write-Output "Starting the host from the pulled image."
    & docker compose -p $project -f $compose up -d
} else {
    Write-Output "Could not pull $($env:PESTO_IMAGE). Building from source. The first build can take several minutes."
    & docker compose -p $project -f $compose up --build -d
}
if ($LASTEXITCODE -ne 0) { Write-PestoFailure "Docker Compose did not start the host." }

$ready = $false
for ($i = 0; $i -lt 180; $i++) {
    try {
        $health = Invoke-WebRequest -Uri 'http://127.0.0.1:18080/health' -TimeoutSec 3 -UseBasicParsing
        $body = $health.Content | ConvertFrom-Json
        if ($body.status -eq 'ok') { $ready = $true; break }
    } catch {
        Start-Sleep -Seconds 2
    }
}
if (-not $ready) {
    if ($env:PESTO_HOST_FROM_APP -eq '1') {
        Write-PestoFailure "The host did not become ready. Try again."
    }
    Write-PestoFailure "The host did not become ready. Check docker compose -p $project logs."
}

$configDir = Join-Path $env:USERPROFILE '.config\pesto'
New-Item -ItemType Directory -Force -Path $configDir | Out-Null
$keyFile = Join-Path $configDir 'host-api-key'
$reuse = $false
if (Test-Path -LiteralPath $keyFile) {
    $existing = (Get-Content -Raw -LiteralPath $keyFile).Trim()
    try {
        Invoke-WebRequest -Uri 'http://127.0.0.1:18080/tenant' -Headers @{ 'X-API-Key' = $existing } -TimeoutSec 5 -UseBasicParsing | Out-Null
        $reuse = $true
    } catch {
        $reuse = $false
    }
}

if (-not $reuse) {
    $created = (& docker compose -p $project -f $compose exec -T server python scripts/create_api_key.py local host --replace-label | Out-String)
    if ($created -notmatch '(?m)^API Key: (lk_\S+)') { Write-PestoFailure "Could not create the host key." }
    $key = $Matches[1]
    $utf8 = New-Object System.Text.UTF8Encoding $false
    [System.IO.File]::WriteAllText($keyFile, "$key`n", $utf8)
    & icacls $keyFile /inheritance:r /grant:r "${env:USERNAME}:(R,W)" | Out-Null
    $fresh = $true
} else {
    $fresh = $false
}

if ($env:PESTO_SKIP_MODEL -eq '1') {
    Write-Output "Skipping the model download."
} else {
    Write-Output "Pulling $model. The first download is large."
    & docker compose -p $project -f $compose exec -T ollama ollama pull $model
    if ($LASTEXITCODE -ne 0) { Write-PestoFailure "Could not pull $model." }
}

Write-Output ""
Write-Output "pesto-setup: ready"
Write-Output "Pesto host is ready on this computer."
Write-Output "Local URL: http://127.0.0.1:18080"
if ($fresh) {
    if ($env:PESTO_HOST_FROM_APP -ne '1') {
        Write-Output "API key: $key"
    }
    Write-Output "The key is stored at $keyFile."
} else {
    Write-Output "Using the saved host key at $keyFile. It is not printed again."
}
Write-Output "pesto-host is in $bin. Open a new terminal, then run: pesto-host status"
Write-Output "The pesto command is the Linux and macOS client. On Windows, run it inside WSL, or log in from another computer."
Write-Output "Install Tailscale: https://tailscale.com/download/windows"
Write-Output "Enable MagicDNS and HTTPS certificates, then serve localhost:18080. Do not use Tailscale Funnel."
Write-Output "Stop the host with: docker compose -p $project stop"
Write-Output "That keeps its data. Adding down -v deletes the data."
