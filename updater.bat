@echo off
setlocal EnableExtensions EnableDelayedExpansion
title Updating YouTube to TikTok 24/7
chcp 65001 >nul

set "TARGET_DIR=%~1"
set "UPDATE_ZIP=%~2"
set "BACKEND_PID=%~3"
set "DESKTOP_PID=%~4"

if "%TARGET_DIR%"=="" set "TARGET_DIR=%~dp0"
if "%TARGET_DIR:~-1%"=="\" set "TARGET_DIR=%TARGET_DIR:~0,-1%"

rem The API response is sent before this helper starts. Give the desktop host
rem time to receive it, then stop the backend and let its host close cleanly.
timeout /t 4 /nobreak >nul
if not "%BACKEND_PID%"=="" taskkill /pid %BACKEND_PID% /f >nul 2>&1
timeout /t 2 /nobreak >nul

set /a WAIT_COUNT=0
:wait_desktop
if "%DESKTOP_PID%"=="" goto desktop_stopped
tasklist /fi "PID eq %DESKTOP_PID%" | find "%DESKTOP_PID%" >nul
if errorlevel 1 goto desktop_stopped
if !WAIT_COUNT! GEQ 30 (
    taskkill /pid %DESKTOP_PID% /f >nul 2>&1
    timeout /t 2 /nobreak >nul
    goto desktop_stopped
)
timeout /t 1 /nobreak >nul
set /a WAIT_COUNT+=1
goto wait_desktop

:desktop_stopped
if not exist "%UPDATE_ZIP%" goto update_failed

set "TEMP_EXTRACT=%TARGET_DIR%\data\updates\extracted_temp"
if exist "%TEMP_EXTRACT%" rd /s /q "%TEMP_EXTRACT%" 2>nul
mkdir "%TEMP_EXTRACT%" 2>nul
powershell -NoProfile -Command "Expand-Archive -LiteralPath '%UPDATE_ZIP%' -DestinationPath '%TEMP_EXTRACT%' -Force"
if errorlevel 1 goto update_failed

set "SOURCE_CONTENT=%TEMP_EXTRACT%"
for /d %%D in ("%TEMP_EXTRACT%\*") do if exist "%%D\backend" set "SOURCE_CONTENT=%%D"
if not exist "%SOURCE_CONTENT%\backend" goto update_failed
if not exist "%SOURCE_CONTENT%\frontend" goto update_failed

rem Back up only files this patch can replace. Small source-only patches avoid
rem copying the large Python runtime on every in-app update.
set "BACKUP_DIR=%TARGET_DIR%\data\backups\last_working_version"
if exist "%BACKUP_DIR%" rd /s /q "%BACKUP_DIR%" 2>nul
mkdir "%BACKUP_DIR%\backend" 2>nul
mkdir "%BACKUP_DIR%\frontend" 2>nul
xcopy /e /i /y /q "%TARGET_DIR%\backend" "%BACKUP_DIR%\backend" >nul 2>&1
if errorlevel 1 goto rollback
xcopy /e /i /y /q "%TARGET_DIR%\frontend" "%BACKUP_DIR%\frontend" >nul 2>&1
if errorlevel 1 goto rollback
for %%F in (README.md requirements.txt .env.example start_windows.bat run_windows.ps1 updater.bat desktop_app.py desktop_server.py start_desktop.bat) do (
    if exist "%TARGET_DIR%\%%F" copy /y "%TARGET_DIR%\%%F" "%BACKUP_DIR%\%%F" >nul 2>&1
)

if exist "%SOURCE_CONTENT%\python" (
    mkdir "%BACKUP_DIR%\python" 2>nul
    xcopy /e /i /y /q "%TARGET_DIR%\python" "%BACKUP_DIR%\python" >nul 2>&1
    if errorlevel 1 goto rollback
)
if exist "%SOURCE_CONTENT%\bin" (
    mkdir "%BACKUP_DIR%\bin" 2>nul
    xcopy /e /i /y /q "%TARGET_DIR%\bin" "%BACKUP_DIR%\bin" >nul 2>&1
    if errorlevel 1 goto rollback
)

xcopy /e /i /y /q "%SOURCE_CONTENT%\backend" "%TARGET_DIR%\backend" >nul 2>&1
if errorlevel 1 goto rollback
xcopy /e /i /y /q "%SOURCE_CONTENT%\frontend" "%TARGET_DIR%\frontend" >nul 2>&1
if errorlevel 1 goto rollback
if exist "%SOURCE_CONTENT%\python" (
    xcopy /e /i /y /q "%SOURCE_CONTENT%\python" "%TARGET_DIR%\python" >nul 2>&1
    if errorlevel 1 goto rollback
)
if exist "%SOURCE_CONTENT%\bin" (
    xcopy /e /i /y /q "%SOURCE_CONTENT%\bin" "%TARGET_DIR%\bin" >nul 2>&1
    if errorlevel 1 goto rollback
)
for %%F in (README.md requirements.txt .env.example start_windows.bat run_windows.ps1 updater.bat desktop_app.py desktop_server.py start_desktop.bat) do (
    if exist "%SOURCE_CONTENT%\%%F" (
        copy /y "%SOURCE_CONTENT%\%%F" "%TARGET_DIR%\%%F" >nul 2>&1
        if errorlevel 1 goto rollback
    )
)

if exist "%TEMP_EXTRACT%" rd /s /q "%TEMP_EXTRACT%" 2>nul
if exist "%UPDATE_ZIP%" del /f /q "%UPDATE_ZIP%" >nul 2>&1
echo Update applied. Starting the desktop app...
timeout /t 2 /nobreak >nul
goto restart_app

:rollback
echo Update failed; restoring the previous application files...
if exist "%BACKUP_DIR%\backend" xcopy /e /i /y /q "%BACKUP_DIR%\backend" "%TARGET_DIR%\backend" >nul 2>&1
if exist "%BACKUP_DIR%\frontend" xcopy /e /i /y /q "%BACKUP_DIR%\frontend" "%TARGET_DIR%\frontend" >nul 2>&1
if exist "%BACKUP_DIR%\python" xcopy /e /i /y /q "%BACKUP_DIR%\python" "%TARGET_DIR%\python" >nul 2>&1
if exist "%BACKUP_DIR%\bin" xcopy /e /i /y /q "%BACKUP_DIR%\bin" "%TARGET_DIR%\bin" >nul 2>&1
for %%F in (README.md requirements.txt .env.example start_windows.bat run_windows.ps1 updater.bat desktop_app.py desktop_server.py start_desktop.bat) do (
    if exist "%BACKUP_DIR%\%%F" copy /y "%BACKUP_DIR%\%%F" "%TARGET_DIR%\%%F" >nul 2>&1
)

:update_failed
if exist "%TEMP_EXTRACT%" rd /s /q "%TEMP_EXTRACT%" 2>nul
if exist "%UPDATE_ZIP%" del /f /q "%UPDATE_ZIP%" >nul 2>&1
echo Update could not be applied. Starting the current desktop app.

:restart_app
if not "%DESKTOP_PID%"=="" if exist "%TARGET_DIR%\python\pythonw.exe" if exist "%TARGET_DIR%\desktop_app.py" goto restart_desktop
start "" "%TARGET_DIR%\start_windows.bat"
exit /b 0

:restart_desktop
start "" "%TARGET_DIR%\python\pythonw.exe" "%TARGET_DIR%\desktop_app.py"
exit /b 0
