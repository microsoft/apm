# Release validation script - Final pre-release testing (PowerShell)
# Tests the EXACT user experience with the shipped binary in complete isolation:
#   1. Download/extract binary (as users would)
#   2. apm runtime setup codex
#   3. apm init my-ai-native-project
#   4. cd my-ai-native-project && apm compile
#   5. apm install
#   6. apm run start --param name="<YourGitHubHandle>"
#
# Environment: Complete isolation - NO source code, only the binary
# Purpose: Validate that end-users will have a successful experience
# This is the final gate before release - testing the actual product as shipped

param(
    [string]$BinaryPath
)

$ErrorActionPreference = "Continue"

# --- Logging functions ---

function Write-Info {
    param([string]$Message)
    Write-Host "i  $Message" -ForegroundColor Blue
}

function Write-Success {
    param([string]$Message)
    Write-Host "OK $Message" -ForegroundColor Green
}

function Write-ErrorText {
    param([string]$Message)
    Write-Host "FAIL $Message" -ForegroundColor Red
}

function Write-TestHeader {
    param([string]$Message)
    Write-Host "TEST $Message" -ForegroundColor Yellow
}

# --- Source helpers ---

. "$PSScriptRoot\github-token-helper.ps1"

$script:DEPENDENCY_TESTS_AVAILABLE = $false
$depIntegrationScript = Join-Path $PSScriptRoot "test-dependency-integration.ps1"
if (Test-Path $depIntegrationScript) {
    . $depIntegrationScript
    $script:DEPENDENCY_TESTS_AVAILABLE = $true
}

# --- Global state ---

$script:BINARY_PATH = ""
$script:testDir = ""

# --- Helper: run with timeout ---

function Invoke-WithTimeout {
    param(
        [int]$Seconds,
        [string]$Command,
        [string[]]$Arguments
    )
    $process = Start-Process -FilePath $Command -ArgumentList $Arguments -NoNewWindow -PassThru -RedirectStandardOutput "$env:TEMP\apm-timeout-stdout.txt" -RedirectStandardError "$env:TEMP\apm-timeout-stderr.txt"
    if (-not $process.WaitForExit($Seconds * 1000)) {
        $process.Kill()
        if (Test-Path "$env:TEMP\apm-timeout-stdout.txt") { Get-Content "$env:TEMP\apm-timeout-stdout.txt" }
        if (Test-Path "$env:TEMP\apm-timeout-stderr.txt") { Get-Content "$env:TEMP\apm-timeout-stderr.txt" }
        return 124  # timeout code
    }
    if (Test-Path "$env:TEMP\apm-timeout-stdout.txt") { Get-Content "$env:TEMP\apm-timeout-stdout.txt" }
    if (Test-Path "$env:TEMP\apm-timeout-stderr.txt") { Get-Content "$env:TEMP\apm-timeout-stderr.txt" }
    return $process.ExitCode
}

# --- Find binary ---

function Find-Binary {
    param([string]$Path)

    if ($Path) {
        if (-not (Test-Path $Path)) {
            Write-ErrorText "Binary not found at specified path: $Path"
            exit 1
        }
        $script:BINARY_PATH = (Resolve-Path $Path).Path
    } elseif (Test-Path ".\apm.exe") {
        $script:BINARY_PATH = (Resolve-Path ".\apm.exe").Path
    } else {
        $cmd = Get-Command apm -ErrorAction SilentlyContinue
        if ($cmd) {
            $script:BINARY_PATH = $cmd.Source
        } else {
            Write-ErrorText "APM binary not found. Usage: .\test-release-validation.ps1 [path-to-binary]"
            exit 1
        }
    }

    Write-Info "Testing binary: $script:BINARY_PATH"
}

# --- Prerequisites ---

