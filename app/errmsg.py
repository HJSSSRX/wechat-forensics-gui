# -*- coding: utf-8 -*-
"""把技术报错翻译成「现象 + 原因 + 怎么办」。

用于一键全流程日志、以及任何需要向民警解释失败原因的地方。
"""
from __future__ import annotations

import re

RULES = [
    (r"未发现账号目录|未检测到.*账号|没有找到微信的数据库目录",
     "找不到微信的数据库",
     "微信还没登录过，或者微信把数据存到了别的盘（可以在微信「设置 → 通用 → 文件管理 → 存储位置」看到真实路径）。",
     "先在微信里正常登录，等 30 秒；再点右上角「环境自检」看「微信数据目录」这一项。仍失败可点环境自检里的「复制诊断信息」用于排查。"),
    (r"可校验库\s*0\s*个",
     "没有可用来验证密钥的数据库",
     "微信刚登录时数据库还没写完，或者数据库在别的目录。",
     "在微信里随便点开几个聊天（触发写库），等 30 秒后重新跑；不行就再跑一次环境自检。"),
    (r"未验证候选|rank1\s*\+0x",
     "当前微信版本的取密钥位置没有验证过",
     "微信升级后内部函数地址会变，工具只能先猜一个位置再试；猜错就抓不到密钥。",
     "先把日志发出来（里面有偏移值）。若反复失败，可以改用旧版本微信，或在已提取过密钥的机器上复用密钥文件。"),
    (r"签名校验失败|signature|验签不通过",
     "更新包的签名不对",
     "更新源被改动过，或本机公钥和发布方不匹配。",
     "不要用程序内更新，直接运行新版安装程序覆盖安装；案件、报告和密钥数据会保留。"),
    (r"attach 失败|Failed to attach|frida.*(error|失败)|无法注入",
     "无法读取微信进程（注入被拦）",
     "杀毒软件拦截了注入，或当前权限不够。",
     "把工具目录加入杀毒白名单；右键程序「以管理员身份运行」后再试。"),
    (r"拒绝访问|Access is denied|PermissionError|UnauthorizedAccess",
     "文件被占用或没有权限",
     "程序或杀毒正在使用这些文件，或者目录权限不足。",
     "关掉正在运行的取证程序和命令行窗口后重试；必要时以管理员身份运行。"),
    (r"ModuleNotFoundError|No module named|ImportError",
     "运行环境缺少组件",
     "依赖没有装全（首次运行中断、或被杀毒删掉了部分文件）。",
     "请重新运行安装程序修复（保留案件、报告和密钥数据），完成后重启软件。"),
    (r"磁盘空间不足|No space left|Errno 28",
     "磁盘写满了",
     "解密数据库和导出图片需要空间。",
     "清理磁盘（建议留 5 GB 以上），或把工具换到空间更大的盘再跑。"),
    (r"timeout|超时|timed out",
     "等待超时",
     "微信长时间没有触发数据库读取（比如没点开聊天），或机器很卡。",
     "在微信里手动点开几个聊天再重试；机器繁忙时先关掉其他大程序。"),
    (r"pip.*(failed|error)|Could not install",
     "依赖安装失败",
     "安装组件缺失或被杀毒软件拦截。",
     "请把安装目录加入杀毒白名单后，重新运行安装程序修复。"),
    (r"python\.exe.*(not found|不存在)|runtime.*missing",
     "内置运行环境不完整",
     "安装包没有解压完整，或运行时被杀毒删除。",
     "请重新运行安装程序修复（不要只复制部分文件）；已有数据会保留。"),
]


def friendly(text: str) -> dict | None:
    """返回 {title, cause, action}；没有匹配返回 None。"""
    if not text:
        return None
    for pat, title, cause, action in RULES:
        if re.search(pat, text, re.IGNORECASE):
            return {"title": title, "cause": cause, "action": action}
    return None


def as_html(info: dict) -> str:
    return ("<div style='background:#fff4f2;border:1px solid #f3c0b8;border-radius:8px;"
            "padding:10px 12px;margin:6px 0'>"
            "<div style='font-weight:600;color:#b3261e'>%s</div>"
            "<div style='margin-top:4px'><b>原因：</b>%s</div>"
            "<div style='margin-top:2px'><b>怎么办：</b>%s</div></div>"
            % (info["title"], info["cause"], info["action"]))
