# -*- coding: utf-8 -*-
"""把分析结果导出为 Word 取证报告（python-docx，纯离线）。

支持两种粒度：
    build_account_docx(report_dir, out, case_name, label)   # 单个账号
    build_case_docx(case_name, out)                          # 整个案件（多账号）
"""
from __future__ import annotations

import datetime
import json
import os
import sys

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

TOOL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if TOOL_DIR not in sys.path:
    sys.path.insert(0, TOOL_DIR)

from app import data as D          # noqa: E402
from app import case as C          # noqa: E402

FONT = "微软雅黑"


def _version() -> str:
    try:
        with open(os.path.join(TOOL_DIR, "version.json"), encoding="utf-8") as f:
            return json.load(f).get("version", "?")
    except (OSError, json.JSONDecodeError):
        return "?"


def _new_doc() -> Document:
    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = FONT
    style.font.size = Pt(10.5)
    rpr = style.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        from docx.oxml import OxmlElement
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    rfonts.set(qn("w:eastAsia"), FONT)
    for section in doc.sections:
        section.left_margin = Cm(2.2)
        section.right_margin = Cm(2.2)
        section.top_margin = Cm(2.0)
        section.bottom_margin = Cm(2.0)
    return doc


def _h(doc, text: str, level: int = 1):
    p = doc.add_heading(text, level=level)
    for run in p.runs:
        run.font.name = FONT
        run._element.rPr.rFonts.set(qn("w:eastAsia"), FONT)
    return p


def _kv_table(doc, rows: list[tuple[str, str]], widths=(4.5, 11.5)):
    t = doc.add_table(rows=0, cols=2)
    t.style = "Table Grid"
    for k, v in rows:
        cells = t.add_row().cells
        cells[0].text = str(k)
        cells[1].text = "" if v is None else str(v)
        for c, w in zip(cells, widths):
            c.width = Cm(w)
    return t


def _grid(doc, header: list[str], rows: list[list[str]], widths=None, max_rows: int = 200):
    t = doc.add_table(rows=1, cols=len(header))
    t.style = "Table Grid"
    for i, h in enumerate(header):
        cell = t.rows[0].cells[i]
        cell.text = h
        for p in cell.paragraphs:
            for r in p.runs:
                r.bold = True
    for row in rows[:max_rows]:
        cells = t.add_row().cells
        for i, val in enumerate(row[: len(header)]):
            cells[i].text = "" if val is None else str(val)
    if widths:
        for row in t.rows:
            for i, w in enumerate(widths[: len(header)]):
                row.cells[i].width = Cm(w)
    return t


def _note(doc, text: str):
    p = doc.add_paragraph(text)
    for r in p.runs:
        r.font.size = Pt(9)
    return p


def _account_block(doc, report_dir: str, label: str, case_name: str = "",
                   with_details: bool = True):
    ov = D.overview(report_dir)
    ents = D.entities(report_dir) or {}
    tr = D.transfers(report_dir) or {"items": [], "summary": {}}
    sess = D.sessions(report_dir)

    _h(doc, f"账号：{label or ov.get('owner', '')}", 2)
    _kv_table(doc, [
        ("账号标识", ov.get("owner") or ""),
        ("消息总数", f"{ov.get('messages', 0):,}"),
        ("联系人", f"{ov.get('contacts', 0):,}"),
        ("会话", f"{ov.get('sessions', 0):,}（群聊 {ov.get('groups', 0):,}）"),
        ("时间跨度", f"{ov.get('first') or '-'} ~ {ov.get('last') or '-'}"),
        ("数据来源", report_dir),
    ])
    doc.add_paragraph("")

    if with_details:
        _h(doc, "敏感信息线索", 3)
        kinds = ents.get("by_kind", [])
        if kinds:
            _grid(doc, ["类型", "数量"],
                  [[k.get("label", ""), k.get("count", 0)] for k in kinds],
                  widths=[6, 4], max_rows=20)
            doc.add_paragraph("")
            items = ents.get("items", [])[:30]
            if items:
                _note(doc, f"按类型与出现次数排序，列出前 {len(items)} 条（完整清单见 entities.csv）：")
                _grid(doc, ["类型", "值", "次数", "首次出现", "最后出现"],
                      [[it.get("kind_label", ""), it.get("value", ""), it.get("count", 0),
                        it.get("first_time") or "", it.get("last_time") or ""] for it in items],
                      widths=[2.6, 7.0, 1.6, 2.6, 2.6])
        else:
            _note(doc, "本次分析未抽取到敏感信息实体。")
        doc.add_paragraph("")

        _h(doc, "资金流水", 3)
        items = tr.get("items", [])
        if items:
            recv = sum(float(x.get("amount") or 0) for x in items if x.get("direction") == "收")
            send = sum(float(x.get("amount") or 0) for x in items if x.get("direction") == "发")
            gp = sum(1 for x in items if (x.get("kind") or "") == "群收款")
            _kv_table(doc, [("笔数", f"{len(items):,}（群收款 {gp}）"),
                            ("我收合计", f"¥{recv:,.2f}"),
                            ("我发合计", f"¥{send:,.2f}"), ("净额", f"¥{recv - send:,.2f}")])
            doc.add_paragraph("")
            rows = []
            for x in sorted(items, key=lambda y: -(y.get("time") or 0))[:200]:
                rows.append([_iso(x.get("time")), x.get("kind") or "转账",
                             x.get("direction") or "",
                             f'{float(x.get("amount") or 0):,.2f}',
                             x.get("counterparty") or x.get("counterparty_wxid") or "",
                             x.get("memo") or ""])
            _grid(doc, ["时间", "类型", "方向", "金额", "对手方", "备注"], rows,
                  widths=[3.2, 1.9, 1.3, 2.1, 5.0, 3.3])
            if len(items) > 200:
                _note(doc, f"（共 {len(items):,} 笔，此处列出最近 200 笔；全量见 transfers.csv）")
        else:
            _note(doc, "未发现转账流水。")
        doc.add_paragraph("")

        _h(doc, "活跃会话 Top 20", 3)
        rows = [[s["name"], f'{s["count"]:,}', s.get("last") or ""] for s in sess[:20]]
        _grid(doc, ["会话 / 联系人", "消息数", "最近时间"], rows, widths=[9.5, 2.5, 3.8])
        doc.add_paragraph("")


