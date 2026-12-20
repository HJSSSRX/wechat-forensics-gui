# -*- coding: utf-8 -*-
"""由 summary.json + graph.json 生成 Markdown 报告。"""
from __future__ import annotations

import json
import os


def _evidence_lines(evidence: dict | None) -> list[str]:
    """生成「证据固定」段（可选，传入 manifest/output_hashes 时才有）。"""
    if not evidence:
        return []
    L = ["## 十一、证据固定", ""]
    m = evidence.get("manifest") or {}
    L.append(f"- 案例编号：{m.get('case_id') or '-'}")
    L.append(f"- 操作人：{m.get('operator') or '-'}")
    L.append(f"- 固定时间：{m.get('captured_at') or '-'}")
    L.append(f"- 源路径：{m.get('source_root') or '-'}")
    L.append(f"- 源文件：{m.get('file_count', 0):,} 个，共 {m.get('total_bytes', 0):,} 字节")
    L.append("")

    files = m.get("files") or []
    if files:
        L.append("### 源快照哈希清单")
        L.append("")
        L.append("| 文件 | 大小(字节) | SHA256 |")
        L.append("|---|---|---|")
        for f in files:
            L.append(f"| {f['path']} | {f['size']:,} | {f['sha256']} |")
        L.append("")

    oh = evidence.get("output_hashes") or {}
    ofiles = oh.get("files") or []
    if ofiles:
        L.append("### 解密产物哈希清单")
        L.append("")
        L.append("| 文件 | 大小(字节) | SHA256 |")
        L.append("|---|---|---|")
        for f in ofiles:
            L.append(f"| {f['path']} | {f['size']:,} | {f['sha256']} |")
        L.append("")
    return L


def _keywords_lines(keywords: dict | None) -> list[str]:
    """生成「关键词聚类」段：关键词 Top + 话题簇。"""
    if not keywords or not keywords.get("keywords"):
        return []
    L = ["## 九、关键词聚类（话题）", ""]
    L.append(f"- 分析文本消息：{keywords.get('total_msgs', 0):,} 条")
    if keywords.get("redact"):
        L.append("- 脱敏模式下不产出关键词（关键词由明文正文派生）。")
        L.append("")
        return L
    L.append("")
    L.append("**关键词 Top 30**（按频次）：")
    L.append("")
    L.append("| # | 关键词 | 频次 | 涉及消息 | 涉及会话 | 时间跨度 |")
    L.append("|---|---|---|---|---|---|")
    for i, k in enumerate(keywords["keywords"][:30], 1):
        L.append(f"| {i} | {k['text']} | {k['count']:,} | {k['msgs']:,} "
                 f"| {k['sessions']} | {(k['first'] or '-')[:10]} ~ {(k['last'] or '-')[:10]} |")
    L.append("")
    clusters = keywords.get("clusters") or []
    if clusters:
        L.append(f"**话题簇**（关键词共现聚类，共 {len(clusters)} 簇）：")
        L.append("")
        for i, cl in enumerate(clusters[:10], 1):
            kws = "、".join(cl["keywords"][:8])
            tops = "、".join(s["session"] for s in cl["top_sessions"][:3])
            L.append(f"{i}. 「{kws}」 — 覆盖消息 {cl['msgs']:,} 条" +
                     (f" · 主要会话：{tops}" if tops else ""))
        L.append("")
    return L


