# -*- coding: utf-8 -*-
"""M1 raw -> restore data snapshot for 微信还原 (WeChat 4.2.1.11).

This module is the *raw* data pipeline.  It reads the decrypted WeChat
databases (message_0 + shards + biz_message_0 + contact + session + general +
media_0 + message_resource) directly and produces a JSON-serialisable snapshot
whose top-level keys are compatible with the M0 ``restore_data.build_snapshot``
output: ``schema / meta / owner / contacts / sessions / messages``.

``analysis.db`` is **not** a data source here.  When ``report_dir`` is given it
is opened read-only only to compare counts (message/session/type counts) in
``meta["validation"]``; no content is taken from it.

Public API::

    build_snapshot(decrypted_dir, report_dir=None, *, cutoff=None,
                   package_id='', package_name='', account_display='') -> dict

Additions over the M0 message rows:

* ``id`` is a string and globally unique (``"<session>|<local_id>"``; a suffix
  is appended only if the raw databases ever collide).
* ``server_id`` is a string (19-digit ids must not be rounded by JS).
* ``sort_seq`` (milliseconds) is the primary message order.
* ``sender_name`` is resolved from contact/remark/nickname.
* ``payload`` is a per-type structured dict (see ``_decode_body``).
* ``resource`` (optional) carries raw ``message_resource`` hints; it is data,
  not a claim that a media file is present.

Media bodies are out of scope for this pipeline: payload fields such as
``file`` / ``thumbFile`` / ``avail`` are ``None`` and must be joined with the
media snapshot index by ``media_md5`` / ``(session, local_id)`` / media_name.

Only read-only, immutable SQLite access is used.  Nothing is written unless the
caller writes the returned dict.
"""
from __future__ import annotations

import hashlib
import html
import re
import sqlite3
import time
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

try:  # zstd is bundled with the workbench runtime; keep the import defensive.
    import zstandard as _zstandard
except Exception:  # pragma: no cover - only hit in a distorted environment
    _zstandard = None

try:
    from . import paths as _paths
except Exception:  # pragma: no cover - allows loading this file standalone
    _paths = None


SCHEMA = "wechat-restore-m1"
WECHAT_BASELINE = getattr(_paths, "BASELINE_WECHAT_VERSION", "4.2.1.11")

_TZ_SHANGHAI = timezone(timedelta(hours=8))
_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
_MAX_ZSTD_OUTPUT = 4 * 1024 * 1024  # observed max is ~28k chars; give plenty of room
_INVALID_XML_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_PREFIX_RE = re.compile(r"^([^\n]{1,120}):\n")
_WS_RE = re.compile(r"\s+")
_CUSTOM_LINK_RE = re.compile(r"<_wc_custom_link_\b[^>]*>(.*?)</_wc_custom_link_>", re.S | re.I)
_TAG_RE = re.compile(r"</?[A-Za-z_][^>]*?>")
_HTML_MARKUP_RE = re.compile(
    r"</?(?:a|img|br|span|div|p|strong|em|font|section|table|tr|td|ul|ol|li)\b", re.I)
_DOLLAR_RE = re.compile(r"\$([^$\n]{1,160})\$")
_VAR_RE = re.compile(r"\$([A-Za-z0-9_]+)\$")
_HEX32_RE = re.compile(rb"[0-9a-fA-F]{32}")
_AMOUNT_RE = re.compile(r"([0-9][0-9,]*(?:\.[0-9]{1,2})?)")

_SYSTEM_IDS = {
    "filehelper", "weixin", "medianote", "qqmail", "tmessage", "notifymessage",
    "floatbottle", "newsapp", "fmessage", "officialaccounts", "notification_messages",
}

_MERGE_KIND = {
    1: "text", 2: "image", 4: "video", 5: "link", 8: "file", 17: "record",
    19: "miniprogram", 22: "channel", 37: "emoji",
}

# Known appmsg subtypes (49).  Unknown subtypes deliberately fall through to a
# generic {rawType,title,desc,url} payload with rawXml retained.
_APP_KNOWN = {4, 5, 6, 8, 17, 19, 33, 36, 51, 53, 57, 62, 63, 87, 92, 2000, 2001}


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def _iso(ts: Any) -> str:
    """Epoch seconds -> Asia/Shanghai datetime string (never local TZ)."""
    if not ts:
        return ""
    try:
        return datetime.fromtimestamp(int(ts), _TZ_SHANGHAI).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, OSError, OverflowError, TypeError):
        return ""


def _now_text() -> str:
    return datetime.now(_TZ_SHANGHAI).strftime("%Y-%m-%d %H:%M:%S")


def _as_int(value: Any, default: int | None = None) -> int | None:
    """Tolerant int conversion; accepts numeric strings like '1080.0'."""
    if value is None:
        return default
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        try:
            return int(value)
        except (ValueError, OverflowError):
            return default
    s = str(value).strip()
    if not s:
        return default
    try:
        if "." in s or "e" in s.lower():
            return int(float(s))
        return int(s)
    except (ValueError, OverflowError):
        return default


def _as_float(value: Any, default: float | None = None) -> float | None:
    if value is None:
        return default
    s = str(value).strip()
    if not s:
        return default
    try:
        return float(s)
    except (ValueError, TypeError):
        return default


