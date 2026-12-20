# -*- coding: utf-8 -*-
"""Build the read-only, self-contained data snapshot for 微信还原.

M0 starts from the normalized ``analysis.db`` of one 微信数据包.  It is
intentionally read-only and deterministic; raw decrypted databases remain the
source of truth and can enrich fields that analysis.db does not carry.
"""
from __future__ import annotations

import html
import json
import re
import sqlite3
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any

from . import paths


_INCOMING_PREFIX = re.compile(r"^wxid_[A-Za-z0-9_\-]+:\n")


def strip_incoming_prefix(content: str) -> str:
    """Remove the serialized ``wxid_xxx:\\n`` prefix on group incoming text.

    Those messages already have ``sender_username`` populated; keeping the
    prefix would make the restored chat bubble show a raw internal id.
    """
    return _INCOMING_PREFIX.sub("", content or "", count=1)


def _iso(ts: Any) -> str:
    if not ts:
        return ""
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, OSError, OverflowError, TypeError):
        return ""


def _short_name(username: str, nickname: str = "", remark: str = "") -> str:
    u = username or ""
    label = (remark or nickname or "").strip()
    if not label or label == u:
        return u
    return label


def clean_system_text(content: str) -> str:
    """Turn system-message XML into one short human line for display."""
    s = (content or "").strip()
    if not s or "<" not in s:
        return s
    if "sysmsg" in s[:120] or s.startswith("<?xml"):
        try:
            root = ET.fromstring(s)
            # revokemsg / paymsg etc have a meaningful <content> or template.
            chunks = []
            for el in root.iter():
                tag = el.tag.split("}")[-1]
                if tag in ("content", "template"):
                    txt = "".join(el.itertext()).strip()
                    if txt:
                        chunks.append(txt)
            if chunks:
                line = " ".join(chunks)
                line = re.sub(r"\s+", " ", line).strip()
                return line[:500]
            line = "".join(root.itertext()).strip()
            line = re.sub(r"\s+", " ", line)
            return line[:500]
        except ET.ParseError:
            pass
    # HTML fragments (e.g. SystemMessages/... anchors) and odd text envelopes.
    plain = re.sub(r"<[^>]+>", " ", s)
    plain = html.unescape(plain)
    plain = re.sub(r"\s+", " ", plain).strip()
    return plain[:500]


def _preview(m: dict) -> str:
    typ, sub = int(m.get("type") or 0), int(m.get("subtype") or 0)
    c = (m.get("content") or "").strip()
    if typ == 1:
        return c[:120]
    if typ == 3:
        return "[图片]"
    if typ == 34:
        mm = re.search(r"\[语音\]\s*(\d+)ms", c)
        sec = round(int(mm.group(1)) / 1000) if mm else 0
        return f"[语音] {sec}\"" if sec else "[语音]"
    if typ == 43:
        return "[视频]"
    if typ == 47:
        return "[表情]"
    if typ == 48:
        return "[位置]"
    if typ == 50:
        return "[音视频通话]"
    if typ == 42:
        return c or "[名片]"
    if typ == 49:
        if sub == 6:
            return c or "[文件]"
        if sub in (2000, 2001, 2003):
            return c.split(" ｜ ")[0] if c else "微信转账"
        if sub in (5, 8, 33, 36, 51):
            return (c.split(" ｜ ")[0] if c else "") or "[链接]"
        return c or "[应用消息]"
    if typ in (37, 40, 51, 10000, 10002):
        return c or "[系统消息]"
    return c or "[消息]"