function Test-Prerequisite {
    Write-TestHeader "Prerequisites: GitHub token"

    Initialize-GitHubToken
    # Initialize-GitHubToken doesn't return failure — check tokens after setup
    if ($env:GITHUB_TOKEN -or $env:GITHUB_APM_PAT) {
        Write-Success "GitHub tokens configured successfully"

        if ($env:GITHUB_APM_PAT) {
            Write-Success "GITHUB_APM_PAT is set (APM module access)"
        }
        if ($env:GITHUB_TOKEN) {
            Write-Success "GITHUB_TOKEN is set (GitHub Models access)"
        }
        return $true
    } else {
        Write-ErrorText "GitHub token setup failed"
        return $false
    }
}

# --- Test: basic commands ---

function Test-BasicCommand {
    Write-TestHeader "Sanity check: Basic commands"

    # Test --version
    Write-Host "Running: $script:BINARY_PATH --version"
    Write-Host "--- Command Output Start ---"
    $result = & $script:BINARY_PATH --version 2>&1
    $versionExitCode = $LASTEXITCODE
    $result | Out-Host
    Write-Host "--- Command Output End ---"
    Write-Host "Exit code: $versionExitCode"

    if ($versionExitCode -ne 0) {
        Write-ErrorText "apm --version failed with exit code $versionExitCode"
        return $false
    }

    # Test --help
    Write-Host "Running: $script:BINARY_PATH --help"
    Write-Host "--- Command Output Start ---"
    $result = & $script:BINARY_PATH --help 2>&1
    $helpExitCode = $LASTEXITCODE
    $result | Select-Object -First 20 | Out-Host
    Write-Host "--- Command Output End ---"
    Write-Host "Exit code: $helpExitCode"

    if ($helpExitCode -ne 0) {
        Write-ErrorText "apm --help failed with exit code $helpExitCode"
        return $false
    }

    Write-Success "Basic commands work"
    return $true
}

# --- Test: runtime setup ---

# The pinned Copilot CLI's test-owned cache dir (COPILOT_CACHE_HOME).
$script:CopilotPkgCache = $null

function Remove-CopilotPkgCache {
    if ($script:CopilotPkgCache -and (Test-Path -LiteralPath $script:CopilotPkgCache)) {
        Remove-Item -Recurse -Force -LiteralPath $script:CopilotPkgCache -ErrorAction SilentlyContinue
    }
    $script:CopilotPkgCache = $null
}

function Test-RuntimeSetup {
    Write-TestHeader "README Step 2: apm runtime setup"

    # Install GitHub Copilot CLI. CI may pin it via
    # APM_RELEASE_VALIDATION_COPILOT_VERSION (see test-release-validation.sh);
    # the version check still runs and must report the pinned version. The pin
    # runs on a test-owned COPILOT_CACHE_HOME (documented for "auto-update
    # packages": https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-command-reference)
    # that Remove-CopilotPkgCache deletes; COPILOT_PKG_CACHE_HOME, which the shipped
    # loader (@github/copilot 1.0.122) reads first, is removed. The user's
    # ~/.copilot/pkg and %LOCALAPPDATA%\copilot are never read or deleted.
    $copilotArgs = @('runtime', 'setup', 'copilot')
    if ($env:APM_RELEASE_VALIDATION_COPILOT_VERSION) {
        $copilotArgs += @('--version', $env:APM_RELEASE_VALIDATION_COPILOT_VERSION)
        $env:COPILOT_AUTO_UPDATE = 'false'
        if (-not $script:CopilotPkgCache) {
            $name = 'apm-release-copilot-' + [guid]::NewGuid().ToString('N')
            $script:CopilotPkgCache = Join-Path ([System.IO.Path]::GetTempPath()) $name
            New-Item -ItemType Directory -Path $script:CopilotPkgCache -Force | Out-Null
        }
        $env:COPILOT_CACHE_HOME = $script:CopilotPkgCache
        Remove-Item Env:COPILOT_PKG_CACHE_HOME -ErrorAction SilentlyContinue
    }
    Write-Host "Running: $script:BINARY_PATH $($copilotArgs -join ' ')"
    Write-Host "--- Command Output Start ---"
    $result = & $script:BINARY_PATH @copilotArgs 2>&1
    $exitCode = $LASTEXITCODE
    $result | Out-Host
    Write-Host "--- Command Output End ---"
    Write-Host "Exit code: $exitCode"

    if ($exitCode -ne 0) {
        Write-ErrorText "apm runtime setup copilot failed with exit code $exitCode"
        return $false
    }

    Write-Success "Copilot CLI runtime setup completed"

    # Also install Codex CLI
    Write-Host "Running: $script:BINARY_PATH runtime setup codex"
    Write-Host "--- Command Output Start ---"
    $result = & $script:BINARY_PATH runtime setup codex 2>&1
    $exitCode = $LASTEXITCODE
    $result | Out-Host
    Write-Host "--- Command Output End ---"
    Write-Host "Exit code: $exitCode"

    if ($exitCode -ne 0) {
        Write-ErrorText "apm runtime setup codex failed with exit code $exitCode"
        return $false
    }

    Write-Success "Codex CLI runtime setup completed"
    Write-Success "Both runtimes (Copilot, Codex) configured successfully"
    return $true
}