def _keyplayers_lines(graph: dict | None) -> list[str]:
    """生成「关系网深化（关键人物）」段：关键枢纽 + 关键桥梁 + 社区发现。"""
    if not graph or not graph.get("key_players"):
        return []
    kp = graph["key_players"]
    hubs = kp.get("hubs") or []
    bridges = kp.get("bridges") or []
    comms = graph.get("communities") or []
    if not hubs and not bridges and not comms:
        return []
    L = ["## 十、关系网深化（关键人物）", ""]
    L.append("> 在人物同群共现图上做社会网络分析（SNA）：枢纽＝加权度中心性（社交面广度），"
             "桥梁＝中介中心性（连接不同圈子的关键中介者），社区＝标签传播聚类。")
    L.append("")
    if hubs:
        L.append("**关键枢纽 Top 10**（社交面最广，按加权共现度）：")
        L.append("")
        L.append("| # | 人物 | 共现人数 | 加权共现度 | 中介中心性 |")
        L.append("|---|---|---|---|---|")
        for i, u in enumerate(hubs[:10], 1):
            L.append(f"| {i} | {u['name']} | {u['degree']} | {u['wdegree']} | {u['betweenness']} |")
        L.append("")
    if bridges:
        L.append("**关键桥梁 Top 10**（中介中心性最高，连接不同社交圈）：")
        L.append("")
        L.append("| # | 人物 | 中介中心性 | 共现人数 | 加权共现度 |")
        L.append("|---|---|---|---|---|")
        for i, u in enumerate(bridges[:10], 1):
            L.append(f"| {i} | {u['name']} | {u['betweenness']} | {u['degree']} | {u['wdegree']} |")
        L.append("")
    if comms:
        L.append(f"**社区发现**（标签传播，共 {len(comms)} 个社交圈，规模≥3）：")
        L.append("")
        for i, cm in enumerate(comms[:10], 1):
            L.append(f"{i}. 规模 {cm['size']}：{'、'.join(cm['members'][:12])}")
        L.append("")
    return L


def _timeline_lines(timeline: dict | None) -> list[str]:
    """生成「时间线摘要」段：时间跨度 + 最活跃日期 + 显著事件表。"""
    if not timeline:
        return []
    L = ["## 八、时间线摘要（时序还原）", ""]
    L.append(f"- 事件总数：{timeline.get('total', 0):,} 条"
             f"（含正文 {timeline.get('with_text', 0):,} 条）")
    days = timeline.get("days") or []
    if days:
        top_days = sorted(days, key=lambda d: -d["count"])[:5]
        L.append(f"- 时间跨度：{days[0]['date']} ~ {days[-1]['date']}")
        L.append("- 最活跃日期：" +
                 "、".join(f"{d['date']}（{d['count']:,}）" for d in top_days))
    L.append("")

    notable = []
    _typ = {50: "通话", 43: "视频"}
    for ev in timeline.get("events") or []:
        if ev.get("type") == 49:
            from . import types as _types
            label = _types.app_subtype_label(ev.get("subtype"), ev.get("text") or "")
            if label.startswith("未命名(sub="):
                label = None
        else:
            label = _typ.get(ev.get("type"))
        if label:
            notable.append((label, ev))
    if notable:
        L.append("**显著事件 Top 30**（时间倒序，转账/红包/文件/链接/通话/视频）：")
        L.append("")
        L.append("| 时间 | 会话 | 方向 | 事件 |")
        L.append("|---|---|---|---|")
        for label, ev in notable[:30]:
            text = (ev.get("text") or "").strip()
            cell = label + (f"：{text}" if text else "")
            L.append(f"| {ev.get('time') or '-'} | {ev.get('session') or '-'} | "
                     f"{'发' if ev.get('out') else '收'} | {cell} |")
        L.append("")
    return L


def _transfers_lines(transfers: list[dict] | None) -> list[str]:
    """生成「转账流水」段：去重后的收/发流水 + 汇总。"""
    if not transfers:
        return []
    import datetime
    recv = [r for r in transfers if r["direction"] == "收"]
    sent = [r for r in transfers if r["direction"] == "发"]
    recv_sum = sum(r["amount"] for r in recv)
    sent_sum = sum(r["amount"] for r in sent)
    L = ["## 六、转账流水", ""]
    L.append(f"- 转账总数：{len(transfers):,} 笔（按单号去重；每笔转账在库中落「动作+确认」两条消息）")
    L.append(f"- 收到：{len(recv):,} 笔，合计 ¥{recv_sum:,.2f}")
    L.append(f"- 发出：{len(sent):,} 笔，合计 ¥{sent_sum:,.2f}")
    L.append("")
    L.append("| 时间 | 方向 | 金额(元) | 对方 | 单号 | 备注 |")
    L.append("|---|---|---|---|---|---|")
    for r in transfers:
        ts = r["time"]
        tstr = datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S") if ts else "-"
        cp = r["counterparty"] or r["counterparty_wxid"] or "-"
        L.append(f"| {tstr} | {r['direction']} | {r['amount']:.2f} | {cp} | "
                 f"{r['txn_id'] or '-'} | {r['memo'] or ''} |")
    L.append("")
    L.append("> 完整流水另见 `transfers.csv`（Excel 可直接打开）。")
    L.append("")
    return L


