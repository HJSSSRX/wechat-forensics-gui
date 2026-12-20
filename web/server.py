# -*- coding: utf-8 -*-
"""仿真微信聊天查看服务：只读 reports/*/analysis.db，纯标准库 http.server。

用法（在工具根目录运行）：
    python web/server.py [--account wxid_xxx] [--port 8753] [--no-open]

启动后自动打开浏览器 http://127.0.0.1:<port>/chat。
默认端口 8753；端口已被本服务占用时直接复用（只开浏览器不重启）。

零第三方依赖（http.server + sqlite3 只读），与便携版「免装/离线」一致。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import socket
import sqlite3
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

SCRIPT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SCRIPT_DIR)
WECHAT_DIR = os.path.join(SCRIPT_DIR, "wechat")
if WECHAT_DIR not in sys.path:
    sys.path.insert(0, WECHAT_DIR)
from analyze import types  # noqa: E402

REPORTS_DIR = os.path.join(SCRIPT_DIR, "reports")
STATIC_DIR = os.path.join(SCRIPT_DIR, "web", "static")
DEC_ROOT = os.path.join(SCRIPT_DIR, "decrypted", "wechat")
DEFAULT_PORT = 8753


def _ro_uri(path: str) -> str:
    """只读 URI：immutable=1 连 -wal/-shm 都不碰，既不写证据目录也不会因缺 -shm 打不开。"""
    return "file:" + quote(os.path.abspath(path).replace("\\", "/")) + "?immutable=1"


def _read_meta(db_path: str) -> dict:
    try:
        c = sqlite3.connect(_ro_uri(db_path), uri=True)
        rows = dict(c.execute("SELECT key, value FROM meta"))
        c.close()
        return rows
    except Exception:
        return {}


def scan_accounts() -> list[dict]:
    """扫 reports/*/analysis.db，每个 owner 取 mtime 最新，返回最新分析在前。"""
    accts: dict[str, dict] = {}
    dirs = sorted(glob.glob(os.path.join(REPORTS_DIR, "*")),
                  key=os.path.getmtime, reverse=True)
    for d in dirs:
        db = os.path.join(d, "analysis.db")
        if not os.path.isfile(db):
            continue
        meta = _read_meta(db)
        owner = meta.get("owner") or os.path.basename(d).rsplit("_", 2)[0]
        if not owner or owner in accts:
            continue
        report = os.path.join(d, "report.html")
        accts[owner] = {
            "owner": owner,
            "db": db,
            "report": report if os.path.isfile(report) else None,
            "dir": os.path.basename(d),
            "msg_count": int(meta.get("msg_count") or 0),
        }
    return list(accts.values())


_acct_cache: dict = {"sig": None, "accounts": []}
_acct_lock = threading.Lock()


def _reports_signature() -> tuple:
    """reports/ 下所有 analysis.db 的（路径, mtime_ns, 大小）指纹。"""
    items = []
    for d in glob.glob(os.path.join(REPORTS_DIR, "*")):
        db = os.path.join(d, "analysis.db")
        try:
            st = os.stat(db)
        except OSError:
            continue
        items.append((d, st.st_mtime_ns, st.st_size))
    return tuple(sorted(items))


def current_accounts(force: bool = False) -> list[dict]:
    """当前账号列表：reports/ 一变（跑了新分析）就自动重扫。

    1.0.5 只在进程启动时扫一次，查看器常驻、新账号的报告生成了也看不见；
    这里每次请求都过一遍指纹，文件没变才复用缓存。
    """
    sig = _reports_signature()
    with _acct_lock:
        if force or sig != _acct_cache["sig"]:
            _acct_cache["accounts"] = scan_accounts()
            _acct_cache["sig"] = sig
        return list(_acct_cache["accounts"])


def _type_label(content: str, typ: int, sub: int) -> str:
    """会话列表预览用短标签。"""
    if typ == 1:
        return content or ""
    if typ == 3:
        return "[图片]"
    if typ == 34:
        return "[语音]"
    if typ == 43:
        return "[视频]"
    if typ == 47:
        return "[表情]"
    if typ == 48:
        return "[位置]"
    if typ == 50:
        return "[通话]"
    if typ == 42:
        return content or "[名片]"
    if typ == 49:
        if sub == 6:
            return content or "[文件]"
        if sub in (2000, 2001, 2003):
            return content or types.SUBTYPE_49.get(sub, "[资金]")
        if sub in (5, 8, 33, 36, 51):
            return (content or "").split(" ｜ ")[0] or "[链接]"
        return content or types.SUBTYPE_49.get(sub, "[应用消息]")
    if typ in (40, 10000, 10002, 51):
        return content or "[系统消息]"
    return content or types.TYPE_NAMES.get(typ, "[消息]")


# ==================== 媒体本体解析（头像/图片/视频/文件） ====================
_HEX4 = re.compile(r"_[0-9a-fA-F]{4}$")
_MD5_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_MAGIC_CT = (
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG", "image/png"),
    (b"GIF8", "image/gif"),
    (b"RIFF", "image/webp"),
    (b"BM", "image/bmp"),
)


def _clean_wxid(name: str) -> str:
    """目录名 → 干净 wxid（去掉末尾 _XXXX 4-hex 后缀）。"""
    return _HEX4.sub("", (name or "").strip())


def _image_ctype(head: bytes) -> str:
    for magic, ct in _MAGIC_CT:
        if head[: len(magic)] == magic:
            return ct
    return "application/octet-stream"


def _owner_matches(dec_dir: str, owner: str) -> bool:
    """解密目录是否属于 owner：目录名优先，Name2Id 只作补充。

    Name2Id 的 rowid=1 并不等于本人（只是最早缓存的用户名，可能是好友），
    所以不能拿它当主判据，否则老数据会认错账号、连头像图片都取不到。
    """
    base = os.path.basename(dec_dir.rstrip("\\/"))
    if base and (base == owner or _clean_wxid(base) == _clean_wxid(owner)):
        return True
    m0 = os.path.join(dec_dir, "message", "message_0.db")
    if not os.path.isfile(m0):
        return False
    try:
        c = sqlite3.connect(_ro_uri(m0), uri=True)
    except sqlite3.Error:
        return False
    try:
        r = c.execute("SELECT user_name FROM Name2Id WHERE rowid=1").fetchone()
        row1 = r[0] if r else None
        if row1 and (row1 == owner or _clean_wxid(row1) == _clean_wxid(owner)):
            return True
        return bool(c.execute("SELECT 1 FROM Name2Id WHERE user_name=? LIMIT 1",
                              (owner,)).fetchone())
    except sqlite3.OperationalError:
        return False
    finally:
        c.close()


def _dec_dir_for_owner(owner: str) -> str | None:
    """owner(clean wxid) → decrypted/wechat/<dir>(带 _hex4 后缀) 目录。"""
    if not owner:
        return None
    cands = []
    for d in sorted(glob.glob(os.path.join(DEC_ROOT, "*"))):
        if os.path.isdir(d) and os.path.isdir(os.path.join(d, "message")):
            cands.append(d)
    if os.path.isdir(os.path.join(DEC_ROOT, "message")):
        cands.append(DEC_ROOT)
    for d in cands:
        base = os.path.basename(d.rstrip("\\/"))
        if base == owner or _clean_wxid(base) == _clean_wxid(owner):
            if _owner_matches(d, owner):
                return d
    for d in cands:
        if _owner_matches(d, owner):
            return d
    return None


def _msg_dir_for(acc: str) -> str | None:
    """账号目录名 → Documents/xwechat_files/<acc>/msg（源媒体明文目录）。"""
    try:
        from path_finder import find_account_dir
        acc_dir = find_account_dir(acc, need="msg")
        if acc_dir:
            msg = os.path.join(acc_dir, "msg")
            if os.path.isdir(msg):
                return msg
    except Exception:  # noqa: BLE001
        pass
    # 兼容兜底：未启用 path_finder 时仍查 Documents 默认位置
    home = os.path.expanduser("~")
    for root in (os.path.join(home, "Documents", "xwechat_files"),
                 os.path.join(home, "Documents", "WeChat Files")):
        if not os.path.isdir(root):
            continue
        for cand in (acc, _clean_wxid(acc)):
            msg = os.path.join(root, cand, "msg")
            if os.path.isdir(msg):
                return msg
        try:
            subs = sorted(os.listdir(root))
        except OSError:
            subs = []
        for sub in subs:
            if sub == acc or sub.startswith(acc) or acc.startswith(sub):
                msg = os.path.join(root, sub, "msg")
                if os.path.isdir(msg):
                    return msg
    return None


# 每个 owner 的媒体上下文缓存（图片密钥 / 文件索引只算一次）
_media_cache: dict[str, dict] = {}


def _media_ctx(owner: str) -> dict | None:
    if owner in _media_cache:
        return _media_cache[owner]
    dec_dir = _dec_dir_for_owner(owner)
    if not dec_dir:
        return None
    acc = os.path.basename(dec_dir.rstrip("\\/"))
    ctx = {"dec_dir": dec_dir, "acc": acc,
           "msg_dir": _msg_dir_for(acc),
           "img_keys": None, "file_index": None}
    _media_cache[owner] = ctx
    return ctx


def _image_keys(ctx: dict) -> dict:
    """懒派生图片解密密钥（aes_key/xor_key），进程内只算一次（约数秒）。"""
    if ctx["img_keys"] is not None:
        return ctx["img_keys"]
    ctx["img_keys"] = {}
    msg_dir = ctx["msg_dir"]
    if not msg_dir:
        return ctx["img_keys"]
    import image_decrypt  # noqa: E402（wechat/ 已加入 sys.path）
    dats = sorted(glob.glob(os.path.join(msg_dir, "**", "*.dat"), recursive=True))
    if not dats:
        return ctx["img_keys"]
    keys = image_decrypt.derive_image_keys(ctx["acc"], dats[:600])
    ctx["img_keys"] = {"aes_key": keys.get("aes_key"),
                       "xor_key": keys.get("xor_key")}
    return ctx["img_keys"]


def _file_index(ctx: dict) -> dict[str, list[str]]:
    """源文件索引：clean(文件名) → 绝对路径列表（供 /api/file 反查）。"""
    if ctx["file_index"] is not None:
        return ctx["file_index"]
    from analyze import wechat_adapter
    idx: dict[str, list[str]] = {}
    msg_dir = ctx["msg_dir"]
    if msg_dir:
        froot = os.path.join(msg_dir, "file")
        if os.path.isdir(froot):
            for root, _dirs, files in os.walk(froot):
                for f in files:
                    clean = wechat_adapter._clean_filename(f)
                    if clean:
                        idx.setdefault(clean, []).append(os.path.join(root, f))
    ctx["file_index"] = idx
    return idx


class Handler(BaseHTTPRequestHandler):
    server_version = "WeChatForensics/1.1"   # 账号列表改为按请求实时扫描

    def log_message(self, *args):  # 静默，避免刷控制台
        pass

    # ---- 基础输出 ----
    def _send(self, code: int, body, ctype: str = "application/json; charset=utf-8",
              headers: dict | None = None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _serve_range(self, path: str, ctype: str):
        """带 Range 支持的文件流式返回（供 <video> 拖进度）。"""
        size = os.path.getsize(path)
        rng = self.headers.get("Range")
        if not rng:
            with open(path, "rb") as f:
                data = f.read()
            self._send(200, data, ctype, {"Accept-Ranges": "bytes"})
            return
        m = re.match(r"bytes=(\d*)-(\d*)$", rng.strip())
        if not m:
            self._send(416, b"", "text/plain")
            return
        start_s, end_s = m.group(1), m.group(2)
        if start_s == "":
            n = int(end_s) if end_s else 0
            start = max(0, size - n)
            end = size - 1
        else:
            start = int(start_s)
            end = int(end_s) if end_s else size - 1
        end = min(end, size - 1)
        if start > end or start >= size:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        with open(path, "rb") as f:
            f.seek(start)
            data = f.read(end - start + 1)
        self.send_response(206)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _serve_file(self, name: str, ctype: str):
        p = os.path.join(STATIC_DIR, name)
        if not os.path.isfile(p):
            self._json({"error": "static missing"}, 404)
            return
        with open(p, "rb") as f:
            self._send(200, f.read(), ctype)

    def _accounts(self) -> list[dict]:
        return current_accounts()

    def _account(self, q: dict) -> dict | None:
        owner = (q.get("account") or [None])[0]
        accts = self._accounts()
        if owner:
            for a in accts:
                if a["owner"] == owner:
                    return a
            clean = _clean_wxid(owner)
            for a in accts:
                if _clean_wxid(a["owner"]) == clean:
                    return a
            return None
        return accts[0] if accts else None

    def _open_db(self, a: dict) -> sqlite3.Connection:
        return sqlite3.connect(_ro_uri(a["db"]), uri=True)

    def _str(self, q: dict, key: str, default: str = "") -> str:
        v = q.get(key)
        return (v[0] if v else default)

    def _int(self, q: dict, key: str, default: int) -> int:
        try:
            return int(self._str(q, key, str(default)))
        except ValueError:
            return default

    # ---- 路由 ----
    def do_GET(self):
        u = urlparse(self.path)
        path = u.path
        q = parse_qs(u.query)
        try:
            if path in ("/", "/chat"):
                self._serve_file("chat.html", "text/html; charset=utf-8")
            elif path == "/chat.js":
                self._serve_file("chat.js", "application/javascript; charset=utf-8")
            elif path == "/api/accounts":
                self._api_accounts()
            elif path == "/api/refresh":
                self._api_accounts(force=True)
            elif path == "/api/shutdown":
                self._api_shutdown()
            elif path == "/api/sessions":
                self._api_sessions(q)
            elif path == "/api/session":
                self._api_session(q)
            elif path == "/api/messages":
                self._api_messages(q)
            elif path == "/api/search":
                self._api_search(q)
            elif path == "/api/media":
                self._api_media(q)
            elif path == "/api/avatar":
                self._api_avatar(q)
            elif path == "/api/image":
                self._api_image(q)
            elif path == "/api/video":
                self._api_video(q)
            elif path == "/api/file":
                self._api_file(q)
            elif path == "/api/transfers":
                self._api_transfers(q)
            elif path == "/api/transfers.csv":
                self._api_transfers_csv(q)
            elif path == "/api/pay":
                self._api_pay(q)
            elif path == "/api/open_report":
                self._api_open_report(q)
            else:
                self._json({"error": "not found"}, 404)
        except Exception as e:  # noqa: BLE001
            self._json({"error": str(e)}, 500)

    do_POST = do_GET   # 只读接口：POST 与 GET 同样处理（/api/shutdown 用得上）

    # ---- API ----
    def _api_accounts(self, force: bool = False):
        accts = current_accounts(force=force)
        port = self.server.server_address[1] if self.server else None
        self._json({"accounts": [
            {"owner": a["owner"], "msg_count": a["msg_count"],
             "report": a["report"], "dir": a["dir"]}
            for a in accts
        ], "pid": os.getpid(), "port": port,
            "reports_dir": REPORTS_DIR,
            "scanned_at": time.strftime("%Y-%m-%d %H:%M:%S")})

    def _api_shutdown(self):
        """让本进程退出（供新版本接管端口；旧进程不会被误杀）。"""
        port = self.server.server_address[1] if self.server else None
        self._json({"ok": True, "pid": os.getpid(), "port": port})
        threading.Thread(target=self.server.shutdown, daemon=True).start()

    def _api_sessions(self, q: dict):
        a = self._account(q)
        if not a:
            self._json({"sessions": []})
            return
        c = self._open_db(a)
        rows = c.execute(
            "SELECT s.username, s.msg_count, s.last_msg_time, s.summary, "
            "       ct.nickname, ct.remark, ct.alias, ct.kind "
            "FROM sessions s LEFT JOIN contacts ct ON ct.username = s.username "
            "ORDER BY COALESCE(s.last_msg_time, 0) DESC"
        ).fetchall()
        sessions = []
        for u, cnt, last, summary, nick, remark, alias, kind in rows:
            pv = c.execute(
                "SELECT content, type, subtype, is_out FROM messages "
                "WHERE session_username=? ORDER BY create_time DESC, rowid DESC LIMIT 1",
                (u,),
            ).fetchone()
            sessions.append({
                "username": u,
                "name": types.short_name(u, nick or "", remark or ""),
                "kind": kind or "person",
                "msg_count": cnt or 0,
                "last_time": last,
                "preview": _type_label(pv[0] or "", pv[1] or 0, pv[2] or 0) if pv else (summary or ""),
                "preview_out": bool(pv[3]) if pv else False,
            })
        c.close()
        self._json({"sessions": sessions})

    def _api_session(self, q: dict):
        a = self._account(q)
        session = self._str(q, "session")
        if not a or not session:
            self._json({}, 404)
            return
        c = self._open_db(a)
        row = c.execute(
            "SELECT s.username, s.msg_count, s.last_msg_time, ct.nickname, ct.remark, ct.alias, ct.kind "
            "FROM sessions s LEFT JOIN contacts ct ON ct.username = s.username "
            "WHERE s.username=?", (session,),
        ).fetchone()
        c.close()
        if not row:
            self._json({}, 404)
            return
        self._json({"username": row[0], "name": types.short_name(row[0], row[3] or "", row[4] or ""),
                    "kind": row[6] or "person", "msg_count": row[1] or 0, "last_time": row[2]})

    def _api_messages(self, q: dict):
        a = self._account(q)
        session = self._str(q, "session")
        if not a or not session:
            self._json({"messages": [], "has_more": False})
            return
        limit = max(1, min(self._int(q, "limit", 60), 200))
        c = self._open_db(a)
        sql = ("SELECT m.rowid, m.local_id, m.sender_username, m.type, m.subtype, "
               "m.create_time, m.content, m.is_out, m.media_md5, m.media_name, "
               "ct.nickname, ct.remark, ct.alias "
               "FROM messages m LEFT JOIN contacts ct ON ct.username = m.sender_username "
               "WHERE m.session_username = ?")
        params: list = [session]
        before_ts = q.get("before_ts")
        before_rid = q.get("before_rowid")
        if before_ts and before_rid:
            ts = int(before_ts[0])
            sql += " AND (m.create_time < ? OR (m.create_time = ? AND m.rowid < ?))"
            params += [ts, ts, int(before_rid[0])]
        sql += " ORDER BY m.create_time DESC, m.rowid DESC LIMIT ?"
        params.append(limit)
        rows = c.execute(sql, params).fetchall()
        c.close()
        msgs = []
        for rid, lid, sender, typ, sub, t, content, is_out, mmd5, mname, \
                nick, remark, alias in rows:
            msgs.append({
                "id": rid, "local_id": lid,
                "sender": sender or "",
                "sender_name": types.short_name(sender or "", nick or "", remark or ""),
                "type": typ or 0, "subtype": sub or 0,
                "time": t or 0, "content": content or "",
                "out": bool(is_out),
                "media_md5": mmd5 or "",
                "media_name": mname or "",
            })
        msgs.reverse()  # 旧 → 新
        self._json({"messages": msgs, "has_more": len(rows) >= limit})

    def _api_search(self, q: dict):
        a = self._account(q)
        kw = self._str(q, "q")
        if not a or not kw:
            self._json({"results": [], "count": 0})
            return
        limit = max(1, min(self._int(q, "limit", 200), 500))
        like = "%" + kw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        c = self._open_db(a)
        rows = c.execute(
            "SELECT m.rowid, m.session_username, m.sender_username, m.type, m.subtype, "
            "m.create_time, m.content, m.is_out, "
            "ct.nickname, ct.remark, ct.alias, cs.nickname, cs.remark, cs.alias "
            "FROM messages m "
            "LEFT JOIN contacts ct ON ct.username = m.session_username "
            "LEFT JOIN contacts cs ON cs.username = m.sender_username "
            "WHERE m.content LIKE ? ESCAPE '\\' "
            "ORDER BY m.create_time DESC LIMIT ?",
            (like, limit),
        ).fetchall()
        c.close()
        results = []
        for rid, sess, sender, typ, sub, t, content, is_out, \
                snick, sremark, salias, cnick, cremark, calias in rows:
            results.append({
                "id": rid, "session": sess,
                "session_name": types.short_name(sess, snick or "", sremark or ""),
                "sender": sender or "",
                "sender_name": types.short_name(sender or "", cnick or "", cremark or ""),
                "type": typ or 0, "subtype": sub or 0, "time": t or 0,
                "content": content or "", "out": bool(is_out),
            })
        self._json({"results": results, "count": len(results)})

    def _api_media(self, q: dict):
        a = self._account(q)
        session = self._str(q, "session")
        kind = self._str(q, "type", "image")
        if not a or not session:
            self._json({"items": []})
            return
        cond = {
            "image": "m.type = 3",
            "video": "m.type = 43",
            "voice": "m.type = 34",
            "file": "m.type = 49 AND m.subtype = 6",
            "money": "m.type = 49 AND m.subtype IN (2000,2001,2003)",
            "link": "m.type = 49 AND m.subtype IN (5,8,33,36,51)",
        }.get(kind)
        if not cond:
            self._json({"items": []})
            return
        limit = max(1, min(self._int(q, "limit", 500), 1000))
        c = self._open_db(a)
        rows = c.execute(
            f"SELECT m.rowid, m.type, m.subtype, m.create_time, m.content, m.is_out "
            f"FROM messages m WHERE m.session_username = ? AND {cond} "
            f"ORDER BY m.create_time DESC LIMIT ?",
            (session, limit),
        ).fetchall()
        c.close()
        items = [{"id": r[0], "type": r[1], "subtype": r[2], "time": r[3],
                  "content": r[4] or "", "out": bool(r[5])} for r in rows]
        self._json({"items": items})

    # ---- 媒体本体 / 转账 ----
    def _api_avatar(self, q: dict):
        a = self._account(q)
        username = self._str(q, "username")
        if not a or not username:
            self._send(404, b"", "text/plain")
            return
        ctx = _media_ctx(a["owner"])
        db = os.path.join(ctx["dec_dir"], "head_image", "head_image.db") if ctx else ""
        if not db or not os.path.isfile(db):
            self._send(404, b"", "text/plain")
            return
        c = sqlite3.connect(_ro_uri(db), uri=True)
        try:
            row = c.execute("SELECT image_buffer FROM head_image WHERE username=?",
                            (username,)).fetchone()
        except sqlite3.OperationalError:
            row = None
        c.close()
        if not row or not isinstance(row[0], (bytes, bytearray)) or not row[0]:
            self._send(404, b"", "text/plain")
            return
        self._send(200, row[0], _image_ctype(row[0]))

    def _api_image(self, q: dict):
        a = self._account(q)
        md5 = self._str(q, "md5").lower()
        full = self._str(q, "full") == "1"  # 查看器点开时取原图（非 _t 缩略）
        if not a or not _MD5_RE.match(md5):
            self._send(404, b"", "text/plain")
            return
        ctx = _media_ctx(a["owner"])
        if not ctx:
            self._send(404, b"", "text/plain")
            return
        # 1) 已解密缓存（images/）：缩略优先，full 时原图优先
        if full:
            cache_pats = (f"**/{md5}.*", f"**/{md5}_t.*")
        else:
            cache_pats = (f"**/{md5}_t.*", f"**/{md5}.*")
        for pattern in cache_pats:
            hits = glob.glob(os.path.join(ctx["dec_dir"], "images", pattern),
                             recursive=True)
            if hits:
                with open(hits[0], "rb") as f:
                    data = f.read()
                self._send(200, data, _image_ctype(data))
                return
        # 2) 懒解密：源 .dat
        msg_dir = ctx["msg_dir"]
        if not msg_dir:
            self._send(404, b"", "text/plain")
            return
        dat = None
        dat_pats = (f"**/{md5}.dat", f"**/{md5}_t.dat") if full \
            else (f"**/{md5}_t.dat", f"**/{md5}.dat")
        for pattern in dat_pats:
            hits = glob.glob(os.path.join(msg_dir, "attach", pattern), recursive=True)
            if hits:
                dat = hits[0]
                break
        if not dat:
            self._send(404, b"", "text/plain")
            return
        keys = _image_keys(ctx)
        if not keys or not keys.get("aes_key"):
            self._send(404, b"", "text/plain")
            return
        import image_decrypt  # noqa: E402
        with open(dat, "rb") as f:
            raw = f.read()
        plain, fmt = image_decrypt.decrypt_dat(raw, keys["aes_key"], keys["xor_key"])
        if plain is None:
            self._send(404, b"", "text/plain")
            return
        # 写回 images/ 缓存（与 media_export 布局一致：images/attach/...）
        rel = os.path.relpath(dat, msg_dir)
        stem = rel[:-4] if rel.endswith(".dat") else rel
        outp = os.path.join(ctx["dec_dir"], "images", stem + "." + (fmt or "bin"))
        try:
            os.makedirs(os.path.dirname(outp), exist_ok=True)
            with open(outp, "wb") as f:
                f.write(plain)
        except OSError:
            pass
        self._send(200, plain, _image_ctype(plain))

    def _api_video(self, q: dict):
        a = self._account(q)
        md5 = self._str(q, "md5").lower()
        if not a or not _MD5_RE.match(md5):
            self._send(404, b"", "text/plain")
            return
        ctx = _media_ctx(a["owner"])
        msg_dir = ctx["msg_dir"] if ctx else None
        if not msg_dir:
            self._send(404, b"", "text/plain")
            return
        hits = glob.glob(os.path.join(msg_dir, "video", "**", f"{md5}.mp4"),
                         recursive=True)
        if not hits:
            self._send(404, b"", "text/plain")
            return
        self._serve_range(hits[0], "video/mp4")

    def _api_file(self, q: dict):
        a = self._account(q)
        name = self._str(q, "name")
        if not a or not name:
            self._send(404, b"", "text/plain")
            return
        ctx = _media_ctx(a["owner"])
        if not ctx:
            self._send(404, b"", "text/plain")
            return
        idx = _file_index(ctx)
        paths = idx.get(name)
        if not paths:
            for k, v in idx.items():
                if k.lower() == name.lower():
                    paths = v
                    break
        if not paths:
            self._send(404, b"", "text/plain")
            return
        with open(paths[0], "rb") as f:
            data = f.read()
        self._send(200, data, "application/octet-stream",
                   {"Content-Disposition":
                    f"attachment; filename*=UTF-8''{quote(name)}"})

    def _api_transfers(self, q: dict):
        a = self._account(q)
        empty = {"transfers": [], "summary": {}}
        if not a:
            self._json(empty)
            return
        tj = os.path.join(os.path.dirname(a["db"]), "transfers.json")
        if not os.path.isfile(tj):
            self._json(empty)
            return
        try:
            with open(tj, encoding="utf-8") as f:
                obj = json.load(f)
        except Exception:
            self._json(empty)
            return
        self._json({"transfers": obj.get("transfers", []),
                    "summary": obj.get("summary", {})})

    def _api_transfers_csv(self, q: dict):
        a = self._account(q)
        if not a:
            self._send(404, b"", "text/plain")
            return
        csv_path = os.path.join(os.path.dirname(a["db"]), "transfers.csv")
        if not os.path.isfile(csv_path):
            self._send(404, b"", "text/plain")
            return
        with open(csv_path, "rb") as f:
            data = f.read()
        self._send(200, data, "text/csv; charset=utf-8",
                   {"Content-Disposition": "attachment; filename=\"transfers.csv\""})

    def _api_pay(self, q: dict):
        a = self._account(q)
        empty = {"red_envelopes": [], "transfer_details": [], "group_pays": [],
                 "summary": {}}
        if not a:
            self._json(empty)
            return
        pj = os.path.join(os.path.dirname(a["db"]), "pay.json")
        if not os.path.isfile(pj):
            self._json(empty)
            return
        try:
            with open(pj, encoding="utf-8") as f:
                obj = json.load(f)
        except Exception:
            self._json(empty)
            return
        self._json({"red_envelopes": obj.get("red_envelopes", []),
                    "transfer_details": obj.get("transfer_details", []),
                    "group_pays": obj.get("group_pays", []),
                    "summary": obj.get("summary", {})})

    def _api_open_report(self, q: dict):
        a = self._account(q)
        if a and a["report"]:
            webbrowser.open("file:///" + a["report"].replace("\\", "/"))
            self._json({"ok": True})
        else:
            self._json({"ok": False, "error": "no report"}, 404)


