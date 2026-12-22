; WeChatBot Desktop installer (Inno Setup 7)
; Build with tools\build.ps1 or:
;   "C:\Users\Administrator\AppData\Local\Programs\Inno Setup 7\ISCC.exe" installer.iss

#define MyAppName "WeChatBot"
#define MyAppVersion "4.9.2"
#define MyAppPublisher "WeChatBot"
#define MyAppURL "https://github.com/iwyxdxl/WeChatBot_WXAUTO_SE"
#define MyAppExeName "WeChatBot.exe"

[Setup]
AppId={{8E2E8D0C-6E0B-4C8F-9A5D-3C8B1C7F6D21}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
AppCopyright=GPL-3.0-or-later · based on KouriChat / WeChatBot_WXAUTO_SE
DefaultDirName={localappdata}\Programs\WeChatBot
DefaultGroupName=WeChatBot
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=release
OutputBaseFilename=WeChatBot_Setup_4.9.2
SetupIconFile=assets\app.ico
UninstallDisplayIcon={app}\WeChatBot.exe
UninstallDisplayName=WeChatBot 微信聊天机器人
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
WizardImageFile=assets\installer\sidebar.bmp
WizardSmallImageFile=assets\installer\small.bmp
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
CloseApplications=yes
RestartApplications=no
AppMutex=WeChatBotDesktopMutex
SetupLogging=yes
VersionInfoVersion=4.9.2.0
VersionInfoCompany=WeChatBot
VersionInfoDescription=WeChatBot 微信聊天机器人桌面版 安装程序
VersionInfoProductName=WeChatBot
VersionInfoProductVersion=4.9.2
VersionInfoTextVersion=4.9.2

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "快捷方式："; Flags: checkedonce

[Files]
Source: "dist\WeChatBot.exe"; DestDir: "{app}"; Flags: ignoreversion overwritereadonly
Source: "LICENSE"; DestDir: "{app}"; Flags: ignoreversion overwritereadonly
Source: "LICENSE_COMPLIANCE.md"; DestDir: "{app}"; Flags: ignoreversion overwritereadonly
Source: "DEPENDENCIES.txt"; DestDir: "{app}"; Flags: ignoreversion overwritereadonly
Source: "THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion overwritereadonly
Source: "使用说明.md"; DestDir: "{app}"; Flags: ignoreversion overwritereadonly
Source: "readme.md"; DestDir: "{app}"; Flags: ignoreversion overwritereadonly
Source: "docs\LATEST_WECHAT.md"; DestDir: "{app}\docs"; Flags: ignoreversion overwritereadonly
Source: "docs\AUTO_MOMENTS.md"; DestDir: "{app}\docs"; Flags: ignoreversion overwritereadonly
Source: "docs\LIFE_AND_MEMORY.md"; DestDir: "{app}\docs"; Flags: ignoreversion overwritereadonly
Source: "docs\AUTO_FRIEND_ACCEPT.md"; DestDir: "{app}\docs"; Flags: ignoreversion overwritereadonly
Source: "docs\PHOTO_REQUESTS.md"; DestDir: "{app}\docs"; Flags: ignoreversion overwritereadonly
Source: "docs\AUTO_UPDATE.md"; DestDir: "{app}\docs"; Flags: ignoreversion overwritereadonly
Source: "docs\GLOBAL_BRAIN.md"; DestDir: "{app}\docs"; Flags: ignoreversion overwritereadonly
Source: "docs\VOICE.md"; DestDir: "{app}\docs"; Flags: ignoreversion overwritereadonly
; GPL-3.0 source for the modified wxbot.py compatibility layer.
Source: "wxbot.py"; DestDir: "{app}\source"; Flags: ignoreversion overwritereadonly
Source: "assets\banner.png"; DestDir: "{app}"; Flags: ignoreversion overwritereadonly
Source: "assets\wechat-support-qr.jpg"; DestDir: "{app}\assets"; Flags: ignoreversion overwritereadonly
Source: "assets\wechat-contact-qr.jpg"; DestDir: "{app}\assets"; Flags: ignoreversion overwritereadonly

[Icons]
Name: "{autoprograms}\WeChatBot"; Filename: "{app}\WeChatBot.exe"; WorkingDir: "{app}"; Comment: "WeChatBot 微信聊天机器人"
Name: "{autodesktop}\WeChatBot"; Filename: "{app}\WeChatBot.exe"; WorkingDir: "{app}"; Tasks: desktopicon; Comment: "WeChatBot 微信聊天机器人"

[Run]
Filename: "{app}\WeChatBot.exe"; Description: "启动 WeChatBot"; Flags: nowait postinstall skipifsilent

[Code]
function InitializeUninstall(): Boolean;
var
  DataDir: String;
begin
  Result := True;
  DataDir := ExpandConstant('{localappdata}\WeChatBot');
  if DirExists(DataDir) then
  begin
    if MsgBox('是否同时删除 WeChatBot 的配置、提示词、聊天记录和记忆数据？' + #13#10 + #13#10 +
              '数据位置：' + DataDir + #13#10 +
              '选择“否”将保留这些数据，方便以后重新安装时继续使用。',
              mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
    begin
      DelTree(DataDir, True, True, True);
    end;
  end;
end;
