; Lecture Desk Windows Inno Setup 6 Installer Script
; Upgrades preserve user data stored in %LOCALAPPDATA%\LectureDesk\data.

#ifndef AppVersion
  #define AppVersion "1.0.0-rc.1"
#endif

[Setup]
AppId={{7B6F1F18-935B-4B73-9C4A-8D1A735E4F01}
AppName=Lecture Desk
AppVersion={#AppVersion}
AppVerName=Lecture Desk {#AppVersion}
AppPublisher=Lecture Desk Contributors
AppPublisherURL=https://github.com/Cyc-io/lecture-desk
AppSupportURL=https://github.com/Cyc-io/lecture-desk/issues
AppUpdatesURL=https://github.com/Cyc-io/lecture-desk/releases
DefaultDirName={localappdata}\Programs\LectureDesk
DefaultGroupName=Lecture Desk
DisableProgramGroupPage=yes
LicenseFile=..\LICENSE
InfoBeforeFile=..\THIRD_PARTY_NOTICES.md
OutputDir=..\dist
OutputBaseFilename=LectureDesk-{#AppVersion}-windows-x64-setup
SetupIconFile=assets\lecture-desk.ico
UninstallDisplayIcon={app}\LectureDesk.exe
Compression=lzma2/max
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut (Lecture Desk)"; GroupDescription: "Additional shortcuts:"

[Files]
Source: "..\dist\LectureDesk\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "portable.marker,data\*,THIRD_PARTY_LICENSES\*"
Source: "..\dist\LectureDesk\THIRD_PARTY_LICENSES\*"; DestDir: "{app}\THIRD_PARTY_LICENSES"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "installed.marker"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\Lecture Desk"; Filename: "{app}\LectureDesk.exe"
Name: "{autodesktop}\Lecture Desk"; Filename: "{app}\LectureDesk.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\LectureDesk.exe"; Description: "Launch Lecture Desk"; Flags: nowait postinstall skipifsilent
