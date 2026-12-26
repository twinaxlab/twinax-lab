; The Windows installer of twinax lab: for the signed-in person only, no administrator rights. Built by tools/build-desktop-win.sh.
; /S /UPDATE: the app's own update (src/update.rs): waits for the app to end, and opens it again, updated or not.
; Silent: twinax-lab-setup-<v>.exe /S (exit code 0 = installed). Installed again over an older version it replaces it.
Unicode true
ManifestDPIAware true
SetCompressor /SOLID lzma
!include MUI2.nsh
!include LogicLib.nsh
!include WordFunc.nsh
!include FileFunc.nsh
!define KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\twinax-lab"
!define ID "io.github.twinaxlab.desktop"
!define WV "Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
!define WV_MIN "111.0.0.0"              ; the web app's styles need it (color-mix)
Name "twinax lab"
OutFile twinax-lab-setup.exe
RequestExecutionLevel user
InstallDir "$LOCALAPPDATA\Programs\twinax lab"
InstallDirRegKey HKCU "${KEY}" InstallLocation         ; an update goes where the app is
BrandingText "twinax lab ${VERSION}"
VIProductVersion ${VERSION4}
VIAddVersionKey ProductName "twinax lab"
VIAddVersionKey FileDescription "twinax lab setup"
VIAddVersionKey FileVersion "${VERSION}"
VIAddVersionKey ProductVersion "${VERSION}"
VIAddVersionKey LegalCopyright "twinax lab authors, Apache-2.0"
!define MUI_ICON icon.ico
!define MUI_UNICON icon.ico
!define MUI_WELCOMEFINISHPAGE_BITMAP side.bmp           ; the logo on the dark theme's panel colour, 328x628
SetFont "Segoe UI" 9
!define MUI_WELCOMEPAGE_TITLE "twinax lab ${VERSION}"
!define MUI_WELCOMEPAGE_TEXT "This installs the twinax lab desktop app: a window to a twinax lab server on your network. Consoles can open in your own terminal, and live captures open in Wireshark.$\r$\n$\r$\nIt is installed for your account only."
!define MUI_FINISHPAGE_TITLE "twinax lab is installed"
!define MUI_FINISHPAGE_TEXT "You find it in the Start menu."
!define MUI_FINISHPAGE_RUN "$INSTDIR\twinax-desktop.exe"
!define MUI_FINISHPAGE_RUN_TEXT "Open twinax lab"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE English

; An open app keeps its program file: it is asked to be closed, never closed for the person.
Var Update
Var Wait
Var Writing                                              ; 1 while the files are being written
!macro CLOSED un
Function ${un}Closed
  again:
  ${IfNot} ${FileExists} "$INSTDIR\twinax-desktop.exe"
    Return
  ${EndIf}
  ClearErrors
  FileOpen $0 "$INSTDIR\twinax-desktop.exe" a
  ${IfNot} ${Errors}
    FileClose $0
    Return
  ${EndIf}
  ${If} $Update == 1
  ${AndIf} $Wait < 60
    IntOp $Wait $Wait + 1
    Sleep 250
    Goto again
  ${EndIf}
  ${If} $Update == 1                                     ; (without /SD a silent installer shows it too: the person is there)
    MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "Another twinax lab window is open. Close it, then choose Retry." IDRETRY again
  ${Else}
    MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "twinax lab is open. Close it, then choose Retry." /SD IDCANCEL IDRETRY again
  ${EndIf}
  SetErrorLevel 2
  Abort "twinax lab is open: nothing was changed."
FunctionEnd
!macroend
!insertmacro CLOSED ""
!insertmacro CLOSED "un."

; -> $0 = 1 when this computer's WebView2 is there and new enough
Function HasWebView
  ReadRegStr $1 HKLM "SOFTWARE\${WV}" pv         ; (a 32-bit program: Windows shows it the WOW6432Node side, where it is)
  ReadRegStr $2 HKCU "Software\${WV}" pv
  StrCpy $0 0
  ${VersionCompare} "$1" "${WV_MIN}" $3
  ${If} $1 != ""
  ${AndIf} $3 != 2
    StrCpy $0 1
  ${EndIf}
  ${VersionCompare} "$2" "${WV_MIN}" $3
  ${If} $2 != ""
  ${AndIf} $3 != 2
    StrCpy $0 1
  ${EndIf}
FunctionEnd

; Microsoft's own small installer, taken from Microsoft and run only when it carries Microsoft's signature.
Function WebView
  Call HasWebView
  ${If} $0 = 1
    Return
  ${EndIf}
  again:
  DetailPrint "Getting Microsoft's WebView2, which draws the window. This can take a few minutes."
  InitPluginsDir
  FileOpen $0 "$PLUGINSDIR\wv.ps1" w
  FileWrite $0 "$$ErrorActionPreference = 'Stop'; $$f = Join-Path $$PSScriptRoot 'MicrosoftEdgeWebview2Setup.exe'$\r$\n"
  FileWrite $0 "[Net.ServicePointManager]::SecurityProtocol = 'Tls12'; $$ProgressPreference = 'SilentlyContinue'$\r$\n"
  FileWrite $0 "try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 60 'https://go.microsoft.com/fwlink/p/?LinkId=2124703' -OutFile $$f } catch { exit 3 }$\r$\n"
  FileWrite $0 "$$s = Get-AuthenticodeSignature $$f; if ($$s.Status -ne 'Valid' -or $$s.SignerCertificate.Subject -notlike '*O=Microsoft Corporation*') { exit 4 }$\r$\n"
  FileWrite $0 "$$p = Start-Process $$f '/silent /install' -Wait -PassThru; exit $$p.ExitCode$\r$\n"
  FileClose $0
  nsExec::Exec 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$PLUGINSDIR\wv.ps1"'
  Pop $4
  Call HasWebView
  ${If} $0 = 1
    Return
  ${EndIf}
  MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "Microsoft's WebView2 could not be installed (code $4). twinax lab needs version 111 or newer. Check the Internet connection and choose Retry, or install it from microsoft.com/edge/webview2 and run this again." /SD IDCANCEL IDRETRY again
  ${If} $Update == 1
    MessageBox MB_OK|MB_ICONEXCLAMATION "twinax lab could not be updated: it needs a newer WebView2, and Microsoft's could not be fetched. The version you have stays."
  ${EndIf}
  SetErrorLevel 3
  Abort "WebView2 is missing: twinax lab was not installed."
