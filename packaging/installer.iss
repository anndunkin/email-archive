; Inno Setup script. AppVersion is passed in: iscc /DAppVersion=0.1.0 packaging\installer.iss
#ifndef AppVersion
#define AppVersion "0.0.0"
#endif
[Setup]
AppName=Email Archive
AppVersion={#AppVersion}
AppId={{B6E1D1F4-5A52-4B7A-9C0A-3E5D2E7A1A11}
DefaultDirName={autopf}\Email Archive
DefaultGroupName=Email Archive
OutputDir=..\dist-installer
OutputBaseFilename=EmailArchiveSetup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=lowest
UninstallDisplayName=Email Archive
[Files]
Source: "..\dist\EmailArchive\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
[Icons]
Name: "{group}\Email Archive"; Filename: "{app}\EmailArchive.exe"
Name: "{autodesktop}\Email Archive"; Filename: "{app}\EmailArchive.exe"
[Run]
Filename: "{app}\EmailArchive.exe"; Description: "Launch Email Archive"; Flags: nowait postinstall skipifsilent
; User data (index and settings in %APPDATA%\EmailArchive, archive files on the NAS) is never removed on uninstall.
