# Common utilities for runtime setup scripts (Windows PowerShell)

$ErrorActionPreference = "Stop"

# Logging functions
function Write-Info { param([string]$Message) Write-Host "[INFO] $Message" -ForegroundColor Blue }
function Write-Success { param([string]$Message) Write-Host "[OK] $Message" -ForegroundColor Green }
function Write-WarningText { param([string]$Message) Write-Host "[WARN] $Message" -ForegroundColor Yellow }
function Write-ErrorText { param([string]$Message) Write-Host "[ERROR] $Message" -ForegroundColor Red }

# Setup reports success only when the installed runtime runs (#6582): one
# --version probe, judged by its native exit code; a failure exits non-zero.
# With -Expected, the probe must also report exactly that version as a word.
function Assert-Runnable {
    param(
        [string]$Binary,
        [string]$Name,
        [string]$Remedy,
        [string]$Expected = ""
    )
    # Native stderr must not throw under "Stop": only the exit code decides.
    $ErrorActionPreference = "Continue"
    $version = $null
    try {
        $version = (& $Binary --version 2>&1 | Out-String).Trim()
        $code = $LASTEXITCODE
    } catch {
        $version = $_.Exception.Message
        $code = 1
    }
    if ($code -eq 0 -and $Expected) {
        $words = @($version -split '\s+' | ForEach-Object { $_.TrimEnd('.').TrimStart('v') })
        if (-not ($words -contains $Expected)) {
            Write-ErrorText "$Name runs but reports '$version', not the requested version $Expected"
            Write-Info $Remedy
            exit 1
        }
    }
    if ($code -eq 0) {
        Write-Success "$Name installed successfully! Version: $version"
        return
    }
    Write-ErrorText "$Name was installed but its version check failed (exit $code): $version"
    Write-Info $Remedy
    Write-Info "Troubleshooting: https://microsoft.github.io/apm/reference/cli/runtime/"
    exit 1
}

# Platform detection
function Get-Platform {
    $arch = [System.Runtime.InteropServices.RuntimeInformation]::ProcessArchitecture
    switch ($arch) {
        "X64"   { $script:DETECTED_PLATFORM = "windows-x86_64" }
        "Arm64" { $script:DETECTED_PLATFORM = "windows-arm64" }
        default {
            Write-ErrorText "Unsupported architecture: $arch"
            exit 1
        }
    }
    Write-Info "Detected platform: $script:DETECTED_PLATFORM"
}

# Create APM runtime directory
function Initialize-ApmRuntimeDir {
    $runtimeDir = Join-Path (Join-Path $env:USERPROFILE ".apm") "runtimes"
    if (-not (Test-Path $runtimeDir)) {
        Write-Info "Creating APM runtime directory: $runtimeDir"
        New-Item -ItemType Directory -Force -Path $runtimeDir | Out-Null
    }
}

# Add APM runtimes to user PATH if not already present
function Update-UserPath {
    $runtimeDir = Join-Path (Join-Path $env:USERPROFILE ".apm") "runtimes"

    # Update current session PATH
    if ($env:PATH -notlike "*$runtimeDir*") {
        $env:PATH = "$runtimeDir;$env:PATH"
        Write-Info "Added $runtimeDir to current session PATH"
    }

    # Persist to user PATH
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    if ($userPath -notlike "*$runtimeDir*") {
        $newPath = "$runtimeDir;$userPath"
        [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
        Write-Info "Added $runtimeDir to persistent user PATH"
    } else {
        Write-Info "PATH already configured for $runtimeDir"
    }

    Write-Success "Runtime binaries are now available!"
}

# Download file using Invoke-WebRequest
function Save-File {
    param(
        [string]$Url,
        [string]$Output,
        [string]$Description = "file",
        [hashtable]$Headers = @{}
    )

    Write-Info "Downloading $Description from $Url"
    $params = @{
        Uri             = $Url
        OutFile         = $Output
        UseBasicParsing = $true
    }
    if ($Headers.Count -gt 0) {
        $params["Headers"] = $Headers
    }
    # Retry transient failures only (no HTTP response, 408, 429, 5xx), like
    # curl --retry in setup-common.sh; a 404 or other client error fails at once.
    $maxAttempts = 3
    for ($attempt = 1; $attempt -le $maxAttempts; $attempt++) {
        try {
            Invoke-WebRequest @params
            return
        } catch {
            $status = $null
            if ($_.Exception.Response) {
                $status = [int]$_.Exception.Response.StatusCode
            }
            $transient = ($null -eq $status) -or ($status -eq 408) -or ($status -eq 429) -or ($status -ge 500)
            if (Test-Path -LiteralPath $Output) {
                Remove-Item -LiteralPath $Output -Force -ErrorAction SilentlyContinue
            }
            $reason = $_.Exception.Message.TrimEnd('.')
            if (-not $transient) {
                Write-ErrorText "Download of $Description failed (not retried): $reason"
                throw
            }
            if ($attempt -eq $maxAttempts) {
                Write-ErrorText "Download of $Description failed after $maxAttempts attempts: $reason"
                throw
            }
            Write-Info "Download of $Description failed (attempt $attempt of $maxAttempts): $reason. Retrying..."
            Start-Sleep -Seconds (2 * $attempt)
        }
    }
}

# Verify binary exists
function Test-Binary {
    param(
        [string]$BinaryPath,
        [string]$BinaryName
    )

    if (-not (Test-Path $BinaryPath)) {
        Write-ErrorText "$BinaryName binary not found at $BinaryPath"
        exit 1
    }

    Write-Success "$BinaryName binary installed and verified"
}
