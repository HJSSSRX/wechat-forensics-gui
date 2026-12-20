# -*- coding: utf-8 -*-
"""语音播放：从 media_0.db 取 SILK 本体，用 pysilk 解码成 WAV，供界面播放。"""
from __future__ import annotations

import glob
import io
import os
import re
import sqlite3
import sys
import wave

TOOL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (TOOL_DIR, os.path.join(TOOL_DIR, "wechat")):
    if p not in sys.path:
        sys.path.insert(0, p)


class VoiceStore:
    """按账号定位 media_0.db，按 local_id 取语音并解码缓存为 wav。"""

    def __init__(self):
        self.ready = False
        self.error = ""
        self.db = ""
        self.account = ""
        self._cache_root = os.path.join(TOOL_DIR, "reports", "_voice_cache")
        self.cache_dir = self._cache_root
        self._decoded: dict[int, str | None] = {}

    def init(self, report_dir: str) -> bool:
        """report_dir 形如 reports/<wxid>_<ts>；据此找对应账号的解密目录。"""
        self.ready = False
        self.error = ""
        try:
            import pysilk  # noqa: F401
        except ImportError:
            self.error = "缺少 silk-python 依赖（语音解码用）"
            return False
        # 报告目录被改名时，目录名不能再当 wxid；优先用 analysis.db 里的 owner
        try:
            from .data import report_owner
            owner = report_owner(report_dir)
        except Exception:  # noqa: BLE001
            owner = ""
        wxid = (owner or os.path.basename((report_dir or "").rstrip("\\/")).rsplit("_", 2)[0])
        cands = glob.glob(os.path.join(TOOL_DIR, "decrypted", "wechat", "*", "message", "media_0.db"))
        pick = None
        picked_acc = ""
        matched = []
        for c in cands:
            acc = os.path.basename(os.path.dirname(os.path.dirname(c)))
            if wxid and (acc == wxid or acc.startswith(wxid + "_")):
                matched.append((c, acc))
        if wxid:
            # 有报告账号时只能选该账号的库，绝不回退到别的账号凑数
            if matched:
                pick, picked_acc = max(matched, key=lambda p: os.path.getmtime(p[0]))
        elif cands:
            pick = max(cands, key=os.path.getmtime)
            picked_acc = os.path.basename(os.path.dirname(os.path.dirname(pick)))
        if not pick:
            self.db = ""
            self.account = ""
            self.cache_dir = self._cache_root
            self._decoded = {}
            self.error = ("没有找到该账号的语音缓存（media_0.db）" if wxid
                          else "没找到 media_0.db（尚未发现缓存语音）")
            return False
        if pick != self.db:
            self._decoded = {}
        self.db = pick
        self.account = picked_acc
        safe_acc = re.sub(r"[^A-Za-z0-9_.-]+", "_", picked_acc or "unknown")
        # 缓存目录必须按账号隔离：不同账号可能有相同 local_id 的语音
        self.cache_dir = os.path.join(self._cache_root, safe_acc)
        os.makedirs(self.cache_dir, exist_ok=True)
        self.ready = True
        return True

    def wav_for(self, local_id: int) -> str | None:
        if not self.ready or local_id in self._decoded:
            return self._decoded.get(local_id)
        path = None
        try:
            c = sqlite3.connect("file:" + self.db.replace("\\", "/") + "?immutable=1", uri=True)
            row = c.execute("SELECT voice_data FROM VoiceInfo WHERE local_id=? LIMIT 1",
                            (local_id,)).fetchone()
            c.close()
        except sqlite3.Error:
            row = None
        if row and isinstance(row[0], (bytes, bytearray)) and row[0]:
            path = self._decode(bytes(row[0]), local_id)
        self._decoded[local_id] = path
        return path

    def _decode(self, blob: bytes, local_id: int) -> str | None:
        import pysilk
        from media_export import _strip_voice_prefix
        out = os.path.join(self.cache_dir, f"{local_id}.wav")
        if os.path.isfile(out) and os.path.getsize(out) > 44:
            return out
        raw = _strip_voice_prefix(blob)
        try:
            buf = io.BytesIO()
            pysilk.decode(io.BytesIO(raw), buf, 24000)
            pcm = buf.getvalue()
        except Exception:  # noqa: BLE001
            return None
        if not pcm:
            return None
        try:
            with wave.open(out, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(24000)
                w.writeframes(pcm)
        except OSError:
            return None
        return out

    def duration(self, local_id: int) -> float:
        p = self.wav_for(local_id)
        if not p:
            return 0.0
        try:
            with wave.open(p, "rb") as w:
                return w.getnframes() / float(w.getframerate() or 24000)
        except (OSError, wave.Error):
            return 0.0
