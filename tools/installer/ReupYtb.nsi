Unicode true
!include "MUI2.nsh"

!ifndef APP_VERSION
  !define APP_VERSION "1.1.3"
!endif
!ifndef APP_SOURCE
  !define APP_SOURCE "..\..\dist\reup-ytb-windows-v${APP_VERSION}"
!endif
!ifndef APP_OUTPUT
  !define APP_OUTPUT "..\..\dist\installer"
!endif
!ifndef WEBVIEW2_BOOTSTRAPPER
  !define WEBVIEW2_BOOTSTRAPPER "..\..\dist\cache\MicrosoftEdgeWebView2Setup.exe"
!endif

Name "YouTube to TikTok 24/7"
Caption "Cài đặt YouTube to TikTok 24/7"
OutFile "${APP_OUTPUT}\ReupYtb-Setup-v${APP_VERSION}.exe"
InstallDir "$LOCALAPPDATA\Programs\ReupYtb"
RequestExecutionLevel user
SetCompressor /SOLID lzma
ShowInstDetails show
ShowUninstDetails show
BrandingText "YouTube to TikTok 24/7"

!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_RUN "$INSTDIR\python\pythonw.exe"
!define MUI_FINISHPAGE_RUN_PARAMETERS "$\"$INSTDIR\desktop_app.py$\""
!define MUI_FINISHPAGE_RUN_TEXT "Khởi chạy ứng dụng"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "Vietnamese"
!insertmacro MUI_LANGUAGE "English"

Section "Ứng dụng (bắt buộc)" SecApp
  SectionIn RO
  SetOutPath "$INSTDIR"
  File /r "${APP_SOURCE}\*"
  SetOutPath "$PLUGINSDIR"
  File /oname=WebView2Setup.exe "${WEBVIEW2_BOOTSTRAPPER}"
  DetailPrint "Installing the Microsoft Edge WebView2 Runtime..."
  ExecWait '"$PLUGINSDIR\WebView2Setup.exe" /silent /install' $0
  DetailPrint "WebView2 bootstrapper finished with code $0."
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ReupYtb" "DisplayName" "YouTube to TikTok 24/7"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ReupYtb" "DisplayVersion" "${APP_VERSION}"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ReupYtb" "Publisher" "Reup YTB"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ReupYtb" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ReupYtb" "NoModify" 1
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ReupYtb" "NoRepair" 1
  CreateDirectory "$SMPROGRAMS\YouTube to TikTok 24-7"
  CreateShortcut "$SMPROGRAMS\YouTube to TikTok 24-7\YouTube to TikTok 24-7.lnk" "$INSTDIR\python\pythonw.exe" "$\"$INSTDIR\desktop_app.py$\"" "$SYSDIR\shell32.dll" 164
  CreateShortcut "$SMPROGRAMS\YouTube to TikTok 24-7\Gỡ cài đặt.lnk" "$INSTDIR\Uninstall.exe"
SectionEnd

Section /o "Tạo shortcut ngoài Desktop" SecDesktop
  CreateShortcut "$DESKTOP\YouTube to TikTok 24-7.lnk" "$INSTDIR\python\pythonw.exe" "$\"$INSTDIR\desktop_app.py$\"" "$SYSDIR\shell32.dll" 164
SectionEnd

LangString DESC_SecApp ${LANG_VIETNAMESE} "Cài ứng dụng và runtime Python đi kèm."
LangString DESC_SecDesktop ${LANG_VIETNAMESE} "Tạo shortcut ứng dụng trên Desktop."
LangString DESC_SecApp ${LANG_ENGLISH} "Install the application and bundled Python runtime."
LangString DESC_SecDesktop ${LANG_ENGLISH} "Create a desktop shortcut."
!insertmacro MUI_FUNCTION_DESCRIPTION_BEGIN
  !insertmacro MUI_DESCRIPTION_TEXT ${SecApp} $(DESC_SecApp)
  !insertmacro MUI_DESCRIPTION_TEXT ${SecDesktop} $(DESC_SecDesktop)
!insertmacro MUI_FUNCTION_DESCRIPTION_END

Section "Uninstall"
  Delete "$SMPROGRAMS\YouTube to TikTok 24-7\YouTube to TikTok 24-7.lnk"
  Delete "$SMPROGRAMS\YouTube to TikTok 24-7\Gỡ cài đặt.lnk"
  RMDir "$SMPROGRAMS\YouTube to TikTok 24-7"
  Delete "$DESKTOP\YouTube to TikTok 24-7.lnk"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ReupYtb"
  ; Keep user data and .env (DB, cookies, settings, logs, and local videos).
  RMDir /r "$INSTDIR\backend"
  RMDir /r "$INSTDIR\frontend"
  RMDir /r "$INSTDIR\python"
  RMDir /r "$INSTDIR\bin"
  Delete "$INSTDIR\desktop_app.py"
  Delete "$INSTDIR\desktop_server.py"
  Delete "$INSTDIR\start_desktop.bat"
  Delete "$INSTDIR\start_windows.bat"
  Delete "$INSTDIR\run_windows.ps1"
  Delete "$INSTDIR\updater.bat"
  Delete "$INSTDIR\README.md"
  Delete "$INSTDIR\requirements.txt"
  Delete "$INSTDIR\.env.example"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
SectionEnd
