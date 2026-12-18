# #7056: with LongPathsEnabled=0, a git: + path: dependency whose cache checkout
# holds a path of 260+ characters installs, as git clone of the same commit does.
# Run on a Windows runner AFTER LongPathsEnabled=0 is set (a new process reads it).
param([string]$CacheRoot = 'C:\apm-repro\cache-000000000000000000000')
$ErrorActionPreference = 'Stop'

$value = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem').LongPathsEnabled
if ($value -ne 0) { throw "LongPathsEnabled is $value; the repro needs 0 (hosted runners default to 1)" }
$probe = & uv run --frozen python -c "import ctypes; print(ctypes.windll.ntdll.RtlAreLongPathsEnabled())"
if ($probe.Trim() -ne '0') { throw "python still sees long paths enabled ($probe)" }

$project = 'C:\apm-repro\project'
Remove-Item -Recurse -Force 'C:\apm-repro' -ErrorAction SilentlyContinue
New-Item -ItemType Directory $project | Out-Null
@'
name: apm-long-path-repro
version: 1.0.0
targets:
  - copilot
dependencies:
  apm:
    - git: https://github.com/microsoft/apm.git
      ref: v0.42.0
      path: packages/autopilot/autopilot-issue-delivery-worker
'@ | Set-Content -Encoding ascii (Join-Path $project 'apm.yml')

$env:APM_CACHE_DIR = $CacheRoot
$apm = Join-Path $env:GITHUB_WORKSPACE '.venv\Scripts\apm.exe'
Push-Location $project
try {
    & $apm install --no-policy
    $code = $LASTEXITCODE
} finally {
    Pop-Location
}
$longest = (Get-ChildItem -Recurse -File -LiteralPath "\\?\$CacheRoot\git" |
    ForEach-Object { $_.FullName.Length - 4 } | Measure-Object -Maximum).Maximum
Write-Host "longest cache path: $longest characters"
if ($longest -lt 260) { throw "the cache checkout never reached 260 characters ($longest)" }
if ($code -ne 0) { throw "apm install exited $code with LongPathsEnabled=0 (#7056)" }
$skill = Join-Path $project 'apm_modules'
$deployed = Get-ChildItem -Recurse -File -LiteralPath "\\?\$skill" -Filter 'acceptance-observer.md'
if (-not $deployed) { throw "acceptance-observer.md was not installed" }
Write-Host "[+] installed with LongPathsEnabled=0 and a $($CacheRoot.Length)-character cache root"
