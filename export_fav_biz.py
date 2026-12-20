#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""导出「微信公众号 + 收藏夹」为离线可看的 zip 归档。

输入：decrypted/wechat/<wxid>/ 下的 favorite.db、biz_message_*.db、contact.db
输出：reports/<wxid>_公众号收藏_<时间戳>/ 目录 + 归档.zip

用法：
  python export_fav_biz.py [--wxid WXID] [--out-dir DIR]
                           [--with-snapshot] [--download-covers]

说明：
  - 默认只导出元数据 + 分类 + 可点链接，封面图/缩略图用公开 URL 直链（联网时显示）。
  - --download-covers  把公开封面图/缩略图下载到本地 assets/，断网也能看图。
  - --with-snapshot    联网抓取文章正文存离线 HTML（需 pip install requests）。
  - --with-media       联网从 CDN 下载收藏图片/文件/视频本体并解密（阶段 C；老数据 CDN 多已失效）。

完整说明见计划：twinkling-strolling-dongarra.md
"""
from __future__ import annotations

import argparse
import datetime
import glob
import hashlib
import html as _html
import json
import os
import re
import sqlite3
import sys
import zipfile
from collections import Counter

# ---- 常量 ----
FAV_TYPE = {2: "图片", 4: "视频", 5: "链接", 8: "文件"}
FAV_ORDER = [2, 5, 8, 4]  # 分类展示顺序：图片/链接/文件/视频

# ---- 主题分类（纯本地关键词规则，可解释、可复现、零依赖）----
CATEGORY_RULES = [
    ("游戏动漫", ["游戏", "赛季", "攻略", "角色", "抽卡", "皮肤", "副本", "手游", "端游",
              "电竞", "开服", "公测", "内测", "二次元", "动漫", "漫画", "动画", "番剧",
              "手办", "cosplay", "玩家", "公会", "联赛"]),
    ("警务法治", ["公安", "警察", "警方", "禁毒", "反诈", "诈骗", "违法", "犯罪", "普法",
              "警事", "警情", "通报", "案件", "嫌疑人", "执法", "法治", "警示", "骗局", "通缉"]),
    ("新闻时政", ["新闻", "时政", "政策", "国家", "政府", "国务院", "外交部", "公报", "会议",
              "领导人", "发布会", "疫情", "社会", "改革", "日报", "资讯", "报道", "记者",
              "头条", "快讯", "专题"]),
    ("科技数码", ["科技", "数码", "手机", "芯片", "人工智能", "互联网", "软件", "电脑",
              "5g", "安卓", "苹果", "华为", "小米", "程序", "算法", "硬件", "ai"]),
    ("财经理财", ["财经", "股票", "基金", "理财", "投资", "银行", "金融", "股市", "a股",
              "房地产", "房价", "经济", "利率", "保险", "债券", "汇率", "支付", "账单",
              "收款", "到账", "交易"]),
    ("健康养生", ["健康", "养生", "医疗", "医生", "疾病", "癌症", "减肥", "营养", "中医",
              "医院", "睡眠", "运动", "健身", "体检", "免疫力"]),
    ("情感心理", ["情感", "心理", "爱情", "婚姻", "恋爱", "人生", "成长", "治愈", "焦虑",
              "抑郁", "幸福", "心灵", "关系", "情绪"]),
    ("广告营销", ["广告", "营销", "促销", "优惠", "折扣", "秒杀", "免费", "领取", "红包",
              "福利", "限时", "抢购", "团购", "抽奖", "立减", "上新", "开售", "新品",
              "门店", "排队", "下单", "外卖", "咖啡", "奶茶", "领券"]),
    ("政务民生", ["民生", "政务", "社保", "公积金", "医保", "办事", "缴费", "交通", "天气",
              "停水", "停电", "社区", "街道", "疫苗", "核酸", "补贴"]),
    ("教育职场", ["教育", "学习", "考试", "学校", "大学", "考研", "高考", "职场", "面试",
              "简历", "招聘", "课程", "英语", "培训", "证书", "读书"]),
    ("娱乐影视", ["娱乐", "明星", "电影", "电视剧", "综艺", "音乐", "八卦", "演员", "导演",
              "票房", "演唱会"]),
    ("生活美食", ["美食", "菜谱", "做饭", "旅游", "旅行", "穿搭", "家居", "生活", "宠物",
              "亲子", "育儿", "汽车", "摄影"]),
]


def classify(text: str) -> str:
    """标题/摘要/来源 关键词命中即归类；未命中归「其他」。"""
    t = (text or "").lower()
    for cat, kws in CATEGORY_RULES:
        for kw in kws:
            if kw in t:
                return cat
    return "其他"

BASE_CSS = """
:root{--bg:#f6f7f9;--card:#fff;--fg:#1f2328;--muted:#6b7280;--accent:#2563eb;--line:#e5e7eb}
*{box-sizing:border-box}
body{font-family:"Segoe UI","Microsoft YaHei",sans-serif;background:var(--bg);color:var(--fg);
     margin:0;padding:24px;line-height:1.6}
.wrap{max-width:920px;margin:0 auto}
h1{font-size:22px;margin:0 0 4px}
h2{font-size:17px;margin:28px 0 12px;padding-bottom:8px;border-bottom:2px solid var(--line)}
.meta{color:var(--muted);font-size:13px;margin-bottom:8px}
a{color:var(--accent);text-decoration:none}
a:hover{text-decoration:underline}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin-bottom:12px}
.card .t{font-size:15px;font-weight:600;color:var(--fg);display:block;margin-bottom:4px}
.card .d{color:var(--muted);font-size:13px;margin:2px 0}
.card .time{color:var(--muted);font-size:12px}
.thumb{float:right;width:88px;height:66px;object-fit:cover;border-radius:6px;margin:0 0 8px 12px;
       background:#eee;border:1px solid var(--line)}
ul.plain{list-style:none;padding:0;margin:0}
ul.plain li{margin:8px 0}
ul.plain a{font-size:15px}
ul.plain .cnt{color:var(--muted);font-size:13px;margin-left:6px}
.back{display:inline-block;margin-bottom:16px;font-size:13px;color:var(--accent)}
.tag{display:inline-block;background:#eef2ff;color:var(--accent);border-radius:5px;
     padding:1px 8px;font-size:12px;margin-right:6px}
.snapshot{display:inline-block;margin-top:6px;font-size:13px;color:var(--accent)}
.snap{display:inline-block;margin-left:8px;font-size:12px;color:var(--accent)}
.searchbar{margin:14px 0}
.searchbar input{width:100%;padding:10px 14px;font-size:15px;border:1px solid var(--line);
  border-radius:8px;background:var(--card);color:var(--fg)}
.catnav{margin:10px 0 4px;display:flex;flex-wrap:wrap;gap:8px}
.chip{background:var(--card);border:1px solid var(--line);border-radius:999px;padding:4px 12px;
  cursor:pointer;font-size:13px;color:var(--fg);user-select:none}
.chip:hover{border-color:var(--accent)}
.chip.on{background:var(--accent);color:#fff;border-color:var(--accent)}
.chip .n{opacity:.6;margin-left:4px}
.cat-head{margin:18px 0 8px;font-size:15px;font-weight:700;color:var(--accent);
  border-bottom:1px solid var(--line);padding-bottom:4px}
.cat-head .kw{font-weight:400;color:var(--muted);font-size:12px}
mark{background:#fff3b0;color:inherit;padding:0 1px;border-radius:2px}
.note{color:var(--muted);font-size:12px;background:#fef9e7;border:1px solid #f0e2b6;
  border-radius:8px;padding:10px 12px;margin:14px 0}
.dim{color:var(--muted)}
.tag.kind{background:#eef2ff;color:var(--accent)}
.tag.cat{background:#e8f5e9;color:#2e7d32}
.result-count{color:var(--muted);font-size:13px;margin-left:10px}
"""


def esc(s) -> str:
    return _html.escape("" if s is None else str(s), quote=True)


def _zstd_decompress(data):
    """微信 4.x 把 appmsg 正文用 zstd 压缩（magic 28 B5 2F FD）；失败返回 None。"""
    if not isinstance(data, (bytes, bytearray)) or len(data) < 8:
        return None
    if bytes(data[:4]) != b"\x28\xb5\x2f\xfd":
        return None
    try:
        import zstandard as zstd
        return zstd.ZstdDecompressor().decompress(data, max_output_size=300_000)
    except Exception:
        return None


def _xml_tag(s: str, name: str) -> str:
    """从 XML 文本里抓 <name>…</name> 的正文（去 CDATA + 反转义）。"""
    if not s:
        return ""
    m = re.search(r"<" + name + r"[^>]*>(.*?)</" + name + r">", s, re.S | re.I)
    if not m:
        return ""
    v = re.sub(r"^<!\[CDATA\[|\]\]>$", "", m.group(1).strip())
    return _html.unescape(v).strip()


def _fmt_time(ts) -> str:
    if not ts:
        return ""
    try:
        return datetime.datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")
    except (ValueError, OSError, OverflowError):
        return ""


def _safe_name(name: str) -> str:
    """公众号名 → 安全文件名（去掉 Windows 非法字符）。"""
    for ch in r'\/:*?"<>|':
        name = name.replace(ch, "_")
    return name.strip() or "未命名"


# ---- 账号探测 ----
def _detect_wxid(decrypted_dir: str) -> str:
    """在 decrypted/wechat/ 下找第一个含 favorite.db 的账号目录。"""
    for d in sorted(glob.glob(os.path.join(decrypted_dir, "wechat", "*"))):
        if os.path.isdir(d) and os.path.exists(os.path.join(d, "favorite", "favorite.db")):
            return os.path.basename(d)
    return ""


# ---- 收藏解析 ----
def _load_favorites(fav_db: str) -> list[dict]:
    """读 favorite.db → 14 条收藏，每条归一化为 dict。"""
    if not os.path.exists(fav_db):
        return []
    items: list[dict] = []
    c = sqlite3.connect(fav_db)
    try:
        rows = c.execute(
            "SELECT local_id, type, update_time, fromusr, realchatname, content "
            "FROM fav_db_item ORDER BY update_time DESC"
        ).fetchall()
    except sqlite3.OperationalError:
        rows = []
    c.close()

    for lid, typ, ut, fromusr, realchat, content in rows:
        if isinstance(content, bytes):
            content = content.decode("utf-8", "replace")
        s = content or ""
        # 兜底：favitem type 属性优先，其次 DB type 字段
        favtype = typ or 0
        m = re.search(r'<favitem type="(\d+)"', s, re.I)
        if m:
            favtype = int(m.group(1))

        title = _xml_tag(s, "datatitle") or _xml_tag(s, "pagetitle") or _xml_tag(s, "desc")
        url = _xml_tag(s, "link") or _xml_tag(s, "stream_weburl")
        desc = _xml_tag(s, "datadesc")
        thumb = (_xml_tag(s, "pagethumb_url") or _xml_tag(s, "dataext")
                 or _xml_tag(s, "cdn_thumburl"))
        fmt = _xml_tag(s, "datafmt")
        fullmd5 = _xml_tag(s, "fullmd5")
        fullsize = _xml_tag(s, "fullsize")
        cdn_dataurl = _xml_tag(s, "cdn_dataurl")
        cdn_datakey = _xml_tag(s, "cdn_datakey")
        # 文件类：desc/datafmt/datatitle 就是文件名
        filename = ""
        if favtype == 8:
            filename = _xml_tag(s, "datatitle") or _xml_tag(s, "desc")
        src = fromusr or ""
        if realchat:
            src = f"{src}@{realchat}" if src else realchat

        items.append({
            "lid": lid, "type": favtype, "type_name": FAV_TYPE.get(favtype, f"其他({favtype})"),
            "title": title, "url": url, "desc": desc, "thumb": thumb,
            "filename": filename, "fmt": fmt, "fullmd5": fullmd5, "fullsize": fullsize,
            "cdn_dataurl": cdn_dataurl, "cdn_datakey": cdn_datakey,
            "from": src, "time": _fmt_time(ut), "content": s,
        })
    return items


# ---- 公众号解析 ----
def _friendly_username(u: str) -> str:
    """特殊 username → 可读名。"""
    if u == "notifymessage":
        return "服务通知"
    if u == "brandprivatemsg@hardcode":
        return "品牌私信"
    if u.endswith("@app"):
        return u[:-4]
    return u


def _load_accounts(biz_dbs: list[str], contact_db: str) -> dict[str, list[dict]]:
    """读 biz_message_*.db → 按公众号分组。

    反查用各 biz db 自己的 Name2Id（覆盖全部 Msg 表，含已取关/服务通知等特殊账号），
    而非 contact 表（只含当前关注的 gh_）。显示名优先级：contact 昵称 > appname 多数 > 友好化 username。
    """
    gh_name: dict[str, str] = {}
    if os.path.exists(contact_db):
        c = sqlite3.connect(contact_db)
        try:
            for u, n in c.execute(
                "SELECT username, nick_name FROM contact WHERE username LIKE 'gh_%'"
            ):
                gh_name[u] = (n or "").strip() or u
        except sqlite3.OperationalError:
            pass
        c.close()

    # 特殊渠道：notifymessage 是「服务通知」、brandprivatemsg 是「品牌私信」——
    # 它们共用一个 username 承载多个服务号，必须按每条消息的 appname 拆，否则会串号。
    SPECIAL_CHANNELS = {"notifymessage", "brandprivatemsg@hardcode"}

    std: dict[str, dict] = {}          # username -> {appnames, items}（标准 gh，改名不拆）
    special_accounts: dict[str, list] = {}  # appname -> items（服务通知/品牌私信按服务号拆）
    for db in biz_dbs:
        if not os.path.exists(db):
            continue
        c = sqlite3.connect(db)
        name2id: dict[int, str] = {}
        try:
            name2id = {rid: u for rid, u in c.execute(
                "SELECT rowid, user_name FROM Name2Id")}
        except sqlite3.OperationalError:
            pass
        u_md5 = {hashlib.md5(u.encode("utf-8")).hexdigest(): u
                 for u in name2id.values() if u}
        tabs = [r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%'")]
        tabs = [t for t in tabs if re.fullmatch(r"Msg_[0-9a-f]{32}", t)]
        for t in tabs:
            h = t[4:]
            username = u_md5.get(h) or h
            is_special = username in SPECIAL_CHANNELS or username.endswith("@app")
            try:
                rows = c.execute(
                    f'SELECT local_type, message_content, compress_content, create_time '
                    f'FROM "{t}"'
                ).fetchall()
            except sqlite3.OperationalError:
                continue
            for lt, mc, cc, ct in rows:
                if (lt & 0xFFFFFFFF) != 49:
                    continue
                raw = cc or mc
                s = None
                if isinstance(raw, (bytes, bytearray)):
                    s = _zstd_decompress(raw)
                    if s is None:
                        s = raw.decode("utf-8", "replace")
                    else:
                        s = s.decode("utf-8", "replace")
                elif isinstance(raw, str):
                    s = raw
                else:
                    s = ""
                title = _xml_tag(s, "title")
                url = _xml_tag(s, "url")
                des = _xml_tag(s, "des")
                cover = _xml_tag(s, "cover")
                appname = _xml_tag(s, "appname")
                item = {"title": title, "url": url, "cover": cover,
                        "des": des, "time": _fmt_time(ct)}
                if is_special:
                    name = appname or _friendly_username(username)
                    special_accounts.setdefault(name, []).append(item)
                else:
                    acc = std.setdefault(username, {"appnames": Counter(), "items": []})
                    if appname:
                        acc["appnames"][appname] += 1
                    acc["items"].append(item)
        c.close()

    # 合并：服务通知按 appname 拆开的，与同名公众号订阅自动合并（setdefault）
    accounts: dict[str, list[dict]] = {}
    for name, items in special_accounts.items():
        items.sort(key=lambda x: x["time"], reverse=True)
        accounts.setdefault(name, []).extend(items)
    for username, acc in std.items():
        if username in gh_name:
            name = gh_name[username]
        elif acc["appnames"]:
            name = acc["appnames"].most_common(1)[0][0]
        else:
            name = _friendly_username(username)
        acc["items"].sort(key=lambda x: x["time"], reverse=True)
        accounts.setdefault(name, []).extend(acc["items"])
    return accounts


# ---- HTML 生成 ----
def _page(title: str, body: str, back_href: str | None = None) -> str:
    back = f'<a class="back" href="{esc(back_href)}">← 返回索引</a>' if back_href else ""
    return (
        "<!DOCTYPE html>\n<html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        f"<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        f"<title>{esc(title)}</title><style>{BASE_CSS}</style></head><body>"
        f"<div class=\"wrap\">{back}<h1>{esc(title)}</h1>{body}</div></body></html>"
    )


def _build_account_page(name: str, items: list[dict], outdir: str, rel_cover: dict,
                        rel_snap: dict | None = None) -> None:
    rel_snap = rel_snap or {}
    cards = []
    for it in items:
        cover_html = ""
        if it["cover"]:
            src = rel_cover.get(it["cover"], it["cover"])
            cover_html = f'<img class="thumb" loading="lazy" src="{esc(src)}" alt="">'
        title = it["title"] or "(无标题)"
        title_html = (f'<a class="t" href="{esc(it["url"])}" target="_blank">'
                      f'{esc(title)}</a>') if it["url"] else f'<span class="t">{esc(title)}</span>'
        snap_html = ""
        if it["url"] and rel_snap.get(it["url"]):
            snap_html = (f'<a class="snap" href="{esc(rel_snap[it["url"]])}" target="_blank">'
                         f'📄 正文快照</a>')
        des = f'<div class="d">{esc(it["des"])}</div>' if it["des"] else ""
        time = f'<span class="time">{esc(it["time"])}</span>' if it["time"] else ""
        cards.append(f'<div class="card">{cover_html}{title_html}{snap_html}{des}{time}</div>')
    body = f'<p class="meta">共 {len(items)} 篇推送</p>' + "".join(cards)
    path = os.path.join(outdir, "公众号", f"{_safe_name(name)}.html")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(_page(name, body, back_href="../index.html"))


def _build_fav_page(kind: str, items: list[dict], outdir: str, rel_thumb: dict,
                    rel_snap: dict | None = None, rel_media: dict | None = None) -> None:
    rel_snap = rel_snap or {}
    rel_media = rel_media or {}
    cards = []
    for it in items:
        thumb_html = ""
        if it["thumb"]:
            src = rel_thumb.get(it["thumb"], it["thumb"])
            thumb_html = f'<img class="thumb" loading="lazy" src="{esc(src)}" alt="">'
        title = it["title"] or it["filename"] or f'{it["type_name"]}收藏'
        if it["url"]:
            title_html = (f'<a class="t" href="{esc(it["url"])}" target="_blank">'
                          f'{esc(title)}</a>')
        else:
            title_html = f'<span class="t">{esc(title)}</span>'
        snap_html = ""
        if it["url"] and rel_snap.get(it["url"]):
            snap_html = (f'<a class="snap" href="{esc(rel_snap[it["url"]])}" target="_blank">'
                         f'📄 正文快照</a>')
        media_html = ""
        m = rel_media.get(it["lid"])
        if m:
            media_html = (f'<a class="snap" href="{esc(m["path"])}" target="_blank">'
                          f'📥 本体已还原（{m["ext"]} · {m["size"]}B）</a>')
        elif it.get("cdn_dataurl"):
            media_html = ('<span class="snap dim" title="该收藏的媒体本体在腾讯 CDN 已清理，'
                          '本地无缓存，无法还原（非程序故障）">本体：CDN 已失效（老收藏）</span>')
        meta = []
        if it["filename"] and it["filename"] != title:
            meta.append(f'文件名：{esc(it["filename"])}')
        if it["fmt"]:
            meta.append(f'格式：{esc(it["fmt"])}')
        if it["fullsize"]:
            meta.append(f'大小：{esc(it["fullsize"])} 字节')
        if it["from"]:
            meta.append(f'来源：{esc(it["from"])}')
        if it["time"]:
            meta.append(f'时间：{esc(it["time"])}')
        des = f'<div class="d">{esc(it["desc"])}</div>' if it["desc"] else ""
        meta_html = f'<div class="d">{"　".join(meta)}</div>' if meta else ""
        cards.append(f'<div class="card">{thumb_html}{title_html}{snap_html}{media_html}{des}{meta_html}</div>')
    note = ""
    if any(it.get("cdn_dataurl") and not rel_media.get(it["lid"]) for it in items):
        note = ('<p class="note">说明：部分收藏标注「本体：CDN 已失效」——多为 2016–2023 '
                '老数据，腾讯 CDN 已清理、本体本地无缓存、不可还原（属数据生命周期限制，'
                '非程序故障）；仍存活的新收藏可正常还原。仅封面/快照可查看。</p>')
    body = f'<p class="meta">共 {len(items)} 条</p>' + note + "".join(cards)
    path = os.path.join(outdir, "收藏", f"{kind}.html")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(_page(f"{kind}收藏", body, back_href="../index.html"))


# 索引页搜索/分类的前端逻辑（纯本地、无外部依赖）。占位符由 _build_index 注入 JSON。
_INDEX_JS = r"""<script>
(function(){
  const DATA = __ITEMS_JSON__;
  const CATS = __CATS_JSON__;
  let curCat = '全部', curQ = '';
  function esc(s){return String(s==null?'':s).replace(/[&<>"]/g,function(m){return({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'})[m];});}
  function hl(s,q){
    const e=esc(s);
    if(!q)return e;
    const qe=q.replace(/[.*+?^${}()|[\]\\]/g,'\\$&');
    return e.replace(new RegExp(qe,'gi'),function(m){return '<mark>'+m+'</mark>';});
  }
  function card(e){
    let top='<div class="d"><span class="tag kind">'+esc(e.kind)+'</span><span class="tag cat">'+esc(e.cat)+'</span><span class="time">'+esc(e.account)+(e.time?' · '+esc(e.time):'')+'</span></div>';
    let title=e.url?'<a class="t" href="'+esc(e.url)+'" target="_blank">'+hl(e.title,curQ)+'</a>':'<span class="t">'+hl(e.title,curQ)+'</span>';
    let des=e.des?'<div class="d">'+hl(e.des,curQ)+'</div>':'';
    let notes='';
    if(e.kind==='收藏'){
      if(e.media)notes+='<a class="snap" href="'+esc(e.media.path)+'" target="_blank">📥 本体已还原</a>';
      else if(e.cdn_dead)notes+='<span class="snap dim">本体：CDN 已失效（老收藏）</span>';
    }
    if(e.snap)notes+=(notes?' ':'')+'<a class="snap" href="'+esc(e.snap)+'" target="_blank">📄 正文快照</a>';
    return '<div class="card">'+top+title+des+notes+'</div>';
  }
  function render(){
    const q=curQ.toLowerCase();
    const list=DATA.filter(function(e){
      if(curCat!=='全部'&&e.cat!==curCat)return false;
      if(!q)return true;
      return (e.title+' '+e.des+' '+e.account+' '+e.cat).toLowerCase().indexOf(q)>=0;
    });
    document.getElementById('resultCount').textContent=list.length?'共 '+list.length+' 条':'';
    const el=document.getElementById('list');
    if(!list.length){el.innerHTML='<p class="meta">无匹配内容</p>';return;}
    const catOrder=CATS.map(function(c){return c.name;});
    const groups=[], seen={};
    catOrder.forEach(function(c){const sub=list.filter(function(e){return e.cat===c;});if(sub.length){groups.push([c,sub]);seen[c]=1;}});
    list.forEach(function(e){if(!seen[e.cat]){groups.push([e.cat,list.filter(function(x){return x.cat===e.cat;})]);seen[e.cat]=1;}});
    const info=function(n){for(let i=0;i<CATS.length;i++)if(CATS[i].name===n)return CATS[i];return null;};
    el.innerHTML=groups.map(function(g){
      const i=info(g[0]);
      const kw=(i&&i.tags&&i.tags.length)?' <span class="kw">· 关键词：'+i.tags.map(esc).join('、')+'</span>':'';
      return '<div class="cat-head">'+esc(g[0])+'（'+g[1].length+'）'+kw+'</div>'+g[1].map(card).join('');
    }).join('');
  }
  function renderChips(){
    const chips=[['全部',DATA.length]].concat(CATS.map(function(c){return [c.name,c.count];}));
    const nav=document.getElementById('catNav');
    nav.innerHTML=chips.map(function(c){return '<span class="chip'+(curCat===c[0]?' on':'')+'" data-cat="'+esc(c[0])+'">'+esc(c[0])+'<span class="n">'+c[1]+'</span></span>';}).join('');
    nav.querySelectorAll('.chip').forEach(function(ch){ch.addEventListener('click',function(){curCat=ch.dataset.cat;renderChips();render();});});
  }
  document.getElementById('q').addEventListener('input',function(ev){curQ=ev.target.value.trim();render();});
  renderChips();render();
})();
</script>"""


def _build_index(accounts: dict, favs: list[dict], outdir: str, wxid: str,
                 cover_map: dict | None = None, snap_map: dict | None = None,
                 rel_media: dict | None = None) -> None:
    cover_map = cover_map or {}
    snap_map = snap_map or {}
    rel_media = rel_media or {}

    # 扁平条目（公众号推送 + 收藏），供搜索/分类
    entries: list[dict] = []
    for name, items in accounts.items():
        for it in items:
            title = it.get("title") or "(无标题)"
            text = " ".join([title, it.get("des") or "", name])
            thumb = it.get("cover") or ""
            if thumb:
                thumb = cover_map.get(thumb, thumb)
            entries.append({
                "kind": "公众号", "account": name, "cat": classify(text),
                "title": title, "url": it.get("url") or "",
                "des": it.get("des") or "", "time": it.get("time") or "",
                "thumb": thumb,
                "snap": snap_map.get(it.get("url"), "") if it.get("url") else "",
            })
    for it in favs:
        title = it.get("title") or it.get("filename") or f'{it.get("type_name")}收藏'
        text = " ".join([it.get("title") or "", it.get("desc") or "",
                         it.get("url") or "", it.get("from") or ""])
        thumb = it.get("thumb") or ""
        if thumb:
            thumb = cover_map.get(thumb, thumb)
        m = rel_media.get(it.get("lid"))
        entries.append({
            "kind": "收藏", "account": it.get("from") or it.get("type_name"),
            "cat": classify(text), "title": title, "url": it.get("url") or "",
            "des": it.get("desc") or "", "time": it.get("time") or "",
            "thumb": thumb,
            "snap": snap_map.get(it.get("url"), "") if it.get("url") else "",
            "cdn_dead": bool(it.get("cdn_dataurl")) and not m,
            "media": m,
        })

    # 分类聚合：计数 + 代表关键词（说明"这类大概是什么内容"）
    cat_count: Counter = Counter(e["cat"] for e in entries)
    cat_hits: dict[str, list] = {cat: [] for cat, _ in CATEGORY_RULES}
    for e in entries:
        if e["cat"] not in cat_hits:
            continue
        t = (e["title"] + " " + e["des"]).lower()
        for cat, kws in CATEGORY_RULES:
            if cat != e["cat"]:
                continue
            for kw in kws:
                if kw in t:
                    cat_hits[cat].append(kw)
            break
    cats: list[dict] = []
    for cat, _ in CATEGORY_RULES:
        if cat not in cat_count:
            continue
        tags = [w for w, _ in Counter(cat_hits[cat]).most_common(5)]
        cats.append({"name": cat, "count": cat_count[cat], "tags": tags})
    if "其他" in cat_count:
        cats.append({"name": "其他", "count": cat_count["其他"], "tags": []})

    # 公众号 / 收藏导航（保留原样，指向子页面）
    acct_li = []
    for name in sorted(accounts, key=lambda n: -len(accounts[n])):
        cnt = len(accounts[name])
        acct_li.append(
            f'<li><a href="公众号/{esc(_safe_name(name))}.html">{esc(name)}</a>'
            f'<span class="cnt">({cnt} 篇)</span></li>'
        )
    acct_html = "".join(acct_li) if acct_li else "<li>（无公众号推送）</li>"

    by_type: dict[int, list] = {}
    for it in favs:
        by_type.setdefault(it["type"], []).append(it)
    fav_li = []
    for t in FAV_ORDER:
        if t not in by_type:
            continue
        fav_li.append(
            f'<li><a href="收藏/{FAV_TYPE[t]}.html">{FAV_TYPE[t]}</a>'
            f'<span class="cnt">({len(by_type[t])} 条)</span></li>'
        )
    for t, lst in by_type.items():
        if t not in FAV_ORDER:
            fav_li.append(
                f'<li><span>{FAV_TYPE.get(t, f"其他({t})")}</span>'
                f'<span class="cnt">({len(lst)} 条)</span></li>'
            )
    fav_html = "".join(fav_li) if fav_li else "<li>（无收藏）</li>"

    items_json = json.dumps(entries, ensure_ascii=False).replace("<", "\\u003c")
    cats_json = json.dumps(cats, ensure_ascii=False).replace("<", "\\u003c")

    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    meta = (f'<p class="meta">账号：{esc(wxid)}　|　生成时间：{esc(now)}　|　'
            f'公众号 {len(accounts)} 个　|　收藏 {len(favs)} 条　|　内容 {len(entries)} 条</p>')
    body = (
        meta
        + '<div class="searchbar"><input id="q" type="search" '
          'placeholder="关键字搜索（标题 / 摘要 / 公众号名 / 分类）" autocomplete="off">'
          '<span class="result-count" id="resultCount"></span></div>'
        + '<div class="catnav" id="catNav"></div>'
        + '<div id="list"></div>'
        + f'<h2>按公众号浏览（{len(accounts)} 个）</h2><ul class="plain">{acct_html}</ul>'
        + f'<h2>按收藏类型浏览（{len(favs)} 条）</h2><ul class="plain">{fav_html}</ul>'
        + '<p class="note">收藏媒体说明：标注「本体：CDN 已失效」的收藏为 2016–2023 '
          '老数据，腾讯 CDN 已清理、本体本地无缓存、不可还原（属数据生命周期限制，'
          '非程序故障）；仍存活的新收藏可正常还原。</p>'
        + _INDEX_JS
    ).replace("__ITEMS_JSON__", items_json).replace("__CATS_JSON__", cats_json)

    with open(os.path.join(outdir, "index.html"), "w", encoding="utf-8") as f:
        f.write(_page("微信公众号 · 收藏夹 归档", body))


# ---- 阶段 B：文章正文快照 ----
def _snapshot_article(url: str) -> str | None:
    """抓取 mp.weixin.qq.com 等文章正文，返回纯文本；失败返回 None。"""
    try:
        import requests
    except ImportError:
        return None
    if not url or not url.startswith(("http://", "https://")):
        return None
    try:
        r = requests.get(url, timeout=15, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/120.0 Safari/537.36"
        })
        r.raise_for_status()
    except Exception:
        return None
    txt = r.text
    # 公众号正文在 <div id="js_content">，其它网页退化为 <body> 去标签
    m = re.search(r'<div id="js_content"[^>]*>(.*?)</div>\s*<script', txt, re.S)
    block = m.group(1) if m else txt
    block = re.sub(r"<script.*?</script>", "", block, flags=re.S | re.I)
    block = re.sub(r"<style.*?</style>", "", block, flags=re.S | re.I)
    block = re.sub(r"<[^>]+>", "\n", block)
    block = _html.unescape(block)
    block = re.sub(r"\n{3,}", "\n\n", block)
    block = re.sub(r"[ \t]+", " ", block)
    block = block.strip()[:20000]
    if not block:
        return None
    # 过滤「已屏蔽 / 被删除 / 验证 / 环境异常」等非正文页，避免误存为正文快照
    _blocked = ("此账号已被屏蔽", "内容无法查看", "环境异常", "此内容因违规",
                "已被发布者删除", "访问过于频繁", "请完成验证", "当前访问人数过多",
                "内容已被删除")
    if any(m in block[:500] for m in _blocked):
        return None
    return block


# ---- main ----
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="导出微信公众号 + 收藏夹为 zip 归档")
    ap.add_argument("--wxid", default="", help="账号目录名（默认自动探测）")
    ap.add_argument("--out-dir", default="", help="输出目录（默认 reports/<wxid>_公众号收藏_<时间戳>）")
    ap.add_argument("--with-snapshot", action="store_true", help="联网抓取文章正文快照")
    ap.add_argument("--download-covers", action="store_true", help="下载公开封面图/缩略图到本地")
    ap.add_argument("--with-media", action="store_true", help="联网从 CDN 还原收藏图片/文件/视频本体")
    args = ap.parse_args(argv)

    base = os.path.dirname(os.path.abspath(__file__))
    decrypted = os.path.join(base, "decrypted")

    wxid = args.wxid or _detect_wxid(decrypted)
    if not wxid:
        print("[错误] 未找到含 favorite.db 的账号目录，请用 --wxid 指定")
        return 1
    account_dir = os.path.join(decrypted, "wechat", wxid)
    fav_db = os.path.join(account_dir, "favorite", "favorite.db")
    contact_db = os.path.join(account_dir, "contact", "contact.db")
    biz_dbs = sorted(glob.glob(os.path.join(account_dir, "message", "biz_message_*.db")))

    if not os.path.exists(fav_db):
        print(f"[错误] 找不到收藏库：{fav_db}")
        return 1

    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    outdir = args.out_dir or os.path.join(base, "reports", f"{wxid}_公众号收藏_{ts}")

    # 1. 解析
    favs = _load_favorites(fav_db)
    accounts = _load_accounts(biz_dbs, contact_db)
    print(f"[1/4] 解析完成：公众号 {len(accounts)} 个 / 收藏 {len(favs)} 条")

    # 2. 可选：先下载封面图 / 快照正文 / 媒体本体（生成 HTML 时引用本地路径）
    os.makedirs(outdir, exist_ok=True)
    cover_map: dict[str, str] = {}
    if args.download_covers:
        cover_map = _download_covers(accounts, favs, outdir)
    snap_map: dict[str, str] = {}
    if args.with_snapshot:
        snap_map = _do_snapshot(accounts, favs, outdir)
    rel_media: dict = {}
    if args.with_media:
        rel_media = _restore_media(favs, outdir)

    # 3. 生成 HTML
    _build_index(accounts, favs, outdir, wxid, cover_map, snap_map, rel_media)
    for name, items in accounts.items():
        _build_account_page(name, items, outdir, cover_map, snap_map)
    by_type: dict[int, list] = {}
    for it in favs:
        by_type.setdefault(it["type"], []).append(it)
    for t in FAV_ORDER:
        if t in by_type:
            _build_fav_page(FAV_TYPE[t], by_type[t], outdir, cover_map, snap_map, rel_media)
    for t, lst in by_type.items():
        if t not in FAV_ORDER:
            _build_fav_page(FAV_TYPE.get(t, f"其他{t}"), lst, outdir, cover_map, snap_map, rel_media)
    print(f"[2/4] HTML 生成完成 → {outdir}")

    # 4. 打包 zip
    zip_path = outdir + ".zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, _, files in os.walk(outdir):
            for fn in files:
                fp = os.path.join(root, fn)
                zf.write(fp, os.path.relpath(fp, outdir))
    n_files = sum(len(f) for _, _, f in os.walk(outdir))
    print(f"[3/4] 打包完成：{zip_path}（{n_files} 个文件）")
    print(f"[4/4] 完成。打开 {os.path.join(outdir, 'index.html')} 查看，或分发 {os.path.basename(zip_path)}")
    return 0


# ---- 阶段 C：收藏媒体本体 CDN 下载 ----
def _restore_media(favs: list[dict], outdir: str) -> dict:
    """尝试从 CDN 下载收藏图片/文件/视频本体，返回 {lid: {path, ext, size}}。"""
    import concurrent.futures
    import sys
    _wechat_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "wechat")
    if _wechat_dir not in sys.path:
        sys.path.insert(0, _wechat_dir)
    import cdn_download as cdn
    media_dir = os.path.join(outdir, "assets", "media")
    os.makedirs(media_dir, exist_ok=True)

    todo = [it for it in favs if it.get("cdn_dataurl") and it.get("cdn_datakey")
            and it["type"] in (2, 4, 8)]  # 图片/视频/文件
    if not todo:
        print("    媒体本体：无 CDN 引用（纯链接/文本收藏）")
        return {}

    def _one(it):
        data = cdn.download_one(it["cdn_dataurl"], it["cdn_datakey"])
        if data is None:
            return it["lid"], None
        ext = cdn._sniff_ext(data)
        fn = f"{it['lid']:03d}.{ext}"
        with open(os.path.join(media_dir, fn), "wb") as f:
            f.write(data)
        return it["lid"], {"path": f"../assets/media/{fn}", "ext": ext, "size": len(data)}

    rel_media: dict = {}
    ok = fail = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        for lid, res in ex.map(_one, todo):
            if res:
                rel_media[lid] = res
                ok += 1
            else:
                fail += 1
    print(f"    媒体本体：还原 {ok} 条 / 失败 {fail} 条（CDN 已失效或需联网）")
    return rel_media


# ---- 阶段 B 实现 ----
def _do_snapshot(accounts: dict, favs: list[dict], outdir: str) -> dict[str, str]:
    import concurrent.futures
    snap_dir = os.path.join(outdir, "assets", "snapshots")
    os.makedirs(snap_dir, exist_ok=True)
    # 只快照公众号文章（收藏链接少，单独处理）
    urls: list[tuple[str, str]] = []
    for name, items in accounts.items():
        for it in items:
            if it["url"]:
                urls.append((name, it["url"]))
    # 收藏里的链接也快照
    for it in favs:
        if it["type"] == 5 and it["url"]:
            urls.append((f"收藏-{it['title'] or it['lid']}", it["url"]))

    total = len(urls)
    results: list[str | None] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
        for i, text in enumerate(ex.map(_snapshot_article, [u for _, u in urls]), 1):
            results.append(text)
            if i % 500 == 0 or i == total:
                print(f"    快照进度：{i}/{total}", flush=True)

    snap_map: dict[str, str] = {}
    done = fail = 0
    for (name, url), text in zip(urls, results):
        if text:
            fn = f"{done:04d}_{_safe_name(name)}.txt"
            with open(os.path.join(snap_dir, fn), "w", encoding="utf-8") as f:
                f.write(f"原标题来源：{url}\n\n{text}")
            snap_map[url] = f"../assets/snapshots/{fn}"
            done += 1
        else:
            fail += 1
    print(f"    快照：成功 {done} 篇 / 失败 {fail} 篇（失败仅保留链接）")
    return snap_map


def _download_covers(accounts: dict, favs: list[dict], outdir: str) -> dict[str, str]:
    """并发下载公开封面图/缩略图到 assets/cover/，返回 {原 URL: 相对路径}（面向子目录页面）。

    只处理 http(s) 公开 URL；收藏图片的 cdn_thumburl（十六进制 CDN 协议）不在此列，
    留待阶段 C（--with-media）处理。"""
    cover_dir = os.path.join(outdir, "assets", "cover")
    os.makedirs(cover_dir, exist_ok=True)
    urls: set[str] = set()
    for _, items in accounts.items():
        for it in items:
            if it["cover"] and it["cover"].startswith(("http://", "https://")):
                urls.add(it["cover"])
    for it in favs:
        if it["thumb"] and it["thumb"].startswith(("http://", "https://")):
            urls.add(it["thumb"])

    import concurrent.futures
    import requests

    HEADERS = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                      "AppleWebKit/537.36 (KHTML, like Gecko) "
                      "Chrome/120.0 Safari/537.36",
        "Referer": "https://mp.weixin.qq.com/",
    }

    def _dl(u: str) -> tuple[str, str] | None:
        real = _html.unescape(u)  # &amp; -> &
        try:
            r = requests.get(real, timeout=12, headers=HEADERS)
            r.raise_for_status()
            if not r.content:
                return None
            ct = r.headers.get("Content-Type", "")
            ext = "jpg"
            if "png" in ct:
                ext = "png"
            elif "webp" in ct:
                ext = "webp"
            elif "gif" in ct:
                ext = "gif"
            fn = hashlib.md5(real.encode()).hexdigest()[:16] + "." + ext
            with open(os.path.join(cover_dir, fn), "wb") as f:
                f.write(r.content)
            return (u, f"../assets/cover/{fn}")
        except Exception:
            return None

    rel: dict[str, str] = {}
    ok = 0
    total = len(urls)
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
        for i, res in enumerate(ex.map(_dl, sorted(urls)), 1):
            if res:
                rel[res[0]] = res[1]
                ok += 1
            if i % 200 == 0 or i == total:
                print(f"    封面图下载进度：{i}/{total}（成功 {ok}）", flush=True)
    print(f"    封面图/缩略图下载：成功 {ok}/{total}")
    return rel


if __name__ == "__main__":
    sys.exit(main())
