# 验收记录（脱敏）

版本：**2.2.2**（2026-12-17）
安装包：`WeChat-Forensics-2.2.2-Setup.exe`
大小 / SHA-256：76,253,764 字节 / `303D0A78012D4D5434A801217E8D1095AF6910AA080CA96FE25001FF67D1BDB3`

> 验收使用一台已获授权的 Windows 11 x64 测试机与本地微信 4.2.1.11 数据；本文件只保留脱敏后的指标与结论，不含账号、联系人、聊天内容或截图。真实测试截图与原始日志不在本仓库（避免隐私泄露）。

## 1. 安装与升级

- 2.2.2 覆盖安装默认目录：exit 0；`version.json=2.2.2`；`workbench` 状态保留（60,017 文件）；`video_playback.py`、`app/workbench/restore_template/*` 均已更新。
- 用 2.2.2 重新打开两个已有数据包：还原 runtime 均自动重建；`video_playback.attached_messages=73`；`voice_transcripts.done=134`。
- 用 2.2.2 重导出自包含 ZIP：5,220,149,772 B / 13,747 条目 / `testzip=None`；包含 61 个 H.264 副本、73 个视频、140 个语音；`app.js` 含 2.2.2 逻辑；`打开微信还原.cmd` 带 `--allow-file-access-from-files`。

## 2. 视频

- 样本：444 条视频消息；73 条有原始 MP4（61 HEVC / 12 H.264），371 条只有缩略图；18 条合并转发内视频全部无本地 MP4。
- 修复后：73/73 可用（61 转码 + 12 原生）；`video_playback.json` 状态 ok；61 个 `media/videos_h264/*.mp4`（约 112.8 MB）。
- 可见 Edge（非 headless、第二屏）：播放 H.264 副本，`videoWidth=720`、`videoHeight=1280`、`currentTime=10.15s`、`paused=false`、`error=null`；headless 下也验证 10+ 秒。
- 371 条 partial：页面标“仅缩略图 · 视频未缓存”；详情包含时长/宽高/大小/MD5/rawMd5/newMd5/发送者/时间/`server_id`/resource JSON 与明确缺失原因；没有“假播放”。

## 3. 另存为

- 可见 Edge 点击“另存为 WAV”→ 系统另存为对话框 → 保存到临时路径：171,884 字节；SHA-256 与快照源 WAV 完全相同。
- 取消对话框无错误、无文件。
- 验证路径：工作台启动 Edge（带 `--allow-file-access-from-files`）→ File System Access `showSaveFilePicker` → fetch 本地副本 → 写入；失败回退打开原文件。

## 4. 语音

- 140 条语音：134 条有 SAPI 文本（16k 重采样+长超时复核；此前 129），6 条无结果。
- 样本会话中 56 条语音全部有“转文字”按钮；点击后展开文本卡、置信度、实验提示，出现“复制文字/另存为 WAV”。未识别条目显示“未识别（可播放原声）”。
- 语音文本为派生文本，低置信度、无标点；界面明确“系统识别（实验）· 可能有误，不是微信原文”。

## 5. 人物名片 / 推荐朋友

- 9 条名片消息：卡片位置正常（修复旧 CSS 72px 偏移）；副标题不再出现 `v3_…@stranger` 长哈希。
- 点击卡片：完整详情（昵称/alias/username/地区/性别/签名/scene/fullpy/shortpy/certFlag/certInfo/brandIconUrl/头像 URL/上下文/通讯录匹配/原始 content/payload）。
- 64 条好友申请：列表显示“待确认好友 + 验证消息”；详情含验证消息、username、方向、scene、时间、remark、type、通讯录匹配、原始 JSON。
- 通讯录精确匹配/同昵称候选标识与跳转均验证；同昵称明确提示“可能同名”。

## 6. 转账 / 红包 / 群收款

- 381 条转账（191 笔）、44 条红包、6 条群收款。
- 转账详情实际 35 行字段：摘要、双方、counterparty/XML 原值、5 个时间点、transferId/txnId/messageServerId/secondMessageServerId/paySubType 系列/flag、feedesc/memo/attach、关联回执。
- 关联回执点击：弹窗关闭，定位到对应消息并 `hit-flash` 高亮。
- 红包详情含 sendId/hbType/hbStatus/receiveStatus/祝福语/templateId/nativeUrl/URL 等；金额 null 明确“未保留”。
- 群收款详情含 billNo/totalAmount/amount/人数/receiverWxids/失效时间等。

## 7. 自动化 / 回归

- 使用 Edge CDP QA（headless + 可见窗口）覆盖：会话/折叠/未读、联系人标签权限、转账/收款、合并转发、收藏、朋友圈、在线链接、视频播放/详情、语音转文字/复制/另存、名片/好友申请详情、红包/群收款详情、关联回执跳转。
- 结果：`console_errors=[]`；元素数量/文本断言通过。
- 说明：真实取证链依赖 Windows、本机微信、授权数据与 Frida，不能在公共 CI 运行；公共 CI 仅做 Python 语法编译检查。

## 8. 未完成 / 边界

- 371 条仅缩略图视频（含 18 条合并转发内视频）无法恢复 MP4；6/140 条语音无 SAPI 文本；SAPI 准确率有限；H.264 副本依赖 ffmpeg。
- 旧报告复用当前解密/媒体快照的既有行为；严格历史时点需要当时快照。
- 详细边界见 `docs/LIMITATIONS.md`。
