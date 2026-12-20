# 更新日志

本文件记录公开版本的主要变化；更细的验收记录见 `docs/ACCEPTANCE.md` 与 GitHub Releases。

## v2.2.2 (2026-12-17) — 视频可播/可另存、语音转文字、名片/转账详情

- **视频播放**：发现本机有原始 MP4 的视频中，多数为 HEVC/H.265，Edge 可读元数据却无法解码。新增 `app/workbench/video_playback.py`，保留原始 MP4，另派生 H.264/AAC 播放副本（libx264 veryfast crf26 + faststart），并以 `video_playback.json` / `manifest.video_playback` 留痕；当前样本 73 条可用视频全部可播（61 转码 + 12 原生 H.264）。新提取自动执行（需本机 ffmpeg）。
- **缺失视频明确标注**：只有缩略图、没有 MP4 的视频显示“仅缩略图 · 视频未缓存”，详情提供时长/尺寸/大小/MD5/发送者/时间/原因说明；不再以可点击播放按钮误导。合并转发内无本地缓存的视频同样标注并给元数据。
- **视频详情 / 另存**：可播视频提供“另存为视频（H.264）”“另存为原始文件”“另存为缩略图”“视频信息/全部字段”；371 类缺失条目可另存缩略图。
- **另存为**：图片/视频/语音/缩略图统一走系统“另存为”对话框（File System Access API）；工作台启动 Edge 加 `--allow-file-access-from-files`；导出包 `打开微信还原.cmd` 同步使用该参数；取消不报错；无 picker 时回退 Blob 下载/打开原文件。
- **语音转文字**：SAPI 听写增加 16k 重采样、更长超时与 `--retry-missing`。授权样本 140 条中 134 条有文字（此前 129）；每条语音有“转文字/另存为 WAV”，展开后有“复制文字/另存为 WAV”；未识别条目显示“未识别（可播放原声）”。SAPI 为实验性派生文本，不是微信原文。
- **人物名片 / 推荐朋友**：修复消息名片被旧 CSS 顶下 72px、副标题直接显示陌生人 `v3_…@stranger` 长哈希的问题。卡片显示头像/昵称/可得的微信号、地区与签名；点击打开完整详情：alias、username、地区、性别、签名、scene、fullpy/shortpy、certFlag/certInfo/brandIconUrl、大小头像 URL、发送者/会话/时间、通讯录匹配（精确或同昵称候选并标“可能同名”）、原始 content/payload。
- **新的朋友**：64 类好友申请从单行/toast 改为完整详情（验证消息、username、方向、scene、时间、remark、type、通讯录匹配、原始 JSON）；列表不再直接露 wxid。
- **转账 / 收款 / 红包 / 群收款详情**：点击 money-card 查看完整详情——金额、事件、方向、状态、付款方/收款方（昵称/wxid/备注/标签）、counterparty、XML 原值、时间线、transferId/txnId/messageServerId/secondMessageServerId/paySubType 系列、delayConfirmFlag、bubbleClickedFlag、effectiveDate、feedesc/memo/attach；同一 transferId/txnId 的发起↔回执关联消息可点击定位；红包（sendId、hbType/hbStatus/receiveStatus、templateId、nativeUrl、原始 URL 等）；群收款（billNo、totalAmount、人数、收款人、失效时间等）；原始 content/payload 可展开。金额为 null 的红包标“未保留”，不猜测。
- 实际验证（AI 辅助 QA，脱敏记录）：可见 Edge 中 720×1280 视频 `currentTime` 前进、`paused=false`、`error=null`；语音展开/复制/另存；真实系统“另存为”保存 WAV 与快照原文件 SHA-256 一致；console errors 为空。

## v2.2.1 (2026-12-17) — 修复“从已有报告导入”后没有媒体

