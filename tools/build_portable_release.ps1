# ==============================================================================
# Windows Portable Packaging Script
# YouTube to TikTok 24/7 Monitor & Publisher
# ==============================================================================
param(
    [string]$Version = "1.0.8",
    [switch]$IncludeRuntime = $true,
    [string]$PythonRuntimeSource = ""
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $ProjectRoot

Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "  BUILDING WINDOWS RELEASE PACKAGE v$Version" -ForegroundColor Yellow
Write-Host "==========================================================" -ForegroundColor Cyan

$DistDir = Join-Path $ProjectRoot "dist"
$CacheDir = Join-Path $DistDir "cache"
New-Item -ItemType Directory -Force -Path $CacheDir | Out-Null

$PackageName = "reup-ytb-windows-v$Version"
$StageDir = Join-Path $DistDir $PackageName
$ZipOutput = Join-Path $DistDir "$PackageName.zip"
$ChecksumFile = Join-Path $DistDir "SHA256SUMS.txt"

# 1. Clean old stage directory
if (Test-Path $StageDir) {
    Remove-Item -Recurse -Force $StageDir
}
New-Item -ItemType Directory -Force -Path $StageDir | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $StageDir "data\storage") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $StageDir "data\backups") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $StageDir "data\updates") | Out-Null

# 2. Copy backend and frontend source
Write-Host "[1/5] Copying backend and frontend source..." -ForegroundColor Green
Copy-Item -Recurse (Join-Path $ProjectRoot "backend") (Join-Path $StageDir "backend") -Exclude "__pycache__", "*.pyc"
Copy-Item -Recurse (Join-Path $ProjectRoot "frontend") (Join-Path $StageDir "frontend")

# Remove all __pycache__ folders
Get-ChildItem -Path $StageDir -Filter "__pycache__" -Recurse -Directory | Remove-Item -Recurse -Force

# 3. Copy launch scripts, updater, and documentation
Write-Host "[2/5] Copying startup scripts, updater, and templates..." -ForegroundColor Green
$FilesToCopy = @(
    "start_windows.bat",
    "run_windows.ps1",
    "updater.bat",
    "requirements.txt",
    ".env.example",
    "README.md"
)

foreach ($file in $FilesToCopy) {
    $src = Join-Path $ProjectRoot $file
    if (Test-Path $src) {
        Copy-Item -Path $src -Destination (Join-Path $StageDir $file)
    }
}

# Create .gitkeep placeholder files for runtime directories
Set-Content -Path (Join-Path $StageDir "data\storage\.gitkeep") -Value "# Keep directory"
Set-Content -Path (Join-Path $StageDir "data\backups\.gitkeep") -Value "# Keep directory"
Set-Content -Path (Join-Path $StageDir "data\updates\.gitkeep") -Value "# Keep directory"

# 4. Optional / Default: Embed Python runtime and FFmpeg binaries
if ($IncludeRuntime) {
    Write-Host "[3/5] Setting up standalone Python Embeddable 3.11 runtime..." -ForegroundColor Green
    $PythonZipUrl = "https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip"
    $PythonZipPath = Join-Path $CacheDir "python-3.11.9-embed-amd64.zip"
    $PythonTargetDir = Join-Path $StageDir "python"

    New-Item -ItemType Directory -Force -Path $PythonTargetDir | Out-Null
    if ($PythonRuntimeSource) {
        $RuntimeSourcePath = (Resolve-Path $PythonRuntimeSource).Path
        if (-not (Test-Path (Join-Path $RuntimeSourcePath "python.exe"))) {
            throw "Python runtime source does not contain python.exe: $RuntimeSourcePath"
        }
        Write-Host "      Reusing bundled Python runtime from $RuntimeSourcePath..." -ForegroundColor DarkGray
        Copy-Item -Path (Join-Path $RuntimeSourcePath "*") -Destination $PythonTargetDir -Recurse -Force
    }
    else {
        if (-not (Test-Path $PythonZipPath)) {
            Write-Host "      Downloading Python 3.11 embeddable archive..." -ForegroundColor DarkGray
            curl.exe -s -L -o $PythonZipPath $PythonZipUrl
        }
        Expand-Archive -Path $PythonZipPath -DestinationPath $PythonTargetDir -Force

        # Install pip and dependencies
        Write-Host "      Installing pip and requirements into bundled Python..." -ForegroundColor DarkGray
        $GetPipUrl = "https://bootstrap.pypa.io/get-pip.py"
        $GetPipPath = Join-Path $CacheDir "get-pip.py"
        if (-not (Test-Path $GetPipPath)) {
            curl.exe -s -L -o $GetPipPath $GetPipUrl
        }

        $EmbedPythonExe = Join-Path $PythonTargetDir "python.exe"
        & $EmbedPythonExe $GetPipPath --no-warn-script-location
        & $EmbedPythonExe -m pip install --no-warn-script-location -r (Join-Path $ProjectRoot "requirements.txt")
    }

    # Resolve the app's backend package from the package root when start_windows.bat
    # launches the embedded interpreter with the package directory as its CWD.
    $PthFile = Join-Path $PythonTargetDir "python311._pth"
    if (Test-Path $PthFile) {
        $pthContent = "python311.zip`n.`n..`nLib\site-packages`nimport site`n"
        Set-Content -Path $PthFile -Value $pthContent -Encoding Ascii
    }

    $EmbedPythonExe = Join-Path $PythonTargetDir "python.exe"

    # Verify bundled Python imports
    Write-Host "      Verifying bundled Python dependencies..." -ForegroundColor DarkGray
    & $EmbedPythonExe -c "import uvicorn, fastapi, sqlalchemy, yt_dlp, apscheduler, jwt, httpx, playwright, tzdata; print('      [PASS] Bundled Python environment verified!')"

    # Bundle FFmpeg: removed in v1.0.2 as the pipeline downloads raw video without FFmpeg
    Write-Host "      [INFO] FFmpeg not needed in v1.0.2 (raw download & direct upload)." -ForegroundColor Cyan
}
else {
    Write-Host "[3/5] Skipping embedded runtime (-IncludeRuntime:$false)..." -ForegroundColor Yellow
}

# 5. Compress into ZIP archive
Write-Host "[4/5] Compressing release package: $ZipOutput..." -ForegroundColor Green
if (Test-Path $ZipOutput) {
    Remove-Item -Force $ZipOutput
}

Compress-Archive -Path "$StageDir\*" -DestinationPath $ZipOutput -CompressionLevel Optimal

# 6. Compute SHA-256 Checksum
Write-Host "[5/5] Computing SHA-256 integrity checksum..." -ForegroundColor Green
$Hash = (Get-FileHash -Path $ZipOutput -Algorithm SHA256).Hash.ToLower()
$ChecksumLine = "$Hash  $PackageName.zip"
Set-Content -Path $ChecksumFile -Value $ChecksumLine

Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "  STANDALONE PACKAGE CREATED SUCCESSFULLY!" -ForegroundColor Green
Write-Host "  ZIP Package: $ZipOutput" -ForegroundColor White
Write-Host "  SHA-256:     $Hash" -ForegroundColor White
$PackageSizeMB = [math]::Round(((Get-Item $ZipOutput).Length / 1MB), 2)
Write-Host "  File Size:   $PackageSizeMB MB" -ForegroundColor White
Write-Host "==========================================================" -ForegroundColor Cyan
