# 架构与数据流

本文面向代码审阅者，说明各模块职责、数据流以及只读/离线边界。目录路径均相对仓库根。

## 1. 总览

```mermaid
flowchart TD
    A[本机微信 4.x: db_storage / msg 缓存 / business 缓存] --> B[wechat/: 数据目录发现、进程/密钥、SQLCipher 4 解密]
    B --> C[oneclick.py: 只读快照 + SHA-256 manifest]
    C --> D[(decrypted 明文库 + 媒体缓存)]
    D --> E[analyze/: 归一化 → analysis.db → 统计/关系/时间线/实体/资金 → 报告]
    D --> F[app/workbench/restore_raw.py: raw → 还原 snapshot]
    D --> G[media_snapshot.py: 媒体快照 + 来源/哈希清单]
    G --> H[video_playback.py: 派生 H.264 播放副本]
    G --> I[voice_text.py: Windows SAPI 本地听写（实验性）]
    G --> J[moments_media / favorites_media / merge_media]
    F --> K[restore_build.py: 自包含只读 HTML 站点]
    H --> K
    I --> K
    J --> K
    K --> L[微信还原 runtime / 导出 ZIP]
    E --> M[PySide6 旧版完整界面 / 四区工作台]
    L --> M
```

设计目标：

1. **证据优先**：先只读快照并留哈希，再处理快照；不原地修改微信数据库。
2. **离线默认**：默认不自动联网、不自动更新、不上传。
3. **可复现**：分析/还原尽量来自原始解密库，文档与 manifest 保留来源与计数；缺失数据明确标注。
4. **失败隔离**：媒体/社交数据、语音、视频派生等为可选阶段，失败不阻断主数据与页面。

## 2. 取数 / 解密层（`wechat/`、`oneclick.py`、`accounts.py`）

| 模块 | 职责 |
| --- | --- |
| `wechat/path_finder.py`、`wechat/env_diag.py` | 从微信配置 ini / 注册表 / 安装路径发现数据目录与账号；识别父目录、`xwechat_files`、`db_storage` 几种布局 |
| `wechat/extract_key_wechat.py`、`wechat/frida_capture*.py`、`wechat/memory_scan_key.py` | 在已授权本机读取微信数据库密钥（Frida 注入 / 兼容策略）；策略表在 `wechat/strategies/` |
| `wechat/decrypt_wechat_db.py` | SQLCipher 4 解密到 `decrypted/`；`wechat/decrypt` 之外的图片/媒体解密在 `image_decrypt.py`、`media_export.py`、`cdn_download.py` |
| `oneclick.py` | 全流程编排：环境检查 → 密钥 → **只读快照 + SHA-256** → 解密 → `analyze` → 可选媒体/朋友圈导出；写审计日志 |
| `evidence.py`、`audit.py`、`accounts.py` | 证据清单、审计、账号配置 |

**只读边界**：`oneclick.py` 在解密前先复制数据库快照并计算哈希；后续操作针对快照/明文库，不改原库。个别取证步骤会重启微信（密钥提取需要），软件会提前提示；不宜在未保存工作时执行。

## 3. 分析层（`analyze/`）

- `wechat_adapter.py` / `qq_adapter.py`：把解密库归一化到统一 `analysis.db`（消息、联系人、会话、群等）。
- `stats.py`、`timeline.py`、`network.py`、`pay.py`、`transfers.py`、`entities.py`、`keywords.py`：统计、时间线、关系、资金、实体与线索。
- `report_md.py`、`report_docx`（`app/report_doc.py`）、`report_pdf`（`app/report_pdf.py`）、`report_html.py`：报告生成。
- `main.py`：分析流程入口。

`analysis.db` 是报告与旧版完整界面的主要数据源；2.1+ 的「微信还原」则直接读取 `decrypted/` 原始库（见下）。

## 4. 四区工作台（`app/workbench/`）

| 模块 | 职责 |
| --- | --- |
| `window.py` | 四区工作台主窗口（数据提取/数据管理/案件/设置）；案件、导出、打开微信还原、补建媒体快照等协调 |
| `pages.py` | 各页面：数据提取、数据管理、案件、设置 |
| `store.py` | 数据包/案件/导出元数据与状态（`workbench/`）；导入已有报告、同账号媒体快照复用 `find_compatible_media_snapshot` |
| `paths.py` | 程序路径、版本、默认目录 |
| `restore.py` | 打开/导出还原：调用 `restore_build.build_site`；启动 Edge（`--app`、`--allow-file-access-from-files`、`?v=` 缓存破坏） |
| `restore_raw.py` | 原始解密库 → 还原 snapshot：会话/联系人/标签/权限/未读/折叠候选、转账/收款、合并转发、收藏、名片、朋友圈等 |
| `restore_build.py` | snapshot → 静态站：复制模板/媒体、视频播放映射、收藏/合并媒体、语音文本、朋友圈、头像；导出 ZIP（`export_zip`） |
| `media_snapshot.py` | 媒体快照主流程：图片/语音/视频/文件/表情/头像；JSON 索引与校验；提取/快照一致性检查 |
| `video_playback.py` | 为可用视频生成 H.264/AAC 播放副本（原始 MP4 保留） |
| `voice_text.py` | Windows SAPI 本地听写（16k 重采样 + 超时/重试），写 `voice_transcripts.json` |
| `moments_media.py`、`favorites_media.py`、`merge_media.py` | 朋友圈缓存、收藏缓存/HTML、合并转发本地图片回收 |
| `restore_template/` | 只读还原页模板：`index.html`、`app.js`、`style.css` |

