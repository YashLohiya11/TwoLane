; The installer: dist\TwoLane-Setup.exe. build.py makes it with Inno Setup 6 (https://jrsoftware.org/isinfo.php).
; It installs for one user, so it needs no admin rights.

#define Name "TwoLane"
#ifndef Version
  #error Run build.py, it knows the version.
#endif

[Setup]
AppId={{6E0C2B1D-3B57-4C0E-9C55-7A1F0D8E2A64}
AppName={#Name}
AppVersion={#Version}
AppVerName={#Name} {#Version}
AppPublisher=Yash Lohiya
AppPublisherURL=https://github.com/YashLohiya11/TwoLane
AppSupportURL=https://github.com/YashLohiya11/TwoLane/issues
VersionInfoVersion={#Version}
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
DefaultDirName={localappdata}\Programs\{#Name}
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
; We ask for that ourselves, see below. Windows would close it without a question, and cut off Epic.
CloseApplications=no
SetupIconFile=twolane\icon.ico
UninstallDisplayIcon={app}\{#Name}.exe
WizardStyle=modern dynamic
Compression=lzma2/max
SolidCompression=yes
OutputDir=dist
OutputBaseFilename={#Name}-Setup

[Messages]
; There is only one page before it starts, so it says what it is for
WizardSelectTasks=Install {#Name}
SelectTasksDesc=Download over your WiFi and your phone at the same time.
SelectTasksLabel2=Press Install. After that, {#Name} is in your Start menu.

[Tasks]
Name: desktop; Description: "Also put it on the desktop"

[InstallDelete]
; What an older version had and this one doesn't
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "dist\{#Name}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs

[Icons]
Name: "{autoprograms}\{#Name}"; Filename: "{app}\{#Name}.exe"; AppUserModelID: "{#Name}"
Name: "{autodesktop}\{#Name}"; Filename: "{app}\{#Name}.exe"; AppUserModelID: "{#Name}"; Tasks: desktop

[Run]
Filename: "{app}\{#Name}.exe"; Description: "Open {#Name}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; After a crash, Windows may still point to TwoLane
Filename: "{app}\{#Name}.exe"; Parameters: "--tidy-up"; RunOnceId: "TidyUp"

[UninstallDelete]
Type: filesandordirs; Name: "{userappdata}\{#Name}"

[Code]
function IsClosed(): Boolean;
begin
  Result := True;
  while Result and CheckForMutexes('{#Name} is running') do
    Result := SuppressibleMsgBox('{#Name} is still open. Please close it, then choose Retry.' + #13#10#13#10 +
      'If you can''t see it, Steam or Epic Games still needs it to go online. Close those first: ' +
      'right-click their icon next to the clock and choose Exit.', mbError, MB_RETRYCANCEL, IDCANCEL) = IDRETRY;
end;

procedure CurPageChanged(Page: Integer);
begin
  if Page = wpSelectTasks then
    WizardForm.NextButton.Caption := SetupMessage(msgButtonInstall);
end;

function InitializeSetup(): Boolean;
begin
  Result := IsClosed();
end;

function InitializeUninstall(): Boolean;
begin
  Result := IsClosed();
end;