- **根因**：导入已有报告生成的包没有 `media_snapshot`；还原只按包 id 找 `media_snapshots/<id>`，旧报告包找不到对应快照，运行时 `media.available=false`，图片/语音/视频/文件全按缺失占位。
- **修复 1**：`store.find_compatible_media_snapshot()` 按 `media/index.json.source.decrypted_dir == package.source_decrypted` 匹配同账号最新完整快照；导入时自动写入 `media_snapshot`。
- **修复 2**：若没有可复用快照，第一次点“打开微信还原”会启动“正在补建完整媒体快照”，跑完再自动打开还原；导入提示说明此流程。
- **修复 3**：`build_site` 给 `style.css/app.js/data/restore.js` 加 build token，打开 URL 加 `?v=<mtime>`，避免 Edge 持久 profile 复用旧缓存。

## v2.2.0 (2026-12-16) — 按 GUI 反馈补齐

- **修复媒体快照链**：提取成功后页面切到数据管理，旧 `_start_media_snapshot` 用 `self.isVisible()` 提前返回 → 新包 media_snapshots 为空。改为窗口级判断；媒体快照包括聊天图片/语音/视频/文件/表情/头像、朋友圈缓存、收藏缓存、合并转发图片与语音转文字。
- **折叠聊天**：恢复 `@placeholder_foldgroup`、`brandsessionholder`、`brandservicesessionholder` 聚合入口；按 `SessionTable.status != 0 + 免打扰` 候选折叠 7 群；底部“折叠置顶聊天”可用；未读数字徽标与“只看未读”、完整未读汇总。
- **提取时间**：`meta.extracted_at` 自动解析并固定显示在还原页。
- **通讯录**：标签/标签归属（`contact_label` + `extra_buffer` field 30）；朋友权限 flag 映射（仅聊天、不让他看、不看他、星标、置顶）；详情显示“朋友权限（提取时）”，注明未做开关对照。
- **转账/收款**：按 `transferTable.pay_payer/pay_receiver` 定方向；按 `paysubtype` 区分转账发起/收款回执/退款；卡片明确“转账给 XX / XX 转账给我 / 我已收款 / 对方已收款 / 群内 A→B / 待收款”。
- **合并转发**：递归展示嵌套；从 hardlink `Rec/.../Img/<数字名>` 回收本地图片（当前样本 48 md5/56 引用）；缺失显示 MD5/尺寸；文件/视频/链接/视频号卡片化。
- **收藏夹**：73 条全部可点详情；链接真实 `<a>`；9/11 图片本地缓存（明确原图/缩略图）；恢复 HTML 笔记；聊天记录展开；文件本地副本；视频号联网。
- **联网内容**：链接/小程序/音乐/视频号/位置/合并项/收藏链接/笔记/文本 URL 输出真实 http(s) 锚点；朋友圈在线图片/视频 URL 保留；不按域名拦截，不弹“离线无法联网”；离线由浏览器自然提示。
- **朋友圈**：动态、缓存图库、在线 URL 并存；覆盖层不阻挡原始链接。

## v2.1.0 (2026-12-16) — 四区工作台 + 微信还原

- 默认入口改为 **数据提取 / 数据管理 / 案件 / 设置** 四区工作台；旧版完整界面保留并可从设置打开。
- 首期工具「微信还原」：读取原始解密库生成只读本地 HTML；支持搜索、会话/联系人/收藏/朋友圈、灯箱、媒体等。
- 微信还原包导出为自包含 ZIP；导出范围可选全部或截止日期。

## v2.0.0 (2026-12-14) — 一键取证 / 报告 / 扩展工具箱

- 面向 Windows 的本地取证桌面软件：环境自检 → 密钥 → 只读快照 + SHA-256 → SQLCipher 4 解密 → 归一化 → 分析报告（Markdown/Word/PDF/CSV）。
- 旧版完整界面：数据总览、聊天记录、联系人、时间线、敏感线索、资金流水、报告与导出、扩展工具箱（收藏/朋友圈/多媒体/网页查看）。
- 适配微信 4.x 自定义数据父目录的发现；进程枚举改用 Windows 原生 API。

## v1.0.x — 早期开发

- 单账号/多账号取证、基础分析、报告与工具脚本；后期进入 2.x 重构。早期记录不再逐条公开。
