# ==============================================================================
# Windows Portable Packaging Script
# YouTube to TikTok 24/7 Monitor & Publisher
# ==============================================================================
param(
    [string]$Version = "1.0.1",
    [switch]$IncludeRuntime = $true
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

    if (-not (Test-Path $PythonZipPath)) {
        Write-Host "      Downloading Python 3.11 embeddable archive..." -ForegroundColor DarkGray
        curl.exe -s -L -o $PythonZipPath $PythonZipUrl
    }

    New-Item -ItemType Directory -Force -Path $PythonTargetDir | Out-Null
    Expand-Archive -Path $PythonZipPath -DestinationPath $PythonTargetDir -Force

    # Configure python311._pth to support site-packages and pip
    $PthFile = Join-Path $PythonTargetDir "python311._pth"
    if (Test-Path $PthFile) {
        $pthContent = "python311.zip`n.`nLib\site-packages`nimport site`n"
        Set-Content -Path $PthFile -Value $pthContent -Encoding Ascii
    }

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

    # Verify bundled Python imports
    Write-Host "      Verifying bundled Python dependencies..." -ForegroundColor DarkGray
    & $EmbedPythonExe -c "import uvicorn, fastapi, sqlalchemy, yt_dlp, apscheduler, jwt, httpx, playwright, tzdata; print('      [PASS] Bundled Python environment verified!')"

    # Bundle FFmpeg and FFprobe
    Write-Host "      Bundling FFmpeg and FFprobe into bin/..." -ForegroundColor DarkGray
    $BinTargetDir = Join-Path $StageDir "bin"
    New-Item -ItemType Directory -Force -Path $BinTargetDir | Out-Null

    $WinGetFFmpeg = "C:\Users\X1 Gen 10\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg.Essentials_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-9.0.1-essentials_build\bin"
    if (Test-Path (Join-Path $WinGetFFmpeg "ffmpeg.exe")) {
        Copy-Item (Join-Path $WinGetFFmpeg "ffmpeg.exe") (Join-Path $BinTargetDir "ffmpeg.exe")
        Copy-Item (Join-Path $WinGetFFmpeg "ffprobe.exe") (Join-Path $BinTargetDir "ffprobe.exe")
    }
    elseif (Get-Command "ffmpeg" -ErrorAction SilentlyContinue) {
        $ffExe = (Get-Command "ffmpeg").Source
        $fpExe = (Get-Command "ffprobe" -ErrorAction SilentlyContinue).Source
        Copy-Item $ffExe (Join-Path $BinTargetDir "ffmpeg.exe")
        if ($fpExe) { Copy-Item $fpExe (Join-Path $BinTargetDir "ffprobe.exe") }
    }

    if (Test-Path (Join-Path $BinTargetDir "ffmpeg.exe")) {
        Write-Host "      [PASS] Bundled FFmpeg into bin/ffmpeg.exe" -ForegroundColor Green
    }
    else {
        Write-Host "      [WARN] FFmpeg binary not found to bundle into bin/" -ForegroundColor Yellow
    }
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
