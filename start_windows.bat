@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title YouTube to TikTok 24/7 Monitor and Publisher

cd /d "%~dp0"
if errorlevel 1 goto :startup_error

if not exist ".env" (
    if not exist ".env.example" (
        echo [LOI] Khong tim thay .env hoac .env.example.
        goto :startup_error
    )
    echo [THONG TIN] Dang tao file .env tu .env.example...
    copy /y ".env.example" ".env" >nul
    if errorlevel 1 (
        echo [LOI] Khong the tao file .env. Kiem tra quyen ghi thu muc.
        goto :startup_error
    )
)

rem 1. Uu tien dung Python portable dong goi san neu co
set "PYTHON_EXE="
if exist "%~dp0python\python.exe" (
    "%~dp0python\python.exe" -c "import sys" >nul 2>&1
    if not errorlevel 1 set "PYTHON_EXE=%~dp0python\python.exe"
)
if not defined PYTHON_EXE (
    if exist "%LOCALAPPDATA%\Python\bin\python.exe" (
        "%LOCALAPPDATA%\Python\bin\python.exe" -c "import sys" >nul 2>&1
        if not errorlevel 1 set "PYTHON_EXE=%LOCALAPPDATA%\Python\bin\python.exe"
    )
)
if not defined PYTHON_EXE (
    for /f "delims=" %%P in ('where python.exe 2^>nul') do (
        if not defined PYTHON_EXE (
            "%%P" -c "import sys" >nul 2>&1
            if not errorlevel 1 set "PYTHON_EXE=%%P"
        )
    )
)
if not defined PYTHON_EXE (
    echo [LOI] Khong tim thay Python hop le tren he thong.
    echo Khac phuc: Cai dat Python 3.10+ tu https://www.python.org/
    goto :startup_error
)

rem Kiem tra thu vien can thiet
"%PYTHON_EXE%" -c "import uvicorn, fastapi, sqlalchemy, yt_dlp, apscheduler, jwt, httpx, playwright, tzdata" >nul 2>&1
if errorlevel 1 (
    echo [LOI] Thieu thu vien Python trong moi truong dang su dung.
    echo Khac phuc bang cach chay lenh:
    echo   "%PYTHON_EXE%" -m pip install -r requirements.txt
    goto :startup_error
)

rem Kiem tra FFmpeg (khong bat buoc tu v1.0.2 vi pipeline su dung file goc)
if exist "%~dp0bin\ffmpeg.exe" (
    set "PATH=%~dp0bin;%PATH%"
)

if not defined PORT set "PORT=8000"
if not defined WEBSUB_PORT set "WEBSUB_PORT=8001"

if "%PORT%"=="%WEBSUB_PORT%" (
    echo [LOI] Cong quan tri va cong WebSub khong duoc trung nhau: %PORT%.
    echo Hay chon hai cong khac nhau, vi du PORT=8002 va WEBSUB_PORT=8003.
    goto :startup_error
)

rem Kiem tra xung dot cong PORT
"%PYTHON_EXE%" -c "import socket, sys; s=socket.socket(); res=s.connect_ex(('127.0.0.1', int(sys.argv[1]))); s.close(); sys.exit(1 if res==0 else 0)" %PORT%
if errorlevel 1 (
    echo.
    echo [LOI] Cong %PORT% hien dang bi chiem dung boi mot tien trinh khac tren may.
    echo Khac phuc:
    echo   1. Tim va tat tien trinh dang dung cong %PORT%:
    echo      netstat -ano ^| findstr :%PORT%
    echo      taskkill /pid ^<PID^> /f
    echo   2. Hoac doi cong khac truoc khi khoi dong, vi du:
    echo      set PORT=8002 ^&^& start_windows.bat
    goto :startup_error
)

rem Kiem tra cong WebSub rieng de tranh Uvicorn bi SystemExit khi bind.
"%PYTHON_EXE%" -c "import socket, sys; s=socket.socket(); res=s.connect_ex(('127.0.0.1', int(sys.argv[1]))); s.close(); sys.exit(1 if res==0 else 0)" %WEBSUB_PORT%
if errorlevel 1 (
    echo.
    echo [LOI] Cong WebSub %WEBSUB_PORT% dang bi mot tien trinh khac chiem dung.
    echo Kiem tra PID: netstat -ano ^| findstr :%WEBSUB_PORT%
    echo Dong tien trinh cu neu do la ban Reup ytb dang chay san.
    echo Hoac chon cong WebSub khac, vi du WEBSUB_PORT=8003.
    echo Khi doi cong, Quick Tunnel cung phai tro toi cong WebSub moi.
    goto :startup_error
)

echo =====================================================================
echo    YOUTUBE TO TIKTOK 24/7 MONITOR ^& PUBLISHER
echo =====================================================================
echo Python:      "%PYTHON_EXE%"
echo Quan tri UI: http://127.0.0.1:%PORT% (Bao mat Cuc bo)
echo Cong WebSub: http://127.0.0.1:%WEBSUB_PORT%   (Dung cho Cloudflare Tunnel)
echo.
echo [HUONG DAN CLOUDFLARE QUICK TUNNEL]:
echo   Mo mot cua so Command Prompt / PowerShell khac va chay:
echo   cloudflared tunnel --url http://127.0.0.1:%WEBSUB_PORT%
echo   Sau do dan URL https://... vao phan Cai dat trong giao dien Web.
echo.
echo Dang khoi dong may chu backend FastAPI tren 127.0.0.1...
echo Nhan Ctrl+C de dung may chu an toan.
echo =====================================================================
echo.

"%PYTHON_EXE%" -m uvicorn backend.main:app --host 127.0.0.1 --port %PORT%
set "APP_EXIT_CODE=%ERRORLEVEL%"
echo.
echo [THONG TIN] May chu da dung. Ma thoat: %APP_EXIT_CODE%
if %APP_EXIT_CODE% neq 0 (
    echo [LOI] May chu gap loi khi chay. Hay xem thong bao loi o tren de khac phuc.
)
pause
exit /b %APP_EXIT_CODE%

:startup_error
echo.
echo [DUNG LAI] Khong the khoi dong ung dung. Hay kiem tra thong bao va huong dan phia tren.
pause
exit /b 1
