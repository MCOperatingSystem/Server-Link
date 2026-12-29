; Inno Setup: the Windows installer of Server Link (built by build.ps1 in CI).
; Installs for everyone, starts the background service at every sign-in, lets Server Link
; through Windows' firewall for machines on the same network (also when Windows calls the Wi-Fi "public"), and can mark the computer as a
; server (the network's admin decides its setup, like the server-link-server package).

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{6E0C7C4A-5B1D-4E43-9B8C-2D5E5A1F7C31}
AppName=Server Link
AppVersion={#AppVersion}
AppPublisher=MC OS
AppPublisherURL=https://github.com/MCOperatingSystem/Server-Link
DefaultDirName={autopf}\Server Link
DefaultGroupName=Server Link
DisableProgramGroupPage=yes
OutputDir=..\..\out
#ifdef Arm64
OutputBaseFilename=server-link-{#AppVersion}-windows-arm64-setup
#else
OutputBaseFilename=server-link-{#AppVersion}-windows-setup
#endif
Compression=lzma2/max
SolidCompression=yes
#ifdef Arm64
ArchitecturesAllowed=arm64
ArchitecturesInstallIn64BitMode=arm64
#else
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
#endif
PrivilegesRequired=admin
WizardStyle=modern
UninstallDisplayName=Server Link
CloseApplications=force
RestartApplications=no
#ifdef Sign
SignTool=mcos
#endif

[Tasks]
Name: "desktopicon"; Description: "Put Server Link on the desktop"; Flags: unchecked
Name: "server"; Description: "This computer is a server (the network's admin decides its setup)"; Flags: unchecked

[Files]
Source: "..\..\dist\Server Link\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Dirs]
Name: "{commonappdata}\Server Link"

[Icons]
Name: "{group}\Server Link"; Filename: "{app}\Server Link.exe"
Name: "{group}\MCOS Messenger"; Filename: "{app}\Server Link.exe"; Parameters: "--messenger"
Name: "{autodesktop}\Server Link"; Filename: "{app}\Server Link.exe"; Tasks: desktopicon
Name: "{commonstartup}\Server Link (background)"; Filename: "{app}\Server Link.exe"; Parameters: "--daemon"

[Run]
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""Server Link"""; Flags: runhidden; StatusMsg: "Letting Server Link through the firewall…"
; (also Windows' own "block" rules, made when someone pressed Cancel on its "allow access?" question: they win over "allow")
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=all program=""{app}\Server Link.exe"""; Flags: runhidden
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=all program=""{app}\server-link.exe"""; Flags: runhidden
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""Server Link"" dir=in action=allow program=""{app}\Server Link.exe"" enable=yes profile=any remoteip=localsubnet,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,169.254.0.0/16,fe80::/10,fc00::/7"; Flags: runhidden
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""Server Link"" dir=in action=allow program=""{app}\server-link.exe"" enable=yes profile=any remoteip=localsubnet,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,169.254.0.0/16,fe80::/10,fc00::/7"; Flags: runhidden
Filename: "{app}\Server Link.exe"; Parameters: "--daemon"; Flags: nowait runasoriginaluser
Filename: "{app}\Server Link.exe"; Description: "Open Server Link"; Flags: nowait postinstall skipifsilent runasoriginaluser

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/F /IM ""Server Link.exe"""; Flags: runhidden; RunOnceId: "stop"
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -Command ""Get-Process ffmpeg,ffplay -ErrorAction SilentlyContinue | Where-Object {{ $_.Path -like '{app}\*' }} | Stop-Process -Force"""; Flags: runhidden; RunOnceId: "stopffmpeg"
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""Server Link"""; Flags: runhidden; RunOnceId: "firewall"

[UninstallDelete]
Type: files; Name: "{commonappdata}\Server Link\server"

[Code]
// stop the running Server Link first (an update replaces its files)
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM "Server Link.exe"', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM server-link.exe', '', SW_HIDE, ewWaitUntilTerminated, Code);
  // (and its own ffmpeg / ffplay, not anyone else's)
  Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -Command "Get-Process ffmpeg,ffplay -ErrorAction SilentlyContinue | Where-Object { $_.Path -like ''' +
    ExpandConstant('{app}') + '\*'' } | Stop-Process -Force"', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Result := '';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Mark: String;
begin
  if CurStep = ssPostInstall then
  begin
    Mark := ExpandConstant('{commonappdata}\Server Link\server');
    if WizardIsTaskSelected('server') then
      SaveStringToFile(Mark, 'server' + #13#10, False)
    else if FileExists(Mark) and not WizardIsTaskSelected('server') and not WizardSilent then
      DeleteFile(Mark);
  end;
end;
