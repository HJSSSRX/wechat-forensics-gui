# v2.2.2 — 视频可播/可另存、语音转文字、名片/转账详情

发布日期：2026-12-17  
仓库：<https://github.com/HJSSSRX/wechat-forensics-gui>

## 下载

- **WeChat-Forensics-2.2.2-Setup.exe**
  - 76,253,764 字节（约 72.72 MB）
  - SHA-256：`303D0A78012D4D5434A801217E8D1095AF6910AA080CA96FE25001FF67D1BDB3`
- `SHA256SUMS.txt`

Windows 10/11 x64；默认按当前用户安装，无需管理员权限、无需另装 Python、无需联网。

## 本版要点

### 视频

- 本机有原始 MP4 的视频中，多数为 HEVC/H.265（Edge 可读元数据却无法解码）；新增视频播放派生：保留原 MP4，另生成 H.264/AAC 副本。本机授权样本：73 条有源视频全部可播（61 条 HEVC→H.264 + 12 条原生 H.264）。
- 只有缩略图、没有 MP4 的视频明确标为“仅缩略图 · 视频未缓存”，详情给出时长/尺寸/大小/MD5/发送者/时间/`server_id`/缺失原因；不再显示误导性的可播放按钮。可另存缩略图。
- 可播视频可“另存为视频（H.264）”“另存为原始文件（原始编码）”“另存为缩略图”。
- 合并转发内视频同样如实标注；本机无缓存的视频无法播放/另存为视频。

### 另存为

- 图片/视频/语音/缩略图的保存统一走系统“另存为”对话框（File System Access API）；工作台启动 Edge 时启用 `--allow-file-access-from-files`，导出包 `打开微信还原.cmd` 同样带该参数。
- 已实测语音另存 WAV 与快照源文件 SHA-256 完全一致；取消对话框不报错。

### 语音转文字

- SAPI 本地听写增加 16k 重采样、更长超时与补跑；授权样本 140 条中 134 条有文字（此前 129）。
- 每条语音有“转文字 / 另存为 WAV”；展开后有“复制文字 / 另存为 WAV”；未识别条目显示“未识别（可播放原声）”。
- **SAPI 为实验性本地派生文本，准确率低、无标点，不是微信原文**；不会上传音频。

### 人物名片 / 推荐朋友

- 修复消息名片位置异常（旧 CSS 72px 偏移）与陌生人 `v3_…@stranger` 长哈希直接当副标题的问题。
- 点击名片查看完整资料：昵称、alias、username、地区、性别、签名、scene、全拼/简拼、certFlag/certInfo、大小头像 URL、消息上下文、通讯录匹配（精确或同昵称候选并注明“可能同名”）、原始 content/payload。
- 64 类好友申请支持完整详情（验证消息、username、方向、scene、时间、remark、type、通讯录匹配、原始 JSON）。

### 转账 / 收款 / 红包 / 群收款详情

- 转账卡整卡可点：金额、事件、资金方向、状态、付款方/收款方（昵称、wxid、备注、标签）、counterparty、XML 原值、时间线、单号与表字段、feedesc/memo/attach、**同笔关联回执可点击定位**、原始 content/payload。
- 红包与群收款也提供完整字段；金额为 null 的红包标“未保留”，不猜测。

## 验证与边界

- 可见 Edge（非 headless）实测：H.264 视频 `currentTime` 前进、`720×1280`、`paused=false`、`error=null`；语音展开/复制/另存；真实系统保存对话框；`console_errors=[]`。
- 371 条视频仅缩略图（含 18 条合并转发内视频）无法恢复 MP4；6/140 条语音无 SAPI 文本；SAPI 准确率有限；H.264 派生依赖本机 ffmpeg。
- 详见 [ACCEPTANCE.md](https://github.com/HJSSSRX/wechat-forensics-gui/blob/main/docs/ACCEPTANCE.md)、[LIMITATIONS.md](https://github.com/HJSSSRX/wechat-forensics-gui/blob/main/docs/LIMITATIONS.md) 与 [CHANGELOG.md](https://github.com/HJSSSRX/wechat-forensics-gui/blob/main/CHANGELOG.md)。

## 许可与合规

仅限本人所有或已获明确授权的设备、账号的合法本地取证、数据恢复与安全研究。详见 [LICENSE](https://github.com/HJSSSRX/wechat-forensics-gui/blob/main/LICENSE)、[PRIVACY.md](https://github.com/HJSSSRX/wechat-forensics-gui/blob/main/PRIVACY.md)、[SECURITY.md](https://github.com/HJSSSRX/wechat-forensics-gui/blob/main/SECURITY.md)。
