# -*- coding: utf-8 -*-
"""安装完整性自检（2.0.0）。

用于安装器安装后验证、以及开发/构建流程的冒烟测试。只检查本机文件与可导入性，
不会读取聊天内容或密钥，也不会启动微信。
"""
from __future__ import annotations

import importlib
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, ok, detail: str = ""):
    CHECKS.append((name, bool(ok), detail))
    print(("  [OK]   " if ok else "  [FAIL] ") + name + ((" — " + detail) if detail else ""))


def main() -> int:
    print("=" * 68)
    print("  微信取证分析系统 · 安装完整性自检")
    print("=" * 68)
    try:
        with open(os.path.join(ROOT, "version.json"), encoding="utf-8") as f:
            ver = json.load(f).get("version", "")
    except Exception as exc:  # noqa: BLE001
        ver = ""
        check("version.json", False, str(exc))
    else:
        check("version.json", bool(ver), f"v{ver}")

    check("Python 3.12 x64", sys.version_info[:2] == (3, 12) and sys.maxsize > 2**32,
          f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")
    check("workspace root", os.path.isdir(os.path.join(ROOT, "runtime")), ROOT)

    deps = [
        ("PySide6", "PySide6"), ("shiboken6", "shiboken6"),
        ("Crypto.Cipher.AES", "pycryptodome"), ("docx", "python-docx"),
        ("lxml", "lxml"), ("zstandard", "zstandard"), ("frida", "frida"),
        ("requests", "requests"), ("pysilk", "silk-python"), ("cffi", "cffi"),
    ]
    for mod, label in deps:
        try:
            importlib.import_module(mod)
            check(f"dependency: {label}", True)
        except Exception as exc:  # noqa: BLE001
            check(f"dependency: {label}", False, f"{type(exc).__name__}: {exc}")

    files = [
        "forensics_app.py", "app/main_window.py", "app/home_page.py",
        "app/wizard_dialog.py", "app/task_dialog.py", "app/toolbox_page.py",
        "wechat/extract_key_wechat.py", "wechat/decrypt_wechat_db.py",
        "wechat/wx_key.dll", "wechat/path_finder.py", "analyze/main.py",
        "oneclick.py", "使用说明.md", "app.ico",
    ]
    for rel in files:
        p = os.path.join(ROOT, rel)
        check("file: " + rel, os.path.isfile(p), "" if os.path.isfile(p) else "missing")

    # 关键模块可导入（不实例化 GUI，不调用提密钥）
    sys.path.insert(0, ROOT)
    try:
        import app.main_window  # noqa: F401
        import app.toolbox_page  # noqa: F401
        import app.step_dialogs  # noqa: F401
        check("UI modules import", True)
    except Exception as exc:  # noqa: BLE001
        check("UI modules import", False, f"{type(exc).__name__}: {exc}")
    try:
        import wechat.path_finder as P
        found = P.account_dirs(refresh=True)
        check("WeChat account discovery", len(found) > 0, f"{len(found)} account dir(s)")
    except Exception as exc:  # noqa: BLE001
        check("WeChat account discovery", False, f"{type(exc).__name__}: {exc}")

    passed = sum(1 for _, ok, _ in CHECKS if ok)
    failed = sum(1 for _, ok, _ in CHECKS if not ok)
    print("-" * 68)
    print(f"  RESULT: {passed} passed, {failed} failed")
    print("=" * 68)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