def _connect_ro(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db.as_posix()}?immutable=1", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def enrich_snapshot(snapshot: dict, decrypted_dir: Path | str | None,
                    cutoff: int | None = None) -> dict:
    """Add native-side metadata available in raw session/contact databases."""
    if not decrypted_dir:
        return snapshot
    dec = Path(decrypted_dir)
    sess_db = dec / "session" / "session.db"
    if sess_db.is_file():
        try:
            c = _connect_ro(sess_db)
            try:
                data = {r["username"]: r for r in c.execute(
                    "SELECT username, unread_count, sort_timestamp, last_timestamp, "
                    "last_msg_type, last_msg_sub_type, last_sender_display_name "
                    "FROM SessionTable")}
                for s in snapshot.get("sessions", []):
                    row = data.get(s.get("username"))
                    if row:
                        s["unread"] = int(row["unread_count"] or 0)
                        s["sort_time"] = int(row["sort_timestamp"] or 0)
                        s["last_sender_display_name"] = row["last_sender_display_name"] or ""
            finally:
                c.close()
        except sqlite3.Error:
            pass
    contact_db = dec / "contact" / "contact.db"
    flags: dict[str, tuple[int, int]] = {}
    if contact_db.is_file():
        try:
            c = _connect_ro(contact_db)
            try:
                for r in c.execute("SELECT username, flag, chat_room_notify FROM contact"):
                    flags[r["username"]] = (int(r["flag"] or 0), int(r["chat_room_notify"] or 0))
                counts = {r[0]: int(r[1]) for r in c.execute(
                    "SELECT n.username, COUNT(*) FROM chatroom_member m "
                    "JOIN name2id n ON n.rowid = m.room_id "
                    "WHERE n.username LIKE '%@chatroom' GROUP BY n.username")}
                for s in snapshot.get("sessions", []):
                    if s.get("is_group"):
                        s["member_count"] = counts.get(s.get("username"), 0)
            finally:
                c.close()
        except sqlite3.Error:
            pass
    for s in snapshot.get("sessions", []):
        f, notify = flags.get(s.get("username"), (0, 0))
        # Visual correlation with the 4.2.1.11 reference screenshots:
        #   contact.flag & 2048  -> the first pinned 8 rows are all flag&2048
        #   group chat_room_notify == 0 -> bell-slash icon on the two muted groups
        # (still being confirmed by a toggle-and-diff experiment).
        s["pinned"] = bool(f & 2048)
        s["muted"] = bool(s.get("is_group") and notify == 0)
    # Pinned chats are shown first, then remaining chats by sort time.
    def _sort_key(s):
        st = int(s.get("sort_time") or 0)
        if cutoff is not None:
            st = int(s.get("last_time") or 0)
        return (0 if s.get("pinned") else 1, -st, -int(s.get("last_time") or 0))
    snapshot["sessions"] = sorted(snapshot.get("sessions", []), key=_sort_key)
    total_unread = sum(int(s.get("unread") or 0) for s in snapshot.get("sessions", []))
    snapshot.setdefault("meta", {})["unread_total"] = total_unread
    snapshot["meta"]["group_count"] = sum(1 for s in snapshot.get("sessions", []) if s.get("is_group"))
    snapshot["meta"]["pinned_count"] = sum(1 for s in snapshot.get("sessions", []) if s.get("pinned"))
    snapshot["meta"]["muted_count"] = sum(1 for s in snapshot.get("sessions", []) if s.get("muted"))
    return snapshot


