# -*- coding: utf-8 -*-
"""关键词提取 + 共现 + 话题聚类（纯本地离线，无外部分词依赖）。

方法：停用词/标点切分 → 整段短语（2~24 字）频次统计 →
     按频次降序取 Top K → 关键词同消息共现边 →
     共现图连通分量聚成话题簇。

脱敏（redact=True）时不产出任何关键词（关键词由明文正文派生）。
"""
from __future__ import annotations

import datetime
import re
import sqlite3

from . import types


def _iso(ts):
    if not ts:
        return None
    try:
        return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return None


# 停用词（多字虚词 + 高频单字语气/结构助词）
_STOP = (
    "我们 你们 他们 咱们 什么 怎么 为什么 因为 所以 但是 然后 现在 已经 正在 "
    "可以 可能 应该 觉得 知道 没有 就是 还是 只是 真的 一起 一下 一个 这种 那种 "
    "这样 那样 大家 别人 时候 地方 事情 东西 问题 时间 今天 明天 昨天 还有 如果 "
    "不过 这么 那么 干嘛 哎呀 哈哈 呵呵 嘻嘻 嘿嘿 哦哦 嗯嗯 刚刚 已经 请问 谢谢 "
    "的 了 是 我 你 他 她 它 这 那 吗 呢 吧 呀 啦 哦 嘛 咯 啊 嗯 哈 呵 喂 喔 么 啥 得 之"
).split()
_STOP_RE = re.compile("|".join(sorted(set(_STOP), key=len, reverse=True)))

_MAX_LEN = 24


def _spans(text: str) -> list[str]:
    """清洗文本 → 整段短语列表（停用词/标点切分，2~24 字）。"""
    text = text.lower()
    spans: list[str] = []
    for run in re.findall(r"[一-鿿]+", text):
        s = _STOP_RE.sub(" ", run).replace(" ", "")
        if 2 <= len(s) <= _MAX_LEN:
            spans.append(s)
    return spans


def build(analysis_db: str, redact: bool, top_k: int = 60, min_df: int = 3,
          min_cooccur: int = 2, max_samples: int = 5,
          max_top_sessions: int = 4) -> dict:
    out = {"redact": redact, "total_msgs": 0, "top_k": top_k,
           "keywords": [], "cooccur": [], "clusters": []}
    if redact:
        return out

    c = sqlite3.connect(analysis_db)
    c.row_factory = sqlite3.Row

    disp: dict[str, str] = {}
    for r in c.execute("SELECT username, nickname, remark FROM contacts"):
        disp[r["username"]] = types.short_name(r["username"], r["nickname"],
                                               r["remark"])

    # 载入文本消息（type=1）
    msgs: list[dict] = []
    for r in c.execute(
        "SELECT session_username su, create_time ct, content co FROM messages "
        "WHERE type=1 AND content IS NOT NULL AND length(content)>=2 "
        "ORDER BY create_time"):
        spans = _spans(r["co"])
        if not spans:
            continue
        msgs.append({"su": r["su"], "ct": r["ct"], "spans": spans,
                     "snippet": r["co"][:80]})
    out["total_msgs"] = len(msgs)
    if not msgs:
        c.close()
        return out

    # ---- 短语频次 ----
    freq: dict[str, int] = {}
    for m in msgs:
        for s in m["spans"]:
            freq[s] = freq.get(s, 0) + 1

    # ---- 频次降序取 Top K ----
    kw_texts = [s for s, _ in sorted(
        ((s, n) for s, n in freq.items() if n >= min_df),
        key=lambda x: (-x[1], -len(x[0])))[:top_k]]
    kw_idx = {k: i for i, k in enumerate(kw_texts)}
    K = len(kw_texts)

    # ---- 逐消息：关键词命中 + 共现 ----
    stats = [{"count": freq[k], "msgs": 0, "sessions": set(), "first": None,
              "last": None, "top_sessions": {}, "samples": []}
             for k in kw_texts]
    edge: dict[tuple[int, int], int] = {}

    for m in msgs:
        present = sorted({kw_idx[s] for s in m["spans"] if s in kw_idx})
        if not present:
            continue
        for i in present:
            st = stats[i]
            st["msgs"] += 1
            st["sessions"].add(m["su"])
            if st["first"] is None or m["ct"] < st["first"]:
                st["first"] = m["ct"]
            if st["last"] is None or m["ct"] > st["last"]:
                st["last"] = m["ct"]
            st["top_sessions"][m["su"]] = st["top_sessions"].get(m["su"], 0) + 1
            if len(st["samples"]) < max_samples:
                st["samples"].append({"time": _iso(m["ct"]),
                                      "session": disp.get(m["su"], m["su"]),
                                      "text": m["snippet"]})
        for a in range(len(present)):
            for b in range(a + 1, len(present)):
                e = (present[a], present[b])
                edge[e] = edge.get(e, 0) + 1

    # ---- 组装关键词表 ----
    keywords_out = []
    for i, st in enumerate(stats):
        top_sess = sorted(st["top_sessions"].items(), key=lambda x: -x[1])[:max_top_sessions]
        keywords_out.append({
            "text": kw_texts[i], "count": st["count"], "msgs": st["msgs"],
            "sessions": len(st["sessions"]),
            "first": _iso(st["first"]), "last": _iso(st["last"]),
            "top_sessions": [{"session": disp.get(su, su), "count": n}
                             for su, n in top_sess],
            "samples": st["samples"],
        })

    cooccur = sorted(([a, b, w] for (a, b), w in edge.items() if w >= min_cooccur),
                     key=lambda x: -x[2])[:200]

    # ---- 共现图连通分量 → 话题簇 ----
    parent = list(range(K))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b, _ in cooccur:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra
    comps: dict[int, list[int]] = {}
    for i in range(K):
        comps.setdefault(find(i), []).append(i)
    clusters = []
    for members in comps.values():
        if len(members) < 2:
            continue
        sess_count: dict[str, int] = {}
        for i in members:
            for ts in keywords_out[i]["top_sessions"]:
                sess_count[ts["session"]] = sess_count.get(ts["session"], 0) + ts["count"]
        top_sess = sorted(sess_count.items(), key=lambda x: -x[1])[:5]
        clusters.append({
            "keywords": [keywords_out[i]["text"] for i in members],
            "msgs": sum(keywords_out[i]["msgs"] for i in members),
            "top_sessions": [{"session": s, "count": n} for s, n in top_sess],
        })
    clusters.sort(key=lambda x: -x["msgs"])

    c.close()
    out["keywords"] = keywords_out
    out["cooccur"] = cooccur
    out["clusters"] = clusters
    return out
