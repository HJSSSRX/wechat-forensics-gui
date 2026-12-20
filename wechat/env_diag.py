# -*- coding: utf-8 -*-
"""微信数据目录诊断：把探测到的所有位置、账号、库文件逐条打印出来。

用途：目标机上「已登录微信但提示没有账号」时运行本脚本，把输出发给维护者。
"""
from __future__ import annotations

import os
import sys
import glob
import json

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)


def line(t=""):
    print(t, flush=True)


def main() -> int:
    line("=" * 66)
    line("  微信数据目录诊断")
    line("=" * 66)
    line("当前用户: " + os.environ.get("USERNAME", "?"))
    line("USERPROFILE: " + os.environ.get("USERPROFILE", "(空)"))
    line("APPDATA: " + os.environ.get("APPDATA", "(空)"))
    line("脚本目录: " + ROOT)

    # 1) 微信进程（原生 API；tasklist / Get-Process 会被 DetectorsAppHealth 兼容层过滤）
    line("\n[1] 微信进程")
    try:
        import extract_key_wechat as EK
        entries = EK._wechat_process_entries()
        if entries:
            line("  Weixin.exe: 运行中，%d 个进程" % len(entries))
            for pid, exe, ws in entries:
                line("    PID %d  内存 %.0f MB  %s" % (pid, ws / 1024 / 1024, exe))
            line("  主进程（按内存最大）: PID %d" % EK.find_wechat_pid())
        else:
            line("  Weixin.exe: 未运行（原生进程枚举未发现）")
    except Exception as e:  # noqa: BLE001
        line("  进程查询失败: " + str(e))

    # 2) 注册表 / ini
    line("\n[2] 注册表与配置文件（原值）")
    try:
        import winreg
        keys = [r"Software\Tencent\WeChat\General", r"Software\Tencent\WeChat",
                r"Software\Tencent\Weixin", r"Software\Tencent\Wexin\General"]
        for sub in keys:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub) as k:
                    i = 0
                    vals = []
                    while True:
                        try:
                            n, d, _ = winreg.EnumValue(k, i)
                            i += 1
                            vals.append(f"{n}={d}")
                        except OSError:
                            break
                    line("  HKCU\\" + sub + ": " + ("；".join(vals) if vals else "(无值)"))
            except OSError:
                continue
    except Exception as e:  # noqa: BLE001
        line("  注册表读取失败: " + str(e))

    for cfg in (r"%APPDATA%\Tencent\xwechat\config",
                r"%APPDATA%\Tencent\Weixin\config",
                r"%LOCALAPPDATA%\Tencent\xwechat\config"):
        d = os.path.expandvars(cfg)
        if not os.path.isdir(d):
            continue
        for name in sorted(os.listdir(d)):
            if not name.lower().endswith(".ini"):
                continue
            try:
                raw = open(os.path.join(d, name), "rb").read(4096)
            except OSError:
                continue
            text = raw.decode("utf-8", errors="replace").strip().replace("\r", "").replace("\n", " / ")
            line("  " + os.path.join(d, name) + "  →  " + text[:200])

    # 3) 候选根目录
    line("\n[3] 候选数据根目录")
    roots = []
    try:
        import extract_key_wechat as EK
        roots = EK._db_root_candidates()
    except Exception as e:  # noqa: BLE001
        line("  取候选失败: " + str(e))
    hit = 0
    for r in roots:
        if not os.path.isdir(r):
            continue
        hit += 1
        line("  存在: " + r)
        try:
            subs = [d for d in sorted(os.listdir(r))
                    if os.path.isdir(os.path.join(r, d))]
        except OSError as e:
            line("    读取失败: " + str(e))
            continue
        for d in subs[:12]:
            p = os.path.join(r, d)
            has_db = os.path.isdir(os.path.join(p, "db_storage"))
            m0 = os.path.join(p, "db_storage", "message", "message_0.db")
            line("    - " + d + ("   [db_storage ✓]" if has_db else "")
                 + ("   [message_0.db ✓]" if os.path.isfile(m0) else ""))
    line("  命中根目录数: %d / 候选 %d" % (hit, len(roots)))

    # 4) 账号列表
    line("\n[4] 账号探测结果")
    try:
        import extract_key_wechat as EK
        accs = EK.list_wxid_accounts()
        if not accs:
            line("  ✗ 未发现任何账号目录")
        for a in accs:
            db = EK.auto_detect_db_dir(a)
            line("  ✓ " + a + "  ->  " + (db or "(未找到 db_storage)"))
    except Exception as e:  # noqa: BLE001
        line("  探测异常: " + type(e).__name__ + ": " + str(e))

    # 5) 原始扫描
    line("\n[5] 直接搜 xwechat_files / WeChat Files")
    home = os.path.expanduser("~")
    for pat in ("*/xwechat_files", "*/WeChat Files", "Documents/*"):
        for p in glob.glob(os.path.join(home, pat)):
            if os.path.isdir(p):
                line("  " + p)
    line("\n诊断结束。请把以上输出整段发给维护者。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
