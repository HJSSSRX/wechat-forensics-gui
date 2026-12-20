# -*- coding: utf-8 -*-
"""从微信进程内存里抓取图片 AES 密钥（适用新版微信 4.2+，老规则失效时）。

原理：图片 .dat 是 AES-128-ECB 加密，密钥是 16 字节。
微信把密钥以「16 或 32 位十六进制字符串」的形式放在内存里，因此：
  1. 读一个 V2 .dat 的头部密文块（偏移 15，16 字节）
  2. 扫描进程可读内存，挑出所有「恰好 16/32 位十六进制字符」的串
  3. 逐个当 AES 密钥试解该密文块，解出合法图片头（JPEG/PNG/GIF/WEBP）即为命中
  4. 用 3 个不同文件的密文块复核，通过后写入 reports/.image_keys.json

用法：
    python scan_image_key.py                    # 自动找微信主进程 + 自动取样 .dat
    python scan_image_key.py --pid 1234 --dat x.dat --out reports/.image_keys.json
"""
from __future__ import annotations

import argparse
import ctypes
import glob
import hashlib
import json
import os
import re
import sys
import time
from ctypes import wintypes

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import image_decrypt as ID  # noqa: E402

k32 = ctypes.WinDLL("kernel32", use_last_error=True)

# 16 位或 32 位、前后都不是十六进制字符的「完整」串
RE_HEX16 = re.compile(rb"(?<![0-9a-fA-F])[0-9a-fA-F]{16}(?![0-9a-fA-F])")
RE_HEX32 = re.compile(rb"(?<![0-9a-fA-F])[0-9a-fA-F]{32}(?![0-9a-fA-F])")


class MBI(ctypes.Structure):
    _fields_ = [("BaseAddress", ctypes.c_void_p), ("AllocationBase", ctypes.c_void_p),
                ("AllocationProtect", wintypes.DWORD), ("RegionSize", ctypes.c_size_t),
                ("State", wintypes.DWORD), ("Protect", wintypes.DWORD), ("Type", wintypes.DWORD)]


def weixin_pids():
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)

    class PE(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_char * 260)]

    pe = PE(); pe.dwSize = ctypes.sizeof(pe)
    out = []
    ok = k32.Process32First(snap, ctypes.byref(pe))
    while ok:
        if pe.szExeFile.decode("mbcs", "replace").lower() in ("weixin.exe", "wechat.exe"):
            out.append(pe.th32ProcessID)
        ok = k32.Process32Next(snap, ctypes.byref(pe))
    k32.CloseHandle(snap)
    return out


def readable_regions(h):
    addr = 0
    mbi = MBI()
    while k32.VirtualQueryEx(h, ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi)):
        if mbi.State == 0x1000 and (mbi.Protect & 0xFF) in (0x02, 0x04, 0x20, 0x40) and mbi.RegionSize <= 512 * 1024 * 1024:
            yield int(mbi.BaseAddress or 0), int(mbi.RegionSize)
        addr = int(mbi.BaseAddress or 0) + int(mbi.RegionSize)
        if addr <= 0 or addr > 0x7FFFFFFFFFFF:
            break


def pick_test_blocks(msg_dir, count=3):
    blocks = []
    for f in sorted(glob.glob(os.path.join(msg_dir, "**", "*.dat"), recursive=True))[:600]:
        try:
            with open(f, "rb") as fp:
                h = fp.read(31)
        except OSError:
            continue
        if h[:6] == ID.V2_MAGIC and len(h) >= 31:
            b = h[15:31]
            if b not in blocks:
                blocks.append((b, f))
        if len(blocks) >= count:
            break
    return blocks