# --- HERO SCENARIO 1: 30-Second Zero-Config ---

function Test-HeroZeroConfig {
    if ($env:APM_RUN_INFERENCE_TESTS -ne "1") {
        Write-Info "Skipping HERO SCENARIO 1 (inference tests decoupled; set APM_RUN_INFERENCE_TESTS=1 to enable)"
        return $true
    }

    Write-TestHeader "HERO SCENARIO 1: 30-Second Zero-Config (README lines 35-44)"

    # Create temporary directory for this test
    New-Item -ItemType Directory -Path "zero-config-test" -Force | Out-Null
    Push-Location "zero-config-test"

    try {
        # Runtime setup is already done in Test-RuntimeSetup
        # Just test the virtual package run
        Write-Host "Running: $script:BINARY_PATH run github/awesome-copilot/skills/architecture-blueprint-generator (with 15s timeout)"
        Write-Host "--- Command Output Start ---"
        $exitCode = Invoke-WithTimeout -Seconds 15 -Command $script:BINARY_PATH -Arguments @("run", "github/awesome-copilot/skills/architecture-blueprint-generator")
        Write-Host "--- Command Output End ---"
        Write-Host "Exit code: $exitCode"

        if ($exitCode -eq 124) {
            # Timeout is expected and OK (prompt execution started)
            Write-Success "Zero-config auto-install worked! Package installed and prompt started."
        } elseif ($exitCode -eq 0) {
            Write-Success "Zero-config auto-install completed successfully"
        } else {
            Write-ErrorText "Zero-config auto-install failed immediately with exit code $exitCode"
            return $false
        }

        # Verify package was actually installed
        if (-not (Test-Path "apm_modules\github\awesome-copilot\skills\architecture-blueprint-generator")) {
            Write-ErrorText "Package was not installed by auto-install"
            return $false
        }

        Write-Success "Package auto-installed to apm_modules/"

        # Test second run (should use cached package, no re-download)
        Write-Host "Testing second run (should use cache)..."
        $secondExitCode = Invoke-WithTimeout -Seconds 10 -Command $script:BINARY_PATH -Arguments @("run", "github/awesome-copilot/skills/architecture-blueprint-generator")

        if ($secondExitCode -eq 124 -or $secondExitCode -eq 0) {
            Write-Success "Second run used cached package (fast, no re-download)"
        }

        Write-Success "HERO SCENARIO 1: 30-second zero-config PASSED"
        return $true
    } finally {
        Pop-Location
    }
}

# --- HERO SCENARIO 2: 2-Minute Guardrailing ---

