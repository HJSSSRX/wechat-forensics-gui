# -*- coding: utf-8 -*-
"""微信解密数据 → 归一化 analysis.db + context.md。

输入：decrypted/wechat（含 message_*.db / contact.db / session.db）
输出：analysis.db（meta / contacts / sessions / messages 表）+ context.md

关键映射（WeChat 4.1.13 实测）：
  - 表名 Msg_<hash> 的 hash = md5(username)
  - real_sender_id = 本库 Name2Id 的 rowid
  - local_type 为 64 位：type=低32位, subtype=高32位

概览口径（写入 meta 表，供 stats/报告精确取数）：
  - contact_count  通讯录（contact 表）
  - stranger_count 陌生联系人（stranger 表）
  - group_count    群聊（@chatroom）
  - official_count 公众号（@openim/@kefu）
  - session_count  会话记录（SessionTable，含空会话）
"""
from __future__ import annotations

import glob
import hashlib
import html
import os
import re
import sqlite3

from . import types

CONTENT_MAX = 4000  # 单条消息正文/XML 截断长度，避免 analysis.db 过大


def _kind_of(username: str) -> str:
    if username.endswith("@chatroom"):
        return "group"
    if username.endswith("@openim") or username.endswith("@kefu.openim"):
        return "official"
    if username in ("filehelper", "weixin", "medianote", "qqmail", "tmessage"):
        return "system"
    return "person"


def _mask(username: str, kind: str) -> str:
    """脱敏：一致地把 username 映射为稳定假名，保留类别可读性。"""
    prefix = {"group": "G", "official": "O", "system": "S"}.get(kind, "P")
    return f"{prefix}{hashlib.md5(username.encode('utf-8')).hexdigest()[:8]}"


def _zstd_decompress(data) -> bytes | None:
    """微信 4.x 把应用消息正文用 zstd 压缩（magic 28 B5 2F FD）；解压失败返回 None。"""
    if not isinstance(data, (bytes, bytearray)) or len(data) < 8:
        return None
    if bytes(data[:4]) != b"\x28\xb5\x2f\xfd":
        return None
    try:
        import zstandard as zstd
        return zstd.ZstdDecompressor().decompress(data, max_output_size=200_000)
    except Exception:
        return None


def _parse_appxml(xml_text) -> str | None:
    """解析 type=49 应用消息的 XML 信封，提取标题/链接/摘要，拼成可读文本。"""
    s = xml_text
    if isinstance(s, bytes):
        s = s.decode("utf-8", errors="replace")
    if not s or "<" not in s:
        return None

    def _grab(tag: str) -> str | None:
        m = re.search(rf"<{tag}[^>]*>(.*?)</{tag}>", s, re.S | re.I)
        if not m:
            return None
        v = m.group(1).strip()
        v = re.sub(r"^<!\[CDATA\[|\]\]>$", "", v)
        v = html.unescape(v).strip()
        return v or None

    title = (_grab("title") or "")[:200]
    url = (_grab("url") or "")[:120]
    des = (_grab("des") or _grab("desc") or "")[:120]
    parts = [p for p in (title, url, des) if p and p.strip().lower() != "null"]
    return " ｜ ".join(parts) if parts else None


def _parse_cardxml(xml_text) -> str | None:
    """解析 type=42 名片 XML，提取昵称/微信号（如 `<msg nickname="Ke" username="...">`）。"""
    s = xml_text
    if isinstance(s, bytes):
        s = s.decode("utf-8", errors="replace")
    if not s or "<" not in s:
        return None
    m = re.search(r'<msg\b[^>]*\bnickname="([^"]*)"', s, re.I)
    nick = html.unescape(m.group(1)).strip() if m else None
    u = re.search(r'<msg\b[^>]*\busername="([^"]*)"', s, re.I)
    user = u.group(1) if u else None
    if nick:
        return f"名片：{nick}" + (f"（{user}）" if user else "")
    return None


def _pid_md5(pid) -> str | None:
    """从 packed_info_data 取图片/视频的 32 位 hex MD5。"""
    if not isinstance(pid, (bytes, bytearray)):
        return None
    m = re.search(rb"[0-9a-f]{32}", pid)
    return m.group().decode("ascii") if m else None


