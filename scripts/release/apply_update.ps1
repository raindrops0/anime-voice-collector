# Applies a staged update created by `avoc` (or `avoc update`) for the Windows zip download.
# Intended to be copied to %TEMP% before running so it can safely replace files inside Root,
# including scripts/release/apply_update.ps1, start.bat, and uv.exe.

param(
    [Parameter(Mandatory = $true)]
    [string]$Root,
    [Parameter(Mandatory = $true)]
    [string]$Pending,
    [int]$WaitPid = 0,
    [switch]$NoRestart
)

$ErrorActionPreference = 'Stop'

function Test-ProtectedPath {
    param([string]$RelPath)
    $norm = $RelPath.Replace('\', '/').TrimStart('/')
    $first = ($norm -split '/')[0].ToLowerInvariant()
    if ($first -in @('.venv', '.runtime', '.git', 'workspace', 'data', 'out', 'private')) {
        return $true
    }
    if ($first -like 'workspace-*') {
        return $true
    }
    return $false
}

$rootPath = (Resolve-Path $Root).Path
$updatesDir = Join-Path $rootPath '.runtime\updates'
New-Item -ItemType Directory -Force $updatesDir | Out-Null
$errorLog = Join-Path $updatesDir 'last-error.txt'

if ($WaitPid -gt 0) {
    $deadline = (Get-Date).AddSeconds(30)
    while ((Get-Date) -lt $deadline) {
        if (-not (Get-Process -Id $WaitPid -ErrorAction SilentlyContinue)) { break }
        Start-Sleep -Milliseconds 250
    }
}

if (-not (Test-Path $Pending)) {
    throw "Pending update file not found: $Pending"
}

$pendingData = Get-Content -Raw -Encoding UTF8 $Pending | ConvertFrom-Json
$stagingDir = [string]$pendingData.staging_dir
$targetVersion = [string]$pendingData.target_version
$zipPath = [string]$pendingData.zip_path

if (-not (Test-Path $stagingDir)) {
    throw "Staging directory not found: $stagingDir"
}

$oldManifestPath = Join-Path $rootPath 'release-manifest.json'
$newManifestPath = Join-Path $stagingDir 'release-manifest.json'

$oldFiles = @()
if (Test-Path $oldManifestPath) {
    $oldJson = Get-Content -Raw -Encoding UTF8 $oldManifestPath | ConvertFrom-Json
    if ($oldJson.files) {
        $oldFiles = @($oldJson.files.PSObject.Properties.Name)
    }
}

$newFiles = @()
if (Test-Path $newManifestPath) {
    $newJson = Get-Content -Raw -Encoding UTF8 $newManifestPath | ConvertFrom-Json
    if ($newJson.files) {
        $newFiles = @($newJson.files.PSObject.Properties.Name)
    }
} else {
    $stagingPrefix = $stagingDir.TrimEnd('\', '/') + [System.IO.Path]::DirectorySeparatorChar
    $newFiles = Get-ChildItem -Path $stagingDir -Recurse -File | ForEach-Object {
        $_.FullName.Substring($stagingPrefix.Length).Replace('\', '/')
    }
}

$timestamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backupDir = Join-Path $updatesDir "backup-$timestamp"
New-Item -ItemType Directory -Force $backupDir | Out-Null

$backedUp = New-Object System.Collections.Generic.List[string]
$createdNew = New-Object System.Collections.Generic.List[string]

function Copy-WithBackup {
    param([string]$RelPath)
    if (Test-ProtectedPath $RelPath) { return }
    $src = Join-Path $stagingDir $RelPath
    if (-not (Test-Path $src)) { return }
    $dst = Join-Path $rootPath $RelPath
    if (Test-Path $dst) {
        $bak = Join-Path $backupDir $RelPath
        New-Item -ItemType Directory -Force (Split-Path $bak -Parent) | Out-Null
        Copy-Item -Path $dst -Destination $bak -Force
        $backedUp.Add($RelPath)
    } else {
        $createdNew.Add($RelPath)
    }
    New-Item -ItemType Directory -Force (Split-Path $dst -Parent) | Out-Null
    Copy-Item -Path $src -Destination $dst -Force
}

try {
    Write-Host "Applying update to v$targetVersion..."

    foreach ($rel in $newFiles) {
        Copy-WithBackup $rel
    }
    if (Test-Path $newManifestPath) {
        Copy-WithBackup 'release-manifest.json'
    }

    # Remove files that existed in the old release manifest but were removed in the new release.
    $newSet = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
    foreach ($rel in $newFiles) { [void]$newSet.Add($rel) }
    [void]$newSet.Add('release-manifest.json')

    foreach ($rel in $oldFiles) {
        if ($newSet.Contains($rel) -or (Test-ProtectedPath $rel)) { continue }
        $dst = Join-Path $rootPath $rel
        if (Test-Path $dst) {
            $bak = Join-Path $backupDir $rel
            New-Item -ItemType Directory -Force (Split-Path $bak -Parent) | Out-Null
            Copy-Item -Path $dst -Destination $bak -Force
            $backedUp.Add($rel)
            Remove-Item -Path $dst -Force
        }
    }

    # Sync Python dependencies incrementally using the bundled uv.exe and local cache.
    $env:PATH = "$rootPath;$env:PATH"
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $rootPath '.runtime\python'
    $env:UV_PYTHON_PREFERENCE = 'only-managed'
    $env:UV_CACHE_DIR = Join-Path $rootPath '.runtime\uv-cache'
    $env:UV_LOCKED = '1'
    $env:UV_NO_DEV = '1'

    Push-Location $rootPath
    try {
        $uvExe = Join-Path $rootPath 'uv.exe'
        if (-not (Test-Path $uvExe)) { $uvExe = 'uv' }
        & $uvExe sync --locked
        if ($LASTEXITCODE -ne 0) {
            throw "uv sync --locked failed with exit code $LASTEXITCODE"
        }
    } finally {
        Pop-Location
    }

    # Clean up staging, backup, pending file, and downloaded zip.
    Remove-Item -Path $Pending -Force -ErrorAction SilentlyContinue
    Remove-Item -Path $stagingDir -Recurse -Force -ErrorAction SilentlyContinue
    $stagingRoot = Join-Path $updatesDir 'staging'
    Remove-Item -Path $stagingRoot -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -Path $backupDir -Recurse -Force -ErrorAction SilentlyContinue
    if ($zipPath -and (Test-Path $zipPath)) {
        Remove-Item -Path $zipPath -Force -ErrorAction SilentlyContinue
    }
    Remove-Item -Path $errorLog -Force -ErrorAction SilentlyContinue

    Write-Host "Updated successfully to v$targetVersion."
    exit 0
} catch {
    $msg = $_.Exception.Message
    Write-Error "Update failed ($msg). Rolling back..."
    Set-Content -Path $errorLog -Value $msg -Encoding UTF8

    foreach ($rel in $createdNew) {
        $dst = Join-Path $rootPath $rel
        Remove-Item -Path $dst -Force -ErrorAction SilentlyContinue
    }
    foreach ($rel in $backedUp) {
        $bak = Join-Path $backupDir $rel
        $dst = Join-Path $rootPath $rel
        if (Test-Path $bak) {
            New-Item -ItemType Directory -Force (Split-Path $dst -Parent) | Out-Null
            Copy-Item -Path $bak -Destination $dst -Force -ErrorAction SilentlyContinue
        }
    }
    Remove-Item -Path $Pending -Force -ErrorAction SilentlyContinue
    exit 1
}
