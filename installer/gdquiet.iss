#ifndef MyAppVersion
  #define MyAppVersion "3.1.0"
#endif

[Setup]
AppId={{D9C6E4A2-8F3B-4A9E-B1F2-9B83C745D109}
AppName=GD Quiet
AppVersion={#MyAppVersion}
AppVerName=GD Quiet {#MyAppVersion}
AppPublisher=GD Quiet
DefaultDirName={autopf}\GD Quiet
DefaultGroupName=GD Quiet
PrivilegesRequired=lowest
DisableWelcomePage=no
DisableDirPage=no
DisableProgramGroupPage=yes
DisableReadyPage=no
LicenseFile=TERMS.txt
SetupIconFile=..\app\assets\gdquiet.ico
UninstallDisplayIcon={app}\GDQuiet.exe
UninstallDisplayName=GD Quiet
WizardStyle=modern
WizardImageFile=..\app\assets\wizard_side.bmp
WizardSmallImageFile=..\app\assets\wizard_small.bmp
; A running GD Quiet holds this mutex (app/single_instance.py): Setup and the
; uninstaller ask to close it first.
AppMutex=Local\GDQuiet.SingleInstance
CloseApplications=yes
CloseApplicationsFilter=*.exe
RestartApplications=no
Compression=lzma2/max
SolidCompression=yes
OutputDir=..\dist
OutputBaseFilename=GDQuiet-Setup

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

; This installer stays the same between releases (like Steam's): it installs the
; launcher, which updates GD Quiet every time it's opened, plus the app as it was
; when this installer was built so a fresh install works right away. The live
; app is kept in %LOCALAPPDATA%\GDQuiet\app by the launcher.
[Files]
Source: "..\dist\launcher\GDQuiet.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\bundled\*"; DestDir: "{app}\bundled"; Flags: ignoreversion recursesubdirs

[InstallDelete]
; Leftover from before the launcher (the old self-updater's staging files).
Type: files; Name: "{app}\.GDQuiet.exe.*.update"

[UninstallDelete]
; The app the launcher installed and its downloads (settings in %APPDATA% are kept).
Type: filesandordirs; Name: "{localappdata}\GDQuiet"
; Left by GD Quiet when it updates the launcher itself.
Type: files; Name: "{app}\launcher_version.txt"
Type: files; Name: "{app}\GDQuiet.exe.new"

[Icons]
Name: "{group}\GD Quiet"; Filename: "{app}\GDQuiet.exe"; IconFilename: "{app}\GDQuiet.exe"
Name: "{group}\Uninstall GD Quiet"; Filename: "{uninstallexe}"
Name: "{autodesktop}\GD Quiet"; Filename: "{app}\GDQuiet.exe"; IconFilename: "{app}\GDQuiet.exe"; Tasks: desktopicon

[Registry]
; "Start with Windows" (Settings) adds this value; remove it on uninstall.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "GD Quiet"; Flags: uninsdeletevalue

[Run]
Filename: "{app}\GDQuiet.exe"; Description: "{cm:LaunchProgram,GD Quiet}"; Flags: nowait postinstall skipifsilent
