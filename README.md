# 微信取证分析系统 · WeChat Forensics Workbench

[![Release](https://img.shields.io/github/v/release/HJSSSRX/wechat-forensics-gui?display_name=tag)](https://github.com/HJSSSRX/wechat-forensics-gui/releases/latest)
[![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11%20x64-0a66c2)](#系统要求)
[![Python](https://img.shields.io/badge/python-3.12-3776ab)](requirements.txt)
[![License](https://img.shields.io/badge/license-source--available%20%2F%20authorized%20use-e6a23c)](LICENSE)

面向 **Windows 的本地微信取证桌面软件**：把「读取本机微信数据 → 只读固定 → 解密 → 归一化分析 → 微信还原 / 报告导出」放进一个图形界面。

> **用途边界（请先读）**：仅用于**本人所有**，或已获得**明确授权**的设备、账号的本地取证、数据恢复与安全研究。严禁用于未授权访问、侵犯隐私或任何违法用途。
> 本仓库**不包含**任何真实聊天记录、账号信息、密钥、解密数据库、报告、导出包或媒体文件；安装包也**不上传**这些数据。

---

## 下载与安装

- **最新发布**：[GitHub Releases](https://github.com/HJSSSRX/wechat-forensics-gui/releases/latest)
- 安装包：`WeChat-Forensics-2.2.2-Setup.exe`
  - 大小：**76,253,764 字节（约 72.72 MB）**
  - SHA-256：`303D0A78012D4D5434A801217E8D1095AF6910AA080CA96FE25001FF67D1BDB3`
- Windows 10 / 11 x64；默认按当前用户安装到 `%LOCALAPPDATA%\Programs\微信取证分析系统`，**不需要管理员权限、不需要另装 Python、不联网**。
- 安装包已带可离线运行的 Python 3.12 运行时与依赖（约 280 MB 解压后）；首次启动会进入四区工作台。

> GitHub Release 资产名使用 ASCII：`WeChat-Forensics-2.2.2-Setup.exe`（本地构建中文名 `微信取证分析系统-2.2.2-安装程序.exe` 为同一文件、SHA 相同）。
>
> 校验：下载后可在 PowerShell 运行 `Get-FileHash .\WeChat-Forensics-2.2.2-Setup.exe -Algorithm SHA256`，应得到上面的值。安装包只由本仓库源码构建，发布页同时提供 `SHA256SUMS.txt`。

详细步骤见 **[docs/USER_GUIDE.md](docs/USER_GUIDE.md)**；功能与验收见 **[docs/ACCEPTANCE.md](docs/ACCEPTANCE.md)**、**[CHANGELOG.md](CHANGELOG.md)**。

## 界面预览（合成测试数据）

> 以下为旧版完整界面（仍随 2.2.2 提供，设置页可进入）在**合成 QA 数据**上的截图；不包含任何真实聊天、账号或证据。2.2.2 四区工作台 / 微信还原界面未公开真实样本截图，以避免泄露数据。

| 旧版完整界面 · 取证中心 | 旧版完整界面 · 聊天记录 |
| --- | --- |
| ![overview](docs/images/legacy-ui/01-overview.png) | ![chat](docs/images/legacy-ui/02-chat.png) |
| **敏感信息线索（合成测试）** | **扩展工具箱** |
| ![entities](docs/images/legacy-ui/03-entity-clues.png) | ![toolbox](docs/images/legacy-ui/04-toolbox.png) |

界面文字、数据均为合成测试数据（`QA合成-阿尔法`、`测试`联系人等）；真实数据只在你的本机处理。

## 它能做什么

### 1. 取证流程（老版完整界面 + 四区工作台）

- **环境自检**：微信安装位置、数据目录、Frida 组件、权限与磁盘空间。
- **只读固定**：先对数据做只读快照与 SHA-256 清单，再对快照进行解密；报告保留来源与固定信息。
- **SQLCipher 4 解密 / 数据归一化**：消息、联系人、会话、群聊、时间线、敏感信息线索（手机号/证件/银行卡等实体）、资金流水。
- **报告与导出**：Markdown、Word（DOCX）、PDF、CSV、证据清单/ZIP。
- **扩展工具箱**：公众号与收藏、朋友圈、聊天多媒体、聊天查看网页服务。

### 2. 四区工作台与「微信还原」

2.1 起默认入口为 **数据提取 / 数据管理 / 案件 / 设置** 四区工作台，首期工具为 **微信还原**：读取原始解密库，生成独立的只读本地 HTML，按电脑版微信 4.2.1.11 的布局浏览：

- 聊天记录：文字、图片（灯箱）、视频、语音、文件、表情、位置、链接、小程序、视频号、音乐、引用、合并转发；
- **折叠的群聊 / 折叠置顶聊天**、未读徽标与「只看未读」、提取时未读汇总；
- 转账 / 收款 / 红包 / 群收款的**完整详情**与同笔关联回执定位；
- 通讯录**标签、备注、朋友权限、星标**；**人物名片 / 推荐朋友**完整资料；
- **收藏夹**全部可点开（链接、图片、笔记、聊天记录、文件、HTML、视频号）；
- **合并转发**递归查看（含嵌套记录与本地图片回收）；
- **朋友圈**动态与本地缓存图库、在线 URL 并存；
- **联网内容不拦截**：链接、视频号、在线图片/视频、位置等保留原始 `http(s)` URL，联网可打开、断网自然打不开；
- **提取时间戳**固定显示在还原页顶部，取自数据包自动解析的 `extracted_at`。

### 3. 媒体快照与可播放视频

- 媒体快照把图片、语音（SILK/OPUS → WAV）、视频、文件、表情、头像、朋友圈缓存、收藏缓存、合并转发内图片固定为只读副本；并记录文件级校验信息。
- 微信缓存中的视频 MP4 常为 **HEVC/H.265**，Edge 能读出时长却解码不出画面。2.2.2 起保留原始 MP4，另生成 **H.264/AAC 派生播放副本**（需要本机有 `ffmpeg`）；页面播放派生副本，并可分别「另存为视频」「另存为原始文件」。
- 本机缓存中**确实没有 MP4** 的视频（只有缩略图）会明确标注「视频未缓存」，并显示可用的元数据（MD5、时长、尺寸、大小等），**不伪造可播放内容**。
- **语音转文字**：微信 4.2.1.11 本地库不保存转写文本，因此这是派生功能——Windows 自带中文 SAPI 的本地听写（实验性、低置信度、无标点，明确声明不是微信原文）。没有结果时显示「未识别（可播放原声）」。**不会上传音频**。
- 所有图片/视频/语音/缩略图的「另存为」走系统保存对话框；工作台启动的还原窗口使用 Edge 的本地文件读取参数，可把原文件写入你选择的位置。

> 具体已验证数据、实际限制见 **[docs/LIMITATIONS.md](docs/LIMITATIONS.md)** 与 **[docs/ACCEPTANCE.md](docs/ACCEPTANCE.md)**。

## 系统要求

| 项目 | 要求 |
| --- | --- |
| 操作系统 | Windows 10 / 11 x64（当前验证环境 Windows 11 x64） |
| 微信 | 电脑版微信 4.x；当前基线 **4.2.1.11**（不同版本可能需更新策略文件） |
| 安装版 | 无需额外依赖；安装器自带 Python 3.12 与全部运行依赖 |
| 源码运行 | Python 3.12 x64 + [requirements.txt](requirements.txt) |
| 可选 | `ffmpeg`（PATH 或 `%LOCALAPPDATA%\Microsoft\WinGet\Links\ffmpeg.exe`），用于 HEVC 视频派生 H.264 播放副本；没有时原始视频仍保留，但可能无法在 Edge 中解码 |
| 权限 | 安装版按当前用户安装即可；读取其他用户数据、Frida 注入等场景需按本机环境授权 |

## 从源码运行

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# 旧版完整界面
python forensics_app.py

# 2.1+ 四区工作台（提取/管理/案件/设置）
python workbench_app.py
```

工作台导入已有报告时，如果同账号/同解密目录存在可用媒体快照，会自动复用；没有快照时首次打开微信还原会提示补建。所有生成的数据写入程序数据目录（安装版在 `%LOCALAPPDATA%\Programs\微信取证分析系统` 下），**不会写进源码目录，也不应提交到 Git**。

> 注意：`extract_key_wechat.py` 的密钥提取涉及微信进程重启 / Frida 注入；请只在本人或已获明确授权的机器、账号上操作，并先阅读 **[docs/USER_GUIDE.md](docs/USER_GUIDE.md)**。

## 构建 Windows 安装包

安装器与启动器源码在 **`packaging/`**，可直接用于后续版本更新：

- `packaging/installer/wechat_forensics.iss`：Inno Setup 6 安装脚本；
- `packaging/launcher/Launcher.cs`、`AssemblyInfo.cs.template`、`launcher.manifest`、`build_launcher.ps1`：WinExe 启动器源码与编译脚本（Windows 自带 .NET Framework 4.x `csc.exe`）；
- `packaging/assets/`：许可协议、图标、向导图、`ChineseSimplified.isl`、品牌图生成脚本；
- `packaging/build_installer.ps1`：编译启动器 → 干净载荷 → ISCC → SHA-256 的一键构建脚本。

```powershell
# 需要 -AppDir 指向含 runtime/ 的完整应用目录（公共仓库不含 runtime）
pwsh -NoProfile -ExecutionPolicy Bypass -File .\packaging\build_installer.ps1 `
  -AppDir "C:\path\to\app-with-runtime" -Version 2.2.2 `
  -Iscc "C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
```

详细依赖、手工编译 `.iss` 与发布注意事项见 **[packaging/README.md](packaging/README.md)**。

## 架构

```mermaid
flowchart TD
    W[本机微信 4.x<br/>db_storage / 媒体缓存] --> K[wechat/: 路径发现 / 密钥提取 / SQLCipher 解密]
    K --> S[oneclick.py: 只读快照 + SHA-256 清单]
    S --> D[decrypted 明文库]
    D --> A[analyze/: 归一化 analysis.db / 统计 / 时间线 / 关系 / 资金 / 实体 / 报告]
    D --> R[app/workbench/restore_raw.py: 原始库 → 还原快照]
    D --> M[media_snapshot.py: 图片/语音/视频/文件/表情/头像/朋友圈/收藏/合并图片]
    M --> V[video_playback.py: HEVC → H.264 派生播放副本]
    M --> T[voice_text.py: SAPI 本地听写（实验性）]
    R --> B[restore_build.py: 自包含只读 HTML + media + 导出 ZIP]
    V --> B
    T --> B
    A --> G[报告: Markdown / DOCX / PDF / CSV]
    A --> U[PySide6 旧版完整界面 + 四区工作台]
    B --> U
```

更完整模块说明：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

## 仓库结构

```text
wechat-forensics-gui/
├─ app/                  PySide6 旧版完整界面 + 2.1+ 四区工作台
│  └─ workbench/         工作台、还原/媒体快照/视频/语音模块 + restore_template/{index.html,app.js,style.css}
├─ analyze/              归一化分析、统计、关系、时间线、实体、资金、报告
├─ wechat/               微信 4.x 数据路径、Frida/密钥、SQLCipher 解密、图片/媒体工具与策略 JSON
├─ qq/                   QQ 相关实验模块（未跑通，不影响微信主流程）
├─ web/                  可选本地只读网页聊天查看服务
├─ tools/                安装完整性自检
├─ packaging/            Inno Setup .iss、WinExe launcher 源码、assets 与构建脚本
├─ docs/                 用户指南、架构、验收、限制、隐私与安全
├─ docs/ci-workflow.sample.yml  可选轻量 CI 样例（Python 语法编译检查）
├─ requirements.txt      Python 依赖
├─ forensics_app.py      旧版完整界面入口
├─ workbench_app.py      四区工作台入口
├─ oneclick.py           一键只读取证流程
├─ version.json          当前版本元数据
└─ LICENSE / SECURITY.md / PRIVACY.md / CONTRIBUTING.md / CHANGELOG.md
```

**不包含在仓库中**：`runtime/`（安装包内置的 Python 运行时）、安装包 `.exe`、`wechat/keys/`、`decrypted/`、`evidence/`、`reports/`、`cases/`、根目录 `workbench/` 用户状态（包括 `media_snapshots` / `restore_runtime` / `exports`）、`audit/`、任何真实数据样本、日志与真实截图。`.gitignore` 已做兜底（注意 `app/workbench/` 是源码，不会被忽略）。

## 数据、隐私与安全

- **数据不出本机**：提取、解密、分析、媒体快照、还原、导出都在本机完成；默认不自动联网、不自动更新。只有你主动点击的在线链接/朋友圈图片等才由浏览器联网。
- **本仓库不含数据**：没有真实聊天、密钥、账号、报告或媒体。请勿在 Issue/PR 中粘贴真实聊天、密钥、wxid、手机号、身份证号、导出文件或截图。
- **敏感产物位置**：`wechat/keys/`（密钥）、`decrypted/`（明文库）、`evidence/`（只读快照）、`reports/`（分析结果）、`cases/`、`workbench/`；请按证据管理规定保管，用毕清理。安装包卸载器默认保留这些数据，卸载后需手动清理安装目录。
- 安全漏洞请按 **[SECURITY.md](SECURITY.md)** 私下报告；隐私与数据处理说明见 **[PRIVACY.md](PRIVACY.md)**。

## 测试与验证

- CI 样例：[docs/ci-workflow.sample.yml](docs/ci-workflow.sample.yml) 在 Windows 上执行 Python 3.12 语法编译检查（不读取真实微信数据）。当前仓库未启用 Actions；授予 `workflow` 权限后可把它复制到 `.github/workflows/ci.yml`。
- 端到端/界面验证使用**合成测试数据**或**已获授权的本机样本**，不在仓库内提交样本。2.2.2 的验收记录（脱敏）见 **[docs/ACCEPTANCE.md](docs/ACCEPTANCE.md)**。
- 关键约束：不要在自动化测试、Issue 或 PR 中使用真实账号数据；不要提交 `runtime/`、`workbench/`、`decrypted/`、`reports/` 等目录。

## 已知限制（摘要）

- 微信升级可能改变密钥/策略偏移；当前基线 4.2.1.11。
- 本机未缓存的原图、原视频、语音无法凭空恢复；只有缩略图的视频只能查看元数据/缩略图，不能播放或另存视频。
- 语音转文字是 SAPI 本地派生文本，准确率有限、无标点，不是微信原文，也没有上传音频。
- 合并转发图片仅能从本机 hardlink/缓存中回收；缺失的显示 MD5/尺寸；合并转发内视频/语音受限于本机缓存。
- 收藏夹部分条目本地无原图本体；在线 URL 是否有效取决于网络与微信服务器。
- QQ 模块为实验性，尚未跑通；不影响微信主流程。

完整说明见 **[docs/LIMITATIONS.md](docs/LIMITATIONS.md)**。

## 许可与引用

本项目采用 **源码可见 / 授权取证使用许可**（非 OSI 开源许可）：允许本人及获授权的相关人员查看、构建、使用和修改；禁止未授权访问、侵权、恶意使用与未经许可的商业再分发。详见 **[LICENSE](LICENSE)**。

如用于论文、报告或案件材料，请注明项目名称与仓库地址；第三方组件（PySide6、pycryptodome、Frida、ECharts、python-docx、zstandard 等）按其各自许可提供，详见 **[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)**。

## 贡献

欢迎 Issue / PR：先读 **[CONTRIBUTING.md](CONTRIBUTING.md)**。**禁止**提交真实证据、账号数据、密钥、导出包、含个人信息的截图或日志；提交前请检查 `git status` 与 diff。

---

**免责声明**：本软件按“现状”提供，不附带任何明示或默示担保；取证结果请自行核验，使用前请确认符合当地法律法规与证据规范。作者不对未授权使用或数据保管不当承担责任。
