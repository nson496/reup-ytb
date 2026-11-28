@echo off
setlocal EnableExtensions EnableDelayedExpansion
title Bo cap nhat tu dong YouTube to TikTok 24/7
chcp 65001 >nul

set "TARGET_DIR=%~1"
set "UPDATE_ZIP=%~2"
set "APP_PID=%~3"

if "%TARGET_DIR%"=="" set "TARGET_DIR=%~dp0"
rem Xoa dau gach cheo cuoi cung neu co
if "%TARGET_DIR:~-1%"=="\" set "TARGET_DIR=%TARGET_DIR:~0,-1%"

echo =====================================================================
echo    BO CAP NHAT TU DONG YOUTUBE TO TIKTOK 24/7 MONITOR ^& PUBLISHER
echo =====================================================================
echo Thu muc cai dat: "%TARGET_DIR%"
echo Goi cap nhat:   "%UPDATE_ZIP%"
echo.

rem 1. Dung tien trinh cu an toan
if not "%APP_PID%"=="" (
    echo [1/5] Dang dung tien trinh cu (PID: %APP_PID%)...
    taskkill /pid %APP_PID% /f >nul 2>&1
    timeout /t 3 /nobreak >nul
)

rem 2. Tao ban sao luu an toan (backend, frontend, scripts, runtime)
echo [2/5] Dang tao ban sao luu phong ngua loi...
set "BACKUP_DIR=%TARGET_DIR%\data\backups\last_working_version"
if exist "%BACKUP_DIR%" rd /s /q "%BACKUP_DIR%" 2>nul
mkdir "%BACKUP_DIR%" 2>nul
mkdir "%BACKUP_DIR%\backend" 2>nul
mkdir "%BACKUP_DIR%\frontend" 2>nul

xcopy /e /i /y /q "%TARGET_DIR%\backend" "%BACKUP_DIR%\backend" >nul 2>&1
if errorlevel 1 goto :backup_failed

xcopy /e /i /y /q "%TARGET_DIR%\frontend" "%BACKUP_DIR%\frontend" >nul 2>&1
if errorlevel 1 goto :backup_failed

rem Backup cac script va file quan trong o thu muc goc
for %%F in (README.md requirements.txt .env.example start_windows.bat run_windows.ps1 updater.bat) do (
    if exist "%TARGET_DIR%\%%F" copy /y "%TARGET_DIR%\%%F" "%BACKUP_DIR%\%%F" >nul 2>&1
)

rem Backup thu muc python neu co
if exist "%TARGET_DIR%\python" (
    mkdir "%BACKUP_DIR%\python" 2>nul
    xcopy /e /i /y /q "%TARGET_DIR%\python" "%BACKUP_DIR%\python" >nul 2>&1
)

rem Backup thu muc bin neu co
if exist "%TARGET_DIR%\bin" (
    mkdir "%BACKUP_DIR%\bin" 2>nul
    xcopy /e /i /y /q "%TARGET_DIR%\bin" "%BACKUP_DIR%\bin" >nul 2>&1
)

rem 3. Giai nen ban cap nhat moi vao thu muc tam truoc khi ghi de
echo [3/5] Dang giai nen goi cap nhat...
set "TEMP_EXTRACT=%TARGET_DIR%\data\updates\extracted_temp"
if exist "%TEMP_EXTRACT%" rd /s /q "%TEMP_EXTRACT%" 2>nul
mkdir "%TEMP_EXTRACT%" 2>nul

powershell -NoProfile -Command "Expand-Archive -LiteralPath '%UPDATE_ZIP%' -DestinationPath '%TEMP_EXTRACT%' -Force"
if errorlevel 1 (
    echo [LOI] Giai nen file zip that bai! Dang huy thao tac cap nhat.
    goto :rollback
)

rem 4. Chep de file ung dung (TUYET DOI KHONG GHI DE .env hoac data/app.db)
echo [4/5] Dang ap dung cac thay doi moi...

rem Tim thu muc con neu file zip co chua thu muc goc
set "SOURCE_CONTENT=%TEMP_EXTRACT%"
for /d %%D in ("%TEMP_EXTRACT%\*") do (
    if exist "%%D\backend" set "SOURCE_CONTENT=%%D"
)

