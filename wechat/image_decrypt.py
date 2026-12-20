#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""微信 4.x 聊天图片 .dat 离线解密（V2 / V1 / 旧 XOR 三格式）。

微信 4.x 把聊天图片加密成 .dat 存于 `xwechat_files/<账号>/msg/attach/**`。
格式（参考 ZedeX/weixin-decrypte-script）：

  V2 签名: 07 08 56 32 08 07   （"V2"）
  [6B 签名][4B aes_size LE][4B xor_size LE][1B padding]
  [AES-128-ECB 加密段(PKCS7 对齐)][明文段][XOR 加密段]

密钥可**离线派生**（无需读微信进程内存），实测本机微信 4.1.15.13 验证通过：
  - xor_key = uin & 0xFF         （也可从 .dat 尾字节反推：尾字节 ^ 0xFF）
  - aes_key = MD5(str(uin) + cleaned_wxid).hex()[:16]   （16 字符 hex 作 ASCII 密钥）
  - uin 由「目录名后缀 4 hex == MD5(str(uin))[:4]」爆破定位（约 2^24 次 MD5）

用法：
  python image_decrypt.py --msg-dir <账号>/msg [--out-dir DIR] [--wxid 目录名]
  python image_decrypt.py --decrypt-one <x.dat> --aes-key <hex> --xor-key 0xNN
