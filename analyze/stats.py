# -*- coding: utf-8 -*-
"""从归一化 analysis.db 计算汇总指标 → summary.json。"""
from __future__ import annotations

import datetime
import sqlite3

from . import types


def _iso(ts):
    if not ts:
        return None
    try:
        return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return None


def _day(ts):
    if not ts:
        return None
    try:
        return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return None


def _media_of(typ: int, sub: int, content: str = "") -> str | None:
    """媒体偏好分类：图片/语音/视频/文件/链接/转账/红包，其余返回 None。"""
    if typ == 3:
        return "图片"
    if typ == 34:
        return "语音"
    if typ == 43:
        return "视频"
    if typ == 49:
        if sub in (2000, 2001, 2003):
            return types.app_subtype_label(sub, content)
        return {6: "文件", 5: "链接"}.get(sub)
    return None


def _build_profile(c, username: str) -> dict:
    """单个联系人/群的行为画像：活跃时段热力、类型占比、媒体偏好、峰值日。"""
    hourly = [0] * 24
    day_counts: dict[str, int] = {}
    type_counts: dict[str, int] = {}
    media: dict[str, int] = {}
    first = last = None
    total = 0
    for r in c.execute(
        "SELECT type t, subtype s, create_time ct, content co FROM messages "
        "WHERE session_username=? AND create_time>0", (username,)):
        total += 1
        ct = r["ct"]
        if first is None or ct < first:
            first = ct
        if last is None or ct > last:
            last = ct
        try:
            h = datetime.datetime.fromtimestamp(ct).hour
        except (OverflowError, OSError, ValueError):
            h = -1
        if 0 <= h < 24:
            hourly[h] += 1
        d = _day(ct)
        if d:
            day_counts[d] = day_counts.get(d, 0) + 1
        label = types.coarse_type((r["s"] << 32) | r["t"])
        type_counts[label] = type_counts.get(label, 0) + 1
        m = _media_of(r["t"], r["s"], r["co"] or "")
        if m:
            media[m] = media.get(m, 0) + 1
    active_days = len(day_counts)
    return {
        "hourly": hourly,
        "types": [{"name": k, "count": v}
                  for k, v in sorted(type_counts.items(), key=lambda x: -x[1])],
        "media": media,
        "top_days": [{"date": d, "count": n} for d, n in
                     sorted(day_counts.items(), key=lambda x: -x[1])[:5]],
        "first_time": _iso(first),
        "last_time": _iso(last),
        "active_days": active_days,
        "avg_per_day": round(total / active_days, 1) if active_days else 0,
    }


