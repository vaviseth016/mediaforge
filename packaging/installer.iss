; Inno Setup Script for MediaForge Downloader (Modular Bundle Edition)
#define MyAppName "MediaForge"
#define MyAppVersion "0.1.0"
#define MyAppPublisher "MediaForge Contributors"
#define MyAppExeName "MediaForge.exe"

[Setup]
AppId={{D37F8F12-88F9-4674-9C78-54CEE49B909A}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppName}
UninstallDisplayIcon={app}\{#MyAppExeName}
SetupIconFile=..\src\mediaforge\resources\mediaforge.ico
OutputDir=..\dist
OutputBaseFilename=MediaForge-0.1.0-Setup
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
; Main MediaForge application files (already contains single canonical tools/ and browser_extension/)
Source: "..\dist\MediaForge\*"; DestDir: "{app}"; Excludes: "*.db,*.sqlite,*.sqlite3,*.dpapi,*cookies*.txt"; Flags: ignoreversion recursesubdirs createallsubdirs

; Application icons (explicitly placed in root)
Source: "..\src\mediaforge\resources\mediaforge.ico"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\src\mediaforge\resources\mediaforge-icon.png"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\mediaforge.ico"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon; IconFilename: "{app}\mediaforge.ico"

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
Filename: "{app}\{#MyAppExeName}"; Flags: nowait postinstall skipifnotsilent
