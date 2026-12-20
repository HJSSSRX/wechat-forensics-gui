# -*- coding: utf-8 -*-
"""从归一化 analysis.db 还原全量消息时序（事件时间线）。

输出 timeline dict：
  days   逐日汇总（升序）：日期 / 消息量 / 我发 / 我收 / 显著事件计数
  events 消息级事件流（时间倒序）：时间 / 会话 / 发送者 / 方向 / 类型 / 正文（截断）

脱敏（redact=True）时 events 不含正文，会话/发送者用归一化假名（与 contact 层同款 mask）。
"""
from __future__ import annotations

import datetime
import sqlite3

from . import types
from .wechat_adapter import _kind_of, _mask


def _iso(ts):
    if not ts:
        return None
    try:
        return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return None


def _notable_label(typ: int, sub: int, content: str = "") -> str | None:
    """显著事件（转账/红包/文件/链接/通话/语音/图片/视频）→ 中文标签。"""
    if typ == 49:
        if sub in (2000, 2001, 2003):
            return types.app_subtype_label(sub, content)
        return {6: "文件", 5: "链接"}.get(sub)
    return {50: "通话", 34: "语音", 3: "图片", 43: "视频"}.get(typ)


def build(analysis_db: str, redact: bool, content_cap: int = 200) -> dict:
    c = sqlite3.connect(analysis_db)
    c.row_factory = sqlite3.Row

    # 显示名映射（仅非脱敏时用；脱敏时 contacts 已是假名，改用 _mask 对齐 messages 原始名）
    disp: dict[str, str] = {}
    if not redact:
        for r in c.execute("SELECT username, nickname, remark FROM contacts"):
            disp[r["username"]] = types.short_name(r["username"], r["nickname"],
                                                   r["remark"])

    events: list[dict] = []
    days: dict[str, dict] = {}
    total = with_text = 0
    for r in c.execute(
        "SELECT session_username su, sender_username se, type ty, subtype sb, "
        "create_time ct, content co, is_out io FROM messages "
        "WHERE create_time>0 ORDER BY create_time DESC, local_id DESC"
    ):
        total += 1
        iso = _iso(r["ct"])
        if redact:
            session_label = _mask(r["su"], _kind_of(r["su"]))
            sender_label = ("我" if r["io"]
                            else (_mask(r["se"], _kind_of(r["se"])) if r["se"] else "系统"))
        else:
            session_label = disp.get(r["su"], r["su"])
            sender_label = ("我" if r["io"]
                            else (disp.get(r["se"], r["se"]) if r["se"] else "系统"))

        ev = {
            "time": iso,
            "session": session_label,
            "sender": sender_label,
            "out": r["io"],
            "type": r["ty"],
            "subtype": r["sb"],
        }
        if not redact and r["co"]:
            ev["text"] = r["co"][:content_cap]
            with_text += 1
        events.append(ev)

        if iso:
            d = iso[:10]
            day = days.get(d)
            if day is None:
                day = {"date": d, "count": 0, "out": 0, "in": 0, "notable": {}}
                days[d] = day
            day["count"] += 1
            day["out" if r["io"] else "in"] += 1
            label = _notable_label(r["ty"], r["sb"], r["co"] or "")
            if label:
                day["notable"][label] = day["notable"].get(label, 0) + 1

    c.close()

    days_list = sorted(days.values(), key=lambda d: d["date"])
    for d in days_list:
        d["notable"] = {k: v for k, v in sorted(d["notable"].items(),
                                                key=lambda x: -x[1])}

    return {
        "total": total,
        "with_text": with_text,
        "content_cap": content_cap,
        "redact": redact,
        "days": days_list,
        "events": events,
    }


def compact(timeline: dict) -> dict:
    """把 readable 事件流压成紧凑数组 + 共享名字索引，供仪表盘 timeline.js 加载。

    events 每行 = [time, session_idx, sender_idx, out, type, subtype, text|null]
    session/sender 用 names 索引去重，把 13MB 级对象流压到约 6MB。
    """
    names: list[str] = []
    name_idx: dict[str, int] = {}

    def idx(s: str) -> int:
        i = name_idx.get(s)
        if i is None:
            i = len(names)
            names.append(s)
            name_idx[s] = i
        return i

    events = [[ev["time"], idx(ev["session"]), idx(ev["sender"]),
               ev["out"], ev["type"], ev["subtype"], ev.get("text") or None]
              for ev in timeline["events"]]
    return {
        "total": timeline["total"],
        "with_text": timeline["with_text"],
        "redact": timeline["redact"],
        "names": names,
        "days": timeline["days"],
        "events": events,
    }
