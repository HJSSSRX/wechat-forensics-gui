# -*- coding: utf-8 -*-
"""微信媒体快照（M1）：只读构建“提取时”的媒体副本 + 消息→媒体 manifest。

目标
----
把当前已解密库里的媒体消息引用（图片 3 / 语音 34 / 视频 43 / 表情 47 / 文件 49-6）
与 live 微信 ``msg`` 目录、``media_0.db``、``head_image.db``、表情缓存对应起来，
把**可显示的媒体副本**落盘为自包含目录（供后续“微信还原包”直接接入），
并输出一份可复查的 ``media/index.json``：

- 图片：V2 ``.dat`` → AES + 单字节 XOR 解密。优先保存 ``_t`` 缩略图；原图若是
  jpg/png 等可显示格式则另存；wxgf 原图用 ffmpeg 转首帧 JPEG（记 ``transcoded``），
  并保留原图可显示格式的判定；失败记 ``error``（不冒充有图）。
- 语音：``media_0.db`` → ``pysilk``（SILK_V3）或 Ogg/ffmpeg（``#!OPUS_RAW_V1``）→ WAV。
- 视频：``msg/video`` 的 mp4（去 ``_raw`` 后缀匹配）+ 缩略图；缺 mp4 记 ``partial``。
- 文件：按 pid/XML title 文件名匹配 ``msg/file``，以 ``<fileId>__<safeName>`` 落盘。
- 表情：``cache/**/Emoticon`` / ``business/emoticon`` 的 AES-128-CBC（key=IV）解密；
  wxgf 表情转首帧 JPEG，原始 wxgf 另存 ``emoji/raw``。
- 头像：``head_image.db`` 全部导出。

设计要点
--------
* **只读**：所有 SQLite 用 ``mode=ro&immutable=1``；不写 decrypted/reports/msg 源。
* **一致性快照**：先做一次 msg 目录清点；单文件读取/复制前后比较 (size, mtime_ns)，
  变化则重试；哈希在副本写入过程中计算（sha256 属于快照副本，不是 live 源）。
* **不误报删除**：``missing``/``error`` 只表示“本次离线快照未包含/未读出”，
  **不代表对方删除、过期或服务器没有**。索引里有明确 reason 码。
* **键设计**：``message_key = "<session_username>|<local_id>"``。
  ``local_id`` 只在会话内唯一，必须带 session；同一 md5 的媒体只存一份，
  ``by_md5`` 供 md5→item 查，``by_message`` 供消息→媒体查。
* **状态**：``avail`` / ``partial``（视频仅有缩略图）/ ``missing`` / ``error`` /
  ``unsupported``（有源但当前不做转换，如禁用 wxgf 转码）。

API
---
``build_media_snapshot(decrypted_dir, report_dir=None, out_dir=None, *, msg_dir=None,
                       cutoff=None, sample=None, ...) -> dict``

CLI
---
``python app/workbench/media_snapshot.py --decrypted-dir ... --report-dir ... \
       --msg-dir ... --out-dir ... [--sample N] [--overwrite]``
``python app/workbench/media_snapshot.py --verify-only --out-dir ...``
"""
from __future__ import annotations

import argparse
import collections
import concurrent.futures
import glob
import hashlib
import html as _html
import io
import json
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import wave
from datetime import datetime, timedelta, timezone

# ---------------------------------------------------------------------------
# 常量 / 路径
# ---------------------------------------------------------------------------
SCHEMA = "wechat-media-snapshot/1"
SUMMARY_SCHEMA = "wechat-media-snapshot-summary/1"
TOOL_VERSION = "1.0.0"
STATE_ORDER = ("avail", "partial", "missing", "error", "unsupported")

