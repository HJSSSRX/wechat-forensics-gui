# 贡献指南

感谢你愿意帮助改进微信取证分析系统。请先阅读 [LICENSE](LICENSE)、[PRIVACY.md](PRIVACY.md) 与 [SECURITY.md](SECURITY.md)。

## 最重要的两条

1. **不要提交真实数据**：聊天记录、密钥、wxid/手机号/身份证、头像、截图、导出报告、媒体文件、`workbench/`、`decrypted/`、`reports/`、`cases/`、`audit/` 一律禁止进入 Issue、PR、测试固件或提交历史。请使用合成数据/最小脱敏片段。
2. **不要用于未授权用途**：只在本人所有或已获明确授权的设备/账号上测试提取、解密与密钥相关功能；不要提交绕过授权、绕过登录或规避安全控制的改动。

## 开发环境

- Windows 10/11 x64，Python 3.12 x64；依赖见 [requirements.txt](requirements.txt)。
- 图形界面：`python forensics_app.py`（旧版完整界面）或 `python workbench_app.py`（四区工作台）。
- 可选：`ffmpeg`/`ffprobe`（HEVC→H.264 与音频转码）；`frida`（密钥采集）。

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m compileall -q app analyze wechat qq web tools forensics_app.py oneclick.py accounts.py audit.py evidence.py export_fav_biz.py export_moments.py search_messages.py update.py workbench_app.py
```

## 提交规范

- 每个 PR 聚焦一个主题；说明“为什么 / 改了什么 / 如何验证”。
- 涉及 UI 的改动，请用**合成样例**截图；不要展示真实聊天内容。截图放到 PR 描述即可，不提交到仓库。
- 涉及媒体/导出/还原的改动，请注明对现有数据包、旧报告回退、只读边界、离线行为的影响。
- 修改第三方代码/资源前，先确认许可并更新 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
- 不要提交 `runtime/`、`.exe`、`workbench/`、`*.db`、`*.wav` 等（`.gitignore` 已覆盖）；如确需测试资产，先开 Issue 讨论。
- 文档中的示例请使用占位符（如 `wxid_xxx`、`联系人A`、`C:\Users\<you>\...`）。

## 报告 Bug / 提功能

- 用 Issue 模板说明版本、复现步骤、期望结果、实际结果；日志请先脱敏、去掉路径中的用户名与 wxid。
- 询问“支持某版本微信/某类消息”时，请只提供版本号、类型代码与脱敏字段，不要附真实数据库。

## 安全漏洞

请转到 [SECURITY.md](SECURITY.md)，使用 GitHub Security Advisory，不要公开细节。