def _open_ro(db: str | Path) -> sqlite3.Connection:
    """Open a decrypted DB read-only + immutable (they have no WAL)."""
    p = Path(db)
    conn = sqlite3.connect(f"file:{p.as_posix()}?mode=ro&immutable=1", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _table_names(conn: sqlite3.Connection, like: str = "Msg_%") -> list[str]:
    try:
        return [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE ? ORDER BY name", (like,))]
    except sqlite3.Error:
        return []


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    try:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None
    except sqlite3.Error:
        return False


def _safe_col(row: sqlite3.Row, key: str, default: Any = "") -> Any:
    try:
        value = row[key]
    except (IndexError, KeyError):
        return default
    return default if value is None else value


def _short_name(username: str, nickname: str = "", remark: str = "") -> str:
    label = (remark or nickname or "").strip()
    if not label or label == username:
        return username
    return label


def _kind_of(username: str, local_type: int | None = None, *, biz: bool = False) -> str:
    """Classify a contact/session by username suffix / known system ids.

    * @chatroom -> group
    * known system ids -> system
    * contact.local_type == 5 (企业微信联系人) -> enterprise
    * @openim / @kefu.openim / gh_* / biz_message session -> official
    * otherwise person
    """
    u = username or ""
    if u.endswith("@chatroom"):
        return "group"
    if u in _SYSTEM_IDS:
        return "system"
    if local_type == 5:
        return "enterprise"
    if biz or u.startswith("gh_") or u.endswith("@openim") or u.endswith("@kefu.openim"):
        return "official"
    return "person"


# ---------------------------------------------------------------------------
# text / content decoding
# ---------------------------------------------------------------------------

class _DecodeError(Exception):
    pass


def _decode_content(message_content: Any, compress_content: Any = None) -> tuple[str, str]:
    """Decode message_content (str/bytes/zstd) and return (text, form)."""
    raw = message_content
    if raw is None or (isinstance(raw, (bytes, bytearray, memoryview)) and len(raw) == 0) or raw == "":
        raw = compress_content
    if raw is None:
        return "", "empty"
    if isinstance(raw, memoryview):
        raw = bytes(raw)
    if isinstance(raw, str):
        return raw, "str"
    if not isinstance(raw, (bytes, bytearray)):
        return str(raw), "other"
    data = bytes(raw)
    if data[:4] == _ZSTD_MAGIC:
        if _zstandard is None:
            raise _DecodeError("zstandard module is not available")
        try:
            text = _zstandard.ZstdDecompressor().decompress(data, max_output_size=_MAX_ZSTD_OUTPUT)
        except Exception as exc:  # zstd frame malformed / too large
            raise _DecodeError(f"zstd: {exc}") from exc
        return text.decode("utf-8", "replace"), "zstd"
    return data.decode("utf-8", "replace"), "bytes"


def _strip_prefix(text: str, sender: str, session: str, ctx: "_Ctx") -> tuple[str, str | None]:
    """Remove the serialized ``wxid_xxx:\\n`` / nickname prefix on group rows.

    Only sender/session-derived names and known username shapes are accepted;
    arbitrary user text that happens to start with ``foo:\\n`` is preserved
    (there are 44 such self-sent text messages in the sample dataset).
    """
    m = _PREFIX_RE.match(text or "")
    if not m:
        return text, None
    first = m.group(1)
    candidates = {sender, session}
    for u in (sender, session):
        c = ctx.contacts.get(u)
        if c:
            candidates.update({c.get("name", ""), c.get("nickname", ""), c.get("remark", ""), c.get("alias", "")})
    candidates.discard("")
    ok = (
        first in candidates
        or first in ctx.known_usernames
        or first.startswith(("wxid_", "gh_"))
        or first.endswith(("@chatroom", "@openim", "@kefu.openim", "@app", "@stranger", "@finder"))
    )
    if not ok:
        return text, None
    ctx.stats["prefix_stripped"] += 1
    return text[m.end():], first


def _parse_xml(text: str, ctx: "_Ctx | None" = None) -> ET.Element | None:
    """Parse a message XML envelope; tolerate illegal control characters."""
    s = (text or "").strip()
    if s.startswith("\ufeff"):
        s = s.lstrip("\ufeff")
    try:
        return ET.fromstring(s)
    except (ET.ParseError, ValueError):
        clean = _INVALID_XML_RE.sub("", s)
        if clean != s:
            try:
                root = ET.fromstring(clean)
                if ctx is not None:
                    ctx.stats["xml_control_sanitized"] += 1
                return root
            except (ET.ParseError, ValueError):
                pass
        return None


def _txt(el: ET.Element | None, path: str | None = None) -> str:
    if el is None:
        return ""
    node = el if path is None else el.find(path)
    if node is None or node.text is None:
        return ""
    return str(node.text).strip()


def _node_text(el: ET.Element | None) -> str:
    if el is None:
        return ""
    return "".join(el.itertext()).strip()


def _flat(title: str, url: str, des: str) -> str:
    """M0-compatible flat readable content for app cards: title ｜ url ｜ des."""
    parts = [str(p).strip() for p in (title, url, des) if p and str(p).strip()]
    return " ｜ ".join(parts)


def _maybe_plain_markup(s: str) -> str:
    """Turn a rich-text appmsg field (e.g. 49/5 weapp_text_link title) into text.

    Only runs when real HTML markup (a/img/...) is present, so literal angle
    brackets such as ``<https://...>`` in an ordinary article title survive.
    """
    if not s or "<" not in s or not _HTML_MARKUP_RE.search(s):
        return s
    t = _CUSTOM_LINK_RE.sub(lambda m: m.group(1), s)
    t = _TAG_RE.sub("", t)
    t = html.unescape(t)
    t = re.sub(r"\r\n?", "\n", t)
    t = re.sub(r"[ \t]+\n", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    return t


def _clean_filename(s: str) -> str:
    """Same cleanup as analyze.wechat_adapter._clean_filename (media join key)."""
    s = re.sub(r"[\x00-\x1f]+$", "", s or "").strip()
    s = re.sub(r"^[0-9a-f]{8,}_\d+_m_\d+", "", s)
    s = re.sub(r"(?:[\s\^]|\(\d+\))+(?=\.[A-Za-z0-9]{1,6}$)", "", s)
    return s.strip()


def _pb_fields(data: bytes):
    """Yield (field_no, payload) for top-level protobuf length-delimited fields."""
    pos = 0
    n = len(data)
    while pos < n:
        key = 0
        shift = 0
        while True:
            if pos >= n:
                return
            b = data[pos]
            pos += 1
            key |= (b & 0x7F) << shift
            shift += 7
            if not (b & 0x80):
                break
        field, wt = key >> 3, key & 7
        if wt == 0:
            while pos < n and (data[pos] & 0x80):
                pos += 1
            pos += 1
        elif wt == 2:
            ln = 0
            shift = 0
            while True:
                if pos >= n:
                    return
                b = data[pos]
                pos += 1
                ln |= (b & 0x7F) << shift
                shift += 7
                if not (b & 0x80):
                    break
            if pos + ln > n:
                return
            yield field, data[pos:pos + ln]
            pos += ln
        elif wt == 5:
            pos += 4
        elif wt == 1:
            pos += 8
        else:
            return


def _pid_md5(pid: Any) -> str:
    """Image/video media key from packed_info_data (matches *_t.dat / MP4 names)."""
    if pid is None:
        return ""
    if isinstance(pid, memoryview):
        pid = bytes(pid)
    if not isinstance(pid, (bytes, bytearray)):
        return ""
    m = _HEX32_RE.search(bytes(pid))
    return m.group(0).decode("ascii").lower() if m else ""


def _pid_filename(pid: Any) -> str:
    """File storage name from packed_info_data: field 7 -> 1 -> 2 (UTF-8)."""
    if pid is None:
        return ""
    if isinstance(pid, memoryview):
        pid = bytes(pid)
    if not isinstance(pid, (bytes, bytearray)):
        return ""
    try:
        for f, payload in _pb_fields(bytes(pid)):
            if f != 7:
                continue
            for f2, p2 in _pb_fields(payload):
                if f2 != 1:
                    continue
                for f3, p3 in _pb_fields(p2):
                    if f3 != 2:
                        continue
                    try:
                        s = p3.decode("utf-8", "replace").strip("\x00 \t")
                    except Exception:
                        s = ""
                    if s and "." in s and len(s) <= 240:
                        return s
    except Exception:
        return ""
    return ""


def _amount_text(text: str) -> float | None:
    m = _AMOUNT_RE.search(text or "")
    if not m:
        return None
    try:
        return round(float(m.group(1).replace(",", "")), 2)
    except ValueError:
        return None


def _clean_rich_text(raw: str, ctx: "_Ctx") -> tuple[str, bool]:
    """Turn HTML-ish system reminders / paymsg content into one readable line."""
    s = raw or ""
    had_html = bool(_TAG_RE.search(s) or _CUSTOM_LINK_RE.search(s))
    s = _CUSTOM_LINK_RE.sub(lambda m: m.group(1), s)
    s = _TAG_RE.sub("", s)
    s = html.unescape(s)

    def repl(m: re.Match[str]) -> str:
        tok = m.group(1).strip()
        return ctx.display.get(tok) or tok

    s = _DOLLAR_RE.sub(repl, s)
    s = _WS_RE.sub(" ", s).strip()
    return s, had_html


def _replace_dollar_tokens(s: str, ctx: "_Ctx") -> str:
    def repl(m: re.Match[str]) -> str:
        tok = m.group(1).strip()
        return ctx.display.get(tok) or tok

    return _DOLLAR_RE.sub(repl, s)


def _looks_like_xml(text: str) -> bool:
    s = (text or "").lstrip()
    return s.startswith("<") and bool(_TAG_RE.search(s))


def _summarize_refer_content(rtype: int, content: str, ctx: "_Ctx") -> str:
    """Render the quoted message content into a short readable snippet."""
    s = (content or "").strip()
    if not s:
        return ""
    # Media/card quote snippets are known from refermsg.type.  Do not depend on
    # the embedded XML being well-formed: e.g. 27 video quotes are a tiny "4:0"
    # placeholder, and several emoji quote fragments have unescaped '&' in the
    # long <emoji ...> attribute block.
    if rtype == 3:
        return "[图片]"
    if rtype == 43:
        return "[视频]"
    if rtype == 34:
        return "[语音]"
    if rtype == 47:
        return "[表情]"
    if rtype == 48:
        if s.startswith("<"):
            root0 = _parse_xml(s, ctx)
            if root0 is not None:
                loc = root0.find("location")
                if loc is not None:
                    lab = (loc.attrib.get("label") or loc.attrib.get("poiname") or "").strip()
                    return f"[位置] {lab}".strip()
        return "[位置]"
    if rtype == 42:
        if s.startswith("<"):
            root0 = _parse_xml(s, ctx)
            if root0 is not None:
                nick = (root0.attrib.get("nickname") or "").strip()
                user = (root0.attrib.get("username") or "").strip()
                if nick or user:
                    return "[名片] " + (nick or user)
        return "[名片]"
    if rtype in (1, 37, 40, 51, 10000, 10002):
        if not s.startswith("<"):
            return s
    if s.startswith("<"):
        root = _parse_xml(s, ctx)
        if root is not None:
            if root.tag == "msg":
                img = root.find("img")
                if img is not None:
                    return "[图片]"
                video = root.find("videomsg")
                if video is not None:
                    return "[视频]"
                voice = root.find("voicemsg")
                if voice is not None:
                    return "[语音]"
                emoji = root.find("emoji")
                if emoji is not None:
                    return "[表情]"
                loc = root.find("location")
                if loc is not None:
                    lab = (loc.attrib.get("label") or loc.attrib.get("poiname") or "").strip()
                    return f"[位置] {lab}".strip()
                app = root.find("appmsg")
                if app is not None:
                    apptype = _as_int(_txt(app, "type"), 0) or 0
                    t = _txt(app, "title")
                    d = _txt(app, "des")
                    if apptype == 6:
                        return f"[文件] {t}".strip()
                    if apptype in (2000, 2001, 2003):
                        return t or "微信支付"
                    if apptype == 19:
                        return t or "[聊天记录]"
                    if apptype == 57:
                        return t or _summarize_refer_content(1, _txt(app, "refermsg/content"), ctx)
                    if t:
                        return t
                    if d:
                        return d
                    return "[应用消息]"
            if root.tag == "appmsg":
                return _txt(root, "title") or _txt(root, "des") or "[应用消息]"
            if root.tag == "msg" and root.attrib:
                # type=42 card XML is an attribute-only <msg .../> envelope.
                nick = (root.attrib.get("nickname") or "").strip()
                user = (root.attrib.get("username") or "").strip()
                if nick or user:
                    return "[名片] " + (nick or user)
            if root.tag == "emoji":
                return "[表情]"
            if root.tag == "img":
                return "[图片]"
            plain = _WS_RE.sub(" ", "".join(root.itertext())).strip()
            return plain[:500] if plain else ""
        # malformed XML: fall back to text
        plain, _ = _clean_rich_text(s, ctx)
        return plain[:500]
    return s


# ---------------------------------------------------------------------------
# context
# ---------------------------------------------------------------------------

class _Ctx:
    def __init__(self) -> None:
        self.owner = ""
        self.owner_display = ""
        self.contacts: dict[str, dict] = {}
        self.display: dict[str, str] = {}
        self.known_usernames: set[str] = set()
        self.transfers: dict[str, dict] = {}
        self.transfer_txn: dict[str, dict] = {}
        self.reds: dict[str, dict] = {}
        self.voice: dict[tuple[str, int], dict] = {}
        self.resources: dict[tuple[str, int], dict] = {}
        self.stats: Counter = Counter()


# ---------------------------------------------------------------------------
# raw reference tables
# ---------------------------------------------------------------------------

def _load_contacts(dec: Path, ctx: _Ctx) -> dict[str, dict]:
    """Load raw contact + stranger.  Returns the M0-compatible contacts map."""
    contacts: dict[str, dict] = {}
    db = dec / "contact" / "contact.db"
    if not db.is_file():
        ctx.stats["missing_contact_db"] += 1
        return contacts
    try:
        conn = _open_ro(db)
    except sqlite3.Error:
        ctx.stats["contact_db_error"] += 1
        return contacts
    try:
        label_map: dict[int, str] = {}
        if _table_exists(conn, "contact_label"):
            try:
                for lr in conn.execute("SELECT label_id_, label_name_ FROM contact_label"):
                    lid = _as_int(lr[0], 0) or 0
                    if lid:
                        label_map[lid] = str(lr[1] or "").strip()
            except sqlite3.Error:
                label_map = {}
        for table, source in (("contact", "contact"), ("stranger", "stranger")):
            if not _table_exists(conn, table):
                continue
            for r in conn.execute(f'SELECT * FROM "{table}"'):
                u = str(_safe_col(r, "username", "") or "").strip()
                if not u:
                    continue
                if source == "stranger" and u in contacts:
                    continue
                nickname = str(_safe_col(r, "nick_name", "") or "")
                remark = str(_safe_col(r, "remark", "") or "")
                alias = str(_safe_col(r, "alias", "") or "")
                local_type = _as_int(_safe_col(r, "local_type", 0), 0)
                flag = _as_int(_safe_col(r, "flag", 0), 0) or 0
                notify = _as_int(_safe_col(r, "chat_room_notify", 0), 0) or 0
                # 标签：contact_label 存标签表；contact.extra_buffer 的 protobuf
                # 字段 30 是逗号分隔的 label_id 列表（如 "3,7"）。
                # 例：某联系人 -> "3,7" -> 标签 1、标签 2。
                label_ids: list[int] = []
                eb = _safe_col(r, "extra_buffer", b"") or b""
                if isinstance(eb, str):
                    eb = eb.encode("latin1", "ignore")
                if isinstance(eb, (bytes, bytearray)) and eb:
                    try:
                        for fno, payload in _pb_fields(bytes(eb)):
                            if fno == 30:
                                txt = payload.decode("utf-8", "ignore").strip()
                                for part in txt.split(","):
                                    part = part.strip()
                                    if part.isdigit():
                                        val = int(part)
                                        if val and val not in label_ids:
                                            label_ids.append(val)
                    except Exception:  # noqa: BLE001
                        pass
                contacts[u] = {
                    "username": u,
                    "name": _short_name(u, nickname, remark),
                    "displayName": _short_name(u, nickname, remark),
                    "nickname": nickname,
                    "remark": remark,
                    "alias": alias,
                    "kind": _kind_of(u, local_type),
                    "avatar": None,
                    "starred": bool(flag & 0x40),
                    # 朋友权限位（与旧版/公开资料一致）：0x100=不让他看我的朋友圈，
                    # 0x10000=不看他/她的朋友圈，0x800000=仅聊天，0x800=联系人置顶。
                    "privacy": {
                        "hide_my_moments": bool(flag & 0x100),
                        "hide_their_moments": bool(flag & 0x10000),
                        "chats_only": bool(flag & 0x800000),
                        "contact_pinned": bool(flag & 0x800),
                    },
                    "privacy_confidence": "legacy_flag_mapping; not toggle-tested on 4.2.1.11",
                    "fold_candidate_flag28": bool(flag & 0x10000000),
                    "label_ids": label_ids,
                    "labels": [label_map.get(i, f"标签{i}") for i in label_ids],
                    "labels_known": bool(label_map),
                    "source": source,
                    "local_type": local_type,
                    "flag": flag,
                    "chat_room_notify": notify,
                    "is_in_chat_room": _as_int(_safe_col(r, "is_in_chat_room", 0), 0),
                    "description": str(_safe_col(r, "description", "") or ""),
                    "big_head_url": str(_safe_col(r, "big_head_url", "") or ""),
                    "small_head_url": str(_safe_col(r, "small_head_url", "") or ""),
                    "head_img_md5": str(_safe_col(r, "head_img_md5", "") or ""),
                }
    except sqlite3.Error:
        ctx.stats["contact_read_error"] += 1
    finally:
        conn.close()
    return contacts


def _load_sessions(dec: Path, ctx: _Ctx) -> dict[str, dict]:
    out: dict[str, dict] = {}
    db = dec / "session" / "session.db"
    if not db.is_file():
        ctx.stats["missing_session_db"] += 1
        return out
    try:
        conn = _open_ro(db)
    except sqlite3.Error:
        ctx.stats["session_db_error"] += 1
        return out
    try:
        if _table_exists(conn, "SessionTable"):
            for r in conn.execute(
                    "SELECT username,type,unread_count,is_hidden,summary,draft,status,"
                    "last_timestamp,sort_timestamp,last_msg_locald_id,last_msg_type,"
                    "last_msg_sub_type,last_msg_sender,last_sender_display_name,"
                    "last_clear_unread_timestamp,unread_first_msg_srv_id,"
                    "unread_first_pat_msg_local_id,unread_first_pat_msg_sort_seq "
                    "FROM SessionTable"):
                u = str(_safe_col(r, "username", "") or "")
                if not u:
                    continue
                out[u] = {
                    "type": _as_int(_safe_col(r, "type", 0), 0),
                    "unread_count": _as_int(_safe_col(r, "unread_count", 0), 0) or 0,
                    "is_hidden": _as_int(_safe_col(r, "is_hidden", 0), 0) or 0,
                    "summary": str(_safe_col(r, "summary", "") or ""),
                    "draft": str(_safe_col(r, "draft", "") or ""),
                    "status": _as_int(_safe_col(r, "status", 0), 0) or 0,
                    "last_timestamp": _as_int(_safe_col(r, "last_timestamp", 0), 0) or 0,
                    "sort_timestamp": _as_int(_safe_col(r, "sort_timestamp", 0), 0) or 0,
                    "last_clear_unread_timestamp": _as_int(_safe_col(r, "last_clear_unread_timestamp", 0), 0) or 0,
                    "unread_first_msg_srv_id": str(_safe_col(r, "unread_first_msg_srv_id", "") or ""),
                    "unread_first_pat_msg_local_id": _as_int(_safe_col(r, "unread_first_pat_msg_local_id", 0), 0) or 0,
                    "unread_first_pat_msg_sort_seq": _as_int(_safe_col(r, "unread_first_pat_msg_sort_seq", 0), 0) or 0,
                    "last_msg_locald_id": _as_int(_safe_col(r, "last_msg_locald_id", 0), 0) or 0,
                    "last_msg_type": _as_int(_safe_col(r, "last_msg_type", 0), 0) or 0,
                    "last_msg_sub_type": _as_int(_safe_col(r, "last_msg_sub_type", 0), 0) or 0,
                    "last_msg_sender": str(_safe_col(r, "last_msg_sender", "") or ""),
                    "last_sender_display_name": str(_safe_col(r, "last_sender_display_name", "") or ""),
                }
    except sqlite3.Error:
        ctx.stats["session_read_error"] += 1
    finally:
        conn.close()
    return out


def _load_member_counts(dec: Path, ctx: _Ctx) -> dict[str, int]:
    out: dict[str, int] = {}
    db = dec / "contact" / "contact.db"
    if not db.is_file():
        return out
    try:
        conn = _open_ro(db)
    except sqlite3.Error:
        return out
    try:
        if _table_exists(conn, "chatroom_member") and _table_exists(conn, "contact"):
            # chatroom_member.room_id -> contact.id; both name2id and contact.id
            # resolutions give the same 150x6563 counts on the audit sample.
            for r in conn.execute(
                    "SELECT c.username, COUNT(*) AS n FROM chatroom_member m "
                    "JOIN contact c ON c.id = m.room_id "
                    "WHERE c.username LIKE '%@chatroom' GROUP BY c.username"):
                out[str(r[0])] = int(r[1])
    except sqlite3.Error:
        ctx.stats["member_count_error"] += 1
    finally:
        conn.close()
    return out


def _load_general(dec: Path, ctx: _Ctx) -> dict:
    """Load transfer/red-envelope rows from general.db (read-only hints)."""
    info = {"transfer_rows": 0, "red_rows": 0, "group_pay_rows": 0}
    db = dec / "general" / "general.db"
    if not db.is_file():
        ctx.stats["missing_general_db"] += 1
        return info
    try:
        conn = _open_ro(db)
    except sqlite3.Error:
        ctx.stats["general_db_error"] += 1
        return info
    try:
        if _table_exists(conn, "transferTable"):
            for r in conn.execute("SELECT * FROM transferTable"):
                d = dict(r)
                tid = str(d.get("transfer_id") or "")
                if tid:
                    ctx.transfers[tid] = d
                txn = str(d.get("transcation_id") or "")
                if txn:
                    ctx.transfer_txn[txn] = d
                info["transfer_rows"] += 1
        if _table_exists(conn, "redEnvelopeTable"):
            for r in conn.execute("SELECT * FROM redEnvelopeTable"):
                d = dict(r)
                sid = str(d.get("send_id") or "")
                if sid:
                    ctx.reds[sid] = d
                info["red_rows"] += 1
        if _table_exists(conn, "groupPayTable"):
            info["group_pay_rows"] = int(conn.execute("SELECT COUNT(*) FROM groupPayTable").fetchone()[0])
    except sqlite3.Error:
        ctx.stats["general_read_error"] += 1
    finally:
        conn.close()
    return info


def _load_voice(dec: Path, ctx: _Ctx) -> dict:
    """Index media_0.VoiceInfo by (session, local_id); no voice blobs are kept."""
    info = {"rows": 0, "matched": 0, "formats": {}, "total_bytes": 0, "unmatched_keys": []}
    db = dec / "message" / "media_0.db"
    if not db.is_file():
        ctx.stats["missing_media_0"] += 1
        return info
    try:
        conn = _open_ro(db)
    except sqlite3.Error:
        ctx.stats["media_0_error"] += 1
        return info
    id_map: dict[int, str] = {}
    try:
        if _table_exists(conn, "Name2Id"):
            for r in conn.execute("SELECT rowid, user_name FROM Name2Id"):
                id_map[int(r[0])] = str(r[1] or "")
        if _table_exists(conn, "VoiceInfo"):
            for r in conn.execute(
                    "SELECT chat_name_id, create_time, local_id, svr_id, voice_data, data_index "
                    "FROM VoiceInfo"):
                info["rows"] += 1
                u = id_map.get(int(r["chat_name_id"] or 0), "")
                lid = _as_int(r["local_id"], 0) or 0
                data = r["voice_data"]
                if isinstance(data, memoryview):
                    data = bytes(data)
                if data is None:
                    data = b""
                size = len(data)
                head = bytes(data[:16])
                if b"SILK" in head:
                    fmt = "silk"
                elif b"OPUS" in head:
                    fmt = "opus"
                else:
                    fmt = "unknown"
                info["formats"][fmt] = info["formats"].get(fmt, 0) + 1
                info["total_bytes"] += size
                key = (u, lid)
                if key in ctx.voice:
                    ctx.stats["voice_duplicate_key"] += 1
                ctx.voice[key] = {
                    "size": size,
                    "format": fmt,
                    "dataIndex": str(r["data_index"] or ""),
                    "createTime": _as_int(r["create_time"], 0) or 0,
                }
    except sqlite3.Error:
        ctx.stats["voice_read_error"] += 1
    finally:
        conn.close()
    return info


def _load_resources(dec: Path, ctx: _Ctx) -> dict:
    """Index message_resource Info/Detail by (chat username, local_id)."""
    info = {"info": 0, "details": 0, "matched_info": 0, "matched_messages": 0, "unmatched_info": 0}
    db = dec / "message" / "message_resource.db"
    if not db.is_file():
        ctx.stats["missing_message_resource"] += 1
        return info
    try:
        conn = _open_ro(db)
    except sqlite3.Error:
        ctx.stats["message_resource_error"] += 1
        return info
    try:
        if not (_table_exists(conn, "MessageResourceInfo") and _table_exists(conn, "MessageResourceDetail")
                and _table_exists(conn, "ChatName2Id")):
            return info
        chat = {int(r[0]): str(r[1] or "") for r in conn.execute("SELECT rowid, user_name FROM ChatName2Id")}
        detail_by_msg: dict[int, list[dict]] = defaultdict(list)
        for r in conn.execute(
                "SELECT message_id, type, size, status FROM MessageResourceDetail"):
            info["details"] += 1
            detail_by_msg[int(r["message_id"])].append({
                "type": _as_int(r["type"], 0) or 0,
                "status": _as_int(r["status"], 0) or 0,
                "size": _as_int(r["size"], 0) or 0,
            })
        acc: dict[tuple[str, int], dict] = {}
        for r in conn.execute(
                "SELECT message_id, chat_id, message_local_id FROM MessageResourceInfo"):
            info["info"] += 1
            u = chat.get(int(r["chat_id"] or 0), "")
            lid = _as_int(r["message_local_id"], 0) or 0
            key = (u, lid)
            rec = acc.get(key)
            if rec is None:
                rec = {"infoCount": 0, "details": []}
                acc[key] = rec
            rec["infoCount"] += 1
            rec["details"].extend(detail_by_msg.get(int(r["message_id"]), []))
        # de-duplicate repeating detail rows across two Info rows for the same message
        for key, rec in acc.items():
            uniq = sorted({(d["type"], d["status"], d["size"]) for d in rec["details"]})
            rec["details"] = [{"type": t, "status": s, "size": z} for (t, s, z) in uniq]
            ctx.resources[key] = rec
    except sqlite3.Error:
        ctx.stats["message_resource_read_error"] += 1
    finally:
        conn.close()
    return info


# ---------------------------------------------------------------------------
# payload decoders
# ---------------------------------------------------------------------------

def _split_list(raw: str) -> list[list[str]]:
    if not raw:
        return []
    out = []
    for item in raw.split("|"):
        parts = [p.strip() for p in item.split(",")]
        if parts and parts[0]:
            out.append(parts)
    return out


def _query_param(url: str, key: str) -> str:
    if not url:
        return ""
    m = re.search(rf"(?:[?&]){re.escape(key)}=([^&#]+)", url)
    if not m:
        return ""
    return html.unescape(m.group(1))


def _merge_item_text(dt: int, it: ET.Element) -> str:
    datadesc = _txt(it, "datadesc")
    datatitle = _txt(it, "datatitle")
    if dt == 1:
        return datadesc or datatitle or "[文本]"
    if dt == 2:
        return ("[图片] " + datadesc).strip() if datadesc else "[图片]"
    if dt == 4:
        return ("[视频] " + datadesc).strip() if datadesc else "[视频]"
    if dt == 5:
        return ("[链接] " + (datatitle or datadesc)).strip()
    if dt == 8:
        return ("[文件] " + (datatitle or datadesc)).strip()
    if dt == 17:
        return ("[聊天记录] " + (datatitle or datadesc)).strip()
    if dt == 19:
        return ("[小程序] " + (datatitle or datadesc)).strip()
    if dt == 22:
        return ("[视频号] " + (datatitle or datadesc)).strip()
    if dt == 37:
        return ("[表情] " + (datadesc or datatitle)).strip()
    return datadesc or datatitle or "[消息]"


def _build_merge_item(it: ET.Element, depth: int = 0) -> dict:
    """Build one merge-record item; datatype 17 embeds a nested recordxml."""
    dt = _as_int(it.attrib.get("datatype"), 0) or 0
    full_md5 = _txt(it, "fullmd5").lower()
    thumb_md5 = _txt(it, "thumbfullmd5").lower()
    item: dict[str, Any] = {
        "id": _txt(it, "fromnewmsgid") or _txt(it, "messageuuid") or "",
        "sender": _txt(it, "sourcename"),
        "type": _MERGE_KIND.get(dt, "unknown"),
        "text": _merge_item_text(dt, it),
        "datatype": dt,
        "title": _txt(it, "datatitle"),
        "desc": _txt(it, "datadesc"),
        "url": _txt(it, "streamweburl") or _txt(it, "link") or "",
        "md5": full_md5 or thumb_md5,
        "fullMd5": full_md5,
        "thumbMd5": thumb_md5,
        "size": _as_int(_txt(it, "datasize")),
        "thumbSize": _as_int(_txt(it, "thumbsize")),
        "width": _as_int(_txt(it, "thumbwidth")),
        "height": _as_int(_txt(it, "thumbheight")),
        "duration": _as_int(_txt(it, "duration")),
        "datafmt": _txt(it, "datafmt"),
        "sourceTime": _txt(it, "sourcetime"),
        "timeEpoch": _as_int(_txt(it, "srcMsgCreateTime")),
        "msgUuid": _txt(it, "messageuuid"),
        "srcLocalId": _as_int(_txt(it, "srcMsgLocalid")),
    }
    if dt == 17 and depth < 3:
        rx = it.find("recordxml")
        rinfo = rx.find("recordinfo") if rx is not None else None
        if rinfo is not None:
            dl = rinfo.find("datalist")
            subs = dl.findall("dataitem") if dl is not None else []
            if subs:
                item["items"] = [_build_merge_item(x, depth + 1) for x in subs[:200]]
                item["count"] = len(subs)
                if not item["title"]:
                    item["title"] = _txt(rinfo, "title")
                if not item["desc"]:
                    item["desc"] = _txt(rinfo, "desc")
    return item


def _count_merge_items(items: list[dict]) -> int:
    n = 0
    for it in items:
        n += 1
        if isinstance(it.get("items"), list):
            n += _count_merge_items(it["items"])
    return n


def _decode_merge(sub: int, app: ET.Element, root: ET.Element, pid: Any, ctx: "_Ctx"):
    title = _txt(app, "title") or _txt(root, "title")
    des = _txt(app, "des") or _txt(root, "desc")
    url = _txt(app, "url") or _txt(app, "lowurl")
    ri = _txt(app, "recorditem")
    payload: dict[str, Any] = {"kind": "merge", "title": title, "desc": des, "count": 0, "items": []}
    if ri:
        rr = _parse_xml(ri, ctx)
        if rr is not None:
            if not title:
                title = _txt(rr, "title")
                payload["title"] = title
            if not des:
                des = _txt(rr, "desc")
                payload["desc"] = des
            dl = rr.find("datalist")
            items_el = dl.findall("dataitem") if dl is not None else []
            count_raw = _as_int(dl.attrib.get("count") if dl is not None else None)
            total = count_raw if count_raw is not None else len(items_el)
            payload["count"] = total
            items: list[dict] = [_build_merge_item(it) for it in items_el[:200]]
            payload["items"] = items
            payload["truncated"] = len(items_el) > 200
            payload["totalItemCount"] = _count_merge_items(items)
            payload["nestedItemCount"] = payload["totalItemCount"] - len(items)
        else:
            payload["error"] = "recorditem_parse_error"
            ctx.stats["merge_parse_errors"] += 1
    else:
        payload["error"] = "recorditem_missing"
        ctx.stats["merge_parse_errors"] += 1
    content = _flat(title, url, des) or title or "[聊天记录]"
    return content, payload, "", "", None


def _decode_quote(sub: int, app: ET.Element, root: ET.Element, ctx: "_Ctx"):
    title = _txt(app, "title")
    rm = app.find("refermsg")
    refer: dict[str, Any] | None = None
    if rm is not None:
        rtype = _as_int(_txt(rm, "type"), 0) or 0
        fromusr = _txt(rm, "fromusr")
        chatusr = _txt(rm, "chatusr")
        ref_sender = chatusr or fromusr
        display = _txt(rm, "displayname")
        raw_content = _txt(rm, "content")
        rc, _ = _strip_prefix(raw_content, ref_sender, ref_sender, ctx)
        rc_text = _summarize_refer_content(rtype, rc, ctx)
        refer = {
            "svrid": _txt(rm, "svrid"),
            "type": rtype,
            "sender": ref_sender,
            "displayName": display,
            "content": rc_text,
            "fromUser": fromusr,
            "chatUser": chatusr,
            "createTime": _as_int(_txt(rm, "createtime")),
            "matched": False,
        }
    payload = {"kind": "quote", "title": title, "refer": refer}
    content = title or (refer.get("content", "") if refer else "")
    return content, payload, "", "", None


def _decode_pat(sub: int, app: ET.Element, root: ET.Element, ctx: "_Ctx"):
    title = _txt(app, "title")
    pi = app.find("patinfo")
    payload = {
        "kind": "pat",
        "title": title,
        "fromUsername": _txt(pi, "fromusername"),
        "chatUsername": _txt(pi, "chatusername"),
        "pattedUsername": _txt(pi, "pattedusername"),
        "patSuffix": _txt(pi, "patsuffix"),
        "patSuffixVersion": _as_int(_txt(pi, "patsuffixversion")),
        "template": _txt(pi, "template"),
    }
    content = title or payload["template"] or "拍了拍"
    return content, payload, "", "", None


def _decode_announcement(sub: int, app: ET.Element, root: ET.Element, ctx: "_Ctx"):
    title = _txt(app, "title")
    text = _txt(app, "textannouncement")
    url = _txt(app, "url")
    ann = _txt(app, "announcement")
    ann_id = _txt(app, "announcement_id")
    xml_pure = _txt(app, "xmlpuretext")
    edit_time = None
    source_user = ""
    if ann:
        m = re.search(r"<edittime>(\d+)</edittime>", ann)
        if m:
            edit_time = _as_int(m.group(1))
        m2 = re.search(r"<fromusr>([^<]+)</fromusr>", ann)
        if m2:
            source_user = m2.group(1).strip()
    payload = {
        "kind": "announcement",
        "title": title or "群公告",
        "text": text,
        "url": url,
        "announcementId": ann_id,
        "xmlPuretext": xml_pure,
        "editTime": edit_time,
        "sourceUser": source_user,
    }
    content = text or title or url or "[群公告]"
    return content, payload, "", "", None


def _decode_solitaire(sub: int, app: ET.Element, root: ET.Element, ctx: "_Ctx"):
    title = _txt(app, "title")
    payload: dict[str, Any] = {"kind": "solitaire", "title": title, "text": title,
                               "url": _txt(app, "url") or "", "action": _txt(app, "action") or ""}
    ext = app.find("extinfo")
    if ext is not None:
        raw_info = _txt(ext, "solitaire_info")
        if raw_info:
            rr = _parse_xml(html.unescape(raw_info), ctx)
            if rr is not None:
                keys = ("tt", "ex", "tl", "s", "au", "hrt", "loss", "sid")
                sol = {k: _txt(rr, k) for k in keys}
                items = []
                cnode = rr.find("content")
                if cnode is not None:
                    for it in cnode.findall("i"):
                        items.append({
                            "username": _txt(it, "u"),
                            "head": _txt(it, "h"),
                            "nickname": _txt(it, "s"),
                            "time": _as_int(_txt(it, "t")),
                            "reply": _txt(it, "r"),
                        })
                sol["items"] = items
                payload["solitaire"] = sol
            else:
                ctx.stats["solitaire_parse_errors"] += 1
    content = title or "[接龙]"
    return content, payload, "", "", None


def _decode_channel_feed(sub: int, app: ET.Element, root: ET.Element, ctx: "_Ctx"):
    title = _txt(app, "title")
    url = _txt(app, "url")
    eff_des = _txt(app, "des")
    ff = app.find("finderFeed")
    feed: dict[str, Any] = {}
    if ff is not None:
        feed = {
            "objectId": _txt(ff, "objectId"),
            "objectNonceId": _txt(ff, "objectNonceId"),
            "feedType": _as_int(_txt(ff, "feedType")),
            "nickname": _txt(ff, "nickname"),
            "username": _txt(ff, "username"),
            "avatar": _txt(ff, "avatar"),
            "desc": _txt(ff, "desc"),
            "mediaCount": _as_int(_txt(ff, "mediaCount")),
            "sourceCommentScene": _as_int(_txt(ff, "sourceCommentScene")),
        }
        media = ff.find("mediaList/media")
        if media is not None:
            feed["mediaType"] = _as_int(_txt(media, "mediaType"))
            feed["coverUrl"] = _txt(media, "coverUrl") or _txt(media, "thumbUrl")
            # 视频号视频 CDN / 封面 URL 是临时 token，但属于原始字段，完整保留；
            # 有网时用户可尝试打开/播放，无网或过期自然失败。
            feed["mediaUrl"] = _txt(media, "url") or _txt(media, "url2") or ""
            feed["thumbUrl"] = _txt(media, "thumbUrl") or ""
            feed["durationSec"] = _as_int(_txt(media, "videoPlayDuration"))
            feed["width"] = _as_int(_txt(media, "width"))
            feed["height"] = _as_int(_txt(media, "height"))
        eff_des = feed.get("desc") or eff_des
    payload = {"kind": "channel", "channelType": "feed", "appTitle": title, "appUrl": url,
               "title": feed.get("nickname") or title, "desc": eff_des, **feed}
    content = _flat(title, url, eff_des) or payload.get("title") or "[视频号]"
    return content, payload, "", "", None


def _decode_channel_live(sub: int, app: ET.Element, root: ET.Element, ctx: "_Ctx"):
    title = _txt(app, "title")
    url = _txt(app, "url")
    eff_des = _txt(app, "des")
    fl = app.find("finderLive")
    live: dict[str, Any] = {}
    if fl is not None:
        media = fl.find("media")
        live = {
            "liveId": _txt(fl, "finderLiveID"),
            "username": _txt(fl, "finderUsername"),
            "objectId": _txt(fl, "finderObjectID"),
            "nonceId": _txt(fl, "finderNonceID"),
            "nickname": _txt(fl, "nickname"),
            "desc": _txt(fl, "desc"),
            "avatar": _txt(fl, "headUrl"),
            "liveStatus": _as_int(_txt(fl, "liveStatus")),
            "sourceType": _as_int(_txt(fl, "sourceType")),
            "bizUsername": _txt(fl, "bizUsername"),
            "bizNickname": _txt(fl, "bizNickname"),
            "coverUrl": _txt(media, "coverUrl") if media is not None else "",
            "width": _as_int(_txt(media, "width")) if media is not None else None,
            "height": _as_int(_txt(media, "height")) if media is not None else None,
        }
        eff_des = live.get("desc") or eff_des
    payload = {"kind": "channel", "channelType": "live", "appTitle": title, "appUrl": url,
               "title": live.get("nickname") or title, "desc": eff_des, **live}
    content = _flat(title, url, eff_des) or payload.get("title") or "[直播]"
    return content, payload, "", "", None


def _decode_miniprogram(sub: int, app: ET.Element, root: ET.Element, ctx: "_Ctx"):
    title = _txt(app, "title")
    des = _txt(app, "des")
    url = _txt(app, "url") or _txt(app, "lowurl")
    wi = app.find("weappinfo")
    info: dict[str, Any] = {}
    if wi is not None:
        info = {
            "appId": _txt(wi, "appid"),
            "pagePath": _txt(wi, "pagepath"),
            "username": _txt(wi, "username"),
            "miniType": _as_int(_txt(wi, "type")),
            "version": _as_int(_txt(wi, "version")),
            "iconUrl": _txt(wi, "weappiconurl"),
            "shareId": _txt(wi, "shareId"),
        }
    source_user = _txt(app, "sourceusername") or info.get("username", "")
    payload = {
        "kind": "miniprogram",
        "appType": sub,
        "title": title,
        "desc": des,
        "url": url,
        "sourceUsername": source_user,
        "sourceName": _txt(app, "sourcedisplayname"),
        **info,
    }
    content = _flat(title, url, des) or title or "[小程序]"
    return content, payload, "", "", None


def _decode_emoji_card(sub: int, app: ET.Element, root: ET.Element, ctx: "_Ctx"):
    """49/8: raw has emoticonmd5 + emojiinfo (md5/CDN URLs), no weappinfo."""
    aa = app.find("appattach")
    md5 = (_txt(aa, "emoticonmd5") if aa is not None else "").lower()
    if not md5:
        m = re.search(r"^([0-9a-f]{32})", _txt(aa, "attachid") if aa is not None else "")
        md5 = m.group(1) if m else ""
    payload = {
        "kind": "emoji",
        "card": True,
        "appType": sub,
        "title": _txt(app, "title"),
        "desc": _txt(app, "des"),
        "md5": md5,
        "size": _as_int(_txt(aa, "totallen") if aa is not None else None),
        "width": _as_int(_txt(aa, "cdnthumbwidth") if aa is not None else None),
        "height": _as_int(_txt(aa, "cdnthumbheight") if aa is not None else None),
        "file": None,
        "avail": None,
    }
    content = "[表情]"
    return content, payload, md5, "", None


def _decode_file(sub: int, app: ET.Element, root: ET.Element, pid: Any, ctx: "_Ctx"):
    aa = app.find("appattach")
    title = _txt(app, "title")
    pid_name = _pid_filename(pid)
    media_name = _clean_filename(pid_name) if pid_name else ""
    if not media_name:
        media_name = _clean_filename(title)
    size = _as_int(_txt(aa, "totallen") if aa is not None else None)
    ext = _txt(aa, "fileext") if aa is not None else ""
    if not ext and "." in media_name:
        ext = media_name.rsplit(".", 1)[-1].lower()
    payload = {
        "kind": "file",
        "name": title or media_name or "文件",
        "nameClean": media_name,
        "size": size,
        "ext": ext,
        "md5": (_txt(app, "md5") or "").lower(),
        "file": None,
        "avail": None,
    }
    content = f"[文件] {title or media_name or '文件'}"
    return content, payload, "", media_name, None


def _decode_transfer(sub: int, app: ET.Element, root: ET.Element, out: bool, ctx: "_Ctx"):
    title = _txt(app, "title")
    des = _txt(app, "des")
    url = _txt(app, "url")
    w = app.find("wcpayinfo")
    if w is None:
        payload = {"kind": "transfer", "amount": None, "feedesc": "", "txnId": "", "transferId": "",
                   "paySubType": None, "memo": "", "direction": "out" if out else "in",
                   "error": "wcpayinfo_missing"}
        return _flat(title, url, des) or "微信转账", payload, "", "", None
    feedesc = _txt(w, "feedesc")
    amount = _amount_text(feedesc)
    if amount is None:
        amount = _amount_text(des)
    txn = _txt(w, "transcationid")
    tid = _txt(w, "transferid")
    memo = _txt(w, "pay_memo")
    xml_receiver = _txt(w, "receiver_username")
    xml_payer = _txt(w, "payer_username")
    attach = _txt(w, "attach")
    xml_sub = _as_int(_txt(w, "paysubtype"))
    row = ctx.transfers.get(tid) or (ctx.transfer_txn.get(txn) if txn else None)
    table = None
    if row is not None:
        # 注意：XML 的 receiver_username 在回执条里常写回付款人（本包
        # 129/381 如此）；真正钱方向以 transferTable.pay_payer/pay_receiver
        # 为准。保留 XML 原值在 xmlPayer/xmlReceiver 以便审计。
        table = {
            "paySubType": _as_int(row.get("pay_sub_type")),
            "payer": str(row.get("pay_payer") or ""),
            "receiver": str(row.get("pay_receiver") or ""),
            "beginTransferTime": _as_int(row.get("begin_transfer_time")),
            "invalidTime": _as_int(row.get("invalid_time")),
            "lastModifiedTime": _as_int(row.get("last_modified_time")),
            "lastUpdateTime": _as_int(row.get("last_update_time")),
            "delayConfirmFlag": _as_int(row.get("delay_confirm_flag")),
            "bubbleClickedFlag": _as_int(row.get("bubble_clicked_flag")),
            "messageServerId": str(row.get("message_server_id") or ""),
            "secondMessageServerId": str(row.get("second_message_server_id") or ""),
        }
    payer = (str(row.get("pay_payer") or "") if row is not None else "") or xml_payer
    receiver = (str(row.get("pay_receiver") or "") if row is not None else "") or xml_receiver
    event = {1: "transfer", 3: "receipt", 4: "refund"}.get(int(xml_sub or 0), "unknown")
    flow = "unknown"
    if payer and receiver and ctx.owner:
        if payer == ctx.owner:
            flow = "out"
        elif receiver == ctx.owner:
            flow = "in"
        elif ctx.owner not in (payer, receiver):
            flow = "third"
    tbl_sub = (table or {}).get("paySubType")
    second = str((table or {}).get("secondMessageServerId") or "")
    status = "unknown"
    if event == "receipt":
        status = "received"
    elif event == "refund":
        status = "refunded"
    elif event == "transfer":
        if tbl_sub == 3:
            status = "received"
        elif tbl_sub == 2 and not second:
            status = "pending"
    # 外部协议里 4=退还回执；本包无该样本，仅作分支保留。
    if tbl_sub == 4:
        status = "refunded"
    counterparty = receiver if flow == "out" else (payer if flow == "in" else "")
    payload = {
        "kind": "transfer",
        "amount": amount,
        "feedesc": feedesc,
        "txnId": txn,
        "transferId": tid,
        "paySubType": xml_sub,          # XML paysubtype: 1=发起,3=收款回执,4=退还
        "tablePaySubType": tbl_sub,     # transferTable.pay_sub_type: 2=待收款,3=已收款
        "event": event,                 # transfer | receipt | refund | unknown
        "flow": flow,                   # out=我→对方, in=对方→我, third=群内他人
        "status": status,               # received | pending | refunded | unknown
        "memo": memo,
        "direction": "out" if out else "in",  # 气泡方向，不是资金方向
        "xmlPayer": xml_payer,
        "xmlReceiver": xml_receiver,
        "payer": payer,
        "receiver": receiver,
        "counterparty": counterparty,
        "attach": attach,
        "invalidTime": _as_int(_txt(w, "invalidtime")),
        "beginTransferTime": _as_int(_txt(w, "begintransfertime")),
        "effectiveDate": _as_int(_txt(w, "effectivedate")),
    }
    if table is not None:
        payload["table"] = table
    content = _flat(title, url, des) or "微信转账"
    return content, payload, "", "", None


def _decode_redpacket(sub: int, app: ET.Element, root: ET.Element, out: bool, ctx: "_Ctx"):
    title = _txt(app, "title")
    des = _txt(app, "des")
    url = _txt(app, "url")
    w = app.find("wcpayinfo")
    if w is None:
        payload = {"kind": "redpacket", "sendId": None, "hbType": None, "hbStatus": None,
                   "receiveStatus": None, "amount": None, "direction": "out" if out else "in",
                   "error": "wcpayinfo_missing"}
        return _flat(title, url, des) or "微信红包", payload, "", "", None

    # group pay: <newaa> under wcpayinfo
    na = w.find("newaa")
    if na is not None:
        bill = _txt(na, "billno")
        payers = _split_list(_txt(na, "payerlist"))
        receivers = _split_list(_txt(na, "receiverlist"))
        amounts: list[int] = []
        paid = 0
        payer_names: set[str] = set()
        for p in payers:
            payer_names.add(p[0])
            amounts.append(_as_int(p[1], 0) or 0)
            if len(p) > 2 and p[2] == "1":
                paid += 1
        total_fen = sum(amounts)
        total = round(total_fen / 100.0, 2)
        uniq_amounts = set(amounts)
        per_amount = round(amounts[0] / 100.0, 2) if amounts and len(uniq_amounts) == 1 else None
        payer_count = len(payer_names)
        receiver_names = [r[0] for r in receivers if r[0]]
        if ctx.owner and ctx.owner in payer_names:
            direction = "out"
        elif ctx.owner and ctx.owner in set(receiver_names):
            direction = "in"
        else:
            direction = "out" if out else "in"
        gtitle = _txt(w, "receivertitle") or _txt(w, "sendertitle") or "群收款"
        scene = _txt(w, "scenetext") or "群收款"
        memo_bits = [gtitle]
        if payer_count:
            memo_bits.append(f"{payer_count}人")
        if paid:
            memo_bits.append(f"已付{paid}")
        memo = " · ".join(memo_bits)
        payload = {
            "kind": "grouppay",
            "billNo": bill,
            "amount": per_amount,
            "totalAmount": total,
            "payerCount": payer_count,
            "paidCount": paid,
            "direction": direction,
            "memo": memo,
            "title": gtitle,
            "scene": scene,
            "newaaType": _as_int(_txt(na, "newaatype")),
            "receiverWxids": receiver_names,
            "invalidTime": _as_int(_txt(w, "invalidtime")),
            "sceneId": _as_int(_txt(w, "sceneid")),
        }
        content_parts = ["群收款"]
        if gtitle:
            content_parts.append(gtitle)
        content_parts.append(f"{total:.2f}元")
        if payer_count:
            content_parts.append(f"{payer_count}人")
        if paid:
            content_parts.append(f"已付{paid}")
        content = " ｜ ".join(content_parts)
        return content, payload, "", "", None

    # ordinary red packet: join general.redEnvelopeTable by sendid in the url
    send_id = _query_param(url, "sendid") or _query_param(_txt(w, "nativeurl"), "sendid")
    row = ctx.reds.get(send_id) if send_id else None
    payload = {
        "kind": "redpacket",
        "sendId": send_id or None,
        "hbType": _as_int(row.get("hb_type")) if row else None,
        "hbStatus": _as_int(row.get("hb_status")) if row else None,
        "receiveStatus": _as_int(row.get("receive_status")) if row else None,
        "sceneId": _as_int(row.get("scene_id")) if row else _as_int(_txt(w, "sceneid")),
        "amount": None,
        "direction": "out" if out else "in",
        "title": title,
        "senderTitle": _txt(w, "sendertitle"),
        "receiverTitle": _txt(w, "receivertitle"),
        "sceneText": _txt(w, "scenetext"),
        "senderDes": _txt(w, "senderdes"),
        "receiverDes": _txt(w, "receiverdes"),
        "payMsgId": _txt(w, "paymsgid"),
        "templateId": _txt(w, "templateid"),
        "nativeUrl": _txt(w, "nativeurl"),
        "url": url,
        "invalidTime": _as_int(_txt(w, "invalidtime")),
        "senderUserName": str(row.get("sender_user_name") or "") if row else "",
        "redEnvelopeMatched": row is not None,
    }
    content = _flat(title, url, des) or "微信红包"
    return content, payload, "", "", None


def _decode_app(sub: int, text: str, sender: str, session: str, out: bool, pid: Any,
                ctx: "_Ctx"):
    """Decode a type=49 appmsg envelope.  Returns the common 5-tuple."""
    root = _parse_xml(text, ctx)
    app = root.find("appmsg") if root is not None else None
    if app is None and root is not None and root.tag == "appmsg":
        app = root
    if app is None:
        ctx.stats["app_parse_fallback"] += 1
        flat, _ = _clean_rich_text(text, ctx)
        payload = {"kind": "unknown", "rawType": sub, "title": "", "desc": "", "url": "", "text": flat}
        return flat or "[应用消息]", payload, "", "", (text[:8000] if text else None)

    title = _maybe_plain_markup(_txt(app, "title"))
    des = _maybe_plain_markup(_txt(app, "des") or _txt(app, "desc"))
    url = _txt(app, "url") or _txt(app, "lowurl")
    action = _txt(app, "action")

    if sub == 4:
        appinfo = root.find("appinfo")
        music = app.find("musicShareItem")
        dur = _as_int(_txt(music, "musicDuration")) if music is not None else None
        payload = {"kind": "music", "title": title, "desc": des, "url": url,
                   "appName": _txt(appinfo, "appname"), "appId": (app.attrib.get("appid") or "").strip(),
                   "durationSec": dur if dur and dur > 0 else None}
        return _flat(title, url, des) or title or "[音乐]", payload, "", "", None

    if sub == 5:
        payload = {"kind": "link", "title": title, "desc": des, "url": url,
                   "sourceUsername": _txt(app, "sourceusername"),
                   "sourceName": _txt(app, "sourcedisplayname")}
        return _flat(title, url, des) or title or "[链接]", payload, "", "", None

    if sub == 6:
        return _decode_file(sub, app, root, pid, ctx)

    if sub == 8:
        return _decode_emoji_card(sub, app, root, ctx)

    if sub == 17:
        payload = {"kind": "location_share", "title": title, "text": title}
        return title or "我发起了位置共享", payload, "", "", None

    if sub == 19:
        return _decode_merge(sub, app, root, pid, ctx)

    if sub in (33, 36):
        return _decode_miniprogram(sub, app, root, ctx)

    if sub == 51:
        return _decode_channel_feed(sub, app, root, ctx)

    if sub == 53:
        return _decode_solitaire(sub, app, root, ctx)

    if sub == 57:
        return _decode_quote(sub, app, root, ctx)

    if sub == 62:
        return _decode_pat(sub, app, root, ctx)

    if sub == 63:
        return _decode_channel_live(sub, app, root, ctx)

    if sub == 87:
        return _decode_announcement(sub, app, root, ctx)

    if sub == 2000:
        return _decode_transfer(sub, app, root, out, ctx)

    if sub == 2001:
        return _decode_redpacket(sub, app, root, out, ctx)

    if sub == 2003:  # no rows in the sample, but keep a sane branch
        return _decode_redpacket(sub, app, root, out, ctx)

    # 49/92 and any other unknown subtype: generic card + rawXml fallback.
    content = _flat(title, url, des) or title or "[应用消息]"
    payload = {"kind": "unknown", "rawType": sub, "title": title, "desc": des, "url": url,
               "text": content, "appType": _txt(app, "type"),
               "md5": (_txt(app, "md5") or "").lower()}
    ctx.stats["unknown_49"] += 1
    return content, payload, "", "", text


def _decode_10000(typ: int, text: str, ctx: "_Ctx"):
    """Return (content, payload, media_md5, media_name, raw_xml) for 10000."""
    s = text.strip()
    root = None
    if s.startswith("<") and ("<sysmsg" in s[:500] or s.startswith("<?xml")):
        root = _parse_xml(s, ctx)

    if root is not None and root.tag == "sysmsg":
        sys_type = root.attrib.get("type", "") or ""
        if sys_type == "revokemsg":
            node = root.find("revokemsg")
            body = _txt(node, "content") if node is not None else ""
            if not body and node is not None:
                body = _WS_RE.sub(" ", _node_text(node)).strip()
            rv = _as_int(_txt(node, "revoketime") if node is not None else None, 0) or 0
            payload = {"kind": "revoke", "text": body, "rawType": "revokemsg",
                       "revokeTime": rv if rv > 0 else None}
            return body or "[撤回消息]", payload, "", "", None

        if sys_type == "sysmsgtemplate":
            ct = root.find("sysmsgtemplate/content_template")
            if ct is not None:
                links: dict[str, str] = {}
                for l in ct.findall("link_list/link"):
                    name = l.attrib.get("name", "")
                    ltype = l.attrib.get("type", "")
                    members = [(_txt(m, "nickname") or _txt(m, "username"), _txt(m, "username"))
                               for m in l.findall("memberlist/member")]
                    if members:
                        sep = _txt(l, "separator") or "、"
                        link_text = sep.join([n for n, _ in members if n])
                    elif ltype.startswith("link_revoke"):
                        link_text = _txt(l, "title") or "撤销"
                    elif ltype == "link_plain":
                        link_text = _txt(l, "plain") or _txt(l, "title")
                    elif ltype == "link_history":
                        link_text = _txt(l, "title") or "聊天记录"
                    else:
                        link_text = _txt(l, "title") or _txt(l, "plain") or _txt(l, "nickname")
                    if name:
                        links[name] = link_text
                template = _txt(ct, "template") or _txt(ct, "plain")
                unresolved: list[str] = []

                def repl(m: re.Match[str]) -> str:
                    key = m.group(1)
                    if key in links:
                        return links[key]
                    unresolved.append(key)
                    return m.group(0)

                rendered = _VAR_RE.sub(repl, template)
                rendered = _WS_RE.sub(" ", rendered).strip()
                if unresolved:
                    ctx.stats["sysmsgtemplate_unresolved"] += len(unresolved)
                payload = {"kind": "group_event", "text": rendered, "rawType": "sysmsgtemplate",
                           "templateType": ct.attrib.get("type", ""), "template": template}
                return rendered or "[群聊系统消息]", payload, "", "", None

        if sys_type == "mmchatroomtopmsg":
            node = root.find("mmchatroomtopmsg")
            op = _as_int(_txt(node, "op"), 0) or 0
            operator = _txt(node, "username")
            nickname = _txt(node, "nickname") or (ctx.display.get(operator) or operator)
            if op == 1:
                body = f'"{nickname}"置顶了一条消息' if nickname else "群消息被置顶"
            elif op == 2:
                body = f'"{nickname}"取消置顶了一条消息' if nickname else "群消息被取消置顶"
            else:
                body = f'"{nickname}"更新了群置顶' if nickname else "群置顶状态更新"
            payload = {
                "kind": "topmsg", "text": body, "rawType": "mmchatroomtopmsg",
                "op": op, "operator": operator, "operatorName": nickname,
                "targetMsgId": _txt(node, "newmsgid"), "targetType": _as_int(_txt(node, "msgtype")),
                "topId": _txt(node, "id"), "room": _txt(node, "chatroomname"),
                "version": _as_int(_txt(root, "chatroominfoversion")),
                "derived": True,
            }
            return body, payload, "", "", None

        if sys_type == "paymsg":
            cnode = root.find("content")
            raw_pay = _node_text(cnode) if cnode is not None else ""
            body, _ = _clean_rich_text(raw_pay, ctx)
            href = ""
            m = re.search(r'href="([^"]+)"', raw_pay)
            if m:
                href = html.unescape(m.group(1))
            payload = {
                "kind": "paymsg", "text": body, "rawType": "paymsg",
                "href": href,
                "fromUsername": _query_param(href, "fromusername"),
                "transferId": _query_param(href, "transferid"),
                "transferMsgType": _as_int(_query_param(href, "transfer_msg_type")),
            }
            return body or "[支付提醒]", payload, "", "", None

        # unknown sysmsg type: readable text + retained rawXml (fallback)
        ctx.stats["unknown_10000_type"] += 1
        flat, _ = _clean_rich_text(_node_text(root), ctx)
        payload = {"kind": "other", "text": flat, "rawType": sys_type or None, "format": "xml"}
        return flat or "[系统消息]", payload, "", "", s[:8000]

    # 144 plain / HTML reminders (红包领取、朋友关系提醒、企业微信提示等)
    flat, had_html = _clean_rich_text(s, ctx)
    payload = {"kind": "other", "text": flat, "rawType": None,
               "format": "html" if had_html else "plain"}
    return flat or "[系统消息]", payload, "", "", None


def _decode_body(typ: int, sub: int, text: str, sender: str, session: str, out: bool,
                 pid: Any, local_id: int, ctx: "_Ctx"):
    """Decode one message body.  Returns (content, payload, media_md5, media_name, raw_xml)."""
    if typ == 1:
        return text, {"kind": "text", "text": text}, "", "", None

    if typ == 3:
        root = _parse_xml(text, ctx)
        attrs: dict[str, str] = {}
        if root is not None:
            img = root.find("img")
            if img is None and root.tag == "img":
                img = root
            if img is not None:
                attrs = dict(img.attrib)
        else:
            ctx.stats["image_parse_errors"] += 1
        raw_md5 = (attrs.get("md5") or "").strip().lower()
        md5 = _pid_md5(pid) or raw_md5
        payload = {
            "kind": "image", "md5": md5, "rawMd5": raw_md5,
            "width": _as_int(attrs.get("cdnthumbwidth")),
            "height": _as_int(attrs.get("cdnthumbheight")),
            "hdWidth": _as_int(attrs.get("cdnhdwidth")),
            "hdHeight": _as_int(attrs.get("cdnhdheight")),
            "size": _as_int(attrs.get("length")),
            "thumbSize": _as_int(attrs.get("cdnthumblength")),
            "file": None, "thumbFile": None, "originalFile": None, "avail": None,
        }
        content = f"[图片] {md5}".strip() if md5 else "[图片]"
        return content, payload, md5, "", None

    if typ == 34:
        root = _parse_xml(text, ctx)
        vm = root.find("voicemsg") if root is not None else None
        attrs = dict(vm.attrib) if vm is not None else {}
        if root is None:
            ctx.stats["voice_parse_errors"] += 1
        dur = _as_int(attrs.get("voicelength"))
        vi = ctx.voice.get((session, local_id))
        payload = {
            "kind": "voice", "durationMs": dur,
            "format": vi["format"] if vi else None,
            "file": None, "wavFile": None,
            "available": bool(vi and vi["size"] > 0),
            "size": vi["size"] if vi else None,
            "dataIndex": vi["dataIndex"] if vi else None,
            "voiceFormat": attrs.get("voiceformat", ""),
            "byteLength": _as_int(attrs.get("length")),
        }
        content = f"[语音] {dur}ms" if dur else "[语音]"
        return content, payload, "", "", None

    if typ == 42:
        root = _parse_xml(text, ctx)
        attrs = dict(root.attrib) if root is not None else {}
        if root is None:
            ctx.stats["card_parse_errors"] += 1
        nickname = attrs.get("nickname", "") or ""
        username = attrs.get("username", "") or ""
        content = "名片：" + (nickname or username or "未知")
        if nickname and username:
            content += f"（{username}）"
        payload = {
            "kind": "card", "username": username, "nickname": nickname,
            "alias": attrs.get("alias", ""), "fullpy": attrs.get("fullpy", ""),
            "shortpy": attrs.get("shortpy", ""), "province": attrs.get("province", ""),
            "city": attrs.get("city", ""), "sex": attrs.get("sex", ""),
            "sign": attrs.get("sign", ""), "scene": attrs.get("scene", ""),
            "bigHeadUrl": attrs.get("bigheadimgurl", ""),
            "smallHeadUrl": attrs.get("smallheadimgurl", ""),
            "certFlag": attrs.get("certflag", ""), "certInfo": attrs.get("certinfo", ""),
            "brandIconUrl": attrs.get("brandIconUrl", ""),
        }
        return content, payload, "", "", None

    if typ == 43:
        root = _parse_xml(text, ctx)
        attrs: dict[str, str] = {}
        if root is not None:
            vm = root.find("videomsg")
            if vm is None and root.tag == "videomsg":
                vm = root
            if vm is not None:
                attrs = dict(vm.attrib)
        else:
            ctx.stats["video_parse_errors"] += 1
        raw_md5 = (attrs.get("md5") or "").strip().lower()
        md5 = _pid_md5(pid) or raw_md5
        payload = {
            "kind": "video", "md5": md5, "rawMd5": raw_md5,
            "newMd5": (attrs.get("newmd5") or "").lower(),
            "rawMd5Attr": (attrs.get("rawmd5") or "").lower(),
            "durationSec": _as_int(attrs.get("playlength")),
            "size": _as_int(attrs.get("length")),
            "rawSize": _as_int(attrs.get("rawlength")),
            "width": _as_int(attrs.get("cdnthumbwidth")),
            "height": _as_int(attrs.get("cdnthumbheight")),
            "thumbSize": _as_int(attrs.get("cdnthumblength")),
            "file": None, "thumbFile": None, "avail": None,
        }
        content = f"[视频] {md5}".strip() if md5 else "[视频]"
        return content, payload, md5, "", None

    if typ == 47:
        root = _parse_xml(text, ctx)
        em = root.find("emoji") if root is not None else None
        attrs = dict(em.attrib) if em is not None else {}
        if root is None:
            ctx.stats["emoji_parse_errors"] += 1
        md5 = (attrs.get("md5") or "").strip().lower()
        payload = {
            "kind": "emoji", "md5": md5, "type": _as_int(attrs.get("type")),
            "width": _as_int(attrs.get("width")), "height": _as_int(attrs.get("height")),
            "size": _as_int(attrs.get("len")),
            "desc": attrs.get("desc", "") or "", "attachedText": attrs.get("attachedtext", "") or "",
            "productId": attrs.get("productid", "") or "", "designerId": attrs.get("designerid", "") or "",
            "file": None, "avail": None,
        }
        content = "[表情]"
        return content, payload, md5, "", None

    if typ == 48:
        root = _parse_xml(text, ctx)
        loc = root.find("location") if root is not None else None
        attrs = dict(loc.attrib) if loc is not None else {}
        if root is None:
            ctx.stats["location_parse_errors"] += 1
        label = attrs.get("label", "") or ""
        poiname = attrs.get("poiname", "") or ""
        payload = {
            "kind": "location",
            "lat": _as_float(attrs.get("x")), "lng": _as_float(attrs.get("y")),
            "label": label, "poiname": poiname, "poiid": attrs.get("poiid", "") or "",
            "city": attrs.get("cityname", "") or "", "adcode": attrs.get("adcode", "") or "",
            "scale": _as_int(attrs.get("scale")), "mapType": attrs.get("maptype", "") or "",
            "category": attrs.get("poiCategoryTips", "") or "",
            "businessHour": attrs.get("poiBusinessHour", "") or "",
            "phone": attrs.get("poiPhone", "") or "",
            "rawX": attrs.get("x", "") or "", "rawY": attrs.get("y", "") or "",
        }
        content = "[位置] " + (label or poiname or payload["city"] or "")
        content = content.strip()
        return content, payload, "", "", None

    if typ == 50:
        root = _parse_xml(text, ctx)
        vb = None
        if root is not None:
            vb = root.find("VoIPBubbleMsg")
            if vb is None and root.tag == "VoIPBubbleMsg":
                vb = root
        msg_el = vb.find("msg") if vb is not None else None
        body = _node_text(msg_el) if msg_el is not None else ""
        if not body and vb is not None:
            body = _WS_RE.sub(" ", _node_text(vb)).strip()
        dur_raw = _as_int(_txt(vb, "duration") if vb is not None else None, 0) or 0
        payload = {
            "kind": "call", "text": body,
            "msgType": _as_int(_txt(vb, "msg_type") if vb is not None else None),
            "durationMs": dur_raw if dur_raw > 0 else None,
            "durationRaw": dur_raw,
            "roomId": _txt(vb, "roomid") if vb is not None else "",
            "inviteId": _txt(vb, "inviteid") if vb is not None else "",
            "timestamp": _as_int(_txt(vb, "timestamp") if vb is not None else None),
            "callerMemberId": _txt(vb, "caller_memberid") if vb is not None else "",
            "calleeMemberId": _txt(vb, "callee_memberid") if vb is not None else "",
            "identity": _txt(vb, "identity") if vb is not None else "",
        }
        content = body or "音视频通话"
        return content, payload, "", "", None

    if typ == 49:
        return _decode_app(sub, text, sender, session, out, pid, ctx)

    if typ == 10000:
        return _decode_10000(typ, text, ctx)

    if typ in (37, 40, 51, 10002):
        flat, _ = _clean_rich_text(text, ctx)
        payload = {"kind": "system", "text": flat, "rawType": typ}
        return flat or "[系统消息]", payload, "", "", None

    # Anything unknown: never drop the row; keep readable text and rawXml if XML-ish.
    flat, _ = _clean_rich_text(text, ctx)
    payload = {"kind": "unknown", "type": typ, "subtype": sub, "text": flat}
    raw_xml = text[:8000] if _looks_like_xml(text) else None
    ctx.stats["unknown_type"] += 1
    return flat or "[消息]", payload, "", "", raw_xml


# ---------------------------------------------------------------------------
# preview
# ---------------------------------------------------------------------------

def _preview(m: dict) -> str:
    typ = int(m.get("type") or 0)
    sub = int(m.get("subtype") or 0)
    c = (m.get("content") or "").strip()
    p = m.get("payload") or {}
    if typ == 1:
        return c[:120]
    if typ == 3:
        return "[图片]"
    if typ == 34:
        mm = re.search(r"\[语音\]\s*(\d+)ms", c)
        sec = round(int(mm.group(1)) / 1000) if mm else 0
        return f"[语音] {sec}″" if sec else "[语音]"
    if typ == 43:
        return "[视频]"
    if typ == 47:
        return "[表情]"
    if typ == 48:
        return c or "[位置]"
    if typ == 50:
        return c or "[音视频通话]"
    if typ == 42:
        return c or "[名片]"
    if typ == 49:
        if sub == 6:
            return c or "[文件]"
        if sub in (2000, 2001, 2003):
            if p.get("kind") == "grouppay":
                return c[:120] or "群收款"
            return (c.split(" ｜ ")[0] if c else "") or ("微信红包" if sub == 2001 else "微信转账")
        if sub == 51:
            nick = p.get("nickname") or ""
            desc = p.get("desc") or ""
            return (f"[视频号] {nick}: {desc}" if nick or desc else c)[:120]
        if sub == 63:
            nick = p.get("nickname") or ""
            desc = p.get("desc") or ""
            return (f"[直播] {nick}: {desc}" if nick or desc else c)[:120]
        if sub in (5, 4, 8, 33, 36):
            return (c.split(" ｜ ")[0] if c else "") or ("[表情]" if sub == 8 else "[链接]")
        if sub == 19:
            return (c.split(" ｜ ")[0] if c else "") or "聊天记录"
        if sub == 57:
            return c[:120]
        if sub == 62:
            return c[:120] or "[拍一拍]"
        if sub == 87:
            return c[:120] or "[群公告]"
        if sub == 53:
            return (c.split("\n")[0] if c else "")[:120] or "[接龙]"
        if sub == 17:
            return c[:120] or "位置共享"
        return c[:120] or "[应用消息]"
    if typ in (10000, 10002, 40, 51):
        return c[:120] or "[系统消息]"
    return c[:120] or "[消息]"


# ---------------------------------------------------------------------------
# main builder
# ---------------------------------------------------------------------------

def _resolve_account_dir(decrypted_dir: Path | str) -> Path:
    d = Path(decrypted_dir).expanduser().resolve()
    if (d / "message").is_dir():
        return d
    if d.is_dir():
        cands = [p for p in d.iterdir() if p.is_dir() and (p / "message").is_dir()]
        if len(cands) == 1:
            return cands[0]
        if len(cands) > 1:
            raise ValueError(f"decrypted_dir 下有多个账号目录，请传入具体账号目录: {d}")
    if d.name == "message" and (d.parent / "message").is_dir():
        return d.parent
    raise FileNotFoundError(f"decrypted_dir 不是已解密账号目录（缺少 message/）: {d}")


def _discover_message_dbs(dec: Path) -> tuple[list[Path], list[Path]]:
    msg_dir = dec / "message"
    main, biz = [], []
    if msg_dir.is_dir():
        for p in sorted(msg_dir.iterdir()):
            if not p.is_file():
                continue
            name = p.name
            if re.fullmatch(r"message_\d+\.db", name):
                main.append(p)
            elif re.fullmatch(r"biz_message_\d+\.db", name):
                biz.append(p)
    # fall back to any message_*.db / biz_message_*.db not covered by the regex
    if not main and msg_dir.is_dir():
        main = sorted(p for p in msg_dir.glob("message_*.db")
                      if not p.name.startswith(("message_fts", "message_resource")))
    if not biz and msg_dir.is_dir():
        biz = sorted(msg_dir.glob("biz_message_*.db"))
    return main, biz


def _read_name2id(conn: sqlite3.Connection) -> dict[int, str]:
    out: dict[int, str] = {}
    if not _table_exists(conn, "Name2Id"):
        return out
    try:
        for r in conn.execute("SELECT rowid, user_name FROM Name2Id"):
            out[int(r[0])] = str(r[1] or "")
    except sqlite3.Error:
        pass
    return out


def _analysis_validation(report_dir: Path | None, *, cutoff: int | None,
                         main_count: int, main_sessions: int,
                         main_types: dict[str, int], raw_contacts: dict[str, dict],
                         owner: str) -> dict:
    """Compare raw-derived main counts with analysis.db.  Counts only, never content."""
    out: dict[str, Any] = {"available": False, "note": "report_dir 未提供或 analysis.db 不存在；未做对照"}
    if report_dir is None:
        return out
    db = report_dir / "analysis.db"
    if not db.is_file():
        out["note"] = f"analysis.db 不存在: {db}"
        return out
    try:
        conn = _open_ro(db)
    except sqlite3.Error as exc:
        out["note"] = f"analysis.db 打开失败: {exc}"
        return out
    try:
        where = " WHERE create_time <= ?" if cutoff is not None else ""
        params: tuple = (cutoff,) if cutoff is not None else ()
        a_messages = int(conn.execute(f"SELECT COUNT(*) FROM messages{where}", params).fetchone()[0])
        a_by_type: dict[str, int] = {}
        for r in conn.execute(
                f"SELECT type, subtype, COUNT(*) AS n FROM messages{where} GROUP BY type, subtype", params):
            a_by_type[f"{int(r[0] or 0)}/{int(r[1] or 0)}"] = int(r[2])
        a_sessions = int(conn.execute(
            f"SELECT COUNT(DISTINCT session_username) FROM messages{where}", params).fetchone()[0])
        a_contacts = int(conn.execute("SELECT COUNT(*) FROM contacts").fetchone()[0])
        a_contact_names = {str(r[0]) for r in conn.execute("SELECT username FROM contacts")}
        a_owner = ""
        try:
            row = conn.execute("SELECT value FROM meta WHERE key='owner'").fetchone()
            a_owner = str(row[0] or "") if row else ""
        except sqlite3.Error:
            pass
    except sqlite3.Error as exc:
        out["note"] = f"analysis.db 查询失败: {exc}"
        return out
    finally:
        conn.close()

    type_diffs = {}
    for key in sorted(set(a_by_type) | set(main_types)):
        a = a_by_type.get(key, 0)
        r = int(main_types.get(key, 0))
        if a != r:
            type_diffs[key] = {"analysis": a, "raw": r}
    raw_contact_names = set(raw_contacts)
    out = {
        "available": True,
        "note": "analysis.db 仅用于计数对照，未读取任何消息正文/内容作为数据源",
        "cutoff": cutoff,
        "messages": {"analysis": a_messages, "raw_main": main_count, "match": a_messages == main_count},
        "types": {"match": not type_diffs, "mismatches": type_diffs},
        "sessions_with_messages": {"analysis": a_sessions, "raw_main": main_sessions,
                                    "match": a_sessions == main_sessions},
        "contacts": {
            "analysis": a_contacts,
            "raw_contact_plus_stranger": len(raw_contacts),
            "match": a_contacts == len(raw_contacts),
            "analysis_only": sorted(a_contact_names - raw_contact_names),
            "raw_only": sorted(raw_contact_names - a_contact_names),
            "note": "analysis 的 contacts 额外含 2 个未落 raw contact 表的会话/发送者；raw 快照按需求只用 raw contact+stranger，并保留差异清单",
        },
        "owner": {"analysis_meta": a_owner, "raw_detected": owner, "match": (not a_owner) or a_owner == owner},
    }
    return out


def build_snapshot(decrypted_dir: Path | str, report_dir: Path | str | None = None, *,
                   cutoff: int | None = None,
                   package_id: str = "", package_name: str = "",
                   account_display: str = "") -> dict:
    """Build the raw M1 snapshot for one decrypted WeChat account directory.

    Parameters
    ----------
    decrypted_dir:
        Account directory containing ``message/``, ``contact/``, ``session/`` ...
        (e.g. ``decrypted/wechat/wxid_xxx_e356``).  A parent directory with a
        single account child is also accepted.
    report_dir:
        Optional report directory (``analysis.db``).  Used ONLY for count
        validation, never as a content source.
    cutoff:
        Epoch seconds; keep messages with ``create_time <= cutoff``.
    """
    t_start = time.perf_counter()
    dec = _resolve_account_dir(decrypted_dir)
    report_path = Path(report_dir).expanduser().resolve() if report_dir else None
    cutoff_i = int(cutoff) if cutoff else None

    ctx = _Ctx()
    warnings: list[str] = []
    stats: Counter = ctx.stats

    # 1. contacts / sessions / members / payments / voice / resources
    contacts = _load_contacts(dec, ctx)
    ctx.contacts = contacts
    ctx.display = {u: c["name"] for u, c in contacts.items()}
    session_meta = _load_sessions(dec, ctx)
    member_counts = _load_member_counts(dec, ctx)
    general_info = _load_general(dec, ctx)
    voice_info = _load_voice(dec, ctx)
    resource_info = _load_resources(dec, ctx)

    # 2. discover message shards and Name2Id maps
    main_dbs, biz_dbs = _discover_message_dbs(dec)
    if not main_dbs:
        raise FileNotFoundError(f"未找到 message/message_*.db: {dec}")
    main_conns: list[tuple[Path, sqlite3.Connection, dict[int, str], list[str]]] = []
    biz_conns: list[tuple[Path, sqlite3.Connection, dict[int, str], list[str]]] = []
    for dbp in main_dbs:
        conn = _open_ro(dbp)
        n2 = _read_name2id(conn)
        main_conns.append((dbp, conn, n2, _table_names(conn)))
    for dbp in biz_dbs:
        conn = _open_ro(dbp)
        n2 = _read_name2id(conn)
        biz_conns.append((dbp, conn, n2, _table_names(conn)))

    all_usernames: set[str] = set(contacts) | set(session_meta)
    for _, _, n2, _ in main_conns + biz_conns:
        all_usernames.update(u for u in n2.values() if u)
    ctx.known_usernames = all_usernames

    # media_0 Name2Id and general/resource username hints help hash -> username.
    for rel in ("message/media_0.db", "message/message_resource.db"):
        p = dec / rel
        if not p.is_file():
            continue
        try:
            c2 = _open_ro(p)
            try:
                names: list[str] = []
                if rel.endswith("media_0.db") and _table_exists(c2, "Name2Id"):
                    names = [str(r[0] or "") for r in c2.execute("SELECT user_name FROM Name2Id")]
                elif _table_exists(c2, "ChatName2Id"):
                    names = [str(r[0] or "") for r in c2.execute("SELECT user_name FROM ChatName2Id")]
                    if _table_exists(c2, "SenderName2Id"):
                        names += [str(r[0] or "") for r in c2.execute("SELECT user_name FROM SenderName2Id")]
                all_usernames.update(n for n in names if n)
            finally:
                c2.close()
        except sqlite3.Error:
            pass

    # 3. owner detection: account directory name (wxid_xxx_e356 -> wxid_xxx) is
    #    authoritative; analysis meta is a last-resort metadata fallback only.
    dir_name = dec.name
    cand = re.sub(r"_[0-9a-fA-F]{4}$", "", dir_name)
    owner = ""
    owner_source = ""
    for c in (cand, dir_name):
        if c and c in all_usernames:
            owner = c
            owner_source = "decrypted_dir_name"
            break
    if not owner and report_path is not None and (report_path / "analysis.db").is_file():
        try:
            ac = _open_ro(report_path / "analysis.db")
            try:
                row = ac.execute("SELECT value FROM meta WHERE key='owner'").fetchone()
                if row and row[0] and str(row[0]) in all_usernames:
                    owner = str(row[0])
                    owner_source = "analysis_meta_fallback"
            finally:
                ac.close()
        except sqlite3.Error:
            pass
    if not owner:
        warnings.append("未能从目录名/元数据确认 owner；is_out 可能全部为 false")
        owner_source = "unresolved"
    ctx.owner = owner
    owner_display = ""
    if owner:
        oc = contacts.get(owner)
        owner_display = (oc.get("name") if oc else "") or account_display or owner
    else:
        owner_display = account_display or ""
    ctx.owner_display = owner_display
    if owner:
        ctx.display.setdefault(owner, owner_display)
    else:
        ctx.display.setdefault("", "")

    # 4. hash -> username map (all shards share the same md5(username) convention)
    hash_to_user: dict[str, str] = {}
    for u in all_usernames:
        if u:
            hash_to_user[hashlib.md5(u.encode("utf-8")).hexdigest()] = u

    def resolve_table(table: str, n2: dict[int, str], is_biz: bool) -> str:
        h = table[4:] if table.startswith("Msg_") else table
        u = hash_to_user.get(h)
        if u:
            return u
        # fallback: a Msg table might be named differently in a future shard; keep
        # the hash as a stable synthetic session instead of dropping rows.
        return f"__unresolved_{'biz_' if is_biz else ''}{h}"

    # 5. iterate message rows
    by_session: dict[str, list[dict]] = defaultdict(list)
    session_sources: dict[str, set[str]] = defaultdict(set)
    main_sessions: set[str] = set()
    biz_sessions: set[str] = set()
    type_breakdown: Counter = Counter()
    main_type_breakdown: Counter = Counter()
    biz_type_breakdown: Counter = Counter()
    payload_kinds: Counter = Counter()
    bucket_counts: Counter = Counter()
    raw_counts = {"main": 0, "biz": 0}
    raw_session_sets: dict[str, set[str]] = {"main": set(), "biz": set()}
    table_unresolved: list[str] = []
    sender_unresolved = 0
    id_seen: dict[str, int] = defaultdict(int)
    duplicate_ids = 0
    xml_fallback_msgs = 0
    content_before_cutoff = 0
    for dbp, conn, n2, tables in main_conns + biz_conns:
        is_biz = dbp.name.startswith("biz_message_")
        source = "biz" if is_biz else "main"
        for table in tables:
            if not table.startswith("Msg_"):
                continue
            sess = resolve_table(table, n2, is_biz)
            if sess.startswith("__unresolved_"):
                table_unresolved.append(f"{dbp.name}:{table}")
            try:
                total_n = int(conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
            except sqlite3.Error:
                continue
            if total_n <= 0:
                continue
            raw_counts[source] += total_n
            raw_session_sets[source].add(sess)
            sql = (f'SELECT local_id,server_id,local_type,sort_seq,real_sender_id,create_time,'
                   f'message_content,compress_content,packed_info_data FROM "{table}"')
            params: tuple = ()
            if cutoff_i is not None:
                sql += " WHERE create_time <= ?"
                params = (cutoff_i,)
            try:
                cur = conn.execute(sql, params)
            except sqlite3.Error:
                continue
            for r in cur:
                local_id = _as_int(r["local_id"], 0) or 0
                server_id_int = _as_int(r["server_id"], 0) or 0
                local_type = _as_int(r["local_type"], 0) or 0
                sort_seq = _as_int(r["sort_seq"], 0) or 0
                create_time = _as_int(r["create_time"], 0) or 0
                typ = local_type & 0xFFFFFFFF
                sub = local_type >> 32
                rid = _as_int(r["real_sender_id"], 0) or 0
                sender = n2.get(rid, "")
                if rid and rid not in n2:
                    sender_unresolved += 1
                elif not sender:
                    stats["sender_empty"] += 1
                is_out = bool(owner and sender == owner)
                try:
                    text, form = _decode_content(r["message_content"], r["compress_content"])
                except _DecodeError:
                    stats["decode_errors"] += 1
                    text, form = "", "error"
                stats[f"form:{form}"] += 1
                try:
                    text, _pre = _strip_prefix(text, sender, sess, ctx)
                except Exception:
                    stats["prefix_error"] += 1
                try:
                    content, payload, media_md5, media_name, raw_xml = _decode_body(
                        typ, sub, text, sender, sess, is_out,
                        r["packed_info_data"], local_id, ctx)
                except Exception as exc:  # never lose a row because of a parser bug
                    stats["decode_body_errors"] += 1
                    warnings.append(f"消息解码异常 {sess}|{local_id}: {type(exc).__name__}: {exc}")
                    content = "[消息解码失败]"
                    payload = {"kind": "error", "type": typ, "subtype": sub,
                               "error": f"{type(exc).__name__}: {exc}"}
                    media_md5, media_name, raw_xml = "", "", None
                sender_name = ""
                if sender:
                    if sender == owner:
                        sender_name = owner_display
                    else:
                        sender_name = ctx.display.get(sender) or sender
                msg = {
                    "id": "",  # filled during merge/uniqueness pass
                    "local_id": local_id,
                    "session": sess,
                    "sender": sender,
                    "sender_name": sender_name,
                    "type": typ,
                    "subtype": sub,
                    "time": create_time,
                    "content": content,
                    "out": is_out,
                    "media_md5": media_md5 or "",
                    "media_name": media_name or "",
                    "server_id": str(server_id_int),
                    "sort_seq": sort_seq,
                    "payload": payload,
                    "source": source,
                }
                if raw_xml:
                    msg["rawXml"] = raw_xml
                    xml_fallback_msgs += 1
                res = ctx.resources.get((sess, local_id))
                if res:
                    msg["resource"] = res
                by_session[sess].append(msg)
                session_sources[sess].add(source)
                if source == "main":
                    main_sessions.add(sess)
                else:
                    biz_sessions.add(sess)
                type_breakdown[f"{typ}/{sub}"] += 1
                if source == "main":
                    main_type_breakdown[f"{typ}/{sub}"] += 1
                else:
                    biz_type_breakdown[f"{typ}/{sub}"] += 1
                payload_kinds[payload.get("kind", "?")] += 1
                bucket = _bucket_type(typ, sub)
                bucket_counts[bucket] += 1
    for _, conn, _, _ in main_conns + biz_conns:
        try:
            conn.close()
        except sqlite3.Error:
            pass
    if table_unresolved:
        warnings.append(f"{len(table_unresolved)} 个 Msg_ 表无法通过 md5(username) 反查会话: {table_unresolved[:5]}")
    if sender_unresolved:
        warnings.append(f"{sender_unresolved} 条消息的 real_sender_id 未解析到 sender")
    if stats["decode_errors"]:
        warnings.append(f"{stats['decode_errors']} 条消息正文解码失败（内容可能为空）")
    if xml_fallback_msgs:
        warnings.append(f"{xml_fallback_msgs} 条消息保留了 rawXml 兜底（主要是未知 49/92）")

    # 6. merge, sort and assign globally unique string ids
    #    sort: sort_seq (ms) -> server_id numeric -> create_time -> local_id.
    total_ids = 0
    for sess, msgs in by_session.items():
        msgs.sort(key=lambda m: (m["sort_seq"], int(m["server_id"] or 0), m["time"], m["local_id"]))
        seen: set[str] = set()
        for m in msgs:
            base = f"{sess}|{m['local_id']}"
            mid = base
            if mid in seen:
                duplicate_ids += 1
                n = 2
                while f"{base}|{n}" in seen:
                    n += 1
                mid = f"{base}|{n}"
            seen.add(mid)
            m["id"] = mid
            total_ids += 1
        # stable source order for tie debug is implicit; no extra field needed.
    if duplicate_ids:
        warnings.append(f"{duplicate_ids} 条消息的 <session>|<local_id> 冲突，已追加序号保证 id 唯一")

    # 7. quote backlinks: map server_id -> message id inside each session.
    quote_total = 0
    quote_matched = 0
    for sess, msgs in by_session.items():
        sid_to_id: dict[str, str] = {}
        for m in msgs:
            if m["server_id"] and m["server_id"] != "0":
                sid_to_id.setdefault(m["server_id"], m["id"])
        for m in msgs:
            p = m.get("payload") or {}
            if p.get("kind") != "quote":
                continue
            quote_total += 1
            refer = p.get("refer")
            if not refer:
                continue
            target = sid_to_id.get(str(refer.get("svrid") or ""))
            if target:
                refer["matched"] = True
                refer["targetId"] = target
                quote_matched += 1

    # 8. sessions
    sessions: list[dict] = []
    all_session_usernames = set(by_session)
    for sess, msgs in by_session.items():
        ci = contacts.get(sess)
        is_group = sess.endswith("@chatroom")
        last = msgs[-1]
        preview = _preview(last)
        if (is_group and not last.get("out") and last.get("type") not in (10000, 10002, 40, 51)
                and last.get("sender") and last.get("sender") != sess):
            who = last.get("sender_name") or ctx.display.get(last.get("sender", ""), "") or last.get("sender", "")
            if who:
                preview = f"{who}: {preview}"
        preview = preview[:120]
        sm = session_meta.get(sess)
        in_session_table = sm is not None
        sort_time = int(sm["sort_timestamp"]) if sm else int(last.get("time") or 0)
        unread = int(sm["unread_count"]) if sm else 0
        kind = _kind_of(sess, (ci or {}).get("local_type"), biz=sess in biz_sessions)
        # name: remark > nickname > username; for missing raw contact fall back to username
        if ci:
            name = ci["name"]
            name_source = "contact"
        else:
            name = sess
            name_source = "username_fallback"
        if is_group:
            member_count = int(member_counts[sess]) if sess in member_counts else None
            has_member_list = sess in member_counts
        else:
            member_count = None
            has_member_list = False
        f = int((ci or {}).get("flag") or 0)
        notify = int((ci or {}).get("chat_room_notify") or 0)
        # State toggle experiment (工作台/研究/状态字段对照实验.md, 2026-12-16):
        #   * group pinned = flag & 2048  (toggle-verified)
        #   * group muted  = chat_room_notify == 0  (toggle-verified)
        #   * single-chat pinned/muted were NOT toggle-tested.  The baseline
        #     screenshot's top pinned rows all carry flag&2048 (incl. single
        #     chats), so we keep the candidate value for pinned and flag the
        #     confidence per row; single-chat muted stays null (unknown).
        pinned = bool(f & 2048)
        muted: bool | None = (notify == 0) if is_group else None
        pinned_confirmed = bool(is_group)
        muted_confirmed = bool(is_group)
        status_raw = int((sm or {}).get("status", 0) or 0)
        # 折叠的群聊：这批会话在 SessionTable 里 status != 0（本机 7 个：
        # status=2/4/6，且全部是已免打扰的群）；微信 4.x 把它作为会话级状态
        # 保存，会话列表默认把它折叠为“折叠的群聊”入口。没有 status 的会话
        # 不标为 folded。普通置顶/免打扰不会改 status。
        folded = bool(is_group and status_raw != 0 and muted is True)
        srow = {
            "username": sess,
            "name": name,
            "title": name,
            "kind": kind,
            "is_group": is_group,
            "count": len(msgs),
            "last_time": int(last.get("time") or 0),
            "sort_time": sort_time,
            "sort_timestamp": sort_time,
            "last_timestamp": int((sm or {}).get("last_timestamp", 0) or 0),
            "unread": unread,
            "unread_count": unread,
            "member_count": member_count,
            "has_member_list": has_member_list,
            "pinned": pinned,
            "muted": muted,
            "pinned_confirmed": pinned_confirmed,
            "muted_confirmed": muted_confirmed,
            "pinned_candidate": bool(f & 2048),
            "muted_candidate": bool(is_group and (ci is not None) and notify == 0),
            "preview": preview,
            "preview_out": bool(last.get("out")),
            "avatar": None,
            "name_source": name_source,
            "in_session_table": in_session_table,
            "sources": sorted(session_sources.get(sess, set())),
            "summary": (sm or {}).get("summary", ""),
            "draft": (sm or {}).get("draft", ""),
            "is_hidden": int((sm or {}).get("is_hidden", 0) or 0),
            "status": status_raw,
            "status_raw": status_raw,
            "folded": folded,
            "is_folded": folded,
            "folded_basis": "SessionTable.status!=0 & muted group; toggle-unverified" if folded else "",
            "folded_confirmed": False if folded else None,
            "fold_candidate_flag28": bool(is_group and (f & 0x10000000)),
            "last_sender_display_name": (sm or {}).get("last_sender_display_name", ""),
            "session_type": int((sm or {}).get("type", 0) or 0),
            "last_msg_type": int((sm or {}).get("last_msg_type", 0) or 0),
            "last_msg_sub_type": int((sm or {}).get("last_msg_sub_type", 0) or 0),
            "last_msg_locald_id": int((sm or {}).get("last_msg_locald_id", 0) or 0),
            "last_clear_unread_timestamp": int((sm or {}).get("last_clear_unread_timestamp", 0) or 0),
            "unread_first_msg_srv_id": str((sm or {}).get("unread_first_msg_srv_id", "") or ""),
            "unread_first_pat_msg_local_id": int((sm or {}).get("unread_first_pat_msg_local_id", 0) or 0),
            "unread_first_pat_msg_sort_seq": int((sm or {}).get("unread_first_pat_msg_sort_seq", 0) or 0),
        }
        if not in_session_table:
            warnings.append(f"会话 {sess} 不在 SessionTable：unread=0，sort_time 回退 last_time")
        if not ci:
            warnings.append(f"会话 {sess} 不在 raw contact/stranger：name 回退 username")
        sessions.append(srow)

    def _session_sort_key(s: dict):
        st = int(s.get("sort_time") or 0)
        if cutoff_i is not None:
            st = int(s.get("last_time") or 0)
        return (0 if s.get("pinned") else 1, -st, -int(s.get("last_time") or 0), s["username"])

    sessions.sort(key=_session_sort_key)

    # 9. meta / validation
    all_times = [int(m["time"]) for msgs in by_session.values() for m in msgs if m.get("time")]
    data_first = min(all_times) if all_times else 0
    data_last = max(all_times) if all_times else 0
    msg_count = sum(len(v) for v in by_session.values())
    unread_total = sum(int(s["unread"]) for s in sessions)
    group_count = sum(1 for s in sessions if s["is_group"])
    pinned_count = sum(1 for s in sessions if s["pinned"])
    muted_count = sum(1 for s in sessions if s["muted"] is True)
    folded_count = sum(1 for s in sessions if s.get("folded"))
    folded_unread_total = sum(int(s.get("unread") or 0) for s in sessions if s.get("folded"))
    unread_session_count = sum(1 for s in sessions if int(s.get("unread") or 0) > 0)
    # SessionTable 还有 3 个“无 Msg 表”的聚合入口（@placeholder_foldgroup 434、
    # brandsessionholder 78、brandservicesessionholder 120）。它们不是普通会话，
    # 旧快照在消息表驱动循环里把它们丢了；这里原样记录，保证总未读对得上：
    # 14,237 + 632 = 14,869 = SUM(SessionTable.unread_count)。
    aggregate_entries: list[dict] = []
    for _sess, _sm in (session_meta or {}).items():
        if _sess in by_session:
            continue
        _uc = int((_sm or {}).get("unread_count", 0) or 0)
        _special = _sess in ("@placeholder_foldgroup", "brandsessionholder", "brandservicesessionholder")
        if not _uc and not _special:
            continue
        aggregate_entries.append({
            "username": _sess,
            "role": "foldgroup_entry" if _sess == "@placeholder_foldgroup" else (
                "brand_session_holder" if _sess == "brandsessionholder" else (
                    "brand_service_session_holder" if _sess == "brandservicesessionholder" else "aggregate")),
            "unread_count": _uc,
            "status": int((_sm or {}).get("status", 0) or 0),
            "sort_timestamp": int((_sm or {}).get("sort_timestamp", 0) or 0),
            "last_timestamp": int((_sm or {}).get("last_timestamp", 0) or 0),
            "last_msg_type": int((_sm or {}).get("last_msg_type", 0) or 0),
            "last_msg_locald_id": int((_sm or {}).get("last_msg_locald_id", 0) or 0),
            "last_sender_display_name": str((_sm or {}).get("last_sender_display_name", "") or ""),
            "note": "无 Msg 表的聚合入口；未作为普通会话还原；unread_count 原样保留",
        })
    aggregate_entries.sort(key=lambda x: -int(x.get("unread_count") or 0))
    aggregate_unread_total = sum(int(x.get("unread_count") or 0) for x in aggregate_entries)
    folded_placeholder = next((x for x in aggregate_entries if x["username"] == "@placeholder_foldgroup"), None)
    other_aggregate_entries = [x for x in aggregate_entries if x["username"] != "@placeholder_foldgroup"]
    unread_grand_total = sum(int((v or {}).get("unread_count", 0) or 0) for v in (session_meta or {}).values())
    unread_grand_session_count = sum(1 for v in (session_meta or {}).values() if int((v or {}).get("unread_count", 0) or 0) > 0)
    pinned_group_count = sum(1 for s in sessions if s["pinned"] and s["is_group"])
    pinned_single_candidate_count = sum(1 for s in sessions if s["pinned"] and not s["is_group"])
    members_with_list = sum(1 for s in sessions if s["is_group"] and s["has_member_list"])
    raw_message_count = raw_counts["main"] + raw_counts["biz"]
    raw_session_count = len(raw_session_sets["main"] | raw_session_sets["biz"])
    analysis_check = _analysis_validation(
        report_path, cutoff=cutoff_i,
        main_count=int(sum(main_type_breakdown.values())),
        main_sessions=len(main_sessions), main_types=dict(main_type_breakdown),
        raw_contacts=contacts, owner=owner)

    # resource match summary
    res_matched_msgs = sum(1 for msgs in by_session.values() for m in msgs if m.get("resource"))
    res_matched_info = sum(int(m["resource"].get("infoCount", 0)) for msgs in by_session.values()
                           for m in msgs if m.get("resource"))
    resource_meta = {
        "info": resource_info.get("info", 0),
        "details": resource_info.get("details", 0),
        "matched_messages": res_matched_msgs,
        "matched_info": res_matched_info,
        "unmatched_info": max(0, int(resource_info.get("info", 0)) - res_matched_info),
    }

    # voice match summary against the retained messages
    voice_msgs = [m for msgs in by_session.values() for m in msgs if m["type"] == 34]
    voice_matched = sum(1 for m in voice_msgs if (m.get("payload") or {}).get("available"))
    voice_meta = {
        "voice_info_rows": voice_info.get("rows", 0),
        "voice_messages": len(voice_msgs),
        "matched": voice_matched,
        "unmatched": len(voice_msgs) - voice_matched,
        "formats": voice_info.get("formats", {}),
        "total_bytes": voice_info.get("total_bytes", 0),
    }

    # extra data-quality notes that are expected for this sample (not failures)
    _app33_no_id = sum(
        1 for msgs in by_session.values() for m in msgs
        if m["type"] == 49 and m["subtype"] == 33 and not (m.get("payload") or {}).get("appId"))
    if _app33_no_id:
        warnings.append(f"{_app33_no_id} 条 49/33 的 weappinfo.appid 为空（title/pagePath 仍有）")
    _biz_missing_sender = len({
        m["sender"] for msgs in by_session.values() for m in msgs
        if m.get("source") == "biz" and m.get("sender") and m["sender"] not in contacts})
    if _biz_missing_sender:
        warnings.append(f"{_biz_missing_sender} 个 biz 发送者不在 contact/stranger：sender_name 回退 username")
    warnings.append("49/36 (31) 与 49/8 (37) 的语义与 audit/旧类型表不同：36 为文档/小程序卡，8 为表情卡；详见 meta.m1_notes")

    all_types = dict(sorted(type_breakdown.items(), key=lambda kv: (-kv[1], kv[0])))
    main_types_sorted = dict(sorted(main_type_breakdown.items(), key=lambda kv: (-kv[1], kv[0])))
    biz_types_sorted = dict(sorted(biz_type_breakdown.items(), key=lambda kv: (-kv[1], kv[0])))

    meta = {
        "schema": SCHEMA,
        "schema_version": 1,
        "source": "raw_decrypted",
        "source_decrypted": dec.name,
        "package_id": package_id,
        "package_name": package_name or (report_path.name if report_path else dec.name),
        "account": owner,
        "account_display": account_display or owner_display or owner,
        "owner_display_name": owner_display,
        "owner_source": owner_source,
        "source_report": report_path.name if report_path else "",
        "generated_at": _now_text(),
        "cutoff": cutoff_i,
        "cutoff_text": _iso(cutoff_i) if cutoff_i else "",
        "exported_cutoff": bool(cutoff_i),
        "data_first": _iso(data_first),
        "data_last": _iso(data_last),
        "data_range": {
            "first_ts": data_first or None,
            "last_ts": data_last or None,
            "first": _iso(data_first),
            "last": _iso(data_last),
        },
        "message_count": msg_count,
        "raw_message_count": raw_message_count,
        "cutoff_removed": max(0, raw_message_count - msg_count),
        "session_count": len(sessions),
        "raw_session_count": raw_session_count,
        "contact_count": len(contacts),
        "group_count": group_count,
        "groups_with_member_list": members_with_list,
        "unread_total": unread_total,
        "unread_session_count": unread_session_count,
        "unread_grand_total": unread_grand_total,
        "unread_grand_session_count": unread_grand_session_count,
        "aggregate_unread_total": aggregate_unread_total,
        "aggregate_entries": aggregate_entries,
        "folded_placeholder": folded_placeholder,
        "other_aggregate_entries": other_aggregate_entries,
        "pinned_count": pinned_count,
        "pinned_group_count": pinned_group_count,
        "pinned_single_candidate_count": pinned_single_candidate_count,
        "muted_count": muted_count,
        "folded_count": folded_count,
        "folded_unread_total": folded_unread_total,
        "type_counts": {
            "text": int(bucket_counts.get("text", 0)),
            "image": int(bucket_counts.get("image", 0)),
            "voice": int(bucket_counts.get("voice", 0)),
            "video": int(bucket_counts.get("video", 0)),
            "file": int(bucket_counts.get("file", 0)),
            "transfer": int(bucket_counts.get("transfer", 0)),
            "system": int(bucket_counts.get("system", 0)),
            "other": int(bucket_counts.get("other", 0)),
        },
        "type_breakdown": all_types,
        "payload_kinds": dict(sorted(payload_kinds.items(), key=lambda kv: (-kv[1], kv[0]))),
        "counts": {
            "messages": msg_count,
            "messages_main": int(sum(main_type_breakdown.values())),
            "messages_biz": int(sum(biz_type_breakdown.values())),
            "sessions": len(sessions),
            "sessions_main": len(main_sessions),
            "sessions_biz": len(biz_sessions),
            "sessions_overlap": len(main_sessions & biz_sessions),
            "contacts": len(contacts),
            "groups": group_count,
        },
        "by_source": {
            "main": {
                "messages": int(sum(main_type_breakdown.values())),
                "sessions": len(main_sessions),
                "type_breakdown": main_types_sorted,
            },
            "biz": {
                "messages": int(sum(biz_type_breakdown.values())),
                "sessions": len(biz_sessions),
                "type_breakdown": biz_types_sorted,
            },
        },
        "raw_counts": {
            "messages_main": raw_counts["main"],
            "messages_biz": raw_counts["biz"],
            "messages_total": raw_message_count,
            "sessions_main": len(raw_session_sets["main"]),
            "sessions_biz": len(raw_session_sets["biz"]),
        },
        "decode": {
            "zstd_decompressed": int(stats.get("form:zstd", 0)),
            "plain_str": int(stats.get("form:str", 0)),
            "plain_bytes": int(stats.get("form:bytes", 0)),
            "empty": int(stats.get("form:empty", 0)),
            "decode_errors": int(stats.get("decode_errors", 0)),
            "prefix_stripped": int(stats.get("prefix_stripped", 0)),
            "xml_control_sanitized": int(stats.get("xml_control_sanitized", 0)),
            "raw_xml_fallbacks": xml_fallback_msgs,
            "unknown_49": int(stats.get("unknown_49", 0)),
            "unknown_type": int(stats.get("unknown_type", 0)),
            "app_parse_fallback": int(stats.get("app_parse_fallback", 0)),
            "sysmsgtemplate_unresolved": int(stats.get("sysmsgtemplate_unresolved", 0)),
            "decode_body_errors": int(stats.get("decode_body_errors", 0)),
            "sender_unresolved": sender_unresolved,
            "sender_empty": int(stats.get("sender_empty", 0)),
            "table_unresolved": len(table_unresolved),
            "duplicate_ids_resolved": duplicate_ids,
        },
        "quotes": {"total": quote_total, "backlinked": quote_matched,
                   "unmatched": quote_total - quote_matched},
        "media_resource": resource_meta,
        "voice": voice_meta,
        "payments": {
            "transfer_messages": sum(1 for msgs in by_session.values() for m in msgs
                                     if (m.get("payload") or {}).get("kind") == "transfer"),
            "redpacket_messages": sum(1 for msgs in by_session.values() for m in msgs
                                      if (m.get("payload") or {}).get("kind") == "redpacket"),
            "grouppay_messages": sum(1 for msgs in by_session.values() for m in msgs
                                     if (m.get("payload") or {}).get("kind") == "grouppay"),
            "transfer_table_rows": general_info.get("transfer_rows", 0),
            "red_envelope_table_rows": general_info.get("red_rows", 0),
            "group_pay_table_rows": general_info.get("group_pay_rows", 0),
        },
        "status_fields": {
            "pinned": {
                "value_in_snapshot": "pinned",
                "candidate_field": "contact.flag & 2048",
                "confirmed": "group only (toggle-verified); single-chat is a candidate",
                "evidence": "工作台/研究/状态字段对照实验.md：群 flag 2→2050→2 随置顶 ON/OFF 变化，且 sort_timestamp 被写为操作时间；单聊未做开关实验。",
                "single_chat_note": "参考截图 01 会话页顶部 8 行全部是 flag&2048 会话（含 1 个单聊），且呈置顶区形态，因此快照保留全量候选 bool 并把 pinned_confirmed 仅标为群聊 true。若单聊实验推翻该假设，UI 可只对 pinned_confirmed 的会话显示置顶。",
            },
            "muted": {
                "value_in_snapshot": "muted",
                "candidate_field": "is_group and contact.chat_room_notify == 0",
                "confirmed": "group only (toggle-verified); single-chat is not applied",
                "evidence": "状态字段对照实验：群 chat_room_notify 1→0→1 随免打扰 ON/OFF 变化；单聊未测。",
                "single_chat_note": "非群聊的 muted 置为 null（未知）；contacts 中保留原始 chat_room_notify 供后续实验。",
            },
            "unread": {
                "value_in_snapshot": "unread",
                "field": "SessionTable.unread_count",
                "confirmed": "strongly supported (6/6 red-dot observations; no toggle test)",
                "note": "提取时本机快照原值；cutoff 不回算未读。",
            },
            "member_count": {
                "field": "chatroom_member count (contact.id join)",
                "note": "150 群有成员表；本次有消息的 62 个群全部有成员数。",
            },
        },
        "m1_notes": {
            "media_bodies": "本管线不拷贝媒体；payload 中 file/thumbFile/avail 为 None，待媒体快照索引按 media_md5 / (session, local_id) / media_name 回填。",
            "cutoff": "按 create_time <= cutoff 过滤；会话按保留消息重建 preview/count/last_time，若 0 条则移除；unread/sort_time/member_count 保留提取时原值；有 cutoff 时列表排序改用 last_time（与 M0 enrich 兼容）。",
            "contacts": "contacts 只取 raw contact + stranger；不加入仅有消息的观察账号（analysis 多 2 个）。sender_name 对缺失联系人回退 username。",
            "message_resource": "resource 字段是 raw message_resource 的 Info/Detail 摘要（type/status/size），不是媒体文件存在性结论。",
            "media_md5": "3/43 用 packed_info_data 的 32hex（与 *_t.dat / MP4 文件名一致）；47 为 emoji md5；49/8 为 emoticonmd5；file 的 md5 放在 payload.md5，media_md5 留空（与 M0 一致）。",
            "type_49_36": "audit 将 49/36 归为视频号，但本包 31 条 36 无 finderFeed/finderLive，均为腾讯文档/金山文档/京东/美团等 weappinfo 文档/小程序卡片，按实际数据落 miniprogram；49/51 为 finderFeed，49/63 为 finderLive。",
            "type_49_8": "audit/旧表把 49/8 标为小程序卡片，但 37 条 raw 无 weappinfo，仅 emoticonmd5 + emojiinfo（md5/CDN），按 emoji 卡片解析；media_md5=emoticonmd5。",
            "type_49_19": "audit 的 677 个 dataitem 未能复现：122 条 recorditem → 643 个顶层 dataitem（与 datalist@count 全部一致）+ 50 个嵌套在 datatype=17 的 recordxml 中 = 693 个（650 个唯一 dataid）。快照 items 为顶层 643，嵌套在 items[].items（50），totalItemCount=693；未按 677 凑数。",
            "type_49_33_appid": "989 条 49/33 中 2 条 weappinfo.appid 为空（title/pagePath 仍有，不臆造 appId）。",
            "type_49_5": "3 条 biz 49/5 的 <title> 是 weapp_text_link HTML（含 data-miniprogram-* 锚点），已转成可读文本（含锚点文字）再进 content/title；其余 <https://...> 是文字数据，保留。",
            "type_49_87": "content 用 textannouncement（不是 M0 的 URL）。",
            "type_49_2001": "6 条含 <newaa> 为群收款，按 XML 计算 amount/totalAmount/payerCount/paidCount/memo；其余 44 条按 URL sendid 关联 redEnvelopeTable。",
            "type_10000": "1240 条 = 652 revoke + 427 group_event + 9 topmsg + 8 paymsg + 144 other（纯文本/HTML 提醒）；topmsg 的文案按 op/username 推导（derived=true），原库无现成文案。",
            "status_experiment": "状态字段对照实验（2026-12-16）确认：群 pinned=flag&2048、群 muted=chat_room_notify==0；单聊未做开关实验，pinned 仍按候选保留（参考截图顶部 8 行全为 flag&2048，含 1 个单聊），muted 为 null；每行 pinned_confirmed / muted_confirmed 标注确认级别。unread 直接取 SessionTable.unread_count。",
        },
        "validation": analysis_check,
        "warnings": warnings,
        "wechat_baseline": WECHAT_BASELINE,
        "read_only": True,
    }

    # 10. messages dict ordered like the session list; every session present.
    messages_out = {s["username"]: by_session[s["username"]] for s in sessions}

    snapshot = {
        "schema": SCHEMA,
        "meta": meta,
        "owner": owner,
        "contacts": contacts,
        "sessions": sessions,
        "messages": messages_out,
    }
    meta["build_seconds"] = round(time.perf_counter() - t_start, 3)
    return snapshot


def _bucket_type(typ: int, sub: int) -> str:
    if typ == 1:
        return "text"
    if typ == 3:
        return "image"
    if typ == 34:
        return "voice"
    if typ == 43:
        return "video"
    if typ == 49 and sub == 6:
        return "file"
    if typ == 49 and sub in (2000, 2001, 2003):
        return "transfer"
    if typ in (10000, 10002, 40, 51):
        return "system"
    return "other"


def snapshot_to_js(snapshot: dict, var: str = "window.WECHAT_RESTORE") -> str:
    """Serialize as a local JS script (file:// safe, no fetch)."""
    import json
    payload = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
    payload = payload.replace("</script", "<\\/script")
    return f"{var} = {payload};\n"


__all__ = ["build_snapshot", "snapshot_to_js", "SCHEMA", "WECHAT_BASELINE"]
