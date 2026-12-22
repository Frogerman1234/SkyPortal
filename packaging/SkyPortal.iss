; Inno Setup 6. Installs for the current user, so no admin rights are needed and
; the logs folder next to the program stays writable.
#define AppVersion "1.4.0"
[Setup]
AppId={{B0B7C0D6-52C5-4C57-9C1B-6D5A7E0F5E11}
AppName=SkyPortal
AppVersion={#AppVersion}
AppPublisher=Frogerman1234
AppPublisherURL=https://github.com/Frogerman1234/SkyPortal
AppSupportURL=https://github.com/Frogerman1234/SkyPortal/issues
DefaultDirName={localappdata}\Programs\SkyPortal
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.18362
OutputDir=..\release
OutputBaseFilename=SkyPortal-Setup
Compression=lzma2
SolidCompression=yes
UninstallDisplayIcon={app}\SkyPortal.exe
[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"
[Files]
Source: "..\dist\SkyPortal\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "..\icons\README.txt"; DestDir: "{app}\icons"
Source: "..\LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"
Source: "..\THIRD_PARTY.md"; DestDir: "{app}"
Source: "..\licenses\*"; DestDir: "{app}\licenses"; Flags: recursesubdirs
[Tasks]
Name: desktopicon; Description: "Create a desktop shortcut"
[Icons]
Name: "{autoprograms}\SkyPortal"; Filename: "{app}\SkyPortal.exe"
Name: "{autodesktop}\SkyPortal"; Filename: "{app}\SkyPortal.exe"; Tasks: desktopicon
[Run]
Filename: "{app}\SkyPortal.exe"; Description: "Start SkyPortal"; Flags: postinstall nowait skipifsilent
