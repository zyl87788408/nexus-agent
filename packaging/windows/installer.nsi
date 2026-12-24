Unicode true
!include "MUI2.nsh"

Name "NEXUS Offline Agent"
OutFile "NEXUS-Setup-2.0.6-win64.exe"
InstallDir "$LOCALAPPDATA\Programs\NEXUS"
InstallDirRegKey HKCU "Software\NEXUS" "InstallDir"
RequestExecutionLevel user
SetCompressor /SOLID lzma
Icon "nexus.ico"
UninstallIcon "nexus.ico"
BrandingText "NEXUS Agent Runtime 2.0.6"
XPStyle on

VIProductVersion "2.0.6.0"
VIAddVersionKey "ProductName" "NEXUS Agent Runtime"
VIAddVersionKey "ProductVersion" "2.0.6"
VIAddVersionKey "FileVersion" "2.0.6.0"
VIAddVersionKey "FileDescription" "NEXUS Windows installer"
VIAddVersionKey "CompanyName" "NEXUS"
VIAddVersionKey "LegalCopyright" "MIT"

!define MUI_ABORTWARNING
!define MUI_ICON "nexus.ico"
!define MUI_UNICON "nexus.ico"
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_TEXT "Launch NEXUS"
!define MUI_FINISHPAGE_RUN_FUNCTION LaunchNEXUS
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

Section "NEXUS" SEC_MAIN
    SetOutPath "$INSTDIR"

    ; Leave a diagnostic record if extraction is interrupted by antivirus or
    ; a permissions problem. The final line is written only after completion.
    CreateDirectory "$LOCALAPPDATA\NEXUS\logs"
    FileOpen $0 "$LOCALAPPDATA\NEXUS\logs\install.log" w
    FileWrite $0 "NEXUS Agent Runtime installer 2.0.6$\r$\n"
    FileWrite $0 "install_dir=$INSTDIR$\r$\n"
    FileWrite $0 "status=starting$\r$\n"

    DetailPrint "Extracting bundled Python runtime and NEXUS..."
    File /r "${STAGING}\*"

    FileWrite $0 "status=complete$\r$\n"
    FileClose $0

    WriteUninstaller "$INSTDIR\Uninstall.exe"
    WriteRegStr HKCU "Software\NEXUS" "InstallDir" "$INSTDIR"
    WriteRegStr HKCU "Software\NEXUS" "Version" "2.0.6"

    CreateDirectory "$SMPROGRAMS\NEXUS"
    CreateShortcut "$SMPROGRAMS\NEXUS\NEXUS.lnk" \
        "$INSTDIR\runtime\python\pythonw.exe" \
        '"$INSTDIR\launcher.py"' "$INSTDIR\nexus.ico" 0
    CreateShortcut "$SMPROGRAMS\NEXUS\Uninstall NEXUS.lnk" \
        "$INSTDIR\Uninstall.exe"
    CreateShortcut "$DESKTOP\NEXUS.lnk" \
        "$INSTDIR\runtime\python\pythonw.exe" \
        '"$INSTDIR\launcher.py"' "$INSTDIR\nexus.ico" 0

    WriteRegStr HKCU \
        "Software\Microsoft\Windows\CurrentVersion\Uninstall\NEXUS" \
        "DisplayName" "NEXUS Offline Agent"
    WriteRegStr HKCU \
        "Software\Microsoft\Windows\CurrentVersion\Uninstall\NEXUS" \
        "DisplayVersion" "2.0.6"
    WriteRegStr HKCU \
        "Software\Microsoft\Windows\CurrentVersion\Uninstall\NEXUS" \
        "Publisher" "NEXUS"
    WriteRegStr HKCU \
        "Software\Microsoft\Windows\CurrentVersion\Uninstall\NEXUS" \
        "DisplayIcon" "$INSTDIR\nexus.ico"
    WriteRegStr HKCU \
        "Software\Microsoft\Windows\CurrentVersion\Uninstall\NEXUS" \
        "UninstallString" '"$INSTDIR\Uninstall.exe"'
    WriteRegDWORD HKCU \
        "Software\Microsoft\Windows\CurrentVersion\Uninstall\NEXUS" \
        "NoModify" 1
    WriteRegDWORD HKCU \
        "Software\Microsoft\Windows\CurrentVersion\Uninstall\NEXUS" \
        "NoRepair" 1
SectionEnd

Function LaunchNEXUS
    ExecShell "open" \
        '"$INSTDIR\runtime\python\pythonw.exe" "$INSTDIR\launcher.py"'
FunctionEnd

Section "Uninstall"
    Delete "$DESKTOP\NEXUS.lnk"
    Delete "$SMPROGRAMS\NEXUS\NEXUS.lnk"
    Delete "$SMPROGRAMS\NEXUS\Uninstall NEXUS.lnk"
    RMDir "$SMPROGRAMS\NEXUS"

    DeleteRegKey HKCU \
        "Software\Microsoft\Windows\CurrentVersion\Uninstall\NEXUS"
    DeleteRegKey HKCU "Software\NEXUS"
    RMDir /r "$INSTDIR"
SectionEnd
