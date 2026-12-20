# -*- coding: utf-8 -*-
"""用 Qt 渲染 PDF 取证报告（零新增依赖，字体随系统嵌入）。

与 Word 报告同源数据，输出不可编辑的 PDF：
    build_account_pdf(report_dir, out, case_name, label)
    build_case_pdf(case_name, out)
"""
from __future__ import annotations

import datetime
import html as _html
import json
import os
import sys

from PySide6.QtCore import QMarginsF, QSizeF
from PySide6.QtGui import QPageLayout, QPageSize, QPdfWriter, QTextDocument

TOOL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if TOOL_DIR not in sys.path:
    sys.path.insert(0, TOOL_DIR)

from app import case as C          # noqa: E402
from app import data as D          # noqa: E402

CSS = """
body { font-family: "Microsoft YaHei UI", "Microsoft YaHei", sans-serif; font-size: 10pt; color: #16202e; }
h1 { font-size: 20pt; margin: 0 0 4pt 0; }
h2 { font-size: 13pt; margin: 14pt 0 4pt 0; color: #1a3a6b; }
h3 { font-size: 11pt; margin: 10pt 0 3pt 0; color: #24486f; }
p  { margin: 3pt 0; }
.meta { color: #5a6472; font-size: 9pt; }
.note { color: #5a6472; font-size: 9pt; }
table { border-collapse: collapse; width: 100%; margin: 4pt 0 8pt 0; }
th { background: #eef2f7; border: 1px solid #c9d2dc; padding: 3pt 5pt; font-size: 9.5pt; text-align: left; }
td { border: 1px solid #d8dee6; padding: 3pt 5pt; font-size: 9.5pt; }
"""


def _e(x) -> str:
    return _html.escape("" if x is None else str(x))


def _version() -> str:
    try:
        with open(os.path.join(TOOL_DIR, "version.json"), encoding="utf-8") as f:
            return json.load(f).get("version", "?")
    except (OSError, json.JSONDecodeError):
        return "?"


def _kv(rows) -> str:
    body = "".join(f"<tr><td style='width:28%'><b>{_e(k)}</b></td><td>{_e(v)}</td></tr>" for k, v in rows)
    return f"<table>{body}</table>"


def _grid(header, rows, max_rows=200) -> str:
    head = "".join(f"<th>{_e(h)}</th>" for h in header)
    body = ""
    for r in rows[:max_rows]:
        body += "<tr>" + "".join(f"<td>{_e(c)}</td>" for c in r) + "</tr>"
    return f"<table><tr>{head}</tr>{body}</table>"


def _account_html(report_dir: str, label: str, case_name: str) -> str:
    ov = D.overview(report_dir)
    ents = D.entities(report_dir) or {}
    tr = D.transfers(report_dir) or {"items": [], "summary": {}}
    sess = D.sessions(report_dir)
    parts = [f"<h2>账号：{_e(label or ov.get('owner',''))}</h2>"]
    parts.append(_kv([
        ("账号标识", ov.get("owner") or ""),
        ("消息总数", f"{ov.get('messages', 0):,}"),
        ("联系人", f"{ov.get('contacts', 0):,}"),
        ("会话", f"{ov.get('sessions', 0):,}（群聊 {ov.get('groups', 0):,}）"),
        ("时间跨度", f"{ov.get('first') or '-'} ~ {ov.get('last') or '-'}"),
        ("数据来源", report_dir),
    ]))
    kinds = ents.get("by_kind", [])
    parts.append("<h3>敏感信息线索</h3>")
    if kinds:
        parts.append(_grid(["类型", "数量"], [[k.get("label"), k.get("count")] for k in kinds], 20))
        items = ents.get("items", [])[:30]
        if items:
            parts.append(f"<p class='note'>按类型与出现次数排序，列出前 {len(items)} 条（全量见 entities.csv）：</p>")
            parts.append(_grid(["类型", "值", "次数", "首次出现", "最后出现"],
                               [[i.get("kind_label"), i.get("value"), i.get("count"),
                                 i.get("first_time"), i.get("last_time")] for i in items]))
    else:
        parts.append("<p class='note'>本次分析未抽取到敏感信息实体。</p>")

    items = tr.get("items", [])
    parts.append("<h3>资金流水</h3>")
    if items:
        recv = sum(float(x.get("amount") or 0) for x in items if x.get("direction") == "收")
        send = sum(float(x.get("amount") or 0) for x in items if x.get("direction") == "发")
        gp = sum(1 for x in items if (x.get("kind") or "") == "群收款")
        parts.append(_kv([("笔数", f"{len(items):,}（群收款 {gp}）"), ("我收合计", f"¥{recv:,.2f}"),
                          ("我发合计", f"¥{send:,.2f}"), ("净额", f"¥{recv - send:,.2f}")]))
        rows = []
        for x in sorted(items, key=lambda y: -(y.get("time") or 0))[:200]:
            rows.append([_ts(x.get("time")), x.get("kind") or "转账",
                         x.get("direction") or "",
                         f'{float(x.get("amount") or 0):,.2f}',
                         x.get("counterparty") or x.get("counterparty_wxid") or "",
                         x.get("memo") or ""])
        parts.append(_grid(["时间", "类型", "方向", "金额", "对手方", "备注"], rows))
        if len(items) > 200:
            parts.append(f"<p class='note'>共 {len(items):,} 笔，此处列最近 200 笔；全量见 transfers.csv。</p>")
    else:
        parts.append("<p class='note'>未发现转账流水。</p>")

    parts.append("<h3>活跃会话 Top 20</h3>")
    parts.append(_grid(["会话 / 联系人", "消息数", "最近时间"],
                       [[s["name"], f'{s["count"]:,}', s.get("last") or ""] for s in sess[:20]]))
    return "".join(parts)