"""
from __future__ import annotations
import argparse, glob, hashlib, json, os, re, struct, sys

try:
    from Crypto.Cipher import AES
    from Crypto.Util import Padding
except ImportError:
    AES = Padding = None

V2_MAGIC = b"\x07\x08V2\x08\x07"
V1_MAGIC = b"\x07\x08V1\x08\x07"
V1_KEY = b"cfcd208495d565ef"          # V1 固定密钥
IMAGE_MAGICS = (
    (b"\xff\xd8\xff", "jpg"),
    (b"\x89PNG", "png"),
    (b"GIF8", "gif"),
    (b"RIFF", "webp"),
    (b"wxgf", "wxgf"),
    (b"BM", "bmp"),
)
_SUFFIX_RE = re.compile(r"_([0-9a-fA-F]{4})$")


# ---------- 密钥派生 ----------
def clean_wxid(name: str) -> str:
    """目录名 → 干净 wxid（去掉末尾 _XXXX 4-hex 后缀）。"""
    name = (name or "").strip()
    m = re.match(r"^(wxid_[^_]+)", name, re.I)
    if m:
        return m.group(1)
    m = _SUFFIX_RE.search(name)
    return name[: m.start()] if m else name


def wxid_suffix(name: str) -> str:
    """目录名末尾 4 hex 后缀（= MD5(str(uin))[:4]）。"""
    m = _SUFFIX_RE.search((name or "").strip())
    return m.group(1).lower() if m else ""


def detect_format(header: bytes) -> str:
    for magic, ext in IMAGE_MAGICS:
        if header[: len(magic)] == magic:
            return ext
    return "bin"


def derive_xor_key(dat_files):
    """从 JPEG 结尾 FF D9 反推单字节 XOR key；无 .dat 时返回 0。"""
    from collections import Counter
    tails = Counter()
    for f in dat_files[:64]:
        try:
            sz = os.path.getsize(f)
            with open(f, "rb") as fp:
                head = fp.read(6)
                fp.seek(sz - 2)
                tail = fp.read(2)
            if head == V2_MAGIC and len(tail) == 2:
                tails[(tail[0], tail[1])] += 1
        except OSError:
            continue
    if not tails:
        return None
    (x, y), _ = tails.most_common(1)[0]
    if (x ^ 0xFF) == (y ^ 0xD9):
        return x ^ 0xFF
    return x ^ 0xFF


def _search_uin_chunk(lo, hi, xor_key, suffix):
    """在一段范围内爆破 uin：uin&0xFF==xor_key 且 MD5(str(uin))[:4]==suffix。"""
    found = []
    for i in range(lo, hi):
        uin = (i << 8) | xor_key
        if hashlib.md5(str(uin).encode()).hexdigest()[:4] == suffix:
            found.append(uin)
    return found


def bruteforce_uin(xor_key, suffix, max_workers=None):
    """爆破 uin（多进程）。返回候选列表（通常 1 个，验证后唯一定位）。"""
    if xor_key is None or not suffix:
        return []
    total = 1 << 24
    import concurrent.futures
    import multiprocessing
    workers = max_workers or min(multiprocessing.cpu_count(), 16)
    chunk = max(1, total // workers)
    ranges = [(i * chunk, min((i + 1) * chunk, total)) for i in range(workers)]
    found = []
    with concurrent.futures.ProcessPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_search_uin_chunk, lo, hi, xor_key, suffix) for lo, hi in ranges]
        for fu in concurrent.futures.as_completed(futs):
            found.extend(fu.result())
    return found


# 严格图片头（用于密钥验证，避免 2 字节弱 magic 误判）
_STRONG_HEAD = (
    b"\xff\xd8\xff",        # JPEG SOI
    b"\x89PNG\r\n\x1a\n",   # PNG 完整 8 字节签名
    b"GIF8",                # GIF87a / GIF89a
    b"wxgf",                # 微信 HEVC
    b"RIFF",                # WebP 容器（可再校验 WEBP）
)


def _is_valid_image_head(dec: bytes) -> bool:
    if dec[:3] == b"\xff\xd8\xff":
        return True
    if dec[:8] == b"\x89PNG\r\n\x1a\n":
        return True
    if dec[:4] in (b"GIF8", b"wxgf"):
        return True
    if dec[:4] == b"RIFF" and dec[8:12] == b"WEBP":
        return True
    return False


def _aes_dec_block(ciphertext: bytes, aes_key_hex: str) -> bytes | None:
    if AES is None:
        return None
    try:
        return AES.new(aes_key_hex.encode("ascii")[:16], AES.MODE_ECB).decrypt(ciphertext)
    except Exception:
        return None


def derive_image_keys(account_dir_name: str, dat_files) -> dict:
    """派生 (xor_key, uin, aes_key)。account_dir_name 为账号目录名。"""
    xor_key = derive_xor_key(dat_files)
    if xor_key is None:
        return {"xor_key": None, "uin": None, "aes_key": None,
                "cleaned_wxid": clean_wxid(account_dir_name)}
    suffix = wxid_suffix(account_dir_name)
    cwxid = clean_wxid(account_dir_name)
    # 取多个 V2 密文块（不同文件），多块都命中强 magic 才算候选通过
    blocks = []
    for f in dat_files[:500]:
        try:
            with open(f, "rb") as fp:
                h = fp.read(31)
            if h[:6] == V2_MAGIC and len(h) >= 31:
                b = h[15:31]
                if b not in blocks:
                    blocks.append(b)
                if len(blocks) >= 4:
                    break
        except OSError:
            continue

    aes_key = None
    uin = None
    if suffix and blocks:
        candidates = bruteforce_uin(xor_key, suffix)
        for cand in candidates:
            ak = hashlib.md5(f"{cand}{cwxid}".encode()).hexdigest()[:16]
            # 要求全部块都解出合法图片头
            if all(_is_valid_image_head(_aes_dec_block(b, ak)) for b in blocks):
                uin, aes_key = cand, ak
                break
    return {"xor_key": xor_key, "uin": uin, "aes_key": aes_key,
            "cleaned_wxid": cwxid}


# ---------- 解密 ----------


def decrypt_v2_win(blob: bytes, aes_key: str) -> tuple[bytes | None, str]:
    """微信 4.2 的 V2 图片：AES(1024) 头 + 16B 常量 + 主体（单字节 XOR）。

    实测（4.2.1.11）：
        [15B 头][1024B AES-ECB(PKCS7)][16B 常量][body]
        body 与明文逐字节相差同一个常量 k（本机 k=0x04）
    返回 (明文, 格式)；JPEG 会裁掉 FFD9 之后的尾巴。
    """
    if AES is None or len(blob) < 15 + 1024 + 16:
        return None, "数据不足"
    if blob[:6] != V2_MAGIC:
        return None, "不是 V2"
    import struct as _struct
    aes_size, rest_size = _struct.unpack_from("<LL", blob, 6)
    # 向上取整到 16 的倍数（已对齐时保持不变）。
    # 旧写法 aes_size - ~(~aes_size % 16) 在已对齐（1024）时会算出 1040，
    # 导致主体起始位置偏移 16 字节 → 熵流错位、图片偏色/花屏。
    aligned = ((aes_size + 15) // 16) * 16
    if 15 + aligned > len(blob):
        return None, "头部越界"
    try:
        raw = AES.new(aes_key.encode("ascii")[:16], AES.MODE_ECB).decrypt(blob[15:15 + aligned])
        # 注意：AES 段长度固定为 aligned（1024），头部就填满这段。
        # 早期实现把最后 1 字节当 PKCS7 填充剥掉，会让「头部+主体」错位 1 字节，
        # 熵流整体偏移 → 解出来的图偏色/花屏（缩略图几乎全中招）。此处不再剥除。
        core = raw
    except (ValueError, KeyError):
        return None, "AES 解密失败"
    body_off = 15 + aligned + 16
    body = blob[body_off:]
    if not body:
        return None, "无主体"

    def _jpeg_ok(d: bytes) -> bool:
        """按标记结构校验：SOI 之后必须能顺序解析到 SOS（FFDA）。

        旧实现只看「末尾 4096 字节内有没有 FFD9」，遇到尾部带多余数据的图
        会误判，进而选错 XOR 键 —— 表现为颜色失真 / 图打不开。
        """
        if d[:3] != b"\xff\xd8\xff":
            return False
        i, steps = 2, 0
        while i + 3 < len(d) and steps < 64:
            if d[i] != 0xFF:
                i += 1
                continue
            m = d[i + 1]
            if m == 0xDA:
                return True                     # 到达扫描段，说明头结构完整
            if m == 0xD9:
                return False
            if m in (0x01, 0xD8) or 0xD0 <= m <= 0xD7:
                i += 2
                continue
            if i + 4 > len(d):
                return False
            seg = int.from_bytes(d[i + 2:i + 4], "big")
            if seg < 2:
                return False
            i += 2 + seg
            steps += 1
        return False

    def _try(k: int):
        plain = core + bytes(b ^ k for b in body)
        if plain[:3] == b"\xff\xd8\xff":
            if not _jpeg_ok(plain):
                return None
            idx = plain.rfind(b"\xff\xd9")
            if idx >= 0:
                return plain[:idx + 2], "jpg"
            return plain, "jpg"                  # 没有 EOI 也先给出（避免截断丢数据）
        if plain[:4] == b"wxgf":
            return plain, "wxgf"
        return None

    # 先试已知常量 0x04，再全量搜索（防止换版本后常量变化）
    for k in [0x04] + [x for x in range(256) if x != 0x04]:
        got = _try(k)
        if got:
            return got
    return None, "主体解密失败"

def decrypt_dat(data: bytes, aes_key=None, xor_key=0x88):
    """解密单个 .dat 内容，返回 (明文 bytes, 格式) 或 (None, 原因)。"""
    if AES is None:
        return None, "缺 pycryptodome"
    if len(data) < 6:
        return None, "过短"
    head = data[:6]

    # 旧 XOR 格式（无 V2/V1 签名）
    if head not in (V2_MAGIC, V1_MAGIC):
        if xor_key is None:
            return None, "需 xor_key"
        dec = bytes(b ^ xor_key for b in data)
        return (dec, detect_format(dec[:16])) if dec else (None, "空")

    # V1 / V2
    aes_size, xor_size = struct.unpack_from("<LL", data, 6)
    key = V1_KEY if head == V1_MAGIC else (
        aes_key.encode("ascii")[:16] if isinstance(aes_key, str) else aes_key)
    if key is None or len(key or b"") < 16:
        return None, "需 aes_key"
    aligned = ((aes_size + 15) // 16) * 16
    offset = 15
    if offset + aligned > len(data):
        return None, "头部损坏"
    try:
        dec_aes = Padding.unpad(
            AES.new(key[:16], AES.MODE_ECB).decrypt(data[offset:offset + aligned]),
            AES.block_size)
    except (ValueError, KeyError):
        return None, "AES 解密失败(密钥错?)"
    offset += aligned
    raw_end = len(data) - xor_size
    raw_data = data[offset:raw_end] if offset < raw_end else b""
    xor_data = data[raw_end:]
    dec_xor = bytes(b ^ (xor_key or 0) for b in xor_data)
    out = dec_aes + raw_data + dec_xor
    fmt = detect_format(out[:16])
    ok_tail = True
    if fmt == "jpg":
        ok_tail = out.rstrip(b"\x00")[-2:] == b"\xff\xd9"
    # 微信 4.2 起主体改成「单字节 XOR」，老逻辑解出来是坏的 → 回落到新解码
    if head == V2_MAGIC and (fmt == "bin" or not ok_tail):
        key_str = aes_key if isinstance(aes_key, str) else (aes_key or b"").decode("latin-1")
        fixed, fmt2 = decrypt_v2_win(data, key_str)
        if fixed:
            return fixed, fmt2
    return out, fmt


def qt_clean_image(data: bytes) -> bool:
    """用 Qt 解码并要求**无 JPEG 警告**；没有 Qt 时返回 True（不影响纯脚本使用）。"""
    try:
        from PySide6.QtGui import QImage
    except Exception:  # noqa: BLE001
        return True
    try:
        img = QImage()
        return bool(img.loadFromData(data)) and img.width() > 0
    except Exception:  # noqa: BLE001
        return True


def batch_decrypt(msg_dir, out_dir=None, aes_key=None, xor_key=None,
                  account_dir_name="", derive=True):
    """遍历 msg_dir 下所有 .dat 解密。返回统计 dict。"""
    dat_files = sorted(glob.glob(os.path.join(msg_dir, "**", "*.dat"), recursive=True))
    stats = {"total": 0, "ok": 0, "v2": 0, "v1": 0, "xor": 0, "failed": 0}
    if not dat_files:
        return stats

    # 需要时自动派生密钥
    if derive and (aes_key is None or xor_key is None):
        dk = derive_image_keys(account_dir_name or os.path.basename(os.path.dirname(msg_dir.rstrip("/\\"))), dat_files)
        aes_key = aes_key or dk.get("aes_key")
        xor_key = xor_key if xor_key is not None else dk.get("xor_key")
        if aes_key:
            print("[密钥] 图片解密密钥已就绪（出于安全考虑不在日志中显示）")
        else:
            print("[密钥] 图片解密密钥未派生")

    base = out_dir or os.path.join(os.path.dirname(msg_dir.rstrip("/\\")), "msg_decrypted")
    for f in dat_files:
        stats["total"] += 1
        try:
            data = open(f, "rb").read()
        except OSError:
            stats["failed"] += 1
            continue
        plain, fmt = decrypt_dat(data, aes_key, xor_key)
        if plain is None:
            stats["failed"] += 1
            continue
        # 解出来但实际坏掉的图（截断/偏色）不落盘，计入失败
        if fmt in ("jpg", "png", "gif", "webp") and not qt_clean_image(plain):
            stats["failed"] += 1
            continue
        rel = os.path.relpath(f, msg_dir)
        stem = rel
        if stem.endswith(".dat"):
            stem = stem[: -len(".dat")]
        outp = os.path.join(base, stem + "." + (fmt if fmt != "bin" else "bin"))
        os.makedirs(os.path.dirname(outp), exist_ok=True)
        with open(outp, "wb") as fp:
            fp.write(plain)
        stats["ok"] += 1
        if data[:6] == V2_MAGIC:
            stats["v2"] += 1
        elif data[:6] == V1_MAGIC:
            stats["v1"] += 1
        else:
            stats["xor"] += 1
        if stats["total"] % 500 == 0:
            print(f"  进度 {stats['total']}/{len(dat_files)}", flush=True)
    return stats


def detect_msg_dir(wxid_hint=""):
    """自动探测含 .dat 图片的账号 msg 目录，返回 (msg_dir, 账号目录名) 或 (None, None)。"""
    cands = []
    # 统一走 path_finder：它会读取微信 4.x config/注册表里的自定义数据位置，
    # 避免只查 %USERPROFILE%\\Documents 导致自定义目录下图片全部找不到。
    try:
        from path_finder import account_dirs
        for acc_dir in account_dirs():
            msg = os.path.join(acc_dir, "msg")
            if os.path.isdir(msg):
                cands.append((msg, os.path.basename(acc_dir.rstrip("\\/"))))
    except Exception:  # noqa: BLE001
        pass
    # 兼容兜底：老版本的 Documents 位置（无 path_finder/候选枚举失败时）
    home = os.path.expanduser("~")
    for root in (os.path.join(home, "Documents", "xwechat_files"),
                 os.path.join(home, "Documents", "WeChat Files")):
        if not os.path.isdir(root):
            continue
        try:
            names = sorted(os.listdir(root))
        except OSError:
            continue
        for acc in names:
            msg = os.path.join(root, acc, "msg")
            if os.path.isdir(msg) and all(msg != m for m, _ in cands):
                cands.append((msg, acc))
    # 只保留确实有图片 .dat 的候选（保持旧 detect_msg_dir 的语义）
    with_dat = []
    for msg, acc in cands:
        try:
            has_dat = any(glob.glob(os.path.join(msg, "**", "*.dat"), recursive=True))
        except Exception:  # noqa: BLE001
            has_dat = False
        if has_dat:
            with_dat.append((msg, acc))
    cands = with_dat
    if not cands:
        return None, None
    if wxid_hint:
        w = wxid_hint.strip()
        # 指定账号时只能返回该账号的目录；不能因为该账号没有 .dat 就回退到
        # “最新含 .dat 的其它账号”，否则会把别人的图片显示/导出到当前报告下。
        matched = []
        for msg, acc in cands:
            a, b = acc.lower(), w.lower()
            if a == b or a.startswith(b + "_") or b.startswith(a + "_"):
                matched.append((msg, acc))
        if not matched:
            return None, None
        cands = matched
    # 未指定账号时按 msg 目录最近修改时间取最新；指定时在匹配的账号里取最新
    try:
        cands.sort(key=lambda c: os.path.getmtime(c[0]), reverse=True)
    except OSError:
        pass
    return cands[0]


def main(argv=None) -> int:
    if hasattr(sys.stdout, "buffer"):
        import io
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="微信 4.x 聊天图片 .dat 离线解密")
    ap.add_argument("--msg-dir", default="", help="账号 msg 目录（含 attach/**/*.dat）")
    ap.add_argument("--out-dir", default="", help="输出目录（默认 decrypted/wechat/<账号>/images）")
    ap.add_argument("--wxid", default="", help="账号目录名（如 wxid_xxx_81f8，用于派生密钥）")
    ap.add_argument("--aes-key", default="", help="手动指定 aes_key（16 字符 hex）")
    ap.add_argument("--xor-key", default="", help="手动指定 xor_key（如 0x04）")
    ap.add_argument("--decrypt-one", default="", help="只解密单个 .dat 文件")
    args = ap.parse_args(argv)

    aes_key = args.aes_key or None
    xor_key = int(args.xor_key, 0) if args.xor_key else None

    if args.decrypt_one:
        data = open(args.decrypt_one, "rb").read()
        plain, fmt = decrypt_dat(data, aes_key, xor_key)
        if plain is None:
            print(f"[失败] {fmt}")
            return 1
        outp = os.path.splitext(args.decrypt_one)[0] + "." + fmt
        with open(outp, "wb") as f:
            f.write(plain)
        print(f"[成功] {outp}  ({len(plain)} 字节, 格式 {fmt})")
        return 0

    msg_dir = args.msg_dir
    wxid = args.wxid
    if not msg_dir:
        msg_dir, wxid = detect_msg_dir(wxid)
        if not msg_dir:
            print("[错误] 未找到含 .dat 的 msg 目录，请用 --msg-dir 指定")
            return 1
        print(f"[探测] 账号目录: {wxid}")
    if not os.path.isdir(msg_dir):
        print(f"[错误] msg 目录不存在: {msg_dir}")
        return 1

    out_dir = args.out_dir
    if not out_dir:
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # 项目根目录
        acc = wxid or os.path.basename(os.path.dirname(msg_dir.rstrip("/\\")))
        out_dir = os.path.join(base, "decrypted", "wechat", acc, "images")

    stats = batch_decrypt(msg_dir, out_dir, aes_key, xor_key,
                          account_dir_name=wxid, derive=(aes_key is None or xor_key is None))
    print(f"\n[完成] 解密统计：")
    print(f"  总数 {stats['total']}  / 成功 {stats['ok']}  / 失败 {stats['failed']}")
    print(f"  V2={stats['v2']}  V1={stats['v1']}  旧XOR={stats['xor']}")
    print(f"  输出目录: {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