def _pb_varint(data, pos):
    result = 0
    shift = 0
    while pos < len(data):
        b = data[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7
    return None, pos


def _pb_fields(data):
    """遍历 protobuf 顶层字段，yield (field_no, wire_type, payload)。"""
    pos = 0
    while pos < len(data):
        key, pos = _pb_varint(data, pos)
        if key is None:
            return
        field, wt = key >> 3, key & 7
        if wt == 0:
            _, pos = _pb_varint(data, pos)
        elif wt == 2:
            ln, pos = _pb_varint(data, pos)
            if ln is None or pos + ln > len(data):
                return
            yield field, wt, data[pos:pos + ln]
            pos += ln
        elif wt == 5:
            pos += 4
        elif wt == 1:
            pos += 8
        else:
            return


def _clean_filename(s: str) -> str:
    """去 WeChat 内部文件名前缀（md5_seq_m_）与扩展名前去重尾巴（(n)/^(n)/^/空格链）及尾控制字符。"""
    s = re.sub(r"[\x00-\x1f]+$", "", s).strip()
    s = re.sub(r"^[0-9a-f]{8,}_\d+_m_\d+", "", s)
    # 扩展名前的去重尾巴：由 (数字)、^、空格组成的连续串（"xxx(2) ^(1).pdf" → "xxx.pdf"）
    s = re.sub(r"(?:[\s\^]|\(\d+\))+(?=\.[A-Za-z0-9]{1,6}$)", "", s)
    return s.strip()


def _pid_filename(pid) -> str | None:
    """从 packed_info_data（protobuf）取文件存储名：字段 7 → 1 → 2 的 UTF-8 串。"""
    if not isinstance(pid, (bytes, bytearray)):
        return None
    for f, wt, payload in _pb_fields(pid):
        if f == 7 and wt == 2:
            for f2, wt2, p2 in _pb_fields(payload):
                if f2 == 1 and wt2 == 2:
                    for f3, wt3, p3 in _pb_fields(p2):
                        if f3 == 2 and wt3 == 2:
                            try:
                                s = p3.decode("utf-8", "replace").strip("\x00 \t")
                            except Exception:
                                s = None
                            if s and "." in s and len(s) <= 200:
                                return s
    return None


def _voice_length_ms(message_content) -> int | None:
    """从语音消息 XML 取 voicelength（毫秒）。message_content 可能是 zstd 压缩 BLOB。"""
    raw = message_content
    if isinstance(raw, (bytes, bytearray)):
        raw = _zstd_decompress(raw) or raw
        try:
            raw = raw.decode("utf-8", "replace")
        except Exception:
            return None
    if not isinstance(raw, str):
        return None
    m = re.search(r'voicelength="(\d+)"', raw)
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            return None
    return None


def _extract_content(local_type: int, message_content, compress_content,
                     packed_info_data=None) -> str | None:
    """取可读正文：文本取 message_content，app(49) 解压并解析 XML 信封，名片解析昵称，
    图片/视频/文件/语音给 [附件] 标签。"""
    typ, sub = types.decode_local_type(local_type)
    if typ == 3:
        md5 = _pid_md5(packed_info_data)
        return f"[图片] {md5}" if md5 else "[图片]"
    if typ == 43:
        md5 = _pid_md5(packed_info_data)
        return f"[视频] {md5}" if md5 else "[视频]"
    if typ == 49 and sub == 6:
        fn = _pid_filename(packed_info_data)
        return f"[文件] {_clean_filename(fn)}" if fn else "[文件]"
    if typ == 34:
        ms = _voice_length_ms(message_content)
        return f"[语音] {ms}ms" if ms else "[语音]"
    if typ in (1, 37, 40, 42, 51, 10000, 10002):
        s = message_content or ""
    elif typ == 49:
        s = compress_content or message_content or ""
    else:
        return None
    # 微信 4.x 正文可能是 zstd 压缩的 BLOB（magic 28 B5 2F FD），先解压
    if isinstance(s, (bytes, bytearray)):
        s = _zstd_decompress(s) or s
    if typ == 49:
        s = _parse_appxml(s) or types.SUBTYPE_49.get(sub, "") or ""
    elif typ == 42:
        s = _parse_cardxml(s) or s
    # 剩余 bytes（明文文本信封）按 UTF-8 解码，避免 bytes 漏进 summary.json 报错
    if isinstance(s, bytes):
        s = s.decode("utf-8", errors="replace")
    s = (s or "").strip()
    if not s:
        return None
    return s[:CONTENT_MAX]


def normalize(input_dir: str, analysis_db: str, owner: str | None = None,
              redact: bool = False) -> dict:
    """执行归一化，返回元信息（含自动探测的 owner）。"""
    msg_dbs = sorted(
        f for f in glob.glob(os.path.join(input_dir, "message", "message_*.db"))
        if not os.path.basename(f).startswith(("message_fts", "message_resource"))
    )
    contact_db = os.path.join(input_dir, "contact", "contact.db")
    session_db = os.path.join(input_dir, "session", "session.db")

    # ---- 1. 联系人信息 + 源计数 ----
    contact_info: dict[str, dict] = {}
    src = {"contact": 0, "stranger": 0, "group": 0, "official": 0}
    if os.path.exists(contact_db):
        c = sqlite3.connect(contact_db)
        for table, key in (("contact", "contact"), ("stranger", "stranger")):
            try:
                rows = list(c.execute(
                    f"SELECT username, remark, nick_name, alias FROM {table}"
                ))
                src[key] = len([r for r in rows if r[0]])
                for u, remark, nick, alias in rows:
                    if not u:
                        continue
                    contact_info.setdefault(u, {}).update(
                        {"remark": remark, "nickname": nick, "alias": alias})
            except sqlite3.OperationalError:
                continue
        try:
            src["group"] = c.execute(
                "SELECT COUNT(*) FROM contact WHERE username LIKE '%@chatroom'"
            ).fetchone()[0]
            src["official"] = c.execute(
                "SELECT COUNT(*) FROM contact WHERE username LIKE '%@openim' "
                "OR username LIKE '%@kefu.openim'"
            ).fetchone()[0]
        except sqlite3.OperationalError:
            pass
        c.close()

    # ---- 2. 各 message 库的 Name2Id（rowid→username），并探测 self ----
    id_maps: dict[str, dict[int, str]] = {}
    self_username = owner
    for db in msg_dbs:
        c = sqlite3.connect(db)
        try:
            m = {rid: u for rid, u in c.execute("SELECT rowid, user_name FROM Name2Id")}
        except sqlite3.OperationalError:
            m = {}  # 空账号/无消息库没有 Name2Id 表，跳过
        id_maps[db] = m
        if self_username is None and 1 in m:
            self_username = m[1]
        c.close()

    # 全体 username 集合（用于 hash→username 反查）
    all_usernames = set(contact_info.keys())
    for m in id_maps.values():
        all_usernames.update(m.values())
    hash_to_username = {hashlib.md5(u.encode("utf-8")).hexdigest(): u
                        for u in all_usernames}

    # ---- 3. SessionTable（会话全集，含空会话）----
    session_summaries: dict[str, str] = {}
    session_count = 0
    if os.path.exists(session_db):
        s = sqlite3.connect(session_db)
        try:
            for u, summary in s.execute("SELECT username, summary FROM SessionTable"):
                session_summaries[u] = summary or ""
            session_count = len(session_summaries)
        except sqlite3.OperationalError:
            pass
        s.close()

    # ---- 4. 打开/创建 analysis.db ----
    os.makedirs(os.path.dirname(analysis_db), exist_ok=True)
    if os.path.exists(analysis_db):
        os.remove(analysis_db)
    out = sqlite3.connect(analysis_db)
    out.executescript(
        """
        CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE contacts(
            username TEXT PRIMARY KEY, source TEXT, nickname TEXT,
            remark TEXT, alias TEXT, kind TEXT
        );
        CREATE TABLE sessions(
            username TEXT PRIMARY KEY, msg_count INTEGER,
            last_msg_time INTEGER, summary TEXT
        );
        CREATE TABLE messages(
            local_id INTEGER, session_username TEXT, sender_username TEXT,
            type INTEGER, subtype INTEGER, create_time INTEGER,
            content TEXT, is_out INTEGER, media_md5 TEXT, media_name TEXT
        );
        CREATE INDEX idx_msg_session ON messages(session_username);
        CREATE INDEX idx_msg_sender ON messages(sender_username);
        CREATE INDEX idx_msg_time ON messages(create_time);
        """
    )

    # ---- 5. 遍历 message 库，抽取消息 ----
    msg_count = 0
    session_stats: dict[str, dict] = {}  # username -> {count, last}
    sender_seen: set[str] = set()
    session_seen: set[str] = set()

    for db in msg_dbs:
        c = sqlite3.connect(db)
        id_map = id_maps[db]
        tables = [t[0] for t in c.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%'"
        )]
        for t in tables:
            h = t[4:]
            session_u = hash_to_username.get(h, h)
            session_seen.add(session_u)
            rows = []
            for local_id, real_sender_id, local_type, create_time, mc, cc, pid in c.execute(
                f'SELECT local_id, real_sender_id, local_type, create_time, '
                f'message_content, compress_content, packed_info_data FROM "{t}"'
            ):
                sender = id_map.get(real_sender_id) or None  # '' → None（匿名/系统发送者）
                typ, sub = types.decode_local_type(local_type)
                content = _extract_content(local_type, mc, cc, pid)
                # 图片/视频落 md5、文件落 clean 文件名，供聊天查看器按列定位媒体本体
                media_md5 = _pid_md5(pid) if typ in (3, 43) else None
                _fn = _pid_filename(pid) if typ == 49 and sub == 6 else None
                media_name = _clean_filename(_fn) if _fn else None
                is_out = 1 if (sender == self_username) else 0
                rows.append((local_id, session_u, sender, typ, sub,
                             create_time, content, is_out, media_md5, media_name))
                msg_count += 1
                st = session_stats.setdefault(session_u, {"count": 0, "last": 0})
                st["count"] += 1
                if create_time and create_time > st["last"]:
                    st["last"] = create_time
                if sender:
                    sender_seen.add(sender)
            out.executemany(
                "INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?,?)", rows
            )
        c.close()

    # ---- 6. 写 contacts（全集：通讯录 + 陌生 + 会话 + 发送者，供解析/关系网）----
    for u in all_usernames | session_seen | sender_seen:
        if not u:
            continue
        info = contact_info.get(u, {})
        kind = _kind_of(u)
        if redact and u != self_username:
            username = _mask(u, kind)
            nickname = remark = alias = ""
        else:
            username = u
            nickname = info.get("nickname", "")
            remark = info.get("remark", "")
            alias = info.get("alias", "")
        out.execute(
            "INSERT OR IGNORE INTO contacts VALUES (?,?,?,?,?,?)",
            (username, "wechat", nickname, remark, alias, kind),
        )

    # ---- 7. 写 sessions（SessionTable 全集 + 消息派生统计）----
    all_sessions = set(session_summaries.keys()) | session_seen
    for u in all_sessions:
        st = session_stats.get(u, {"count": 0, "last": 0})
        if redact and u != self_username:
            su = _mask(u, _kind_of(u))
            summary = ""
        else:
            su = u
            summary = session_summaries.get(u, "")
        out.execute(
            "INSERT INTO sessions VALUES (?,?,?,?)",
            (su, st["count"], st["last"] or None, summary),
        )

    # ---- 8. 写 meta ----
    for k, v in {
        "owner": self_username or "",
        "msg_count": str(msg_count),
        "contact_count": str(src["contact"]),
        "stranger_count": str(src["stranger"]),
        "group_count": str(src["group"]),
        "official_count": str(src["official"]),
        "session_count": str(session_count),
        "session_with_msg_count": str(len(session_seen)),
        "redact": "1" if redact else "0",
    }.items():
        out.execute("INSERT INTO meta VALUES (?,?)", (k, v))

    out.commit()
    out.close()

    return {"owner": self_username, "msg_count": msg_count,
            "msg_dbs": [os.path.basename(x) for x in msg_dbs],
            "redact": redact}
