# -*- coding: utf-8 -*-
"""案件工作区：一个案件下挂多个账号的分析结果，支持跨账号统一检索。"""
from __future__ import annotations

import glob
import json
import os
import re
import sqlite3
import time

TOOL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CASES_DIR = os.path.join(TOOL_DIR, "cases")


def _safe_name(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "_", (name or "").strip()) or "未命名案件"


def case_path(name: str) -> str:
    return os.path.join(CASES_DIR, _safe_name(name))


def list_cases() -> list[str]:
    if not os.path.isdir(CASES_DIR):
        return []
    out = []
    for d in sorted(os.listdir(CASES_DIR)):
        p = os.path.join(CASES_DIR, d)
        if os.path.isfile(os.path.join(p, "case.json")):
            out.append(d)
    return out


def create_case(name: str) -> dict:
    p = case_path(name)
    os.makedirs(p, exist_ok=True)
    f = os.path.join(p, "case.json")
    if not os.path.isfile(f):
        data = {"name": _safe_name(name), "created": time.strftime("%Y-%m-%d %H:%M:%S"),
                "accounts": []}
        with open(f, "w", encoding="utf-8") as fp:
            json.dump(data, fp, ensure_ascii=False, indent=1)
    return load_case(_safe_name(name))


def load_case(name: str) -> dict:
    f = os.path.join(case_path(name), "case.json")
    if not os.path.isfile(f):
        return {}
    try:
        with open(f, encoding="utf-8") as fp:
            d = json.load(fp)
    except (OSError, json.JSONDecodeError):
        return {}
    d.setdefault("accounts", [])
    return d


def save_case(name: str, data: dict) -> None:
    p = case_path(name)
    os.makedirs(p, exist_ok=True)
    with open(os.path.join(p, "case.json"), "w", encoding="utf-8") as fp:
        json.dump(data, fp, ensure_ascii=False, indent=1)


def add_account(case_name: str, report_dir: str, label: str = "") -> dict:
    data = load_case(case_name) or {"name": case_name, "accounts": []}
    report_dir = os.path.abspath(report_dir)
    for a in data["accounts"]:
        if os.path.abspath(a.get("report_dir", "")) == report_dir:
            return data
    wxid = os.path.basename(report_dir).rsplit("_", 2)[0]
    data["accounts"].append({"report_dir": report_dir, "wxid": wxid,
                             "label": label or wxid})
    save_case(case_name, data)
    return data


def remove_account(case_name: str, report_dir: str) -> dict:
    data = load_case(case_name)
    data["accounts"] = [a for a in data.get("accounts", [])
                        if os.path.abspath(a.get("report_dir", "")) != os.path.abspath(report_dir)]
    save_case(case_name, data)
    return data


def accounts_with_stats(data: dict) -> list[dict]:
    """给案件里的每个账号补上消息数/时间跨度。"""
    out = []
    for a in data.get("accounts", []):
        rd = a.get("report_dir", "")
        db = os.path.join(rd, "analysis.db")
        row = dict(a)
        row["exists"] = os.path.isfile(db)
        row["messages"] = 0
        row["first"] = ""
        row["last"] = ""
        if row["exists"]:
            try:
                c = sqlite3.connect("file:" + db.replace("\\", "/") + "?immutable=1", uri=True)
                n, mn, mx = c.execute("SELECT COUNT(*), MIN(create_time), MAX(create_time) FROM messages").fetchone()
                c.close()
                row["messages"] = n or 0
                row["first"] = _iso(mn)
                row["last"] = _iso(mx)
            except sqlite3.Error:
                pass
        out.append(row)
    return out


def _iso(ts):
    if not ts:
        return ""
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(int(ts)))
    except (ValueError, OSError, OverflowError):
        return ""


def _disp_names(c: sqlite3.Connection) -> dict:
    out = {}
    try:
        for u, nick, remark in c.execute("SELECT username, nickname, remark FROM contacts"):
            out[u] = (remark or "").strip() or (nick or "").strip() or (u or "")
    except sqlite3.Error:
        pass
    return out


def search(data: dict, keyword: str, per_account: int = 300) -> list[dict]:
    """跨账号搜消息正文，返回 [{account, label, time, session, sender, text, out}]。"""
    kw = (keyword or "").strip()
    if not kw:
        return []
    like = "%" + kw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    rows = []
    for a in data.get("accounts", []):
        rd = a.get("report_dir", "")
        db = os.path.join(rd, "analysis.db")
        if not os.path.isfile(db):
            continue
        label = a.get("label") or a.get("wxid") or os.path.basename(rd)
        try:
            c = sqlite3.connect("file:" + db.replace("\\", "/") + "?immutable=1", uri=True)
            c.row_factory = sqlite3.Row
            names = _disp_names(c)
            cur = c.execute(
                "SELECT session_username s, sender_username u, create_time t, content c, "
                "is_out o FROM messages WHERE content LIKE ? ESCAPE '\\' "
                "ORDER BY create_time DESC LIMIT ?", (like, per_account))
            for r in cur:
                rows.append({
                    "account": label,
                    "wxid": a.get("wxid", ""),
                    "report_dir": rd,
                    "time": _iso(r["t"]),
                    "session": names.get(r["s"], r["s"] or ""),
                    "sender": "我" if r["o"] else (names.get(r["u"], r["u"] or "") or ""),
                    "text": (r["c"] or "").replace("\n", " "),
                    "out": bool(r["o"]),
                })
            c.close()
        except sqlite3.Error:
            continue
    rows.sort(key=lambda x: x.get("time") or "", reverse=True)
    return rows


def suggest_report_dirs() -> list[str]:
    """列出可加入案件的报告目录（有 analysis.db 的）。"""
    dirs = []
    for p in glob.glob(os.path.join(TOOL_DIR, "reports", "*", "analysis.db")):
        dirs.append(os.path.dirname(p))
    dirs.sort(key=os.path.getmtime, reverse=True)
    return dirs