FunctionEnd

Function .onInit
  StrCpy $Update 0
  StrCpy $Wait 0
  StrCpy $Writing 0
  ${GetParameters} $0
  ClearErrors
  ${GetOptions} $0 "/UPDATE" $1
  ${IfNot} ${Errors}
    StrCpy $Update 1
  ${EndIf}
FunctionEnd

Function Reopen
  ${If} $Update == 1
    Exec '"$INSTDIR\twinax-desktop.exe"'
  ${EndIf}
FunctionEnd

Function .onInstSuccess
  Call Reopen
FunctionEnd

; A write that fails (a full disk) ends here too, from inside File itself: what was there stays as it was.
Function .onInstFailed
  ${If} $Writing == 1
    SetOutPath "$TEMP"
    RMDir /r "$INSTDIR\new"
    SetErrorLevel 4
    ${If} $Update == 1
      MessageBox MB_OK|MB_ICONEXCLAMATION "twinax lab could not be updated: its files could not be written. Is the disk full? The version you have stays."
    ${Else}
      MessageBox MB_OK|MB_ICONEXCLAMATION "twinax lab could not be installed: its files could not be written. Is the disk full?" /SD IDOK
    ${EndIf}
  ${EndIf}
  Call Reopen
FunctionEnd

!macro PLACE name                                        ; 9 = replace the old one, and only return when it is on the disk
  System::Call 'kernel32::MoveFileExW(w "$INSTDIR\new\${name}", w "$INSTDIR\${name}", i 9) i .r3'
  ${If} $3 = 0
    Abort "The files could not be written."
  ${EndIf}
!macroend

Section
  Call Closed
  Call WebView
  ; everything beside the old files first, then each one put in place whole, the program last: cut anywhere, an app that
  ; starts is there. What a cut install left in new\ is cleared by the next one.
  StrCpy $Writing 1
  RMDir /r "$INSTDIR\new"
  ClearErrors
  SetOutPath "$INSTDIR\new"
  File /r in\*.*
  WriteUninstaller "$INSTDIR\new\uninstall.exe"
  SetOutPath "$INSTDIR"
  ${If} ${Errors}
    Abort "The files could not be written."
  ${EndIf}
  FindFirst $1 $2 "$INSTDIR\new\*.*"
  ${DoWhile} $2 != ""
    ${If} $2 != "."
    ${AndIf} $2 != ".."
    ${AndIf} $2 != "twinax-desktop.exe"
      !insertmacro PLACE $2
    ${EndIf}
    FindNext $1 $2
  ${Loop}
  FindClose $1
  !insertmacro PLACE "twinax-desktop.exe"
  RMDir /r "$INSTDIR\new"
  StrCpy $Writing 0
  CreateShortcut "$SMPROGRAMS\twinax lab.lnk" "$INSTDIR\twinax-desktop.exe"
  WriteRegStr HKCU "${KEY}" DisplayName "twinax lab"
  WriteRegStr HKCU "${KEY}" DisplayVersion "${VERSION}"
  WriteRegStr HKCU "${KEY}" Publisher "twinax lab authors"
  WriteRegStr HKCU "${KEY}" DisplayIcon "$INSTDIR\twinax-desktop.exe"
  WriteRegStr HKCU "${KEY}" InstallLocation "$INSTDIR"
  WriteRegStr HKCU "${KEY}" UninstallString '"$INSTDIR\uninstall.exe"'
  WriteRegStr HKCU "${KEY}" QuietUninstallString '"$INSTDIR\uninstall.exe" /S'
  SectionGetSize 0 $0
  WriteRegDWORD HKCU "${KEY}" EstimatedSize $0
  WriteRegDWORD HKCU "${KEY}" NoModify 1
  WriteRegDWORD HKCU "${KEY}" NoRepair 1
SectionEnd

Section Uninstall
  Call un.Closed
  Delete "$INSTDIR\twinax-desktop.exe"
  Delete "$INSTDIR\WebView2Loader.dll"
  Delete "$INSTDIR\open-link.ps1"
  Delete "$INSTDIR\icon.png"
  Delete "$INSTDIR\LICENSE.txt"
  Delete "$INSTDIR\OFL-redhattext.txt"
  Delete "$INSTDIR\THIRD-PARTY-CRATES.txt"
  Delete "$INSTDIR\WEBVIEW2-LICENSE.txt"
  Delete "$INSTDIR\uninstall.exe"
  RMDir /r "$INSTDIR\new"
  RMDir "$INSTDIR"
  Delete "$SMPROGRAMS\twinax lab.lnk"
  DeleteRegKey HKCU "${KEY}"
  MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2 "Also remove the list of your servers and your sign-in on this computer?" /SD IDNO IDNO keep
  RMDir /r "$APPDATA\${ID}"
  RMDir /r "$LOCALAPPDATA\${ID}"
  keep:
SectionEnd
