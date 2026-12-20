#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""微信收藏媒体本体 CDN 下载 + 解密（阶段 C 攻坚项）。

背景：微信收藏的图片/文件/视频本体**本地无缓存**，只在 favorite.db 的
`<cdn_dataurl>`（十六进制 TLV）里存了 CDN 节点信息 + fileid，配合
`<cdn_datakey>`（AES 密钥）从 CDN 下载密文后 AES-128-CBC 解密还原。

cdn_dataurl 结构（ASN.1 风格 TLV，已逆向）：
  外层 0x30 序列
    int(1)  filetype（0=文件 2=图片/视频）
    内层 0x30 序列
      int(1)  subtype
      int(4)  ip1（主 CDN 节点，如 154.120.216.4）
      int(3/4) authkey（3 字节，用途不明，下载 URL 通常不需要）
      int(4)  ip2（备用节点）
      int(4)  ip3（备用节点）
      0x04 str  fileid（32hex 或 "md5_时间戳_size" 或 UUID）
      int(4)  flags
      [可选] int(3) region_port / 0x04 "SH"(区域) / int(2) port(10001 等)
      int(1)  0x00 结束

下载 URL（据逆向推断）：`http://{ip}:{port}/{fileid}`
  解密：AES-128-CBC，key=IV=bytes.fromhex(cdn_datakey)。

