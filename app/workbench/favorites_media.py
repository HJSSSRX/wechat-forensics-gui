# -*- coding: utf-8 -*-
"""收藏本地缓存媒体快照。

扫描微信本机 ``business/favorite`` 的缓存文件（V2 容器 / 明文 JPG/PNG / 笔记
htm），用与聊天图片相同的 AES/XOR 密钥解密；按**明文 MD5 == favorite.fullmd5**
把图片与收藏条目可靠对应。不能对应的缓存图片放进图库保留，不猜测。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import sys
import time
from pathlib import Path

try:
    from . import media_snapshot as _MS
except Exception:  # pragma: no cover
    _MS = None

_IMG_MAGIC = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"GIF8")


def _log_default(*args):
    print(*args, flush=True)


def _sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()


def _resolve_msg_dir(out_dir: Path, msg_dir: str | None) -> Path | None:
    if msg_dir and Path(msg_dir).is_dir():
        return Path(msg_dir)
    idx = out_dir / "media" / "index.json"
    if idx.is_file():
        try:
            j = json.loads(idx.read_text(encoding="utf-8"))
            m = (j.get("source") or {}).get("msg_dir")
            if m and Path(m).is_dir():
                return Path(m)
        except Exception:
            pass
    return None


def _derive_keys(account_dir: Path, msg_dir: Path):
    import image_decrypt as ID
    dats = sorted(str(p) for p in (msg_dir / "attach").rglob("*.dat"))
    if not dats:
        return None, None
    dk = ID.derive_image_keys(account_dir.name, dats)
    return dk.get("aes_key"), dk.get("xor_key")


def _load_fav_db(decrypted_dir, account_dir: Path):
    """Load favorite rows via existing parser; returns (rows, path)."""
    gui_root = Path(__file__).resolve().parents[2]
    if str(gui_root) not in sys.path:
        sys.path.insert(0, str(gui_root))
    import export_fav_biz
    db = Path(decrypted_dir) / "favorite" / "favorite.db"
    if not db.is_file():
        return []
    try:
        return export_fav_biz._load_favorites(str(db)) or []
    except Exception:
        return []


def _v2_generic_decrypt(raw: bytes, aes_key: str, xor_key: int):
    """Decrypt a V2 container that may be non-image (e.g. favorite note HTML)."""
    try:
        from Crypto.Cipher import AES
        if not raw.startswith(b"\x07\x08\x56\x32\x08\x07") or len(raw) < 31:
            return None
        aes_size, xor_size = struct.unpack_from("<LL", raw, 6)
        aligned = ((aes_size + 15) // 16) * 16
        if 15 + aligned + 16 > len(raw) or len(raw) - xor_size < 15 + aligned + 16:
            return None
        core = AES.new(aes_key.encode("ascii", "ignore")[:16], AES.MODE_ECB).decrypt(raw[15:15 + aligned])
        pad = core[-1] if core else 0
        if 1 <= pad <= 16 and all(b == pad for b in core[-pad:]):
            core = core[:-pad]
        mid = raw[15 + aligned + 16: len(raw) - xor_size]
        tail = bytes(b ^ (xor_key & 0xFF) for b in raw[len(raw) - xor_size:])
        return core + mid + tail
    except Exception:
        return None


def capture_favorites_media(decrypted_dir, out_dir, *, msg_dir=None,
                            aes_key=None, xor_key=None, log=None) -> dict:
    log = log or _log_default
    out = Path(out_dir)
    fav_root = out / "favorites"
    cache_out = fav_root / "cache"
    notes_out = fav_root / "notes"
    fav_root.mkdir(parents=True, exist_ok=True)

    msg = _resolve_msg_dir(out, msg_dir)
    if not msg:
        return {"schema": "wechat-favorites-media/1", "ok": False,
                "error": "msg_dir not found", "cache_images": [], "by_lid": {}}
    account_dir = msg.parent
    src_root = account_dir / "business" / "favorite"
    if not src_root.is_dir():
        return {"schema": "wechat-favorites-media/1", "ok": True,
                "cache_images": [], "notes": [], "by_lid": {},
                "counts": {"cache_images": 0, "mapped": 0}}

    favs = _load_fav_db(decrypted_dir, account_dir)
    md5_to_lids: dict[str, list[str]] = {}
    thumb_md5_to_lids: dict[str, list[str]] = {}
    for f in favs:
        md = str(f.get("fullmd5") or "").lower()
        if md:
            md5_to_lids.setdefault(md, []).append(str(f.get("lid") or ""))
        # type=2 的 thumbfullmd5 只在 raw content 的 dataitem 里
        for tm in re.finditer(r"<dataitem\b[^>]*>(.*?)</dataitem>", str(f.get("content") or ""), re.S):
            b = tm.group(1)
            fm = re.search(r"<fullmd5>(.*?)</fullmd5>", b, re.S)
            th = re.search(r"<thumbfullmd5>(.*?)</thumbfullmd5>", b, re.S)
            lid = str(f.get("lid") or "")
            if fm and fm.group(1).strip():
                md5_to_lids.setdefault(fm.group(1).strip().lower(), []).append(lid)
            if th and th.group(1).strip():
                thumb_md5_to_lids.setdefault(th.group(1).strip().lower(), []).append(lid)
    log(f"[favorites] favorite.db {len(favs)} 条；md5 可映射 {len(md5_to_lids)} 个")

    files = sorted(p for p in src_root.rglob("*") if p.is_file())
    if not files:
        return {"schema": "wechat-favorites-media/1", "ok": True,
                "cache_images": [], "notes": [], "by_lid": {},
                "counts": {"cache_images": 0, "mapped": 0}}

    if not aes_key or xor_key is None:
        try:
            aes_key, xor_key = _derive_keys(account_dir, msg)
        except Exception as e:  # noqa: BLE001
            log(f"[favorites] 派生密钥失败: {e}")
    if not aes_key or _MS is None:
        return {"schema": "wechat-favorites-media/1", "ok": False,
                "error": "image key unavailable", "cache_images": [], "by_lid": {}}
    crypto = _MS._ImageCrypto(aes_key, xor_key)

    cache_out.mkdir(parents=True, exist_ok=True)
    notes_out.mkdir(parents=True, exist_ok=True)
    images: list[dict] = []
    notes: list[dict] = []
    html_by_lid: dict[str, dict] = {}
    failed: list[dict] = []
    for p in files:
        rel_src = str(p.relative_to(account_dir)).replace("\\", "/")
        raw = p.read_bytes()
        if p.suffix.lower() in (".htm", ".html"):
            dst = notes_out / p.name
            dst.write_bytes(raw)
            notes.append({"key": p.stem, "rel": f"favorites/notes/{p.name}",
                          "bytes": len(raw), "source_rel": rel_src})
            continue
        plain = raw
        fmt = ""
        dec = None
        if raw[:6] == b"\x07\x08\x56\x32\x08\x07":
            dec = crypto.decrypt(raw)
            if not dec.get("ok"):
                generic = _v2_generic_decrypt(raw, aes_key, xor_key or 0)
                if generic and (generic.lstrip()[:1] in (b"<", b"{", b"[") or b"<p>" in generic[:500] or b"<!DOCTYPE" in generic[:200].upper()):
                    md5 = hashlib.md5(generic).hexdigest()
                    lid = (md5_to_lids.get(md5) or [""])[0]
                    name = f"{md5}.html" if lid else f"{p.stem}_generic.html"
                    dst = notes_out / name
                    dst.write_bytes(generic)
                    rec = {"key": p.stem, "rel": f"favorites/notes/{name}",
                           "md5": md5, "bytes": len(generic), "source_rel": rel_src,
                           "lid": lid, "kind": "html"}
                    notes.append(rec)
                    if lid:
                        html_by_lid[lid] = rec
                    continue
                failed.append({"source_rel": rel_src, "reason": dec.get("error") or "decrypt failed"})
                continue
            plain = dec["plain"]
            fmt = dec.get("fmt") or "jpg"
        elif raw[:3] == b"\xff\xd8\xff":
            fmt = "jpg"
        elif raw[:8] == b"\x89PNG\r\n\x1a\n":
            fmt = "png"
        elif raw[:4] == b"GIF8":
            fmt = "gif"
        else:
            # 非图片（如 htm 以外的未知缓存）原样保留来源记录，不展示
            failed.append({"source_rel": rel_src, "reason": "not_image"})
            continue
        ext = {"jpg": "jpg", "jpeg": "jpg", "png": "png", "gif": "gif",
               "webp": "webp", "bmp": "bmp"}.get(str(fmt).lower(), "jpg")
        dst = cache_out / f"{p.name}.{ext}"
        dst.write_bytes(plain)
        md5 = hashlib.md5(plain).hexdigest()
        lids = list(dict.fromkeys(md5_to_lids.get(md5, []) + thumb_md5_to_lids.get(md5, [])))
        match_kind = "full" if md5 in md5_to_lids else ("thumb" if md5 in thumb_md5_to_lids else "")
        images.append({
            "key": p.stem,
            "rel": f"favorites/cache/{dst.name}",
            "md5": md5,
            "bytes": len(plain),
            "sha256": hashlib.sha256(plain).hexdigest(),
            "source_rel": rel_src,
            "format": ext,
            "matched_lids": lids,
            "match_kind": match_kind,
            "width": (dec or {}).get("width"),
            "height": (dec or {}).get("height"),
        })

    by_lid: dict[str, dict] = {}
    # 优先完整图（full），其次缩略图（thumb）；多个同优先级保留先遇到的
    for im in images:
        if im.get("match_kind") != "full":
            continue
        for lid in im.get("matched_lids") or []:
            if lid and lid not in by_lid:
                by_lid[lid] = {**im, "match": "full"}
    for im in images:
        if im.get("match_kind") != "thumb":
            continue
        for lid in im.get("matched_lids") or []:
            if lid and lid not in by_lid:
                by_lid[lid] = {**im, "match": "thumb"}
    manifest = {
        "schema": "wechat-favorites-media/1",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ok": True,
        "source": {"favorite_root": str(src_root), "favorite_root_read_only": True},
        "counts": {"source_files": len(files), "cache_images": len(images),
                   "notes": len(notes), "mapped": len(by_lid), "failed": len(failed)},
        "cache_images": images,
        "notes": notes,
        "by_lid": by_lid,
        "html_by_lid": html_by_lid,
        "failed": failed[:50],
        "notes_text": [
            "favorite 缓存文件名与收藏条目没有映射；图片按明文 MD5 == favorite.fullmd5 可靠匹配。",
            "未匹配的缓存图片也保留在 cache_images 中，可用于图库；不猜测归属。",
            "thumb 映射表示该收藏只命中本地缩略图，不能冒充原图。",
        ],
    }
    (fav_root / "index.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"[favorites] 图片 {len(images)} 缓存；映射 {len(by_lid)}/{len(favs)} 收藏；笔记 {len(notes)}")
    return manifest


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--decrypted-dir", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--msg-dir", default="")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)
    r = capture_favorites_media(a.decrypted_dir, a.out_dir,
                                msg_dir=a.msg_dir or None,
                                log=(lambda *x: None) if a.quiet else None)
    if a.quiet:
        print(json.dumps(r.get("counts"), ensure_ascii=False))
    print("favorites_media_ok", r.get("ok"))
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
