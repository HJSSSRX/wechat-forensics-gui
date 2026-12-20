# -*- coding: utf-8 -*-
"""合并转发内嵌图片的本地缓存恢复。

微信把已缓存的合并转发图片记录在 ``hardlink/hardlink.db`` 的
``image_hardlink_info_v4`` 中。大多数普通聊天图片文件名是 32hex，但合并转发
使用的 ``Rec/<子目录>/Img/<数字名>`` 文件名不是 32hex，旧媒体扫描漏掉了它们。
本模块按当前快照实际引用的 merge item md5 查 hardlink，解析 live 文件，
复用图片 V2 密钥解密，写入 ``<media_snapshot>/media/merge/``。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path

try:
    from . import media_snapshot as _MS
except Exception:  # pragma: no cover
    _MS = None


def _log_default(*args):
    print(*args, flush=True)


def _varint(b: bytes, i: int):
    v = 0
    s = 0
    while i < len(b):
        x = b[i]
        i += 1
        v |= (x & 0x7F) << s
        if not (x & 0x80):
            return v, i
        s += 7
    raise ValueError("bad varint")


def _pb_field1_str(blob: bytes) -> str:
    """extra_buffer protobuf: field 1 is the Rec subdirectory name."""
    i = 0
    while i < len(blob):
        try:
            key, i = _varint(blob, i)
            field, wt = key >> 3, key & 7
            if wt == 0:
                _, i = _varint(blob, i)
            elif wt == 2:
                ln, i = _varint(blob, i)
                val = blob[i:i + ln]
                i += ln
                if field == 1:
                    return val.decode("utf-8", "ignore")
            elif wt == 1:
                i += 8
            elif wt == 5:
                i += 4
            else:
                break
        except Exception:
            break
    return ""


def _collect_merge_md5s(snapshot: dict) -> set[str]:
    out: set[str] = set()
    def walk(items):
        for it in items or []:
            for k in ("md5", "fullMd5", "thumbMd5"):
                v = str(it.get(k) or "").lower()
                if len(v) == 32:
                    out.add(v)
            if isinstance(it.get("items"), list):
                walk(it["items"])
    for msgs in (snapshot.get("messages") or {}).values():
        for m in msgs:
            p = m.get("payload") or {}
            if p.get("kind") == "merge" and isinstance(p.get("items"), list):
                walk(p["items"])
    return out


def _derive_keys(account_dir: Path, msg_dir: Path):
    import image_decrypt as ID
    import hashlib
    dats = sorted(str(p) for p in (msg_dir / "attach").rglob("*.dat"))
    if not dats:
        return None, None
    # 这里用单进程派生，避免在 GUI 进程/测试脚本里触发 Windows spawn
    # （从 stdin 或工作台进程调用时 multiprocessing 可能无法重新导入 __main__）。
    try:
        xor = ID.derive_xor_key(dats)
        if xor is None:
            return None, None
        blocks = []
        for f in dats[:500]:
            try:
                h = Path(f).read_bytes()[:31]
            except OSError:
                continue
            if h[:6] == ID.V2_MAGIC and len(h) >= 31:
                b = h[15:31]
                if b not in blocks:
                    blocks.append(b)
                if len(blocks) >= 4:
                    break
        suffix = ID.wxid_suffix(account_dir.name)
        cwxid = ID.clean_wxid(account_dir.name)
        for cand in ID._search_uin_chunk(0, 1 << 24, xor, suffix):
            ak = hashlib.md5(f"{cand}{cwxid}".encode()).hexdigest()[:16]
            if all(ID._is_valid_image_head(ID._aes_dec_block(b, ak)) for b in blocks):
                return ak, xor
    except Exception:
        return None, None
    return None, None


def capture_merge_media(decrypted_dir, media_root, snapshot, *, log=None,
                        aes_key=None, xor_key=None) -> dict:
    log = log or _log_default
    md5s = _collect_merge_md5s(snapshot)
    out_root = Path(media_root) / "media" / "merge"
    out_root.mkdir(parents=True, exist_ok=True)
    manifest_path = out_root / "index.json"
    if not md5s:
        m = {"schema": "wechat-merge-media/1", "ok": True, "counts": {"requested_md5": 0, "matched_md5": 0, "files": 0}, "by_md5": {}}
        manifest_path.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
        return m

    decrypted = Path(decrypted_dir)
    msg_dir = None
    # prefer media index source msg_dir
    mi = Path(media_root) / "media" / "index.json"
    if mi.is_file():
        try:
            msg_dir = (json.loads(mi.read_text(encoding="utf-8")).get("source") or {}).get("msg_dir")
        except Exception:
            msg_dir = None
    if not msg_dir:
        try:
            import image_decrypt as ID
            msg_dir, _ = ID.detect_msg_dir(decrypted.name)
        except Exception:
            msg_dir = None
    if not msg_dir:
        return {"schema": "wechat-merge-media/1", "ok": False, "error": "msg_dir not found", "by_md5": {}}
    msg_dir = Path(msg_dir)
    account_dir = msg_dir.parent

    if not aes_key or xor_key is None:
        try:
            aes_key, xor_key = _derive_keys(account_dir, msg_dir)
        except Exception as e:  # noqa: BLE001
            log(f"[merge] 派生密钥失败: {e}")
    if not aes_key or _MS is None:
        return {"schema": "wechat-merge-media/1", "ok": False, "error": "image key unavailable", "by_md5": {}}
    crypto = _MS._ImageCrypto(aes_key, xor_key)

    dbp = decrypted / "hardlink" / "hardlink.db"
    if not dbp.is_file():
        return {"schema": "wechat-merge-media/1", "ok": False, "error": "hardlink.db not found", "by_md5": {}}
    conn = sqlite3.connect(f"file:{dbp.as_posix()}?immutable=1", uri=True)
    try:
        dirs = {int(r[0]): str(r[1]) for r in conn.execute("SELECT rowid, username FROM dir2id")}
        rows = conn.execute(
            "SELECT md5, type, file_name, file_size, dir1, dir2, extra_buffer FROM image_hardlink_info_v4"
        ).fetchall()
    finally:
        conn.close()

    by_md5: dict[str, dict] = {}
    missing: list[str] = []
    matched = 0
    for md in sorted(md5s):
        candidates = [r for r in rows if str(r[0]).lower() == md]
        if not candidates:
            missing.append(md)
            continue
        matched += 1
        done = False
        for r in candidates:
            raw_md, typ, fn, fsz, d1, d2, eb = r
            try:
                if int(typ) == 4:
                    sub = _pb_field1_str(bytes(eb or b""))
                    p = msg_dir / "attach" / dirs.get(int(d1), "") / dirs.get(int(d2), "") / "Rec" / sub / "Img" / str(fn)
                else:
                    p = msg_dir / "attach" / dirs.get(int(d1), "") / dirs.get(int(d2), "") / "Img" / str(fn)
                if not p.is_file():
                    continue
                data = p.read_bytes()
                dec = crypto.decrypt(data)
                if not dec.get("ok"):
                    continue
                plain = dec["plain"]
                fmt = str(dec.get("fmt") or "jpg")
                ext = {"jpg": "jpg", "jpeg": "jpg", "png": "png", "gif": "gif",
                       "webp": "webp", "bmp": "bmp"}.get(fmt, "jpg")
                dst = out_root / f"{md}.{ext}"
                dst.write_bytes(plain)
                by_md5[md] = {
                    "state": "avail",
                    "rel": f"media/merge/{dst.name}",
                    "md5": md,
                    "format": ext,
                    "bytes": len(plain),
                    "sha256": hashlib.sha256(plain).hexdigest(),
                    "width": dec.get("width"),
                    "height": dec.get("height"),
                    "source_rel": str(p.relative_to(account_dir)).replace("\\", "/"),
                    "hardlink_type": int(typ),
                    "file_name": str(fn),
                }
                done = True
                break
            except Exception:
                continue
        if not done:
            missing.append(md)
    manifest = {
        "schema": "wechat-merge-media/1",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ok": True,
        "source": {"hardlink_db": str(dbp), "hardlink_read_only": True},
        "counts": {"requested_md5": len(md5s), "matched_md5": len(by_md5),
                   "missing_md5": len(missing), "files": len(by_md5)},
        "by_md5": by_md5,
        "missing_md5": missing,
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"[merge] merge item md5 {len(md5s)}；本地缓存命中 {len(by_md5)}；缺失 {len(missing)}")
    return manifest


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--decrypted-dir", required=True)
    ap.add_argument("--media-root", required=True)
    ap.add_argument("--snapshot-json", required=True)
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)
    raw = open(a.snapshot_json, encoding="utf-8").read()
    if "WECHAT_RESTORE" in raw and raw.find("=") > 0:
        raw = raw[raw.find("=") + 1:raw.rfind(";")]
    snap = json.loads(raw)
    r = capture_merge_media(a.decrypted_dir, a.media_root, snap,
                            log=(lambda *x: None) if a.quiet else None)
    print(json.dumps(r.get("counts"), ensure_ascii=False))
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
