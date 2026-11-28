# ==============================================================================
# Windows Portable Packaging Script
# YouTube to TikTok 24/7 Monitor & Publisher
# ==============================================================================
param(
    [string]$Version = "1.0.0",
    [switch]$IncludeRuntime = $false
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $ProjectRoot

Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "  BUILDING WINDOWS RELEASE PACKAGE v$Version" -ForegroundColor Yellow
Write-Host "==========================================================" -ForegroundColor Cyan

$DistDir = Join-Path $ProjectRoot "dist"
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
Copy-Item -Recurse (Join-Path $ProjectRoot "backend") (Join-Path $StageDir "backend") -Exclude "__pycache__","*.pyc"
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

# 4. Optional: Embed Python runtime
if ($IncludeRuntime) {
    Write-Host "[3/5] Downloading and configuring Python Embeddable 3.11 x64..." -ForegroundColor Green
    $PythonZipUrl = "https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip"
    $PythonZipPath = Join-Path $DistDir "python-embed.zip"
    $PythonTargetDir = Join-Path $StageDir "python"

    if (-not (Test-Path $PythonZipPath)) {
        Invoke-WebRequest -Uri $PythonZipUrl -OutFile $PythonZipPath
    }

    New-Item -ItemType Directory -Force -Path $PythonTargetDir | Out-Null
    Expand-Archive -Path $PythonZipPath -DestinationPath $PythonTargetDir -Force

    # Enable 'import site' in python311._pth
    $PthFile = Join-Path $PythonTargetDir "python311._pth"
    if (Test-Path $PthFile) {
        $content = Get-Content $PthFile
        $content = $content -replace '#import site', 'import site'
        Set-Content -Path $PthFile -Value $content
    }

    # Install pip and requirements
    Write-Host "      Installing dependencies into Python Embeddable..." -ForegroundColor DarkGray
    $GetPipUrl = "https://bootstrap.pypa.io/get-pip.py"
    $GetPipPath = Join-Path $DistDir "get-pip.py"
    if (-not (Test-Path $GetPipPath)) {
        Invoke-WebRequest -Uri $GetPipUrl -OutFile $GetPipPath
    }

    $EmbedPythonExe = Join-Path $PythonTargetDir "python.exe"
    & $EmbedPythonExe $GetPipPath --no-warn-script-location
    & $EmbedPythonExe -m pip install --no-warn-script-location -r (Join-Path $ProjectRoot "requirements.txt")
} else {
    Write-Host "[3/5] Skipping embedded runtime (host python or GitHub release build)..." -ForegroundColor Yellow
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
Write-Host "  PACKAGE CREATED SUCCESSFULLY!" -ForegroundColor Green
Write-Host "  ZIP Package: $ZipOutput" -ForegroundColor White
Write-Host "  SHA-256:     $Hash" -ForegroundColor White
Write-Host "==========================================================" -ForegroundColor Cyan