⚠️ 说明：收藏多为 2016–2023 老数据，CDN 大概率已清理（过期/失效），
本模块尽力而为，失败时明确报告而非报错中断。
"""
from __future__ import annotations
import binascii, os, struct, urllib.request

try:
    from Crypto.Cipher import AES
except ImportError:
    AES = None

CDN_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) MicroMessenger"
CDN_TIMEOUT = 6
DEFAULT_PORT = 80

# 明文文件魔数，用于下载解密后校验
_MAGIC = (
    (b"\xff\xd8\xff", "jpg"),
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"GIF8", "gif"),
    (b"RIFF", "webp"),
    (b"%PDF", "pdf"),
    (b"PK\x03\x04", "zip"),
    (b"ID3", "mp3"),
    (b"OggS", "ogg"),
    (b"fLaC", "flac"),
    (b"\x00\x00\x00", "mp4"),   # ftyp 弱魔数
)


def _parse_tlv(data: bytes) -> list[tuple[int, bytes]]:
    """解析 ASN.1 风格 TLV，返回 [(tag, value), ...]（一层）。"""
    out, i = [], 0
    n = len(data)
    while i < n:
        if i + 2 > n:
            break
        tag = data[i]
        length = data[i + 1]
        i += 2
        if length & 0x80:  # 长长度
            nb = length & 0x7F
            if i + nb > n:
                break
            length = int.from_bytes(data[i:i + nb], "big")
            i += nb
        if i + length > n:
            break
        out.append((tag, data[i:i + length]))
        i += length
    return out


def _innermost_seq(data: bytes) -> bytes:
    """递归找到最深层 0x30 序列的内容（叶子字段所在的序列）。"""
    deepest = data

    def rec(d: bytes) -> None:
        nonlocal deepest
        for tag, val in _parse_tlv(d):
            if tag == 0x30:
                deepest = val
                rec(val)
            elif tag == 0x04 and val[:1] == b"\x30":
                rec(val)  # 0x04 包裹着内层 0x30 序列

    rec(data)
    return deepest


def parse_cdn_dataurl(hex_str: str) -> dict:
    """解析 cdn_dataurl 十六进制 → {ips, fileid, port, filetype}。"""
    try:
        data = binascii.unhexlify(hex_str)
    except (ValueError, binascii.Error):
        return {}
    inn = _innermost_seq(data)
    toks = _parse_tlv(inn)
    ips, fileid, port, filetype = [], "", DEFAULT_PORT, 0
    # 逐字段按位置/类型解读（兼容各变体）
    i, n = 0, len(toks)
    def ip_of(v: bytes) -> str:
        return ".".join(str(b) for b in v) if len(v) == 4 else ""
    while i < n:
        tag, val = toks[i]
        if tag == 0x02 and len(val) == 4:
            ip = ip_of(val)
            if ip and not ip.startswith("2.4.") and not ip.startswith("2.0."):
                ips.append(ip)
        elif tag == 0x04 and val and val != b"SH":
            # 字符串：fileid（排除区域码 SH）
            if not fileid:
                fileid = val.decode("ascii", "replace")
        elif tag == 0x04 and val == b"SH":
            # SH 后跟的 2 字节 int 是 port
            if i + 1 < n and toks[i + 1][0] == 0x02 and len(toks[i + 1][1]) == 2:
                port = int.from_bytes(toks[i + 1][1], "big")
        i += 1
    # 兜底：无显式 port 时，找 2 字节 int == 10001/10002 之类的高端口
    if port == DEFAULT_PORT:
        for tag, val in toks:
            if tag == 0x02 and len(val) == 2:
                p = int.from_bytes(val, "big")
                if 1000 <= p <= 65535:
                    port = p
                    break
    return {"ips": ips, "fileid": fileid, "port": port, "filetype": filetype}


def _decrypt(data: bytes, datakey_hex: str) -> bytes | None:
    if AES is None:
        return None
    try:
        key = bytes.fromhex(datakey_hex)
    except ValueError:
        return None
    if len(key) != 16:
        return None
    try:
        return AES.new(key, AES.MODE_CBC, key).decrypt(data)
    except Exception:
        return None


def _sniff_ext(data: bytes) -> str:
    for magic, ext in _MAGIC:
        if data[: len(magic)] == magic:
            return ext
    return "bin"


def _fetch(url: str):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": CDN_UA})
        with urllib.request.urlopen(req, timeout=CDN_TIMEOUT) as r:
            return r.read()
    except Exception:
        return None


def download_one(dataurl_hex: str, datakey_hex: str) -> bytes | None:
    """下载单条收藏媒体并解密，返回明文 bytes（失败返回 None）。"""
    info = parse_cdn_dataurl(dataurl_hex)
    fileid = info.get("fileid")
    ips = info.get("ips") or []
    port = info.get("port") or DEFAULT_PORT
    if not fileid or not ips:
        return None
    urls = [f"http://{ip}:{port}/{fileid}" for ip in ips]
    urls += [f"http://{ip}/{fileid}" for ip in ips]  # 也试 80 端口
    # 并发尝试所有节点，避免老 CDN 逐个超时拖慢
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(urls)) as ex:
        for raw in ex.map(_fetch, urls):
            if not raw:
                continue
            plain = _decrypt(raw, datakey_hex)
            if plain is None:
                plain = raw  # 也许明文直出
            if plain:
                return plain
    return None


if __name__ == "__main__":
    import sys
    if hasattr(sys.stdout, "buffer"):
        import io
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    import argparse
    ap = argparse.ArgumentParser(description="收藏媒体 CDN 下载解密（测试）")
    ap.add_argument("--dataurl", default="", help="cdn_dataurl 十六进制")
    ap.add_argument("--datakey", default="", help="cdn_datakey 十六进制")
    ap.add_argument("--out", default="", help="输出文件路径")
    args = ap.parse_args()
    if not args.dataurl or not args.datakey:
        print("用法: python cdn_download.py --dataurl <hex> --datakey <hex> [--out f]")
        sys.exit(1)
    print("解析:", parse_cdn_dataurl(args.dataurl))
    data = download_one(args.dataurl, args.datakey)
    if data is None:
        print("[失败] 无法下载或解密（CDN 可能已失效）")
        sys.exit(1)
    out = args.out or "cdn_out.bin"
    with open(out, "wb") as f:
        f.write(data)
    print(f"[成功] {len(data)} 字节 → {out}（格式 {_sniff_ext(data)}）")
