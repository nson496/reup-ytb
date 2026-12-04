param(
    [string]$Version = "1.1.2",
    [string]$SourceDir = ""
)

$ErrorActionPreference = "Stop"
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
if (-not $SourceDir) {
    $SourceDir = Join-Path $ProjectRoot "dist\reup-ytb-windows-v$Version"
}
$SourceDir = (Resolve-Path $SourceDir).Path
if (-not (Test-Path (Join-Path $SourceDir "desktop_app.py")) -or
    -not (Test-Path (Join-Path $SourceDir "python\pythonw.exe"))) {
    throw "Source package is incomplete: $SourceDir"
}

$CacheDir = Join-Path $ProjectRoot "dist\cache"
New-Item -ItemType Directory -Force -Path $CacheDir | Out-Null
$WebView2Bootstrapper = Join-Path $CacheDir "MicrosoftEdgeWebView2Setup.exe"
if (-not (Test-Path $WebView2Bootstrapper)) {
    Invoke-WebRequest -Uri "https://go.microsoft.com/fwlink/p/?LinkId=2124703" -OutFile $WebView2Bootstrapper
}
$webviewHeader = [System.IO.File]::ReadAllBytes($WebView2Bootstrapper)
if ($webviewHeader.Length -lt 2 -or $webviewHeader[0] -ne 0x4D -or $webviewHeader[1] -ne 0x5A) {
    throw "Downloaded WebView2 bootstrapper is not a valid Windows executable."
}

$CompilerCandidates = @(
    (Join-Path $PSScriptRoot "..\dist\build-tools\NSIS\nsis-3.13\makensis.exe"),
    (Join-Path $PSScriptRoot "..\dist\build-tools\NSIS\nsis-3.13\Bin\makensis.exe"),
    (Join-Path $env:ProgramFiles "NSIS\makensis.exe"),
    (Join-Path ${env:ProgramFiles(x86)} "NSIS\makensis.exe")
)
$Compiler = $CompilerCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $Compiler) {
    $Command = Get-Command makensis.exe -ErrorAction SilentlyContinue
    if ($Command) { $Compiler = $Command.Source }
}
if (-not $Compiler) {
    throw "makensis.exe was not found. Install NSIS from https://nsis.sourceforge.io/Download"
}

$OutputDir = Join-Path $ProjectRoot "dist\installer"
New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
$ScriptPath = Join-Path $PSScriptRoot "installer\ReupYtb.nsi"
$NsisArgs = @(
    "/DAPP_VERSION=$Version",
    "/DAPP_SOURCE=$SourceDir",
    "/DAPP_OUTPUT=$OutputDir",
    "/DWEBVIEW2_BOOTSTRAPPER=$WebView2Bootstrapper",
    $ScriptPath
)
& $Compiler @NsisArgs
if ($LASTEXITCODE -ne 0) {
    throw "NSIS compiler failed with exit code $LASTEXITCODE"
}

$SetupFile = Join-Path $OutputDir "ReupYtb-Setup-v$Version.exe"
if (-not (Test-Path $SetupFile)) {
    throw "Installer output was not created: $SetupFile"
}
$Hash = (Get-FileHash -LiteralPath $SetupFile -Algorithm SHA256).Hash.ToLower()
Set-Content -LiteralPath "$SetupFile.sha256" -Value "$Hash  $(Split-Path -Leaf $SetupFile)" -Encoding ascii
Write-Host "Installer: $SetupFile" -ForegroundColor Green
Write-Host "SHA-256:   $Hash" -ForegroundColor Cyan