def build_snapshot(report_dir: Path | str, *, cutoff: int | None = None,
                   account_display: str = "", package_name: str = "",
                   package_id: str = "", decrypted_dir: Path | str | None = None) -> dict:
    """Return a JSON-serialisable, read-only snapshot of one report."""
    report_dir = Path(report_dir)
    db = report_dir / "analysis.db"
    if not db.is_file():
        raise FileNotFoundError(f"analysis.db 不存在: {db}")
    cutoff = int(cutoff) if cutoff else None
    conn = _connect_ro(db)
    try:
        # contact map (all contacts; needed for future 通讯录 page too)
        contacts: dict[str, dict] = {}
        for r in conn.execute(
                "SELECT username, nickname, remark, alias, kind FROM contacts"):
            u = r["username"] or ""
            if not u:
                continue
            contacts[u] = {
                "username": u,
                "name": _short_name(u, r["nickname"] or "", r["remark"] or ""),
                "nickname": r["nickname"] or "",
                "remark": r["remark"] or "",
                "alias": r["alias"] or "",
                "kind": r["kind"] or "person",
            }
        owner = ""
        try:
            row = conn.execute("SELECT value FROM meta WHERE key='owner'").fetchone()
            owner = str(row["value"]).strip() if row and row["value"] else ""
        except sqlite3.Error:
            pass

        sql = (
            "SELECT rowid AS rid, local_id, session_username, sender_username, "
            "type, subtype, create_time, content, is_out, media_md5, media_name "
            "FROM messages"
        )
        params: list[Any] = []
        if cutoff is not None:
            sql += " WHERE create_time <= ?"
            params.append(cutoff)
        sql += " ORDER BY create_time, rowid"
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()

    messages_by_session: dict[str, list[dict]] = {}
    meta_counts = {"text": 0, "image": 0, "voice": 0, "video": 0, "file": 0,
                   "transfer": 0, "system": 0, "other": 0}
    for r in rows:
        typ, sub = int(r["type"] or 0), int(r["subtype"] or 0)
        # Some 10000 system envelopes and group text arrive with the sender
        # id serialized as the first line; strip it for every message type.
        content = strip_incoming_prefix(r["content"] or "")
        if typ in (10000, 10002, 40, 51):
            content = clean_system_text(content)
        # The report has some duplicated sender names for outgoing rows; only
        # the flag matters for direct chat, while group chat uses sender.
        m = {
            "id": int(r["rid"]),
            "local_id": r["local_id"],
            "session": r["session_username"] or "",
            "sender": r["sender_username"] or "",
            "type": typ,
            "subtype": sub,
            "time": int(r["create_time"] or 0),
            "content": content,
            "out": bool(r["is_out"]),
            "media_md5": (r["media_md5"] or "").strip().lower(),
            "media_name": r["media_name"] or "",
        }
        messages_by_session.setdefault(m["session"], []).append(m)
        if typ == 1:
            meta_counts["text"] += 1
        elif typ == 3:
            meta_counts["image"] += 1
        elif typ == 34:
            meta_counts["voice"] += 1
        elif typ == 43:
            meta_counts["video"] += 1
        elif typ == 49 and sub == 6:
            meta_counts["file"] += 1
        elif typ == 49 and sub in (2000, 2001, 2003):
            meta_counts["transfer"] += 1
        elif typ in (10000, 10002, 40, 51):
            meta_counts["system"] += 1
        else:
            meta_counts["other"] += 1

    # Session rows: only sessions that actually have messages in the snapshot.
    sessions: list[dict] = []
    for sess, msgs in messages_by_session.items():
        ci = contacts.get(sess, {})
        is_group = sess.endswith("@chatroom")
        last = msgs[-1]
        preview = _preview(last)
        if is_group and not last.get("out"):
            who = contacts.get(last.get("sender") or "", {}).get("name") or last.get("sender") or ""
            if who:
                preview = f"{who}: {preview}"
        sessions.append({
            "username": sess,
            "name": _short_name(sess, ci.get("nickname", ""), ci.get("remark", "")),
            "kind": ci.get("kind") or ("group" if is_group else "person"),
            "is_group": is_group,
            "count": len(msgs),
            "last_time": int(last.get("time") or 0),
            "preview": preview[:120],
            "preview_out": bool(last.get("out")),
        })
    sessions.sort(key=lambda s: (-(s["last_time"] or 0), s["username"]))

    # Include all contacts but cut unused text to keep the snapshot small.
    # (`messages` contains the real data; contacts are metadata only.)
    all_times = [int(r["create_time"] or 0) for r in rows if r["create_time"]]
    snapshot = {
        "schema": "wechat-restore-m0",
        "meta": {
            "package_id": package_id,
            "package_name": package_name or report_dir.name,
            "account": owner,
            "account_display": account_display or owner,
            "source_report": report_dir.name,
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "cutoff": cutoff,
            "cutoff_text": _iso(cutoff) if cutoff else "",
            "data_first": _iso(min(all_times)) if all_times else "",
            "data_last": _iso(max(all_times)) if all_times else "",
            "message_count": len(rows),
            "session_count": len(sessions),
            "contact_count": len(contacts),
            "type_counts": meta_counts,
            "wechat_baseline": paths.BASELINE_WECHAT_VERSION,
            "read_only": True,
        },
        "owner": owner,
        "contacts": contacts,
        "sessions": sessions,
        "messages": messages_by_session,
    }
    enrich_snapshot(snapshot, decrypted_dir, cutoff=cutoff)
    return snapshot


def snapshot_to_js(snapshot: dict, var: str = "window.WECHAT_RESTORE") -> str:
    """Serialize snapshot as a local JS script (no fetch / no server needed)."""
    payload = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
    # Avoid accidental closing of the script element from message text.
    payload = payload.replace("</script", "<\\/script")
    return f"{var} = {payload};\n"


def write_snapshot(snapshot: dict, out_dir: Path | str) -> Path:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    p = out / "restore.js"
    p.write_text(snapshot_to_js(snapshot), encoding="utf-8")
    (out / "manifest.json").write_text(
        json.dumps(snapshot.get("meta", {}), ensure_ascii=False, indent=2), encoding="utf-8")
    return p
