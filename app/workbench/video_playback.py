# -*- coding: utf-8 -*-
"""Playable copies for chat video messages (derived, never mutates sources).

WeChat/PC caches many videos as HEVC (H.265) MP4. Edge/Chromium on Windows often
loads the metadata/duration but cannot decode the picture, so the user sees a
player with no video and can't save it either.  This module keeps the original
MP4 untouched and writes an H.264/AAC MP4 beside it:

    <snapshot>/media/videos_h264/<md5>.mp4
    <snapshot>/video_playback.json     (md5 -> relative playback path)

restore_build copies only referenced playback copies into the restore runtime.
If ffmpeg is unavailable, the original videos remain in the snapshot; the UI
falls back to showing the original (and tells the user it may be HEVC).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path


SCHEMA = "wechat-video-playback/1"
OUT_DIR_REL = "media/videos_h264"


def find_ffmpeg() -> str | None:
    env = os.environ.get("FFMPEG") or os.environ.get("FFMPEG_BINARY")
    if env and Path(env).is_file():
        return str(Path(env))
    p = shutil.which("ffmpeg")
    if p:
        return p
    for cand in (
        r"C:\ffmpeg\bin\ffmpeg.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Links\ffmpeg.exe"),
    ):
        if Path(cand).is_file():
            return cand
    return None


def _probe_vcodec(ffmpeg: str, path: Path) -> str:
    """Return video codec name (e.g. h264/hevc) or '' if probing fails."""
    ffprobe = Path(ffmpeg).with_name("ffprobe.exe")
    if not ffprobe.is_file():
        alt = shutil.which("ffprobe")
        if alt:
            ffprobe = Path(alt)
        else:
            return ""
    try:
        cp = subprocess.run(
            [str(ffprobe), "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=30,
        )
        return (cp.stdout or "").strip().splitlines()[0].strip().lower() if cp.stdout else ""
    except Exception:  # noqa: BLE001
        return ""


def _transcode(ffmpeg: str, src: Path, dst: Path, timeout: int = 300) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmpname = tempfile.mkstemp(prefix="vplay_", suffix=".mp4", dir=str(dst.parent))
    os.close(fd)
    try:
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-nostdin",
            "-i", str(src),
            "-map", "0:v:0", "-map", "0:a?",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
            "-pix_fmt", "yuv420p",
            "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
            "-c:a", "aac", "-b:a", "96k",
            "-movflags", "+faststart",
            str(tmpname),
        ]
        cp = subprocess.run(cmd, capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=timeout)
        if cp.returncode != 0 or not Path(tmpname).is_file() or Path(tmpname).stat().st_size <= 0:
            raise RuntimeError((cp.stderr or cp.stdout or "ffmpeg failed")[:400])
        os.replace(tmpname, dst)
    finally:
        try:
            if Path(tmpname).exists():
                Path(tmpname).unlink()
        except OSError:
            pass


def build_video_playback(snapshot_dir, *, workers: int = 3, force: bool = False,
                         log=None, ffmpeg: str | None = None) -> dict:
    """Create H.264 playback copies for all available video items in a snapshot."""
    log = log or (lambda *a: None)
    root = Path(snapshot_dir)
    idx_path = root / "media" / "index.json"
    out_path = root / "video_playback.json"
    if not idx_path.is_file():
        return {"ok": False, "error": "media/index.json missing", "counts": {}}
    try:
        idx = json.loads(idx_path.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"index: {e}", "counts": {}}

    src_items: dict[str, dict] = {}
    for v in (idx.get("items") or {}).values():
        if not isinstance(v, dict):
            continue
        if v.get("kind") == "video" and v.get("role") == "video" and v.get("state") == "avail":
            md5 = str(v.get("md5") or "")
            rel = str(v.get("rel") or "")
            if md5 and rel and (root / rel).is_file():
                src_items[md5] = v
    if not src_items:
        payload = {"schema": SCHEMA, "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "ok": True, "engine": "ffmpeg libx264", "counts": {"total": 0}}
        out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        return payload

    ffmpeg = ffmpeg or find_ffmpeg()
    if not ffmpeg:
        payload = {
            "schema": SCHEMA, "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "ok": False, "error": "ffmpeg_not_found",
            "counts": {"total": len(src_items), "ok": 0, "failed": len(src_items)},
            "items": {},
        }
        out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        log("[video-play] ffmpeg 未找到，跳过可播放副本转码（保留原始 HEVC MP4）")
        return payload

    old = {}
    if out_path.is_file():
        try:
            old = json.loads(out_path.read_text(encoding="utf-8")).get("items") or {}
        except Exception:  # noqa: BLE001
            old = {}

    log(f"[video-play] 检查 {len(src_items)} 个可用视频（ffmpeg={ffmpeg}，workers={workers}）…")
    t0 = time.time()
    items: dict[str, dict] = {}
    todo: list[tuple[str, dict]] = []

    for md5, v in src_items.items():
        src_rel = str(v.get("rel"))
        src = root / src_rel
        out_rel = f"{OUT_DIR_REL}/{md5}.mp4"
        out = root / out_rel
        prev = old.get(md5) or {}
        if (not force and prev.get("state") in ("direct", "transcoded")
                and (prev.get("rel") == src_rel or (prev.get("rel") == out_rel and out.is_file()))
                and (prev.get("source_size") in (None, v.get("size")))):
            items[md5] = prev
            continue
        todo.append((md5, v))

    def _one(md5: str, v: dict) -> tuple[str, dict]:
        src_rel = str(v.get("rel"))
        src = root / src_rel
        out_rel = f"{OUT_DIR_REL}/{md5}.mp4"
        out = root / out_rel
        base = {"md5": md5, "source_rel": src_rel, "source_size": v.get("size")}
        try:
            codec = _probe_vcodec(ffmpeg, src)
            if codec == "h264":
                return md5, {**base, "state": "direct", "rel": src_rel,
                             "codec": "h264", "note": "原文件已是 H.264，可直接播放"}
            _transcode(ffmpeg, src, out)
            return md5, {**base, "state": "transcoded", "rel": out_rel,
                         "codec": "h264", "source_codec": codec or "unknown",
                         "size": out.stat().st_size,
                         "note": "由原始 MP4 派生的 H.264/AAC 可播放副本；原始文件未改动"}
        except Exception as e:  # noqa: BLE001
            return md5, {**base, "state": "error", "rel": "",
                         "error": f"{type(e).__name__}: {e}"}

    if todo:
        max_workers = max(1, min(int(workers or 3), len(todo)))
        done = 0
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            futs = [ex.submit(_one, md5, v) for md5, v in todo]
            for fut in as_completed(futs):
                md5, rec = fut.result()
                items[md5] = rec
                done += 1
                if done % 10 == 0 or done == len(todo):
                    okn = sum(1 for r in items.values() if r.get("state") in ("direct", "transcoded"))
                    log(f"[video-play] {done}/{len(todo)} 已处理；可用 {okn}/{len(src_items)} ({round(time.time()-t0,1)}s)")

    counts = {
        "total": len(src_items),
        "ok": sum(1 for r in items.values() if r.get("state") in ("direct", "transcoded")),
        "direct": sum(1 for r in items.values() if r.get("state") == "direct"),
        "transcoded": sum(1 for r in items.values() if r.get("state") == "transcoded"),
        "failed": sum(1 for r in items.values() if r.get("state") not in ("direct", "transcoded")),
    }
    payload = {
        "schema": SCHEMA,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ok": counts["failed"] == 0,
        "engine": "ffmpeg libx264 veryfast crf26 + AAC 96k（派生物，不改原始）",
        "disclaimer": "播放副本为派生转码文件；原始视频仍是媒体快照中的 HEVC/H.264 文件。",
        "counts": counts,
        "items": items,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"[video-play] 完成：{counts}；{out_path}")
    return payload


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="为媒体快照中的视频生成 H.264 可播放副本")
    ap.add_argument("--snapshot-dir", required=True)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    r = build_video_playback(a.snapshot_dir, workers=a.workers, force=a.force,
                             log=lambda *x: print(*x, flush=True))
    print(json.dumps(r.get("counts"), ensure_ascii=False))
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
