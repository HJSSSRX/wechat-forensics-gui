; ============================================================================
;  微信取证分析系统 — Inno Setup 6 安装脚本
;
;  可由 ..\build_installer.ps1 调用，也可直接用 Inno Setup 6 手工编译：
;    ISCC.exe /DVersion=2.2.2 /DVersionNumeric=2.2.2.0 ^
;        /O..\out /F微信取证分析系统-2.2.2-安装程序 wechat_forensics.iss
;
;  约定：
;    * 载荷已由 build_installer.ps1 复制、清理到 ..\work\payload（不包含用户数据/开发垃圾）；
;    * 默认按当前用户安装到 %LOCALAPPDATA%\Programs\微信取证分析系统，无需管理员权限；
;    * 卸载不删除用户数据（reports/decrypted/evidence/cases/audit/wechat\keys）。
; ============================================================================

#ifndef Version
  #define Version "2.2.2"
#endif
#ifndef VersionNumeric
  #define VersionNumeric "2.2.2.0"
#endif

#define AppName "微信取证分析系统"
#define AppExeName "微信取证分析系统.exe"
#define AppPublisher "微信取证分析系统项目组"
#define AppMutexName "WeChatForensicsAnalysisSystem_AppMutex"
#define PayloadDir "..\work\payload"
#define AssetsDir "..\assets"

; 可选：受限环境的本地验证构建（build_installer.ps1 -TestRelaxed）会跳过
; HKCU 卸载注册表项与 [Icons] 快捷方式（用于无法写注册表的会话）；
; 正式发布构建不定义这些宏，保留标准 ARP、开始菜单与桌面快捷方式。
#ifdef TestSkipUninstallRegKey
  #define CreateUninstallRegKeyValue "no"
#else
  #define CreateUninstallRegKeyValue "yes"
#endif

[Setup]
; 固定 AppId：升级/修复时识别同一产品（请勿随意更改）。
AppId={{7C4B9F2A-3E6D-4A8B-9C1F-5D2E8A6B4C70}
AppName={#AppName}
AppVersion={#Version}
AppVerName={#AppName} {#Version}
AppPublisher={#AppPublisher}
AppComments=本地离线微信/QQ 数据库取证分析工具（仅限自有设备与已授权账号）
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableDirPage=no
DisableProgramGroupPage=yes
DisableWelcomePage=no
LicenseFile={#AssetsDir}\许可协议.txt
OutputDir=..\out
OutputBaseFilename=微信取证分析系统-{#Version}-安装程序
SetupIconFile={#AssetsDir}\app.ico
WizardStyle=modern
WizardImageFile={#AssetsDir}\wizard-banner.bmp
WizardSmallImageFile={#AssetsDir}\wizard-small.bmp
UninstallDisplayIcon={app}\{#AppExeName}
UninstallDisplayName={#AppName} {#Version}
Compression=lzma2/max
SolidCompression=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
MinVersion=10.0.17763
AppMutex={#AppMutexName}
CloseApplications=yes
RestartApplications=no
CreateUninstallRegKey={#CreateUninstallRegKeyValue}
UsePreviousAppDir=yes
UsePreviousGroup=yes
UsePreviousTasks=yes
SetupLogging=yes
ChangesAssociations=no
ChangesEnvironment=no
VersionInfoVersion={#VersionNumeric}
VersionInfoCompany={#AppPublisher}
VersionInfoDescription={#AppName} 安装程序
VersionInfoProductName={#AppName}
VersionInfoProductVersion={#Version}
VersionInfoTextVersion={#Version}

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
; 桌面快捷方式默认勾选（可取消）；开始菜单快捷方式始终创建。
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
; 整个干净载荷（已排除 wheels、*.bat、__pycache__、用户数据等）。
Source: "{#PayloadDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; 合规须知随安装目录保留一份，便于查阅。
Source: "{#AssetsDir}\许可协议.txt"; DestDir: "{app}"; DestName: "许可协议.txt"; Flags: ignoreversion

#ifndef TestSkipIcons
[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"; Comment: "启动{#AppName}"
Name: "{group}\使用说明"; Filename: "{app}\使用说明.md"; WorkingDir: "{app}"; Comment: "查看{#AppName}使用说明"
Name: "{group}\卸载 {#AppName}"; Filename: "{uninstallexe}"; Comment: "卸载{#AppName}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"; Tasks: desktopicon; Comment: "启动{#AppName}"
#endif

[Run]
; 完成页可勾选“启动”；静默安装不会自动启动。
Filename: "{app}\{#AppExeName}"; Description: "启动 {#AppName}"; Flags: nowait postinstall skipifsilent
Filename: "{app}\使用说明.md"; Description: "查看使用说明"; Flags: shellexec nowait postinstall skipifsilent unchecked

[Code]
function InitializeUninstall(): Boolean;
begin
  Result := True;
  if not UninstallSilent then
  begin
    MsgBox(
      '卸载只会移除「微信取证分析系统」的程序文件。' + #13#10 +
      '以下用户数据默认保留在安装目录中，不会被删除：' + #13#10 +
      '  reports、decrypted、evidence、cases、audit、wechat\keys' + #13#10#13#10 +
      '如需彻底清除敏感数据，请在卸载后手动删除安装目录。' + #13#10#13#10 +
      '单击“确定”继续卸载。',
      mbInformation, MB_OK);
  end;
end;
