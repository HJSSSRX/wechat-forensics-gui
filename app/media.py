# -*- coding: utf-8 -*-
"""图片预览：按消息 md5 找到 attach/*.dat，用派生密钥离线解密并缓存为图片文件。"""
from __future__ import annotations

import glob
import json
import os
import sys

TOOL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (TOOL_DIR, os.path.join(TOOL_DIR, "wechat")):
    if p not in sys.path:
        sys.path.insert(0, p)


DECODER_REV = "v3-align16-20261205"


def _decodable(data: bytes) -> bool:
    """用 Qt 真正解一次，并且要求**没有任何 JPEG 警告**。

    libjpeg 对「能解但数据损坏」的图只在 qWarning 里报
    "Corrupt JPEG data / premature end of data segment"，
    loadFromData 依然返回 True —— 这类图就是偏色/花屏的来源。
    """
    try:
        from PySide6.QtGui import QImage
    except Exception:  # noqa: BLE001
        return True
    try:
        img = QImage()
        return bool(img.loadFromData(data)) and img.width() > 0
    except Exception:  # noqa: BLE001
        return True


def _tail_ok(plain: bytes, fmt: str) -> bool:
    """按格式校验文件尾部是否完整（防止显示半张图/花屏）。"""
    if not plain:
        return False
    try:
        if fmt == "jpg":
            return plain.rstrip(b"\x00")[-2:] == b"\xff\xd9"
        if fmt == "png":
            return plain.rstrip(b"\x00")[-8:] == b"IEND\xaeB\x60\x82"
        if fmt == "gif":
            return plain.rstrip(b"\x00")[-1:] == b";"
        if fmt == "webp":
            return len(plain) >= 12 and plain[8:12] == b"WEBP"
    except Exception:  # noqa: BLE001
        return False
    return False


class ImageStore:
    """惰性初始化：只有勾选「显示图片」时才扫描/派生，避免拖慢启动。"""

    def __init__(self):
        self.ready = False
        self.error = ""
        self._hint = None
        self.msg_dir = ""
        self.account = ""
        self.dat_index: dict[str, str] = {}
        self.keys: dict = {}
        self.cache_dir = ""
        self._done: dict[str, str | None] = {}

    # ---------- 初始化 ----------
    def init(self, wxid_hint: str = "") -> bool:
        hint = (wxid_hint or "").strip()
        if self.ready and hint == self._hint:
            return True
        if hint != self._hint:
            self.ready = False
            self.error = ""
            self.dat_index = {}
            self.keys = {}
            self._done = {}
        self._hint = hint
        try:
            import image_decrypt as ID
        except ImportError as e:  # pragma: no cover
            self.error = f"缺少 image_decrypt：{e}"
            return False
        self.msg_dir, self.account = ID.detect_msg_dir(hint)
        if hint and self.account:
            a, h = str(self.account).lower(), hint.lower()
            if not (a == h or a.startswith(h + "_") or h.startswith(a + "_")):
                # 双保险：报告所属账号与探测结果不一致时宁可不显示图片
                self.msg_dir, self.account = None, None
        if not self.msg_dir:
            self.error = ("没有找到该账号的图片缓存目录（需要本机微信缓存过该账号的图片）"
                          if hint else "未找到微信 msg 目录（需要本机登录过微信并缓存过图片）")
            return False
        for f in glob.glob(os.path.join(self.msg_dir, "**", "*.dat"), recursive=True):
            stem = os.path.splitext(os.path.basename(f))[0].lower()
            self.dat_index.setdefault(stem, f)
        self.cache_dir = os.path.join(TOOL_DIR, "reports", "_img_cache")
        os.makedirs(self.cache_dir, exist_ok=True)
        # 解码器版本变了就清空旧缓存：旧版按「尾部 FFD9」选键会留下偏色/坏图
        _rev_file = os.path.join(self.cache_dir, ".decoder_rev")
        try:
            cur = open(_rev_file, encoding="utf-8").read().strip()
        except OSError:
            cur = ""
        if cur != DECODER_REV:
            for f in glob.glob(os.path.join(self.cache_dir, "*")):
                if os.path.basename(f).startswith(".decoder_rev"):
                    continue
                try:
                    os.remove(f)
                except OSError:
                    pass
            try:
                with open(_rev_file, "w", encoding="utf-8") as f:
                    f.write(DECODER_REV)
            except OSError:
                pass
        self.keys = self._load_keys(ID)
        self.ready = bool(self.keys.get("aes_key"))
        if not self.ready:
            self.error = "图片密钥未派生成功（新版微信可能需要深度搜索 uin）"
        return self.ready

    def _keys_file(self) -> str:
        return os.path.join(TOOL_DIR, "reports", ".image_keys.json")

    def _load_keys(self, ID) -> dict:
        path = self._keys_file()
        if os.path.isfile(path):
            try:
                with open(path, encoding="utf-8") as f:
                    d = json.load(f)
                if d.get("aes_key") and (not d.get("account") or d.get("account") == self.account):
                    return d
            except (OSError, json.JSONDecodeError):
                pass
        try:
            dats = list(self.dat_index.values())[:64]
            dk = ID.derive_image_keys(self.account, dats)
        except Exception as e:  # noqa: BLE001
            self.error = f"派生密钥失败：{type(e).__name__}: {e}"
            return {}
        if dk.get("aes_key"):
            out = {"account": self.account, "msg_dir": self.msg_dir,
                   "xor_key": dk.get("xor_key"), "uin": dk.get("uin"),
                   "aes_key": dk.get("aes_key")}
            try:
                with open(self._keys_file(), "w", encoding="utf-8") as f:
                    json.dump(out, f, ensure_ascii=False, indent=1)
            except OSError:
                pass
            return out
        return dk

    def _is_wxgf(self, md5: str) -> bool:
        """缓存的解密结果若已是 wxgf，说明原图不可直接显示。"""
        for ext in ("wxgf",):
            if os.path.isfile(os.path.join(self.cache_dir, f"{md5}.{ext}")):
                return True
        return False

    # ---------- 取图 ----------
    def image_path(self, md5: str) -> str | None:
        md5 = (md5 or "").lower()
        if not md5 or not self.ready:
            return None
        if md5 in self._done:
            return self._done[md5]
        res = None
        # 候选按「体积」从大到小：原图 > 高清 _h > 缩略图 _t。
        # 微信 4.x 常只缓存 _t（约 210px），此时至少给出可用的那张，
        # 但只要同一条消息还有 _h / 原图，就一定优先用大图，避免“明明有清晰图却显示缩略图”。
        order = [c for c in (md5, md5 + "_h", md5 + "_hd", md5 + "_t")
                 if self.dat_index.get(c)]
        order.sort(key=lambda c: os.path.getsize(self.dat_index[c]), reverse=True)
        for cand in order:
            dat = self.dat_index.get(cand)
            if not dat:
                continue
            try:
                with open(dat, "rb") as f:
                    data = f.read()
                import image_decrypt as ID
                plain, fmt = ID.decrypt_v2_win(data, self.keys.get("aes_key") or "")
                if plain is None:
                    plain, fmt = ID.decrypt_dat(data, self.keys.get("aes_key"),
                                                self.keys.get("xor_key") or 0)
            except OSError:
                continue
            if not plain:
                continue
            if fmt == "wxgf":
                # 微信自有 HEVC 容器，Qt 无法解码；退回到 _t 缩略图（通常是 JPEG）
                continue
            if not _tail_ok(plain, fmt):
                # 解不完整就不出图，避免花屏
                continue
            ext = fmt if fmt not in ("bin", "") else "jpg"
            if ext == "jpg" and not _decodable(plain):
                continue
            out = os.path.join(self.cache_dir, f"{cand}.{ext}")
            try:
                with open(out, "wb") as f:
                    f.write(plain)
            except OSError:
                continue
            res = out
            break
        self._done[md5] = res
        return res