def _ts(ts):
    if not ts:
        return ""
    try:
        return datetime.datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")
    except (ValueError, OSError, OverflowError):
        return ""


METHOD = ("检验方法：使用本工具在内置运行时下离线解析微信 4.x 的 SQLCipher4 数据库，"
          "经密钥提取、库解密、字段归一化后生成分析库（analysis.db），再基于该库统计、"
          "抽取线索与还原时间线。全过程不联网、不上传数据。")
NOTE = ("说明：解密产物为明文敏感数据，请按证据管理规定保管。图片（微信 4.2）需从进程内存取得密钥后"
        "方可离线还原；未缓存的语音/视频/文件按微信行为无法还原，报告中如实反映。")


def _render(html: str, out_path: str):
    doc = QTextDocument()
    doc.setHtml(html)
    writer = QPdfWriter(out_path)
    writer.setPageSize(QPageSize(QPageSize.A4))
    writer.setPageMargins(QMarginsF(18, 18, 18, 18), QPageLayout.Millimeter)
    writer.setResolution(144)
    writer.setTitle("微信/QQ 数据库取证分析报告")
    doc.setPageSize(QSizeF(writer.width(), writer.height()))
    doc.print_(writer)


def build_account_pdf(report_dir: str, out_path: str, case_name: str = "", label: str = "") -> str:
    head = (f"<h1>微信 / QQ 数据库取证分析报告</h1>"
            f"<p class='meta'>生成时间：{datetime.datetime.now():%Y-%m-%d %H:%M:%S}"
            f"　　工具版本：v{_version()}</p>"
            + _kv([("案件", case_name or "（未关联案件）"),
                   ("账号", label or os.path.basename(report_dir)),
                   ("分析目录", report_dir)]))
    body = _account_html(report_dir, label, case_name)
    tail = f"<h3>方法与说明</h3><p class='note'>{_e(METHOD)}</p><p class='note'>{_e(NOTE)}</p>"
    _render(f"<html><head><style>{CSS}</style></head><body>{head}{body}{tail}</body></html>", out_path)
    return out_path


def build_case_pdf(case_name: str, out_path: str) -> str:
    data = C.load_case(case_name)
    accounts = C.accounts_with_stats(data)
    head = (f"<h1>微信 / QQ 数据库取证分析报告（案件汇总）</h1>"
            f"<p class='meta'>案件：{_e(case_name)}　账号数：{len(accounts)}　"
            f"生成时间：{datetime.datetime.now():%Y-%m-%d %H:%M:%S}　工具版本：v{_version()}</p>")
    parts = [head, "<h2>一、案件账号清单</h2>",
             _grid(["标签", "账号", "消息数", "时间跨度"],
                   [[a.get("label"), a.get("wxid"), f'{a.get("messages", 0):,}',
                     f'{a.get("first") or "-"} ~ {a.get("last") or "-"}'] for a in accounts])]
    parts.append("<h2>二、各账号分析</h2>")
    for a in accounts:
        rd = a.get("report_dir", "")
        if not os.path.isfile(os.path.join(rd, "analysis.db")):
            parts.append(f"<p class='note'>（{_e(a.get('label'))} 的分析目录已不存在，跳过）</p>")
            continue
        parts.append(_account_html(rd, a.get("label", ""), case_name))
    parts.append(f"<h2>三、方法与说明</h2><p class='note'>{_e(METHOD)}</p>"
                 f"<p class='note'>{_e(NOTE)}</p>")
    _render(f"<html><head><style>{CSS}</style></head><body>{''.join(parts)}</body></html>", out_path)
    return out_path