def _probe(port: int, path: str = "/api/accounts", timeout: float = 0.8):
    """探测某端口上是否已有本工具的服务；是则返回它的 /api/accounts 应答。"""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}",
                                    timeout=timeout) as r:
            if r.status != 200:
                return None
            return json.loads(r.read().decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None


def _ask_exit(port: int) -> bool:
    """请端口上已在运行的本工具实例退出（新版有 /api/shutdown，旧版没有）。"""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/shutdown",
                                    timeout=1.5) as r:
            return r.status == 200 and b'"ok"' in r.read(200)
    except Exception:  # noqa: BLE001
        return False


class ChatServer(ThreadingHTTPServer):
    """独占端口的服务。

    Windows 上 SO_REUSEADDR 允许多个进程绑同一端口，旧查看器会继续接单，
    浏览器于是永远看到它启动那一刻的账号快照（新账号怎么跑都不出现）。
    这里改用 SO_EXCLUSIVEADDRUSE：端口被占时 bind 直接失败，
    由 main() 去接管旧实例或换端口，绝不悄悄变成第二个监听者。
    """

    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            try:
                self.socket.setsockopt(socket.SOL_SOCKET,
                                       socket.SO_EXCLUSIVEADDRUSE, 1)
            except OSError:
                pass
        super().server_bind()