rem Copy backend
if exist "%SOURCE_CONTENT%\backend" (
    xcopy /e /i /y /q "%SOURCE_CONTENT%\backend" "%TARGET_DIR%\backend" >nul 2>&1
    if errorlevel 1 goto :rollback
)

rem Copy frontend
if exist "%SOURCE_CONTENT%\frontend" (
    xcopy /e /i /y /q "%SOURCE_CONTENT%\frontend" "%TARGET_DIR%\frontend" >nul 2>&1
    if errorlevel 1 goto :rollback
)

rem Copy python runtime neu ban moi co dong goi
if exist "%SOURCE_CONTENT%\python" (
    xcopy /e /i /y /q "%SOURCE_CONTENT%\python" "%TARGET_DIR%\python" >nul 2>&1
    if errorlevel 1 goto :rollback
)

rem Copy bin (ffmpeg) neu ban moi co dong goi
if exist "%SOURCE_CONTENT%\bin" (
    xcopy /e /i /y /q "%SOURCE_CONTENT%\bin" "%TARGET_DIR%\bin" >nul 2>&1
    if errorlevel 1 goto :rollback
)

rem Copy root scripts va file huong dan (TUYET DOI khong copy .env)
for %%F in (README.md requirements.txt .env.example start_windows.bat run_windows.ps1 updater.bat) do (
    if exist "%SOURCE_CONTENT%\%%F" (
        copy /y "%SOURCE_CONTENT%\%%F" "%TARGET_DIR%\%%F" >nul 2>&1
        if errorlevel 1 goto :rollback
    )
)

echo [5/5] Don dep file tam sau khi hoan tat...
if exist "%TEMP_EXTRACT%" rd /s /q "%TEMP_EXTRACT%" 2>nul
if exist "%UPDATE_ZIP%" del /f /q "%UPDATE_ZIP%" 2>nul

echo.
echo =====================================================================
echo    CAP NHAT PHIEN BAN MOI THANH CONG!
echo =====================================================================
echo Dang khoi dong lai ung dung...
timeout /t 2 /nobreak >nul
start "" "%TARGET_DIR%\start_windows.bat"
exit /b 0

:backup_failed
echo.
echo [LOI] Khong the tao ban sao luu truoc khi cap nhat. Huy bo thao tac!
if exist "%TEMP_EXTRACT%" rd /s /q "%TEMP_EXTRACT%" 2>nul
if exist "%UPDATE_ZIP%" del /f /q "%UPDATE_ZIP%" 2>nul
start "" "%TARGET_DIR%\start_windows.bat"
exit /b 1

:rollback
echo.
echo =====================================================================
echo    [CANH BAO] CO LOI XAY RA! DANG KHOI PHUC BAN SAO LUU CU...
echo =====================================================================
if exist "%BACKUP_DIR%\backend" (
    xcopy /e /i /y /q "%BACKUP_DIR%\backend" "%TARGET_DIR%\backend" >nul 2>&1
)
if exist "%BACKUP_DIR%\frontend" (
    xcopy /e /i /y /q "%BACKUP_DIR%\frontend" "%TARGET_DIR%\frontend" >nul 2>&1
)
if exist "%BACKUP_DIR%\python" (
    xcopy /e /i /y /q "%BACKUP_DIR%\python" "%TARGET_DIR%\python" >nul 2>&1
)
if exist "%BACKUP_DIR%\bin" (
    xcopy /e /i /y /q "%BACKUP_DIR%\bin" "%TARGET_DIR%\bin" >nul 2>&1
)
for %%F in (README.md requirements.txt .env.example start_windows.bat run_windows.ps1 updater.bat) do (
    if exist "%BACKUP_DIR%\%%F" copy /y "%BACKUP_DIR%\%%F" "%TARGET_DIR%\%%F" >nul 2>&1
)

if exist "%TEMP_EXTRACT%" rd /s /q "%TEMP_EXTRACT%" 2>nul
if exist "%UPDATE_ZIP%" del /f /q "%UPDATE_ZIP%" 2>nul
echo Da khoi phuc ban cu an toan. Khoi dong lai...
start "" "%TARGET_DIR%\start_windows.bat"
exit /b 1
