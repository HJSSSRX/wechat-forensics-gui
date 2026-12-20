# -*- coding: utf-8 -*-
"""朋友圈本地缓存媒体快照（M1 补充）。

用户要求“提取的时候，目标微信存在的数据都应当被记录，全部”。除了聊天图片，
本机微信还会把看过的朋友圈图片解密缓存到::

    <account>/cache/<YYYY-MM>/Sns/Img/<bucket>/<30hex>
    <account>/cache/<YYYY-MM>/Sns/Video/<bucket>/<...>.mp4
    <account>/business/sns/bkg/<bucket>/<...>          # 朋友圈封面

这些文件不是聊天附件，也不在 message_*.db 里；旧版媒体快照只扫了 msg/ 附件，
所以朋友圈图片全被误判为“未包含”。本模块只读扫描 cache/**/Sns 与 business/sns，
用现有图片密钥解密 Sns/Img 的 V2 容器（`_ImageCrypto`），复制 Sns/Video 与封面，
并输出 `moments/index.json` 供微信还原页的“朋友圈”使用。

注意：微信缓存文件名是不透明 30 位 key，sns.db 没有存“动态→缓存文件”的索引；
因此本模块把缓存图片作为“朋友圈本地缓存图库”完整保留，**不把图片乱配给某条动态**。
动态本身的文字、赞、评论仍由 raw 快照提供。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

try:
    from . import media_snapshot as _MS
except Exception:  # pragma: no cover
    _MS = None

_CACHE_IMG_RE = re.compile(r"^[0-9a-fA-F]{30}$")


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
    """Derive (aes_key, xor_key) from current msg .dat samples; read-only."""
    import image_decrypt as ID
    dats = sorted(str(p) for p in (msg_dir / "attach").rglob("*.dat"))
    if not dats:
        return None, None
    dk = ID.derive_image_keys(account_dir.name, dats)
    return dk.get("aes_key"), dk.get("xor_key")


def capture_moments_media(decrypted_dir, out_dir, *, msg_dir=None,
                          aes_key=None, xor_key=None, log=None,
                          include_video=True, include_cover=True) -> dict:
    """Capture local Sns cache images/video/cover into a snapshot dir.

    Writes under ``<out_dir>/moments/`` and returns a manifest dict; does not
    change the chat media index. Safe to call after the media snapshot build.
    """
    log = log or _log_default
    out = Path(out_dir)
    mom = out / "moments"
    cache_out = mom / "cache"
    video_out = mom / "video"
    mom.mkdir(parents=True, exist_ok=True)

    msg = _resolve_msg_dir(out, msg_dir)
    if not msg:
        log("[moments] 未找到 live msg 目录；跳过朋友圈本地缓存扫描")
        return {"schema": "wechat-moments-media/1", "ok": False,
                "error": "msg_dir not found", "cache_images": [], "videos": []}
    account_dir = msg.parent
    cache_root = account_dir / "cache"
    sources = []
    for p in sorted(cache_root.glob("*/Sns/Img/*/*")):
        if p.is_file() and _CACHE_IMG_RE.match(p.name):
            sources.append(p)
    log(f"[moments] Sns/Img 缓存 {len(sources)} 张；Sns 视频目录…")

    if not aes_key or xor_key is None:
        try:
            aes_key, xor_key = _derive_keys(account_dir, msg)
        except Exception as e:  # noqa: BLE001
            log(f"[moments] 未能派生图片密钥: {type(e).__name__}: {e}")
    if not aes_key:
        return {"schema": "wechat-moments-media/1", "ok": False,
                "error": "image key unavailable", "cache_images": [], "videos": []}
    if _MS is None:
        return {"schema": "wechat-moments-media/1", "ok": False,
                "error": "media_snapshot module unavailable", "cache_images": [], "videos": []}
    crypto = _MS._ImageCrypto(aes_key, xor_key)

    items = []
    failed = []
    t = time.time()
    cache_out.mkdir(parents=True, exist_ok=True)
    for i, p in enumerate(sources, 1):
        if i % 50 == 0:
            log(f"[moments] 图片解密 {i}/{len(sources)}…")
        try:
            r = crypto.decrypt(p.read_bytes())
        except Exception as e:  # noqa: BLE001
            failed.append({"source": str(p.relative_to(account_dir)).replace("\\", "/"),
                           "reason": f"{type(e).__name__}: {e}"})
            continue
        if not r.get("ok"):
            failed.append({"source": str(p.relative_to(account_dir)).replace("\\", "/"),
                           "reason": r.get("error") or "decrypt failed"})
            continue
        plain = r["plain"]
        fmt = r.get("fmt") or "jpg"
        ext = {"jpeg": "jpg", "jpg": "jpg", "png": "png", "gif": "gif",
               "webp": "webp", "bmp": "bmp"}.get(fmt, "jpg")
        dst = cache_out / f"{p.name}.{ext}"
        dst.write_bytes(plain)
        items.append({
            "key": p.name,
            "rel": f"moments/cache/{p.name}.{ext}",
            "format": ext,
            "width": r.get("width"),
            "height": r.get("height"),
            "bytes": len(plain),
            "sha256": hashlib.sha256(plain).hexdigest(),
            "source_rel": str(p.relative_to(account_dir)).replace("\\", "/"),
            "month": p.relative_to(cache_root).parts[0],
            "method": r.get("method"),
        })
    log(f"[moments] 图片完成：{len(items)}/{len(sources)}，失败 {len(failed)}，"
        f"{round((time.time()-t), 1)}s")

    videos = []
    if include_video:
        video_out.mkdir(parents=True, exist_ok=True)
        for p in sorted(cache_root.glob("*/Sns/Video/*/*")):
            if not p.is_file() or p.suffix.lower() not in (".mp4", ".mov"):
                continue
            dst = video_out / p.name
            shutil.copy2(p, dst)
            videos.append({
                "key": p.stem, "rel": f"moments/video/{p.name}",
                "bytes": p.stat().st_size, "sha256": _sha256_file(p),
                "source_rel": str(p.relative_to(account_dir)).replace("\\", "/"),
            })
        log(f"[moments] 缓存视频 {len(videos)} 个")

    cover = None
    if include_cover:
        srcs = []
        for p in sorted((account_dir / "business" / "sns").rglob("*")):
            if p.is_file():
                try:
                    head = p.open("rb").read(4)
                except OSError:
                    continue
                if head[:3] == b"\xff\xd8\xff":
                    srcs.append(p)
        if srcs:
            p = srcs[0]
            dst = mom / "cover.jpg"
            shutil.copy2(p, dst)
            cover = {"rel": "moments/cover.jpg", "bytes": p.stat().st_size,
                     "sha256": _sha256_file(p),
                     "source_rel": str(p.relative_to(account_dir)).replace("\\", "/")}
            log("[moments] 封面 1 张")

    manifest = {
        "schema": "wechat-moments-media/1",
        "schema_version": 1,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ok": True,
        "account_dir_name": account_dir.name,
        "source": {
            "sns_cache_root": str(cache_root),
            "sns_cache_root_read_only": True,
            "note": "Sns cache filenames are opaque; images are preserved as a "
                    "gallery (no feed mapping is available in sns.db).",
        },
        "counts": {
            "cache_images": len(items), "cache_image_failed": len(failed),
            "cache_image_bytes": sum(x["bytes"] for x in items),
            "videos": len(videos), "cover": 1 if cover else 0,
        },
        "cache_images": items,
        "failed": failed[:100],
        "videos": videos,
        "cover": cover,
        "notes": [
            "朋友圈时间线的文字/赞/评论来自 sns.db；这里保存本机 Sns 缓存里的图片/视频/封面。",
            "微信没有在 sns.db 中保存动态与缓存文件名的映射；本模块不猜测图片属于哪条动态。",
            "缓存文件名是 30 位不透明 key；解密后按原文件名保存，保留来源相对路径便于复核。",
        ],
    }
    (mom / "index.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    return manifest


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--decrypted-dir", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--msg-dir", default="")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)
    r = capture_moments_media(a.decrypted_dir, a.out_dir, msg_dir=a.msg_dir or None,
                              log=(lambda *x: None) if a.quiet else None)
    if a.quiet:
        print(json.dumps(r.get("counts"), ensure_ascii=False))
    print("moments_media_ok", r.get("ok"))
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
