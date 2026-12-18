; 拾课 (Lecture Desk) Windows Inno Setup 6 Installer Script
; Upgrades preserve user data stored in %LOCALAPPDATA%\LectureDesk\data.

#ifndef AppVersion
  #define AppVersion "1.2.2"
#endif

[Setup]
AppId={{7B6F1F18-935B-4B73-9C4A-8D1A735E4F01}
AppName=拾课
AppVersion={#AppVersion}
AppVerName=拾课 {#AppVersion}
AppPublisher=拾课贡献者
AppPublisherURL=https://github.com/Cyc-io/lecture-desk
AppSupportURL=https://github.com/Cyc-io/lecture-desk/issues
AppUpdatesURL=https://github.com/Cyc-io/lecture-desk/releases
DefaultDirName={localappdata}\Programs\LectureDesk
DefaultGroupName=拾课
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
Name: "desktopicon"; Description: "创建桌面快捷方式（拾课）"; GroupDescription: "附加快捷方式:"

[Files]
Source: "..\dist\LectureDesk\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "portable.marker,data\*,THIRD_PARTY_LICENSES\*"
Source: "..\dist\LectureDesk\THIRD_PARTY_LICENSES\*"; DestDir: "{app}\THIRD_PARTY_LICENSES"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "installed.marker"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\拾课"; Filename: "{app}\LectureDesk.exe"; AppUserModelID: "Cyc.LectureDesk"
Name: "{autodesktop}\拾课"; Filename: "{app}\LectureDesk.exe"; AppUserModelID: "Cyc.LectureDesk"; Tasks: desktopicon

[Run]
Filename: "{app}\LectureDesk.exe"; Description: "启动 拾课"; Flags: nowait postinstall skipifsilent