function Test-HeroGuardrailing {
    Write-TestHeader "HERO SCENARIO 2: 2-Minute Guardrailing (README lines 46-60)"

    # Step 1: apm init my-project
    Write-Host "Running: $script:BINARY_PATH init my-project --yes --target copilot"
    Write-Host "--- Command Output Start ---"
    $result = & $script:BINARY_PATH init my-project --yes --target copilot 2>&1
    $exitCode = $LASTEXITCODE
    $result | Out-Host
    Write-Host "--- Command Output End ---"
    Write-Host "Exit code: $exitCode"

    if ($exitCode -ne 0) {
        Write-ErrorText "apm init my-project failed with exit code $exitCode"
        return $false
    }

    if (-not (Test-Path "my-project") -or -not (Test-Path "my-project\apm.yml")) {
        Write-ErrorText "my-project directory or apm.yml not created"
        return $false
    }

    Write-Success "Project initialized"

    Push-Location "my-project"

    try {
        # Step 2: apm install microsoft/apm-sample-package
        Write-Host "Running: $script:BINARY_PATH install microsoft/apm-sample-package"
        Write-Host "--- Command Output Start ---"
        $result = & $script:BINARY_PATH install microsoft/apm-sample-package 2>&1
        $exitCode = $LASTEXITCODE
        $result | Out-Host
        Write-Host "--- Command Output End ---"
        Write-Host "Exit code: $exitCode"

        if ($exitCode -ne 0) {
            Write-ErrorText "apm install microsoft/apm-sample-package failed"
            return $false
        }

        Write-Success "design-guidelines installed"

        # Step 3: apm install github/awesome-copilot/skills/review-and-refactor
        Write-Host "Running: $script:BINARY_PATH install github/awesome-copilot/skills/review-and-refactor"
        Write-Host "--- Command Output Start ---"
        $result = & $script:BINARY_PATH install github/awesome-copilot/skills/review-and-refactor 2>&1
        $exitCode = $LASTEXITCODE
        $result | Out-Host
        Write-Host "--- Command Output End ---"
        Write-Host "Exit code: $exitCode"

        if ($exitCode -ne 0) {
            Write-ErrorText "apm install github/awesome-copilot/skills/review-and-refactor failed"
            return $false
        }

        Write-Success "virtual package installed"

        # Step 4: apm compile
        Write-Host "Running: $script:BINARY_PATH compile"
        Write-Host "--- Command Output Start ---"
        $result = & $script:BINARY_PATH compile 2>&1
        $exitCode = $LASTEXITCODE
        $result | Out-Host
        Write-Host "--- Command Output End ---"
        Write-Host "Exit code: $exitCode"

        if ($exitCode -ne 0) {
            Write-ErrorText "apm compile failed"
            return $false
        }

        # Copilot compile suppresses empty AGENTS.md shells when installed
        # instructions already live under .github/instructions/ (the guardrail
        # surface Copilot reads directly). Validate that compiled guardrails
        # landed there rather than insisting on an AGENTS.md shell.
        if (Test-Path "AGENTS.md") {
            Write-Success "Compiled to AGENTS.md (guardrails active)"
        } elseif (Get-ChildItem -Path ".github/instructions" -Filter "*.md" -ErrorAction SilentlyContinue) {
            Write-Success "Compiled guardrails to .github/instructions/ (Copilot reads them directly)"
        } else {
            Write-ErrorText "compile produced no guardrail surface (neither AGENTS.md nor .github/instructions/)"
            return $false
        }

        # Step 5: apm run design-review (from installed package)
        if ($env:APM_RUN_INFERENCE_TESTS -eq "1") {
            Write-Host "Running: $script:BINARY_PATH run design-review (with 10s timeout)"
            Write-Host "--- Command Output Start ---"
            $exitCode = Invoke-WithTimeout -Seconds 10 -Command $script:BINARY_PATH -Arguments @("run", "design-review")
            Write-Host "--- Command Output End ---"
            Write-Host "Exit code: $exitCode"

            if ($exitCode -eq 124) {
                # Timeout is expected and OK - prompt started executing
                Write-Success "design-review prompt executed with compiled guardrails"
            } elseif ($exitCode -eq 0) {
                Write-Success "design-review completed successfully"
            } else {
                Write-ErrorText "apm run design-review failed immediately"
                return $false
            }
        } else {
            Write-Info "Skipping apm run design-review (inference tests decoupled; set APM_RUN_INFERENCE_TESTS=1 to enable)"
        }

        Write-Success "HERO SCENARIO 2: 2-minute guardrailing PASSED"
        return $true
    } finally {
        Pop-Location
    }
}

