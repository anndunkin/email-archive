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
CloseApplications=force
RestartApplications=no
[InstallDelete]
; libraries of earlier versions; the folder holds no user data
Type: filesandordirs; Name: "{app}\_internal"
[Files]
Source: "..\dist\EmailArchive\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
[Icons]
Name: "{group}\Email Archive"; Filename: "{app}\EmailArchive.exe"
Name: "{autodesktop}\Email Archive"; Filename: "{app}\EmailArchive.exe"
[Run]
Filename: "{app}\EmailArchive.exe"; Description: "Launch Email Archive"; Flags: nowait postinstall skipifsilent
; User data (index and settings in %APPDATA%\EmailArchive, archive files on the NAS) is never removed on uninstall.

[Code]
procedure StopApp();
var rc: Integer;
begin
  { the app may be open in its window; it must be closed before files are replaced or removed }
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /T /IM EmailArchive.exe', '', SW_HIDE, ewWaitUntilTerminated, rc);
  Sleep(1500);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopApp();
  Result := '';
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then StopApp();
end;