def _iso(ts):
    if not ts:
        return ""
    try:
        return datetime.datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")
    except (ValueError, OSError, OverflowError):
        return ""


def _cover(doc, title: str, subtitle_rows: list[tuple[str, str]]):
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run(title)
    run.font.size = Pt(22)
    run.bold = True
    run.font.name = FONT
    run._element.rPr.rFonts.set(qn("w:eastAsia"), FONT)
    p2 = doc.add_paragraph()
    p2.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r2 = p2.add_run(f"生成时间：{datetime.datetime.now():%Y-%m-%d %H:%M:%S}    工具版本：v{_version()}")
    r2.font.size = Pt(9)
    doc.add_paragraph("")
    _kv_table(doc, subtitle_rows)
    doc.add_paragraph("")


METHOD_TEXT = (
    "检验方法：使用本工具在内置运行时下离线解析微信 4.x 的 SQLCipher4 数据库，"
    "经密钥提取、库解密、字段归一化后生成分析库（analysis.db），再基于该库统计、"
    "抽取线索与还原时间线。全过程不联网、不上传数据。"
)


def build_account_docx(report_dir: str, out_path: str, case_name: str = "",
                       label: str = "") -> str:
    doc = _new_doc()
    _cover(doc, "微信 / QQ 数据库取证分析报告", [
        ("案件", case_name or "（未关联案件）"),
        ("账号", label or os.path.basename(report_dir)),
        ("分析目录", report_dir),
    ])
    _h(doc, "一、数据概况", 1)
    _account_block(doc, report_dir, label, case_name, with_details=True)
    _h(doc, "二、方法与说明", 1)
    _note(doc, METHOD_TEXT)
    _note(doc, "说明：解密产物为明文敏感数据，请按证据管理规定保管；"
               "图片（微信 4.2 容器）与未缓存语音可能无法离线还原，报告中如实反映。")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    doc.save(out_path)
    return out_path


def build_case_docx(case_name: str, out_path: str) -> str:
    data = C.load_case(case_name)
    accounts = C.accounts_with_stats(data)
    doc = _new_doc()
    _cover(doc, "微信 / QQ 数据库取证分析报告（案件汇总）", [
        ("案件", case_name),
        ("账号数", str(len(accounts))),
        ("导出目录", os.path.dirname(os.path.abspath(out_path))),
    ])
    _h(doc, "一、案件账号清单", 1)
    _grid(doc, ["标签", "账号", "消息数", "时间跨度"],
          [[a.get("label", ""), a.get("wxid", ""), f'{a.get("messages", 0):,}',
            f'{a.get("first") or "-"} ~ {a.get("last") or "-"}'] for a in accounts],
          widths=[3.5, 6.0, 2.4, 6.4])
    doc.add_paragraph("")
    _h(doc, "二、各账号分析", 1)
    for a in accounts:
        rd = a.get("report_dir", "")
        if not os.path.isfile(os.path.join(rd, "analysis.db")):
            _note(doc, f"（{a.get('label')} 的分析目录已不存在，跳过）")
            continue
        _account_block(doc, rd, a.get("label", ""), case_name, with_details=True)
    _h(doc, "三、方法与说明", 1)
    _note(doc, METHOD_TEXT)
    _note(doc, "说明：本报告为案件汇总，跨账号线索可结合「案件工作区」的检索结果人工比对。")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    doc.save(out_path)
    return out_path
