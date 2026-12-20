# -*- coding: utf-8 -*-
"""CLI 编排：归一化 → 统计 → 关系网 → report.md + report.html + context.md。

用法（在工具根目录）：
    python -m analyze.main --input decrypted/wechat [--output reports]
                          [--owner wxid_xxx] [--redact] [--source wechat|qq]
"""
from __future__ import annotations

import argparse
import datetime
import glob
import json
import os
import re
import shutil
import sqlite3
from urllib.parse import quote

from . import (report_html, report_md, stats, network, timeline, keywords,
               transfers, pay, entities)

_HEX4 = re.compile(r"_[0-9a-fA-F]{4}$")


def _detect_owner_wechat(input_dir: str) -> str | None:
    """判断这份解密数据属于哪个账号。

    WeChat 4.x 的 message 库 Name2Id 第 1 行**不是**本人，它只是最早缓存的用户名，
    可能是某个好友；直接拿 rowid=1 当本人会把账号名认错，并让
    "我发/我收"（is_out）整体反向。
    这里优先用账号目录名（xwechat_files/<wxid>_<4hex> 或 decrypted/wechat/<账号>），
    再用各 message 库的 Name2Id 交叉验证；都对不上时才退回 rowid=1。
    """
    dbs = sorted(glob.glob(os.path.join(input_dir, "message", "message_*.db")))
    dbs = [d for d in dbs if not os.path.basename(d).startswith(
        ("message_fts", "message_resource"))]
    if not dbs:
        return None

    folder = os.path.basename(os.path.normpath(input_dir))
    candidate = _HEX4.sub("", folder)

    names: set[str] = set()
    first_row: str | None = None
    for db in dbs:
        uri = "file:" + quote(os.path.abspath(db).replace("\\", "/")) + "?immutable=1"
        try:
            c = sqlite3.connect(uri, uri=True)
        except sqlite3.Error:
            continue
        try:
            for (u,) in c.execute("SELECT user_name FROM Name2Id"):
                if u:
                    names.add(u)
            if first_row is None:
                r = c.execute("SELECT user_name FROM Name2Id WHERE rowid=1").fetchone()
                first_row = r[0] if r else None
        except sqlite3.OperationalError:
            pass          # 空账号：这些库还没建 Name2Id
        finally:
            c.close()

    if candidate and candidate in names:
        return candidate
    if candidate and not names:
        # 空账号（本机还没存过消息）没有 Name2Id，只能按目录名判定
        return candidate
    if candidate and folder in names:
        return folder
    return first_row


def _resolve_input_dir(input_dir: str) -> str | None:
    """decrypted 根目录下若有账号子目录，解析到唯一子目录。"""
    if not os.path.isdir(input_dir):
        print(f"ERROR: 输入目录不存在：{input_dir}")
        return None
    if os.path.isdir(os.path.join(input_dir, "message")):
        return input_dir
    subs = sorted(d for d in os.listdir(input_dir)
                  if os.path.isdir(os.path.join(input_dir, d, "message")))
    if len(subs) == 1:
        return os.path.join(input_dir, subs[0])
    if len(subs) > 1:
        print(f"ERROR: 检测到多个账号子目录，请用 --input 指定：{', '.join(subs)}")
    else:
        print(f"ERROR: 未在 {input_dir} 下找到 message/ 数据。")
    return None


