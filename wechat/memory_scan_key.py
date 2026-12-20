# -*- coding: utf-8 -*-
"""
WeChat DB key extractor — passive process-memory scanning (route 3).

与另外两条提密钥路线的关系：
  * extract_key_wechat.py  (wx_key.dll 注入)    -> 抓 32 字节原始 *passphrase*
  * frida_capture.py       (Frida hook)          -> 抓 32 字节原始 *passphrase*
  这两条抓到的都是「原始 passphrase」，再对每个 salt 用 PBKDF2-HMAC-SHA512(256000)
  派生出逐库 enc_key（SQLCipher 页密钥）。

  * 本脚本 memory_scan_key.py（被动内存扫描）    -> 直接从 Weixin.exe 内存里读
    「已经派生好的 32 字节 enc_key」本身。微信 4.x 会把密钥以 SQL 十六进制字面量
    `x'<64 hex>'`（或 `x'<64 hex><32 hex salt>'` = 96 hex）的形式留在内存里。
    校验同样是 SQLCipher4 的 HMAC-SHA512 页认证（mac_salt = salt ^ 0x3A，
    2 次 PBKDF2 迭代）。

因为是直接拿到 enc_key（而非原始 passphrase），输出写入：
  * keys/<wxid>/all_keys.json         -> 逐库 {rel: {enc_key, salt, size_mb}}
  * keys/<wxid>/wechat_passphrase.json -> "passphrase" 字段填代表性 enc_key
      （method=memory_scan, key_type=enc_key，满足 decrypt 的 >=16 字节校验）。
  decrypt_wechat_db.py 目录模式下会优先用 all_keys.json 里逐库 enc_key，故解密链路无需改动。

局限（诚实说明）：
  1) 内存扫描只能拿到微信「当前已打开」数据库的 enc_key；未被打开过的库（enc_key
     不在内存里）扫不到。主消息库/联系人库登录后基本都会打开，但少数冷门库可能缺。
     完整覆盖仍建议优先用 Frida / wx_key.dll（拿到 passphrase 可派生全部 salt）。
  2) 【实测确认】本机微信 4.1.15.13（5 进程约 1.6GB 已提交内存）扫出 0 个
     `x'...'` hex 字面量——微信 4.x 已不再把密钥以 SQL hex 字面量驻留内存（改用
     SQLCipher C API 的二进制 sqlite3_key 形态）。故本路线对微信 4.x 无效，仅对
     旧版微信 3.x（密钥以 `x'hex'` 形式构造）或未来回退该行为的版本有效；现保留为
     诊断/参考/显式 `--key-method memoryscan` 路线。如需 4.x 的第三条路线，方向是
     对「原始 32 字节二进制密钥」做滑动窗口 + HMAC 校验的暴力扫描（纯 Python 约
     数十分钟、且密钥未必连续驻留，收益低，未实现）。

用法：
    python memory_scan_key.py [--wxid WXID] [--db-dir PATH] [--label 备注名]
    python memory_scan_key.py --list-accounts
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import subprocess
import sys
import time

from extract_key_wechat import (
    auto_detect_db_dir,
    collect_db_files,
    list_wxid_accounts,
    verify_enc_key,
)

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PAGE_SZ, KEY_SZ, SALT_SZ = 4096, 32, 16

log = lambda msg: print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)

# Windows 进程内存读取常量
MEM_COMMIT = 0x1000
PROCESS_VM_READ = 0x0010
PROCESS_QUERY_INFORMATION = 0x0400
READABLE = {0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80}  # PAGE_* 可读保护

HEX_RE = re.compile(rb"x'([0-9a-fA-F]{64,192})'")
CHUNK = 16 * 1024 * 1024   # 每次 ReadProcessMemory 读 16MB
OVERLAP = 256              # 跨 chunk 边界重叠字节（最大字面量 x''+192hex = 194 字节）
MAX_REGION = 512 * 1024 * 1024


class MBI(ctypes.Structure):
    """MEMORY_BASIC_INFORMATION (Win64, 48 字节)。"""
    _fields_ = [
        ("BaseAddress", ctypes.c_uint64),
        ("AllocationBase", ctypes.c_uint64),
        ("AllocationProtect", wt.DWORD),
        ("_pad1", wt.DWORD),
        ("RegionSize", ctypes.c_uint64),
        ("State", wt.DWORD),
        ("Protect", wt.DWORD),
        ("Type", wt.DWORD),
        ("_pad2", wt.DWORD),
    ]


kernel32 = ctypes.windll.kernel32
kernel32.OpenProcess.restype = ctypes.c_void_p
kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.ReadProcessMemory.restype = wt.BOOL
kernel32.ReadProcessMemory.argtypes = [ctypes.c_void_p, ctypes.c_uint64,
                                       ctypes.c_void_p, ctypes.c_size_t,
                                       ctypes.POINTER(ctypes.c_size_t)]
kernel32.VirtualQueryEx.restype = ctypes.c_size_t
kernel32.VirtualQueryEx.argtypes = [ctypes.c_void_p, ctypes.c_uint64,
                                    ctypes.c_void_p, ctypes.c_size_t]
kernel32.CloseHandle.argtypes = [ctypes.c_void_p]


def _get_pids():
    """所有 Weixin.exe 进程的 [(pid, mem_kb), ...]，按内存降序。"""
    r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Weixin.exe", "/FO", "CSV", "/NH"],
                       capture_output=True, text=True)
    pids = []
    for line in r.stdout.strip().split("\n"):
        if not line.strip():
            continue
        p = line.strip('"').split('","')
        if len(p) >= 5:
            try:
                pid = int(p[1])
                mem = int(p[4].replace(",", "").replace(" K", "").strip() or "0")
            except ValueError:
                continue
            pids.append((pid, mem))
    pids.sort(key=lambda x: x[1], reverse=True)
    return pids


def _read_mem(h, addr, sz):
    buf = ctypes.create_string_buffer(sz)
    n = ctypes.c_size_t(0)
    if kernel32.ReadProcessMemory(h, ctypes.c_uint64(addr), buf, sz, ctypes.byref(n)):
        return buf.raw[:n.value]
    return None


def _enum_regions(h):
    """枚举进程已提交且可读的内存区域 [(base, size), ...]。"""
    regs = []
    addr = 0
    mbi = MBI()
    while addr < 0x7FFFFFFFFFFF:
        if kernel32.VirtualQueryEx(h, ctypes.c_uint64(addr), ctypes.byref(mbi),
                                   ctypes.sizeof(mbi)) == 0:
            break
        if mbi.State == MEM_COMMIT and mbi.Protect in READABLE and 0 < mbi.RegionSize <= MAX_REGION:
            regs.append((mbi.BaseAddress, mbi.RegionSize))
        nxt = mbi.BaseAddress + mbi.RegionSize
        if nxt <= addr:
            break
        addr = nxt
    return regs


def _record(enc_hex, salt_hex, pid, addr, salt_to_dbs, key_map, remaining_salts):
    key_map[salt_hex] = enc_hex
    remaining_salts.discard(salt_hex)
    dbs = salt_to_dbs.get(salt_hex, [])
    log(f"  [FOUND] salt={salt_hex}")
    log(f"    enc_key: 已捕获（{len(enc_hex)} 位十六进制；出于安全考虑不在日志中显示）")
    log(f"    PID={pid} addr=0x{addr:016X}")
    log(f"    DB: {', '.join(dbs[:6])}{' ...' if len(dbs) > 6 else ''}")


def _scan_chunk(data, base_addr, pid, db_files, salt_to_dbs, key_map, remaining_salts):
    """扫描一段内存数据；返回匹配到的 x'...' 数量。"""
    matches = 0
    for m in HEX_RE.finditer(data):
        hex_str = m.group(1).decode()
        addr = base_addr + m.start()
        matches += 1
        hlen = len(hex_str)

        if hlen == 96:
            # enc_key(64 hex) + salt(32 hex) 连写
            enc_hex, salt_hex = hex_str[:64], hex_str[64:]
            if salt_hex in remaining_salts:
                enc_key = bytes.fromhex(enc_hex)
                if any(s == salt_hex and verify_enc_key(enc_key, page1)
                       for _r, _p, _sz, s, page1 in db_files):
                    _record(enc_hex, salt_hex, pid, addr, salt_to_dbs, key_map, remaining_salts)

        elif hlen == 64:
            if not remaining_salts:
                continue
            enc_key = bytes.fromhex(hex_str)
            for _r, _p, _sz, salt_hex_db, page1 in db_files:
                if salt_hex_db in remaining_salts and verify_enc_key(enc_key, page1):
                    _record(hex_str, salt_hex_db, pid, addr, salt_to_dbs, key_map, remaining_salts)
                    break

        elif hlen > 96 and hlen % 2 == 0:
            # 长 hex：取前 64 作 enc_key、末 32 作 salt
            enc_hex, salt_hex = hex_str[:64], hex_str[-32:]
            if salt_hex in remaining_salts:
                enc_key = bytes.fromhex(enc_hex)
                if any(s == salt_hex and verify_enc_key(enc_key, page1)
                       for _r, _p, _sz, s, page1 in db_files):
                    _record(enc_hex, salt_hex, pid, addr, salt_to_dbs, key_map, remaining_salts)

    return matches


def _cross_verify(db_files, salt_to_dbs, key_map):
    """用已找到的 enc_key 尝试补齐未匹配的 salt（多库共用一个 key 的场景）。"""
    missing = set(salt_to_dbs.keys()) - set(key_map.keys())
    if not missing or not key_map:
        return
    for salt_hex in list(missing):
        for _r, _p, _sz, s, page1 in db_files:
            if s != salt_hex:
                continue
            for known_hex in key_map.values():
                if verify_enc_key(bytes.fromhex(known_hex), page1):
                    log(f"  [CROSS] salt={salt_hex} 可用已知 enc_key")
                    key_map[salt_hex] = known_hex
                    missing.discard(salt_hex)
                    break
            break


def _save(wxid, db_dir, db_files, salt_to_dbs, key_map, label, out_file):
    created_at = time.strftime("%Y-%m-%d %H:%M:%S")

    result = {}
    for rel, _path, sz, salt_hex, _page1 in db_files:
        if salt_hex in key_map:
            result[rel] = {"enc_key": key_map[salt_hex], "salt": salt_hex,
                           "size_mb": round(sz / 1024 / 1024, 1)}

    result["_db_dir"] = db_dir
    result["_wxid"] = wxid
    result["_label"] = label
    result["_created_at"] = created_at
    result["_method"] = "memory_scan"
    result["_key_type"] = "enc_key"

    if wxid:
        key_dir = os.path.join(SCRIPT_DIR, "keys", wxid)
        os.makedirs(key_dir, exist_ok=True)
    else:
        key_dir = SCRIPT_DIR
    out_file = out_file or os.path.join(key_dir, "all_keys.json")

    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)
    log(f"密钥已保存: {out_file}")

    # companion passphrase 文件（decrypt 需要 >=16 字节的 passphrase 字段才能启动；
    # 填代表性 enc_key，逐库真密钥在 all_keys.json 里）
    rep = next(iter(key_map.values()))
    pf_file = os.path.join(key_dir, "wechat_passphrase.json")
    with open(pf_file, "w", encoding="utf-8") as f:
        json.dump({
            "passphrase": rep,
            "wxid": wxid,
            "label": label,
            "created_at": created_at,
            "method": "memory_scan",
            "key_type": "enc_key",
            "note": "内存扫描直接还原的是 SQLCipher 页密钥(enc_key)而非原始 passphrase；"
                    "逐库 enc_key 见同目录 all_keys.json。",
        }, f, indent=2, ensure_ascii=False)
    log(f"伴随 passphrase 文件已保存: {pf_file}")

    missing = [rel for rel, _p, _sz, salt_hex, _pg in db_files if salt_hex not in key_map]
    if missing:
        log(f"\n未扫到密钥的库（微信未打开过、enc_key 不在内存）：")
        for rel in missing:
            log(f"  {rel}")
    return result


def main():
    ap = argparse.ArgumentParser(description="微信 DB 密钥提取（被动内存扫描）")
    ap.add_argument("--wxid", default=None, help="目标账号 wxid（默认自动探测第一个）")
    ap.add_argument("--db-dir", default=None, help="db_storage 目录（默认自动探测）")
    ap.add_argument("--label", default=None, help="账号备注名（不填则交互询问）")
    ap.add_argument("--output", default=None, help="输出 all_keys.json 路径")
    ap.add_argument("--list-accounts", action="store_true", help="列出探测到的账号后退出")
    args = ap.parse_args()

    log("=" * 60)
    log("  WeChat DB key extractor — passive memory scan (enc_key)")
    log("=" * 60)

    if args.list_accounts:
        accts = list_wxid_accounts()
        if not accts:
            log("未探测到任何账号（xwechat_files / WeChat Files 下无 db_storage）。")
            return 1
        log(f"探测到 {len(accts)} 个账号：")
        for a in accts:
            log(f"  {a}")
        return 0

    wxid = args.wxid
    db_dir = args.db_dir
    if not db_dir:
        db_dir = auto_detect_db_dir(wxid)
    if not db_dir:
        log("ERROR: 未找到 db_storage。可用 --db-dir 指定，或 --list-accounts 查看账号。")
        return 1
    log(f"DB directory: {db_dir}")

    if not wxid:
        parent = os.path.basename(os.path.dirname(os.path.abspath(db_dir)))
        if parent and parent != "db_storage":
            wxid = parent
    if wxid:
        log(f"Account wxid: {wxid}")

    db_files, salt_to_dbs = collect_db_files(db_dir)
    log(f"Loaded {len(db_files)} DBs, {len(salt_to_dbs)} unique salts")

    pids = _get_pids()
    if not pids:
        log("ERROR: Weixin.exe 未运行。内存扫描需要微信已启动且已登录（密钥已加载进内存）。")
        log("  请先启动并登录微信，再运行本脚本。")
        return 1
    for pid, mem in pids:
        log(f"  Weixin.exe PID={pid} ({mem // 1024}MB)")

    key_map = {}
    remaining_salts = set(salt_to_dbs.keys())
    hex_matches = 0
    t0 = time.time()

    for pid, _mem in pids:
        h = kernel32.OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION, False, pid)
        if not h:
            log(f"[WARN] 无法打开进程 PID={pid}，跳过")
            continue
        try:
            regions = _enum_regions(h)
            total_bytes = sum(sz for _b, sz in regions)
            log(f"\n[*] 扫描 PID={pid}（{total_bytes / 1024 / 1024:.0f}MB，{len(regions)} 区域）")
            scanned = 0
            for idx, (base, size) in enumerate(regions):
                offset = 0
                while offset < size:
                    n = min(CHUNK, size - offset)
                    data = _read_mem(h, base + offset, n)
                    scanned += n
                    if data:
                        hex_matches += _scan_chunk(data, base + offset, pid, db_files,
                                                   salt_to_dbs, key_map, remaining_salts)
                    if n < CHUNK:
                        break
                    offset += n - OVERLAP
                if (idx + 1) % 200 == 0:
                    pct = scanned / total_bytes * 100 if total_bytes else 100
                    log(f"  [{pct:.0f}%] {len(key_map)}/{len(salt_to_dbs)} salts matched, "
                        f"{hex_matches} hex, {time.time() - t0:.0f}s")
        finally:
            kernel32.CloseHandle(h)
        if not remaining_salts:
            log("\n[+] 所有 salt 均已匹配，停止扫描。")
            break

    log(f"\n扫描完成: {time.time() - t0:.0f}s, {hex_matches} 个 x'...' 匹配, "
        f"{len(key_map)}/{len(salt_to_dbs)} salts 命中")

    _cross_verify(db_files, salt_to_dbs, key_map)

    if not key_map:
        log("\nERROR: 未在微信进程内存中扫到任何可验证的 enc_key。")
        log("  可能原因：")
        log("   1) 微信 4.x 把密钥以纯二进制而非 x'...' hex 字面量保存（本路线匹配不到）；")
        log("   2) 微信未登录 / 尚未打开任何数据库（enc_key 未加载进内存）。")
        log("  建议改用 Frida 或 wx_key.dll 路线（抓原始 passphrase，可派生全部 salt）。")
        return 1

    label = (args.label or "").strip()
    if not label and sys.stdin.isatty():
        try:
            label = input("这是谁的账号？请给个备注名（例如：张三，回车跳过）: ").strip()
        except (EOFError, KeyboardInterrupt):
            label = ""
    if label:
        log(f"账号备注名：{label}")

    _save(wxid, db_dir, db_files, salt_to_dbs, key_map, label, args.output)

    log("\n" + "=" * 60)
    log(f"SUCCESS: {len(key_map)}/{len(salt_to_dbs)} salts 从内存还原 enc_key。")
    log("  下一步: 运行 02-解密（decrypt_wechat_db.py 会优先用 all_keys.json 逐库密钥）。")
    log("=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())
