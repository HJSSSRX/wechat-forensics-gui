# Windows 安装包构建源（packaging）

本目录包含 2.2.2 安装包使用的 **Inno Setup 脚本、WinExe 启动器源码与构建脚本**，方便后续更新版本：

| 路径 | 说明 |
| --- | --- |
| `installer/wechat_forensics.iss` | Inno Setup 6 安装脚本：中文向导、按用户安装、快捷方式、ARP/卸载、AppMutex、卸载保留数据 |
| `launcher/Launcher.cs` | WinExe 启动器源码（C# 5 语法，兼容 .NET Framework 4.x `csc.exe`）：定位内置 `runtime\pythonw.exe` 与 `workbench_app.py`，转发参数，持有 Mutex，错误提示与 `audit\launcher.log` |
| `launcher/AssemblyInfo.cs.template` | 程序集版本模板（`@VERSION4@` 由构建脚本替换） |
| `launcher/launcher.manifest` | `asInvoker` + PerMonitorV2 DPI 的 Win32 manifest |
| `launcher/build_launcher.ps1` | 用 Windows 自带 .NET Framework 4.x `csc.exe` 编译启动器（无需 VS/SDK） |
| `assets/许可协议.txt` | 安装向导许可/合规须知（安装后也随安装目录保留一份） |
| `assets/app.ico`、`app_icon.png` | 产品图标 |
| `assets/wizard-*.bmp/.png` | Inno Setup 6 向导品牌图（由 `make_branding.ps1` 从 `app_icon.png` 生成） |
| `assets/make_branding.ps1` | 重新生成向导品牌图 |
| `assets/ChineseSimplified.isl` | Inno Setup 6 简体中文语言文件（第三方翻译，见文件头） |
| `build_installer.ps1` | 一键构建：编译启动器 → 准备干净载荷 → ISCC 编译 → SHA-256 / 构建信息 |

> 本仓库**不包含** `runtime/`（内置 Python 3.12 与依赖）和已编译的安装包 `.exe`；它们随 GitHub Release 提供。`packaging/out/`、`packaging/work/` 与 `release/` 均为构建产物，已被 `.gitignore` 忽略。

## 前提条件

- Windows 10/11 x64；PowerShell 5.1+（建议 `pwsh` 7）；
- .NET Framework 4.x（`C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe`，Windows 自带）；
- Inno Setup 6（`ISCC.exe`，并带 `Languages\ChineseSimplified.isl`）；
  - 如你的 Inno Setup 没有中文语言文件，把 `packaging/assets/ChineseSimplified.isl` 复制到 `<ISCC 目录>\Languages\`；
  - 可用 `-Iscc "C:\...\ISCC.exe"` 指定路径；
- 一个**完整的应用目录**作为 `-AppDir`：包含本仓库源码 + 可用的 `runtime/`（可从已安装目录、发布安装包解出的载荷或本地构建环境取得）+ `version.json`。
  - 公共仓库本身不含 `runtime/`，所以默认 `-AppDir .` 需要你先把 `runtime/` 放到工作副本中；
  - 安装目录中的 `使用说明.md` 可以不存在：`build_installer.ps1` 会在 `docs/USER_GUIDE.md` 存在时自动复制为载荷里的 `使用说明.md`。

## 方式一：一键构建（推荐）

```powershell
# 在仓库根目录；<app-with-runtime> 是含 runtime 的完整应用工作副本
pwsh -NoProfile -ExecutionPolicy Bypass -File .\packaging\build_installer.ps1 `
  -AppDir "C:\path\to\app-with-runtime" `
  -Version 2.2.2 `
  -Iscc "C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
```

- 默认输出：`release\微信取证分析系统-2.2.2-安装程序.exe`（可用 `-Output` 指定完整路径）；
- 同时写 `packaging\out\build-info.json`、`build.log`、`SHA256SUMS.txt`；`-KeepStaging` 可保留 `packaging\work\payload`；
- 不传 `-AppDir` 时默认使用仓库根目录（要求其中已有 `runtime/`）。
- `-TestRelaxed` 只用于无法写注册表的受限会话的本地验证，**不能作为发布包**。

## 方式二：只编译 WinExe 启动器

```powershell
pwsh -NoProfile -ExecutionPolicy Bypass -File .\packaging\launcher\build_launcher.ps1 -Version 2.2.2
```

输出：`packaging\out\launcher\微信取证分析系统.exe` + `launcher-build.json`。
若需指定 csc：`-Csc "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"`；输入为同目录 `Launcher.cs`、`AssemblyInfo.cs.template`、`launcher.manifest` 与 `packaging\assets\app.ico`。

## 方式三：手工用 Inno Setup 编译 `.iss`

`.iss` 约定的相对路径：

- 载荷：`packaging\work\payload\`（由 `build_installer.ps1` 生成的干净应用目录；必须包含内置 `runtime/` 与 `微信取证分析系统.exe` 启动器）；
- 资源：`packaging\assets\`（`许可协议.txt`、`app.ico`、`wizard-banner.bmp`、`wizard-small.bmp`）。

```powershell
ISCC.exe /DVersion=2.2.2 /DVersionNumeric=2.2.2.0 `
  /O"C:\out" /F"WeChat-Forensics-2.2.2-Setup" `
  ".\packaging\installer\wechat_forensics.iss"
```

- `AppId` 固定为 `{7C4B9F2A-3E6D-4A8B-9C1F-5D2E8A6B4C70}`；升级/修复时不要更改；
- `AppMutex` 为 `WeChatForensicsAnalysisSystem_AppMutex`，必须与 `Launcher.cs` 中一致；
- `OutputBaseFilename` 默认含中文版本名；GitHub Release 上传前可用 ASCII 文件名（如 `WeChat-Forensics-2.2.2-Setup.exe`），安装包内容不变。

## 发布/更新时注意

1. 更新 `version.json`（`version` / `released_at`）与 `packaging/installer/wechat_forensics.iss` 中默认 `Version`（或始终通过 `/DVersion` / `-Version` 传值）；
2. 确认 `app_icon.png`、`app.ico` 已同步（`packaging/assets/` 中的副本也需更新）；
3. 安装包目前**未做代码签名**；对外分发时请按你的发布规范决定是否签名，并在校验收据中记录 SHA-256；
4. 在线更新默认关闭（`update_config.json`: `enabled=false` / `auto_check=false`）；如要启用，需自行准备更新源与签名密钥，`update_pubkey.pem` 只是公开验证公钥；
5. 构建后记得：**不要提交** `runtime/`、`packaging/out/`、`packaging/work/`、`release/` 或安装包 `.exe`；
6. 仅对你拥有或已获明确授权的设备/账号数据做安装包验收。

## 参考流程（2.2.2 发布构建）

1. `build_launcher.ps1 -Version 2.2.2` 编译启动器；
2. `build_installer.ps1` 清理并检查 `len(payload)=3,499 文件 / 274.64 MB`（该数字取决于 runtime 与源码快照）；
3. ISCC 6.0.5 编译安装包（约 80–90 秒；2.2.2 发布包 76,253,764 字节）；
4. 记录 SHA-256 为 `303D0A78012D4D5434A801217E8D1095AF6910AA080CA96FE25001FF67D1BDB3` 并上传到 GitHub Release `v2.2.2`。

> 以上数字是 2.2.2 当时那次发布构建的记录；后续改动源码/依赖/runtime 后，大小与 SHA-256 会变化，请以新构建的 `build-info.json` 为准。