class MediaStore:
    """视频 / 文件本体索引（明文，不需要解密）：msg/video/**/*.mp4、msg/file/**。"""

    def __init__(self):
        self.ready = False
        self._hint = None
        self.msg_dir = ""
        self.videos: dict[str, str] = {}
        self.thumbs: dict[str, str] = {}
        self.files: dict[str, str] = {}

    def init(self, wxid_hint: str = "") -> bool:
        hint = (wxid_hint or "").strip()
        if self.ready and hint == self._hint:
            return True
        if hint != self._hint:
            self.ready = False
            self.videos = {}
            self.thumbs = {}
            self.files = {}
        self._hint = hint
        try:
            import image_decrypt as ID
        except ImportError:
            return False
        msg = ""
        try:
            from path_finder import find_account_dir
            acc_dir = find_account_dir(hint, need="msg")
            if acc_dir:
                msg = os.path.join(acc_dir, "msg")
        except Exception:  # noqa: BLE001
            msg = ""
        if not msg:
            self.msg_dir, _acc = ID.detect_msg_dir(hint)
        else:
            self.msg_dir = msg
        if not self.msg_dir:
            return False
        vdir = os.path.join(self.msg_dir, "video")
        if os.path.isdir(vdir):
            for root, _d, fs in os.walk(vdir):
                for f in fs:
                    stem, ext = os.path.splitext(f)
                    full = os.path.join(root, f)
                    if ext.lower() == ".mp4":
                        self.videos.setdefault(stem.lower(), full)
                    elif "thumb" in f.lower():
                        self.thumbs.setdefault(stem.lower().replace("_thumb", ""), full)
        fdir = os.path.join(self.msg_dir, "file")
        if os.path.isdir(fdir):
            for root, _d, fs in os.walk(fdir):
                for f in fs:
                    self.files.setdefault(f, os.path.join(root, f))
        self.ready = True
        return True

    def video_path(self, md5: str) -> str | None:
        return self.videos.get((md5 or "").lower())

    def video_thumb(self, md5: str) -> str | None:
        return self.thumbs.get((md5 or "").lower())

    def file_path(self, name: str) -> str | None:
        return self.files.get(name or "")