TZ = timezone(timedelta(hours=8))
_HERE = os.path.dirname(os.path.abspath(__file__))
GUI_ROOT = os.path.dirname(os.path.dirname(_HERE))
PROJECT_ROOT = os.path.dirname(GUI_ROOT)
for _p in (GUI_ROOT, os.path.join(GUI_ROOT, "wechat")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

MASK32 = 0xFFFFFFFF
TYPE_IMAGE = 3
TYPE_VOICE = 34
TYPE_VIDEO = 43
TYPE_EMOJI = 47
TYPE_APPMSG = 49
SUBTYPE_FILE = 6
LOCAL_TYPE_FILE = (SUBTYPE_FILE << 32) | TYPE_APPMSG   # 25769803825

# resource 类型码（经验证/对照 audit §2.4；仅作为“最后已知状态”参考）
RES_IMAGE_ORIG = 131073
RES_IMAGE_THUMB = 262145
RES_VIDEO = 131074
RES_VIDEO_THUMB = 196610

_MD5_B = re.compile(rb"[0-9a-fA-F]{32}")
_MD5_S = re.compile(r"[0-9a-fA-F]{32}")


def _now():
    return datetime.now(TZ)


def _now_iso():
    return _now().isoformat(timespec="seconds")


def _norm(p):
    return os.path.abspath(os.path.normpath(os.path.expanduser(p)))


def default_out_dir():
    return os.path.join(PROJECT_ROOT, "工作台", "测试数据", "media_snapshot_m1")


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------
def _ro_connect(path):
    """只读 + immutable 打开 SQLite（不建 -wal/-shm，不写源库）。"""
    from urllib.parse import quote
    uri = "file:" + quote(os.path.abspath(path).replace("\\", "/"), safe="/:") + "?mode=ro&immutable=1"
    return sqlite3.connect(uri, uri=True)


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(4 * 1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def _clean_filename(s):
    """与 analyze.wechat_adapter._clean_filename 一致：去内部前缀/去重尾/尾控制符。"""
    s = re.sub(r"[\x00-\x1f]+$", "", s or "").strip()
    s = re.sub(r"^[0-9a-f]{8,}_\d+_m_\d+", "", s)
    s = re.sub(r"(?:[\s\^]|\(\d+\))+(?=\.[A-Za-z0-9]{1,6}$)", "", s)
    return s.strip()


_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "COM5",
                 "COM6", "COM7", "COM8", "COM9", "LPT1", "LPT2", "LPT3", "LPT4",
                 "LPT5", "LPT6", "LPT7", "LPT8", "LPT9"}


def _safe_filename(name, max_len=100):
    """Windows 安全文件名：清洗原名 → 替换非法字符 → 去尾点/空格 → 防保留名/超长。"""
    s = _html.unescape(name or "")
    s = _clean_filename(s)
    s = re.sub(r"[\x00-\x1f\x7f]", "", s)
    s = re.sub(r'[<>:"/\\|?*]', "_", s)
    s = re.sub(r"\s+", " ", s).strip().rstrip(" .")
    if not s:
        s = "file"
    stem, ext = os.path.splitext(s)
    if not stem:
        stem, ext = s, ""
    if stem.upper() in _WIN_RESERVED:
        stem = "_" + stem
    max_stem = max(1, max_len - len(ext))
    if len(stem) > max_stem:
        stem = stem[:max_stem].rstrip(" .")
    out = stem + ext
    return out or "file"


def _safe_username(username):
    s = re.sub(r"[^A-Za-z0-9_.@-]", "_", username or "")
    s = s.strip(". ") or "user"
    if len(s) > 80:
        s = s[:70] + "_" + hashlib.sha1(username.encode("utf-8", "replace")).hexdigest()[:8]
    return s


def _magic_format(buf):
    """按文件头识别格式（媒体/容器）。"""
    if not buf:
        return "bin"
    if buf[:3] == b"\xff\xd8\xff":
        return "jpg"
    if buf[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if buf[:4] == b"GIF8":
        return "gif"
    if buf[:4] == b"RIFF" and len(buf) >= 12 and buf[8:12] == b"WEBP":
        return "webp"
    if buf[:2] == b"BM":
        return "bmp"
    if buf[:4] == b"wxgf":
        return "wxgf"
    if buf[:14] == b"#!OPUS_RAW_V1" or b"#!OPUS_RAW_V1" in buf[:24]:
        return "opus_raw_v1"
    if b"#!SILK_V3" in buf[:24]:
        return "silk_v3"
    if b"#!AMR" in buf[:24]:
        return "amr"
    return "bin"


# ---- Qt 图像校验（有 PySide6 时使用；无则退回结构校验） ----
_QT = None          # None=未探测, False=不可用, 模块=可用
_QT_PREV_HANDLER = None


def _qt():
    global _QT
    if _QT is None:
        try:
            from PySide6.QtGui import QImage  # noqa: F401
            _QT = True
        except Exception:  # noqa: BLE001
            _QT = False
    return _QT


def _qt_quiet_begin():
    """安装静默 Qt 消息处理器，避免逐张探测错误 key 时刷屏；结束时用 _qt_quiet_end 恢复。"""
    global _QT_PREV_HANDLER
    if not _qt() or _QT_PREV_HANDLER is not None:
        return
    try:
        from PySide6.QtCore import qInstallMessageHandler
        _QT_PREV_HANDLER = qInstallMessageHandler(lambda *a: None)
    except Exception:  # noqa: BLE001
        _QT_PREV_HANDLER = None


def _qt_quiet_end():
    global _QT_PREV_HANDLER
    if _QT_PREV_HANDLER is None:
        return
    try:
        from PySide6.QtCore import qInstallMessageHandler
        qInstallMessageHandler(_QT_PREV_HANDLER)
    except Exception:  # noqa: BLE001
        pass
    _QT_PREV_HANDLER = None


_C_STDERR = {"saved": None, "devnull": None, "active": False}


def _c_stderr_begin():
    """临时把 C 层 stderr 指到 NUL（Qt/libpng 的 C 日志不走 qInstallMessageHandler）。"""
    if _C_STDERR["active"]:
        return
    try:
        fd = os.open(os.devnull, os.O_WRONLY)
        saved = os.dup(2)
        os.dup2(fd, 2)
        _C_STDERR.update({"saved": saved, "devnull": fd, "active": True})
    except OSError:
        try:
            os.close(fd)
        except Exception:  # noqa: BLE001
            pass


def _c_stderr_end():
    if not _C_STDERR["active"]:
        return
    try:
        os.dup2(_C_STDERR["saved"], 2)
    except OSError:
        pass
    for k in ("saved", "devnull"):
        try:
            os.close(_C_STDERR[k])
        except Exception:  # noqa: BLE001
            pass
        _C_STDERR[k] = None
    _C_STDERR["active"] = False


def _struct_dims(buf, fmt):
    """不依赖 Qt 的结构化尺寸解析（fail-open，无尺寸时返回 None）。"""
    try:
        if fmt == "png" and len(buf) >= 24 and buf[12:16] == b"IHDR":
            return struct.unpack(">II", buf[16:24])
        if fmt == "gif" and len(buf) >= 10:
            return struct.unpack("<HH", buf[6:10])
        if fmt == "jpg":
            i = 2
            n = len(buf)
            while i + 9 < n:
                if buf[i] != 0xFF:
                    i += 1
                    continue
                m = buf[i + 1]
                if m in (0xD8, 0xD9, 0x01) or 0xD0 <= m <= 0xD7:
                    i += 2
                    continue
                if i + 4 > n:
                    break
                seg = int.from_bytes(buf[i + 2:i + 4], "big")
                if seg < 2:
                    break
                if m in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    if i + 9 <= n:
                        h, w = struct.unpack(">HH", buf[i + 5:i + 9])
                        return w, h
                    break
                i += 2 + seg
            return None
        if fmt == "bmp" and len(buf) >= 26:
            w, h = struct.unpack("<ii", buf[18:26])
            return abs(w), abs(h)
        if fmt == "webp" and len(buf) >= 30:
            chunk = buf[12:16]
            if chunk == b"VP8X":
                w = 1 + int.from_bytes(buf[24:27], "little")
                h = 1 + int.from_bytes(buf[27:30], "little")
                return w, h
            if chunk == b"VP8 ":
                return struct.unpack("<HH", buf[26:30])
    except Exception:  # noqa: BLE001
        return None
    return None


def _probe_image(buf, fmt=None):
    """尝试真正解码图片；返回 (ok, width, height, method)。

    ok=True 才算可显示。Qt 可用时用 QImage.loadFromData 做完整解码（带尺寸）；
    Qt 不可用时退回头部/结构校验（不虚报失败）。
    """
    if not buf:
        return False, None, None, "empty"
    fmt = fmt or _magic_format(buf)
    if fmt not in ("jpg", "png", "gif", "webp", "bmp"):
        return False, None, None, "unsupported_format"
    if _qt():
        try:
            from PySide6.QtGui import QImage
            q = QImage()
            if q.loadFromData(buf) and q.width() > 0 and q.height() > 0:
                return True, int(q.width()), int(q.height()), "qt"
            return False, None, None, "qt_decode_failed"
        except Exception:  # noqa: BLE001
            return False, None, None, "qt_exception"
    # 无 Qt：按格式做必要结构校验
    if fmt == "jpg":
        ok = buf[:3] == b"\xff\xd8\xff" and _struct_dims(buf, "jpg") is not None
    elif fmt == "png":
        ok = buf[:8] == b"\x89PNG\r\n\x1a\n" and buf.rstrip(b"\x00")[-8:] == b"IEND\xaeB`\x82"
    elif fmt == "gif":
        ok = buf[:4] == b"GIF8" and buf.rstrip(b"\x00")[-1:] == b";"
    elif fmt == "webp":
        ok = buf[:4] == b"RIFF" and len(buf) >= 12 and buf[8:12] == b"WEBP"
    else:
        ok = buf[:2] == b"BM"
    d = _struct_dims(buf, fmt) if ok else None
    return bool(ok), (d[0] if d else None), (d[1] if d else None), "struct"


def _zstd_decompress(data, max_size=16_000_000):
    if not isinstance(data, (bytes, bytearray)) or len(data) < 8:
        return None
    if bytes(data[:4]) != b"\x28\xb5\x2f\xfd":
        return None
    try:
        import zstandard as zstd
        d = zstd.ZstdDecompressor()
        try:
            return d.decompress(bytes(data), max_output_size=max_size)
        except Exception:
            # 流式解压（frame 无 content size 时）
            out = io.BytesIO()
            r = d.stream_reader(io.BytesIO(bytes(data)))
            while True:
                b = r.read(1 << 16)
                if not b:
                    break
                out.write(b)
                if out.tell() > max_size:
                    break
            return out.getvalue()
    except Exception:  # noqa: BLE001
        return None


def _content_text(mc):
    """message_content → 可读文本（zstd 解压后 utf-8；失败退回原文）。"""
    if mc is None:
        return ""
    if isinstance(mc, str):
        return mc
    b = bytes(mc)
    dec = _zstd_decompress(b)
    if dec is not None:
        b = dec
    return b.decode("utf-8", "replace")


# ---- 与 wechat/media_export.py 对齐的 protobuf 文件名解析 ----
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


def _filename_from_pid(pid):
    """与 media_export._filename_from_pid 一致：packed_info_data 字段 7→1→2 的文件名。"""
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
                            except Exception:  # noqa: BLE001
                                s = None
                            if s and "." in s and len(s) <= 200:
                                return s
    return None


def _md5s_from_pid(pid):
    if not isinstance(pid, (bytes, bytearray)):
        return []
    out = []
    for m in _MD5_B.finditer(pid):
        s = m.group(0).decode("ascii").lower()
        if s not in out:
            out.append(s)
    return out


def _strip_voice_prefix(voice_data):
    if b"#!SILK_V3" in voice_data[:24]:
        return voice_data[voice_data.index(b"#!SILK_V3"):]
    if b"#!AMR" in voice_data[:24]:
        return voice_data[voice_data.index(b"#!AMR"):]
    if b"#!OPUS_RAW_V1" in voice_data[:24]:
        return voice_data[voice_data.index(b"#!OPUS_RAW_V1"):]
    return voice_data


def _dedupe(seq):
    out = []
    seen = set()
    for x in seq:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


def _sample_evenly(seq, n):
    """从有序序列中均匀取 n 条（小样尽量覆盖整个时间范围/各路径）。"""
    seq = list(seq)
    if n is None or n <= 0 or len(seq) <= n:
        return seq
    step = len(seq) / float(n)
    return [seq[min(len(seq) - 1, int(i * step))] for i in range(n)]


# ---------------------------------------------------------------------------
# OPUS_RAW_V1 → Ogg → ffmpeg → WAV（仅 1 条样本用到；不依赖 libopus dll）
# ---------------------------------------------------------------------------
def _parse_opus_raw_v1(payload):
    """解析 ``#!OPUS_RAW_V1`` 帧；返回 (frames, layout)。样本实测 off=14 (<H) 可解。"""
    if payload.startswith(b"#!"):
        payload = payload[2:]
    if not payload.startswith(b"OPUS_RAW_V1"):
        return None, None
    for offset in range(10, 24):
        for fmt, width in (("<H", 2), ("<I", 4), (">I", 4), (">H", 2)):
            pos = offset
            frames = []
            ok = True
            while pos < len(payload):
                if pos + width > len(payload):
                    ok = False
                    break
                n = struct.unpack_from(fmt, payload, pos)[0]
                pos += width
                if n <= 0 or n > 4096 or pos + n > len(payload):
                    ok = False
                    break
                frames.append(payload[pos:pos + n])
                pos += n
            if ok and frames and pos == len(payload):
                return frames, f"{fmt}@{offset}"
    return None, None


def _ogg_crc(data):
    crc = 0
    for b in data:
        crc ^= b << 24
        for _ in range(8):
            crc = ((crc << 1) ^ 0x04C11DB7) & 0xFFFFFFFF if (crc & 0x80000000) else ((crc << 1) & 0xFFFFFFFF)
    return crc


def _ogg_page(serial, seq, granule, packets, bos=False, eos=False):
    segs = bytearray()
    data = bytearray()
    for p in packets:
        n = len(p)
        while n >= 255:
            segs.append(255)
            n -= 255
        segs.append(n)
        data += p
    hdr = bytearray(b"OggS")
    hdr.append(0)
    hdr.append((0x02 if bos else 0) | (0x04 if eos else 0))
    hdr += struct.pack("<q", granule)
    hdr += struct.pack("<I", serial)
    hdr += struct.pack("<I", seq)
    hdr += b"\x00\x00\x00\x00"
    hdr.append(len(segs))
    hdr += segs
    page = bytearray(hdr) + data
    page[22:26] = struct.pack("<I", _ogg_crc(page))
    return bytes(page)


def _opus_toc_ms(pkt):
    if not pkt:
        return 20.0
    toc = pkt[0]
    config = toc >> 3
    code = toc & 3
    table = [10, 20, 40, 60, 10, 20, 40, 60, 10, 20, 40, 60, 10, 20, 10, 20,
             2.5, 5, 10, 20, 2.5, 5, 10, 20, 2.5, 5, 10, 20, 2.5, 5, 10, 20]
    base = table[config] if config < len(table) else 20
    nframes = 1 if code == 0 else 2
    return float(base) * nframes


def _make_ogg_opus(frames, rate=48000):
    serial = 0x12345678
    pages = []
    head = b"OpusHead" + struct.pack("<BBHIhB", 1, 1, 0, rate, 0, 0)
    pages.append(_ogg_page(serial, 0, 0, [head], bos=True))
    vendor = b"wechat-media-snapshot"
    tags = b"OpusTags" + struct.pack("<I", len(vendor)) + vendor + struct.pack("<I", 0)
    pages.append(_ogg_page(serial, 1, 0, [tags]))
    seq = 2
    gran = 0
    for i, f in enumerate(frames):
        gran += int(_opus_toc_ms(f) * rate / 1000.0)
        pages.append(_ogg_page(serial, seq, gran, [f], eos=(i == len(frames) - 1)))
        seq += 1
    return b"".join(pages), gran / float(rate)


def _ffmpeg_path():
    env = os.environ.get("FFMPEG") or os.environ.get("FFMPEG_BINARY")
    if env and os.path.isfile(env):
        return env
    p = shutil.which("ffmpeg")
    if p:
        return p
    for cand in (r"C:\ffmpeg\bin\ffmpeg.exe",
                 os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Links\ffmpeg.exe")):
        if os.path.isfile(cand):
            return cand
    return None


def _run_ffmpeg(args, timeout=120):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _silk_to_wav_bytes(blob):
    import pysilk
    raw = _strip_voice_prefix(blob)
    buf = io.BytesIO()
    pysilk.decode(io.BytesIO(raw), buf, 24000)
    pcm = buf.getvalue()
    if not pcm:
        raise ValueError("pysilk returned empty PCM")
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(pcm)
    return out.getvalue()


def _opus_to_wav_bytes(blob, ffmpeg, tmpdir):
    frames, layout = _parse_opus_raw_v1(bytes(blob))
    if not frames:
        raise ValueError("OPUS_RAW_V1 frame parse failed")
    ogg, dur = _make_ogg_opus(frames)
    os.makedirs(tmpdir, exist_ok=True)
    tag = hashlib.sha1(bytes(blob)).hexdigest()[:10]
    op = os.path.join(tmpdir, f"voice_{tag}.ogg")
    wp = os.path.join(tmpdir, f"voice_{tag}.wav")
    with open(op, "wb") as f:
        f.write(ogg)
    r = _run_ffmpeg([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", op,
                     "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", wp], timeout=120)
    if r.returncode != 0 or not os.path.isfile(wp) or os.path.getsize(wp) <= 44:
        raise ValueError("ffmpeg opus decode failed: " + (r.stderr or "")[:160])
    with open(wp, "rb") as f:
        return f.read(), layout, dur


def _wav_info(wav_bytes):
    with wave.open(io.BytesIO(wav_bytes), "rb") as w:
        nch, sw, rate, nframes = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
    return {"channels": nch, "sample_width": sw, "sample_rate": rate,
            "frames": nframes, "duration_ms": int(round(nframes * 1000.0 / rate)) if rate else 0}


# ---------------------------------------------------------------------------
# 只读扫描：消息 / resource / attach / video / file / emoji cache / avatar DB
# ---------------------------------------------------------------------------
def _read_report_meta(report_dir):
    """从 report_dir/analysis.db 读 meta（owner/msg_count 等）；只读，失败返回 {}。"""
    if not report_dir:
        return {}
    p = os.path.join(report_dir, "analysis.db")
    if not os.path.isfile(p):
        return {}
    try:
        c = _ro_connect(p)
        try:
            return {str(k): v for k, v in c.execute("SELECT key, value FROM meta")}
        finally:
            c.close()
    except Exception:  # noqa: BLE001
        return {}


def _load_media_messages(decrypted_dir, cutoff, log):
    """读 raw message_*.db 的 Msg_* 表，收集 5 类媒体消息（只取必要列/相关行）。"""
    msg_root = os.path.join(decrypted_dir, "message")
    dbs = sorted(p for p in glob.glob(os.path.join(msg_root, "message_*.db"))
                 if re.fullmatch(r"message_\d+\.db", os.path.basename(p)))
    if not dbs:
        raise FileNotFoundError(f"没有找到 message_*.db：{msg_root}")
    all_users = set()
    for db in dbs:
        try:
            c = _ro_connect(db)
            try:
                for (u,) in c.execute("SELECT user_name FROM Name2Id"):
                    if u:
                        all_users.add(u)
            finally:
                c.close()
        except sqlite3.Error:
            pass
    hash2user = {hashlib.md5(u.encode("utf-8")).hexdigest(): u for u in all_users}

    buckets = {"image": [], "voice": [], "video": [], "file": [], "emoji": []}
    seen_keys = set()
    duplicate_keys = 0
    total_rows = 0
    cutoff_excluded = 0
    where = ("((local_type & 4294967295) IN (3,34,43,47)) OR "
             "((local_type & 4294967295)=49 AND ((local_type >> 32)=6))")

    for db in dbs:
        c = _ro_connect(db)
        id_map = {}
        try:
            try:
                id_map = {rid: u for rid, u in c.execute("SELECT rowid, user_name FROM Name2Id")}
            except sqlite3.Error:
                id_map = {}
            tables = [t[0] for t in c.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%'")]
            for t in tables:
                session = hash2user.get(t[4:], None)
                if session is None:
                    # 该库 Name2Id 里可能有 username（message_0 已有 632 个）；再兜底用 hash
                    session = id_map.get(t[4:], None) or hash2user.get(t[4:]) or t[4:]
                try:
                    total_rows += int(c.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0])
                except sqlite3.Error:
                    pass
                try:
                    rows = c.execute(
                        f'SELECT local_id, real_sender_id, local_type, create_time, sort_seq, '
                        f'message_content, packed_info_data FROM "{t}" WHERE {where}').fetchall()
                except sqlite3.Error:
                    continue
                for lid, sender_id, lt, ct, sort_seq, mc, pid in rows:
                    typ = int(lt) & MASK32
                    sub = int(lt) >> 32
                    if cutoff is not None and (ct is None or int(ct) > int(cutoff)):
                        cutoff_excluded += 1
                        continue
                    key = f"{session}|{lid}"
                    if key in seen_keys:
                        duplicate_keys += 1
                        continue
                    seen_keys.add(key)
                    base = {"session": session, "local_id": int(lid), "key": key,
                            "create_time": int(ct) if ct is not None else 0,
                            "sort_seq": int(sort_seq) if sort_seq is not None else 0}
                    xml = _content_text(mc)
                    pid_md5s = _md5s_from_pid(pid)
                    xml_md5s = _dedupe([m.group(1).lower() for m in re.finditer(
                        r'\b(?:md5|androidmd5)="([0-9a-fA-F]{32})"', xml)])
                    if typ == TYPE_IMAGE:
                        base.update({"md5_candidates": _dedupe(pid_md5s + xml_md5s),
                                     "pid_md5": pid_md5s[0] if pid_md5s else None,
                                     "xml_md5": xml_md5s[0] if xml_md5s else None})
                        buckets["image"].append(base)
                    elif typ == TYPE_VIDEO:
                        base.update({"md5_candidates": _dedupe(pid_md5s + xml_md5s),
                                     "pid_md5": pid_md5s[0] if pid_md5s else None,
                                     "xml_md5": xml_md5s[0] if xml_md5s else None})
                        buckets["video"].append(base)
                    elif typ == TYPE_VOICE:
                        ms = re.search(r'voicelength="(\d+)"', xml)
                        if not ms:
                            ms = re.search(r'<voicemsg[^>]*length="(\d+)"', xml)
                        base["declared_ms"] = int(ms.group(1)) if ms else None
                        buckets["voice"].append(base)
                    elif typ == TYPE_EMOJI:
                        base.update({"md5_candidates": _dedupe(xml_md5s + pid_md5s),
                                     "md5": (xml_md5s[0] if xml_md5s else (pid_md5s[0] if pid_md5s else None))})
                        buckets["emoji"].append(base)
                    elif typ == TYPE_APPMSG and sub == SUBTYPE_FILE:
                        fn = _filename_from_pid(pid)
                        ttl = re.search(r"<title>(.*?)</title>", xml, re.S)
                        title = _html.unescape(ttl.group(1)).strip() if ttl else None
                        base.update({"file_fn": fn, "file_title": title,
                                     "xml_md5s": xml_md5s})
                        buckets["file"].append(base)
        finally:
            c.close()

    for k, arr in buckets.items():
        arr.sort(key=lambda m: (m["create_time"], m["sort_seq"], m["session"], m["local_id"]))
    return {"buckets": buckets, "total_rows": total_rows,
            "cutoff_excluded": cutoff_excluded, "duplicate_keys": duplicate_keys,
            "users": len(all_users)}


def _load_resources(decrypted_dir):
    """读 message_resource.db：按 (session, local_id) 汇总 resources（只作最后已知状态参考）。"""
    p = os.path.join(decrypted_dir, "message", "message_resource.db")
    if not os.path.isfile(p):
        return {"available": False, "by_key": {}}
    try:
        c = _ro_connect(p)
        try:
            chat = {}
            try:
                chat = {rid: u for rid, u in c.execute("SELECT rowid, user_name FROM ChatName2Id")}
            except sqlite3.Error:
                pass
            info = []
            try:
                info = c.execute("SELECT message_id, chat_id, message_local_type, message_local_id FROM MessageResourceInfo").fetchall()
            except sqlite3.Error:
                pass
            det_by_mid = collections.defaultdict(list)
            try:
                for mid, typ, size, status in c.execute(
                        "SELECT message_id, type, size, status FROM MessageResourceDetail"):
                    det_by_mid[mid].append((int(typ), int(size or 0), int(status or 0)))
            except sqlite3.Error:
                pass
        finally:
            c.close()
    except sqlite3.Error:
        return {"available": False, "by_key": {}}

    by_key = {}
    for mid, cid, ltype, lid in info:
        session = chat.get(cid)
        if not session:
            continue
        key = (session, int(lid))
        rec = by_key.setdefault(key, {"local_type": int(ltype) if ltype is not None else None,
                                       "details": {}})
        for typ, size, status in det_by_mid.get(mid, []):
            d = rec["details"].get(typ)
            if d is None:
                rec["details"][typ] = {"n": 1, "size": size, "status": status}
            else:
                d["n"] += 1
                if size > d["size"]:
                    d["size"] = size
                    d["status"] = status
    return {"available": True, "by_key": by_key, "info_rows": len(info),
            "detail_rows": sum(len(v) for v in det_by_mid.values())}


def _resource_hint(resources, kind, session, local_id):
    """把 resource details 压成给渲染/判定用的 hint（只读参考，不是“真相”）。"""
    rec = resources.get((session, local_id))
    if not rec:
        return None
    d = rec.get("details") or {}
    if kind == "image":
        h = {}
        for name, typ in (("orig", RES_IMAGE_ORIG), ("thumb", RES_IMAGE_THUMB)):
            x = d.get(typ)
            if x:
                h[name + "_status"] = x["status"]
                h[name + "_size"] = x["size"]
        return h or None
    if kind == "video":
        h = {}
        for name, typ in (("video", RES_VIDEO), ("thumb", RES_VIDEO_THUMB)):
            x = d.get(typ)
            if x:
                h[name + "_status"] = x["status"]
                h[name + "_size"] = x["size"]
        return h or None
    if kind == "file":
        sized = [x for x in d.values() if x["size"] > 0]
        if not sized:
            return None
        m = max(sized, key=lambda x: x["size"])
        return {"max_size": m["size"], "status": m["status"]}
    return None


def _scan_msg_tree(msg_dir):
    """清点 live msg 下 attach/video/file：文件数、字节数（用于构建前后一致性观察）。"""
    out = {}
    for sub in ("attach", "video", "file"):
        root = os.path.join(msg_dir, sub)
        n = 0
        size = 0
        if os.path.isdir(root):
            for dp, _dn, fns in os.walk(root):
                for fn in fns:
                    try:
                        st = os.stat(os.path.join(dp, fn))
                        n += 1
                        size += st.st_size
                    except OSError:
                        pass
        out[sub] = {"files": n, "bytes": size}
    return out


def _scan_attach(msg_dir):
    """扫描 attach/**/*.dat → md5 的 t/h/hd/orig 候选；忽略 id_ts_t 缓存名。"""
    root = os.path.join(msg_dir, "attach")
    by_md5 = {}
    stats = {"dat_files": 0, "matched_name": 0, "ignored_name": 0, "ignored_other_ext": 0,
             "bytes": 0}
    if not os.path.isdir(root):
        return by_md5, stats
    pat = re.compile(r"([0-9a-f]{32})(?:_(t|h|hd))?$")
    for dp, _dn, fns in os.walk(root):
        for fn in fns:
            ext = os.path.splitext(fn)[1].lower()
            if ext != ".dat":
                stats["ignored_other_ext"] += 1
                continue
            stats["dat_files"] += 1
            stem = os.path.splitext(fn)[0].lower()
            m = pat.fullmatch(stem)
            if not m:
                stats["ignored_name"] += 1
                continue
            md5 = m.group(1)
            role = {"t": "thumb", "h": "mid", "hd": "mid", None: "orig", "orig": "orig"}.get(m.group(2), "orig")
            try:
                st = os.stat(os.path.join(dp, fn))
            except OSError:
                continue
            stats["matched_name"] += 1
            stats["bytes"] += st.st_size
            by_md5.setdefault(md5, {}).setdefault(role, []).append(
                {"path": os.path.join(dp, fn), "rel": os.path.relpath(os.path.join(dp, fn), msg_dir).replace("\\", "/"),
                 "size": st.st_size, "mtime_ns": st.st_mtime_ns, "name": fn})
    return by_md5, stats


def _scan_videos(msg_dir):
    """扫描 msg/video：md5 → mp4 候选（去 _raw）/ thumb 候选。"""
    root = os.path.join(msg_dir, "video")
    mp4 = {}
    thumb = {}
    stats = {"mp4_files": 0, "thumb_files": 0, "other_files": 0, "bytes": 0}
    if not os.path.isdir(root):
        return mp4, thumb, stats
    for dp, _dn, fns in os.walk(root):
        for fn in fns:
            p = os.path.join(dp, fn)
            lo = fn.lower()
            try:
                st = os.stat(p)
            except OSError:
                continue
            stats["bytes"] += st.st_size
            rel = os.path.relpath(p, msg_dir).replace("\\", "/")
            if lo.endswith(".mp4"):
                stats["mp4_files"] += 1
                stem = fn[:-4]
                raw = stem.lower().endswith("_raw")
                md5 = (stem[:-4] if raw else stem).lower()
                if not _MD5_S.fullmatch(md5):
                    continue
                mp4.setdefault(md5, []).append({"path": p, "rel": rel, "size": st.st_size,
                                                 "mtime_ns": st.st_mtime_ns, "raw": raw})
            elif lo.endswith(".jpg"):
                stats["thumb_files"] += 1
                stem = fn[:-4]
                style = "thumb"
                if stem.lower().endswith("_thumb"):
                    stem = stem[:-6]
                else:
                    style = "plain"
                md5 = stem.lower()
                if not _MD5_S.fullmatch(md5):
                    continue
                thumb.setdefault(md5, []).append({"path": p, "rel": rel, "size": st.st_size,
                                                   "mtime_ns": st.st_mtime_ns, "style": style})
            else:
                stats["other_files"] += 1
    return mp4, thumb, stats


def _scan_files(msg_dir):
    """扫描 msg/file：文件名清洗后建索引（raw / clean / lower）。"""
    root = os.path.join(msg_dir, "file")
    idx = {"raw": {}, "clean": {}, "low_raw": {}, "low_clean": {}, "all": []}
    stats = {"files": 0, "bytes": 0}
    if not os.path.isdir(root):
        return idx, stats
    for dp, _dn, fns in os.walk(root):
        for fn in fns:
            p = os.path.join(dp, fn)
            try:
                st = os.stat(p)
            except OSError:
                continue
            cand = {"path": p, "rel": os.path.relpath(p, msg_dir).replace("\\", "/"),
                    "basename": fn, "clean": _clean_filename(fn),
                    "size": st.st_size, "mtime_ns": st.st_mtime_ns}
            idx["all"].append(cand)
            stats["files"] += 1
            stats["bytes"] += st.st_size
            idx["raw"].setdefault(fn, []).append(cand)
            idx["clean"].setdefault(cand["clean"], []).append(cand)
            idx["low_raw"].setdefault(fn.lower(), []).append(cand)
            idx["low_clean"].setdefault(cand["clean"].lower(), []).append(cand)
    return idx, stats


def _scan_emoji_cache(acc_dir):
    """表情缓存文件：cache/*/Emoticon/** + business/emoticon/** → md5 → 候选（含来源优先级）。"""
    by_md5 = {}
    stats = {"cache_files": 0, "biz_files": 0, "bytes": 0}
    pats = [
        ("cache", os.path.join(acc_dir, "cache"), 2),
        ("persist", os.path.join(acc_dir, "business", "emoticon", "Persist"), 0),
        ("thumb", os.path.join(acc_dir, "business", "emoticon", "Thumb"), 0),
        ("store", os.path.join(acc_dir, "business", "emoticon", "PersistStore"), 0),
        ("store_thumb", os.path.join(acc_dir, "business", "emoticon", "ThumbStore"), 0),
    ]
    for tag, root, depth in pats:
        if not os.path.isdir(root):
            continue
        if tag == "cache":
            files = glob.glob(os.path.join(root, "*", "Emoticon", "*", "*"))
        else:
            files = glob.glob(os.path.join(root, "**", "*"), recursive=True)
        for p in files:
            if not os.path.isfile(p):
                continue
            name = os.path.basename(p)
            md5 = name.lower()
            if not _MD5_S.fullmatch(md5):
                # 可能带扩展名
                stem = os.path.splitext(name)[0].lower()
                if not _MD5_S.fullmatch(stem):
                    continue
                md5 = stem
            try:
                st = os.stat(p)
            except OSError:
                continue
            stats["cache_files" if tag == "cache" else "biz_files"] += 1
            stats["bytes"] += st.st_size
            prio = {"persist": 0, "cache": 1, "store": 2, "thumb": 3, "store_thumb": 4}.get(tag, 5)
            by_md5.setdefault(md5, []).append(
                {"path": p, "rel": "cache/" + tag if False else os.path.relpath(p, acc_dir).replace("\\", "/"),
                 "size": st.st_size, "mtime_ns": st.st_mtime_ns, "tag": tag, "prio": prio})
    for md5 in by_md5:
        by_md5[md5].sort(key=lambda c: (c["prio"], -c["size"], c["rel"]))
    return by_md5, stats


def _load_avatars(decrypted_dir):
    """读 head_image.db（username, md5, image_buffer, update_time）。"""
    p = os.path.join(decrypted_dir, "head_image", "head_image.db")
    if not os.path.isfile(p):
        return [], {"available": False}
    st0 = os.stat(p)
    rows = []
    try:
        c = _ro_connect(p)
        try:
            tables = [t[0] for t in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            if "head_image" not in tables:
                return [], {"available": False, "reason": "no_table"}
            for username, md5, buf, ut in c.execute(
                    "SELECT username, md5, image_buffer, update_time FROM head_image"):
                if isinstance(buf, memoryview):
                    buf = bytes(buf)
                rows.append({"username": str(username or ""), "md5": md5 or "",
                             "buf": bytes(buf) if buf else b"", "update_time": ut})
        finally:
            c.close()
    except sqlite3.Error as e:
        return [], {"available": False, "reason": f"sqlite: {e}"}
    st1 = os.stat(p)
    return rows, {"available": True, "rows": len(rows),
                  "size": st0.st_size, "mtime_ns": st0.st_mtime_ns,
                  "db_stable": (st0.st_size == st1.st_size and st0.st_mtime_ns == st1.st_mtime_ns)}


def _load_voice_rows(decrypted_dir):
    """读 media_0.db VoiceInfo + Name2Id。返回 (by_key, stats)。"""
    p = os.path.join(decrypted_dir, "message", "media_0.db")
    if not os.path.isfile(p):
        return {}, {"available": False}
    st0 = os.stat(p)
    try:
        c = _ro_connect(p)
        try:
            n2i = {}
            try:
                n2i = {rid: u for rid, u in c.execute("SELECT rowid, user_name FROM Name2Id")}
            except sqlite3.Error:
                pass
            rows = c.execute(
                "SELECT chat_name_id, create_time, local_id, svr_id, voice_data, data_index FROM VoiceInfo").fetchall()
        finally:
            c.close()
    except sqlite3.Error as e:
        return {}, {"available": False, "reason": f"sqlite: {e}"}
    st1 = os.stat(p)
    by_key = {}
    orphan = 0
    dups = 0
    total = 0
    for cid, ct, lid, svr, vd, di in rows:
        total += 1
        session = n2i.get(cid)
        if not session:
            orphan += 1
            continue
        key = (session, int(lid))
        if key in by_key:
            dups += 1
            continue
        if isinstance(vd, memoryview):
            vd = bytes(vd)
        by_key[key] = {"chat_name_id": cid, "create_time": ct, "local_id": int(lid),
                       "svr_id": svr, "voice_data": bytes(vd) if vd else b"",
                       "data_index": di}
    stats = {"available": True, "rows": total, "matched_sessions": len(by_key),
             "orphan": orphan, "duplicate_local_id": dups,
             "size": st0.st_size, "mtime_ns": st0.st_mtime_ns,
             "db_stable": (st0.st_size == st1.st_size and st0.st_mtime_ns == st1.st_mtime_ns),
             "prefixes": {}}
    # 前缀统计（不打印语音内容）
    pref = collections.Counter()
    for r in by_key.values():
        if b"#!SILK_V3" in r["voice_data"][:24]:
            pref["silk_v3"] += 1
        elif b"#!OPUS_RAW_V1" in r["voice_data"][:24]:
            pref["opus_raw_v1"] += 1
        elif b"#!AMR" in r["voice_data"][:24]:
            pref["amr"] += 1
        else:
            pref["other"] += 1
    stats["prefixes"] = dict(pref)
    return by_key, stats


# ---------------------------------------------------------------------------
# 图像 V2 解密（修正：先试派生 xor_key 34；用完整解码校验而非只看 JPEG 头）
# ---------------------------------------------------------------------------
class _ImageCrypto:
    """V2/V1/旧 XOR 图片解密；返回可显示明文 + 尺寸。"""

    def __init__(self, aes_key, xor_key, log=None):
        self.aes_key = (aes_key or "").encode("ascii", "ignore")[:16]
        self.xor_key = int(xor_key) if xor_key is not None else None
        self.log = log or (lambda *_: None)
        self._tables = [bytes(i ^ k for i in range(256)) for k in range(256)]

    def _xor(self, body, k):
        return body.translate(self._tables[k & 0xFF])

    def _valid_image(self, plain, fmt):
        ok, w, h, method = _probe_image(plain, fmt)
        return ok, w, h, method

    def decrypt(self, data):
        """返回 dict: {ok, fmt, plain, width, height, xor_key, method, error}。"""
        try:
            import image_decrypt as ID
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "fmt": "bin", "error": f"image_decrypt import failed: {e}"}
        if not data:
            return {"ok": False, "fmt": "bin", "error": "empty_dat"}
        head = data[:6]
        if head == ID.V2_MAGIC and self.aes_key:
            try:
                aes_size, xor_size = struct.unpack_from("<LL", data, 6)
                aligned = ((aes_size + 15) // 16) * 16
                header_end = 15 + aligned
                raw_end = len(data) - xor_size
                if header_end > len(data) or raw_end < header_end:
                    return {"ok": False, "fmt": "bin", "error": "v2_header_out_of_range"}
                from Crypto.Cipher import AES
                core = AES.new(self.aes_key, AES.MODE_ECB).decrypt(data[15:15 + aligned])
                # 正确 V2 布局（4.2.1.11 实测，AES 段后固定有 16B 不参与输出）：
                #   [15B 头][AES-ECB 对齐段][16B 间隔][raw 明文段][xor_size 字节单字节 XOR 尾段]
                # _t：raw 段=0；大 _h/原图：raw 段可达数 MB（xor_size 封顶 1 MiB），
                # 只有尾段需要 XOR。旧 decrypt_v2_win 对整段 body 做 XOR（含 raw）→ 大图错。
                raw_mid = data[header_end + 16:raw_end]
                tail = data[raw_end:]
                fmt = _magic_format(core)
                # 先试派生 xor_key（当前样本 34），再试 0x04 兜底；每个候选做完整解码校验。
                k_order = []
                if self.xor_key is not None:
                    k_order.append(self.xor_key & 0xFF)
                if 0x04 not in k_order:
                    k_order.append(0x04)
                if fmt == "wxgf":
                    # wxgf 无需图像解码；用 HEVC VPS 起始码校验正确 XOR 键
                    for k in k_order + [x for x in range(256) if x not in k_order]:
                        plain = core + raw_mid + self._xor(tail, k)
                        if b"\x00\x00\x00\x01\x40\x01" in plain or b"\x00\x00\x00\x01" in plain:
                            return {"ok": True, "fmt": "wxgf", "plain": plain,
                                    "width": None, "height": None, "xor_key": k,
                                    "method": "v2_wxgf", "error": None}
                    return {"ok": False, "fmt": "wxgf", "error": "wxgf_start_code_not_found"}
                if fmt in ("jpg", "png", "gif", "webp", "bmp"):
                    for k in k_order:
                        plain = core + raw_mid + self._xor(tail, k)
                        ok, w, h, method = self._valid_image(plain, fmt)
                        if ok:
                            return {"ok": True, "fmt": fmt, "plain": plain, "width": w,
                                    "height": h, "xor_key": k,
                                    "method": f"v2_xor{k}_{method}", "error": None}
                    return {"ok": False, "fmt": fmt, "error": "v2_decode_failed"}
                # 非预期格式：退回旧函数
                return {"ok": False, "fmt": fmt, "error": "v2_unknown_format"}
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "fmt": "bin", "error": f"v2_exception: {type(e).__name__}: {e}"}
        # V1 / 旧 XOR：走现有 decrypt_dat；再校验
        try:
            plain, fmt = ID.decrypt_dat(data, self.aes_key.decode("ascii", "ignore") if self.aes_key else None,
                                        self.xor_key if self.xor_key is not None else 0x88)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "fmt": "bin", "error": f"decrypt_dat_exception: {e}"}
        if not plain:
            return {"ok": False, "fmt": fmt or "bin", "error": f"decrypt_dat: {fmt}"}
        if fmt == "wxgf":
            return {"ok": True, "fmt": "wxgf", "plain": plain, "width": None, "height": None,
                    "xor_key": None, "method": "legacy_wxgf", "error": None}
        ok, w, h, method = self._valid_image(plain, fmt)
        if not ok:
            return {"ok": False, "fmt": fmt, "error": f"decode_failed({fmt})"}
        return {"ok": True, "fmt": fmt, "plain": plain, "width": w, "height": h,
                "xor_key": None, "method": f"legacy_{method}", "error": None}


def _hevc_payload(plain):
    """wxgf 解密结果 → 裸 HEVC 流（从 VPS 00 00 00 01 40 01 开始；否则第一个起始码）。"""
    pos = plain.find(b"\x00\x00\x00\x01\x40\x01")
    if pos < 0:
        pos = plain.find(b"\x00\x00\x00\x01")
    if pos < 0:
        return None
    return plain[pos:]


def _emoji_aes_key(uin, account_dir_name):
    """表情文件密钥：key = md5(f"{uin}{clean_wxid}EMOTICON") 的 16 字节；key=IV，AES-128-CBC。"""
    try:
        import image_decrypt as ID
        clean = ID.clean_wxid(account_dir_name)
    except Exception:  # noqa: BLE001
        clean = re.sub(r"_[0-9a-fA-F]{4}$", "", account_dir_name or "")
    if uin is None:
        return None, clean
    return hashlib.md5(f"{uin}{clean}EMOTICON".encode("utf-8")).digest()[:16], clean


def _decrypt_emoji_bytes(data, key):
    """返回 (plain, fmt) 或 (None, reason)。"""
    try:
        from Crypto.Cipher import AES
        from Crypto.Util import Padding
        dec = Padding.unpad(AES.new(key, AES.MODE_CBC, iv=key).decrypt(data), 16)
    except Exception as e:  # noqa: BLE001
        return None, f"emoji_aes_failed: {type(e).__name__}"
    fmt = _magic_format(dec)
    if fmt in ("jpg", "png", "gif", "webp", "wxgf"):
        return dec, fmt
    if dec[:4] == b"RIFF":
        return dec, "webp"
    return None, "emoji_plain_magic_unknown"


# ---------------------------------------------------------------------------
# 构建器
# ---------------------------------------------------------------------------
class _Builder:
    def __init__(self, decrypted_dir, report_dir, out_dir, msg_dir, cutoff, sample,
                 include_originals=True, include_mids=True, transcode_wxgf=True,
                 keep_wxgf_raw=True, workers=None, overwrite=False, verify=True,
                 verify_hashes=True, progress=None, log=None):
        self.decrypted_dir = _norm(decrypted_dir)
        self.report_dir = _norm(report_dir) if report_dir else None
        self.out_dir = _norm(out_dir or default_out_dir())
        self.msg_dir_input = _norm(msg_dir) if msg_dir else None
        self.cutoff = int(cutoff) if cutoff is not None else None
        self.sample = int(sample) if sample is not None else None
        self.include_originals = bool(include_originals)
        self.include_mids = bool(include_mids)
        self.transcode_wxgf = bool(transcode_wxgf)
        self.keep_wxgf_raw = bool(keep_wxgf_raw)
        self.workers = int(workers) if workers else max(1, min(8, os.cpu_count() or 4))
        self.overwrite = bool(overwrite)
        self.do_verify = bool(verify)
        self.verify_hashes = bool(verify_hashes)
        self.progress = progress
        self._log = log
        self.timings = {}
        self.t0 = time.time()
        self.ffmpeg = None
        self.written = {}          # rel(snapshot root) → {size, sha256}
        self.sources = {}          # abs path → {rel, size, mtime_ns}
        self.read_retries = 0
        self.unstable_sources = []
        self.changed_observed = []      # 构建中被观察到变化的源（rel）
        self.copy_retries = 0
        self.by_message = {}
        self.items = {}
        self.by_md5 = {"image": {}, "video": {}, "emoji": {}}
        self.by_file_name = {}
        self.avatars = []
        self.avatar_by_username = {}
        self.resource_notes = {}
        self.img_crypto = None
        self.derived = None
        self.dat_index = None
        self.video_index = None
        self.file_index = None
        self.emoji_index = None
        self.msgs = None
        self.resources = None
        self.msg_stats_in = None
        self.voice_rows = {}
        self.voice_stats = None
        self.tree_pre = None
        self.tree_post = None
        self._tmp = None
        self._used_avatar_names = set()
        self._used_voice_rels = set()

    # ---------- 基础 ----------
    def log(self, msg):
        if self._log:
            self._log(f"[{time.time() - self.t0:6.1f}s] {msg}")
        elif not getattr(self, "quiet", False):
            print(f"[{time.time() - self.t0:6.1f}s] {msg}", flush=True)

    def stage(self, name, func):
        t = time.time()
        r = func()
        self.timings[name] = round(time.time() - t, 2)
        return r

    def _rel(self, *parts):
        return "/".join(str(p).strip("/") for p in parts if p)

    def _write_bytes(self, rel, data):
        """写字节到 out/rel（临时文件 + 原子替换），记录 size/sha256。"""
        path = os.path.join(self.out_dir, rel.replace("/", os.sep))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".part"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
        rec = {"size": len(data), "sha256": _sha256_bytes(data)}
        self.written[rel] = rec
        return rec

    def _write_text(self, rel, text):
        data = text.encode("utf-8")
        path = os.path.join(self.out_dir, rel.replace("/", os.sep))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return len(data)

    def _read_stable(self, path, retries=2):
        """返回 (bytes, stat, stable)。读取前后比较 size/mtime_ns；变化重试。"""
        last = None
        for attempt in range(retries + 1):
            try:
                st0 = os.stat(path)
                with open(path, "rb") as f:
                    data = f.read()
                st1 = os.stat(path)
            except OSError:
                raise
            last = (data, st0)
            if st0.st_size == st1.st_size and st0.st_mtime_ns == st1.st_mtime_ns and len(data) == st0.st_size:
                if attempt:
                    self.read_retries += 1
                return data, st0, True
            self.read_retries += 1
        self.unstable_sources.append(os.path.relpath(path, self.msg_dir).replace("\\", "/") if self.msg_dir and path.startswith(self.msg_dir) else path)
        return last[0], last[1], False

    def _copy_stable(self, src, rel, retries=2):
        """流式复制 + 边写边算 sha256（哈希属于快照副本）；前后 stat 变化重试。"""
        dst = os.path.join(self.out_dir, rel.replace("/", os.sep))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        tmp = dst + ".part"
        stable = False
        st0 = None
        last = None
        for attempt in range(retries + 1):
            try:
                st0 = os.stat(src)
                h = hashlib.sha256()
                n = 0
                with open(src, "rb") as fi, open(tmp, "wb") as fo:
                    while True:
                        b = fi.read(4 * 1024 * 1024)
                        if not b:
                            break
                        fo.write(b)
                        h.update(b)
                        n += len(b)
                st1 = os.stat(src)
            except OSError:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                raise
            last = {"size": n, "sha256": h.hexdigest(), "mtime_ns": st0.st_mtime_ns,
                    "stable": False}
            if st0.st_size == st1.st_size == n and st0.st_mtime_ns == st1.st_mtime_ns:
                stable = True
                if attempt:
                    self.copy_retries += 1
                break
            self.copy_retries += 1
            try:
                os.remove(tmp)
            except OSError:
                pass
        os.replace(tmp, dst)
        rec = {"size": last["size"], "sha256": last["sha256"]}
        self.written[rel] = rec
        if st0 is not None:
            self.sources[src] = {"rel": os.path.relpath(src, self.msg_dir).replace("\\", "/")
                                if self.msg_dir and src.startswith(self.msg_dir) else src,
                                "size": st0.st_size, "mtime_ns": st0.st_mtime_ns,
                                "stable": stable}
        return {**rec, "mtime_ns": last["mtime_ns"], "stable": stable}

    def _watch_source(self, src, st, rel=None):
        self.sources[src] = {"rel": rel or (os.path.relpath(src, self.msg_dir).replace("\\", "/")
                                           if self.msg_dir and src.startswith(self.msg_dir) else src),
                             "size": st.st_size, "mtime_ns": st.st_mtime_ns, "stable": True}

    def _src_rel(self, path):
        try:
            return os.path.relpath(path, self.msg_dir).replace("\\", "/")
        except Exception:  # noqa: BLE001
            return path

    # ---------- 清理/准备 ----------
    def prepare(self):
        if not os.path.isdir(self.decrypted_dir):
            raise FileNotFoundError(f"decrypted_dir 不存在：{self.decrypted_dir}")
        msg_root = os.path.join(self.decrypted_dir, "message")
        if not os.path.isdir(msg_root):
            raise FileNotFoundError(f"不是账号解密目录（缺 message/）：{self.decrypted_dir}")
        # 定位 msg_dir
        if self.msg_dir_input:
            self.msg_dir = self.msg_dir_input
            if not os.path.isdir(self.msg_dir):
                raise FileNotFoundError(f"msg_dir 不存在：{self.msg_dir}")
        else:
            self.msg_dir = None
            try:
                import image_decrypt as ID
                hint = os.path.basename(self.decrypted_dir.rstrip("\\/"))
                m, acc = ID.detect_msg_dir(hint)
                if m and os.path.isdir(m):
                    self.msg_dir = _norm(m)
            except Exception:  # noqa: BLE001
                pass
            if not self.msg_dir:
                raise FileNotFoundError(
                    "无法自动定位 live 微信 msg 目录；请显式传 msg_dir= 或 --msg-dir。")
        if not os.path.isdir(self.msg_dir):
            raise FileNotFoundError(f"msg_dir 不是目录：{self.msg_dir}")
        self.msg_account_dir = os.path.basename(os.path.dirname(self.msg_dir.rstrip("\\/")))
        self.account_dir_name = self.msg_account_dir or os.path.basename(self.decrypted_dir.rstrip("\\/"))
        self.report_meta = _read_report_meta(self.report_dir)
        self.owner = (self.report_meta.get("owner") or "").strip()
        if not self.owner:
            try:
                import image_decrypt as ID
                self.owner = ID.clean_wxid(self.account_dir_name)
            except Exception:  # noqa: BLE001
                self.owner = self.account_dir_name
        self.acc_dir = os.path.dirname(self.msg_dir.rstrip("\\/"))

        # 输出目录：仅在为空 / 覆盖自身旧快照时可写
        os.makedirs(self.out_dir, exist_ok=True)
        existing = [x for x in os.listdir(self.out_dir) if not x.startswith(".")]
        marker = os.path.join(self.out_dir, "media", "index.json")
        if existing and not self.overwrite:
            raise RuntimeError(
                f"输出目录非空：{self.out_dir}；若确认覆盖快照请加 overwrite=True/--overwrite。")
        # 允许覆盖：① 已有快照（media/index.json）；② 仅含本工具生成物（崩溃后的半成品）。
        known = {"media", "media_manifest_summary.json", "README.md"}
        unknown = [x for x in existing if x not in known]
        if existing and self.overwrite and not os.path.isfile(marker) and unknown:
            raise RuntimeError(
                f"输出目录非空且不像本工具的快照（含未知内容 {unknown[:5]}），拒绝覆盖：{self.out_dir}")
        if self.overwrite:
            for name in ("media", "media_manifest_summary.json", "README.md"):
                p = os.path.join(self.out_dir, name)
                if os.path.isdir(p):
                    shutil.rmtree(p)
                elif os.path.isfile(p):
                    os.remove(p)
            for x in os.listdir(self.out_dir):
                if x.startswith(".media_snapshot_tmp_") and os.path.isdir(os.path.join(self.out_dir, x)):
                    shutil.rmtree(os.path.join(self.out_dir, x), ignore_errors=True)
        for sub in ("media/avatars", "media/images", "media/voices", "media/videos",
                    "media/videos/thumbs", "media/files", "media/emoji", "media/emoji/raw"):
            os.makedirs(os.path.join(self.out_dir, sub.replace("/", os.sep)), exist_ok=True)
        self._tmp = tempfile.mkdtemp(prefix=".media_snapshot_tmp_", dir=self.out_dir)
        os.makedirs(os.path.join(self._tmp, "hevc"), exist_ok=True)
        os.makedirs(os.path.join(self._tmp, "voice"), exist_ok=True)
        self.ffmpeg = _ffmpeg_path()
        self.log(f"源: decrypted={self.decrypted_dir} msg={self.msg_dir} report={self.report_dir}")
        self.log(f"输出: {self.out_dir}（ffmpeg={'有' if self.ffmpeg else '无'}，workers={self.workers}）")

    # ---------- 阶段：加载 ----------
    def stage_load(self):
        self.msg_stats_in = _load_media_messages(self.decrypted_dir, self.cutoff, self.log)
        self.msgs = self.msg_stats_in["buckets"]
        b = self.msgs
        self.log(f"消息：总行 {self.msg_stats_in['total_rows']}；相关媒体消息 "
                 f"image={len(b['image'])} voice={len(b['voice'])} video={len(b['video'])} "
                 f"file={len(b['file'])} emoji={len(b['emoji'])}；cutoff 排除 {self.msg_stats_in['cutoff_excluded']}")
        if self.msg_stats_in["duplicate_keys"]:
            self.log(f"警告：重复 message_key {self.msg_stats_in['duplicate_keys']} 个（已保留首个）")
        res = _load_resources(self.decrypted_dir)
        self.resources = res.get("by_key", {}) if res.get("available") else {}
        self.resource_meta = {k: v for k, v in res.items() if k != "by_key"}
        self.resource_meta["by_key"] = len(self.resources)
        self.log(f"resource：{len(self.resources)} 个消息键（Info {res.get('info_rows')} / Detail {res.get('detail_rows')}）")
        self.msg_counts_in_scope = {k: len(v) for k, v in self.msgs.items()}
        if self.sample is not None:
            for k in self.msgs:
                self.msgs[k] = _sample_evenly(self.msgs[k], self.sample)
            self.log(f"小样模式：每类均匀抽 {self.sample} 条")
        self.msg_counts = {k: len(v) for k, v in self.msgs.items()}

    def stage_scan(self):
        self.tree_pre = _scan_msg_tree(self.msg_dir)
        self.dat_index, self.dat_stats = _scan_attach(self.msg_dir)
        mp4, thumb, self.video_stats = _scan_videos(self.msg_dir)
        self.video_index = {"mp4": mp4, "thumb": thumb}
        self.file_index, self.file_stats = _scan_files(self.msg_dir)
        self.emoji_index, self.emoji_stats = _scan_emoji_cache(self.acc_dir)
        self.tree_pre_at = _now_iso()
        self.log(f"扫描：dat={self.dat_stats['dat_files']}（按md5命名 {self.dat_stats['matched_name']}，"
                 f"忽略缓存名 {self.dat_stats['ignored_name']}）；"
                 f"mp4={self.video_stats['mp4_files']} thumb={self.video_stats['thumb_files']}；"
                 f"file={self.file_stats['files']}；emoji缓存={self.emoji_stats['cache_files']}+{self.emoji_stats['biz_files']}")

    # ---------- 阶段：密钥 ----------
    def stage_keys(self):
        import image_decrypt as ID
        dat_files = sorted(glob.glob(os.path.join(self.msg_dir, "attach", "**", "*.dat"), recursive=True))
        t = time.time()
        dk = None
        try:
            dk = ID.derive_image_keys(self.account_dir_name, dat_files)
        except Exception as e:  # noqa: BLE001
            self.log(f"derive_image_keys 进程池失败（{type(e).__name__}: {e}），改单进程爆破")
            dk = self._derive_keys_serial(ID, dat_files)
        self.derived = dk
        self.key_derive_sec = round(time.time() - t, 2)
        self.log(f"图片密钥：xor={dk.get('xor_key')} uin={'有' if dk.get('uin') else '无'} "
                 f"aes={'有' if dk.get('aes_key') else '无'}（{self.key_derive_sec}s）")
        if dk.get("aes_key"):
            self.img_crypto = _ImageCrypto(dk["aes_key"], dk.get("xor_key"), self.log)
        # 表情密钥
        self.emoji_key = None
        if dk.get("uin") is not None:
            self.emoji_key, self.emoji_clean_wxid = _emoji_aes_key(dk["uin"], self.account_dir_name)
        else:
            self.emoji_clean_wxid = None
        self.log(f"表情密钥：{'已派生' if self.emoji_key else '未能派生（缺 uin）'}")

    def _derive_keys_serial(self, ID, dat_files):
        """无进程池时的单进程兜底（仅当 derive_image_keys 抛错；本机正常不会走）。"""
        xor_key = ID.derive_xor_key(dat_files)
        if xor_key is None:
            return {"xor_key": None, "uin": None, "aes_key": None,
                    "cleaned_wxid": ID.clean_wxid(self.account_dir_name)}
        suffix = ID.wxid_suffix(self.account_dir_name)
        cwxid = ID.clean_wxid(self.account_dir_name)
        blocks = []
        for f in dat_files[:500]:
            try:
                with open(f, "rb") as fp:
                    h = fp.read(31)
                if h[:6] == ID.V2_MAGIC and len(h) >= 31:
                    b = h[15:31]
                    if b not in blocks:
                        blocks.append(b)
                    if len(blocks) >= 4:
                        break
            except OSError:
                continue
        candidates = ID._search_uin_chunk(0, 1 << 24, xor_key, suffix)
        for cand in candidates:
            ak = hashlib.md5(f"{cand}{cwxid}".encode()).hexdigest()[:16]
            if all(ID._is_valid_image_head(ID._aes_dec_block(b, ak)) for b in blocks):
                return {"xor_key": xor_key, "uin": cand, "aes_key": ak, "cleaned_wxid": cwxid}
        return {"xor_key": xor_key, "uin": None, "aes_key": None, "cleaned_wxid": cwxid}

    # ---------- 阶段：头像 ----------
    def stage_avatars(self):
        rows, meta = _load_avatars(self.decrypted_dir)
        self.avatar_meta = meta
        limit = self.sample if self.sample is not None else len(rows)
        n_ok = n_err = 0
        for r in rows[:limit]:
            uname = r["username"] or "unknown"
            data = r["buf"]
            fmt = _magic_format(data)
            if fmt == "wxgf":
                self.avatars.append({"username": uname, "state": "error",
                                     "reason": "avatar_wxgf_not_supported"})
                n_err += 1
                continue
            ok, w, h, method = _probe_image(data, fmt)
            if not ok:
                self.avatars.append({"username": uname, "state": "error",
                                     "reason": f"avatar_decode_failed({fmt})"})
                n_err += 1
                continue
            safe = _safe_username(uname)
            base = safe
            i = 2
            while safe.lower() in self._used_avatar_names:
                safe = f"{base}_{i}"
                i += 1
            self._used_avatar_names.add(safe.lower())
            rel = self._rel("media", "avatars", f"{safe}.{fmt}")
            rec = self._write_bytes(rel, data)
            item = {"username": uname, "safe_name": safe, "state": "avail",
                    "rel": rel, "format": fmt, "size": rec["size"], "sha256": rec["sha256"],
                    "width": w, "height": h, "method": method,
                    "md5": r["md5"], "update_time": r["update_time"],
                    "source": {"kind": "head_image.db", "username": uname}}
            self.avatars.append(item)
            self.avatar_by_username[uname] = rel
            n_ok += 1
        self.log(f"头像：DB {len(rows)} 行，导出 {n_ok}，失败 {n_err}"
                 + (f"（小样限 {limit}）" if self.sample is not None else ""))

    # ---------- 通用候选选择 ----------
    @staticmethod
    def _pick(cands, expected_size=None, prefer=None):
        if not cands:
            return None, 0
        cs = list(cands)
        if expected_size:
            m = [c for c in cs if c.get("size") == expected_size]
            if m:
                cs = m
        if prefer:
            m = [c for c in cs if prefer(c)]
            if m:
                cs = m
        cs.sort(key=lambda c: (-int(c.get("mtime_ns") or 0), c.get("rel", "")))
        return cs[0], len(cands)

    # ---------- 阶段：图片 ----------
    def stage_images(self):
        t0 = time.time()
        by_dats = self.dat_index
        msgs = self.msgs["image"]
        # 解析每个消息的 md5（优先在 dat 中存在的候选）
        groups = collections.defaultdict(list)   # md5 → [msg]
        unresolved = 0
        hints_by_md5 = {}
        for m in msgs:
            cands = m["md5_candidates"]
            md5 = next((c for c in cands if c in by_dats), None)
            if md5 is None and cands:
                md5 = cands[0]
            if md5 is None:
                unresolved += 1
                self.by_message[m["key"]] = {
                    "kind": "image", "state": "missing", "primary": None,
                    "reason": "no_md5_reference", "items": [], "parts": {},
                    "create_time": m["create_time"],
                    "resource": _resource_hint(self.resources, "image", m["session"], m["local_id"]),
                }
                continue
            m["md5"] = md5
            groups[md5].append(m)
            h = _resource_hint(self.resources, "image", m["session"], m["local_id"])
            if h and md5 not in hints_by_md5:
                hints_by_md5[md5] = h

        unique = sorted(groups)
        self.log(f"图片：{len(msgs)} 条 → {len(unique)} 个 md5（无 md5 引用 {unresolved}）；"
                 f"dat 索引中 t={sum(1 for v in by_dats.values() if 'thumb' in v)} 个 md5")
        parts_by_md5 = {}
        pending = []   # (md5, role, hevc_path, out_rel, meta)
        missing_src_md5 = 0
        for idx, md5 in enumerate(unique):
            roles_present = by_dats.get(md5, {})
            hint = hints_by_md5.get(md5, {})
            parts = {}
            for role in ("thumb", "mid", "orig"):
                keypart = "thumb" if role == "thumb" else role
                if role == "mid" and not self.include_mids:
                    parts[role] = {"state": "skipped", "reason": "mids_disabled"}
                    continue
                if role == "orig" and not self.include_originals:
                    parts[role] = {"state": "skipped", "reason": "originals_disabled"}
                    continue
                cands = roles_present.get(role, [])
                exp = hint.get("thumb_size") if role == "thumb" else (hint.get("orig_size") if role == "orig" else None)
                if not cands and role == "mid":
                    cands = roles_present.get("mid", [])
                if not cands:
                    parts[role] = {"state": "missing", "reason": "no_dat_file"}
                    continue
                cand, ncand = self._pick(cands, exp, None)
                try:
                    data, st, stable = self._read_stable(cand["path"])
                except OSError as e:
                    parts[role] = {"state": "error", "reason": f"dat_read_failed: {type(e).__name__}"}
                    continue
                self._watch_source(cand["path"], st)
                if not stable:
                    parts[role] = {"state": "error", "reason": "dat_unstable_during_read"}
                    continue
                srcmeta = {"kind": "msg_dat", "rel": cand["rel"], "size": cand["size"],
                           "mtime_ns": cand["mtime_ns"], "candidates": ncand,
                           "role": role, "dat_md5": md5}
                dec = self._decrypt_image_dat(data, md5, role, srcmeta, parts, pending,
                                              hint, exp)
                continue
            parts_by_md5[md5] = parts
            if (idx + 1) % 1500 == 0:
                self.log(f"  图片解密 {idx + 1}/{len(unique)} …（待转码 {len(pending)}）")

        # 并行转码 wxgf
        if pending:
            self.log(f"图片 wxgf 原图转码：{len(pending)} 张（workers={self.workers}）")
            self._run_pending_transcodes(pending, parts_by_md5)
        # 组装 by_message
        for md5, group in groups.items():
            parts = parts_by_md5[md5]
            avail_roles = [r for r in ("thumb", "mid", "orig") if parts.get(r, {}).get("state") == "avail"]
            err_roles = [r for r in ("thumb", "mid", "orig") if parts.get(r, {}).get("state") == "error"]
            unsup_roles = [r for r in ("thumb", "mid", "orig") if parts.get(r, {}).get("state") == "unsupported"]
            if avail_roles:
                state = "avail"
            elif err_roles:
                state = "error"
            elif unsup_roles:
                state = "unsupported"
            else:
                state = "missing"
            primary = None
            for r in ("thumb", "mid", "orig"):
                if parts.get(r, {}).get("state") == "avail":
                    primary = parts[r].get("rel")
                    break
            item_ids = [parts[r]["item"] for r in ("thumb", "mid", "orig")
                        if parts.get(r, {}).get("state") == "avail" and parts[r].get("item")]
            self.by_md5["image"][md5] = {r: (parts.get(r, {}).get("item") if parts.get(r, {}).get("state") == "avail" else None)
                                         for r in ("thumb", "mid", "orig")}
            for m in group:
                entry = {
                    "kind": "image", "md5": md5, "state": state, "primary": primary,
                    "items": item_ids, "parts": parts,
                    "thumb": parts.get("thumb", {}).get("rel") if parts.get("thumb", {}).get("state") == "avail" else None,
                    "mid": parts.get("mid", {}).get("rel") if parts.get("mid", {}).get("state") == "avail" else None,
                    "orig": parts.get("orig", {}).get("rel") if parts.get("orig", {}).get("state") == "avail" else None,
                    "create_time": m["create_time"],
                    "resource": _resource_hint(self.resources, "image", m["session"], m["local_id"]),
                }
                # 失败/未解原因摘要
                bad = {r: parts.get(r, {}).get("reason") for r in ("thumb", "mid", "orig")
                       if parts.get(r, {}).get("state") in ("error", "unsupported", "missing")
                       and parts.get(r, {}).get("reason") not in (None, "no_dat_file")}
                if bad:
                    entry["errors"] = bad
                self.by_message[m["key"]] = entry
        self.img_hints = hints_by_md5
        self.img_unresolved = unresolved
        self.img_md5_count = len(unique)
        # 被引用 md5 覆盖统计（不计小样语义）
        referenced = set()
        for md5 in unique:
            for r in ("thumb", "mid", "orig"):
                if by_dats.get(md5, {}).get(r):
                    referenced.add((md5, r))
        all_named = sum(len(v) for v in by_dats.values())
        self.dat_index_stats = {
            "dat_named_files": all_named,
            "referenced_role_files": len(referenced),
            "unreferenced_role_files": max(0, all_named - len(referenced)),
            "ignored_name": self.dat_stats.get("ignored_name", 0),
            "ignored_other_ext": self.dat_stats.get("ignored_other_ext", 0),
        }
        self.timings["images_decrypt"] = round(time.time() - t0, 2)

    def _decrypt_image_dat(self, data, md5, role, srcmeta, parts, pending, hint, exp):
        """解密一张 dat；写可显示文件或登记 wxgf 转码；更新 parts[role]。"""
        res = self.img_crypto.decrypt(data) if self.img_crypto else {"ok": False, "error": "no_image_key"}
        if not res.get("ok"):
            parts[role] = {"state": "error", "reason": res.get("error") or "decrypt_failed",
                           "format": res.get("fmt"), "source": srcmeta}
            return
        fmt = res["fmt"]
        if fmt == "wxgf":
            if not self.transcode_wxgf:
                parts[role] = {"state": "unsupported", "reason": "wxgf_transcode_disabled",
                               "format": "wxgf", "source": srcmeta}
                return
            if not self.ffmpeg:
                parts[role] = {"state": "unsupported", "reason": "ffmpeg_not_found",
                               "format": "wxgf", "source": srcmeta}
                return
            payload = _hevc_payload(res["plain"])
            if not payload:
                parts[role] = {"state": "error", "reason": "wxgf_hevc_payload_not_found",
                               "format": "wxgf", "source": srcmeta}
                return
            hevc_path = os.path.join(self._tmp, "hevc", f"img_{md5}_{role}.hevc")
            with open(hevc_path, "wb") as f:
                f.write(payload)
            suffix = {"thumb": "t", "mid": "h", "orig": "orig"}[role]
            out_rel = self._rel("media", "images", f"{md5}_{suffix}.jpg")
            parts[role] = {"state": "pending", "format": "wxgf", "source": srcmeta}
            pending.append({"key": (md5, role), "hevc": hevc_path, "out_rel": out_rel,
                            "meta": {"md5": md5, "role": role, "source": srcmeta,
                                     "source_format": "wxgf"}})
            return
        # 可显示格式
        suffix = {"thumb": "t", "mid": "h", "orig": "orig"}[role]
        rel = self._rel("media", "images", f"{md5}_{suffix}.{fmt}")
        rec = self._write_bytes(rel, res["plain"])
        item_id = f"image:{md5}:{role}"
        item = {"id": item_id, "kind": "image", "role": role, "state": "avail",
                "md5": md5, "rel": rel, "format": fmt, "size": rec["size"],
                "sha256": rec["sha256"], "width": res.get("width"), "height": res.get("height"),
                "transcoded": False, "source_format": fmt,
                "source": srcmeta, "method": res.get("method"), "xor_key": res.get("xor_key")}
        self.items[item_id] = item
        parts[role] = {"state": "avail", "rel": rel, "item": item_id, "format": fmt,
                       "width": res.get("width"), "height": res.get("height"),
                       "size": rec["size"], "transcoded": False,
                       "source_format": fmt, "source": srcmeta}

    def _run_pending_transcodes(self, pending, parts_by_md5):
        """并行 ffmpeg：HEVC → 首帧 JPEG；主线程校验尺寸并登记 item。"""
        t0 = time.time()
        pending = [p for p in pending if os.path.isfile(p["hevc"])]

        def work(p):
            try:
                r = _run_ffmpeg([self.ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                                 "-f", "hevc", "-i", p["hevc"], "-frames:v", "1",
                                 "-q:v", "2", os.path.join(self.out_dir, p["out_rel"].replace("/", os.sep))],
                                timeout=120)
                err = (r.stderr or "").strip()[:200]
                return p, (r.returncode == 0), err
            except Exception as e:  # noqa: BLE001
                return p, False, f"{type(e).__name__}: {e}"

        done = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.workers) as ex:
            for p, ok, err in ex.map(work, pending):
                done += 1
                md5, role = p["key"]
                meta = p["meta"]
                out_abs = os.path.join(self.out_dir, p["out_rel"].replace("/", os.sep))
                if ok and os.path.isfile(out_abs) and os.path.getsize(out_abs) > 0:
                    with open(out_abs, "rb") as f:
                        jpg = f.read()
                    okp, w, h, method = _probe_image(jpg, "jpg")
                    if not okp:
                        try:
                            os.remove(out_abs)
                        except OSError:
                            pass
                        parts_by_md5[md5][role] = {"state": "error",
                                                   "reason": "wxgf_transcode_invalid_jpeg",
                                                   "format": "wxgf", "source": meta["source"]}
                        continue
                    rec = {"size": len(jpg), "sha256": _sha256_bytes(jpg)}
                    self.written[p["out_rel"]] = rec
                    item_id = f"image:{md5}:{role}"
                    item = {"id": item_id, "kind": "image", "role": role, "state": "avail",
                            "md5": md5, "rel": p["out_rel"], "format": "jpg",
                            "size": rec["size"], "sha256": rec["sha256"],
                            "width": w, "height": h, "transcoded": True,
                            "source_format": "wxgf", "transcode": "ffmpeg_hevc_first_frame",
                            "source": meta["source"], "method": "wxgf_ffmpeg_first_frame"}
                    self.items[item_id] = item
                    parts_by_md5[md5][role] = {
                        "state": "avail", "rel": p["out_rel"], "item": item_id,
                        "format": "jpg", "width": w, "height": h, "size": rec["size"],
                        "transcoded": True, "source_format": "wxgf",
                        "transcode": "ffmpeg_hevc_first_frame", "source": meta["source"]}
                else:
                    try:
                        if os.path.isfile(out_abs) and os.path.getsize(out_abs) == 0:
                            os.remove(out_abs)
                    except OSError:
                        pass
                    parts_by_md5[md5][role] = {"state": "error",
                                               "reason": f"wxgf_transcode_failed: {err or 'ffmpeg'}",
                                               "format": "wxgf", "source": meta["source"]}
                if done % 200 == 0:
                    self.log(f"  wxgf 转码 {done}/{len(pending)} …")
                try:
                    os.remove(p["hevc"])
                except OSError:
                    pass
        self.timings["images_transcode"] = round(time.time() - t0, 2)
        self.log(f"图片 wxgf 转码完成：{done} 张（{self.timings['images_transcode']}s）")

    # ---------- 阶段：视频 ----------
    def stage_videos(self):
        msgs = self.msgs["video"]
        mp4 = self.video_index["mp4"]
        th = self.video_index["thumb"]
        union = set(mp4) | set(th)
        groups = collections.defaultdict(list)
        hints = {}
        unresolved = 0
        for m in msgs:
            cands = m["md5_candidates"]
            md5 = next((c for c in cands if c in union), None) or (cands[0] if cands else None)
            if md5 is None:
                unresolved += 1
                self.by_message[m["key"]] = {"kind": "video", "state": "missing", "primary": None,
                                             "reason": "no_md5_reference", "items": [],
                                             "create_time": m["create_time"]}
                continue
            m["md5"] = md5
            groups[md5].append(m)
            h = _resource_hint(self.resources, "video", m["session"], m["local_id"])
            if h and md5 not in hints:
                hints[md5] = h
        n_full = n_thumb_only = 0
        for md5 in sorted(groups):
            hint = hints.get(md5, {})
            parts = {}
            # mp4
            cand, ncand = self._pick(mp4.get(md5, []), hint.get("video_size"),
                                     prefer=lambda c: not c.get("raw"))
            if not cand:
                parts["video"] = {"state": "missing", "reason": "mp4_not_cached"}
            else:
                rel = self._rel("media", "videos", f"{md5}.mp4")
                try:
                    rec = self._copy_stable(cand["path"], rel)
                    srcmeta = {"kind": "msg_video", "rel": cand["rel"], "size": cand["size"],
                               "mtime_ns": cand["mtime_ns"], "candidates": ncand,
                               "raw_suffix": bool(cand.get("raw"))}
                    item_id = f"video:{md5}:video"
                    self.items[item_id] = {
                        "id": item_id, "kind": "video", "role": "video", "state": "avail",
                        "md5": md5, "rel": rel, "format": "mp4", "size": rec["size"],
                        "sha256": rec["sha256"], "transcoded": False, "source": srcmeta}
                    parts["video"] = {"state": "avail", "rel": rel, "item": item_id,
                                      "format": "mp4", "size": rec["size"], "source": srcmeta}
                except OSError as e:
                    parts["video"] = {"state": "error", "reason": f"video_copy_failed: {type(e).__name__}",
                                      "source_rel": cand["rel"]}
            # thumb
            tcand, tn = self._pick(th.get(md5, []), hint.get("thumb_size"),
                                   prefer=lambda c: c.get("style") == "thumb")
            if not tcand:
                parts["thumb"] = {"state": "missing", "reason": "video_thumb_not_cached"}
            else:
                rel = self._rel("media", "videos", "thumbs", f"{md5}.jpg")
                try:
                    tdata, tst, tstable = self._read_stable(tcand["path"])
                    self._watch_source(tcand["path"], tst)
                    okp, tw, thh, method = _probe_image(tdata, "jpg")
                    if not okp:
                        parts["thumb"] = {"state": "error", "reason": "thumb_decode_failed",
                                          "source_rel": tcand["rel"]}
                    else:
                        rec = self._write_bytes(rel, tdata)
                        srcmeta = {"kind": "msg_video_thumb", "rel": tcand["rel"],
                                   "size": tcand["size"], "mtime_ns": tcand["mtime_ns"],
                                   "candidates": tn}
                        item_id = f"video:{md5}:thumb"
                        self.items[item_id] = {
                            "id": item_id, "kind": "video", "role": "thumb", "state": "avail",
                            "md5": md5, "rel": rel, "format": "jpg", "size": rec["size"],
                            "sha256": rec["sha256"], "width": tw, "height": thh,
                            "transcoded": False, "source": srcmeta}
                        parts["thumb"] = {"state": "avail", "rel": rel, "item": item_id,
                                          "format": "jpg", "width": tw, "height": thh,
                                          "size": rec["size"], "source": srcmeta}
                except OSError as e:
                    parts["thumb"] = {"state": "error", "reason": f"thumb_read_failed: {type(e).__name__}"}
            va = parts.get("video", {}).get("state") == "avail"
            ta = parts.get("thumb", {}).get("state") == "avail"
            verr = parts.get("video", {}).get("state") == "error" or parts.get("thumb", {}).get("state") == "error"
            if va:
                state = "avail"; primary = parts["video"]["rel"]
            elif ta:
                state = "partial"; primary = parts["thumb"]["rel"]
            elif verr:
                state = "error"; primary = None
            else:
                state = "missing"; primary = None
            if state == "avail":
                n_full += 1
            elif state == "partial":
                n_thumb_only += 1
            ids = [parts[r]["item"] for r in ("video", "thumb") if parts.get(r, {}).get("item")]
            self.by_md5["video"][md5] = {r: parts.get(r, {}).get("item") for r in ("video", "thumb")}
            for m in groups[md5]:
                e = {"kind": "video", "md5": md5, "state": state, "primary": primary,
                     "video": parts.get("video", {}).get("rel") if va else None,
                     "thumb": parts.get("thumb", {}).get("rel") if ta else None,
                     "playable": va, "thumb_only": (state == "partial"),
                     "items": ids, "parts": parts,
                     "create_time": m["create_time"],
                     "resource": _resource_hint(self.resources, "video", m["session"], m["local_id"])}
                bad = {r: parts[r].get("reason") for r in ("video", "thumb")
                       if parts[r].get("state") in ("error", "missing")}
                if bad:
                    e["errors"] = bad
                self.by_message[m["key"]] = e
        self.video_md5_count = len(groups)
        self.log(f"视频：{len(msgs)} 条 → {len(groups)} 个 md5；含 mp4 {n_full}，仅缩略图 {n_thumb_only}，"
                 f"其余 {len(groups) - n_full - n_thumb_only} 个")

    # ---------- 阶段：文件 ----------
    def stage_files(self):
        msgs = self.msgs["file"]
        idx = self.file_index
        copied_by_path = {}
        n_avail = n_missing = n_error = n_dedup = n_multi = n_size_mismatch = 0
        for m in msgs:
            fn = m.get("file_fn")
            title = m.get("file_title")
            names = _dedupe([n for n in (fn, _clean_filename(fn) if fn else None,
                                         title, _clean_filename(title) if title else None) if n])
            hint = _resource_hint(self.resources, "file", m["session"], m["local_id"]) or {}
            expected = hint.get("max_size")
            cands = []
            via = ""
            if fn and fn in idx["raw"]:
                cands = idx["raw"][fn]; via = "raw"
            if not cands:
                for nm in names:
                    cl = _clean_filename(nm)
                    if cl in idx["clean"]:
                        cands = idx["clean"][cl]; via = "clean"; break
            if not cands:
                for nm in names:
                    if nm.lower() in idx["low_raw"]:
                        cands = idx["low_raw"][nm.lower()]; via = "raw_lower"; break
            if not cands:
                for nm in names:
                    cl = _clean_filename(nm).lower()
                    if cl in idx["low_clean"]:
                        cands = idx["low_clean"][cl]; via = "clean_lower"; break
            # 显示名：优先 pid 清洗名，其次 XML title 清洗名
            display_name = None
            if fn:
                display_name = _clean_filename(fn)
            if not display_name and title:
                display_name = _clean_filename(title)
            if not display_name and cands:
                display_name = cands[0]["clean"]
            if not cands:
                reason = "no_filename" if not names else "file_not_found_in_msg_file"
                n_missing += 1
                self.by_message[m["key"]] = {
                    "kind": "file", "state": "missing", "primary": None,
                    "name": display_name, "reason": reason,
                    "expected_size": expected, "create_time": m["create_time"],
                    "resource": hint or None}
                continue
            # 唯一化（去掉同名多路径的重复候选，按 path）
            uniq = {}
            for c in cands:
                uniq.setdefault(c["path"], c)
            cands2 = list(uniq.values())
            if expected:
                sm = [c for c in cands2 if c["size"] == expected]
                if sm:
                    cands2 = sm
                    via += "+size"
            if len(cands2) > 1:
                cands2.sort(key=lambda c: (abs(int(c["mtime_ns"] // 1_000_000_000) - int(m["create_time"] or 0)),
                                            c["rel"]))
                via += "+mtime"
                n_multi += 1
            pick = cands2[0]
            size_ok = (pick["size"] == expected) if expected else None
            if size_ok is False:
                n_size_mismatch += 1
            display_name = display_name or pick["clean"]
            safe = _safe_filename(display_name)
            src_abs = pick["path"]
            if src_abs in copied_by_path:
                item = self.items[copied_by_path[src_abs]]
                n_dedup += 1
                e = {"kind": "file", "state": "avail", "primary": item["rel"],
                     "name": display_name, "safe_name": safe, "item": item["id"],
                     "file_id": item["file_id"], "size": item["size"],
                     "sha256": item["sha256"], "expected_size": expected,
                     "size_matches": size_ok, "deduped": True, "create_time": m["create_time"],
                     "resource": hint or None}
                self.by_message[m["key"]] = e
                self.by_file_name.setdefault(display_name, []).append(m["key"])
                n_avail += 1
                continue
            file_id = "f_" + hashlib.sha1(pick["rel"].lower().encode("utf-8")).hexdigest()[:10]
            rel = self._rel("media", "files", f"{file_id}__{safe}")
            try:
                rec = self._copy_stable(src_abs, rel)
            except OSError as e:
                n_error += 1
                self.by_message[m["key"]] = {
                    "kind": "file", "state": "error", "primary": None,
                    "name": display_name, "reason": f"file_copy_failed: {type(e).__name__}",
                    "source_rel": pick["rel"], "expected_size": expected,
                    "create_time": m["create_time"]}
                continue
            srcmeta = {"kind": "msg_file", "rel": pick["rel"], "size": pick["size"],
                       "mtime_ns": pick["mtime_ns"], "candidates": len(cands)}
            item = {"id": f"file:{file_id}", "kind": "file", "state": "avail",
                    "file_id": file_id, "rel": rel, "name": display_name, "safe_name": safe,
                    "format": (os.path.splitext(safe)[1][1:].lower() or "bin"),
                    "size": rec["size"], "sha256": rec["sha256"], "source": srcmeta}
            self.items[item["id"]] = item
            copied_by_path[src_abs] = item["id"]
            self.by_message[m["key"]] = {
                "kind": "file", "state": "avail", "primary": rel,
                "name": display_name, "safe_name": safe, "item": item["id"],
                "file_id": file_id, "size": rec["size"], "sha256": rec["sha256"],
                "expected_size": expected, "size_matches": size_ok,
                "deduped": False, "create_time": m["create_time"],
                "match": {"via": via, "candidates": len(cands2)},
                "resource": hint or None}
            self.by_file_name.setdefault(display_name, []).append(m["key"])
            n_avail += 1
        self.file_counts = {"messages": len(msgs), "avail": n_avail, "missing": n_missing,
                            "error": n_error, "deduped_messages": n_dedup,
                            "multi_candidate": n_multi, "size_mismatch": n_size_mismatch,
                            "unique_items": len(copied_by_path)}
        self.log(f"文件：{len(msgs)} 条 → 命中 {n_avail}（独立文件 {len(copied_by_path)}，"
                 f"复用 {n_dedup}），缺失 {n_missing}，错误 {n_error}，"
                 f"多在多候选中按大小/时间取舍 {n_multi}")

    # ---------- 阶段：语音 ----------
    def stage_voices(self):
        msgs = self.msgs["voice"]
        rows, vstats = _load_voice_rows(self.decrypted_dir)
        self.voice_rows = rows
        self.voice_stats = vstats
        matched_keys = set()
        n_ok = n_missing = n_err = 0
        for m in msgs:
            key = (m["session"], m["local_id"])
            row = rows.get(key)
            if not row:
                n_missing += 1
                self.by_message[m["key"]] = {
                    "kind": "voice", "state": "missing", "primary": None,
                    "reason": "no_voice_row", "duration_declared_ms": m.get("declared_ms"),
                    "create_time": m["create_time"]}
                continue
            matched_keys.add(key)
            blob = row["voice_data"]
            if not blob:
                n_err += 1
                self.by_message[m["key"]] = {
                    "kind": "voice", "state": "error", "primary": None,
                    "reason": "empty_voice_data", "create_time": m["create_time"]}
                continue
            fmt = _magic_format(blob)
            try:
                t = time.time()
                if fmt == "silk_v3":
                    wav = _silk_to_wav_bytes(blob)
                    trans = {"from": "silk_v3", "tool": "pysilk", "sample_rate": 24000}
                elif fmt == "opus_raw_v1":
                    if not self.ffmpeg:
                        raise RuntimeError("ffmpeg_not_found")
                    wav, layout, odur = _opus_to_wav_bytes(blob, self.ffmpeg, os.path.join(self._tmp, "voice"))
                    trans = {"from": "opus_raw_v1", "tool": "ogg+ffmpeg",
                             "sample_rate": 24000, "frame_layout": layout,
                             "opus_frames": len(_parse_opus_raw_v1(bytes(blob))[0] or [])}
                elif fmt == "amr":
                    if not self.ffmpeg:
                        raise RuntimeError("ffmpeg_not_found")
                    amr = os.path.join(self._tmp, "voice", f"voice_{m['local_id']}.amr")
                    with open(amr, "wb") as f:
                        f.write(_strip_voice_prefix(blob))
                    wp = amr[:-4] + ".wav"
                    r = _run_ffmpeg([self.ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                                     "-i", amr, "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", wp])
                    if r.returncode != 0:
                        raise RuntimeError("amr_ffmpeg_failed")
                    with open(wp, "rb") as f:
                        wav = f.read()
                    trans = {"from": "amr", "tool": "ffmpeg", "sample_rate": 24000}
                else:
                    raise ValueError(f"unsupported_voice_format({fmt})")
                wi = _wav_info(wav)
                if wi["frames"] <= 0 or wi["sample_rate"] != 24000:
                    raise ValueError("wav_invalid")
            except Exception as e:  # noqa: BLE001
                n_err += 1
                self.by_message[m["key"]] = {
                    "kind": "voice", "state": "error", "primary": None,
                    "reason": f"voice_decode_failed: {type(e).__name__}: {e}"[:300],
                    "source_format": fmt, "create_time": m["create_time"]}
                continue
            sh = hashlib.md5(m["session"].encode("utf-8")).hexdigest()[:12]
            rel = self._rel("media", "voices", f"{sh}_{m['local_id']}.wav")
            if rel in self._used_voice_rels:
                rel = self._rel("media", "voices", f"{sh}_{m['local_id']}_{m['key'].__hash__() & 0xffff:04x}.wav")
            self._used_voice_rels.add(rel)
            rec = self._write_bytes(rel, wav)
            item_id = f"voice:{m['key']}"
            declared = m.get("declared_ms")
            self.items[item_id] = {
                "id": item_id, "kind": "voice", "state": "avail", "rel": rel,
                "format": "wav", "size": rec["size"], "sha256": rec["sha256"],
                "duration_ms": wi["duration_ms"], "declared_ms": declared,
                "wav": wi, "transcode": trans,
                "source": {"kind": "media_0.db", "db": "message/media_0.db",
                           "session": m["session"], "local_id": m["local_id"],
                           "svr_id": str(row.get("svr_id") or ""),
                           "chat_name_id": row.get("chat_name_id"),
                           "data_index": row.get("data_index")}}
            self.by_message[m["key"]] = {
                "kind": "voice", "state": "avail", "primary": rel,
                "duration_ms": wi["duration_ms"], "duration_declared_ms": declared,
                "format": "wav", "size": rec["size"], "item": item_id,
                "transcoded_from": trans["from"], "create_time": m["create_time"]}
            n_ok += 1
        orphan_rows = [k for k in rows if k not in matched_keys and k[0] is not None]
        self.voice_counts = {"messages": len(msgs), "avail": n_ok, "missing": n_missing,
                             "error": n_err, "voiceinfo_rows": vstats.get("rows"),
                             "matched_rows": len(matched_keys),
                             "orphan_rows_not_in_message_scope": max(0, len(rows) - len(matched_keys)),
                             "prefixes": vstats.get("prefixes")}
        self.log(f"语音：{len(msgs)} 条 → 成功 {n_ok}（WAV），缺失 {n_missing}，失败 {n_err}；"
                 f"VoiceInfo 共 {vstats.get('rows')} 行，类型 {vstats.get('prefixes')}")

    # ---------- 阶段：表情 ----------
    def stage_emojis(self):
        t0 = time.time()
        msgs = self.msgs["emoji"]
        groups = collections.defaultdict(list)
        no_md5 = 0
        for m in msgs:
            md5 = m.get("md5")
            if not md5:
                no_md5 += 1
                self.by_message[m["key"]] = {"kind": "emoji", "state": "missing",
                                             "primary": None, "reason": "no_md5_in_xml",
                                             "create_time": m["create_time"]}
                continue
            groups[md5].append(m)
        # 解密每个命中 md5
        emoji_items = {}   # md5 → (entry base)
        pending = []
        n_hit_ok = n_hit_err = 0
        for md5 in sorted(groups):
            cands = self.emoji_index.get(md5, [])
            if not cands:
                continue
            dec = None
            fmt = None
            used = None
            errs = []
            for cand in cands:
                try:
                    data, st, stable = self._read_stable(cand["path"])
                    self._watch_source(cand["path"], st)
                except OSError as e:
                    errs.append(f"read:{type(e).__name__}")
                    continue
                if not self.emoji_key:
                    errs.append("no_emoji_key")
                    break
                plain, fmt = _decrypt_emoji_bytes(data, self.emoji_key)
                if plain is not None:
                    dec = plain
                    used = cand
                    break
                errs.append(fmt)
            if dec is None:
                n_hit_err += 1
                emoji_items[md5] = {"state": "error", "reason": "emoji_decrypt_failed",
                                    "errors": errs[:4],
                                    "sources": [c["rel"] for c in cands[:3]]}
                continue
            srcmeta = {"kind": "emoticon_cache", "rel": used["rel"], "size": used["size"],
                       "mtime_ns": used["mtime_ns"], "tag": used["tag"],
                       "candidates": len(cands)}
            if fmt == "wxgf":
                raw_rel = self._rel("media", "emoji", "raw", f"{md5}.wxgf")
                raw_rec = self._write_bytes(raw_rel, dec) if self.keep_wxgf_raw else None
                if not self.transcode_wxgf:
                    emoji_items[md5] = {"state": "unsupported", "reason": "wxgf_transcode_disabled",
                                        "raw_rel": raw_rel if raw_rec else None,
                                        "raw_size": raw_rec["size"] if raw_rec else None,
                                        "raw_sha256": raw_rec["sha256"] if raw_rec else None,
                                        "source": srcmeta}
                    n_hit_err += 1
                    continue
                if not self.ffmpeg:
                    emoji_items[md5] = {"state": "unsupported", "reason": "ffmpeg_not_found",
                                        "raw_rel": raw_rel if raw_rec else None,
                                        "raw_size": raw_rec["size"] if raw_rec else None,
                                        "raw_sha256": raw_rec["sha256"] if raw_rec else None,
                                        "source": srcmeta}
                    n_hit_err += 1
                    continue
                payload = _hevc_payload(dec)
                if not payload:
                    emoji_items[md5] = {"state": "error", "reason": "wxgf_hevc_payload_not_found",
                                        "raw_rel": raw_rel if raw_rec else None,
                                        "raw_size": raw_rec["size"] if raw_rec else None,
                                        "raw_sha256": raw_rec["sha256"] if raw_rec else None,
                                        "source": srcmeta}
                    n_hit_err += 1
                    continue
                hevc_path = os.path.join(self._tmp, "hevc", f"emoji_{md5}.hevc")
                with open(hevc_path, "wb") as f:
                    f.write(payload)
                out_rel = self._rel("media", "emoji", f"{md5}.jpg")
                pending.append({"key": md5, "hevc": hevc_path, "out_rel": out_rel,
                                "meta": {"md5": md5, "source": srcmeta, "raw_rel": raw_rel if raw_rec else None,
                                         "raw_size": raw_rec["size"] if raw_rec else None,
                                         "raw_sha256": raw_rec["sha256"] if raw_rec else None}})
                emoji_items[md5] = {"state": "pending", "source": srcmeta,
                                    "raw_rel": raw_rel if raw_rec else None,
                                    "raw_size": raw_rec["size"] if raw_rec else None,
                                    "raw_sha256": raw_rec["sha256"] if raw_rec else None}
                continue
            # 可显示
            okp, w, h, method = _probe_image(dec, fmt)
            if not okp:
                emoji_items[md5] = {"state": "error", "reason": f"emoji_decode_failed({fmt})",
                                    "source": srcmeta}
                n_hit_err += 1
                continue
            rel = self._rel("media", "emoji", f"{md5}.{fmt}")
            rec = self._write_bytes(rel, dec)
            item_id = f"emoji:{md5}"
            self.items[item_id] = {
                "id": item_id, "kind": "emoji", "state": "avail", "md5": md5,
                "rel": rel, "format": fmt, "size": rec["size"], "sha256": rec["sha256"],
                "width": w, "height": h, "transcoded": False, "source_format": fmt,
                "source": srcmeta, "method": f"aes128cbc_{method}"}
            emoji_items[md5] = {"state": "avail", "rel": rel, "item": item_id,
                                "format": fmt, "size": rec["size"], "width": w, "height": h,
                                "transcoded": False, "source_format": fmt, "source": srcmeta}
            n_hit_ok += 1

        # 并行转码 wxgf 表情
        if pending:
            self.log(f"表情 wxgf 转码：{len(pending)} 个（workers={self.workers}）")
            self._run_emoji_transcodes(pending, emoji_items)

        # 组装 by_message
        for md5 in sorted(groups):
            base = emoji_items.get(md5)
            if base is None:
                for m in groups[md5]:
                    self.by_message[m["key"]] = {
                        "kind": "emoji", "md5": md5, "state": "missing", "primary": None,
                        "reason": "not_in_local_emoji_cache", "items": [],
                        "create_time": m["create_time"]}
                self.by_md5["emoji"][md5] = None
                continue
            st = base.get("state")
            self.by_md5["emoji"][md5] = base.get("item") if st == "avail" else None
            for m in groups[md5]:
                e = {"kind": "emoji", "md5": md5, "state": st,
                     "primary": base.get("rel"), "format": base.get("format"),
                     "transcoded": bool(base.get("transcoded")),
                     "source_format": base.get("source_format"),
                     "raw_rel": base.get("raw_rel"),
                     "items": [base["item"]] if base.get("item") else [],
                     "create_time": m["create_time"]}
                if st != "avail":
                    e["reason"] = base.get("reason") or "unknown"
                if base.get("width"):
                    e["width"] = base["width"]; e["height"] = base["height"]
                self.by_message[m["key"]] = e
        self.emoji_counts = {
            "messages": len(msgs), "unique_md5": len(groups),
            "md5_hit_cache": sum(1 for md5 in groups if self.emoji_index.get(md5)),
            "md5_avail": sum(1 for v in emoji_items.values() if v.get("state") == "avail"),
            "md5_error": sum(1 for v in emoji_items.values() if v.get("state") in ("error", "unsupported")),
            "no_md5": no_md5,
        }
        self.timings["emojis_decrypt"] = round(time.time() - t0, 2)
        self.log(f"表情：{len(msgs)} 条 / {len(groups)} md5；缓存命中 {self.emoji_counts['md5_hit_cache']}，"
                 f"解密成功 {self.emoji_counts['md5_avail']}，失败 {self.emoji_counts['md5_error']}")

    def _run_emoji_transcodes(self, pending, emoji_items):
        t0 = time.time()
        pending = [p for p in pending if os.path.isfile(p["hevc"])]

        def work(p):
            try:
                r = _run_ffmpeg([self.ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                                 "-f", "hevc", "-i", p["hevc"], "-frames:v", "1",
                                 "-q:v", "2", os.path.join(self.out_dir, p["out_rel"].replace("/", os.sep))],
                                timeout=120)
                return p, (r.returncode == 0), (r.stderr or "").strip()[:200]
            except Exception as e:  # noqa: BLE001
                return p, False, f"{type(e).__name__}: {e}"

        done = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.workers) as ex:
            for p, ok, err in ex.map(work, pending):
                done += 1
                md5 = p["key"]
                meta = p["meta"]
                out_abs = os.path.join(self.out_dir, p["out_rel"].replace("/", os.sep))
                base = emoji_items[md5]
                if ok and os.path.isfile(out_abs) and os.path.getsize(out_abs) > 0:
                    with open(out_abs, "rb") as f:
                        jpg = f.read()
                    okp, w, h, method = _probe_image(jpg, "jpg")
                    if not okp:
                        try:
                            os.remove(out_abs)
                        except OSError:
                            pass
                        base.update({"state": "error", "reason": "wxgf_transcode_invalid_jpeg"})
                    else:
                        rec = {"size": len(jpg), "sha256": _sha256_bytes(jpg)}
                        self.written[p["out_rel"]] = rec
                        item_id = f"emoji:{md5}"
                        self.items[item_id] = {
                            "id": item_id, "kind": "emoji", "state": "avail", "md5": md5,
                            "rel": p["out_rel"], "format": "jpg", "size": rec["size"],
                            "sha256": rec["sha256"], "width": w, "height": h,
                            "transcoded": True, "source_format": "wxgf",
                            "transcode": "ffmpeg_hevc_first_frame",
                            "raw_rel": meta.get("raw_rel"), "raw_size": meta.get("raw_size"),
                            "raw_sha256": meta.get("raw_sha256"),
                            "source": meta["source"], "method": "aes128cbc+ffmpeg_hevc_first_frame"}
                        base.update({"state": "avail", "rel": p["out_rel"], "item": item_id,
                                     "format": "jpg", "size": rec["size"], "width": w,
                                     "height": h, "transcoded": True, "source_format": "wxgf"})
                else:
                    try:
                        if os.path.isfile(out_abs) and os.path.getsize(out_abs) == 0:
                            os.remove(out_abs)
                    except OSError:
                        pass
                    base.update({"state": "error",
                                 "reason": f"wxgf_transcode_failed: {err or 'ffmpeg'}"[:300]})
                try:
                    os.remove(p["hevc"])
                except OSError:
                    pass
        self.timings["emojis_transcode"] = round(time.time() - t0, 2)
        self.log(f"表情 wxgf 转码完成：{done} 个（{self.timings['emojis_transcode']}s）")

    # ---------- 收尾：counts / index / manifest ----------
    def build_index_obj(self):
        by_kind = {}
        tot = collections.Counter()
        for kind in ("image", "video", "voice", "file", "emoji"):
            entries = [v for v in self.by_message.values() if v.get("kind") == kind]
            c = collections.Counter(v.get("state") for v in entries)
            for st in STATE_ORDER:
                tot[st] += c.get(st, 0)
            ck = {"messages": len(entries)}
            for st in STATE_ORDER:
                ck[st] = c.get(st, 0)
            if kind == "image":
                roles = {r: collections.Counter() for r in ("thumb", "mid", "orig")}
                for v in entries:
                    for r in ("thumb", "mid", "orig"):
                        roles[r][(v.get("parts", {}).get(r) or {}).get("state")] += 1
                ck["artifacts"] = {r: {st: roles[r].get(st, 0) for st in ("avail", "missing", "error", "unsupported", "skipped")}
                                   for r in ("thumb", "mid", "orig")}
                ck["transcoded_orig"] = sum(1 for v in entries
                                            if (v.get("parts", {}).get("orig") or {}).get("transcoded"))
                ck["unique_md5"] = len(self.by_md5["image"])
            elif kind == "video":
                ck["playable"] = sum(1 for v in entries if v.get("state") == "avail")
                ck["thumb_only"] = sum(1 for v in entries if v.get("state") == "partial")
                ck["thumb_avail"] = sum(1 for v in entries if v.get("thumb"))
                ck["unique_md5"] = len(self.by_md5["video"])
            elif kind == "voice":
                ck["transcoded_from_silk"] = sum(1 for v in entries if v.get("transcoded_from") == "silk_v3")
                ck["transcoded_from_opus"] = sum(1 for v in entries if v.get("transcoded_from") == "opus_raw_v1")
                ck["declared_ms_sum"] = sum(int(v.get("duration_declared_ms") or 0) for v in entries)
                ck["wav_duration_ms_sum"] = sum(int(v.get("duration_ms") or 0) for v in entries)
            elif kind == "file":
                ck.update({"unique_files": len([k for k in self.items if k.startswith("file:")]),
                           "multi_candidate": getattr(self, "file_counts", {}).get("multi_candidate", 0),
                           "size_mismatch": getattr(self, "file_counts", {}).get("size_mismatch", 0),
                           "deduped_messages": getattr(self, "file_counts", {}).get("deduped_messages", 0)})
            elif kind == "emoji":
                ck.update({"unique_md5": len(self.by_md5["emoji"]),
                           "md5_avail": sum(1 for v in self.by_md5["emoji"].values() if v),
                           "transcoded_from_wxgf": sum(1 for v in entries if v.get("transcoded"))})
            by_kind[kind] = ck
        items_by_kind = collections.Counter(v["kind"] for v in self.items.values())
        av_ok = sum(1 for a in self.avatars if a.get("state") == "avail")
        av_err = sum(1 for a in self.avatars if a.get("state") != "avail")
        total_bytes = sum(v["size"] for v in self.written.values())
        counts = {
            "messages": {
                "total_rows_all_types": self.msg_stats_in["total_rows"],
                "media_related_loaded": sum(self.msg_counts_in_scope.values()) + self.msg_stats_in["cutoff_excluded"],
                "cutoff_excluded": self.msg_stats_in["cutoff_excluded"],
                "in_scope": sum(self.msg_counts_in_scope.values()),
                "in_snapshot": sum(self.msg_counts.values()),
                "sample_per_kind": self.sample,
                "by_kind": {k: self.msg_counts.get(k, 0) for k in ("image", "video", "voice", "file", "emoji")},
                "in_scope_by_kind": {k: self.msg_counts_in_scope.get(k, 0) for k in ("image", "video", "voice", "file", "emoji")},
                "duplicate_keys_dropped": self.msg_stats_in["duplicate_keys"],
            },
            "by_kind": by_kind,
            "totals": {st: tot.get(st, 0) for st in STATE_ORDER},
            "items": {"total": len(self.items),
                      "by_kind": {k: int(items_by_kind.get(k, 0)) for k in ("image", "video", "voice", "file", "emoji")}},
            "media_files": {"total": len(self.written), "bytes": total_bytes,
                            "sha256_manifest": "media/files.sha256"},
            "avatars": {"total_in_db": self.avatar_meta.get("rows"),
                        "processed": len(self.avatars), "avail": av_ok, "error": av_err},
            "source_scan": {"dat": self.dat_stats, "video": self.video_stats,
                            "file": self.file_stats, "emoji_cache": self.emoji_stats},
        }
        return counts

    def consistency_info(self):
        """源一致性观察：构建前后 msg 目录树 + 被读/复制源是否变化 + 重试。"""
        changed = []
        for p, rec in self.sources.items():
            try:
                st = os.stat(p)
                if st.st_size != rec["size"] or st.st_mtime_ns != rec["mtime_ns"]:
                    changed.append(rec["rel"])
            except OSError:
                changed.append(rec["rel"] + " (gone)")
        tree_changed = {}
        if self.tree_pre and self.tree_post:
            for sub in self.tree_pre:
                a = self.tree_pre[sub]; b = self.tree_post.get(sub, {})
                if a != b:
                    tree_changed[sub] = {"pre": a, "post": b}
        return {
            "method": "读取/复制前后比较 (size, mtime_ns)，变化重试；sha256 对快照副本计算",
            "msg_tree_pre": self.tree_pre,
            "msg_tree_pre_at": getattr(self, "tree_pre_at", None),
            "msg_tree_post": self.tree_post,
            "msg_tree_post_at": getattr(self, "tree_post_at", None),
            "msg_tree_changed_during_build": tree_changed,
            "sources_watched": len(self.sources),
            "sources_changed_after_use": changed[:200],
            "sources_changed_count": len(changed),
            "read_retries": self.read_retries,
            "copy_retries": self.copy_retries,
            "unstable_sources": self.unstable_sources[:50],
            "unstable_count": len(self.unstable_sources),
            "db_checks": {
                "head_image": {"db_stable": self.avatar_meta.get("db_stable")},
                "media_0": {"db_stable": self.voice_stats.get("db_stable") if self.voice_stats else None},
            },
        }

    def write_outputs(self, counts, consistency, timings):
        gen_iso = _now_iso()
        by_kind_for_index = counts["by_kind"]
        source = {
            "snapshot_kind": "media",
            "decrypted_dir": self.decrypted_dir,
            "report_dir": self.report_dir,
            "msg_dir": self.msg_dir,
            "msg_dir_read_only": True,
            "account_dir_name": self.account_dir_name,
            "owner": self.owner,
            "report_meta": self.report_meta,
            "ffmpeg": self.ffmpeg,
            "tool": "微信取证-GUI版/app/workbench/media_snapshot.py",
            "tool_version": TOOL_VERSION,
        }
        key_design = {
            "message_key": "<session_username>|<local_id>",
            "message_key_note": "local_id 仅在会话内唯一，必须带 session；与 raw 消息的 (session,local_id) 一致",
            "item_id": "image:<md5>:<thumb|mid|orig> / video:<md5>:<video|thumb> / voice:<message_key> / file:<file_id> / emoji:<md5>",
            "by_message": "message_key → {kind,state,primary,...}；primary 为相对快照根目录的路径（media/…），缺失为 null",
            "by_md5": "md5 → item id；同一媒体只存一份，多条消息可指向同一 item",
            "path_base": "snapshot_root",
            "media_base": "media/",
            "files": "files/<fileId>__<safeName>；fileId 由 msg/file 源相对路径 sha1[:10] 派生（稳定、避免同名冲突）",
            "avatars": "avatars/<safe_username>.<ext>",
            "split_per_message": "每个 by_message 条目都有 state（avail/partial/missing/error/unsupported）、reason/errors 与 parts",
        }
        notes = [
            "missing/error 仅表示本次离线快照未包含/未读出，不代表对方删除、过期或服务器无此文件。",
            "图片优先 _t 缩略图作为 primary；原图单独在 parts.orig（jpg/png 原样；wxgf 用 ffmpeg 转首帧 JPEG，transcoded=true）；没有可显示的图时不伪造占位文件。",
            "视频：state=partial 表示仅有缩略图；state=avail 表示有可播放 mp4（primary=mp4 路径）。",
            "文件：名称取 packed_info_data 文件名，缺失时回退 message_content <title>；输出名按 _clean_filename + Windows 安全清洗；同名多路径按 resource 大小/时间择一并记 match。",
            "表情：cache/Emoticon 与 business/emoticon 的 AES-128-CBC 解密（key=IV）；wxgf 转首帧 JPEG，原始 wxgf 保留在 emoji/raw/ 并记 raw_rel。",
            "图片 V2 密钥由 image_decrypt.derive_image_keys 派生；本模块先试派生 xor_key（当前为 34）并做完整解码校验（现有 decrypt_v2_win 先试 0x04 且只验 JPEG 头，可能返回错键的“头合法”图）。",
            "语音：SILK_V3 用 pysilk 转 24k/16bit/单声道 WAV；#!OPUS_RAW_V1 解析长度前缀帧 → Ogg Opus → ffmpeg。",
            "resource 的 size/status 只作最后已知状态参考；可用性以本次实际副本/解码结果为准。",
            "live msg 目录仍在变化：先清点、再读取/复制（前后 stat 校验、变化重试），sha256 针对快照副本计算；未被消息引用的 live 文件不进入快照。",
            "本快照只读、离线自包含；未打包 ZIP（由上层还原包接入）。",
        ]
        index = {
            "schema": SCHEMA,
            "schema_version": 1,
            "generated_at": gen_iso,
            "generated_at_epoch": int(time.time()),
            "cutoff": self.cutoff,
            "tool_version": TOOL_VERSION,
            "snapshot": {"name": os.path.basename(self.out_dir), "media_base": "media/",
                         "path_base": "snapshot_root", "index_path": "media/index.json"},
            "account": {"owner": self.owner, "account_dir_name": self.account_dir_name},
            "source": source,
            "key_design": key_design,
            "states": {
                "avail": "快照内已有可显示/可播放/可打开的文件",
                "partial": "仅有部分媒体（视频：只有缩略图、无可播放 mp4）",
                "missing": "源中未发现对应媒体文件/引用（不表示对方删除）",
                "error": "发现源文件/引用但解密、转码或复制失败（详见 reason/errors）",
                "unsupported": "存在源但当前配置不转码/不支持格式（如禁用 wxgf 转码）",
            },
            "scope": {
                "cutoff": self.cutoff,
                "sample_per_kind": self.sample,
                "in_scope_by_kind": counts["messages"]["in_scope_by_kind"],
                "in_snapshot_by_kind": counts["messages"]["by_kind"],
                "in_scope_total": counts["messages"]["in_scope"],
                "in_snapshot_total": counts["messages"]["in_snapshot"],
                "media_related_loaded": counts["messages"]["media_related_loaded"],
                "cutoff_excluded": counts["messages"]["cutoff_excluded"],
                "total_rows_all_types": counts["messages"]["total_rows_all_types"],
            },
            "counts": counts,
            "by_message": self.by_message,
            "items": self.items,
            "by_md5": self.by_md5,
            "by_file_name": self.by_file_name,
            "avatars": self.avatars,
            "avatar_by_username": self.avatar_by_username,
            "notes": notes,
        }
        index_path = os.path.join(self.out_dir, "media", "index.json")
        with open(index_path, "w", encoding="utf-8") as f:
            json.dump(index, f, ensure_ascii=False, separators=(",", ":"))
        index_size = os.path.getsize(index_path)
        index_sha = _sha256_file(index_path)

        # files.sha256（所有已写入的媒体文件，含 raw wxgf；不含 index.json / files.sha256）
        lines = [f"{rec['sha256']}  {rel}" for rel, rec in sorted(self.written.items())]
        manifest_text = "\n".join(lines) + ("\n" if lines else "")
        manifest_path = os.path.join(self.out_dir, "media", "files.sha256")
        with open(manifest_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(manifest_text)
        manifest_sha = _sha256_file(manifest_path)

        summary = {
            "schema": SUMMARY_SCHEMA,
            "schema_version": 1,
            "generated_at": gen_iso,
            "elapsed_sec": round(time.time() - self.t0, 2),
            "stage_timings": timings,
            "out_dir": self.out_dir,
            "index": {"path": "media/index.json", "bytes": index_size,
                      "sha256": index_sha, "schema": SCHEMA},
            "sha256_manifest": {"path": "media/files.sha256", "bytes": os.path.getsize(manifest_path),
                                "sha256": manifest_sha, "entries": len(lines)},
            "media_files": {"count": len(self.written),
                            "bytes": sum(v["size"] for v in self.written.values())},
            "counts": counts,
            "scope": index["scope"],
            "source": source,
            "source_consistency": consistency,
            "key_derive_sec": getattr(self, "key_derive_sec", None),
            "extra": {
                "img_unresolved_messages": getattr(self, "img_unresolved", None),
                "img_md5_count": getattr(self, "img_md5_count", None),
                "video_md5_count": getattr(self, "video_md5_count", None),
                "voice_stats": self.voice_stats,
                "voice_counts": getattr(self, "voice_counts", None),
                "file_counts": getattr(self, "file_counts", None),
                "emoji_counts": getattr(self, "emoji_counts", None),
                "dat_index_stats": getattr(self, "dat_index_stats", None),
                "resource_meta": getattr(self, "resource_meta", None),
                "avatar_meta": self.avatar_meta,
                "ffmpeg": self.ffmpeg,
                "workers": self.workers,
                "options": {"include_originals": self.include_originals,
                            "include_mids": self.include_mids,
                            "transcode_wxgf": self.transcode_wxgf,
                            "keep_wxgf_raw": self.keep_wxgf_raw},
            },
            "notes": notes,
        }
        self.summary = summary
        return index, summary

    def write_readme(self, summary):
        c = summary["counts"]
        bk = c["by_kind"]
        lines = [
            "# 微信媒体快照（M1）",
            "",
            f"- 生成时间：{summary['generated_at']}（Asia/Shanghai）",
            f"- 账号：`{summary['source']['account_dir_name']}`",
            f"- 范围：消息 cut-off = {self.cutoff if self.cutoff is not None else '无（全部）'}；"
            f"小样 = {self.sample if self.sample is not None else '否'}",
            "- 只读、离线、自包含；不是 ZIP。索引在 `media/index.json`。",
            "",
            "## 目录",
            "",
            "```",
            "media/",
            "  index.json              # 消息→媒体映射（schema=wechat-media-snapshot/1）",
            "  files.sha256            # 所有媒体副本的 sha256（相对快照根）",
            "  avatars/                # head_image.db 导出的头像",
            "  images/                 # 可显示图片：<md5>_t.<ext> / _h / _orig",
            "  voices/                 # <md5(session)[:12]>_<local_id>.wav",
            "  videos/                 # <md5>.mp4 + thumbs/<md5>.jpg",
            "  files/                  # <fileId>__<safeName>",
            "  emoji/                  # <md5>.<ext>（或转码首帧 .jpg）+ raw/<md5>.wxgf",
            "media_manifest_summary.json  # 构建摘要 + 自检结果",
            "README.md",
            "```",
            "",
            "## 消息键与状态",
            "",
            "- `message_key = \"<session_username>|<local_id>\"`；`by_message[message_key]` 给出"
            " `kind / state / primary / items / parts`（图片、视频）以及 `resource` 提示。",
            "- `primary` 是相对**快照根**的路径（`media/...`）；不可用时为 `null`。",
            "- `state`: `avail` 可用；`partial` 视频仅有缩略图；`missing` 源中无文件/引用；"
            "`error` 解密/转码/复制失败；`unsupported` 有源但不支持/已禁用转码。",
            "- **`missing`/`error` 不代表对方删除或过期**；只表示本次离线快照没有可用的媒体副本。",
            "",
            "## 实际计数（本次构建）",
            "",
            "| 类型 | 消息 | avail | partial | missing | error | unsupported |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
        for k in ("image", "video", "voice", "file", "emoji"):
            v = bk[k]
            lines.append(f"| {k} | {v['messages']} | {v['avail']} | {v['partial']} | {v['missing']} | {v['error']} | {v['unsupported']} |")
        lines += [
            "",
            f"- 媒体副本：{c['media_files']['total']} 个文件 / {c['media_files']['bytes'] / 1024 / 1024:.1f} MiB；"
            f"独立 items {c['items']['total']} 个；头像 {c['avatars']['avail']}/{c['avatars']['processed']}。",
            f"- 自检：`{'通过' if (summary.get('verification') or {}).get('ok') else ('未执行' if summary.get('verification') is None else '未通过，见 summary')}`。",
            "",
            "## 重新构建（示例）",
            "",
            "```powershell",
            "runtime\\python.exe app\\workbench\\media_snapshot.py \\",
            "  --decrypted-dir <decrypted\\wechat\\wxid_...> --report-dir <reports\\wxid_...> \\",
            "  --msg-dir <xwechat_files\\wxid_...\\msg> --out-dir <media_snapshot_m1> --overwrite",
            "runtime\\python.exe app\\workbench\\media_snapshot.py --verify-only --out-dir <media_snapshot_m1>",
            "```",
            "",
            "## 说明",
            "",
            "- 图片 V2 `.dat`：AES + 单字节 XOR；优先 `_t`；原图 jpg/png 原样保存，`wxgf` 用 ffmpeg 转首帧 JPEG"
            "（`transcoded=true`，仅首帧）。",
            "- 语音：SILK→WAV（pysilk）；`#!OPUS_RAW_V1` → Ogg Opus → ffmpeg。",
            "- 文件：`_clean_filename` + Windows 安全清洗，`files/<fileId>__<safeName>`。",
            "- 表情：AES-128-CBC(key=IV) 解密；wxgf 转首帧 JPEG；原始 wxgf 在 `emoji/raw/`。",
            "- 头像：`head_image.db` 全量。",
            "",
        ]
        with open(os.path.join(self.out_dir, "README.md"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

    # ---------- 主流程 ----------
    def run(self):
        self.prepare()
        self.stage("load_messages", self.stage_load)
        self.stage("scan_sources", self.stage_scan)
        self.stage("derive_keys", self.stage_keys)
        self.stage("avatars", self.stage_avatars)
        self.stage("images", self.stage_images)
        self.stage("videos", self.stage_videos)
        self.stage("files", self.stage_files)
        self.stage("voices", self.stage_voices)
        self.stage("emojis", self.stage_emojis)

        self.tree_post = _scan_msg_tree(self.msg_dir)
        self.tree_post_at = _now_iso()
        consistency = self.consistency_info()
        counts = self.build_index_obj()
        timings = dict(self.timings)
        index, summary = self.write_outputs(counts, consistency, timings)
        summary["verification"] = None
        # 自检（读回 index；可选全量 sha256）
        if self.do_verify:
            t = time.time()
            ver = verify_media_snapshot(self.out_dir, verify_hashes=self.verify_hashes)
            ver["elapsed_sec"] = round(time.time() - t, 2)
            summary["verification"] = ver
            summary["stage_timings"]["verify"] = ver["elapsed_sec"]
            self.log(f"自检：{'通过' if ver.get('ok') else '未通过'}（{ver['elapsed_sec']}s）"
                     + ("" if ver.get("ok") else f" problems={ver.get('problems')}"))
        summary["elapsed_sec"] = round(time.time() - self.t0, 2)
        self.write_readme(summary)
        summary_path = os.path.join(self.out_dir, "media_manifest_summary.json")
        with open(summary_path, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
        self.result = summary
        return summary


# ---------------------------------------------------------------------------
# 自检：读回 index，核对文件集合 / sha256 / 抽样图片 / 全部 WAV / 视频与文件存在
# ---------------------------------------------------------------------------
def verify_media_snapshot(out_dir, *, verify_hashes=True, sample_images=30, sample_video_thumbs=20):
    """独立自检（读回 media/index.json）。返回 dict；ok 表示全部硬性检查通过。"""
    t0 = time.time()
    out_dir = _norm(out_dir)
    index_path = os.path.join(out_dir, "media", "index.json")
    problems = []
    if not os.path.isfile(index_path):
        return {"ok": False, "problems": [f"index.json not found: {index_path}"], "elapsed_sec": 0}
    with open(index_path, encoding="utf-8") as f:
        idx = json.load(f)
    items = idx.get("items", {})
    avatars = idx.get("avatars", [])
    by_message = idx.get("by_message", {})
    media_dir = os.path.join(out_dir, "media")

    # 期望文件集合（index 引用）与 sha
    expected = {}
    for it in items.values():
        if it.get("rel"):
            expected[it["rel"]] = it.get("sha256")
        if it.get("raw_rel"):
            expected[it["raw_rel"]] = it.get("raw_sha256")
    for av in avatars:
        if av.get("state") == "avail" and av.get("rel"):
            expected[av["rel"]] = av.get("sha256")
    for bm in by_message.values():
        if bm.get("raw_rel"):
            expected[bm["raw_rel"]] = bm.get("raw_sha256")
        for part in (bm.get("parts") or {}).values():
            if part.get("raw_rel"):
                expected[part["raw_rel"]] = part.get("raw_sha256")
    # 实际文件
    actual = {}
    for dp, _dn, fns in os.walk(media_dir):
        for fn in fns:
            p = os.path.join(dp, fn)
            rel = os.path.relpath(p, out_dir).replace("\\", "/")
            if rel in ("media/index.json", "media/files.sha256"):
                continue
            actual[rel] = os.path.getsize(p)
    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected))
    if missing:
        problems.append(f"index 引用但磁盘缺失 {len(missing)} 个：{missing[:5]}")
    if extra:
        problems.append(f"磁盘存在但 index 未引用 {len(extra)} 个：{extra[:5]}")

    # files.sha256
    manifest = {}
    mp = os.path.join(media_dir, "files.sha256")
    manifest_ok = os.path.isfile(mp)
    if manifest_ok:
        with open(mp, encoding="utf-8") as f:
            for line in f:
                line = line.rstrip("\n")
                if not line:
                    continue
                h, _, rel = line.partition("  ")
                if not rel:
                    problems.append("files.sha256 行格式错误")
                    continue
                manifest[rel] = h
        if set(manifest) != set(actual):
            problems.append(f"files.sha256 条目({len(manifest)}) 与磁盘文件({len(actual)}) 不一致")
        m_bad = [r for r, h in manifest.items() if expected.get(r) and expected[r] != h]
        if m_bad:
            problems.append(f"index 与 files.sha256 的 sha 不一致 {len(m_bad)} 项：{m_bad[:5]}")
    else:
        problems.append("缺 media/files.sha256")

    # 全量 sha256 校验（读回文件重算）
    hash_checked = 0
    hash_mismatch = []
    if verify_hashes:
        for rel in sorted(actual):
            try:
                h = _sha256_file(os.path.join(out_dir, rel.replace("/", os.sep)))
            except OSError as e:
                problems.append(f"读取失败 {rel}: {e}")
                continue
            hash_checked += 1
            want = manifest.get(rel) or expected.get(rel)
            if want and h != want:
                hash_mismatch.append(rel)
        if hash_mismatch:
            problems.append(f"sha256 不符 {len(hash_mismatch)} 项：{hash_mismatch[:5]}")

    # 计数一致性：by_message state 汇总 vs counts.by_kind
    count_problems = []
    for kind in ("image", "video", "voice", "file", "emoji"):
        c = collections.Counter(v.get("state") for v in by_message.values() if v.get("kind") == kind)
        ck = idx.get("counts", {}).get("by_kind", {}).get(kind, {})
        for st in STATE_ORDER:
            if int(ck.get(st, 0)) != c.get(st, 0):
                count_problems.append(f"{kind}.{st}: index={ck.get(st)} actual={c.get(st, 0)}")
    if count_problems:
        problems.append("counts 与 by_message 不一致：" + "; ".join(count_problems[:8]))

    def sample_even(seq, n):
        seq = list(seq)
        if not seq or n <= 0:
            return []
        if len(seq) <= n:
            return seq
        step = len(seq) / float(n)
        out = [seq[int(i * step)] for i in range(n)]
        seen = set()
        res = []
        for x in out:
            k = id(x)
            if k not in seen:
                seen.add(k)
                res.append(x)
        return res

    checks = {}

    # 图片抽样：QImage 真解码 + 尺寸比对
    img_items = [it for it in items.values() if it.get("kind") == "image" and it.get("state") == "avail"]
    img_sample = sample_even(img_items, sample_images)
    img_ok = 0
    img_bad = []
    for it in img_sample:
        p = os.path.join(out_dir, it["rel"].replace("/", os.sep))
        try:
            with open(p, "rb") as f:
                b = f.read()
            ok, w, h, method = _probe_image(b, it.get("format"))
            dim_ok = (it.get("width") in (None, w) and it.get("height") in (None, h))
            if ok and dim_ok:
                img_ok += 1
            else:
                img_bad.append({"rel": it["rel"], "ok": ok, "dims": [w, h],
                                "expected": [it.get("width"), it.get("height")]})
        except OSError as e:
            img_bad.append({"rel": it["rel"], "error": str(e)})
    checks["images_sample"] = {"checked": len(img_sample), "ok": img_ok,
                               "bad": img_bad[:5], "total_image_items": len(img_items)}
    if img_bad:
        problems.append(f"图片抽样解码失败 {len(img_bad)} 张")
    # 所有图片项尺寸字段完整性
    img_nodim = [it["rel"] for it in img_items if not it.get("width") or not it.get("height")]
    checks["images_dims_recorded"] = {"total": len(img_items), "missing_dims": len(img_nodim)}

    # 语音：全部 WAV 读头校验
    voice_items = [it for it in items.values() if it.get("kind") == "voice" and it.get("state") == "avail"]
    wav_ok = 0
    wav_bad = []
    for it in voice_items:
        p = os.path.join(out_dir, it["rel"].replace("/", os.sep))
        try:
            with wave.open(p, "rb") as w:
                ch, sw, rate, nf = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
            wavinfo = it.get("wav") or {}
            good = (ch == 1 and sw == 2 and rate == 24000 and nf > 0
                    and (wavinfo.get("frames") in (None, nf))
                    and abs((nf / float(rate)) * 1000 - (it.get("duration_ms") or 0)) < 2)
            # pysilk 生成的 WAV 正好 44+n*2；ffmpeg 生成的带 LIST 等附加块，允许 >=
            if good and os.path.getsize(p) >= 44 + nf * 2:
                wav_ok += 1
            else:
                wav_bad.append({"rel": it["rel"], "ch": ch, "sw": sw, "rate": rate, "frames": nf})
        except Exception as e:  # noqa: BLE001
            wav_bad.append({"rel": it["rel"], "error": f"{type(e).__name__}: {e}"})
    checks["voices"] = {"checked": len(voice_items), "ok": wav_ok, "bad": wav_bad[:5]}
    if wav_bad:
        problems.append(f"语音 WAV 校验失败 {len(wav_bad)} 个")

    # 视频：mp4 全部存在 + ftyp 头；缩略图抽样解码
    vid_items = [it for it in items.values() if it.get("kind") == "video" and it.get("role") == "video"]
    vid_ok = 0
    vid_bad = []
    for it in vid_items:
        p = os.path.join(out_dir, it["rel"].replace("/", os.sep))
        try:
            with open(p, "rb") as f:
                head = f.read(64)
            good = os.path.getsize(p) == it.get("size") and (b"ftyp" in head or b"moov" in head or b"mdat" in head)
            if good:
                vid_ok += 1
            else:
                vid_bad.append({"rel": it["rel"], "size": os.path.getsize(p)})
        except OSError as e:
            vid_bad.append({"rel": it["rel"], "error": str(e)})
    checks["videos"] = {"checked": len(vid_items), "ok": vid_ok, "bad": vid_bad[:5]}
    if vid_bad:
        problems.append(f"视频 mp4 校验失败 {len(vid_bad)} 个")
    vthumbs = [it for it in items.values() if it.get("kind") == "video" and it.get("role") == "thumb"]
    vt_sample = sample_even(vthumbs, sample_video_thumbs)
    vt_ok = 0
    for it in vt_sample:
        try:
            with open(os.path.join(out_dir, it["rel"].replace("/", os.sep)), "rb") as f:
                b = f.read()
            ok, w, h, _m = _probe_image(b, "jpg")
            if ok and (it.get("width") in (None, w)):
                vt_ok += 1
        except OSError:
            pass
    checks["video_thumbs_sample"] = {"checked": len(vt_sample), "ok": vt_ok, "total": len(vthumbs)}
    if vt_ok != len(vt_sample):
        problems.append("视频缩略图抽样解码失败")

    # 文件：全部存在且尺寸一致
    file_items = [it for it in items.values() if it.get("kind") == "file" and it.get("state") == "avail"]
    file_ok = 0
    file_bad = []
    for it in file_items:
        p = os.path.join(out_dir, it["rel"].replace("/", os.sep))
        try:
            if os.path.isfile(p) and os.path.getsize(p) == it.get("size"):
                file_ok += 1
            else:
                file_bad.append(it["rel"])
        except OSError:
            file_bad.append(it["rel"])
    checks["files"] = {"checked": len(file_items), "ok": file_ok, "bad": file_bad[:5]}
    if file_bad:
        problems.append(f"文件缺失/尺寸不符 {len(file_bad)} 个")

    # 表情抽样解码
    em_items = [it for it in items.values() if it.get("kind") == "emoji" and it.get("state") == "avail"]
    em_sample = sample_even(em_items, sample_images)
    em_ok = 0
    em_bad = []
    for it in em_sample:
        p = os.path.join(out_dir, it["rel"].replace("/", os.sep))
        try:
            with open(p, "rb") as f:
                b = f.read()
            ok, w, h, _m = _probe_image(b, it.get("format"))
            if ok and (it.get("width") in (None, w) and it.get("height") in (None, h)):
                em_ok += 1
            else:
                em_bad.append({"rel": it["rel"], "ok": ok, "dims": [w, h]})
        except OSError as e:
            em_bad.append({"rel": it["rel"], "error": str(e)})
    checks["emoji_sample"] = {"checked": len(em_sample), "ok": em_ok, "bad": em_bad[:5],
                              "total_emoji_items": len(em_items)}
    if em_bad:
        problems.append(f"表情抽样解码失败 {len(em_bad)} 个")

    # 头像抽样解码
    av_sample = sample_even([a for a in avatars if a.get("state") == "avail"], sample_video_thumbs)
    av_ok = 0
    av_bad = []
    for av in av_sample:
        try:
            with open(os.path.join(out_dir, av["rel"].replace("/", os.sep)), "rb") as f:
                b = f.read()
            ok, w, h, _m = _probe_image(b, av.get("format"))
            if ok and av.get("width") in (None, w):
                av_ok += 1
            else:
                av_bad.append(av.get("rel"))
        except OSError:
            av_bad.append(av.get("rel"))
    checks["avatars_sample"] = {"checked": len(av_sample), "ok": av_ok}
    if av_bad:
        problems.append("头像抽样解码失败")

    summary = {
        "index_schema": idx.get("schema"),
        "media_files": len(actual),
        "media_bytes": sum(actual.values()),
        "expected_files": len(expected),
        "manifest_entries": len(manifest),
        "hash_checked": hash_checked,
        "hash_mismatches": len(hash_mismatch),
    }
    return {"ok": len(problems) == 0, "checked_at": _now_iso(),
            "elapsed_sec": round(time.time() - t0, 2), "verify_hashes": bool(verify_hashes),
            "summary": summary, "checks": checks, "problems": problems}


# ---------------------------------------------------------------------------
# 公共 API
# ---------------------------------------------------------------------------
def build_media_snapshot(decrypted_dir, report_dir=None, out_dir=None, *, msg_dir=None,
                         cutoff=None, sample=None, include_originals=True,
                         include_mids=True, transcode_wxgf=True, keep_wxgf_raw=True,
                         workers=None, overwrite=False, verify=True, verify_hashes=True,
                         progress=None, log=None):
    """构建只读媒体快照，返回 summary dict（含 counts / stage_timings / verification）。

    参数
    ----
    decrypted_dir : 账号解密目录（含 message/media_0.db、head_image/head_image.db、message_resource.db）
    report_dir    : 报告目录（读 analysis.db meta 的 owner；可 None）
    out_dir       : 快照输出目录（默认 项目/工作台/测试数据/media_snapshot_m1）
    msg_dir       : live 微信 msg 目录；None 时用 image_decrypt.detect_msg_dir 自动定位
    cutoff        : epoch 秒；只纳入 create_time <= cutoff 的消息（None=全部）
    sample        : 小样：每类媒体消息最多 N 条（用于先小样验证；None=全量）
    其余开关见函数名；progress 预留。
    """
    b = _Builder(decrypted_dir, report_dir, out_dir, msg_dir, cutoff, sample,
                 include_originals=include_originals, include_mids=include_mids,
                 transcode_wxgf=transcode_wxgf, keep_wxgf_raw=keep_wxgf_raw,
                 workers=workers, overwrite=overwrite, verify=verify,
                 verify_hashes=verify_hashes, progress=progress, log=log)
    _qt_quiet_begin()
    _c_stderr_begin()
    try:
        res = b.run()
        # Also capture local Moments cache media (cache/**/Sns/Img + Video +
        # business/sns cover). Chat-only media snapshots were not "everything
        # that exists at extraction time"; Moments cache was previously missed.
        try:
            from .moments_media import capture_moments_media
            derived = getattr(b, "derived", None) or {}
            mm = capture_moments_media(
                decrypted_dir, b.out_dir,
                msg_dir=getattr(b, "msg_dir", None),
                aes_key=derived.get("aes_key"),
                xor_key=derived.get("xor_key"),
                log=(log or (lambda *a: None)),
            )
            res["moments_media"] = {"ok": mm.get("ok"), "counts": mm.get("counts")}
        except Exception as e:  # noqa: BLE001
            res["moments_media"] = {"ok": False,
                                    "error": f"{type(e).__name__}: {e}"}
        try:
            from .favorites_media import capture_favorites_media
            derived = getattr(b, "derived", None) or {}
            fm = capture_favorites_media(
                decrypted_dir, b.out_dir,
                msg_dir=getattr(b, "msg_dir", None),
                aes_key=derived.get("aes_key"),
                xor_key=derived.get("xor_key"),
                log=(log or (lambda *a: None)),
            )
            res["favorites_media"] = {"ok": fm.get("ok"), "counts": fm.get("counts")}
        except Exception as e:  # noqa: BLE001
            res["favorites_media"] = {"ok": False,
                                      "error": f"{type(e).__name__}: {e}"}
        try:
            from .voice_text import transcribe_voices
            vt = transcribe_voices(b.out_dir, log=(log or (lambda *a: None)))
            res["voice_text"] = {"ok": vt.get("ok"), "counts": vt.get("counts")}
        except Exception as e:  # noqa: BLE001
            res["voice_text"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        # 视频播放副本：微信缓存的 MP4 很多是 HEVC/H.265，Edge 能读时长却
        # 解码不出画面。保留原文件，另派 H.264/AAC 可播放副本；失败不影响
        # 主快照（原文件仍在）。
        try:
            from .video_playback import build_video_playback
            vp = build_video_playback(
                b.out_dir, workers=(workers or 3),
                log=(log or (lambda *a: None)),
            )
            res["video_playback"] = {"ok": vp.get("ok"), "counts": vp.get("counts")}
        except Exception as e:  # noqa: BLE001
            res["video_playback"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        return res
    finally:
        _qt_quiet_end()
        _c_stderr_end()
        try:
            if getattr(b, "_tmp", None) and os.path.isdir(b._tmp):
                shutil.rmtree(b._tmp, ignore_errors=True)
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _main(argv=None):
    ap = argparse.ArgumentParser(
        prog="media_snapshot.py",
        description="微信媒体快照 M1：只读构建媒体副本 + message→media manifest")
    ap.add_argument("--decrypted-dir", default="", help="账号解密目录（…/decrypted/wechat/<wxid_...>）")
    ap.add_argument("--report-dir", default="", help="报告目录（…/reports/<wxid>_<ts>）")
    ap.add_argument("--msg-dir", default="", help="live 微信 msg 目录（只读）")
    ap.add_argument("--out-dir", default="", help=f"输出目录（默认 {default_out_dir()}）")
    ap.add_argument("--cutoff", type=int, default=None, help="create_time <= cutoff（epoch 秒）")
    ap.add_argument("--sample", type=int, default=None, help="每类媒体消息最多 N 条（小样）")
    ap.add_argument("--workers", type=int, default=None, help="ffmpeg 转码并发数")
    ap.add_argument("--no-originals", action="store_true", help="不处理原图（只做 _t/_h）")
    ap.add_argument("--no-mids", action="store_true", help="不处理 _h")
    ap.add_argument("--no-transcode-wxgf", action="store_true", help="不把 wxgf 转首帧（记 unsupported）")
    ap.add_argument("--no-keep-wxgf-raw", action="store_true", help="不保存原始 wxgf 表情到 emoji/raw")
    ap.add_argument("--overwrite", action="store_true", help="允许覆盖已有快照输出目录")
    ap.add_argument("--verify-only", action="store_true", help="只对 --out-dir 已有快照做自检")
    ap.add_argument("--no-verify", action="store_true", help="构建后不做自检")
    ap.add_argument("--no-verify-hashes", action="store_true", help="自检不重算全部 sha256")
    ap.add_argument("--quiet", action="store_true", help="安静模式（只输出结果 JSON）")
    args = ap.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

    out_dir = _norm(args.out_dir) if args.out_dir else default_out_dir()
    _qt_quiet_begin()
    try:
        if args.verify_only:
            _c_stderr_begin()
            try:
                ver = verify_media_snapshot(out_dir, verify_hashes=not args.no_verify_hashes)
            finally:
                _c_stderr_end()
            # 若存在 summary，把自检结果写回
            sp = os.path.join(out_dir, "media_manifest_summary.json")
            if os.path.isfile(sp):
                try:
                    with open(sp, encoding="utf-8") as f:
                        s = json.load(f)
                    s["verification"] = ver
                    with open(sp, "w", encoding="utf-8") as f:
                        json.dump(s, f, ensure_ascii=False, indent=2)
                except Exception:  # noqa: BLE001
                    pass
            print(json.dumps(ver, ensure_ascii=False, indent=2))
            return 0 if ver.get("ok") else 2
        if not args.decrypted_dir:
            ap.error("--decrypted-dir 必填（或使用 --verify-only）")
        log = None
        if args.quiet:
            log = lambda *_a, **_k: None  # noqa: E731
        summary = build_media_snapshot(
            args.decrypted_dir,
            report_dir=args.report_dir or None,
            out_dir=out_dir,
            msg_dir=args.msg_dir or None,
            cutoff=args.cutoff,
            sample=args.sample,
            include_originals=not args.no_originals,
            include_mids=not args.no_mids,
            transcode_wxgf=not args.no_transcode_wxgf,
            keep_wxgf_raw=not args.no_keep_wxgf_raw,
            workers=args.workers,
            overwrite=args.overwrite,
            verify=not args.no_verify,
            verify_hashes=not args.no_verify_hashes,
            log=log)
        brief = {
            "ok": True,
            "out_dir": summary["out_dir"],
            "index": summary["index"],
            "counts": summary["counts"],
            "stage_timings": summary["stage_timings"],
            "elapsed_sec": summary["elapsed_sec"],
            "verification_ok": (summary.get("verification") or {}).get("ok"),
        }
        print(json.dumps(brief, ensure_ascii=False, indent=2))
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"[ERROR] {type(e).__name__}: {e}", file=sys.stderr)
        if os.environ.get("MEDIA_SNAPSHOT_TRACEBACK"):
            import traceback
            traceback.print_exc()
        return 1
    finally:
        _qt_quiet_end()


if __name__ == "__main__":
    raise SystemExit(_main())
