# -*- coding: utf-8 -*-
"""聊天记录关键字检索（纯本地离线，不连 AI、不连网）。

直接 SQL LIKE 匹配 analysis.db 的 messages.content，按会话分组输出（模仿微信搜索结果）。

用法：
    python search_messages.py "关键词"
    python search_messages.py "关键词" --session 427 --limit 50
    python search_messages.py "关键词" --count-only
    python search_messages.py "关键词" --db reports/xxx/analysis.db
    python search_messages.py "关键词" --out result.txt
"""
from __future__ import annotations

import argparse
import datetime
import glob
import io
import os
import re
import sqlite3
import sys
from collections import OrderedDict

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

from analyze.types import display_name  # noqa: E402


def _find_latest_db() -> str | None:
    root = os.path.dirname(os.path.abspath(__file__))
    dbs = glob.glob(os.path.join(root, "reports", "*", "analysis.db"))
    if not dbs:
        return None
    return max(dbs, key=os.path.getmtime)


def _iso(ts) -> str:
    if not ts:
        return ""
    try:
        return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return ""


def _highlight(text: str, kw: str) -> str:
    """把命中的关键词用【】包起来（忽略大小写）。"""
    if not kw:
        return text
    return re.sub(re.escape(kw), lambda m: f"【{m.group(0)}】", text,
                  flags=re.IGNORECASE)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="聊天记录关键字检索（离线）")
    ap.add_argument("keyword", help="要检索的关键词")
    ap.add_argument("--db", default=None, help="analysis.db 路径（默认自动找最新）")
    ap.add_argument("--session", default=None, help="限定会话（模糊匹配会话名/微信号）")
    ap.add_argument("--limit", type=int, default=20, help="每会话最多显示条数（0=全部）")
    ap.add_argument("--count-only", action="store_true", help="只统计每会话匹配数，不列明细")
    ap.add_argument("--out", default=None, help="导出结果到文本文件（UTF-8）")
    args = ap.parse_args(argv)

    db = args.db or _find_latest_db()
    if not db or not os.path.exists(db):
        print("ERROR: 未找到 analysis.db，请先跑 05 分析，或用 --db 指定路径。")
        return 1

    c = sqlite3.connect(db)
    c.row_factory = sqlite3.Row

    kw = args.keyword
    # 显示名映射（会话 + 发送者共用）
    disp: dict[str, tuple[str, str]] = {}
    for r in c.execute("SELECT username, nickname, remark, kind FROM contacts"):
        disp[r["username"]] = (display_name(r["username"], r["nickname"], r["remark"]),
                               r["kind"] or "person")

    where = "content LIKE ? AND content IS NOT NULL AND length(content) > 0"
    params: list = [f"%{kw}%"]
    if args.session:
        s = f"%{args.session}%"
        matched = {r["username"] for r in c.execute(
            "SELECT username FROM contacts "
            "WHERE username LIKE ? OR nickname LIKE ? OR remark LIKE ?",
            (s, s, s),
        )}
        if not matched:
            print(f"未找到会话「{args.session}」")
            c.close()
            return 0
        ph = ",".join("?" * len(matched))
        where += f" AND session_username IN ({ph})"
        params += list(matched)

    rows = c.execute(
        f"SELECT session_username, sender_username, create_time, content, is_out "
        f"FROM messages WHERE {where} "
        f"ORDER BY session_username, create_time DESC",
        params,
    ).fetchall()

    if not rows:
        print(f"未找到含「{kw}」的消息")
        c.close()
        return 0

    groups: OrderedDict[str, list] = OrderedDict()
    for r in rows:
        groups.setdefault(r["session_username"], []).append(r)

    total = len(rows)
    lines = [f"搜索关键词：「{kw}」",
             f"共匹配 {total} 条消息，分布在 {len(groups)} 个会话",
             ""]

    for su, msgs in groups.items():
        dn, _kind = disp.get(su, (su, "person"))
        lines.append(f"▌{dn}  —  匹配 {len(msgs)} 条")
        if not args.count_only:
            show = msgs[:args.limit] if args.limit else msgs
            for m in show:
                se = m["sender_username"]
                sn, _ = disp.get(se, (se, "person"))
                who = "我" if m["is_out"] else sn
                content = _highlight(m["content"] or "", kw)
                lines.append(f"  [{_iso(m['create_time'])}] {who}：{content}")
            if args.limit and len(msgs) > args.limit:
                lines.append(f"  …（其余 {len(msgs) - args.limit} 条略，加 --limit 0 显示全部）")
        lines.append("")

    text = "\n".join(lines)
    print(text)

    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"已导出：{args.out}")

    c.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
