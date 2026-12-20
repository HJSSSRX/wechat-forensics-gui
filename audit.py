# -*- coding: utf-8 -*-
"""取证审计日志 + 哈希工具（证据采信底座，供 oneclick / evidence 复用）。

- hash_file：流式 SHA256，兼容大文件。
- AuditLog：追加写 JSONL，每行一条 {ts, step, operator, ...fields}，保证可复现。
- get_operator：操作人解析（显式参数 > 系统用户名 > unknown）。
"""
from __future__ import annotations

import getpass
import hashlib
import json
import os
import time


def hash_file(path: str) -> tuple[str, int]:
    """返回 (sha256_hex, size_bytes)。"""
    h = hashlib.sha256()
    size = 0
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size


def get_operator(explicit: str | None = None) -> str:
    """操作人：显式参数 > 系统用户名 > unknown。"""
    if explicit and explicit.strip():
        return explicit.strip()
    try:
        return getpass.getuser() or "unknown"
    except Exception:
        return "unknown"


class AuditLog:
    """追加写 JSONL 审计日志（每行一条，append-only）。"""

    def __init__(self, path: str, operator: str | None = None):
        self.path = path
        self.operator = get_operator(operator)
        if os.path.dirname(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)

    def log(self, step: str, **fields) -> None:
        rec = {
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "step": step,
            "operator": self.operator,
        }
        rec.update(fields)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