def scan_process(pid, blocks, out_path, max_candidates=3_000_000, verbose=True):
    want = [b for b, _ in blocks]
    h = k32.OpenProcess(0x0410, False, pid)
    if not h:
        print(f"[错误] 打不开进程 {pid}", file=sys.stderr)
        return None
    tried: set[bytes] = set()
    hit = None
    t0 = time.time()
    scanned = 0
    CHUNK = 8 * 1024 * 1024
    buf = ctypes.create_string_buffer(CHUNK)
    nread = ctypes.c_size_t(0)
    regions = list(readable_regions(h))
    total = sum(sz for _, sz in regions)
    if verbose:
        print(f"可读区域 {len(regions)} 个 / {total/1024/1024:.0f} MB", flush=True)
    for base, size in regions:
        off = 0
        carry = b""
        while off < size:
            n = min(CHUNK, size - off)
            if not k32.ReadProcessMemory(h, ctypes.c_void_p(base + off), buf, n, ctypes.byref(nread)) or nread.value == 0:
                break
            data = carry + buf.raw[: nread.value]
            scanned += nread.value
            if verbose and scanned % (256 * 1024 * 1024) < CHUNK:
                print(f"  已扫描 {scanned/1024/1024:.0f} MB / {total/1024/1024:.0f} MB", flush=True)
            cands = []
            for m in RE_HEX16.finditer(data):
                cands.append(m.group(0))
            for m in RE_HEX32.finditer(data):
                s = m.group(0)
                cands.append(s[:16])
                cands.append(bytes.fromhex(s.decode())[:16] if all(c in b"0123456789abcdefABCDEF" for c in s) else s[:16])
            for c in cands:
                if c in tried:
                    continue
                tried.add(c)
                if len(tried) > max_candidates:
                    break
                for blk in want:
                    dec = ID._aes_dec_block(blk, c.decode("latin-1"))
                    if dec and ID._is_valid_image_head(dec):
                        hit = (c, blk)
                        break
                if hit:
                    break
            if hit:
                break
            carry = data[-40:]
            off += nread.value
        if hit:
            break
    k32.CloseHandle(h)
    if verbose:
        print(f"扫描完成：{scanned/1024/1024:.0f} MB，候选 {len(tried)} 个，耗时 {time.time()-t0:.0f}s", flush=True)
    if not hit:
        return None
    key_bytes = hit[0]
    ak = key_bytes.decode("latin-1")
    ok = all(ID._is_valid_image_head(ID._aes_dec_block(b, ak)) for b in want)
    print(f"[命中] 图片密钥已捕获，复核={'通过' if ok else '失败'}（{len(want)} 个密文块；出于安全考虑不显示密钥）", flush=True)
    if not ok:
        return None
    out = {"account": os.path.basename(os.path.dirname(os.path.dirname(blocks[0][1]))),
           "aes_key": ak, "source": "memory-scan", "verified_blocks": len(want),
           "scanned_mb": round(scanned / 1024 / 1024, 1), "candidates": len(tried)}
    if out_path:
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        print(f"已写入 {out_path}", flush=True)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="从微信进程内存抓取图片 AES 密钥")
    ap.add_argument("--pid", type=int, default=0)
    ap.add_argument("--dat", default="", help="用于验证的 .dat 文件（默认自动找）")
    ap.add_argument("--out", default="")
    ap.add_argument("--max-candidates", type=int, default=3_000_000)
    args = ap.parse_args(argv)

    msg_dir, acc = ID.detect_msg_dir()
    if not msg_dir:
        print("[错误] 没找到微信 msg 目录", file=sys.stderr)
        return 2
    if args.dat:
        with open(args.dat, "rb") as f:
            h = f.read(31)
        blocks = [(h[15:31], args.dat)]
    else:
        blocks = pick_test_blocks(msg_dir)
    if not blocks:
        print("[错误] 找不到 V2 格式的 .dat 样本", file=sys.stderr)
        return 3
    print(f"验证样本 {len(blocks)} 个；msg 目录 {msg_dir}")

    pids = [args.pid] if args.pid else weixin_pids()
    if not pids:
        print("[错误] 微信没在运行（需要运行中的 Weixin.exe）", file=sys.stderr)
        return 4

    out_path = args.out or os.path.join(HERE, "..", "reports", ".image_keys.json")
    for pid in pids:
        print(f"\n=== 扫描 pid {pid} ===", flush=True)
        res = scan_process(pid, blocks, out_path, args.max_candidates)
        if res:
            return 0
    print("\n[未命中] 所有进程都没找到能解开样本的密钥", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
