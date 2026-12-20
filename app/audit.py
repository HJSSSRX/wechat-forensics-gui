# -*- coding: utf-8 -*-
"""操作日志 + 证据清单（hash 清单）。

操作日志：audit/操作日志-YYYY-MM.jsonl —— 只追加，不改写，每行一条 JSON。
证据清单：对参与取证的数据库与导出产物计算 sha256，输出 CSV。
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import socket
import time

TOOL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AUDIT_DIR = os.path.join(TOOL_DIR, "audit")
CHUNK = 1024 * 1024


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def tool_version() -> str:
    try:
        with open(os.path.join(TOOL_DIR, "version.json"), encoding="utf-8") as f:
            return str(json.load(f).get("version") or "")
    except Exception:  # noqa: BLE001
        return ""


def _log_path() -> str:
    return os.path.join(AUDIT_DIR, "操作日志-%s.jsonl" % time.strftime("%Y-%m"))


def log_event(kind: str, **fields) -> dict:
    """写一条操作日志。kind 例如 app_start / oneclick_start / key_done / manifest。"""
    rec = {"time": _now(), "kind": kind, "version": tool_version(),
           "user": os.environ.get("USERNAME", ""), "host": socket.gethostname()}
    rec.update(fields)
    try:
        os.makedirs(AUDIT_DIR, exist_ok=True)
        with open(_log_path(), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass
    return rec


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            while True:
                b = f.read(CHUNK)
                if not b:
                    break
                h.update(b)
    except OSError:
        return ""
    return h.hexdigest()


def _kind_of(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    if ext in (".db", ".db-wal", ".db-shm"):
        return "数据库"
    if ext in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".wxgf"):
        return "图片"
    if ext in (".mp4", ".mov"):
        return "视频"
    if ext in (".silk", ".wav", ".mp3"):
        return "语音"
    if ext in (".docx", ".pdf", ".xlsx", ".csv", ".html"):
        return "报告"
    return "其他"


def collect_evidence(account: str = "") -> list[dict]:
    """收集本次取证的关键文件：解密后的数据库 + 报告目录里的导出产物。"""
    out: list[dict] = []
    dec_root = os.path.join(TOOL_DIR, "decrypted", "wechat")
    accounts = [account] if account else (
        [d for d in os.listdir(dec_root)] if os.path.isdir(dec_root) else [])
    for acc in accounts:
        base = os.path.join(dec_root, acc)
        if not os.path.isdir(base):
            continue
        for root, _dirs, files in os.walk(base):
            for fn in files:
                p = os.path.join(root, fn)
                out.append({"path": p, "kind": _kind_of(p), "account": acc})
    # 报告目录里的导出产物（递归收集；跳过内部缓存目录与隐藏文件）
    rep_root = os.path.join(TOOL_DIR, "reports")
    if os.path.isdir(rep_root):
        exts = {".docx", ".pdf", ".xlsx", ".csv", ".html", ".md", ".json",
                ".jsonl", ".txt", ".zip"}
        for root, dirs, files in os.walk(rep_root):
            # 菜单缓存/图片缓存不是证据清单的一部分，避免把成千上万个缓存文件算进去
            dirs[:] = [d for d in dirs if not d.startswith((".", "_"))]
            for fn in files:
                if fn.startswith("."):
                    continue
                p = os.path.join(root, fn)
                if os.path.splitext(fn)[1].lower() not in exts:
                    continue
                rel = os.path.relpath(p, rep_root)
                top = rel.split(os.sep)[0] if os.sep in rel else ""
                if account and top and not top.startswith(account):
                    continue
                out.append({"path": p, "kind": _kind_of(p), "account": ""})
    return out


def write_manifest(out_csv: str, account: str = "", files: list[dict] | None = None) -> dict:
    """生成证据清单 CSV。返回统计信息。"""
    items = files if files is not None else collect_evidence(account)
    os.makedirs(os.path.dirname(os.path.abspath(out_csv)), exist_ok=True)
    total = 0
    n = 0
    with open(out_csv, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["序号", "类型", "账号", "文件路径", "大小(字节)", "SHA256", "修改时间"])
        for i, it in enumerate(items, 1):
            p = it["path"]
            try:
                size = os.path.getsize(p)
                mtime = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(os.path.getmtime(p)))
            except OSError:
                size, mtime = 0, ""
            digest = sha256_file(p)
            total += size
            n += 1
            w.writerow([i, it.get("kind", ""), it.get("account", ""),
                        p, size, digest, mtime])
    stat = {"count": n, "total_bytes": total, "csv": out_csv,
            "generated_at": _now()}
    log_event("manifest", count=n, total_bytes=total, csv=out_csv, account=account)
    return stat
