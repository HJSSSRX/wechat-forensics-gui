# -*- coding: utf-8 -*-
"""敏感信息实体抽取：从归一化 analysis.db 里挖出手机号/身份证/银行卡/账号/钱包地址等线索。

用途（办案口径）：
    回答"这个号码/卡号/地址还在哪里出现过"——串并案、锁定涉案账户、比对多台设备。

输出：entities.json（全量）、entities.csv（Excel 可开）、entities.html（可筛选搜索）

用法：
    python -m analyze.entities                    # 自动找最新的 reports/*/analysis.db
    python -m analyze.entities --db <analysis.db> --out <目录>
    python -m analyze.entities --open             # 完成后用浏览器打开
"""
from __future__ import annotations

import argparse
import csv
import datetime
import glob
import html
import json
import os
import re
import sqlite3
import sys

TOOL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ---------------------------------------------------------------- 正则与校验

RE_PHONE = re.compile(r"(?<![0-9])1[3-9][0-9]{9}(?![0-9])")
RE_ID18 = re.compile(r"(?<![0-9A-Za-z])([1-9][0-9]{5}(?:18|19|20)[0-9]{2}"
                     r"(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])[0-9]{3}[0-9Xx])(?![0-9A-Za-z])")
RE_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
RE_URL = re.compile(r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+")
RE_IP = re.compile(r"(?<![0-9.])((?:(?:25[0-5]|2[0-4][0-9]|1?[0-9]{1,2})\.){3}"
                   r"(?:25[0-5]|2[0-4][0-9]|1?[0-9]{1,2}))(?![0-9.])")
RE_BANK = re.compile(r"(?<![0-9])(?:62|4[0-9]|5[1-5])[0-9]{13,17}(?![0-9])")
RE_WXID = re.compile(r"\bwxid_[A-Za-z0-9_\-]{4,}")
RE_WX_CONTEXT = re.compile(r"微信号?\s*[:：]\s*([A-Za-z][A-Za-z0-9_\-]{5,19})")
RE_QQ_CONTEXT = re.compile(r"(?:QQ|qq|扣扣|企鹅)\s*(?:号)?\s*[:：]?\s*([1-9][0-9]{4,10})")
RE_QQ_ADD = re.compile(r"加\s*(?:我)?\s*(?:QQ|q|Q)\s*[:：]?\s*([1-9][0-9]{4,10})")
RE_PLATE = re.compile(r"[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼]"
                      r"[A-HJ-NP-Z][A-HJ-NP-Z0-9]{4,5}[A-HJ-NP-Z0-9挂学警港澳]")
RE_TRC20 = re.compile(r"\bT[1-9A-HJ-NP-Za-km-z]{33}\b")
RE_BTC = re.compile(r"\b(?:bc1[a-z0-9]{25,62}|[13][a-km-zA-HJ-NP-Z1-9]{25,34})\b")
RE_ETH = re.compile(r"\b0x[a-fA-F0-9]{40}\b")
RE_EXPRESS = re.compile(r"(?:快递|运单|物流|单号)[^0-9A-Za-z]{0,6}([A-Za-z0-9]{10,20})")

KIND_LABEL = {
    "phone": "手机号",
    "idcard": "身份证号",
    "bankcard": "银行卡号",
    "email": "邮箱",
    "url": "链接",
    "ip": "IP 地址",
    "wxid": "微信号",
    "qq": "QQ 号",
    "plate": "车牌号",
    "usdt_trc20": "USDT 地址（TRC20）",
    "btc": "BTC 地址",
    "eth": "ETH 地址",
    "express": "快递/运单单号",
}
KIND_ORDER = list(KIND_LABEL)

_ID_W = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
_ID_C = "10X98765432"


def _valid_id18(s: str) -> bool:
    try:
        total = sum(int(s[i]) * _ID_W[i] for i in range(17))
        return _ID_C[total % 11].upper() == s[17].upper()
    except (ValueError, IndexError):
        return False


def _luhn(s: str) -> bool:
    total, alt = 0, False
    for ch in reversed(s):
        d = ord(ch) - 48
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


_TLD_OK = {
    "com", "cn", "net", "org", "edu", "gov", "io", "cc", "xyz", "top", "vip",
    "info", "me", "co", "biz", "tv", "hk", "tw", "jp", "kr", "us", "uk", "ru",
    "de", "fr", "au", "ca", "sg", "ai", "app", "dev", "shop", "site", "online",
    "club", "link", "work", "ltd", "group", "tech", "store", "pro", "mobi",
    "asia", "name", "wang", "ren", "xin", "fun", "icu", "art", "cloud", "blog",
}


def _valid_email(s: str) -> bool:
    """过滤正文里偶然出现的 a@b.c 碎片：要求常见 TLD、域名标签 >=2 字符、本地部分 >=2 字符。"""
    try:
        local, domain = s.rsplit("@", 1)
    except ValueError:
        return False
    if len(local) < 2 or len(domain) < 4:
        return False
    labels = domain.split(".")
    if any(len(x) < 2 for x in labels):
        return False
    return labels[-1].lower() in _TLD_OK


def _valid_ip(s: str) -> bool:
    parts = s.split(".")
    return len(parts) == 4 and all(0 <= int(p) <= 255 for p in parts)


def _iso(ts):
    if not ts:
        return None
    try:
        return datetime.datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, OSError, OverflowError):
        return None


