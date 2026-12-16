; Inno Setup 6 script for the Windows build (scripts\build_win.ps1 -Installer).
; Expects dist\Freefall\ from PyInstaller and passes the version in as
; /DAppVersion=<version>. Installs per user by default (no administrator
; prompt); "Install for all users" is offered on the second page.

#define AppName "Freefall"
#define AppPublisher "Freefall contributors"
#define AppExe "Freefall.exe"
#define CliExe "freefall-cli.exe"
#ifndef AppVersion
  #define AppVersion "0.2.0"
#endif

[Setup]
AppId={{7E2A5C5E-9E0B-4C1B-8A6E-1F0B6F1B7C42}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
LicenseFile=..\..\LICENSE
OutputDir=..\..\dist
OutputBaseFilename=Freefall-Setup-{#AppVersion}
SetupIconFile=freefall.ico
UninstallDisplayIcon={app}\{#AppExe}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; {autopf} + lowest: per-user install under %LOCALAPPDATA%\Programs without UAC.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
MinVersion=10.0

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\..\dist\Freefall\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion
; Where provider keys go. Freefall reads them from the environment and never
; writes them to disk; this copy is for reference, next to the program.
Source: "..\..\.env.example"; DestDir: "{app}"; DestName: ".env.example"; Flags: ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"
Name: "{group}\{#AppName} (command line)"; Filename: "{cmd}"; Parameters: "/k ""{app}\{#CliExe}"" doctor"; WorkingDir: "{app}"; IconFilename: "{app}\{#CliExe}"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#StringChange(AppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; comtypes' generated UIA client cache (act/uia_win.py, frozen builds only).
Type: filesandordirs; Name: "{localappdata}\Freefall\comtypes-gen"
