@echo off
setlocal
if not exist "%~dp0python\pythonw.exe" (
  echo Khong tim thay Python runtime di kem.
  pause
  exit /b 1
)
start "YouTube to TikTok 24/7" "%~dp0python\pythonw.exe" "%~dp0desktop_app.py"
endlocal