def extract_from_text(text: str):
    """返回 [(kind, value)]，按优先级去重（身份证 > 银行卡 > 手机号）。"""
    found: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(kind: str, value: str):
        key = kind + "|" + value
        if key not in seen:
            seen.add(key)
            found.append((kind, value))

    for m in RE_ID18.finditer(text):
        if _valid_id18(m.group(1)):
            add("idcard", m.group(1).upper())

    for m in RE_BANK.finditer(text):
        v = m.group(0)
        if len(v) in (16, 17, 18, 19) and _luhn(v):
            add("bankcard", v)

    for m in RE_PHONE.finditer(text):
        add("phone", m.group(0))

    for m in RE_EMAIL.finditer(text):
        v = m.group(0).lower()
        if _valid_email(v):
            add("email", v)

    for m in RE_URL.finditer(text):
        add("url", m.group(0).rstrip(".,;，。；"))

    for m in RE_IP.finditer(text):
        if _valid_ip(m.group(1)):
            add("ip", m.group(1))

    # 注意：正文里大量出现的 "wxid_xxx:" 是微信存进消息体的发送者标记（群公告/合并转发），
    # 不是"泄露出的账号"，会污染线索表，所以这里只抽显式写出来的微信号。
    for m in RE_WX_CONTEXT.finditer(text):
        add("wxid", m.group(1))

    for rx in (RE_QQ_CONTEXT, RE_QQ_ADD):
        for m in rx.finditer(text):
            add("qq", m.group(1))

    for m in RE_PLATE.finditer(text):
        add("plate", m.group(0))

    for m in RE_TRC20.finditer(text):
        add("usdt_trc20", m.group(0))
    for m in RE_BTC.finditer(text):
        add("btc", m.group(0))
    for m in RE_ETH.finditer(text):
        add("eth", m.group(0))

    for m in RE_EXPRESS.finditer(text):
        add("express", m.group(1))

    return found


# ---------------------------------------------------------------- 聚合

def _display_names(c) -> dict:
    names = {}
    try:
        for u, nick, remark in c.execute("SELECT username, nickname, remark FROM contacts"):
            label = (remark or "").strip() or (nick or "").strip()
            names[u] = label or (u or "")
    except sqlite3.Error:
        pass
    return names


def build(analysis_db: str, max_examples: int = 3) -> dict:
    c = sqlite3.connect("file:" + analysis_db.replace("\\", "/") + "?immutable=1",
                        uri=True)
    try:
        c.row_factory = sqlite3.Row
        disp = _display_names(c)
        stats: dict[str, dict] = {}
        total = 0
        scanned = 0
        for r in c.execute("SELECT session_username, sender_username, create_time, "
                           "content, is_out FROM messages "
                           "WHERE content IS NOT NULL AND content != '' AND type = '1'"):
            scanned += 1
            text = r["content"] or ""
            if not text:
                continue
            hits = extract_from_text(text)
            if not hits:
                continue
            total += len(hits)
            ts = r["create_time"]
            session = r["session_username"] or ""
            sender = r["sender_username"] or ""
            who = "我" if r["is_out"] else (disp.get(sender) or sender)
            sess_disp = disp.get(session) or session
            for kind, value in hits:
                d = stats.setdefault(value, {
                    "kind": kind, "value": value, "count": 0,
                    "first_ts": None, "last_ts": None,
                    "senders": {}, "sessions": {}, "examples": [],
                })
                d["count"] += 1
                if ts:
                    if d["first_ts"] is None or ts < d["first_ts"]:
                        d["first_ts"] = ts
                    if d["last_ts"] is None or ts > d["last_ts"]:
                        d["last_ts"] = ts
                d["senders"][who] = d["senders"].get(who, 0) + 1
                d["sessions"][sess_disp] = d["sessions"].get(sess_disp, 0) + 1
                if len(d["examples"]) < max_examples:
                    d["examples"].append({
                        "time": _iso(ts), "session": sess_disp, "who": who,
                        "text": text[:160],
                    })
        c.close()
    finally:
        try:
            c.close()
        except sqlite3.Error:
            pass

    items = []
    for d in stats.values():
        items.append({
            "kind": d["kind"],
            "kind_label": KIND_LABEL.get(d["kind"], d["kind"]),
            "value": d["value"],
            "count": d["count"],
            "first_time": _iso(d["first_ts"]),
            "last_time": _iso(d["last_ts"]),
            "senders": sorted(d["senders"].items(), key=lambda kv: -kv[1])[:5],
            "sessions": sorted(d["sessions"].items(), key=lambda kv: -kv[1])[:5],
            "examples": d["examples"],
        })
    items.sort(key=lambda x: (KIND_ORDER.index(x["kind"]) if x["kind"] in KIND_ORDER else 99,
                              -x["count"]))
    by_kind = {}
    for it in items:
        by_kind[it["kind"]] = by_kind.get(it["kind"], 0) + 1
    return {
        "scanned_messages": scanned,
        "total_hits": total,
        "unique_entities": len(items),
        "by_kind": [{"kind": k, "label": KIND_LABEL.get(k, k), "count": n}
                    for k, n in sorted(by_kind.items(),
                                       key=lambda kv: KIND_ORDER.index(kv[0]))],
        "items": items,
    }


