# -*- coding: utf-8 -*-
"""微信 4.x 聊天多媒体全量导出：语音 / 视频 / 文件 / 图片本体 + 会话挂接 + HTML 画廊。

输入：
  - 解密库 decrypted/wechat/<wxid>/message/：media_0.db（语音本体）+ message_*.db（挂接）
  - 源媒体 Documents/xwechat_files/<wxid>/msg/：attach（图片 .dat）/ video（.mp4）/ file（原文件）
输出：reports/<wxid>_多媒体_<时间戳>/ 目录 + 同名 .zip
  media/voice/   .silk / .amr（原始语音，SILK V3 / AMR）
  media/images/  image_decrypt 解密出的 jpg/png/gif/webp/bmp/wxgf
  media/videos/  .mp4 + 海报 .jpg
  media/files/   原扩展名文件（docx/pdf/zip/...）
  media_index.json  消息↔媒体挂接清单
  index.html    画廊（分类型 + 分会话，含下载/预览链接）

用法：
  python media_export.py [--wxid WXID] [--msg-dir DIR] [--db-dir DIR] [--out-dir DIR] [--with-wav]

说明：
  - 语音只覆盖已缓存（被播放/下载过）的；未播放语音仅存 CDN、本地无本体，离线不可还原。
    （已核查：未播放语音本地仅存 server_id + 时长，正文 XML/ packed_info_data 均无 CDN 引用。）
  - 视频 / 文件本体是明文，直接复制；图片走 image_decrypt 离线解密。
  - --with-wav 尝试把 .silk 转成 .wav 便于浏览器直接播放（需 pip install pilk，未装则跳过）。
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

MASK32 = 0xFFFFFFFF

# 消息类型（低 32 位）
TYPE_IMAGE = 3
TYPE_VOICE = 34
TYPE_VIDEO = 43
TYPE_APPMSG = 49
SUBTYPE_FILE = 6

IMG_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".wxgf"}
MEDIA_TYPE_ORDER = ["voice", "video", "image", "file"]
MEDIA_TYPE_NAME = {"voice": "语音", "video": "视频", "image": "图片", "file": "文件"}


# ---------- 基础工具 ----------
def _zstd_decompress(data) -> bytes | None:
    """微信 4.x 把消息正文用 zstd 压缩（magic 28 B5 2F FD）；失败返回 None。"""
    if not isinstance(data, (bytes, bytearray)) or len(data) < 8:
        return None
    if bytes(data[:4]) != b"\x28\xb5\x2f\xfd":
        return None
    try:
        import zstandard as zstd
        return zstd.ZstdDecompressor().decompress(data, max_output_size=300_000)
    except Exception:
        return None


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


def esc(s) -> str:
    return _html.escape("" if s is None else str(s), quote=True)


def _rel(src: str, base: str) -> str:
    """绝对路径 → 相对 base 的前向斜杠路径（HTML 必须用 /，不能用 os.path.join）。"""
    try:
        r = os.path.relpath(src, base)
    except ValueError:
        r = os.path.basename(src)
    return r.replace("\\", "/")


# ---------- 探测 ----------
def _detect_wxid(decrypted_dir: str) -> str:
    """在 decrypted/wechat/ 下找第一个含 message/media_0.db 的账号目录。"""
    for d in sorted(glob.glob(os.path.join(decrypted_dir, "wechat", "*"))):
        if os.path.isdir(d) and os.path.exists(os.path.join(d, "message", "media_0.db")):
            return os.path.basename(d)
    return ""


def _detect_msg_dir(wxid: str) -> str:
    """定位源账号 msg 目录（含 attach/video/file 子目录）。"""
    try:
        from path_finder import find_account_dir
        acc_dir = find_account_dir(wxid, need="msg")
        if acc_dir:
            msg = os.path.join(acc_dir, "msg")
            if os.path.isdir(msg):
                return msg
    except Exception:  # noqa: BLE001
        pass
    # 兼容兜底：未启用 path_finder 时的 Documents 默认位置
    home = os.path.expanduser("~")
    roots = [os.path.join(home, "Documents", "xwechat_files"),
             os.path.join(home, "Documents", "WeChat Files")]
    cands = []
    for root in roots:
        if not os.path.isdir(root):
            continue
        for acc in sorted(os.listdir(root)):
            msg = os.path.join(root, acc, "msg")
            if not os.path.isdir(msg):
                continue
            # 至少存在 attach/video/file 之一才算（放宽 image_decrypt 的 .dat 限制）
            if any(os.path.isdir(os.path.join(msg, s)) for s in ("attach", "video", "file")):
                cands.append((msg, acc))
    if wxid:
        for msg, acc in cands:
            if acc == wxid:
                return msg
        for msg, acc in cands:
            if acc.startswith(wxid) or wxid.startswith(acc):
                return msg
    if cands:
        cands.sort(key=lambda c: os.path.getmtime(c[0]), reverse=True)
        return cands[0][0]
    return ""


# ---------- 语音抽取（media_0.db）----------
def _voice_ext(voice_data: bytes) -> str:
    """按魔数判断语音格式：返回 'silk' / 'amr' / 'bin'。"""
    if b"#!SILK_V3" in voice_data[:16]:
        return "silk"
    if b"#!AMR\n" in voice_data[:16] or voice_data[:6] == b"#!AMR\n":
        return "amr"
    return "bin"


def _strip_voice_prefix(voice_data: bytes) -> bytes:
    """剥离 WeChat 在 SILK 魔数前的 1 字节前缀（02），返回从魔数开始的原始音频。"""
    if b"#!SILK_V3" in voice_data[:16]:
        return voice_data[voice_data.index(b"#!SILK_V3"):]
    if b"#!AMR\n" in voice_data[:16]:
        return voice_data[voice_data.index(b"#!AMR\n"):]
    return voice_data


def _extract_voice(db_dir: str, media_dir: str) -> list[dict]:
    """读 media_0.db 的 VoiceInfo，抽 voice_data 写 .silk/.amr，返回语音条目列表。"""
    media_db = os.path.join(db_dir, "media_0.db")
    if not os.path.exists(media_db):
        print("[语音] 未找到 media_0.db（该账号可能没有缓存语音）")
        return []
    c = sqlite3.connect(media_db)
    name2id = {}
    try:
        name2id = {rid: u for rid, u in c.execute("SELECT rowid, user_name FROM Name2Id")}
    except sqlite3.OperationalError:
        pass
    rows = []
    try:
        rows = list(c.execute(
            "SELECT chat_name_id, create_time, local_id, svr_id, voice_data "
            "FROM VoiceInfo ORDER BY create_time"))
    except sqlite3.OperationalError:
        pass
    c.close()

    out = os.path.join(media_dir, "voice")
    os.makedirs(out, exist_ok=True)
    items = []
    for chat_id, ct, local_id, svr_id, vd in rows:
        if not isinstance(vd, (bytes, bytearray)) or not vd:
            continue
        session = name2id.get(chat_id) or f"chat_{chat_id}"
        ext = _voice_ext(vd)
        data = _strip_voice_prefix(vd)
        fn = f"{ct}_{local_id}.{ext}"
        sub = os.path.join(out, _safe_name(session))
        os.makedirs(sub, exist_ok=True)
        src = os.path.join(sub, fn)
        with open(src, "wb") as f:
            f.write(data)
        items.append({
            "type": "voice", "session": session, "time": ct,
            "local_id": local_id, "svr_id": svr_id,
            "src": src, "ext": ext, "size": len(data),
        })
    print(f"[语音] 抽取 {len(items)} 条（media_0.db → media/voice/）")
    return items


# ---------- 图片（复用 image_decrypt）----------
def _extract_images(msg_dir: str, media_dir: str, wxid: str) -> list[dict]:
    import image_decrypt
    out = os.path.join(media_dir, "images")
    stats = image_decrypt.batch_decrypt(msg_dir, out, account_dir_name=wxid)
    print(f"[图片] 解密 {stats.get('ok', 0)}/{stats.get('total', 0)} 张（media/images/）")
    items = []
    for root, _dirs, files in os.walk(out):
        for f in files:
            ext = os.path.splitext(f)[1].lower()
            if ext not in IMG_EXT:
                continue
            stem = os.path.splitext(f)[0]
            md5 = stem[:-2] if stem.endswith("_t") else stem
            src = os.path.join(root, f)
            items.append({
                "type": "image", "md5": md5, "src": src,
                "ext": ext[1:], "size": os.path.getsize(src),
            })
    return items


# ---------- 视频 / 文件（明文复制）----------
def _extract_videos(msg_dir: str, media_dir: str) -> list[dict]:
    out = os.path.join(media_dir, "videos")
    os.makedirs(out, exist_ok=True)
    items = []
    src_root = os.path.join(msg_dir, "video")
    if os.path.isdir(src_root):
        for root, _dirs, files in os.walk(src_root):
            for f in files:
                src = os.path.join(root, f)
                dst = os.path.join(out, os.path.relpath(src, src_root))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                _copyfile(src, dst)
                if f.lower().endswith(".mp4"):
                    items.append({
                        "type": "video", "md5": os.path.splitext(f)[0],
                        "src": dst, "ext": "mp4", "size": os.path.getsize(dst),
                    })
    print(f"[视频] 复制 {len(items)} 个 .mp4（media/videos/）")
    return items


def _extract_files(msg_dir: str, media_dir: str) -> list[dict]:
    out = os.path.join(media_dir, "files")
    os.makedirs(out, exist_ok=True)
    items = []
    src_root = os.path.join(msg_dir, "file")
    if os.path.isdir(src_root):
        for root, _dirs, files in os.walk(src_root):
            for f in files:
                src = os.path.join(root, f)
                dst = os.path.join(out, os.path.relpath(src, src_root))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                _copyfile(src, dst)
                items.append({
                    "type": "file", "filename": f, "src": dst,
                    "ext": (os.path.splitext(f)[1] or ".bin")[1:].lower(),
                    "size": os.path.getsize(dst),
                })
    print(f"[文件] 复制 {len(items)} 个（media/files/）")
    return items


def _copyfile(src: str, dst: str) -> None:
    import shutil
    shutil.copy2(src, dst)


# ---------- 联系人显示名 ----------
def _load_contact(account_dir: str) -> dict[str, dict]:
    info: dict[str, dict] = {}
    contact_db = os.path.join(account_dir, "contact", "contact.db")
    if not os.path.exists(contact_db):
        return info
    c = sqlite3.connect(contact_db)
    for table in ("contact", "stranger"):
        try:
            for u, remark, nick in c.execute(
                    f"SELECT username, remark, nick_name FROM {table}"):
                if u:
                    info.setdefault(u, {"nickname": nick, "remark": remark})
        except sqlite3.OperationalError:
            continue
    c.close()
    return info


def _display(u: str, contact: dict[str, dict]) -> str:
    if not u:
        return "（系统）"
    c = contact.get(u, {})
    label = (c.get("remark") or c.get("nickname") or "").strip()
    if label and label != u:
        return f"{label}（{u}）"
    return u


# ---------- 挂接：消息 → 媒体本体 ----------
def _md5s_from_pid(pid) -> set[str]:
    if not isinstance(pid, (bytes, bytearray)):
        return set()
    return set(m.decode("ascii") for m in re.findall(rb"[0-9a-f]{32}", pid))


def _pb_varint(data, pos):
    result = 0
    shift = 0
    while pos < len(data):
        b = data[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7
    return None, pos


def _pb_fields(data):
    """遍历 protobuf 顶层字段，yield (field_no, wire_type, payload)。"""
    pos = 0
    while pos < len(data):
        key, pos = _pb_varint(data, pos)
        if key is None:
            return
        field, wt = key >> 3, key & 7
        if wt == 0:
            _, pos = _pb_varint(data, pos)
        elif wt == 2:
            ln, pos = _pb_varint(data, pos)
            if ln is None or pos + ln > len(data):
                return
            yield field, wt, data[pos:pos + ln]
            pos += ln
        elif wt == 5:
            pos += 4
        elif wt == 1:
            pos += 8
        else:
            return


def _clean_filename(s: str) -> str:
    """去 WeChat 内部文件名前缀（md5_seq_m_）与扩展名前去重尾巴（(n)/^(n)/^/空格链）及尾控制字符。"""
    s = re.sub(r"[\x00-\x1f]+$", "", s).strip()
    s = re.sub(r"^[0-9a-f]{8,}_\d+_m_\d+", "", s)
    # 扩展名前的去重尾巴：由 (数字)、^、空格组成的连续串（"xxx(2) ^(1).pdf" → "xxx.pdf"）
    s = re.sub(r"(?:[\s\^]|\(\d+\))+(?=\.[A-Za-z0-9]{1,6}$)", "", s)
    return s.strip()


def _filename_from_pid(pid) -> str | None:
    """从 packed_info_data（protobuf）取文件存储名：字段 7 → 1 → 2 的 UTF-8 串。"""
    if not isinstance(pid, (bytes, bytearray)):
        return None
    for f, wt, payload in _pb_fields(pid):
        if f == 7 and wt == 2:
            for f2, wt2, p2 in _pb_fields(payload):
                if f2 == 1 and wt2 == 2:
                    for f3, wt3, p3 in _pb_fields(p2):
                        if f3 == 2 and wt3 == 2:
                            try:
                                s = p3.decode("utf-8", "replace").strip("\x00 \t")
                            except Exception:
                                s = None
                            if s and "." in s and len(s) <= 200:
                                return s
    return None


def _voicelength_ms(message_content) -> int | None:
    raw = message_content
    if isinstance(raw, (bytes, bytearray)):
        raw = _zstd_decompress(raw) or raw
        try:
            raw = raw.decode("utf-8", "replace")
        except Exception:
            return None
    if not isinstance(raw, str):
        return None
    m = re.search(r'voicelength="(\d+)"', raw)
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            return None
    m = re.search(r"<voicemsg[^>]*length=\"(\d+)\"", raw)
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            return None
    return None


def _link_messages(account_dir: str, db_dir: str, items: dict[str, list[dict]]) -> None:
    """读 message_*.db，把图片/视频/文件/语音挂到会话+发送者+时间。

    图片/视频按 packed_info_data 里的 MD5 匹配；文件按文件名匹配；
    语音按 (session, local_id) 匹配，并从消息 XML 取时长、real_sender_id 取发送者。
    """
    dbs = sorted(
        f for f in glob.glob(os.path.join(db_dir, "message_*.db"))
        if not os.path.basename(f).startswith(("message_fts", "message_resource"))
    )

    # 先收集全体 username（用于 md5(username) → username 反查 + 全库 Name2Id）
    all_usernames: set[str] = set()
    for db in dbs:
        c = sqlite3.connect(db)
        try:
            for (u,) in c.execute("SELECT user_name FROM Name2Id"):
                if u:
                    all_usernames.add(u)
        except sqlite3.OperationalError:
            pass
        c.close()
    # media_0.db 的 Name2Id 也可能有 message_*.db 里没有的 username（语音会话）
    media_db = os.path.join(db_dir, "media_0.db")
    if os.path.exists(media_db):
        c = sqlite3.connect(media_db)
        try:
            for (u,) in c.execute("SELECT user_name FROM Name2Id"):
                if u:
                    all_usernames.add(u)
        except sqlite3.OperationalError:
            pass
        c.close()
    hash_to_username = {hashlib.md5(u.encode("utf-8")).hexdigest(): u
                        for u in all_usernames}

    image_by_md5: dict[str, dict] = {}
    for it in items["image"]:
        image_by_md5.setdefault(it["md5"], it)
        image_by_md5.setdefault(it["md5"] + "_t", it)
    video_by_md5 = {it["md5"]: it for it in items["video"] if it.get("md5")}
    file_by_name = {it["filename"]: it for it in items["file"]}

    voice_by_key: dict[tuple[str, int], dict] = {}
    for it in items["voice"]:
        voice_by_key[(it["session"], it["local_id"])] = it

    linked_voice = linked_img = linked_video = linked_file = 0
    for db in dbs:
        c = sqlite3.connect(db)
        id_map = {}
        try:
            id_map = {rid: u for rid, u in c.execute("SELECT rowid, user_name FROM Name2Id")}
        except sqlite3.OperationalError:
            pass
        tables = [t[0] for t in c.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%'")]
        for t in tables:
            session_u = hash_to_username.get(t[4:], t[4:])
            try:
                rows = c.execute(
                    f'SELECT local_id, real_sender_id, local_type, create_time, '
                    f'message_content, packed_info_data FROM "{t}" '
                    f'WHERE (local_type & {MASK32}) IN (3,34,43,49)'
                ).fetchall()
            except sqlite3.OperationalError:
                continue
            for local_id, sender_id, lt, ct, mc, pid in rows:
                typ = lt & MASK32
                sub = lt >> 32
                sender = id_map.get(sender_id)
                if typ == TYPE_VOICE:
                    v = voice_by_key.get((session_u, local_id))
                    if v and sender is not None:
                        v["sender"] = sender
                        v["duration_ms"] = _voicelength_ms(mc)
                        linked_voice += 1
                elif typ == TYPE_IMAGE:
                    for md5 in _md5s_from_pid(pid):
                        it = image_by_md5.get(md5)
                        if it and "session" not in it:
                            it["session"] = session_u
                            it["sender"] = sender
                            it["time"] = ct
                            linked_img += 1
                            break
                elif typ == TYPE_VIDEO:
                    for md5 in _md5s_from_pid(pid):
                        it = video_by_md5.get(md5)
                        if it and "session" not in it:
                            it["session"] = session_u
                            it["sender"] = sender
                            it["time"] = ct
                            linked_video += 1
                            break
                elif typ == TYPE_APPMSG and sub == SUBTYPE_FILE:
                    fn = _filename_from_pid(pid)
                    if fn:
                        it = (file_by_name.get(fn)
                              or file_by_name.get(_clean_filename(fn)))
                        if it and "session" not in it:
                            it["session"] = session_u
                            it["sender"] = sender
                            it["time"] = ct
                            it["label"] = _clean_filename(fn)
                            linked_file += 1
        c.close()
    print(f"[挂接] 语音 {linked_voice} / 图片 {linked_img} / 视频 {linked_video} / 文件 {linked_file}")


# ---------- 画廊 ----------
BASE_CSS = """
:root{--bg:#f6f7f9;--card:#fff;--fg:#1f2328;--muted:#6b7280;--accent:#2563eb;--line:#e5e7eb}
*{box-sizing:border-box}
body{font-family:"Segoe UI","Microsoft YaHei",sans-serif;background:var(--bg);color:var(--fg);
     margin:0;padding:20px;line-height:1.6}
.wrap{max-width:1080px;margin:0 auto}
h1{font-size:21px;margin:0 0 4px}
h2{font-size:17px;margin:26px 0 10px;padding-bottom:6px;border-bottom:2px solid var(--line)}
.meta{color:var(--muted);font-size:13px;margin-bottom:8px}
.note{color:var(--muted);font-size:12px;background:#fef9e7;border:1px solid #f0e2b6;
  border-radius:8px;padding:10px 12px;margin:14px 0}
.stats{display:flex;flex-wrap:wrap;gap:10px;margin:12px 0}
.stat{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:8px 14px}
.stat b{font-size:18px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px}
.card img{width:100%;height:140px;object-fit:cover;border-radius:6px;background:#eee;display:block}
.card video{width:100%;height:140px;background:#000;border-radius:6px}
.card audio{width:100%}
.card .t{font-size:13px;font-weight:600;margin:6px 0 2px;word-break:break-all}
.card .d{color:var(--muted);font-size:11px;word-break:break-all}
.card a{color:var(--accent);text-decoration:none;font-size:12px}
.card a:hover{text-decoration:underline}
.dim{color:var(--muted)}
a.back{display:inline-block;margin-bottom:12px;font-size:13px;color:var(--accent)}
.badge{display:inline-block;background:#eef2ff;color:var(--accent);border-radius:4px;
  padding:0 6px;font-size:11px;margin-right:4px}
"""


def _item_html(it: dict, outdir: str, contact: dict) -> str:
    rel = _rel(it["src"], outdir)
    typ = it["type"]
    meta = []
    if it.get("session"):
        meta.append(f'<span class="badge">{esc(_display(it["session"], contact))}</span>')
    if it.get("sender"):
        meta.append(f'<span class="badge">发：{esc(_display(it["sender"], contact))}</span>')
    if it.get("time"):
        meta.append(f'<span class="dim">{esc(_fmt_time(it["time"]))}</span>')
    meta_html = f'<div class="d">{"".join(meta)}</div>' if meta else ""

    if typ == "voice":
        dur = it.get("duration_ms")
        dur_txt = f" · {dur/1000:.1f}s" if dur else ""
        ext_txt = f"（{it['ext']}）" if it["ext"] != "bin" else ""
        head = (f'<div class="t">🔊 语音{ext_txt}{esc(dur_txt)}</div>'
                f'<div class="d">{"".join(meta)}</div>'
                f'<a href="{esc(rel)}" target="_blank">📥 下载原始 .{esc(it["ext"])}</a>')
    elif typ == "image":
        head = (f'<img loading="lazy" src="{esc(rel)}" alt="">'
                f'<div class="d">{"".join(meta)}</div>'
                f'<a href="{esc(rel)}" target="_blank">查看原图</a>')
    elif typ == "video":
        head = (f'<video controls preload="none" src="{esc(rel)}"></video>'
                f'<div class="d">{"".join(meta)}</div>'
                f'<a href="{esc(rel)}" target="_blank">下载视频</a>')
    else:  # file
        label = it.get("label") or it.get("filename") or "文件"
        head = (f'<div class="t">📄 {esc(label)}</div>'
                f'<div class="d">{"".join(meta)} · {esc(fmt_size(it.get("size")))}</div>'
                f'<a href="{esc(rel)}" target="_blank">下载文件</a>')
    return f'<div class="card">{head}</div>'


def fmt_size(n) -> str:
    if not n:
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return ""


def _build_index(outdir: str, wxid: str, items: dict[str, list[dict]],
                 contact: dict) -> None:
    counts = {k: len(items[k]) for k in MEDIA_TYPE_ORDER}
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    meta = (f'<p class="meta">账号：{esc(wxid)}　|　生成时间：{esc(now)}</p>'
            f'<div class="stats">'
            + "".join(f'<div class="stat"><b>{counts[k]}</b> {MEDIA_TYPE_NAME[k]}</div>'
                      for k in MEDIA_TYPE_ORDER)
            + '</div>')

    note = ('<p class="note">说明：① 语音只覆盖<b>已缓存（被播放/下载过）</b>的；'
            '未播放语音本地仅存 <b>server_id（服务端消息 ID）</b> 与时长字段，'
            '无 CDN URL/fileid/密钥（已核查：message_resource.db 不含语音记录、packed_info_data 仅 6 字节标志位、正文 XML 无 CDN 引用），'
            '故离线不可还原（属数据生命周期限制，非程序故障）；'
            '② 图片/视频/文件均为本体明文，图片已离线解密；'
            '③ 会话/发送者/时间为尽力挂接，未匹配到的媒体仍已全量导出。</p>')

    sections = []
    empty = '<p class="meta">（无）</p>'
    for k in MEDIA_TYPE_ORDER:
        lst = sorted(items[k], key=lambda x: x.get("time") or 0, reverse=True)
        cards = "".join(_item_html(it, outdir, contact) for it in lst)
        sections.append(f'<h2>{MEDIA_TYPE_NAME[k]}（{len(lst)}）</h2>'
                        f'<div class="grid">{cards if cards else empty}</div>')

    html = (
        "<!DOCTYPE html>\n<html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        f"<title>多媒体归档 · {esc(wxid)}</title><style>{BASE_CSS}</style></head><body>"
        f'<div class="wrap"><h1>聊天多媒体归档</h1>{meta}{note}{"".join(sections)}</div>'
        "</body></html>"
    )
    with open(os.path.join(outdir, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)

    # media_index.json：扁平清单（含挂接信息）
    flat = []
    for k in MEDIA_TYPE_ORDER:
        for it in items[k]:
            flat.append({
                "type": k,
                "path": _rel(it["src"], outdir),
                "ext": it.get("ext"),
                "size": it.get("size"),
                "session": it.get("session"),
                "sender": it.get("sender"),
                "time": it.get("time"),
                "duration_ms": it.get("duration_ms"),
                "md5": it.get("md5"),
                "filename": it.get("filename") or it.get("label"),
            })
    summary = {"wxid": wxid, "generated": now, "counts": counts, "total": len(flat)}
    with open(os.path.join(outdir, "media_index.json"), "w", encoding="utf-8") as f:
        json.dump({"summary": summary, "items": flat}, f, ensure_ascii=False, indent=2)
    print(f"[索引] index.html + media_index.json（共 {len(flat)} 项）")


# ---------- 可选：SILK → WAV ----------
def _silk_to_wav(silk: bytes) -> bytes | None:
    """尽力把 SILK 转 PCM→WAV；pilk 未装或 API 不符则返回 None。"""
    try:
        import pilk
    except ImportError:
        return None
    try:
        pcm = pilk.decode(silk, 24000)
        if isinstance(pcm, tuple):
            pcm = pcm[1] if len(pcm) > 1 else pcm[0]
        if not isinstance(pcm, (bytes, bytearray)):
            return None
        import io
        import struct
        import wave
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(pcm)
        return buf.getvalue()
    except Exception:
        return None


def _make_wavs(items: list[dict]) -> int:
    n = 0
    for it in items:
        if it["ext"] != "silk" or "wav" in it:
            continue
        try:
            with open(it["src"], "rb") as f:
                wav = _silk_to_wav(f.read())
        except OSError:
            wav = None
        if wav:
            wav_path = os.path.splitext(it["src"])[0] + ".wav"
            with open(wav_path, "wb") as f:
                f.write(wav)
            it["wav"] = wav_path
            n += 1
    return n


# ---------- main ----------
def main(argv=None) -> int:
    if hasattr(sys.stdout, "buffer"):
        import io
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8",
                                      errors="replace")
    ap = argparse.ArgumentParser(description="微信 4.x 聊天多媒体全量导出（语音/视频/文件/图片）")
    ap.add_argument("--wxid", default="", help="账号目录名（默认自动探测）")
    ap.add_argument("--msg-dir", default="", help="源账号 msg 目录（默认自动探测）")
    ap.add_argument("--db-dir", default="", help="解密后 message 目录（默认自动探测）")
    ap.add_argument("--out-dir", default="", help="输出目录（默认 reports/<wxid>_多媒体_<时间戳>）")
    ap.add_argument("--with-wav", action="store_true", help="语音 .silk 转 .wav（需 pip install pilk）")
    args = ap.parse_args(argv)

    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    decrypted = os.path.join(base, "decrypted")

    wxid = args.wxid or _detect_wxid(decrypted)
    if not wxid:
        print("[错误] 未找到含 message/media_0.db 的账号目录，请用 --wxid 指定")
        return 1
    account_dir = os.path.join(decrypted, "wechat", wxid)
    db_dir = args.db_dir or os.path.join(account_dir, "message")
    msg_dir = args.msg_dir or _detect_msg_dir(wxid)

    if not os.path.isdir(db_dir):
        print(f"[错误] 解密库目录不存在：{db_dir}")
        return 1
    if not msg_dir or not os.path.isdir(msg_dir):
        print(f"[警告] 未定位源 msg 目录（{msg_dir or '无'}），将跳过图片/视频/文件，仅导出语音")

    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    outdir = args.out_dir or os.path.join(base, "reports", f"{wxid}_多媒体_{ts}")
    media_dir = os.path.join(outdir, "media")
    os.makedirs(media_dir, exist_ok=True)

    # 1. 语音
    items: dict[str, list[dict]] = {"voice": [], "image": [], "video": [], "file": []}
    items["voice"] = _extract_voice(db_dir, media_dir)

    # 2-4. 图片/视频/文件（需源 msg 目录）
    if msg_dir and os.path.isdir(msg_dir):
        items["image"] = _extract_images(msg_dir, media_dir, wxid)
        items["video"] = _extract_videos(msg_dir, media_dir)
        items["file"] = _extract_files(msg_dir, media_dir)

    # 可选：语音转 wav
    if args.with_wav:
        n = _make_wavs(items["voice"])
        print(f"[WAV] 语音转 wav {n} 条" + ("" if n else "（pilk 未装或转码失败，仍保留原始 .silk）"))

    # 5. 挂接
    contact = _load_contact(account_dir)
    _link_messages(account_dir, db_dir, items)

    # 6. 索引 + 画廊
    _build_index(outdir, wxid, items, contact)

    # 7. 打包 zip
    zip_path = outdir + ".zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, _dirs, files in os.walk(outdir):
            for fn in files:
                fp = os.path.join(root, fn)
                zf.write(fp, os.path.relpath(fp, outdir))
    n_files = sum(len(f) for _, _, f in os.walk(outdir))
    print(f"\n[完成] 语音 {len(items['voice'])} / 图片 {len(items['image'])} / "
          f"视频 {len(items['video'])} / 文件 {len(items['file'])}")
    print(f"  目录：{outdir}（{n_files} 个文件）")
    print(f"  zip：{zip_path}")
    print(f"  打开 {os.path.join(outdir, 'index.html')} 查看画廊")
    return 0


if __name__ == "__main__":
    sys.exit(main())
