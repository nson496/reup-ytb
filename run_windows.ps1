# PowerShell startup script for YouTube to TikTok 24/7
$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ScriptDir

Write-Host "=====================================================================" -ForegroundColor Cyan
Write-Host "   YOUTUBE TO TIKTOK 24/7 MONITOR & PUBLISHER" -ForegroundColor Yellow
Write-Host "=====================================================================" -ForegroundColor Cyan

if (-not (Test-Path ".env")) {
    Write-Host "[i] Tạo file .env từ .env.example..." -ForegroundColor Green
    Copy-Item ".env.example" ".env"
}

# Find Python
$PythonExe = $null
if (Get-Command "python" -ErrorAction SilentlyContinue) {
    $PythonExe = "python"
}
elseif (Test-Path "$env:LOCALAPPDATA\Python\bin\python.exe") {
    $PythonExe = "$env:LOCALAPPDATA\Python\bin\python.exe"
}
else {
    Write-Host "[!] Không tìm thấy Python trong hệ thống. Vui lòng cài đặt Python." -ForegroundColor Red
    exit 1
}

# Check FFmpeg
if (-not (Get-Command "ffmpeg" -ErrorAction SilentlyContinue)) {
    Write-Host "[!] Cảnh báo: Không tìm thấy 'ffmpeg' trong PATH. Xử lý video có thể bị lỗi." -ForegroundColor Yellow
}
else {
    Write-Host "[✓] FFmpeg sẵn sàng." -ForegroundColor Green
}

Write-Host "[✓] Python: $PythonExe" -ForegroundColor Green
Write-Host "[*] Khởi động máy chủ backend tại: http://127.0.0.1:8000" -ForegroundColor Cyan
Write-Host "[*] Cổng WebSub Callback (cho Cloudflare Tunnel): http://127.0.0.1:8001" -ForegroundColor Magenta
Write-Host "Nhấn Ctrl+C để dừng hệ thống.`n"

& $PythonExe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
