#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""导出「朋友圈」为离线可看的 zip 归档。

输入：decrypted/wechat/<wxid>/sns/sns.db 的 SnsTimeLine 表
输出：reports/<wxid>_朋友圈_<时间戳>/ 目录 + 归档.zip

用法：
  python export_moments.py [--wxid WXID] [--out-dir DIR] [--download-media]

说明：
  - 默认导出朋友圈正文 + 点赞 + 评论 + 图片 CDN 直链（联网时显示）。
  - --download-media  联网把朋友圈图片下载到本地 assets/（断网也能看图；失败标「图片已失效」）。
  - 朋友圈图片在 shmmsns.qpic.cn CDN，多为近期数据、通常仍存活；老数据可能失效，
    与收藏夹 CDN 同性质（数据生命周期限制，非程序故障）。

内容解析（SnsTimeLine.content 为明文 XML）：
  - <TimelineObject><contentDesc> 正文 / <createTime> 时间 / <ContentObject><mediaList> 图片 URL
  - <LocalExtraInfo><nickname> 发布者昵称
  - <like_user_list> 点赞（昵称列表）
  - <comment_user_list> 评论（昵称 + 内容）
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
.note{color:var(--muted);font-size:12px;background:#fef9e7;border:1px solid #f0e2b6;
  border-radius:8px;padding:10px 12px;margin:14px 0}
.searchbar{margin:14px 0}
.searchbar input{width:100%;padding:10px 14px;font-size:15px;border:1px solid var(--line);
  border-radius:8px;background:var(--card);color:var(--fg)}
.result-count{color:var(--muted);font-size:13px;margin-left:10px}
.moment{background:var(--card);border:1px solid var(--line);border-left:3px solid var(--accent);
  border-radius:10px;padding:14px 16px;margin-bottom:14px}
