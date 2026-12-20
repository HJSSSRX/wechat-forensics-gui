# -*- coding: utf-8 -*-
"""内置更新的后台执行器：检查与安装都放到线程里，界面不卡。"""
from __future__ import annotations

import json
import os
import sys

from PySide6.QtCore import QThread, Signal

TOOL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if TOOL_DIR not in sys.path:
    sys.path.insert(0, TOOL_DIR)

import update as U  # noqa: E402  （工具根目录的 update.py）

CONFIG = os.path.join(TOOL_DIR, "update_config.json")


def current_version() -> str:
    try:
        return U.current_version()
    except Exception:  # noqa: BLE001
        return ""


def auto_check_enabled() -> bool:
    """update_config.json 里 auto_check=false 时，启动不再自动检查。"""
    try:
        with open(CONFIG, encoding="utf-8") as f:
            return bool((json.load(f) or {}).get("auto_check", True))
    except Exception:  # noqa: BLE001
        return True


def skipped_version() -> str:
    try:
        with open(CONFIG, encoding="utf-8") as f:
            return str(json.load(f).get("skipped_version") or "")
    except Exception:  # noqa: BLE001
        return ""


def set_skipped_version(ver: str) -> None:
    try:
        cfg = {}
        if os.path.isfile(CONFIG):
            with open(CONFIG, encoding="utf-8") as f:
                cfg = json.load(f) or {}
        cfg["skipped_version"] = ver
        with open(CONFIG, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:  # noqa: BLE001
        pass


class CheckWorker(QThread):
    done = Signal(dict)

    def run(self):
        try:
            res = U.check_for_update()
        except Exception as e:  # noqa: BLE001
            res = {"enabled": True, "error": "%s: %s" % (type(e).__name__, e)}
        self.done.emit(res or {})


class ApplyWorker(QThread):
    done = Signal(bool, str)

    def __init__(self, release: dict, source: str, parent=None):
        super().__init__(parent)
        self._release = release
        self._source = source

    def run(self):
        try:
            ok = bool(U.apply_update(self._release, self._source))
            self.done.emit(ok, "")
        except Exception as e:  # noqa: BLE001
            self.done.emit(False, "%s: %s" % (type(e).__name__, e))


def restart_app() -> bool:
    """更新完成后重启自己（pythonw forensics_app.py）。"""
    try:
        from PySide6.QtCore import QProcess
        entry = os.path.join(TOOL_DIR, "forensics_app.py")
        pyw = os.path.join(TOOL_DIR, "runtime", "pythonw.exe")
        exe = pyw if os.path.isfile(pyw) else sys.executable
        QProcess.startDetached(exe, [entry], TOOL_DIR)
        return True
    except Exception:  # noqa: BLE001
        return False
