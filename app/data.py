# -*- coding: utf-8 -*-
"""数据访问层：把 reports/<账号>_<时间>/ 里的 analysis.db 与 json 读成界面用的结构。"""
from __future__ import annotations

import glob
import json
import os
import sqlite3
import datetime

TOOL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def latest_report_dir() -> str | None:
    dirs = [os.path.dirname(p) for p in
            glob.glob(os.path.join(TOOL_DIR, "reports", "*", "analysis.db"))]
    if not dirs:
        return None
    return max(dirs, key=os.path.getmtime)


def _conn(db: str) -> sqlite3.Connection:
    c = sqlite3.connect("file:" + db.replace("\\", "/") + "?immutable=1", uri=True)
    c.row_factory = sqlite3.Row
    return c


def report_owner(report_dir: str) -> str:
    """从 analysis.db 的 meta 读报告所属账号；报告目录被改名时仍能正确匹配媒体。"""
    db = os.path.join(report_dir or "", "analysis.db")
    if not os.path.isfile(db):
        return ""
    try:
        c = _conn(db)
        try:
            row = c.execute("SELECT value FROM meta WHERE key='owner'").fetchone()
            return (str(row[0]).strip() if row and row[0] else "")
        finally:
            c.close()
    except (sqlite3.Error, OSError):
        return ""


def _iso(ts):
    if not ts:
        return ""
    try:
        return datetime.datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")
    except (ValueError, OSError, OverflowError):
        return ""


def display_names(c) -> dict:
    out = {}
    try:
        for u, nick, remark in c.execute("SELECT username, nickname, remark FROM contacts"):
            out[u] = (remark or "").strip() or (nick or "").strip() or (u or "")
    except sqlite3.Error:
        pass
    return out


def overview(report_dir: str) -> dict:
    db = os.path.join(report_dir, "analysis.db")
    c = _conn(db)
    try:
        n_msg = c.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        n_contact = c.execute("SELECT COUNT(*) FROM contacts").fetchone()[0]
        n_sess = c.execute("SELECT COUNT(DISTINCT session_username) FROM messages").fetchone()[0]
        groups = c.execute(
            "SELECT COUNT(DISTINCT session_username) FROM messages "
            "WHERE session_username LIKE '%@chatroom'").fetchone()[0]
        first, last = c.execute(
            "SELECT MIN(create_time), MAX(create_time) FROM messages").fetchone()
        types = c.execute(
            "SELECT type, COUNT(*) n FROM messages GROUP BY type ORDER BY n DESC LIMIT 8").fetchall()
        top = c.execute(
            "SELECT session_username u, COUNT(*) n, MAX(create_time) t FROM messages "
            "GROUP BY session_username ORDER BY n DESC LIMIT 30").fetchall()
        names = display_names(c)
        owner = ""
        try:
            row = c.execute("SELECT value FROM meta WHERE key='owner'").fetchone()
            owner = row[0] if row else ""
        except sqlite3.Error:
            pass
        c.close()
    finally:
        try:
            c.close()
        except Exception:  # noqa: BLE001
            pass
    return {
        "owner": owner or os.path.basename(report_dir).rsplit("_", 2)[0],
        "messages": n_msg,
        "contacts": n_contact,
        "sessions": n_sess,
        "groups": groups,
        "first": _iso(first),
        "last": _iso(last),
        "types": [(r["type"], r["n"]) for r in types],
        "top": [{"name": names.get(r["u"], r["u"]), "count": r["n"], "last": _iso(r["t"])}
                for r in top],
    }


def sessions(report_dir: str) -> list[dict]:
    db = os.path.join(report_dir, "analysis.db")
    c = _conn(db)
    try:
        names = display_names(c)
        rows = c.execute(
            "SELECT session_username u, COUNT(*) n, MAX(create_time) t, "
            "SUM(CASE WHEN is_out=1 THEN 1 ELSE 0 END) o FROM messages "
            "GROUP BY session_username ORDER BY t DESC").fetchall()
        c.close()
    finally:
        try:
            c.close()
        except Exception:  # noqa: BLE001
            pass
    out = []
    for r in rows:
        u = r["u"] or ""
        out.append({
            "username": u,
            "name": names.get(u, u) or u,
            "count": r["n"],
            "out": r["o"] or 0,
            "last": _iso(r["t"]),
            "is_group": u.endswith("@chatroom"),
        })
    return out


def messages(report_dir: str, session: str, limit: int = 800) -> list[dict]:
    db = os.path.join(report_dir, "analysis.db")
    c = _conn(db)
    try:
        names = display_names(c)
        rows = c.execute(
            "SELECT sender_username s, create_time t, type ty, content c, is_out o, "
            "media_md5 m, subtype st, media_name mn, local_id lid FROM messages "
            "WHERE session_username=? ORDER BY create_time, local_id LIMIT ?",
            (session, limit)).fetchall()
        c.close()
    finally:
        try:
            c.close()
        except Exception:  # noqa: BLE001
            pass
    out = []
    for r in rows:
        who = "我" if r["o"] else (names.get(r["s"]) or r["s"] or "")
        md5 = (r["m"] or "").strip().lower()
        if not md5 and r["ty"] == 3:
            import re as _re
            mm = _re.search(r"([0-9a-fA-F]{32})", r["c"] or "")
            md5 = mm.group(1).lower() if mm else ""
        out.append({"who": who, "sender": r["s"] or "", "time": _iso(r["t"]),
                    "type": r["ty"], "text": r["c"] or "", "out": bool(r["o"]),
                    "md5": md5, "subtype": str(r["st"] or ""),
                    "media_name": r["mn"] or "", "local_id": r["lid"]})
    return out


