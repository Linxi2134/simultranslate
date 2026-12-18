; 同传小译 Inno Setup 安装脚本（Inno Setup 6.3+ / 7.x）
; 由 tools/build_installer.py 调用：ISCC.exe /DMyAppVersion=1.9.0 installer\SimulTranslate.iss
; 只安装程序本体（PyInstaller onedir）；模型仍由程序在首次使用时下载到 %LOCALAPPDATA%\SimulTranslate\models。

#define MyAppName "同传小译"
#define MyAppNameEn "SimulTranslate"
#ifndef MyAppVersion
  #define MyAppVersion "1.9.0"
#endif
#define MyAppPublisher "Linxi2134"
#define MyAppURL "https://github.com/Linxi2134/simultranslate"
#define MyAppExeName "SimulTranslate.exe"
#define SourceDir "..\dist\SimulTranslate"

[Setup]
AppId={{B7C6A4F2-6E95-4B7A-9C2D-5A1E8F0B3D64}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases
VersionInfoVersion={#MyAppVersion}.0
VersionInfoDescription={#MyAppName} {#MyAppVersion} 安装程序
VersionInfoProductName={#MyAppNameEn}
DefaultDirName={autopf}\{#MyAppNameEn}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\dist
OutputBaseFilename=SimulTranslate-v{#MyAppVersion}-setup
SetupIconFile=..\assets\app.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName} {#MyAppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no
UsePreviousAppDir=yes
AllowNoIcons=yes
MinVersion=10.0.19041

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务："; Flags: checkedonce

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "*.pdb"
; 安装包不包含 1.1GB 模型；若用户把模型放在程序目录（不推荐），也不会被打进安装包

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\logs"