def _pay_lines(pay: dict | None) -> list[str]:
    """生成「红包 / 群收款 / 转账明细」段（general.db 三表）。"""
    if not pay:
        return []
    import datetime
    reds = pay.get("red_envelopes") or []
    groups = pay.get("group_pays") or []
    details = pay.get("transfer_details") or []
    s = pay.get("summary") or {}
    if not reds and not groups and not details:
        return []
    L = ["## 七、红包 / 群收款 / 转账明细（微信支付）", ""]
    L.append(f"- 红包记录：{s.get('red_env_count', 0):,} 条"
             f"（发出 {s.get('red_env_sent', 0)} / 收到 {s.get('red_env_recv', 0)}）")
    L.append(f"- 群收款：{s.get('group_pay_count', 0):,} 条")
    L.append(f"- 转账明细：{s.get('transfer_detail_count', 0):,} 行"
             f"（本人相关 {s.get('transfer_detail_own', 0)} / 群内第三方 {s.get('transfer_detail_third', 0)}）")
    L.append("")
    if reds:
        L.append("**红包记录**（红包金额本地不落库；时间由 message_server_id 反查）：")
        L.append("")
        L.append("| 时间 | 方向 | 对方/会话 | 类型 | 状态 | 领取 |")
        L.append("|---|---|---|---|---|---|")
        for r in reds:
            tstr = datetime.datetime.fromtimestamp(r["time"]).strftime("%Y-%m-%d %H:%M:%S") if r["time"] else "-"
            cp = r["counterparty"] or r["counterparty_wxid"] or "-"
            L.append(f"| {tstr} | {r['direction']} | {cp} | {r['hb_type']} "
                     f"| {r['hb_status']} | {r['receive_status']} |")
        L.append("")
    if groups:
        L.append("**群收款**：")
        L.append("")
        for g in groups:
            tstr = datetime.datetime.fromtimestamp(g["time"]).strftime("%Y-%m-%d %H:%M:%S") if g["time"] else "-"
            cp = g["counterparty"] or g["counterparty_wxid"] or "-"
            L.append(f"- {tstr} · {cp}（单号 {g['bill_no'] or '-'}）")
        L.append("")
    own = [d for d in details if d["direction"] in ("收", "发")]
    if own:
        L.append(f"**转账明细（本人相关，共 {len(own)} 行）**：")
        L.append("")
        L.append("| 时间 | 方向 | 金额(元) | 对方 | 单号 | 子类 |")
        L.append("|---|---|---|---|---|---|")
        for d in own:
            tstr = datetime.datetime.fromtimestamp(d["time"]).strftime("%Y-%m-%d %H:%M:%S") if d["time"] else "-"
            cp = d["counterparty"] or d["counterparty_wxid"] or "-"
            amt = f"{d['amount']:.2f}" if d["amount"] is not None else "-"
            L.append(f"| {tstr} | {d['direction']} | {amt} | {cp} | "
                     f"{d['txn_id'] or '-'} | {d['pay_sub_label']} |")
        L.append("")
    L.append("> 完整三表明细见 `pay.json`（红包 / 转账明细 / 群收款）。")
    L.append("")
    return L