### 4.1 还原数据流

1. `restore_build.build_site(store, package, out_dir)`：
   - `restore_raw.build_raw_snapshot(decrypted_dir, report_dir, ...)`：读取原始库生成 `restore.js` 数据（消息、会话、联系人、付款、收藏、朋友圈、好友申请、合并转发等）。
   - 若 `media_snapshots/<pkgid>` 或 `package.media_snapshot` 可用：读取 `media/index.json`，`_apply_media` 把逐消息媒体挂到 snapshot；复制被引用文件到 runtime（同卷硬链接为空、跨卷复制）。
   - `video_playback.json`（若存在）→ `_apply_video_playback` 给视频消息加 `media_play_path`（H.264 副本）。
   - `_attach_merge_media`、`_attach_voice_text`、`_copy_moments_assets`、`_copy_favorites_assets` 等补齐媒体与派生文本。
   - `build_token` + 模板 `style.css/app.js/data/restore.js` 查询串，避免 Edge 缓存旧页面。
2. `restore.open_restore_for_package`：打开 `index.html?v=<mtime>`；Edge profile 复用、参数 `--allow-file-access-from-files` 使本地另存可用。
3. `export_zip`：重建站点 → 写 `使用说明.txt`、`打开微信还原.cmd`、`校验清单.json` → Zip64 打包。

### 4.2 媒体快照

- `media_snapshot.py` 读取 `decrypted/` 的 `message/media_0.db`、`message_resource.db` 及本机微信 `msg/` 实时缓存（只读），按消息 key `sid|local_id` 建立 `by_message` 映射。
- 图片：可从 wxgf 首帧转 JPEG / 原图/中图；语音：SILK_V3 / Ogg Opus → WAV；视频：`msg/video` 的 MP4 与缩略图；文件：`msg/file` 与附件命名匹配；表情：缓存；头像：DB/缓存。
- 每次运行写 `media/index.json`、`media_manifest_summary.json`、**sha256 清单**与一致性/验证记录；`README` 说明派生文件/原始文件来源。
- 追加派生阶段：`moments_media`（Sns 缓存）、`favorites_media`（收藏缓存/HTML）、`video_playback`（H.264 副本）、`voice_text`（SAPI 文本）；失败被记录为 `ok:false` 或逐项状态，不拖垮基础快照。

## 5. 只读还原页（`restore_template/`）

- 单个 HTML + `app.js` + `style.css` + `data/restore.js` + `media/`、`favorites/`、`moments/`；可单独放到任意本地目录双击打开。
- **没有后端**；全部渲染在浏览器。消息/联系人/转账/收藏等数据先序列化进 `restore.js`。
- 安全约束：`safeHttpUrl` 只允许 http/https；链接使用 `noopener noreferrer`；不执行远端脚本；不发送聊天/支付/添加好友动作；写操作入口保留原位仅轻提示。
- 2.2.2 的详情弹窗（名片/转账/视频/好友申请）与「另存为」、灯箱、折叠/未读、通讯录、收藏、朋友圈均在此模板内。

## 6. 发布与构建

- 源码运行：`requirements.txt` + 系统 Python 3.12；或直接使用 Release 安装包（内置 runtime）。
- 安装包：Release 资产 `WeChat-Forensics-2.2.2-Setup.exe`，Inno Setup 6 中文向导、按当前用户安装、带 WinExe 启动器与内置 runtime。
  - 构建源在 `packaging/`：`installer/wechat_forensics.iss`（Inno Setup 脚本）、`launcher/Launcher.cs` + `AssemblyInfo.cs.template` + `launcher.manifest` + `build_launcher.ps1`（WinExe 启动器）、`assets/`（许可、图标、向导图、中文语言文件）与 `build_installer.ps1`（启动器→载荷→ISCC→SHA-256）。
  - `Launcher.cs` 定位安装目录内 `runtime\pythonw.exe` 与 `workbench_app.py`；持有一个与 `.iss` 的 `AppMutex` 同名的命名 Mutex；启动失败/异常退出写 `audit\launcher.log` 并弹中文 MessageBox。
  - 安装包/启动器源码的详细构建步骤见 [packaging/README.md](../packaging/README.md)。
- 仓库内**不提交** `runtime/` 与安装包；安装包通过 GitHub Releases 分发。
- CI 仅做语法编译检查；真实取证链路需 Windows + 本机微信 + 授权数据，无法在公共 CI 运行。

## 7. 扩展点

- 新微信版本：更新 `wechat/strategies/wechat_strategies.json`（DLL 版本/哈希/策略）；先在隔离环境验证。
- 新消息类型/卡片：`restore_raw.py` 的 `_decode_*` → `app.js` 的 `bubbleContent`/详情渲染。
- 新分析维度：`analyze/` + 报告模板；注意不引入网络依赖与未脱敏数据。
- 新媒体派生：在 `media_snapshot.build_media_snapshot` 的派生阶段调用，产物放 `media_snapshots/<pkg>/` 并在 `restore_build` 引用；保留原始文件与 provenance。
