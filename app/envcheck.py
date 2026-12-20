# -*- coding: utf-8 -*-
"""环境自检：逐项判断「能不能用」，并把问题翻译成民警能看懂的话。

设计原则：
  - 每项只输出 4 种状态：ok / warn / fail / info
  - 失败项必须给「怎么办」，不给技术术语
  - 全部检查在后台线程跑，界面不卡
"""
from __future__ import annotations

import glob
import os
import sys
import ctypes

TOOL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WECHAT_DIR = os.path.join(TOOL_DIR, "wechat")
if WECHAT_DIR not in sys.path:
    sys.path.insert(0, WECHAT_DIR)

OK, WARN, FAIL, INFO = "ok", "warn", "fail", "info"


def _mk(key, title, status, detail, hint=""):
    return {"key": key, "title": title, "status": status,
            "detail": detail, "hint": hint}


# ---------------------------------------------------------------- 各项检查
def check_weixin_installed() -> dict:
    """微信是否安装、版本多少。"""
    exe = ""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Tencent\Weixin") as k:
            try:
                exe_dir, _ = winreg.QueryValueEx(k, "InstallPath")
            except OSError:
                exe_dir = ""
    except OSError:
        exe_dir = ""
    cands = []
    if exe_dir:
        cands.append(os.path.join(exe_dir, "Weixin.exe"))
        cands.append(os.path.join(exe_dir, "WeChat.exe"))
    cands += [r"C:\Program Files\Tencent\Weixin\Weixin.exe",
              r"C:\Program Files (x86)\Tencent\Weixin\Weixin.exe",
              r"C:\Program Files\Tencent\WeChat\WeChat.exe"]
    for c in cands:
        if os.path.isfile(c):
            exe = c
            break
    if not exe:
        return _mk("weixin", "微信是否安装", FAIL,
                   "没有找到微信程序（Weixin.exe）",
                   "请先在这台电脑上安装微信并登录一次；如果装在别的盘，"
                   "装好后点「重新检测」。")
    ver = ""
    if exe_dir:
        try:
            names = [d for d in os.listdir(exe_dir)
                     if os.path.isdir(os.path.join(exe_dir, d))]
            vers = sorted((n for n in names if n.count(".") == 3 and
                           all(p.isdigit() for p in n.split("."))),
                          key=lambda s: [int(x) for x in s.split(".")])
            ver = vers[-1] if vers else ""
        except OSError:
            ver = ""
    return _mk("weixin", "微信是否安装", OK,
               f"已安装{'（版本 ' + ver + '）' if ver else ''}：{exe}",
               "微信版本升级后，取密钥的方法可能需要更新；遇到取不到密钥请把这条信息发出来。")


def check_weixin_running() -> dict:
    try:
        import extract_key_wechat as EK
        pid = EK.find_wechat_pid()
    except Exception as e:  # noqa: BLE001
        return _mk("running", "微信是否运行", WARN,
                   f"无法检查微信进程（{type(e).__name__}）",
                   "不影响后面的步骤，跳过即可。")
    if pid:
        return _mk("running", "微信是否运行", OK, f"微信正在运行（进程号 {pid}）")
    return _mk("running", "微信是否运行", WARN,
               "微信当前没有打开",
               "取密钥需要微信处于登录状态：请打开微信并扫码登录，然后点「重新检测」。")


def check_data_dir() -> dict:
    """微信数据库目录是否可定位、数据库是否就绪。"""
    try:
        import extract_key_wechat as EK
        accs = EK.list_wxid_accounts()
    except Exception as e:  # noqa: BLE001
        return _mk("data", "微信数据目录", FAIL,
                   f"检查时出错（{type(e).__name__}）",
                   "请点「复制诊断信息」，把内容发给维护同学。")
    if not accs:
        return _mk("data", "微信数据目录", FAIL,
                   "没有找到微信的数据库目录",
                   "常见原因：①微信还没登录过 ②微信的数据目录被改到了别的盘。"
                   "请在微信「设置 → 通用 → 文件管理 → 存储位置」查看真实路径；"
                   "确认后重新检测。")
    best = None
    for a in accs:
        try:
            db = EK.auto_detect_db_dir(a)
        except Exception:  # noqa: BLE001
            db = None
        if not db:
            continue
        m0 = os.path.join(db, "message", "message_0.db")
        size = os.path.getsize(m0) if os.path.isfile(m0) else 0
        if best is None or size > best[2]:
            best = (a, db, size)
    if not best:
        return _mk("data", "微信数据目录", FAIL,
                   f"找到账号目录但里面没有数据库：{', '.join(accs[:3])}",
                   "请在微信里随便点开几个聊天（触发数据库写入），等 30 秒后再检测。")
    a, db, size = best
    mb = size / 1024 / 1024
    if size <= 0:
        return _mk("data", "微信数据目录", FAIL, f"账号 {a} 的数据库是空的",
                   "请先在微信里点开几个聊天，再重新检测。")
    return _mk("data", "微信数据目录", OK,
               f"找到 {len(accs)} 个账号；主账号 {a}，消息库约 {mb:.0f} MB",
               "如果这不是你要取证的那个微信号，请先在微信里登录对应账号。")


