# -*- coding: utf-8 -*-
"""账号密钥的读取与可读显示名（label/created_at），供 gui/oneclick/decrypt 复用。

密钥目录结构：wechat/keys/<wxid>/wechat_passphrase.json (+ all_keys.json)
每个 wechat_passphrase.json 含：passphrase、wxid、label（备注名，可空）、
created_at（提取时间）、method。
"""
from __future__ import annotations

import json
import os

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
KEYS_ROOT = os.path.join(SCRIPT_DIR, "wechat", "keys")


def load_account(wxid: str) -> dict | None:
    """读取某账号的 wechat_passphrase.json，返回 dict 或 None。"""
    p = os.path.join(KEYS_ROOT, wxid, "wechat_passphrase.json")
    if not os.path.isfile(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def list_accounts() -> list[dict]:
    """列出 keys/ 下所有账号，按目录名排序，返回结构化列表。"""
    if not os.path.isdir(KEYS_ROOT):
        return []
    out = []
    for d in sorted(os.listdir(KEYS_ROOT)):
        key_file = os.path.join(KEYS_ROOT, d, "wechat_passphrase.json")
        if not os.path.isfile(key_file):
            continue
        info = load_account(d) or {}
        out.append({
            "wxid": d,
            "label": (info.get("label") or "").strip(),
            "created_at": info.get("created_at") or "",
            "key_file": key_file,
            "all_keys_file": os.path.join(KEYS_ROOT, d, "all_keys.json"),
        })
    return out


def display_name(acct: dict) -> str:
    """生成可读显示名：备注名（wxid）；无备注则「wxid（日期 提）」。"""
    label = (acct.get("label") or "").strip()
    if label:
        return f"{label}（{acct['wxid']}）"
    created = acct.get("created_at") or ""
    if created:
        return f"{acct['wxid']}（{created[:10]} 提）"
    return acct["wxid"]


def set_label(wxid: str, label: str) -> bool:
    """把备注名写回 wechat_passphrase.json 的 label 字段。"""
    p = os.path.join(KEYS_ROOT, wxid, "wechat_passphrase.json")
    if not os.path.isfile(p):
        return False
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        data["label"] = label.strip()
        with open(p, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False