# ---------------------------------------------------------------- 输出

def to_csv(data: dict, path: str) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["类型", "值", "出现次数", "首次出现", "最后出现", "主要发送者", "主要会话"])
        for it in data["items"]:
            w.writerow([
                it["kind_label"], it["value"], it["count"],
                it["first_time"] or "", it["last_time"] or "",
                " / ".join(f"{n}({c})" for n, c in it["senders"][:3]),
                " / ".join(f"{n}({c})" for n, c in it["sessions"][:3]),
            ])


CSS = """
body{font-family:-apple-system,"Microsoft YaHei UI","Segoe UI",sans-serif;margin:0;
background:#f6f7f9;color:#1b1f24}
header{background:#111827;color:#fff;padding:18px 28px}
header h1{margin:0;font-size:19px;font-weight:600}
header p{margin:6px 0 0;font-size:12.5px;color:#9aa4b2}
.wrap{padding:20px 28px 60px}
.cards{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:18px}
.card{background:#fff;border:1px solid #e5e7eb;border-radius:10px;padding:12px 16px;min-width:120px}
.card b{display:block;font-size:22px;line-height:1.2}
.card span{font-size:12px;color:#6b7280}
.filters{margin:0 0 14px}
.filters button{border:1px solid #d1d5db;background:#fff;border-radius:16px;padding:5px 12px;
margin:0 6px 6px 0;font-size:13px;cursor:pointer}
.filters button.on{background:#111827;color:#fff;border-color:#111827}
input[type=search]{width:320px;padding:7px 10px;border:1px solid #d1d5db;border-radius:8px;font-size:13px}
table{width:100%;border-collapse:collapse;background:#fff;border:1px solid #e5e7eb;border-radius:10px;
overflow:hidden;font-size:13px}
th,td{padding:9px 12px;text-align:left;border-bottom:1px solid #f0f1f3;vertical-align:top}
th{background:#f9fafb;font-weight:600;color:#374151;position:sticky;top:0}
tr:hover td{background:#fcfdff}
.kind{display:inline-block;background:#eef2ff;color:#3730a3;border-radius:4px;padding:1px 7px;font-size:12px}
.val{font-family:Consolas,monospace;font-size:12.5px;word-break:break-all}
.small{color:#6b7280;font-size:12px}
.ex{color:#4b5563;font-size:12px;margin-top:4px}
"""

JS = """
var curKind='';
function filterKind(k){
  curKind=k;
  document.querySelectorAll('.filters button').forEach(function(b){
    b.classList.toggle('on', b.dataset.kind===k);
  });
  applyFilter();
}
function applyFilter(){
  var q=(document.getElementById('q').value||'').toLowerCase();
  document.querySelectorAll('tbody tr').forEach(function(tr){
    var okKind = !curKind || tr.dataset.kind===curKind;
    var okText = !q || tr.textContent.toLowerCase().indexOf(q)>=0;
    tr.style.display = (okKind && okText) ? '' : 'none';
  });
}
document.addEventListener('DOMContentLoaded', function(){
  document.getElementById('q').addEventListener('input', applyFilter);
  filterKind('');
});
"""


