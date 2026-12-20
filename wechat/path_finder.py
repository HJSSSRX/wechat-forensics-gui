# -*- coding: utf-8 -*-
"""跨模块的微信账号目录定位。

`extract_key_wechat._db_root_candidates()` 已经覆盖了「自定义数据位置」：
微信 4.x 的 config ini 可能只写父目录（如 D:\\WeChatData），真实账号目录在
`<父目录>\\xwechat_files\\<wxid>_xxxx`。图片解密、多媒体导出、网页版查看都需要
同一套候选根，否则它们只会查 Documents 而找不到自定义位置。

本模块只做只读的目录发现，不读取任何聊天或密钥内容。函数返回账号根目录
（同时包含 `db_storage/` 和/或 `msg/` 的目录）。
"""
from __future__ import annotations

import os
import time

_CACHE: dict = {"at": 0.0, "dirs": []}
_CACHE_SECONDS = 20.0


def _root_candidates() -> list[str]:
    """复用提密钥模块的候选根；失败时退回常见默认位置。"""
    try:
        from extract_key_wechat import _db_root_candidates
        return list(_db_root_candidates())
    except Exception:  # noqa: BLE001
        home = os.path.expanduser("~")
        out = []
        for root in (os.path.join(home, "Documents", "xwechat_files"),
                     os.path.join(home, "Documents", "WeChat Files")):
            out.append(root)
        return out


def _add_account(found: dict, path: str):
    """把疑似账号目录加入结果（仅当里面确有 msg 或 db_storage）。"""
    if not path or not os.path.isdir(path):
        return
    try:
        if (os.path.isdir(os.path.join(path, "msg")) or
                os.path.isdir(os.path.join(path, "db_storage"))):
            found[os.path.normcase(os.path.abspath(path))] = os.path.abspath(path)
    except OSError:
        pass


def account_dirs(refresh: bool = False) -> list[str]:
    """返回所有可定位的微信账号根目录（带 msg/db_storage），自动适配自定义路径。"""
    now = time.time()
    if not refresh and _CACHE["dirs"] and now - _CACHE["at"] < _CACHE_SECONDS:
        return list(_CACHE["dirs"])
    found: dict[str, str] = {}
    for root in _root_candidates():
        if not os.path.isdir(root):
            continue
        _add_account(found, root)
        base = os.path.basename(root.rstrip("\\/")).lower()
        if base in ("xwechat_files", "wechat files"):
            # 数据根：下面直接是账号目录
            try:
                for sub in os.scandir(root):
                    if sub.is_dir():
                        _add_account(found, sub.path)
            except OSError:
                pass
            continue
        # 候选可能是账号目录、xwechat_files 的父目录、或者 db_storage
        if base == "db_storage":
            _add_account(found, os.path.dirname(root))
            continue
        if os.path.isdir(os.path.join(root, "db_storage")) or os.path.isdir(os.path.join(root, "msg")):
            _add_account(found, root)
            continue
        try:
            for sub in os.scandir(root):
                if not sub.is_dir():
                    continue
                _add_account(found, sub.path)
                if sub.name.lower() in ("xwechat_files", "wechat files"):
                    try:
                        for sub2 in os.scandir(sub.path):
                            if sub2.is_dir():
                                _add_account(found, sub2.path)
                    except OSError:
                        pass
        except OSError:
            pass
    dirs = sorted(found.values(), key=lambda p: p.lower())
    _CACHE["at"] = now
    _CACHE["dirs"] = dirs
    return list(dirs)


def clean_account_name(name: str) -> str:
    """把带 _XXXX 后缀的账号目录名归一为 wxid（若像 wxid）。"""
    n = (name or "").strip()
    if n.lower().startswith("wxid_") and "_" in n[5:]:
        base = n.rsplit("_", 1)[0]
        if len(n) - len(base) - 1 == 4:
            return base
    return n


def _matches(name: str, hint: str) -> bool:
    n = (name or "").lower()
    h = (hint or "").strip().lower()
    if not h:
        return True
    if n == h or clean_account_name(n) == clean_account_name(h):
        return True
    # 只接受带 "_" 边界的 wxid 前缀，避免 wxid_abc 错配 wxid_abc2_2222
    return n.startswith(h + "_") or h.startswith(n + "_")


def find_account_dir(wxid_hint: str = "", need: str = "") -> str:
    """按 wxid/目录名前缀定位账号根目录。

    need 可选 'msg' 或 'db_storage'，要求该账号下确有对应子目录。
    找不到时退回扫描常见 Documents 位置。
    """
    dirs = account_dirs()
    hint = (wxid_hint or "").strip()
    cands = []
    for d in dirs:
        if need and not os.path.isdir(os.path.join(d, need)):
            continue
        if hint:
            base = os.path.basename(d)
            if not _matches(base, hint):
                continue
        cands.append(d)
    if not cands and hint:
        # 去掉可能的 _XXXX 后缀再匹配一次
        clean = clean_account_name(hint).lower()
        for d in dirs:
            if need and not os.path.isdir(os.path.join(d, need)):
                continue
            if clean and _matches(os.path.basename(d), clean):
                cands.append(d)
    if cands:
        def _score(d):
            base = os.path.basename(d)
            exact = 1 if base.lower() == hint.lower() else 0
            try:
                mt = os.path.getmtime(os.path.join(d, need or "msg")) if os.path.isdir(os.path.join(d, need or "msg")) else os.path.getmtime(d)
            except OSError:
                mt = 0
            return (exact, mt)
        cands.sort(key=_score, reverse=True)
        return cands[0]
    if not hint:
        # 无提示时选 msg 目录最近修改的账号（和旧 detect_msg_dir 的行为一致）
        if dirs:
            def _mt(d):
                try:
                    p = os.path.join(d, need) if need else d
                    return os.path.getmtime(p)
                except OSError:
                    return 0
            return max(dirs, key=_mt)
    return ""


def find_msg_dir(wxid_hint: str = "") -> tuple[str, str]:
    """返回 (账号 msg 目录, 账号目录名)；找不到返回 ('', '')。"""
    acc = find_account_dir(wxid_hint, need="msg")
    if not acc:
        return "", ""
    return os.path.join(acc, "msg"), os.path.basename(acc)


def account_for_dec_dir(dec_dir: str) -> str:
    """从 decrypted/wechat/<账号> 目录猜账号提示（用于媒体查找）。"""
    base = os.path.basename(os.path.normpath(dec_dir or ""))
    return clean_account_name(base)