def compute(analysis_db: str, owner: str | None, redact: bool) -> dict:
    c = sqlite3.connect(analysis_db)
    c.row_factory = sqlite3.Row

    # ---- 概览（精确口径取自 meta 表）----
    try:
        meta = {r["key"]: r["value"] for r in c.execute(
            "SELECT key, value FROM meta")}
    except sqlite3.OperationalError:
        meta = {}
    msg_total = int(meta.get("msg_count") or
                    c.execute("SELECT COUNT(*) n FROM messages").fetchone()["n"])
    t = c.execute("SELECT MIN(create_time) mn, MAX(create_time) mx "
                  "FROM messages WHERE create_time>0").fetchone()

    overview = {
        "messages": msg_total,
        "contacts": int(meta.get("contact_count") or 0),
        "strangers": int(meta.get("stranger_count") or 0),
        "groups": int(meta.get("group_count") or 0),
        "officials": int(meta.get("official_count") or 0),
        "sessions": int(meta.get("session_count") or 0),
        "sessions_with_msg": int(meta.get("session_with_msg_count") or 0),
        "first_time": t["mn"], "last_time": t["mx"],
        "first_time_iso": _iso(t["mn"]), "last_time_iso": _iso(t["mx"]),
    }

    # ---- 活跃：按天 ----
    daily = c.execute(
        "SELECT create_time ct, COUNT(*) n FROM messages WHERE create_time>0 "
        "GROUP BY create_time/86400 ORDER BY ct"
    ).fetchall()
    activity_daily = [{"date": _day(r["ct"]), "count": r["n"]} for r in daily]

    # ---- 活跃：按小时 ----
    hourly = [0] * 24
    for r in c.execute(
        "SELECT create_time ct FROM messages WHERE create_time>0"
    ):
        try:
            h = datetime.datetime.fromtimestamp(r["ct"]).hour
        except (OverflowError, OSError, ValueError):
            continue
        hourly[h] += 1

    # ---- 关系网（Top 100，前端按时间窗/前 N 筛选）----
    now = int(datetime.datetime.now().timestamp())
    cut7 = now - 7 * 86400
    cut30 = now - 30 * 86400
    cut90 = now - 90 * 86400
    top_rows = c.execute(
        "SELECT s.username u, c.nickname nk, c.remark rm, c.kind k, "
        "s.msg_count cnt, s.last_msg_time lt, COALESCE(r.n,0) recent30 "
        "FROM sessions s "
        "LEFT JOIN contacts c ON c.username=s.username "
        "LEFT JOIN (SELECT session_username su, COUNT(*) n FROM messages "
        "           WHERE create_time>=? GROUP BY session_username) r "
        "           ON r.su=s.username "
        "ORDER BY recent30 DESC, cnt DESC LIMIT 100",
        (cut30,),
    ).fetchall()

    top_contacts = []
    for r in top_rows:
        rc = c.execute(
            "SELECT COALESCE(SUM(create_time>=?),0) r7, "
            "COALESCE(SUM(create_time>=?),0) r30, "
            "COALESCE(SUM(create_time>=?),0) r90 "
            "FROM messages WHERE session_username=?",
            (cut7, cut30, cut90, r["u"]),
        ).fetchone()
        top_contacts.append({
            "username": r["u"],
            "name": types.short_name(r["u"], r["nk"], r["rm"]),
            "display": types.display_name(r["u"], r["nk"], r["rm"]),
            "kind": r["k"] or "person",
            "count": r["cnt"],
            "recent": r["recent30"],
            "recent7": rc["r7"], "recent30": rc["r30"], "recent90": rc["r90"],
            "last_time_iso": _iso(r["lt"]),
        })
    # 双向比例（我发/我收），用于强/弱关系判断
    for t in top_contacts:
        io = c.execute(
            "SELECT COALESCE(SUM(is_out=1),0) o, COALESCE(SUM(is_out=0),0) i "
            "FROM messages WHERE session_username=?", (t["username"],)).fetchone()
        t["out_count"] = io["o"]
        t["in_count"] = io["i"]

    # ---- 消息类型分布（粗粒度）----
    type_counts: dict[str, int] = {}
    for r in c.execute("SELECT type t, subtype s, COUNT(*) n "
                       "FROM messages GROUP BY type, subtype"):
        raw = (r["s"] << 32) | r["t"]
        label = types.coarse_type(raw)
        type_counts[label] = type_counts.get(label, 0) + r["n"]
    type_dist = [{"name": k, "count": v}
                 for k, v in sorted(type_counts.items(),
                                    key=lambda x: -x[1])]

    # ---- 应用消息 subtype 细分（转账/红包/群收款/链接等）----
    app_buckets: dict[tuple[int, str], int] = {}
    for r in c.execute("SELECT subtype s, content co FROM messages WHERE type=49"):
        s = r["s"]
        if s:
            label = types.app_subtype_label(s, r["co"] or "")
        else:
            label = "其他/未细分"
        key = (s, label)
        app_buckets[key] = app_buckets.get(key, 0) + 1
    app_subtypes = [{"subtype": s, "label": label, "count": n}
                    for (s, label), n in sorted(app_buckets.items(), key=lambda kv: -kv[1])]

    # ---- 群活跃榜 + 群内 Top 发言者 ----
    groups = []
    group_rows = c.execute(
        "SELECT s.username u, s.msg_count cnt "
        "FROM sessions s JOIN contacts c ON c.username=s.username "
        "WHERE c.kind='group' ORDER BY s.msg_count DESC LIMIT 30"
    ).fetchall()
    for g in group_rows:
        top_senders = c.execute(
            "SELECT sender_username su, COUNT(*) n FROM messages "
            "WHERE session_username=? GROUP BY sender_username "
            "ORDER BY n DESC LIMIT 5",
            (g["u"],),
        ).fetchall()
        # 发送者显示名
        senders = []
        for ts in top_senders:
            info = c.execute(
                "SELECT nickname nk, remark rm FROM contacts WHERE username=?",
                (ts["su"],),
            ).fetchone()
            disp = (types.display_name(ts["su"], info["nk"], info["rm"])
                    if info else ts["su"]) or "未知"
            name = (types.short_name(ts["su"], info["nk"], info["rm"])
                    if info else ts["su"]) or "未知"
            senders.append({"username": ts["su"], "display": disp,
                            "name": name, "count": ts["n"]})
        info = c.execute(
            "SELECT nickname nk, remark rm FROM contacts WHERE username=?",
            (g["u"],),
        ).fetchone()
        disp = types.display_name(g["u"], info["nk"], info["rm"]) if info else g["u"]
        name = types.short_name(g["u"], info["nk"], info["rm"]) if info else g["u"]
        rc = c.execute(
            "SELECT COALESCE(SUM(create_time>=?),0) r7, "
            "COALESCE(SUM(create_time>=?),0) r30, "
            "COALESCE(SUM(create_time>=?),0) r90 "
            "FROM messages WHERE session_username=?",
            (cut7, cut30, cut90, g["u"]),
        ).fetchone()
        groups.append({"username": g["u"], "display": disp, "name": name,
                       "count": g["cnt"],
                       "recent7": rc["r7"], "recent30": rc["r30"],
                       "recent90": rc["r90"],
                       "top_senders": senders})

    # ---- 文本抽样（供话题归纳；脱敏时不落明文）----
    text_sample = []
    if not redact:
        disp = {}
        for r in c.execute("SELECT username u, nickname nk, remark rm FROM contacts"):
            disp[r["u"]] = types.display_name(r["u"], r["nk"], r["rm"])
        for r in c.execute(
            "SELECT session_username su, sender_username se, create_time ct, "
            "content co, is_out io FROM messages "
            "WHERE type=1 AND content IS NOT NULL AND length(content)>0 "
            "ORDER BY create_time DESC LIMIT 60"
        ):
            text_sample.append({
                "session": disp.get(r["su"], r["su"]),
                "sender": disp.get(r["se"], r["se"] or "未知"),
                "time": _iso(r["ct"]),
                "is_out": r["io"],
                "text": (r["co"] or "")[:80],
            })

    # ---- 每个 Top 用户的详情（供仪表盘点击查看）----
    contact_details = {}
    for t in top_contacts:
        u = t["username"]
        detail = {
            "username": u, "name": t["name"], "display": t["display"],
            "kind": t["kind"],
            "count": t["count"], "recent": t["recent"],
            "out_count": t["out_count"], "in_count": t["in_count"],
            "last_time_iso": t["last_time_iso"],
            "messages": [], "msg_time_min": None, "msg_time_max": None,
            "top_senders": [], "members": [],
        }
        if not redact:
            msgs = c.execute(
                "SELECT create_time ct, content co, is_out io, type tp, subtype sp "
                "FROM messages "
                "WHERE session_username=? AND type IN (1, 49, 37, 42, 40) "
                "AND content IS NOT NULL AND length(content)>0 "
                "ORDER BY create_time DESC LIMIT 500",
                (u,),
            ).fetchall()
            detail["messages"] = [{
                "time": _iso(r["ct"]), "is_out": r["io"],
                "type": r["tp"], "subtype": r["sp"],
                "text": (r["co"] or "")[:200],
            } for r in msgs]
            if msgs:
                detail["msg_time_min"] = _iso(msgs[-1]["ct"])
                detail["msg_time_max"] = _iso(msgs[0]["ct"])
        if t["kind"] == "group":
            members = []
            for r in c.execute(
                "SELECT sender_username su, COUNT(*) n, MAX(create_time) last "
                "FROM messages WHERE session_username=? GROUP BY sender_username "
                "ORDER BY n DESC", (u,),
            ):
                info = c.execute(
                    "SELECT nickname nk, remark rm FROM contacts WHERE username=?",
                    (r["su"],),
                ).fetchone()
                disp = (types.display_name(r["su"], info["nk"], info["rm"])
                        if info else r["su"]) or "未知"
                name = (types.short_name(r["su"], info["nk"], info["rm"])
                        if info else r["su"]) or "未知"
                members.append({"username": r["su"], "display": disp,
                                "name": name,
                                "count": r["n"], "last": _iso(r["last"])})
            detail["members"] = members
            detail["top_senders"] = [{"display": m["display"], "name": m["name"],
                                      "count": m["count"]}
                                     for m in members[:6]]
        contact_details[u] = detail

    # ---- 行为画像（每个 Top 联系人 + 群）----
    prof_usernames = [t["username"] for t in top_contacts] + [g["username"] for g in groups]
    prof_map = {u: _build_profile(c, u) for u in prof_usernames}
    for t in top_contacts:
        t["profile"] = prof_map[t["username"]]
    for g in groups:
        g["profile"] = prof_map[g["username"]]

    c.close()

    return {
        "meta": {"owner": owner, "redact": redact,
                 "generated": _iso(int(datetime.datetime.now().timestamp()))},
        "overview": overview,
        "activity_daily": activity_daily,
        "activity_hourly": hourly,
        "top_contacts": top_contacts,
        "contact_details": contact_details,
        "types": type_dist,
        "app_subtypes": app_subtypes,
        "text_sample": text_sample,
        "groups": groups,
    }