def avatars() -> dict:
    """从 decrypted/wechat/*/head_image/head_image.db 读真实头像（username → PNG/JPEG 字节）。"""
    out: dict[str, bytes] = {}
    for dbp in glob.glob(os.path.join(TOOL_DIR, "decrypted", "wechat", "*",
                                      "head_image", "head_image.db")):
        try:
            c = _conn(dbp)
            for u, buf in c.execute("SELECT username, image_buffer FROM head_image"):
                if u and buf:
                    out.setdefault(str(u), bytes(buf))
            c.close()
        except Exception:  # noqa: BLE001
            continue
    return out


def search_messages(report_dir: str, query: str, limit: int = 400) -> list[dict]:
    """跨会话全文检索。返回 [(会话名, 账号, 时间, 发送者, 类型, 内容, local_id)]。"""
    q = (query or "").strip()
    if not q:
        return []
    db = os.path.join(report_dir, "analysis.db")
    c = _conn(db)
    try:
        names = display_names(c)
        sess_names = session_titles(c)
        esc = chr(92)
        like = "%" + q.replace("%", esc + "%").replace("_", esc + "_") + "%"
        rows = c.execute(
            "SELECT session_username s, sender_username u, create_time t, type ty, "
            "content c, is_out o, subtype st, local_id lid FROM messages "
            "WHERE content LIKE ? ESCAPE '\\' ORDER BY create_time DESC LIMIT ?",
            (like, limit)).fetchall()
    finally:
        try:
            c.close()
        except Exception:  # noqa: BLE001
            pass
    out = []
    for r in rows:
        sess = r["s"] or ""
        title = sess_names.get(sess) or names.get(sess) or sess
        who = "我" if r["o"] else (names.get(r["u"]) or r["u"] or "")
        out.append({"session": sess, "session_name": title, "time": _iso(r["t"]),
                    "who": who, "type": r["ty"], "text": r["c"] or "",
                    "local_id": r["lid"]})
    return out


def session_titles(c) -> dict:
    """会话显示名（群名/备注昵称）。"""
    out = {}
    try:
        for u, nick, remark in c.execute("SELECT username, nickname, remark FROM contacts"):
            out[u] = remark or nick or u
    except Exception:  # noqa: BLE001
        pass
    return out


def contacts(report_dir: str) -> list[dict]:
    """联系人 + 各自的会话消息数/最近联系时间。"""
    db = os.path.join(report_dir, "analysis.db")
    c = _conn(db)
    try:
        agg = {}
        for u, n, t in c.execute(
                "SELECT session_username, COUNT(*), MAX(create_time) FROM messages "
                "GROUP BY session_username"):
            agg[u] = (n, t)
        rows = c.execute("SELECT username, nickname, remark, alias, kind FROM contacts").fetchall()
        c.close()
    finally:
        try:
            c.close()
        except Exception:  # noqa: BLE001
            pass
    out = []
    kind_label = {"person": "好友", "group": "群聊", "official": "公众号", "system": "系统"}
    for r in rows:
        u = r["username"] or ""
        n, t = agg.get(u, (0, None))
        out.append({
            "username": u,
            "name": (r["remark"] or "").strip() or (r["nickname"] or "").strip() or u,
            "alias": r["alias"] or "",
            "kind": kind_label.get(r["kind"], r["kind"] or ""),
            "count": n,
            "last": _iso(t),
        })
    out.sort(key=lambda x: (-x["count"], x["name"]))
    return out


def transfers(report_dir: str) -> dict:
    d = load_json(report_dir, "transfers.json")
    return {"items": d.get("transfers", []), "summary": d.get("summary", {})}


def entities(report_dir: str) -> dict:
    return load_json(report_dir, "entities.json")


def ensure_entities(report_dir: str) -> dict:
    """entities.json 不存在时现场生成一份。"""
    data = entities(report_dir)
    if data:
        return data
    db = os.path.join(report_dir, "analysis.db")
    if not os.path.isfile(db):
        return {}
    try:
        from analyze import entities as E
        data = E.build(db)
        with open(os.path.join(report_dir, "entities.json"), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        E.to_csv(data, os.path.join(report_dir, "entities.csv"))
    except Exception:  # noqa: BLE001
        return {}
    return data

def load_json(report_dir: str, name: str) -> dict:
    p = os.path.join(report_dir, name)
    if not os.path.isfile(p):
        return {}
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}