def check_frida() -> dict:
    try:
        import frida  # noqa: WPS433
    except Exception as e:  # noqa: BLE001
        return _mk("frida", "取密钥组件（frida）", FAIL,
                   f"组件加载失败（{type(e).__name__}）",
                   "请重新运行安装程序修复；若杀毒软件拦截，请先允许本程序运行。")
    try:
        dev = frida.get_local_device()
        _ = dev.name
    except Exception as e:  # noqa: BLE001
        return _mk("frida", "取密钥组件（frida）", WARN,
                   f"组件已安装但连接本机失败（{type(e).__name__}）",
                   "常见原因是杀毒软件拦截注入。请把本程序目录加入白名单后重试。")
    return _mk("frida", "取密钥组件（frida）", OK, f"组件正常（frida {getattr(frida, '__version__', '')}）")


def check_admin() -> dict:
    try:
        admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        admin = False
    if admin:
        return _mk("admin", "运行权限", OK, "当前以管理员身份运行")
    return _mk("admin", "运行权限", INFO,
               "当前是普通权限运行",
               "一般够用。若取密钥时提示没有权限，请右键程序选「以管理员身份运行」。")


def check_disk() -> dict:
    try:
        import shutil
        total, used, free = shutil.disk_usage(TOOL_DIR)
    except Exception as e:  # noqa: BLE001
        return _mk("disk", "磁盘空间", WARN, f"无法读取（{type(e).__name__}）")
    gb = free / 1024 ** 3
    if gb < 1:
        return _mk("disk", "磁盘空间", FAIL, f"所在磁盘只剩 {gb:.1f} GB",
                   "解密数据库和图片需要空间，请先清理磁盘（建议留 5 GB 以上）。")
    if gb < 5:
        return _mk("disk", "磁盘空间", WARN, f"所在磁盘剩余 {gb:.1f} GB",
                   "建议留 5 GB 以上，否则导出图片和报告可能失败。")
    return _mk("disk", "磁盘空间", OK, f"剩余 {gb:.0f} GB")


def check_runtime() -> dict:
    py = os.path.join(TOOL_DIR, "runtime", "python.exe")
    if not os.path.isfile(py):
        return _mk("runtime", "内置运行环境", WARN,
                   "没有找到内置 Python（runtime\\python.exe）",
                   "如果程序能正常打开，可以忽略这一条。")
    miss = []
    for mod in ("PySide6", "Crypto", "zstandard", "docx", "requests", "frida", "pysilk"):
        try:
            __import__(mod)
        except Exception:  # noqa: BLE001
            miss.append(mod)
    if miss:
        return _mk("runtime", "内置运行环境", FAIL,
                   "缺少组件：" + ", ".join(miss),
                   "请重新运行安装程序修复（案件、报告与密钥数据会保留）。")
    return _mk("runtime", "内置运行环境", OK, "内置 Python 与依赖齐全")


CHECKS = [check_runtime, check_weixin_installed, check_weixin_running,
          check_data_dir, check_frida, check_admin, check_disk]


def run_all() -> list[dict]:
    out = []
    for fn in CHECKS:
        try:
            out.append(fn())
        except Exception as e:  # noqa: BLE001
            out.append(_mk(fn.__name__, fn.__name__, FAIL,
                           f"{type(e).__name__}: {e}",
                           "这是程序内部错误，请复制诊断信息发给维护同学。"))
    return out


def summarize(items: list[dict]) -> str:
    n_ok = sum(1 for i in items if i["status"] == OK)
    n_warn = sum(1 for i in items if i["status"] == WARN)
    n_fail = sum(1 for i in items if i["status"] == FAIL)
    if n_fail:
        head = f"{n_fail} 项需要处理"
    elif n_warn:
        head = f"{n_warn} 项需要留意"
    else:
        head = "环境正常，可以开始"
    return f"{head}　（通过 {n_ok} / 留意 {n_warn} / 需处理 {n_fail}）"


def report_text(items: list[dict]) -> str:
    lines = ["=== 微信取证工具 环境自检 ==="]
    for it in items:
        mark = {OK: "[通过]", WARN: "[留意]", FAIL: "[需处理]", INFO: "[信息]"}.get(
            it["status"], "[信息]")
        lines.append(f"{mark} {it['title']}：{it['detail']}")
        if it.get("hint") and it["status"] != OK:
            lines.append(f"       建议：{it['hint']}")
    try:
        import json
        with open(os.path.join(TOOL_DIR, "version.json"), encoding="utf-8") as f:
            lines.append("版本：" + str(json.load(f).get("version")))
    except Exception:  # noqa: BLE001
        pass
    lines.append("系统：" + sys.platform + " / " + os.environ.get("PROCESSOR_ARCHITECTURE", ""))
    lines.append("用户：" + os.environ.get("USERNAME", "") + " 目录：" + TOOL_DIR)
    return "\n".join(lines)