.moment .head{display:flex;align-items:center;gap:8px;margin-bottom:6px}
.moment .head .nm{font-weight:600}
.moment .head .tm{color:var(--muted);font-size:12px;margin-left:auto;flex-shrink:0}
.moment .text{white-space:pre-wrap;word-break:break-word;font-size:15px}
.moment .imgs{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0}
.moment .imgs img{width:120px;height:120px;object-fit:cover;border-radius:6px;
  border:1px solid var(--line);background:#eee;cursor:pointer}
.moment .likes{color:var(--muted);font-size:12px;margin-top:6px}
.moment .cmts{margin-top:6px}
.moment .cmt{font-size:13px;padding:3px 0;border-top:1px dashed var(--line);word-break:break-word}
.moment .cmt .cn{font-weight:600;color:var(--accent)}
.dim{color:var(--muted)}
mark{background:#fff3b0;color:inherit;padding:0 1px;border-radius:2px}
"""


def esc(s) -> str:
    return _html.escape("" if s is None else str(s), quote=True)


def _fmt_time(ts) -> str:
    if not ts:
        return ""
    try:
        return datetime.datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")
    except (ValueError, OSError, OverflowError):
        return ""


def _safe_name(name: str) -> str:
    for ch in r'\/:*?"<>|':
        name = name.replace(ch, "_")
    return name.strip() or "未命名"


# ---- XML 解析（SnsTimeLine.content 为明文 UTF-8 XML）----
def _tag(s: str, name: str) -> str:
    if not s:
        return ""
    m = re.search(r"<" + name + r"\b[^>]*>(.*?)</" + name + r">", s, re.S | re.I)
    if not m:
        return ""
    v = re.sub(r"^<!\[CDATA\[|\]\]>$", "", m.group(1).strip())
    return _html.unescape(v).strip()


def _media_images(s: str) -> list[str]:
    """取朋友圈图片 CDN 全尺寸 URL（qpic.cn，跳过视频/缩略图/头像）。"""
    m = re.search(r"<mediaList>(.*?)</mediaList>", s, re.S | re.I)
    if not m:
        return []
    out: list[str] = []
    for u in re.findall(r"<url\b[^>]*>(.*?)</url>", m.group(1), re.S | re.I):
        u = _html.unescape(u.strip())
        if "qpic.cn" in u and u not in out:
            out.append(u)
    return out


def _likes(s: str) -> list[str]:
    m = re.search(r"<like_user_list>(.*?)</like_user_list>", s, re.S | re.I)
    if not m:
        return []
    out: list[str] = []
    for nick in re.findall(r"<nickname>(.*?)</nickname>", m.group(1), re.S):
        nick = _html.unescape(nick.strip())
        if nick and nick not in out:
            out.append(nick)
    return out


def _comments(s: str) -> list[dict]:
    m = re.search(r"<comment_user_list>(.*?)</comment_user_list>", s, re.S | re.I)
    if not m:
        return []
    out: list[dict] = []
    for uc in re.findall(r"<user_comment>(.*?)</user_comment>", m.group(1), re.S | re.I):
        nick = _tag(uc, "nickname")
        content = _tag(uc, "content")
        if nick or content:
            out.append({"nickname": nick, "content": content})
    return out


def _poster_nickname(s: str) -> str:
    m = re.search(r"<LocalExtraInfo>.*?<nickname>(.*?)</nickname>", s, re.S | re.I)
    if not m:
        return ""
    return _html.unescape(m.group(1).strip()).strip()


# ---- 账号探测 ----
def _detect_wxid(decrypted_dir: str) -> str:
    for d in sorted(glob.glob(os.path.join(decrypted_dir, "wechat", "*"))):
        if os.path.isdir(d) and os.path.exists(os.path.join(d, "sns", "sns.db")):
            return os.path.basename(d)
    # 旧单账号布局：decrypted/wechat/sns/sns.db
    if os.path.exists(os.path.join(decrypted_dir, "wechat", "sns", "sns.db")):
        return ""
    return ""


# ---- 朋友圈解析 ----
def _load_moments(sns_db: str) -> list[dict]:
    if not os.path.exists(sns_db):
        return []
    items: list[dict] = []
    c = sqlite3.connect(sns_db)
    try:
        rows = c.execute("SELECT tid, user_name, content FROM SnsTimeLine").fetchall()
    except sqlite3.OperationalError:
        rows = []
    c.close()

    for tid, username, content in rows:
        s = content if isinstance(content, str) else \
            (content.decode("utf-8", "replace") if isinstance(content, (bytes, bytearray)) else "")
        if not s or "<TimelineObject>" not in s:
            continue
        create_time = _tag(s, "createTime")
        ts = int(create_time) if create_time.isdigit() else None
        nickname = _poster_nickname(s)
        items.append({
            "tid": tid,
            "username": username or "",
            "nickname": nickname or username or "",
            "time": ts,
            "time_str": _fmt_time(ts),
            "text": _tag(s, "contentDesc"),
            "images": _media_images(s),
            "likes": _likes(s),
            "comments": _comments(s),
        })
    items.sort(key=lambda x: (x["time"] is None, -(x["time"] or 0)))
    return items


# ---- 图片下载（--download-media）----
def _download_images(items: list[dict], outdir: str) -> dict[str, str]:
    import concurrent.futures
    import requests

    img_dir = os.path.join(outdir, "assets", "moments")
    os.makedirs(img_dir, exist_ok=True)
    urls: set[str] = set()
    for it in items:
        for u in it["images"]:
            urls.add(u)

    HEADERS = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                      "AppleWebKit/537.36 (KHTML, like Gecko) "
                      "Chrome/120.0 Safari/537.36",
    }

    def _dl(u: str):
        real = _html.unescape(u)  # &amp; -> &
        try:
            r = requests.get(real, timeout=12, headers=HEADERS)
            r.raise_for_status()
            if not r.content:
                return None
            ext = "jpg"
            ct = r.headers.get("Content-Type", "")
            if "png" in ct:
                ext = "png"
            elif "webp" in ct:
                ext = "webp"
            elif "gif" in ct:
                ext = "gif"
            fn = hashlib.md5(real.encode()).hexdigest()[:16] + "." + ext
            with open(os.path.join(img_dir, fn), "wb") as f:
                f.write(r.content)
            return (u, f"../assets/moments/{fn}")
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
                print(f"    图片下载进度：{i}/{total}（成功 {ok}）", flush=True)
    print(f"    朋友圈图片下载：成功 {ok}/{total}")
    return rel


# ---- HTML 生成 ----
def _page(title: str, body: str) -> str:
    return (
        "<!DOCTYPE html>\n<html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        f"<title>{esc(title)}</title><style>{BASE_CSS}</style></head><body>"
        f"<div class=\"wrap\"><h1>{esc(title)}</h1>{body}</div></body></html>"
    )


_MOMENTS_JS = r"""<script>
(function(){
  const DATA = __ITEMS_JSON__;
  let curQ = '';
  function esc(s){return String(s==null?'':s).replace(/[&<>"]/g,function(m){return({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'})[m];});}
  function hl(s,q){
    const e=esc(s);
    if(!q)return e;
    const qe=q.replace(/[.*+?^${}()|[\]\\]/g,'\\$&');
    return e.replace(new RegExp(qe,'gi'),function(m){return '<mark>'+m+'</mark>';});
  }
  function img(href, src){
    return href ? '<a href="'+esc(href)+'" target="_blank"><img loading="lazy" src="'+esc(src)+'" alt=""></a>'
                : '<img loading="lazy" src="'+esc(src)+'" alt=""><span class="dim">（图片已失效）</span>';
  }
  function card(e){
    const head='<div class="head"><span class="nm">'+hl(e.nickname,curQ)+'</span>'+
      '<span class="tm">'+esc(e.time_str)+'</span></div>';
    const text=e.text?'<div class="text">'+hl(e.text,curQ)+'</div>':'';
    const imgs=e.images.length?'<div class="imgs">'+e.images.map(function(u){return img(u.local, u.src);}).join('')+'</div>':'';
    const likes=e.likes.length?'<div class="likes">👍 '+e.likes.map(function(n){return hl(n,curQ);}).join('、')+'</div>':'';
    const cmts=e.comments.length?'<div class="cmts">'+e.comments.map(function(c){
      return '<div class="cmt"><span class="cn">'+hl(c.nickname,curQ)+'</span>：'+hl(c.content,curQ)+'</div>';}).join('')+'</div>':'';
    return '<div class="moment">'+head+text+imgs+likes+cmts+'</div>';
  }
  function render(){
    const q=curQ.toLowerCase();
    const list=DATA.filter(function(e){
      if(!q)return true;
      const hay=(e.nickname+' '+e.text+' '+e.comments.map(function(c){return c.nickname+' '+c.content;}).join(' ')).toLowerCase();
      return hay.indexOf(q)>=0;
    });
    document.getElementById('resultCount').textContent=list.length?'共 '+list.length+' 条':'';
    const el=document.getElementById('list');
    el.innerHTML=list.length?list.map(card).join(''):'<p class="meta">无匹配内容</p>';
  }
  document.getElementById('q').addEventListener('input',function(ev){curQ=ev.target.value.trim();render();});
  render();
})();
</script>"""


def _build_index(items: list[dict], outdir: str, wxid: str, rel_img: dict[str, str]) -> None:
    # 图片 URL → {src(相对本地/原链), local(本地是否有)}
    entries: list[dict] = []
    for it in items:
        images = []
        for u in it["images"]:
            if u in rel_img:
                images.append({"src": rel_img[u], "local": rel_img[u]})
            else:
                images.append({"src": u, "local": ""})
        entries.append({
            "nickname": it["nickname"],
            "time_str": it["time_str"],
            "text": it["text"],
            "images": images,
            "likes": it["likes"],
            "comments": it["comments"],
        })

    items_json = json.dumps(entries, ensure_ascii=False).replace("<", "\\u003c")

    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    meta = (f'<p class="meta">账号：{esc(wxid or "（自动探测）")}　|　生成时间：{esc(now)}　|　'
            f'朋友圈 {len(items)} 条</p>')
    body = (
        meta
        + '<div class="searchbar"><input id="q" type="search" '
          'placeholder="关键字搜索（正文 / 昵称 / 评论）" autocomplete="off">'
          '<span class="result-count" id="resultCount"></span></div>'
        + '<div id="list"></div>'
        + '<p class="note">说明：图片为微信朋友圈 CDN（qpic.cn）直链；标注「图片已失效」的为 '
          '老数据、CDN 已清理、本地无缓存（数据生命周期限制，非程序故障）。'
          '用 <code>--download-media</code> 可把仍存活的图片下载到本地离线查看。</p>'
        + _MOMENTS_JS
    ).replace("__ITEMS_JSON__", items_json)

    with open(os.path.join(outdir, "index.html"), "w", encoding="utf-8") as f:
        f.write(_page("朋友圈 归档", body))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="导出朋友圈为 zip 归档")
    ap.add_argument("--wxid", default="", help="账号目录名（默认自动探测）")
    ap.add_argument("--out-dir", default="", help="输出目录（默认 reports/<wxid>_朋友圈_<时间戳>）")
    ap.add_argument("--download-media", action="store_true", help="联网下载朋友圈图片到本地")
    args = ap.parse_args(argv)

    base = os.path.dirname(os.path.abspath(__file__))
    decrypted = os.path.join(base, "decrypted")

    wxid = args.wxid or _detect_wxid(decrypted)
    if wxid:
        sns_db = os.path.join(decrypted, "wechat", wxid, "sns", "sns.db")
    else:
        # 旧单账号布局（decrypted/wechat/sns/sns.db 且无账号子目录时）
        sns_db = os.path.join(decrypted, "wechat", "sns", "sns.db")
    if not os.path.exists(sns_db):
        print("[错误] 未找到 sns.db，请用 --wxid 指定账号目录")
        return 1

    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    label = wxid or "账号"
    outdir = args.out_dir or os.path.join(base, "reports", f"{label}_朋友圈_{ts}")

    items = _load_moments(sns_db)
    print(f"[1/3] 解析完成：朋友圈 {len(items)} 条")

    os.makedirs(outdir, exist_ok=True)
    rel_img: dict[str, str] = {}
    if args.download_media:
        rel_img = _download_images(items, outdir)

    _build_index(items, outdir, wxid, rel_img)
    print(f"[2/3] HTML 生成完成 → {outdir}")

    zip_path = outdir + ".zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, _, files in os.walk(outdir):
            for fn in files:
                fp = os.path.join(root, fn)
                zf.write(fp, os.path.relpath(fp, outdir))
    n_files = sum(len(f) for _, _, f in os.walk(outdir))
    print(f"[3/3] 打包完成：{zip_path}（{n_files} 个文件）")
    print(f"完成。打开 {os.path.join(outdir, 'index.html')} 查看，或分发 {os.path.basename(zip_path)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
