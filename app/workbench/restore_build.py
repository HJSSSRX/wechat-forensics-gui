# -*- coding: utf-8 -*-
"""Build a self-contained 微信还原 site (and ZIP) from one 微信数据包."""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path

from . import paths
from .restore_data import build_snapshot as build_analysis_snapshot
from .restore_data import snapshot_to_js, write_snapshot

TEMPLATE_DIR = Path(__file__).resolve().parent / "restore_template"
TEMPLATE_FILES = ("index.html", "style.css", "app.js")
MEDIA_SNAPSHOT_DIRNAME = "media"
MEDIA_INDEX_REL = "media/index.json"
STORE_EXTS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".heic", ".hevc",
    ".mp4", ".mov", ".m4v", ".wav", ".mp3", ".ogg", ".opus", ".aac",
    ".zip", ".rar", ".7z", ".docx", ".xlsx", ".pptx", ".pdf",
}


def _image_ext(data: bytes) -> str:
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"\x89PNG"):
        return "png"
    if data.startswith(b"GIF8"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data.startswith(b"BM"):
        return "bmp"
    return "bin"


def extract_avatars(decrypted_dir: Path | str | None, snapshot: dict,
                    site_dir: Path | str) -> None:
    """Extract real head images from head_image.db into site/assets/avatars."""
    if not decrypted_dir:
        return
    db = Path(decrypted_dir) / "head_image" / "head_image.db"
    if not db.is_file():
        return
    out = Path(site_dir) / "assets" / "avatars"
    out.mkdir(parents=True, exist_ok=True)
    wanted = set(snapshot.get("contacts", {})) | {snapshot.get("owner", "")}
    for s in snapshot.get("sessions", []):
        wanted.add(s.get("username", ""))
    for ms in snapshot.get("messages", {}).values():
        for m in ms:
            if m.get("sender"):
                wanted.add(m["sender"])
    written: dict[str, str] = {}
    try:
        c = sqlite3.connect(f"file:{db.as_posix()}?immutable=1", uri=True)
        try:
            rows = c.execute("SELECT username, image_buffer FROM head_image").fetchall()
        finally:
            c.close()
    except sqlite3.Error:
        return
    for username, buf in rows:
        if not username or not buf or username not in wanted:
            continue
        raw = bytes(buf)
        ext = _image_ext(raw)
        digest = hashlib.sha1(raw).hexdigest()[:20]
        rel = f"assets/avatars/{digest}.{ext}"
        p = out / f"{digest}.{ext}"
        if not p.exists():
            p.write_bytes(raw)
        written.setdefault(username, rel)
    for username, rel in written.items():
        if username in snapshot.get("contacts", {}):
            snapshot["contacts"][username]["avatar"] = rel
        if username == snapshot.get("owner"):
            snapshot.setdefault("meta", {})["owner_avatar"] = rel


def _find_media_snapshot(store, package: dict) -> Path | None:
    """Locate a prepared media snapshot (contains media/index.json)."""
    ref = str(package.get("media_snapshot") or "").strip()
    candidates: list[Path] = []
    if ref:
        rp = Path(ref)
        candidates.append(rp)
        if not rp.is_absolute():
            try:
                candidates.append(store.resolve(ref))
            except Exception:  # noqa: BLE001
                pass
            candidates.append(Path(store.root) / rp)
    pkg_id = str(package.get("id") or "")
    if pkg_id:
        candidates.extend([
            Path(store.root) / "media_snapshots" / pkg_id,
            Path(store.root).parent / "media_snapshots" / pkg_id,
        ])
    for cand in candidates:
        try:
            if (cand / MEDIA_INDEX_REL).is_file():
                return cand
        except OSError:
            continue
    return None


def _load_group_details(decrypted_dir: Path | None, snapshot: dict) -> None:
    """Attach member username lists + latest announcement for group-info panel."""
    groups: dict[str, dict] = {}
    if decrypted_dir:
        db = Path(decrypted_dir) / "contact" / "contact.db"
        if db.is_file():
            try:
                conn = sqlite3.connect(f"file:{db.as_posix()}?immutable=1", uri=True)
                conn.row_factory = sqlite3.Row
                try:
                    contacts = {}
                    for r in conn.execute(
                            "SELECT id, username, remark, nick_name, alias FROM contact"):
                        contacts[int(r["id"])] = dict(r)
                    rooms = {int(r["id"]): str(r["username"]) for r in conn.execute(
                        "SELECT id, username FROM contact WHERE username LIKE '%@chatroom'")}
                    members_by_room: dict[str, list[str]] = {}
                    for r in conn.execute(
                            "SELECT room_id, member_id FROM chatroom_member ORDER BY rowid"):
                        room = rooms.get(int(r["room_id"]))
                        mc = contacts.get(int(r["member_id"]))
                        if room and mc and mc.get("username"):
                            members_by_room.setdefault(room, []).append(str(mc["username"]))
                finally:
                    conn.close()
            except sqlite3.Error:
                members_by_room = {}
        else:
            members_by_room = {}
    else:
        members_by_room = {}
    announcements: dict[str, dict] = {}
    for sid, ms in snapshot.get("messages", {}).items():
        for m in ms:
            p = m.get("payload") or {}
            if p.get("kind") == "announcement":
                t = p.get("editTime") or m.get("time") or 0
                old = announcements.get(sid)
                if old is None or t >= old.get("time", 0):
                    announcements[sid] = {
                        "text": p.get("text") or m.get("content") or "",
                        "time": int(t or 0),
                        "editor": p.get("sourceUser") or "",
                    }
    for s in snapshot.get("sessions", []):
        if not s.get("is_group"):
            continue
        members = members_by_room.get(s.get("username"), [])
        groups[s["username"]] = {
            "username": s.get("username"),
            "name": s.get("name") or s.get("username"),
            "member_count": len(members) if members else s.get("member_count"),
            "members": members,
            "has_member_list": bool(members),
            "announcement": announcements.get(s.get("username")),
        }
    snapshot["groups"] = groups
    snapshot.setdefault("meta", {})["group_members_loaded"] = sum(
        len(g["members"]) for g in groups.values())


def _parse_moment_media(raw_xml: str) -> list[dict]:
    """Parse raw Sns media list (image/video/music/link) into URL refs.

    These URLs are kept for online viewing *as-is*; the offline local Sns
    cache is surfaced separately (no reliable feed→cache index exists).
    """
    out: list[dict] = []
    if not raw_xml:
        return out
    for mm in re.finditer(r"<media>(.*?)</media>", raw_xml, re.S):
        b = mm.group(1)
        tm = re.search(r"<type>\s*(\d+)\s*</type>", b)
        typ = int(tm.group(1)) if tm else 0
        um = re.search(r"<url[^>]*>(.*?)</url>", b, re.S)
        thm = re.search(r"<thumb[^>]*>(.*?)</thumb>", b, re.S)
        url = html.unescape(um.group(1).strip()) if um else ""
        thumb = html.unescape(thm.group(1).strip()) if thm else ""
        if not url and not thumb:
            continue
        kind = {2: "image", 6: "video", 3: "music"}.get(typ, "link")
        item: dict = {"kind": kind, "url": url, "thumb": thumb, "type": typ}
        dm = re.search(r"<description>(.*?)</description>", b, re.S)
        if dm:
            item["desc"] = html.unescape(re.sub(r"<[^>]+>", "", dm.group(1))).strip()
        sm = re.search(r"<size\b([^>]*)/?>", b, re.S)
        if sm:
            attrs = dict(re.findall(r'(\w+)="([^"]*)"', sm.group(1)))
            for k in ("width", "height", "totalSize"):
                if attrs.get(k, "").isdigit():
                    item["w" if k == "width" else ("h" if k == "height" else "size")] = int(attrs[k])
        vd = re.search(r"<videoDuration>\s*(\d+)", b)
        if vd:
            item["duration"] = int(vd.group(1))
        out.append(item)
    return out


def _parse_favorite_items(raw_xml: str) -> list[dict]:
    """Parse <dataitem> entries inside a favorite record (notes/chat records/etc)."""
    out: list[dict] = []
    if not raw_xml:
        return out
    try:
        import xml.etree.ElementTree as ET
        root = ET.fromstring(raw_xml)
        nodes = list(root.iter("dataitem"))
    except Exception:  # noqa: BLE001
        nodes = []
    for n in nodes:
        def tx(tag):
            e = n.find(tag)
            return (e.text or "").strip() if e is not None and e.text else ""
        out.append({
            "datatype": int(n.attrib.get("datatype") or 0),
            "dataid": n.attrib.get("dataid") or "",
            "title": tx("datatitle"),
            "desc": tx("datadesc"),
            "sender": tx("datasrcname"),
            "time": tx("datasrctime"),
            "fmt": tx("datafmt"),
            "size": tx("fullsize") or tx("datasize"),
            "md5": (tx("fullmd5") or tx("thumbfullmd5") or "").lower(),
        })
    return out


def _extract_fav_url(raw_xml: str) -> str:
    """Extract an HTTP URL from raw favorite XML (finder/video/app cards)."""
    if not raw_xml:
        return ""
    for tag in ("stream_weburl", "link", "url", "cdn_url"):
        for m in re.finditer(rf"<{tag}>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</{tag}>", raw_xml, re.S):
            u = html.unescape(m.group(1).strip())
            if u.startswith(("http://", "https://")):
                return u
    return ""


def _load_social_items(decrypted_dir: Path | None, snapshot: dict) -> None:
    """Load parsed favorites (73) and moments (182) from raw DBs for M1 views."""
    favs: list[dict] = []
    moments: list[dict] = []
    if decrypted_dir:
        gui_root = Path(__file__).resolve().parents[2]
        if str(gui_root) not in sys.path:
            sys.path.insert(0, str(gui_root))
        try:
            import export_fav_biz
            fav_db = Path(decrypted_dir) / "favorite" / "favorite.db"
            if fav_db.is_file():
                raw_favs = export_fav_biz._load_favorites(str(fav_db))
            else:
                raw_favs = []
        except Exception:  # noqa: BLE001
            raw_favs = []
        ftype_names = {1: "笔记", 2: "图片", 4: "视频", 5: "链接", 8: "文件",
                       14: "聊天记录", 18: "富文本笔记", 19: "小程序", 20: "视频号"}
        for f in raw_favs:
            t = int(f.get("type") or 0)
            title = str(f.get("title") or "").strip()
            content = str(f.get("content") or "")
            top_title = ""
            try:
                import xml.etree.ElementTree as _ET
                _fr = _ET.fromstring(content)
                top_title = (_fr.findtext("title") or "").strip()
            except Exception:  # noqa: BLE001
                _tm = re.search(r"<title>(.*?)</title>", content, re.S)
                if _tm:
                    top_title = html.unescape(re.sub(r"<[^>]+>", "", _tm.group(1))).strip()
            # type14/20 的顶层 title 才是微信显示的标题；export_fav_biz 的
            # title 会被首个附件名/desc 污染，所以优先顶层 title。
            if t in (14, 20, 18) and top_title:
                title = top_title
            elif t == 18 and not title:
                title = "富文本笔记"
            elif not title and top_title:
                title = top_title
            if not title:
                m = re.search(r"<title>(.*?)</title>", content, re.S)
                if m:
                    title = html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip()
            url0 = str(f.get("url") or "")
            if not url0.startswith(("http://", "https://")):
                url0 = _extract_fav_url(content)
            favs.append({
                "lid": str(f.get("lid") or ""),
                "type": t,
                "type_name": ftype_names.get(t) or f.get("type_name") or f"其他({t})",
                "title": title,
                "url": url0,
                "desc": str(f.get("desc") or ""),
                "filename": str(f.get("filename") or ""),
                "fmt": str(f.get("fmt") or ""),
                "fullmd5": str(f.get("fullmd5") or ""),
                "fullsize": str(f.get("fullsize") or ""),
                "from": str(f.get("from") or ""),
                "time": str(f.get("time") or ""),
                # Keep raw favorite XML + parsed dataitems so every card can
                # open a useful detail (notes / chat records / files / links).
                "raw_xml": content,
                "items": _parse_favorite_items(content),
                "thumb_url": str(f.get("thumb") or "") if str(f.get("thumb") or "").startswith(("http://", "https://")) else "",
            })
        try:
            import export_moments
            sns_db = Path(decrypted_dir) / "sns" / "sns.db"
            sns_raw: dict[str, str] = {}
            sns_messages: list[dict] = []
            if sns_db.is_file():
                raw_moments = export_moments._load_moments(str(sns_db))
                try:
                    conn = sqlite3.connect(f"file:{sns_db.as_posix()}?immutable=1", uri=True)
                    conn.text_factory = bytes
                    try:
                        for tid, content in conn.execute(
                                "SELECT tid, content FROM SnsTimeLine"):
                            s = content.decode("utf-8", "replace") if isinstance(content, (bytes, bytearray)) else str(content or "")
                            sns_raw[str(tid)] = s
                        for r in conn.execute(
                                "SELECT local_id, create_time, type, feed_id, is_unread, "
                                "from_username, from_nickname, to_nickname, content "
                                "FROM SnsMessage_tmp3 ORDER BY create_time DESC"):
                            def _s(v):
                                return v.decode("utf-8", "replace") if isinstance(v, (bytes, bytearray)) else str(v or "")
                            sns_messages.append({
                                "local_id": _s(r[0]), "time": int(r[1] or 0),
                                "type": int(r[2] or 0), "feed_id": _s(r[3]),
                                "is_unread": bool(r[4]),
                                "from_username": _s(r[5]), "from_nickname": _s(r[6]),
                                "to_nickname": _s(r[7]), "content": _s(r[8])[:4000],
                            })
                    finally:
                        conn.close()
                except sqlite3.Error:
                    sns_messages = []
            else:
                raw_moments = []
        except Exception:  # noqa: BLE001
            raw_moments = []
            sns_raw = {}
            sns_messages = []
        for moment in raw_moments:
            tid = str(moment.get("tid") or "")
            raw_xml = sns_raw.get(tid, "")
            moments.append({
                "tid": tid,
                "username": str(moment.get("username") or ""),
                "nickname": str(moment.get("nickname") or ""),
                "time": moment.get("time"),
                "time_str": str(moment.get("time_str") or ""),
                "text": str(moment.get("text") or ""),
                "images": list(moment.get("images") or []),
                "likes": list(moment.get("likes") or []),
                "comments": list(moment.get("comments") or []),
                "raw_xml": raw_xml,
                "media": _parse_moment_media(raw_xml),
            })
        snapshot["sns_messages"] = sns_messages
        snapshot.setdefault("meta", {})["sns_messages_loaded"] = len(sns_messages)
    snapshot["favorites"] = favs
    snapshot["moments"] = moments
    snapshot.setdefault("meta", {})["favorites_loaded"] = len(favs)
    snapshot.setdefault("meta", {})["moments_loaded"] = len(moments)


def _load_friend_requests(decrypted_dir: Path | None, snapshot: dict) -> None:
    """Load FMessageTable (64 rows on the sample) for the '新的朋友' list."""
    reqs: list[dict] = []
    if decrypted_dir:
        db = Path(decrypted_dir) / "general" / "general.db"
        if db.is_file():
            def _s(v) -> str:
                if isinstance(v, (bytes, bytearray)):
                    return bytes(v).decode("utf-8", "replace")
                return str(v if v is not None else "")
            try:
                conn = sqlite3.connect(f"file:{db.as_posix()}?immutable=1", uri=True)
                conn.text_factory = bytes
                try:
                    rows = conn.execute(
                        "SELECT user_name_, type_, timestamp_, content_, is_sender_, "
                        "remark_, scene_ FROM FMessageTable ORDER BY timestamp_ DESC"
                    ).fetchall()
                finally:
                    conn.close()
                for r in rows:
                    reqs.append({
                        "username": _s(r[0]),
                        "type": int(r[1] or 0),
                        "time": int(r[2] or 0),
                        "content": _s(r[3]),
                        "is_sender": bool(r[4]),
                        "remark": _s(r[5]),
                        "scene": int(r[6] or 0),
                    })
            except sqlite3.Error:
                reqs = []
    snapshot["friend_requests"] = reqs
    snapshot.setdefault("meta", {})["friend_requests_loaded"] = len(reqs)


def _collect_media_rels(obj, out: set[str]) -> None:
    """Collect all media/... relative paths from a by_message entry."""
    if isinstance(obj, str):
        if obj.startswith(MEDIA_SNAPSHOT_DIRNAME + "/"):
            out.add(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            _collect_media_rels(v, out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _collect_media_rels(v, out)


def _apply_media(snapshot: dict, media_index: dict) -> tuple[set[str], dict]:
    """Attach per-message media fields from media/index.json; return rels to copy."""
    by_msg = media_index.get("by_message") or {}
    rels: set[str] = set()
    stats = {"matched": 0, "unmatched_media_messages": 0,
             "by_kind": {}, "states": {}}
    for sid, ms in snapshot.get("messages", {}).items():
        for m in ms:
            key = f"{sid}|{m.get('local_id')}"
            ent = by_msg.get(key)
            if not ent:
                if m.get("type") in (3, 34, 43, 47) or (m.get("type") == 49 and m.get("subtype") == 6):
                    stats["unmatched_media_messages"] += 1
                continue
            stats["matched"] += 1
            kind = str(ent.get("kind") or "")
            state = str(ent.get("state") or "missing")
            stats["by_kind"][kind] = stats["by_kind"].get(kind, 0) + 1
            stats["states"][state] = stats["states"].get(state, 0) + 1
            m["media_kind"] = kind
            m["media_state"] = state
            _collect_media_rels(ent, rels)
            if state in ("avail", "partial"):
                if kind == "image":
                    primary = ent.get("primary") or ent.get("thumb")
                    if primary and state == "avail":
                        m["media_path"] = primary
                        m["media_full_path"] = (ent.get("orig") or ent.get("mid")
                                                or primary)
                elif kind == "video":
                    thumb = ent.get("thumb") or (ent.get("primary") if state == "partial" else None)
                    if thumb:
                        m["media_thumb"] = thumb
                    if state == "avail":
                        m["media_path"] = ent.get("video") or ent.get("primary")
                elif kind == "voice":
                    if state == "avail" and ent.get("primary"):
                        m["media_path"] = ent["primary"]
                        if ent.get("duration_ms") is not None:
                            m["media_duration_ms"] = ent["duration_ms"]
                elif kind == "file":
                    if state == "avail" and ent.get("primary"):
                        m["media_path"] = ent["primary"]
                    if ent.get("name"):
                        m["media_name"] = ent["name"]
                    if ent.get("size") is not None:
                        m["media_size"] = ent["size"]
                elif kind == "emoji":
                    if state == "avail" and ent.get("primary"):
                        m["media_path"] = ent["primary"]
            elif state == "missing":
                if kind == "file" and ent.get("name"):
                    m["media_name"] = ent["name"]
                if ent.get("reason"):
                    m["media_reason"] = ent["reason"]
    return rels, stats


def _apply_video_playback(snapshot: dict, media_root: Path, play: dict,
                          rels: set[str]) -> dict:
    """Attach H.264 playback paths (derived copies) to video messages."""
    items = play.get("items") or {}
    attached = transcoded = direct = 0
    for ms in snapshot.get("messages", {}).values():
        for m in ms:
            if int(m.get("type") or 0) != 43 or not m.get("media_path"):
                continue
            md5 = str(m.get("media_md5") or ((m.get("payload") or {}).get("md5") or ""))
            rec = items.get(md5) if isinstance(items, dict) else None
            if not isinstance(rec, dict):
                continue
            if rec.get("state") not in ("direct", "transcoded"):
                continue
            rel = str(rec.get("rel") or "")
            if not rel or not (media_root / rel).is_file():
                continue
            if rec.get("state") == "direct":
                rel = str(m.get("media_path") or rel)
                direct += 1
            else:
                transcoded += 1
                rels.add(rel)
            m["media_play_path"] = rel
            m["media_play_encoding"] = "h264"
            m["media_play_state"] = rec.get("state")
            attached += 1
    return {"attached_messages": attached, "transcoded": transcoded,
            "direct": direct, "available": bool(items)}


def _attach_favorite_files(snapshot: dict, media_index: dict, rels: set[str]) -> int:
    """Attach a favorite file to an already captured chat media file when same name.

    收藏文件本体大多不在本机；唯一在本机命中时（如 lid 69），按文件名找
    消息媒体快照里已有的只读副本，避免再复制。无命中保持缺失。
    """
    by_name = media_index.get("by_file_name") or {}
    by_msg = media_index.get("by_message") or {}
    n = 0
    for fav in snapshot.get("favorites") or []:
        if int(fav.get("type") or 0) != 8:
            continue
        name = str(fav.get("filename") or fav.get("title") or "")
        keys = by_name.get(name) or []
        for key in keys:
            ent = by_msg.get(key) or {}
            primary = ent.get("primary")
            if primary and ent.get("state") == "avail":
                fav["media_rel"] = primary
                fav["media_state"] = "avail"
                fav["media_kind"] = "file"
                rels.add(primary)
                n += 1
                break
    return n


def _apply_merge_media(snapshot: dict, merge_manifest: dict, rels: set[str]) -> int:
    """Attach locally recovered merge-forward images to nested merge items."""
    by = merge_manifest.get("by_md5") or {}
    n = 0
    def walk(items):
        nonlocal n
        for it in items or []:
            md = str(it.get("md5") or it.get("fullMd5") or "").lower()
            ent = by.get(md)
            if ent and ent.get("rel"):
                it["media_rel"] = ent["rel"]
                it["media_full_rel"] = ent["rel"]
                it["media_state"] = "avail"
                it["media_width"] = ent.get("width")
                it["media_height"] = ent.get("height")
                rels.add(ent["rel"])
                n += 1
            if isinstance(it.get("items"), list):
                walk(it["items"])
    for msgs in (snapshot.get("messages") or {}).values():
        for m in msgs:
            p = m.get("payload") or {}
            if p.get("kind") == "merge" and isinstance(p.get("items"), list):
                walk(p["items"])
    return n


def _attach_voice_text(snapshot: dict, media_root: Path) -> int:
    """Attach derived local ASR text (Windows SAPI, experimental) to voice messages."""
    p = media_root / "voice_transcripts.json"
    if not p.is_file():
        return 0
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return 0
    items = data.get("items") or {}
    n = 0
    for sid, msgs in (snapshot.get("messages") or {}).items():
        for m in msgs:
            rec = items.get(f"{sid}|{m.get('local_id')}")
            if rec and rec.get("text"):
                m["voice_text"] = rec["text"]
                m["voice_text_engine"] = rec.get("engine") or ""
                m["voice_text_confidence"] = rec.get("confidence")
                m["voice_text_source"] = rec.get("source") or "local_asr"
                m["voice_text_note"] = rec.get("note") or "AI/系统转写，可能有误，仅供检索参考"
                n += 1
    snapshot["voice_transcripts"] = {
        "schema": data.get("schema"), "engine": data.get("engine"),
        "disclaimer": data.get("disclaimer"), "counts": data.get("counts"),
        "items": items,
    }
    snapshot.setdefault("meta", {})["voice_transcripts"] = {
        "available": bool(items), "engine": data.get("engine"),
        "counts": data.get("counts"), "attached_messages": n,
        "note": "Windows SAPI 系统识别（实验）；派生文本不是原始证据",
    }
    return n


def _copy_media_assets(snapshot_root: Path, rels: set[str], out: Path) -> dict:
    """Hardlink (or copy) only media referenced by the messages in this build."""
    copied = 0
    linked = 0
    bytes_ = 0
    missing: list[str] = []
    for rel in sorted(rels):
        src = snapshot_root / rel
        if not src.is_file():
            missing.append(rel)
            continue
        dst = out / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            continue
        try:
            os.link(src, dst)
            linked += 1
        except OSError:
            shutil.copy2(src, dst)
            copied += 1
        bytes_ += dst.stat().st_size
    return {"files": copied + linked, "linked": linked, "copied": copied,
            "bytes": bytes_, "missing": missing[:50], "missing_count": len(missing)}


def _copy_moments_assets(media_root: Path, snapshot: dict, out: Path) -> None:
    """Copy captured Moments cache images/video/cover into the site.

    WeChat's Sns cache names are opaque and sns.db has no feed→cache index, so
    the cache is exposed as a complete local gallery rather than guessed into
    feed posts. Timeline text/likes/comments still come from sns.db.
    """
    mom_root = media_root / "moments"
    index = mom_root / "index.json"
    if not index.is_file():
        return
    try:
        manifest = json.loads(index.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return
    dst_root = out / "moments"
    copied = 0
    for p in sorted(mom_root.rglob("*")):
        if not p.is_file():
            continue
        dst = dst_root / p.relative_to(mom_root)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            continue
        try:
            os.link(p, dst)
        except OSError:
            shutil.copy2(p, dst)
        copied += 1
    snapshot["moments_media"] = {
        "available": bool(manifest.get("ok")),
        "counts": manifest.get("counts") or {},
        "cache_images": manifest.get("cache_images") or [],
        "videos": manifest.get("videos") or [],
        "cover": manifest.get("cover"),
        "notes": manifest.get("notes") or [],
    }
    snapshot.setdefault("meta", {})["moments_media"] = {
        "available": bool(manifest.get("ok")),
        "counts": manifest.get("counts") or {},
        "files_copied": copied,
        "note": "朋友圈本地缓存图库；微信未提供动态→缓存文件索引，故不猜测归属",
    }


def _copy_favorites_assets(media_root: Path, snapshot: dict, out: Path) -> None:
    """Copy captured favorite cache images/notes and map them by fullmd5."""
    fav_root = media_root / "favorites"
    idx = fav_root / "index.json"
    if not idx.is_file():
        return
    try:
        manifest = json.loads(idx.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return
    dst_root = out / "favorites"
    copied = 0
    for p in sorted(fav_root.rglob("*")):
        if not p.is_file():
            continue
        dst = dst_root / p.relative_to(fav_root)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            continue
        try:
            os.link(p, dst)
        except OSError:
            shutil.copy2(p, dst)
        copied += 1
    by_lid = manifest.get("by_lid") or {}
    mapped = 0
    for fav in snapshot.get("favorites") or []:
        ent = by_lid.get(str(fav.get("lid") or ""))
        if ent and ent.get("rel"):
            fav["media_rel"] = ent["rel"]
            fav["media_state"] = "avail"
            fav["media_md5"] = ent.get("md5") or ""
            fav["media_kind"] = ent.get("match") or "full"
            mapped += 1
        html_ent = (manifest.get("html_by_lid") or {}).get(str(fav.get("lid") or ""))
        if html_ent:
            fav["html_rel"] = html_ent.get("rel")
    snapshot["favorites_media"] = {
        "available": bool(manifest.get("ok")),
        "counts": manifest.get("counts") or {},
        "cache_images": manifest.get("cache_images") or [],
        "notes": manifest.get("notes") or [],
        "html_by_lid": manifest.get("html_by_lid") or {},
        "mapped": mapped,
    }
    snapshot.setdefault("meta", {})["favorites_media"] = {
        "available": bool(manifest.get("ok")),
        "counts": manifest.get("counts") or {},
        "files_copied": copied,
        "mapped_favorites": mapped,
    }


def build_site(store, package: dict, out_dir: Path | str, *,
               cutoff: int | None = None) -> Path:
    """Build the local HTML site for one package. Returns index.html path."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    report_ref = str(package.get("source_report") or "")
    report_dir = store.resolve(report_ref) if report_ref else None
    if report_dir and not (report_dir / "analysis.db").is_file():
        report_dir = None
    decrypted_ref = str(package.get("source_decrypted") or "")
    decrypted_dir = store.resolve(decrypted_ref) if decrypted_ref else None
    if decrypted_dir and (decrypted_dir / "message").is_dir():
        # M1: raw decrypted DBs -> restore data (all 52,806 main + 2,365 biz
        # messages, structured 49 payloads, system text, biz sessions, state).
        from .restore_raw import build_snapshot as build_raw_snapshot
        snapshot = build_raw_snapshot(
            decrypted_dir,
            report_dir,
            cutoff=cutoff,
            account_display=str(package.get("name") or ""),
            package_name=str(package.get("name") or ""),
            package_id=str(package.get("id") or ""),
        )
    else:
        if not report_dir or not (report_dir / "analysis.db").is_file():
            raise FileNotFoundError("微信数据包缺少 analysis.db，且未找到可用的 decrypted 原始库")
        snapshot = build_analysis_snapshot(
            report_dir,
            cutoff=cutoff,
            account_display=str(package.get("name") or ""),
            package_name=str(package.get("name") or ""),
            package_id=str(package.get("id") or ""),
            decrypted_dir=decrypted_dir,
        )
    snapshot["meta"]["source_report"] = str(package.get("source_report") or "")
    snapshot["meta"]["exported_cutoff"] = bool(cutoff)
    snapshot["meta"]["package_id"] = str(package.get("id") or "")
    snapshot["meta"]["package_name"] = str(package.get("name") or "")
    # 本次提取时间：由提取流程自动写入 package.extracted_at；还原页与
    # manifest/restore.js 直接展示，不需要手工填。旧包没有该字段时回退到
    # package.created_at（数据包建立时间），仍没有才留空。
    snapshot["meta"]["extracted_at"] = str(package.get("extracted_at") or package.get("created_at") or "")
    snapshot["meta"]["extracted_at_source"] = ("package.extracted_at" if package.get("extracted_at")
                                              else ("package.created_at_fallback" if package.get("created_at") else "none"))
    snapshot["meta"]["timezone"] = "Asia/Shanghai"
    snapshot["meta"]["snapshot_at"] = snapshot["meta"].get("generated_at")
    snapshot["meta"]["generated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    snapshot["meta"]["build_token"] = datetime.now().strftime("%Y%m%d%H%M%S")
    _load_group_details(decrypted_dir, snapshot)
    _load_social_items(decrypted_dir, snapshot)
    _load_friend_requests(decrypted_dir, snapshot)
    # M1 full media: attach per-message media paths and copy only files that
    # the (possibly cutoff-filtered) snapshot actually references.
    media_root = _find_media_snapshot(store, package)
    if media_root is not None:
        media_index = json.loads(
            (media_root / MEDIA_INDEX_REL).read_text(encoding="utf-8"))
        rels, mstats = _apply_media(snapshot, media_index)
        video_play = None
        try:
            _vp_path = media_root / "video_playback.json"
            if _vp_path.is_file():
                video_play = json.loads(_vp_path.read_text(encoding="utf-8"))
                _vstats = _apply_video_playback(snapshot, media_root, video_play, rels)
                snapshot["meta"]["video_playback"] = {
                    "available": _vstats["available"],
                    "counts": video_play.get("counts") or {},
                    **_vstats,
                    "engine": video_play.get("engine") or "ffmpeg libx264",
                    "note": "播放副本为派生转码，原始视频文件保留在媒体快照；另存为时可选择播放副本或原始文件。",
                }
            else:
                snapshot["meta"]["video_playback"] = {
                    "available": False,
                    "note": "媒体快照未生成视频播放副本；网页将直接使用原始 MP4（HEVC 在 Edge 可能无法解码）。",
                }
        except Exception as _e:  # noqa: BLE001
            snapshot["meta"]["video_playback"] = {"available": False,
                                                  "error": f"{type(_e).__name__}: {_e}"}
        _attach_favorite_files(snapshot, media_index, rels)
        try:
            from .merge_media import capture_merge_media
            mm = capture_merge_media(decrypted_dir, media_root, snapshot) if decrypted_dir else None
            if mm and mm.get("ok"):
                merged = _apply_merge_media(snapshot, mm, rels)
                snapshot["meta"]["merge_media"] = {
                    "available": True,
                    "counts": mm.get("counts") or {},
                    "attached_items": merged,
                }
        except Exception as e:  # noqa: BLE001
            snapshot["meta"]["merge_media"] = {"available": False, "error": f"{type(e).__name__}: {e}"}
        _attach_voice_text(snapshot, media_root)
        copy_stats = _copy_media_assets(media_root, rels, out)
        counts = media_index.get("counts") or {}
        snapshot["meta"]["media"] = {
            "available": True,
            "root_name": media_root.name,
            "message_index": (counts.get("messages") if isinstance(counts, dict) else None),
            "by_kind": counts.get("by_kind") if isinstance(counts, dict) else None,
            "matched_messages": mstats["matched"],
            "unmatched_media_messages": mstats["unmatched_media_messages"],
            "copied": copy_stats,
            "states": mstats["states"],
        }
        _copy_moments_assets(media_root, snapshot, out)
        _copy_favorites_assets(media_root, snapshot, out)
    else:
        snapshot["meta"]["media"] = {
            "available": False,
            "note": "该数据包未关联媒体快照；图片/语音/视频/文件/表情只能显示占位",
        }
    extract_avatars(decrypted_dir, snapshot, out)
    # copy template (only the three source files; data added separately)
    for name in TEMPLATE_FILES:
        src = TEMPLATE_DIR / name
        if not src.is_file():
            raise FileNotFoundError(f"模板文件缺失: {src}")
        shutil.copy2(src, out / name)
    # Cache-bust static assets: Edge's persistent app profile reused the old
    # app.js/restore.js for the same file:// URL after a rebuild, which made a
    # freshly re-imported package look "text-only" until a manual hard refresh.
    # Stamping a build token makes every rebuild load the new JS/data.
    _token = snapshot["meta"]["build_token"]
    _idx = out / "index.html"
    _html = _idx.read_text(encoding="utf-8")
    _html = _html.replace('href="style.css"', f'href="style.css?v={_token}"')
    _html = _html.replace('src="app.js"', f'src="app.js?v={_token}"')
    _html = _html.replace('src="data/restore.js"', f'src="data/restore.js?v={_token}"')
    _idx.write_text(_html, encoding="utf-8")
    data_dir = out / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "restore.js").write_text(snapshot_to_js(snapshot), encoding="utf-8")
    manifest = dict(snapshot.get("meta", {}))
    manifest["schema"] = snapshot.get("schema")
    (out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return out / "index.html"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _package_readme(package: dict, meta: dict, cutoff: int | None) -> str:
    media = meta.get("media") or {}
    copied = media.get("copied") or {}
    media_desc = ""
    if media.get("available"):
        media_desc = (
            f"媒体文件：{copied.get('files', 0):,} 个，"
            f"{copied.get('bytes', 0) / 1073741824:.2f} GB（硬链接 {copied.get('linked', 0):,}，"
            f"复制 {copied.get('copied', 0):,}）"
        )
    else:
        media_desc = "媒体快照：未关联（图片/语音/视频/文件仅显示缺数据占位）"
    lines = [
        "微信还原包（只读证据）",
        "========================",
        "",
        f"数据包：{meta.get('package_name') or package.get('name', '')}",
        f"微信账号：{meta.get('account') or '-'}",
        f"生成时间：{meta.get('generated_at') or '-'}",
        f"界面基准：电脑版微信 {meta.get('wechat_baseline', '4.2.1.11')}",
        f"数据范围：{meta.get('data_first') or '-'} → {meta.get('data_last') or '-'}",
        f"消息条数：{meta.get('message_count', 0):,}",
        f"会话数：{meta.get('session_count', 0)}",
        f"截止时间：{meta.get('cutoff_text') or '全部数据（未设截止）'}",
        f"置顶 / 免打扰 / 未读：按提取时的快照状态还原（{meta.get('pinned_count', 0)} 置顶，{meta.get('muted_count', 0)} 免打扰）",
        media_desc,
        "",
        "使用方式",
        "--------",
        "1. 将整个 ZIP 解压到任意目录（不要在压缩包预览窗口里直接打开）。",
        "2. 双击 index.html，用 Edge / Chrome 等现代浏览器打开。",
        "3. 无需安装本软件、无需登录、无需联网；全部数据与脚本都在本文件夹内。",
        "",
        "只读说明",
        "--------",
        "这是一个只读证据还原包。发送消息、添加好友、语音/视频通话、支付、",
        "发布/点赞/评论，以及数据包没有的内容，入口仍按微信原生位置保留；",
        "点击它们只在原位置显示一句轻提示，不会发送、不会写入、不会联网。",
        "",
        "完整性",
        "------",
        "manifest.json 记录来源、时间范围、条数与界面基准。",
        "媒体文件随包附带，优先使用 _t 缩略图；视频不足时只显示缩略图并提示缺数据。",
        "消息、置顶、免打扰、未读都是提取时的快照状态，不代表对方已读或之后的变化。",
        "媒体缺失只表示本次快照未包含该文件，不代表对方删除、过期或服务器没有。",
        "本包只对应这一条微信数据包；不包含其他数据包，不做案件级合并。",
        "原始证据与还原数据均属敏感信息，请按内部证据数据管理，勿外传。",
        "",
    ]
    return "\n".join(lines)


def export_zip(store, package: dict, out_zip: Path | str, *,
               cutoff: int | None = None) -> Path:
    """Build the site in a temp folder and write one self-contained ZIP."""
    out_zip = Path(out_zip)
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    per_pkg = store.root / "exports" / "_build"
    per_pkg.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=str(package.get("id") or "pkg") + "_", dir=str(per_pkg)))
    try:
        index = build_site(store, package, tmp, cutoff=cutoff)
        meta = json.loads((tmp / "manifest.json").read_text(encoding="utf-8"))
        (tmp / "使用说明.txt").write_text(_package_readme(package, meta, cutoff), encoding="utf-8")
        # simple launcher for normal Windows browsers; optional (index.html also works)
        (tmp / "打开微信还原.cmd").write_text(
            "@echo off\r\n"
            "where msedge >nul 2>nul\r\n"
            "if %errorlevel%==0 (\r\n"
            "  start \"\" msedge --allow-file-access-from-files --app=\"%~dp0index.html\"\r\n"
            ") else (\r\n"
            "  start \"\" \"%~dp0index.html\"\r\n"
            ")\r\n",
            encoding="utf-8")
        # integrity manifest for the primary files
        files = {}
        for p in sorted(tmp.rglob("*")):
            if p.is_file() and p.name != "校验清单.json":
                rel = p.relative_to(tmp).as_posix()
                files[rel] = {"size": p.stat().st_size, "sha256": _sha256(p)}
        (tmp / "校验清单.json").write_text(
            json.dumps({"algorithm": "sha256", "files": files}, ensure_ascii=False, indent=2),
            encoding="utf-8")
        with zipfile.ZipFile(out_zip, "w", allowZip64=True) as zf:
            for p in sorted(tmp.rglob("*")):
                if p.is_file():
                    arc = p.relative_to(tmp).as_posix()
                    if p.suffix.lower() in STORE_EXTS:
                        zf.write(p, arc, compress_type=zipfile.ZIP_STORED)
                    else:
                        zf.write(p, arc, compress_type=zipfile.ZIP_DEFLATED,
                                 compresslevel=6)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return out_zip


def default_export_name(package: dict, cutoff: int | None = None) -> str:
    name = str(package.get("name") or "微信数据")
    safe = "".join("_" if ch in '\\/:*?"<>|' else ch for ch in name).strip(" .") or "微信数据"
    if cutoff:
        d = datetime.fromtimestamp(int(cutoff))
        cut = d.strftime("%Y%m%d_%H%M%S")
    else:
        cut = "全部"
    return f"微信还原包_{safe}_{cut}_{datetime.now().strftime('%Y%m%d')}.zip"