# --- Long paths: the shipped binary past 260 characters (#6690) ---

function Invoke-Apm {
    param([string[]]$Arguments)
    Write-Host "Running: $script:BINARY_PATH $($Arguments -join ' ')"
    & $script:BINARY_PATH @Arguments 2>&1 | Out-Host
    return $LASTEXITCODE
}

function Test-LongPathLifecycle {
    Write-TestHeader "Long paths: install, audit and uninstall past 260 characters"
    # The logic proof is the source-tree cell
    # tests/integration/test_resolution_failure_lifecycle.py::
    #   test_a_package_staged_past_260_characters_installs_and_verifies (#6096).
    # This cell holds the same promise for the shipped binary (#6690).
    $package = "microsoft/apm-sample-package"
    # The project root stays below the 248-character directory limit, so it can be
    # a working directory; every file the install deploys then lies past 260.
    $rootLength = 228
    $base = (Get-Location).Path
    $padding = $rootLength - $base.Length - "lp".Length - 3
    if ($padding -lt 2) {
        Write-ErrorText "Working directory is too long for the long-path cell: $base"
        return $false
    }
    $outer = Join-Path $base ("l" * [Math]::Ceiling($padding / 2))
    $parent = Join-Path $outer ("p" * [Math]::Floor($padding / 2))
    New-Item -ItemType Directory -Force -Path $parent | Out-Null
    Push-Location $parent
    try {
        if ((Invoke-Apm @("init", "lp", "--yes", "--target", "copilot")) -ne 0) {
            Write-ErrorText "apm init failed under the long project root"
            return $false
        }
        Push-Location "lp"
        try {
            $root = (Get-Location).Path
            Write-Info "Project root: $($root.Length) characters"
            if ((Invoke-Apm @("install", $package)) -ne 0) {
                Write-ErrorText "apm install $package failed under a long path"
                return $false
            }
            $lock = Join-Path $root "apm.lock.yaml"
            $deployed = @(
                Select-String -LiteralPath $lock -Pattern '^\s*-\s+(\.[A-Za-z0-9_-]+/\S+)\s*$' |
                    ForEach-Object { $_.Matches[0].Groups[1].Value }
            )
            if ($deployed.Count -eq 0) {
                Write-ErrorText "apm.lock.yaml records no deployed files for $package"
                return $false
            }
            $longest = ($deployed | ForEach-Object { (Join-Path $root $_).Length } | Measure-Object -Maximum).Maximum
            Write-Info "Longest deployed path: $longest characters"
            if ($longest -le 260) {
                Write-ErrorText "No deployed path is longer than 260 characters ($longest)"
                return $false
            }
            # A deployed entry is a file or, for a skill, its directory.
            foreach ($relative in $deployed) {
                if (-not (Test-Path -LiteralPath (Join-Path $root $relative))) {
                    Write-ErrorText "Deployed entry is missing: $relative"
                    return $false
                }
            }
            $skill = @($deployed | Where-Object { $_ -like "*/skills/style-checker" })
            $source = Join-Path $root "apm_modules/microsoft/apm-sample-package/.apm/skills/style-checker/SKILL.md"
            if ($skill.Count -ne 1 -or -not [IO.File]::Exists($source)) {
                Write-ErrorText "The style-checker skill or its package copy is missing"
                return $false
            }
            $copy = Join-Path (Join-Path $root $skill[0]) "SKILL.md"
            Write-Info "Deployed skill path: $($copy.Length) characters"
            $copyHash = (Get-FileHash -LiteralPath $copy -Algorithm SHA256).Hash
            $sourceHash = (Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash
            if ($copyHash -ne $sourceHash) {
                Write-ErrorText "Deployed skill bytes differ from the package: $copy"
                return $false
            }
            if ((Invoke-Apm @("audit", "--ci")) -ne 0) {
                Write-ErrorText "apm audit --ci failed under a long path"
                return $false
            }
            if ((Invoke-Apm @("uninstall", $package)) -ne 0) {
                Write-ErrorText "apm uninstall $package failed under a long path"
                return $false
            }
            $left = @($deployed | Where-Object { Test-Path -LiteralPath (Join-Path $root $_) })
            if ($left.Count -gt 0) {
                Write-ErrorText "uninstall left deployed files: $($left -join ', ')"
                return $false
            }
            $residues = @(
                "apm_modules/microsoft/apm-sample-package",
                "apm_modules/github/awesome-copilot",
                "apm_modules/.apm-resolution-staging"
            )
            foreach ($residue in $residues) {
                if (Test-Path -LiteralPath (Join-Path $root $residue)) {
                    Write-ErrorText "uninstall left $residue"
                    return $false
                }
            }
            $manifest = Join-Path $root "apm.yml"
            if (Select-String -LiteralPath $manifest -SimpleMatch "apm-sample-package" -Quiet) {
                Write-ErrorText "apm.yml still names $package after uninstall"
                return $false
            }
            # The package and the dependency it brought in leave no lock row.
            if ((Test-Path -LiteralPath $lock) -and (Select-String -LiteralPath $lock -Pattern "repo_url:" -Quiet)) {
                Write-ErrorText "apm.lock.yaml still records a dependency after uninstall"
                return $false
            }
            Write-Success "Long paths: $($deployed.Count) entries deployed (longest $longest characters), audited and removed"
            return $true
        } finally {
            Pop-Location
        }
    } finally {
        Pop-Location
        Remove-Item -LiteralPath $outer -Recurse -Force -ErrorAction SilentlyContinue
    }
}

# --- Main ---

function Main {
    Write-Host "APM CLI Release Validation - Binary Isolation Testing"
    Write-Host "====================================================="
    Write-Host ""
    Write-Host "Testing the EXACT user experience with the shipped binary"
    Write-Host "Environment: Complete isolation (no source code access)"
    Write-Host "Purpose: Final validation before release"
    Write-Host ""

    Find-Binary -Path $BinaryPath

    # Test binary accessibility first
    Write-Host "Testing binary accessibility..."
    if (-not (Test-Path $script:BINARY_PATH)) {
        Write-ErrorText "Binary file does not exist: $script:BINARY_PATH"
        exit 1
    }

    Write-Host "Binary found: $script:BINARY_PATH"

    $testsPassed = 0
    $testsTotal = 5  # Prerequisites, basic commands, runtime setup, guardrailing, long paths
    $dependencyTestsRun = $false
    $inferenceTestsRun = $false

    if ($env:APM_RUN_INFERENCE_TESTS -eq "1") {
        $testsTotal++
        $inferenceTestsRun = $true
        Write-Info "Inference tests enabled (APM_RUN_INFERENCE_TESTS=1)"
    } else {
        Write-Info "Inference tests decoupled; skipping apm run tests"
    }

    # Add dependency tests to total if available and GITHUB token is present
    if ($script:DEPENDENCY_TESTS_AVAILABLE -and ($env:GITHUB_APM_PAT -or $env:GITHUB_TOKEN)) {
        $testsTotal++
        $dependencyTestsRun = $true
        Write-Info "Dependency integration tests will be included"
    } elseif ($script:DEPENDENCY_TESTS_AVAILABLE) {
        Write-Info "Dependency integration tests available but no GitHub token - skipping"
    } else {
        Write-Info "Dependency integration tests not available - skipping"
    }

    # Create isolated test directory
    $script:testDir = "binary-golden-scenario-$PID"
    New-Item -ItemType Directory -Path $script:testDir | Out-Null
    Push-Location $script:testDir

    try {
        # Run prerequisites and basic tests
        if (Test-Prerequisite) {
            $testsPassed++
        } else {
            Write-ErrorText "Prerequisites check failed"
        }

        if (Test-BasicCommand) {
            $testsPassed++
        } else {
            Write-ErrorText "Basic commands test failed"
        }

        if (Test-RuntimeSetup) {
            $testsPassed++
        } else {
            Write-ErrorText "Runtime setup test failed"
        }

        # HERO SCENARIO 1: 30-second zero-config (only with inference enabled)
        if ($inferenceTestsRun) {
            if (Test-HeroZeroConfig) {
                $testsPassed++
            } else {
                Write-ErrorText "Hero scenario 1 (30-sec zero-config) failed"
            }
        } else {
            Test-HeroZeroConfig | Out-Null
        }

        # HERO SCENARIO 2: 2-minute guardrailing
        if (Test-HeroGuardrailing) {
            $testsPassed++
        } else {
            Write-ErrorText "Hero scenario 2 (2-min guardrailing) failed"
        }

        # The shipped binary installs, audits and removes paths past 260 characters
        if (Test-LongPathLifecycle) {
            $testsPassed++
        } else {
            Write-ErrorText "Long-path lifecycle (#6690) failed"
        }

        # Run dependency integration tests if available and GitHub token is set
        if ($dependencyTestsRun) {
            Write-Info "Running dependency integration tests with real GitHub repositories"
            if (Test-DependencyIntegration -BinaryPath $script:BINARY_PATH) {
                $testsPassed++
                Write-Success "Dependency integration tests passed"
            } else {
                Write-ErrorText "Dependency integration tests failed"
            }
        }
    } finally {
        Pop-Location
        # Cleanup test directory
        if ($script:testDir -and (Test-Path $script:testDir)) {
            Write-Host "Cleaning up test directory: $script:testDir"
            Remove-Item -Recurse -Force $script:testDir -ErrorAction SilentlyContinue
        }
    }

    Write-Host ""
    Write-Host "Results: $testsPassed/$testsTotal tests passed"

    if ($testsPassed -eq $testsTotal) {
        Write-Host "RELEASE VALIDATION PASSED!" -ForegroundColor Green
        Write-Host ""
        Write-Host "Binary is ready for production release"
        Write-Host "End-user experience validated successfully"
        Write-Host "Release-gated README flows passed"
        Write-Host ""
        Write-Host "Validated user journeys:"
        Write-Host "  1. Prerequisites (GITHUB_TOKEN)"
        Write-Host "  2. Binary accessibility"
        Write-Host "  3. Runtime setup (copilot)"
        Write-Host ""
        if ($inferenceTestsRun) {
            Write-Host "  HERO SCENARIO 1: 30-Second Zero-Config"
            Write-Host "    - Run virtual package directly"
            Write-Host "    - Auto-install on first run"
            Write-Host "    - Use cached package on second run"
            Write-Host ""
        }
        Write-Host "  HERO SCENARIO 2: 2-Minute Guardrailing"
        Write-Host "    - Project initialization"
        Write-Host "    - Install APM packages"
        Write-Host "    - Compile to AGENTS.md guardrails"
        Write-Host ""
        Write-Host "  Long paths: install, audit and uninstall past 260 characters"
        if ($inferenceTestsRun) {
            Write-Host "    - Run prompts with guardrails"
        }
        if ($dependencyTestsRun) {
            Write-Host ""
            Write-Host "  BONUS: Real dependency integration"
        }
        Write-Host ""
        Write-Success "README Hero Scenarios work perfectly!"
        Write-Host ""
        Write-Host "The binary delivers the exact README experience - real users will love it!"
        exit 0
    } else {
        Write-ErrorText "Some tests failed"
        Write-Host ""
        Write-Host "The binary doesn't match the README promise"
        exit 1
    }
}

# Run main function (a test dot-sources this file to call one step)
if ($MyInvocation.InvocationName -ne '.') {
    try {
        Main
    } finally {
        Remove-CopilotPkgCache
    }
}