def _build_context(summary: dict, graph: dict) -> str:
    ov = summary["overview"]
    meta = summary["meta"]
    L = []
    L.append("# 取证分析上下文（供 AI 叙事）")
    L.append("")
    L.append(f"- 账号：{meta.get('owner')}")
    L.append(f"- 生成时间：{meta.get('generated')}")
    L.append(f"- 脱敏：{'是' if meta.get('redact') else '否'}")
    L.append("")
    L.append("## 数据概览")
    L.append(f"消息 {ov['messages']:,} / 联系人 {ov['contacts']:,} / "
             f"群聊 {ov['groups']:,} / 公众号 {ov['officials']:,} / "
             f"会话 {ov['sessions']:,}")
    L.append(f"时间跨度 {ov.get('first_time_iso')} ~ {ov.get('last_time_iso')}")
    L.append("")
    L.append("## 关系网 Top 30（按近 30 天活跃）")
    for i, t in enumerate(summary["top_contacts"][:30], 1):
        L.append(f"{i}. {t['display']} [{t['kind']}] {t['count']:,} 条 "
                 f"(近30天 {t.get('recent', 0):,} · 我发 {t.get('out_count', 0):,}"
                 f"/收 {t.get('in_count', 0):,}) · 最近 {t.get('last_time_iso') or '-'}")
    L.append("")
    L.append("## 消息类型分布")
    for t in summary["types"]:
        L.append(f"- {t['name']}：{t['count']:,}")
    L.append("")
    if summary.get("app_subtypes"):
        L.append("## 应用消息 subtype（资金/链接等）")
        L.append("、".join(f"{t['label']}({t['count']:,})"
                           for t in summary["app_subtypes"]))
        L.append("")
    L.append("## 群活跃榜")
    for g in summary["groups"][:10]:
        top = "、".join(f"{s['display']}({s['count']})" for s in g["top_senders"])
        L.append(f"- {g['display']}：{g['count']:,} 条 · 发言人 {top}")
    L.append("")
    daily = summary["activity_daily"]
    if daily:
        top_days = sorted(daily, key=lambda x: -x["count"])[:5]
        L.append("## 最活跃日期")
        L.append("、".join(f"{d['date']}({d['count']})" for d in top_days))
        L.append("")
    L.append("## 进一步分析")
    L.append("归一化数据在 analysis.db（contacts/sessions/messages 三张表），"
             "可用 SQL 深挖：")
    L.append("  messages(session_username, sender_username, type, subtype, "
             "create_time, content, is_out)")
    L.append("  contacts(username, nickname, remark, alias, kind)")
    L.append("  sessions(username, msg_count, last_msg_time, summary)")
    return "\n".join(L)


