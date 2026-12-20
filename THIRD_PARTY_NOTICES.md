# 第三方组件与许可提示

本项目自身代码按 [LICENSE](LICENSE) 许可；下列第三方组件仍适用其各自许可证。
本文件是便于审阅的清单，不构成法律意见；发布/再分发前请以各项目官方许可文本为准。

| 组件 | 版本（内置 runtime 实测） | 用途 | 许可（元数据/官方说明） |
| --- | --- | --- | --- |
| Python | 3.12 | 内置运行时 | PSF License |
| PySide6-Essentials / shiboken6 | 6.12.1 | Qt 图形界面 | LGPL-3.0 / GPL-3.0 / Qt 商业许可（以 Qt 官方为准） |
| pycryptodome | 3.23.0 | AES 等密码学原语 | BSD-2-Clause / Public Domain |
| lxml | 6.2.1 | XML 解析 | BSD-3-Clause |
| python-docx | 1.2.0 | Word 报告导出 | MIT |
| zstandard | 0.25.0 | zstd 压缩/解压 | BSD-3-Clause |
| frida / frida-python | 17.18.0 | 进程内密钥采集辅助 | wxWindows Library Licence 3.1（Frida 官方许可） |
| requests / urllib3 / certifi / charset-normalizer / idna | 2.34.2 等 | 可选网络下载 | Apache-2.0 / MIT / MPL-2.0 等 |
| cffi / pycparser | 2.1.1 / 3.12 | Frida/本地扩展依赖 | MIT / BSD-3-Clause |
| silk-python (pysilk) | 0.2.9 | SILK 语音转 WAV | BSD（以 PyPI 项目为准） |
| ECharts | 本地 `analyze/assets/echarts.min.js`（保留 Apache 头） | 分析图表 | Apache-2.0 |
| FFmpeg | 可选，系统安装 | HEVC→H.264 转码 / 音频转码 | FFmpeg 项目许可（LGPL/GPL，视构建而定） |
| Inno Setup 6 | 仅构建安装包时使用（不随仓库分发安装器本体） | 生成 Windows 安装向导 | Inno Setup License（以官方 `license.txt` 为准） |
| Inno Setup ChineseSimplified.isl | `packaging/assets/ChineseSimplified.isl`（保留文件头署名） | 安装向导简体中文翻译 | 由 Zhenghan Yang 维护（文件头注明来源与联系方式） |

说明：

- 安装包内 `runtime/` 自带上述 Python 包及其许可文件；本 Git 仓库**不提交** `runtime/`，只通过 `requirements.txt` 声明版本，并提供含运行时的安装包 Release。
- `wechat/wx_key.dll` 是本项目使用的微信密钥读取辅助二进制资源（Windows x64），随源码仓库保留；其使用仅限本人或已获明确授权的设备/账号。
- `wechat/strategies/*.json` 中列出的微信 DLL 路径/哈希属于兼容性策略元数据，不包含 DLL 本体。
- `packaging/assets/` 中的向导图/图标来自本项目；`ChineseSimplified.isl` 为第三方翻译文件，保留其作者/来源注释。
- 若你是权利人并认为本项目的使用/署名有不妥，请通过仓库 Issue 或 Security 渠道联系，我们会及时处理。
