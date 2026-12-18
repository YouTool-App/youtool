; YouTool installer (Inno Setup 6). Built by build.ps1, which passes AppVersion, Stage and Root.
; Per-user install, no admin: program in %LOCALAPPDATA%\Programs\YouTool, models and log in
; %LOCALAPPDATA%\YouTool, downloads in the folder chosen during setup (default Music\YouTool).

#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#ifndef Stage
  #define Stage "build\app"
#endif
#ifndef Root
  #define Root ".."
#endif

[Setup]
AppId={{6E0C2B7A-4F3D-4C55-9B9E-2D7A1C5E8F41}
AppName=YouTool
AppVersion={#AppVersion}
AppPublisher=YouTool
DefaultDirName={localappdata}\Programs\YouTool
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
SetupIconFile={#Root}\youtool.ico
UninstallDisplayIcon={app}\youtool.ico
UninstallDisplayName=YouTool
OutputDir=Output
OutputBaseFilename=YouTool-Setup-{#AppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no

[Types]
Name: "standard"; Description: "Standard (downloading, tagging, artwork)"
Name: "full"; Description: "Standard + AI tools (downloads about 1 GB during setup)"
Name: "custom"; Description: "Custom"; Flags: iscustom

[Components]
Name: "main"; Description: "YouTool, with its own Python, ffmpeg and deno"; Types: standard full custom; Flags: fixed
Name: "ai"; Description: "AI tools: style guess, artwork upscaling, beat maps, tempo fix (about 1 GB download; can also be added later from the tray menu)"; Types: full

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "autostart"; Description: "Start YouTool in the system tray when I sign in to Windows"; GroupDescription: "Startup:"; Flags: unchecked

[Files]
Source: "{#Stage}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Dirs]
Name: "{localappdata}\YouTool"

[INI]
Filename: "{localappdata}\YouTool\settings.ini"; Section: "YouTool"; Key: "Downloads"; String: "{code:GetDownloadsDir}"

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "YouTool"; ValueData: """{app}\python\pythonw.exe"" ""{app}\tray.py"" --no-browser"; Tasks: autostart; Flags: uninsdeletevalue

[Icons]
Name: "{autoprograms}\YouTool"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\tray.py"""; WorkingDir: "{app}"; IconFilename: "{app}\youtool.ico"; Comment: "YouTool - download and tag music for your DJ library"
Name: "{autodesktop}\YouTool"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\tray.py"""; WorkingDir: "{app}"; IconFilename: "{app}\youtool.ico"; Comment: "YouTool - download and tag music for your DJ library"; Tasks: desktopicon

[Run]
Filename: "{cmd}"; Parameters: "/c """"{app}\install-ai.cmd"""""; WorkingDir: "{app}"; StatusMsg: "Installing AI tools (about 1 GB, this can take a while)..."; Components: ai; Flags: waituntilterminated
Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\tray.py"""; WorkingDir: "{app}"; Description: "Start YouTool now"; Flags: postinstall nowait skipifsilent

[UninstallRun]
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -Command ""Get-Process python,pythonw -ErrorAction SilentlyContinue | Where-Object {{ $_.Path -like '{app}\*' } | Stop-Process -Force"""; Flags: runhidden waituntilterminated; RunOnceId: "StopYouTool"

[UninstallDelete]
; Packages added later (AI tools, yt-dlp updates) and __pycache__ are not in the setup's file list.
Type: filesandordirs; Name: "{app}"
Type: files; Name: "{localappdata}\YouTool\youtool.log"
Type: files; Name: "{localappdata}\YouTool\tray.log"
Type: dirifempty; Name: "{localappdata}\YouTool"

[Code]
var
  DownloadsPage: TInputDirWizardPage;

function GetDownloadsDir(Param: String): String;
begin
  Result := DownloadsPage.Values[0];
end;

procedure InitializeWizard;
var
  Current: String;
begin
  DownloadsPage := CreateInputDirPage(wpSelectDir, 'Downloads folder',
    'Where should YouTool save your music?',
    'YouTool saves downloaded tracks here. Pick an existing library folder to keep using it. ' +
    'Uninstalling YouTool never deletes this folder.', False, '');
  DownloadsPage.Add('');
  Current := GetIniString('YouTool', 'Downloads', '', ExpandConstant('{localappdata}\YouTool\settings.ini'));
  if Current = '' then
    Current := ExpandConstant('{%USERPROFILE}\Music\YouTool');
  DownloadsPage.Values[0] := Current;
end;

procedure StopRunningYouTool;
var
  Code: Integer;
begin
  Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -Command "Get-Process python,pythonw -ErrorAction SilentlyContinue | Where-Object { $_.Path -like ''' +
    ExpandConstant('{app}') + '\*'' } | Stop-Process -Force"', '', SW_HIDE, ewWaitUntilTerminated, Code);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopRunningYouTool;   // upgrading over a running copy
  Result := '';
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Models: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    // "Start with Windows" may have been switched on from the tray menu rather than by setup.
    RegDeleteValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'YouTool');
    DeleteIniEntry('YouTool', 'Downloads', ExpandConstant('{localappdata}\YouTool\settings.ini'));
    DeleteFile(ExpandConstant('{localappdata}\YouTool\settings.ini'));
    Models := ExpandConstant('{localappdata}\YouTool\models');
    if DirExists(Models) then
      if (not UninstallSilent) and (MsgBox('Also delete the AI models YouTool downloaded (' + Models + ')?' + #13#10 +
         'Your music in the downloads folder is kept either way.', mbConfirmation, MB_YESNO) = IDYES) then
        DelTree(Models, True, True, True);
    RemoveDir(ExpandConstant('{localappdata}\YouTool'));
  end;
end;