def _bind(port: int, handler) -> ChatServer | None:
    try:
        return ChatServer(("127.0.0.1", port), handler)
    except OSError:
        return None


def _chat_url(port: int, account: str | None) -> str:
    url = f"http://127.0.0.1:{port}/chat"
    if account:
        url += "?account=" + quote(account)
    return url


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="仿真微信聊天查看服务")
    ap.add_argument("--account", default=None, help="目标账号 wxid（默认最新分析）")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    ap.add_argument("--no-replace", action="store_true",
                    help="端口被旧实例占用时不请求它退出，直接换一个新端口")
    args = ap.parse_args(argv)

    accts = current_accounts(force=True)
    if not accts:
        print("未找到 reports/*/analysis.db，请先运行「一键全流程」或「仅分析」。",
              file=sys.stderr)
        return 1
    if args.account and not any(a["owner"] == args.account for a in accts):
        near = [a["owner"] for a in accts
                if _clean_wxid(a["owner"]) == _clean_wxid(args.account)]
        print(f"[提示] {args.account} 与报告里的账号名不完全一致，当前报告账号："
              f"{[a['owner'] for a in accts]}"
              + (f"；按 {near[0]} 打开" if near else ""), file=sys.stderr)
        if near:
            args.account = near[0]

    port, srv, note = args.port, _bind(args.port, Handler), ""
    if srv is None:
        old = _probe(port)
        if old is not None:
            if not args.no_replace and _ask_exit(port):
                for _ in range(50):      # 最多等 5 秒让旧进程释放端口
                    time.sleep(0.1)
                    srv = _bind(port, Handler)
                    if srv is not None:
                        note = f"已接管端口 {port}（旧查看器已退出）。"
                        break
            else:
                print(f"[提示] 端口 {port} 上有个旧查看器（1.0.5 及更早不支持接管），"
                      f"它只会显示它启动时的账号快照；建议结束残留的 python.exe。"
                      f"本次改用新端口。", file=sys.stderr)
        if srv is None:
            for cand in range(port + 1, port + 21):
                srv = _bind(cand, Handler)
                if srv is not None:
                    note = f"端口 {args.port} 被占用，已改用 {cand}。"
                    port = cand
                    break
        if srv is None:
            print(f"端口 {args.port} 及其后 20 个端口都被占用，无法启动。",
                  file=sys.stderr)
            return 1

    url = _chat_url(port, args.account)
    if note:
        print(note)
    print(f"聊天查看服务已启动：{url}")
    print("账号 %d 个：%s" % (len(accts), "、".join(
        f"{a['owner']}({a['msg_count']}条)" for a in accts)))
    print("关闭此窗口（Ctrl+C）即停止服务；reports/ 有新分析时页面会自动刷新账号列表。")
    if not args.no_open:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            srv.server_close()
        except Exception:  # noqa: BLE001
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