def _load_evidence(evidence_dir: str | None) -> dict | None:
    """从证据目录加载 manifest.json + output_hashes.json（可选，缺失则 None）。"""
    if not evidence_dir:
        return None
    evidence = {}
    m_path = os.path.join(evidence_dir, "manifest.json")
    o_path = os.path.join(evidence_dir, "output_hashes.json")
    if os.path.isfile(m_path):
        try:
            with open(m_path, encoding="utf-8") as f:
                evidence["manifest"] = json.load(f)
        except Exception:
            pass
    if os.path.isfile(o_path):
        try:
            with open(o_path, encoding="utf-8") as f:
                evidence["output_hashes"] = json.load(f)
        except Exception:
            pass
    return evidence or None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="微信/QQ 取证通用分析")
    ap.add_argument("--input", default="decrypted/wechat",
                    help="解密数据目录（默认 decrypted/wechat）")
    ap.add_argument("--output", default="reports", help="报告输出根目录")
    ap.add_argument("--owner", default=None, help="目标账号 wxid（默认自动探测）")
    ap.add_argument("--redact", action="store_true", help="对非本账号身份脱敏")
    ap.add_argument("--top", type=int, default=100, help="关系网节点数（默认 100）")
    ap.add_argument("--source", choices=["wechat", "qq"], default="wechat")
    ap.add_argument("--evidence-dir", default=None,
                    help="证据目录（含 manifest.json/output_hashes.json），报告附加「证据固定」段")
    args = ap.parse_args(argv)

    args.input = _resolve_input_dir(args.input)
    if args.input is None:
        return 1

    if args.source == "wechat":
        from . import wechat_adapter as adapter
    else:
        from . import qq_adapter as adapter

    owner = args.owner or _detect_owner_wechat(args.input)
    # 空账号探测不到 owner 时，用输入目录的账号名做报告目录标识，避免 unknown_xxx
    dir_label = owner or os.path.basename(os.path.normpath(args.input))
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = os.path.join(args.output, f"{dir_label or 'unknown'}_{ts}")
    analysis_db = os.path.join(out_dir, "analysis.db")

    print(f"[1/5] 归一化 {args.source} → {analysis_db}")
    meta = adapter.normalize(args.input, analysis_db, owner=owner,
                             redact=args.redact)
    owner = meta.get("owner") or owner
    print(f"      账号={owner} 消息={meta['msg_count']:,} 库={meta['msg_dbs']}")

    print("[2/5] 统计指标")
    summary = stats.compute(analysis_db, owner, args.redact)

    # 转账流水（读原始解密库，去重 + 判方向）
    transfer_records = transfers.extract(args.input, owner)
    print(f"      转账流水：{len(transfer_records):,} 笔（{transfers.summarize(transfer_records)['recv_count']} 收 / "
          f"{transfers.summarize(transfer_records)['send_count']} 发）")

    # 微信支付元数据（general.db 三表：红包 / 转账明细 / 群收款）
    pay_data = pay.extract(args.input, owner, transfer_records)
    # 群收款以「消息正文解析」为准（比 groupPayTable 更全，且带金额/人数/方向）
    gp_rich = [r for r in transfer_records if (r.get("kind") or "") == "群收款"]
    if gp_rich:
        merged = {r.get("bill_no") or r.get("billno"): r for r in pay_data["group_pays"]}
        rows = []
        for r in gp_rich:
            base = merged.get(r.get("txn_id")) or {}
            rows.append({
                "time": r.get("time"),
                "session": r.get("session"),
                "counterparty_wxid": base.get("counterparty_wxid") or r.get("counterparty_wxid"),
                "counterparty": r.get("counterparty"),
                "bill_no": r.get("txn_id"),
                "direction": r.get("direction"),
                "amount": r.get("amount"),
                "total_amount": r.get("total_amount"),
                "payer_count": r.get("payer_count"),
                "paid_count": r.get("paid_count"),
                "memo": r.get("memo"),
            })
        pay_data["group_pays"] = rows
        pay_data["summary"]["group_pay_count"] = len(rows)
        pay_data["summary"]["group_pay_recv"] = sum(
            1 for r in rows if r.get("direction") == "收")
        pay_data["summary"]["group_pay_send"] = sum(
            1 for r in rows if r.get("direction") == "发")
    ps = pay_data["summary"]
    print(f"      支付元数据：红包 {ps.get('red_env_count', 0):,}（发 {ps.get('red_env_sent', 0)}/收 {ps.get('red_env_recv', 0)}）"
          f" · 转账明细 {ps.get('transfer_detail_count', 0):,}（本人 {ps.get('transfer_detail_own', 0)}/第三方 {ps.get('transfer_detail_third', 0)}）"
          f" · 群收款 {ps.get('group_pay_count', 0):,}")

    print("[3/5] 关系网络 + 时序还原 + 关键词聚类")
    graph = network.build(analysis_db, owner, top_n=args.top)
    timeline_data = timeline.build(analysis_db, args.redact)
    keywords_data = keywords.build(analysis_db, args.redact)
    entities_data = entities.build(analysis_db)
    print(f"      敏感信息：{entities_data['unique_entities']:,} 个实体"
          f"（命中 {entities_data['total_hits']:,} 处）")

    print("[4/5] 生成报告")
    evidence = _load_evidence(args.evidence_dir)
    report_md.render(summary, os.path.join(out_dir, "report.md"), evidence,
                     timeline_data, keywords_data, graph, transfer_records, pay_data)
    report_md.write_json(summary, os.path.join(out_dir, "summary.json"))
    report_md.write_json(graph, os.path.join(out_dir, "graph.json"))
    report_md.write_json(timeline_data, os.path.join(out_dir, "timeline.json"))
    report_md.write_json(keywords_data, os.path.join(out_dir, "keywords.json"))
    report_md.write_json({"transfers": transfer_records,
                          "summary": transfers.summarize(transfer_records)},
                         os.path.join(out_dir, "transfers.json"))
    report_md.write_json(pay_data, os.path.join(out_dir, "pay.json"))
    report_md.write_json(entities_data, os.path.join(out_dir, "entities.json"))
    entities.to_csv(entities_data, os.path.join(out_dir, "entities.csv"))
    entities.render_html(entities_data, os.path.join(out_dir, "entities.html"))
    transfers.to_csv(transfer_records, os.path.join(out_dir, "transfers.csv"))
    # timeline.js：紧凑数组编码，供仪表盘 <script src> 加载（避免把几 MB 事件流内联进 HTML）
    with open(os.path.join(out_dir, "timeline.js"), "w", encoding="utf-8") as f:
        f.write("window.__TIMELINE__=" +
                json.dumps(timeline.compact(timeline_data), ensure_ascii=False,
                           separators=(",", ":")) +
                ";")
    report_html.render(summary, graph, os.path.join(out_dir, "report.html"), evidence,
                       keywords_data, transfer_records, pay_data, entities_data)

    # 复制 ECharts 本地资源（离线可用；缺省时 HTML 走 CDN）
    echarts_src = os.path.join(os.path.dirname(__file__), "assets", "echarts.min.js")
    if os.path.exists(echarts_src):
        shutil.copy(echarts_src, os.path.join(out_dir, "echarts.min.js"))

    print("[5/5] 生成 AI 上下文")
    with open(os.path.join(out_dir, "context.md"), "w", encoding="utf-8") as f:
        f.write(_build_context(summary, graph))

    ov = summary["overview"]
    print("\n完成。输出目录：", out_dir)
    print(f"  消息 {ov['messages']:,} / 联系人 {ov['contacts']:,} / "
          f"群聊 {ov['groups']:,} / 会话 {ov['sessions']:,}")
    print("  报告：report.md、report.html（仪表盘）、context.md（AI 叙事输入）")
    print("  线索：entities.html / entities.csv（敏感信息实体：手机号/银行卡/身份证/钱包地址等）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