def render_html(data: dict, path: str, title: str = "敏感信息实体") -> None:
    e = html.escape
    parts = []
    parts.append("<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'>")
    parts.append("<meta name='viewport' content='width=device-width,initial-scale=1'>")
    parts.append("<title>" + e(title) + "</title><style>" + CSS + "</style></head><body>")
    parts.append("<header><h1>" + e(title) + "</h1><p>扫描 " +
                 f"{data['scanned_messages']:,} 条文本消息 · 命中 {data['total_hits']:,} 处 · "
                 f"去重 {data['unique_entities']:,} 个实体 · 生成于 " +
                 datetime.datetime.now().strftime("%Y-%m-%d %H:%M") + "</p></header>")
    parts.append("<div class='wrap'><div class='cards'>")
    for k in data["by_kind"]:
        parts.append("<div class='card'><b>" + f"{k['count']:,}" +
                     "</b><span>" + e(k["label"]) + "</span></div>")
    parts.append("</div>")

    parts.append("<div class='filters'>")
    parts.append("<button data-kind='' onclick=\"filterKind('')\">全部</button>")
    for k in data["by_kind"]:
        parts.append("<button data-kind='" + k["kind"] + "' onclick=\"filterKind('" +
                     k["kind"] + "')\">" + e(k["label"]) + " " + f"{k['count']:,}" + "</button>")
    parts.append("<input type='search' id='q' placeholder='搜索号码/地址/发送者…'>")
    parts.append("</div>")

    parts.append("<table><thead><tr><th style='width:110px'>类型</th><th>值</th>"
                 "<th style='width:70px'>次数</th><th style='width:170px'>时间范围</th>"
                 "<th>主要发送者 / 会话</th></tr></thead><tbody>")
    for it in data["items"]:
        senders = "、".join(f"{e(n)}<span class='small'>({c})</span>" for n, c in it["senders"][:3]) or "-"
        sessions = "、".join(f"{e(n)}<span class='small'>({c})</span>" for n, c in it["sessions"][:2]) or "-"
        ex = ""
        if it["examples"]:
            first = it["examples"][0]
            ex = ("<div class='ex'>" + e((first.get("time") or "") + " · " +
                  (first.get("who") or "") + "：" + (first.get("text") or "")) + "</div>")
        parts.append(
            "<tr data-kind='" + it["kind"] + "'>"
            "<td><span class='kind'>" + e(it["kind_label"]) + "</span></td>"
            "<td><div class='val'>" + e(it["value"]) + "</div>" + ex + "</td>"
            "<td>" + f"{it['count']:,}" + "</td>"
            "<td class='small'>" + e(it["first_time"] or "-") + "<br>" +
            e(it["last_time"] or "-") + "</td>"
            "<td class='small'>" + senders + "<br>" + sessions + "</td></tr>")
    parts.append("</tbody></table></div><script>" + JS + "</script></body></html>")

    with open(path, "w", encoding="utf-8") as f:
        f.write("".join(parts))


def find_latest_analysis_db() -> str | None:
    pats = [os.path.join(TOOL_DIR, "reports", "*", "analysis.db"),
            os.path.join("reports", "*", "analysis.db")]
    best = None
    for p in pats:
        for f in glob.glob(p):
            if best is None or os.path.getmtime(f) > os.path.getmtime(best):
                best = f
    return best


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="从 analysis.db 抽取敏感信息实体")
    ap.add_argument("--db", default="", help="analysis.db 路径（默认自动找最新的 reports/*/analysis.db）")
    ap.add_argument("--out", default="", help="输出目录（默认与 analysis.db 同目录）")
    ap.add_argument("--open", action="store_true", help="生成后用浏览器打开")
    args = ap.parse_args(argv)

    db = args.db or find_latest_analysis_db()
    if not db or not os.path.isfile(db):
        print("ERROR: 没找到 analysis.db。请先在主界面运行「仅分析 / 重新生成最新报告」，或指定 --db 路径。")
        return 2
    out_dir = args.out or os.path.dirname(os.path.abspath(db))
    os.makedirs(out_dir, exist_ok=True)

    print(f"读取 {db}")
    data = build(db)
    print(f"扫描 {data['scanned_messages']:,} 条文本消息，命中 {data['total_hits']:,} 处，"
          f"去重 {data['unique_entities']:,} 个实体")
    for k in data["by_kind"]:
        print(f"  {k['label']:<16} {k['count']:>6,}")

    with open(os.path.join(out_dir, "entities.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    to_csv(data, os.path.join(out_dir, "entities.csv"))
    html_path = os.path.join(out_dir, "entities.html")
    render_html(data, html_path)

    print("\n输出：")
    print("  " + html_path)
    print("  " + os.path.join(out_dir, "entities.csv"))
    print("  " + os.path.join(out_dir, "entities.json"))
    if args.open:
        try:
            os.startfile(html_path)
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(main())