def render(summary: dict, output_path: str, evidence: dict | None = None,
           timeline: dict | None = None, keywords: dict | None = None,
           graph: dict | None = None,
           transfers: list[dict] | None = None,
           pay: dict | None = None) -> None:
    ov = summary["overview"]
    meta = summary["meta"]
    lines: list[str] = []

    lines.append("# 微信取证分析报告")
    lines.append("")
    lines.append(f"- 生成时间：{meta.get('generated')}")
    lines.append(f"- 目标账号：{meta.get('owner') or '（未探测到）'}")
    lines.append(f"- 脱敏：{'是' if meta.get('redact') else '否（含明文）'}")
    lines.append("")

    # 概览
    lines.append("## 一、数据概览")
    lines.append("")
    lines.append("| 指标 | 数值 |")
    lines.append("|---|---|")
    lines.append(f"| 消息总数 | {ov['messages']:,} |")
    lines.append(f"| 联系人（通讯录） | {ov['contacts']:,} |")
    if ov.get("strangers"):
        lines.append(f"| 陌生联系人 | {ov['strangers']:,} |")
    lines.append(f"| 群聊 | {ov['groups']:,} |")
    lines.append(f"| 公众号 | {ov['officials']:,} |")
    lines.append(f"| 会话记录 | {ov['sessions']:,}（有消息 {ov.get('sessions_with_msg', 0):,}） |")
    lines.append(f"| 时间跨度 | {ov.get('first_time_iso')} ~ {ov.get('last_time_iso')} |")
    lines.append("")

    # 活跃
    lines.append("## 二、活跃趋势")
    lines.append("")
    daily = summary["activity_daily"]
    if daily:
        top_days = sorted(daily, key=lambda x: -x["count"])[:5]
        lines.append("**最活跃日期 Top 5**：")
        lines.append("")
        lines.append("| 日期 | 消息量 |")
        lines.append("|---|---|")
        for d in top_days:
            lines.append(f"| {d['date']} | {d['count']:,} |")
        lines.append("")
    hourly = summary["activity_hourly"]
    if any(hourly):
        top_hours = sorted(range(24), key=lambda h: -hourly[h])[:3]
        lines.append("**最活跃时段**：" +
                     "、".join(f"{h}:00-{h+1}:00（{hourly[h]:,}条）"
                               for h in top_hours))
        lines.append("")

    # 关系网 Top20
    lines.append("## 三、关系网 Top 20（按消息量）")
    lines.append("")
    lines.append("| # | 对象 | 类型 | 消息量 | 最近联系 |")
    lines.append("|---|---|---|---|---|")
    for i, c in enumerate(summary["top_contacts"], 1):
        lines.append(f"| {i} | {c['display']} | {c['kind']} "
                     f"| {c['count']:,} | {c.get('last_time_iso') or '-'} |")
    lines.append("")

    # 类型分布
    lines.append("## 四、消息类型分布")
    lines.append("")
    total_types = sum(t["count"] for t in summary["types"])
    lines.append("| 类型 | 数量 | 占比 |")
    lines.append("|---|---|---|")
    for t in summary["types"]:
        pct = t["count"] / total_types * 100 if total_types else 0
        lines.append(f"| {t['name']} | {t['count']:,} | {pct:.1f}% |")
    lines.append("")

    # 群活跃榜
    lines.append("## 五、群活跃榜")
    lines.append("")
    if summary["groups"]:
        for i, g in enumerate(summary["groups"], 1):
            lines.append(f"### {i}. {g['display']}（{g['count']:,} 条）")
            lines.append("")
            if g["top_senders"]:
                lines.append("群内 Top 发言者：")
                for s in g["top_senders"]:
                    lines.append(f"- {s['display']}：{s['count']:,} 条")
            lines.append("")
    else:
        lines.append("（无群聊数据）")
        lines.append("")

    # 转账流水（可选，六）
    lines.extend(_transfers_lines(transfers))

    # 红包 / 群收款 / 转账明细（可选，七）
    lines.extend(_pay_lines(pay))

    # 时间线摘要（可选）
    lines.extend(_timeline_lines(timeline))

    # 关键词聚类（可选）
    lines.extend(_keywords_lines(keywords))

    # 关系网深化（可选）
    lines.extend(_keyplayers_lines(graph))

    # 证据固定（可选）
    lines.extend(_evidence_lines(evidence))

    # 附注
    lines.append("---")
    lines.append("")
    lines.append("> 合规声明：本报告仅处理自有/授权账号数据。报告含明文敏感数据，用毕即删，勿外传。")
    lines.append("")

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def write_json(obj: dict, path: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
