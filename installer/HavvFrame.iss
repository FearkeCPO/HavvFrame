; ============================================================================
; HavvFrame — Inno Setup 6 installer (per-user, no admin rights required)
;
; Build (from the repo root, after PyInstaller has produced dist\HavvFrame):
;   iscc /DMyAppVersion=0.1.1 /DMyAppVersionNumeric=0.1.1.0 ^
;        /DStageDir=<abs path to staged HavvFrame folder> installer\HavvFrame.iss
; Usually you do not call ISCC directly — run scripts\release.ps1, which stages
; the clean onedir build (public docs only, no docs/dev, no research/live) and
; passes the defines below.
;
; Installs to %LOCALAPPDATA%\Programs\HavvFrame (per-user), creates Start Menu
; and Desktop shortcuts, registers an uninstaller in "Apps & features", and
; offers to launch HavvFrame at the end. No registry/system-wide changes other
; than the standard per-user uninstall entry. User data (%LOCALAPPDATA%\
; HavvFrame: DB, logs, config) is NOT touched by uninstall.
; ============================================================================

#ifndef MyAppVersion
  #define MyAppVersion "0.1.1"
#endif
#ifndef MyAppVersionNumeric
  #define MyAppVersionNumeric "0.1.1.0"
#endif
; Folder with the onedir PyInstaller build (HavvFrame.exe + _internal). Default
; is the plain build output; release.ps1 overrides it with the clean staging dir.
#ifndef StageDir
  #define StageDir "..\dist\HavvFrame"
#endif

#define MyAppName "HavvFrame"
#define MyAppPublisher "HavvFrame contributors"
#define MyAppCopyright "Copyright (C) 2026 HavvFrame contributors"
#define MyAppExeName "HavvFrame.exe"
#define MyAppId "{{8CADB48A-FF22-4C7A-888A-4D22DAF29607}"

[Setup]
; Stable AppId: upgrades and the uninstaller find the same installation.
AppId={#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppCopyright={#MyAppCopyright}
AppComments=Warframe relic reward HUD: prices, ducats, inventory marks. Uses EE.log + Windows OCR + AlecaFrame cache. Not affiliated with Digital Extremes.
; Per-user install, no elevation prompt, fixed target folder.
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\HavvFrame
DisableDirPage=yes
DisableProgramGroupPage=yes
DefaultGroupName={#MyAppName}
AllowNoIcons=yes
; Windows 10/11 x64 only (the app uses WinRT OCR and 64-bit Python).
MinVersion=10.0
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Output: dist\HavvFrame-<version>-setup.exe
OutputDir=..\dist
OutputBaseFilename=HavvFrame-{#MyAppVersion}-setup
SetupIconFile=..\assets\havvframe.ico
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
LicenseFile=..\LICENSE
CloseApplications=yes
RestartApplications=no
UninstallDisplayName={#MyAppName} {#MyAppVersion}
UninstallDisplayIcon={app}\{#MyAppExeName}
VersionInfoVersion={#MyAppVersionNumeric}
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersion}
VersionInfoCompany={#MyAppPublisher}
VersionInfoDescription={#MyAppName} Setup
VersionInfoCopyright={#MyAppCopyright}

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: checkedonce

[Files]
; Everything from the clean onedir staging folder: HavvFrame.exe, _internal,
; README/LICENSE/CREDITS/THIRD_PARTY/CHANGELOG and public docs/ + screenshots.
Source: "{#StageDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Comment: "{#MyAppName} — Warframe relic reward HUD"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon; Comment: "{#MyAppName} — Warframe relic reward HUD"
Name: "{autoprograms}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; Nothing to stop: HavvFrame runs from the tray; Windows releases the files
; after the user closes it from the tray menu ("Выход").

[Code]
function InitializeSetup(): Boolean;
begin
  Result := True;
end;
