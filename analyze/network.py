# -*- coding: utf-8 -*-
"""从归一化 analysis.db 构建关系网 → graph.json（ECharts graph 格式）。

节点：owner + 按消息量 Top N 会话；边：owner↔会话（消息量权重）
+ 人物↔人物同群共现（共同群数量权重），用于揭示社交圈聚类。
"""
from __future__ import annotations

import datetime
import sqlite3

from . import types


def _name(c, username):
    """短名（备注 > 昵称，不含微信号），用于节点标签/关系明细。"""
    r = c.execute("SELECT nickname nk, remark rm FROM contacts WHERE username=?",
                  (username,)).fetchone()
    return types.short_name(username, r["nk"], r["rm"]) if r else username


def build(analysis_db: str, owner: str, top_n: int = 40) -> dict:
    c = sqlite3.connect(analysis_db)
    c.row_factory = sqlite3.Row

    now = int(datetime.datetime.now().timestamp())
    recent_cutoff = now - 30 * 86400
    top = c.execute(
        "SELECT s.username u, c.kind k, s.msg_count cnt, COALESCE(r.n,0) recent "
        "FROM sessions s LEFT JOIN contacts c ON c.username=s.username "
        "LEFT JOIN (SELECT session_username su, COUNT(*) n FROM messages "
        "           WHERE create_time>=? GROUP BY session_username) r "
        "           ON r.su=s.username "
        "ORDER BY recent DESC, s.msg_count DESC LIMIT ?",
        (recent_cutoff, top_n),
    ).fetchall()

    nodes = [{"id": owner, "name": _name(c, owner) or owner,
              "category": "owner", "value": 0, "symbolSize": 70}]
    node_ids = {owner}
    for r in top:
        if r["u"] == owner or r["u"] in node_ids:
            continue
        kind = r["k"] or "person"
        nodes.append({"id": r["u"], "name": _name(c, r["u"]),
                      "category": kind, "value": r["recent"],
                      "total": r["cnt"],
                      "symbolSize": 22 + min(40, int((r["recent"] ** 0.5) or 0))}
                     )
        node_ids.add(r["u"])

    edges = []
    edge_key = set()
    # owner ↔ 会话（近 30 天互动强度）
    for r in top:
        if r["u"] != owner:
            edges.append({"source": owner, "target": r["u"], "value": r["recent"],
                          "kind": "interaction"})
            edge_key.add((owner, r["u"]))

    # 人物 ↔ 人物 同群共现（限 Top 节点内），并记录共同群列表用于关系明细
    person_nodes = {n["id"] for n in nodes if n["category"] == "person"}
    group_sessions = [r["u"] for r in c.execute(
        "SELECT username u FROM contacts WHERE kind='group'").fetchall()]
    co_groups: dict[tuple, list] = {}       # (a,b) -> 共同群 username 列表
    cluster_members: dict[str, list] = {}   # 群 -> 该群内的 person 节点
    for g in group_sessions:
        members = [r["su"] for r in c.execute(
            "SELECT DISTINCT sender_username su FROM messages "
            "WHERE session_username=?", (g,)).fetchall()]
        members = [m for m in members if m in person_nodes and m != owner]
        for m in members:
            cluster_members.setdefault(g, []).append(m)
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                a, b = sorted((members[i], members[j]))
                co_groups.setdefault((a, b), []).append(g)
    for (a, b), gs in co_groups.items():
        edges.append({"source": a, "target": b, "value": len(gs), "kind": "cooccur"})

    # 关系明细：人物对 + 共同群列表（按共同群数降序）
    relations = [{
        "a": a, "b": b,
        "a_name": _name(c, a), "b_name": _name(c, b),
        "common_groups": [_name(c, g) for g in gs],
        "cooccur": len(gs),
    } for (a, b), gs in co_groups.items()]
    relations.sort(key=lambda r: -r["cooccur"])

    # 共性分组：按核心群聚类（群内 ≥2 个关系网人物才算社交圈，取前 20）
    clusters = [{
        "group_name": _name(c, g),
        "members": [_name(c, m) for m in members],
    } for g, members in cluster_members.items() if len(members) >= 2]
    clusters.sort(key=lambda x: -len(x["members"]))
    clusters = clusters[:20]

    # ---- 关系网深化：中心性 + 关键人物 + 社区发现 ----
    # 同群共现邻接（person 节点，权重=共同群数）
    adj: dict[str, dict[str, int]] = {u: {} for u in person_nodes}
    for (a, b), gs in co_groups.items():
        w = len(gs)
        adj[a][b] = w
        adj[b][a] = w

    degree = {u: len(adj[u]) for u in person_nodes}
    wdegree = {u: sum(adj[u].values()) for u in person_nodes}

    # 中介中心性（Brandes，无权，无向图结果 /2）
    between = {u: 0.0 for u in person_nodes}
    for s in person_nodes:
        stack: list[str] = []
        pred: dict[str, list[str]] = {u: [] for u in person_nodes}
        sigma: dict[str, float] = {u: 0.0 for u in person_nodes}
        dist: dict[str, int] = {u: -1 for u in person_nodes}
        sigma[s] = 1.0
        dist[s] = 0
        queue = [s]
        while queue:
            v = queue.pop(0)
            stack.append(v)
            for w in adj[v]:
                if dist[w] < 0:
                    dist[w] = dist[v] + 1
                    queue.append(w)
                if dist[w] == dist[v] + 1:
                    sigma[w] += sigma[v]
                    pred[w].append(v)
        delta: dict[str, float] = {u: 0.0 for u in person_nodes}
        while stack:
            w = stack.pop()
            for v in pred[w]:
                delta[v] += (sigma[v] / sigma[w]) * (1.0 + delta[w])
            if w != s:
                between[w] += delta[w]
    for u in person_nodes:
        between[u] = round(between[u] / 2.0, 3)

    def _pk(u: str) -> dict:
        return {"username": u, "name": _name(c, u),
                "degree": degree[u], "wdegree": wdegree[u],
                "betweenness": between[u]}

    hubs = sorted(person_nodes, key=lambda u: (-wdegree[u], -degree[u], u))[:12]
    bridges = sorted(person_nodes, key=lambda u: (-between[u], -wdegree[u], u))[:12]
    key_players = {
        "hubs": [_pk(u) for u in hubs],
        "bridges": [_pk(u) for u in bridges],
    }

    # 社区发现（标签传播，权重=共同群数，取规模≥3 的社区）
    labels = {u: u for u in person_nodes}
    order = sorted(person_nodes, key=lambda u: -wdegree[u])
    for _ in range(50):
        changed = False
        for u in order:
            cnt: dict[str, int] = {}
            for v, w in adj[u].items():
                cnt[labels[v]] = cnt.get(labels[v], 0) + w
            if not cnt:
                continue
            best = max(cnt, key=lambda k: (cnt[k], k))
            if best != labels[u]:
                labels[u] = best
                changed = True
        if not changed:
            break
    comm_map: dict[str, list[str]] = {}
    for u, lab in labels.items():
        comm_map.setdefault(lab, []).append(u)
    communities = [{"members": [_name(c, u) for u in sorted(ms, key=lambda x: -wdegree[x])],
                    "size": len(ms)}
                   for ms in comm_map.values() if len(ms) >= 3]
    communities.sort(key=lambda x: -x["size"])
    communities = communities[:15]

    c.close()
    return {
        "nodes": nodes,
        "edges": edges,
        "relations": relations,
        "clusters": clusters,
        "key_players": key_players,
        "communities": communities,
        "categories": [
            {"name": "owner"},
            {"name": "person"},
            {"name": "group"},
            {"name": "official"},
            {"name": "system"},
        ],
    }
