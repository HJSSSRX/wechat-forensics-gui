# -*- coding: utf-8 -*-
"""
微信自适应重定位（Frida 路线 · 偏移侦察）

能力：
  1. 指纹：识别 Weixin.exe / Weixin.dll 版本、大小、SHA256
  2. 策略库：版本指纹 -> 已验证 hook 偏移（wechat/strategies/wechat_strategies.json）
  3. 自动侦察：解析 PE 节表，定位 "MMV1" 魔数字符串的 RIP 相对 LEA 引用，
     回推函数入口，生成候选 codec 偏移
  4. 转正：--promote 0xOFFSET 把经真实登录 HMAC 验证过的偏移写入策略库

用法：
  python wechat_adaptive.py                 # 指纹 + 命中策略库 / 现场侦察候选
  python wechat_adaptive.py --force         # 跳过策略库，强制现场侦察
  python wechat_adaptive.py --promote 0xXXXXX  # 候选经 HMAC 验证后转正入策略库

背景（交接包实测）：
  password 在微信 4.1.10+ 是瞬态二进制，只在 codec 配置函数参数里出现一次。
  该函数内部引用 "MMV1" 魔数，据此可自动回推 hook 偏移；微信升级后重跑即可。
"""
import hashlib
import io
import json
import os
import struct
import sys
import time

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
STRATEGY_DIR = os.path.join(SCRIPT_DIR, "strategies")
DEFAULT_STRATEGY_FILE = os.path.join(STRATEGY_DIR, "wechat_strategies.json")
DEFAULT_RELOCATE_FILE = os.path.join(STRATEGY_DIR, "relocate_latest.json")
DEFAULT_WEIXIN_EXE = r"C:\Program Files\Tencent\Weixin\Weixin.exe"


# --------------------------------------------------------------------------
# PE 解析与 RVA 映射
# --------------------------------------------------------------------------

def parse_pe_sections(path):
    """返回 (data, rva_to_off, off_to_rva, sections)。"""
    with open(path, "rb") as f:
        data = f.read()
    if data[:2] != b"MZ":
        raise ValueError("不是有效 PE 文件")
    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    if data[e_lfanew:e_lfanew + 4] != b"PE\0\0":
        raise ValueError("PE 签名错误")
    coff = e_lfanew + 4
    nsec = struct.unpack_from("<H", data, coff + 2)[0]
    opt_size = struct.unpack_from("<H", data, coff + 16)[0]
    sec_off = coff + 20 + opt_size
    sections = []
    for i in range(nsec):
        p = sec_off + i * 40
        va, vsize, raw, rsize = struct.unpack_from("<IIII", data, p + 12)
        sections.append({"va": va, "vsize": vsize, "raw": raw, "rsize": rsize,
                         "name": data[p:p + 8].rstrip(b"\0").decode("latin1", "replace")})
    sections.sort(key=lambda s: s["va"])

    def rva_to_off(rva):
        for s in sections:
            span = max(s["vsize"], s["rsize"])
            if s["va"] <= rva < s["va"] + span:
                off = s["raw"] + (rva - s["va"])
                if off < len(data):
                    return off
        return None

    def off_to_rva(off):
        for s in sections:
            if s["raw"] <= off < s["raw"] + max(s["rsize"], s["vsize"]):
                return s["va"] + (off - s["raw"])
        return None

    return data, rva_to_off, off_to_rva, sections


def file_sha256(path, cache_dir=None):
    """全文件 SHA256，带缓存（Weixin.dll 约 200MB，只算一次）。"""
    size = os.path.getsize(path)
    mtime = os.path.getmtime(path)
    key = f"{path}|{size}|{mtime}"
    cache = None
    if cache_dir:
        try:
            os.makedirs(cache_dir, exist_ok=True)
            cache = os.path.join(cache_dir, "fingerprint_cache.json")
            if os.path.exists(cache):
                try:
                    with open(cache, "r", encoding="utf-8") as f:
                        store = json.load(f)
                    if store.get(key):
                        return store[key]
                except Exception:
                    pass
        except Exception:
            cache = None
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    digest = h.hexdigest()
    if cache:
        try:
            store = {}
            if os.path.exists(cache):
                try:
                    with open(cache, "r", encoding="utf-8") as f:
                        store = json.load(f)
                except Exception:
                    store = {}
            store[key] = digest
            with open(cache, "w", encoding="utf-8") as f:
                json.dump(store, f)
        except Exception:
            pass  # 缓存只读/无权限时不报错，仅放弃缓存
    return digest


# --------------------------------------------------------------------------
# 指纹
# --------------------------------------------------------------------------

def _file_version(path):
    try:
        import ctypes
        size = ctypes.windll.version.GetFileVersionInfoSizeW(path, None)
        if not size:
            return ""
        buf = ctypes.create_string_buffer(size)
        ctypes.windll.version.GetFileVersionInfoW(path, 0, size, buf)
        ver = (ctypes.c_uint32 * 4)()
        plen = ctypes.c_uint32()
        ctypes.windll.version.VerQueryValueW(buf, "\\", ctypes.byref(ver), ctypes.byref(plen))
        v = (ver[2] >> 16, ver[2] & 0xFFFF, ver[1] >> 16, ver[1] & 0xFFFF)
        return ".".join(str(x) for x in v[:3]) + (f".{v[3]}" if v[3] else "")
    except Exception:
        return ""


def get_dll_path(exe_path=DEFAULT_WEIXIN_EXE):
    """由 Weixin.exe 路径推导当前版本目录下的 Weixin.dll。"""
    exe_dir = os.path.dirname(os.path.abspath(exe_path))
    version = _file_version(exe_path)
    for name in [version, "Weixin.dll"]:
        p = os.path.join(exe_dir, name, "Weixin.dll")
        if os.path.isfile(p):
            return p
    for root, _dirs, files in os.walk(exe_dir):
        for f in files:
            if f.lower() == "weixin.dll":
                return os.path.join(root, f)
    return None


def fingerprint(exe_path=DEFAULT_WEIXIN_EXE, cache_dir=None):
    dll = get_dll_path(exe_path)
    if not dll or not os.path.isfile(dll):
        return {"exe_path": exe_path, "dll_path": None, "error": "Weixin.dll not found"}
    return {
        "exe_path": exe_path,
        "exe_version": _file_version(exe_path),
        "dll_path": dll,
        "dll_version": _file_version(dll),
        "dll_size": os.path.getsize(dll),
        "dll_sha256": file_sha256(dll, cache_dir),
        "fingerprint_time": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


# --------------------------------------------------------------------------
# MMV1 侦察
# --------------------------------------------------------------------------

def _function_start_candidates(data, ref_off, off_to_rva, back=512):
    """由引用点回推可能的函数入口（file offset 列表）。"""
    starts = []
    lo = max(0, ref_off - back)
    window = data[lo:ref_off]
    # 1) 优先找编译器函数边界：成片 0xCC 后的第一个字节
    i = len(window) - 1
    while i >= 0:
        if window[i] == 0xCC:
            j = i
            while j >= 0 and window[j] == 0xCC:
                j -= 1
            if i - j >= 2:
                starts.append(lo + i + 1)
                break
        i -= 1
    # 2) 常见 x64 函数序言模式
    prologues = [
        b"\x48\x89\x5c\x24", b"\x48\x89\x6c\x24", b"\x48\x89\x74\x24", b"\x48\x89\x7c\x24",
        b"\x4c\x89\x64\x24", b"\x40\x53", b"\x40\x55", b"\x40\x56", b"\x40\x57",
        b"\x41\x54", b"\x48\x83\xec", b"\x55",
    ]
    for pat in prologues:
        pos = window.rfind(pat)
        if pos >= 0:
            starts.append(lo + pos)
    return sorted(set(starts))


def _has_cc_pad(data, s_off, n=2):
    """候选入口前面是否有 n 个连续 0xCC 填充（真正函数边界的最强特征）。

    编译器在函数之间填充 0xCC（int3）；而「序言模式」可能命中指令流中间的
    假入口（如 0x55 恰好是某条指令的字节）。0xCC 填充是判断真入口的可靠信号。
    """
    return b"\xcc" * n in data[max(0, s_off - 8):s_off]


def relocate(exe_path=DEFAULT_WEIXIN_EXE, expected=None, dump_file=None):
    """扫描 Weixin.dll 中 MMV1 引用，回推函数入口，输出候选 codec 偏移。"""
    dll = get_dll_path(exe_path)
    if not dll:
        return {"error": "Weixin.dll not found"}
    data, rva_to_off, off_to_rva, sections = parse_pe_sections(dll)

    magic = b"MMV1"
    string_rvas = []
    pos = 0
    while True:
        idx = data.find(magic, pos)
        if idx < 0:
            break
        rva = off_to_rva(idx)
        if rva is not None:
            string_rvas.append(rva)
        pos = idx + 1
    if not string_rvas:
        return {"error": "未找到 MMV1 字符串", "fingerprint": fingerprint(exe_path, STRATEGY_DIR)}

    # RIP-relative LEA：REX.W(48/4C) 8D /r, mod=00 rm=101
    ref_offs = []
    n = len(data)
    string_rva_set = set(string_rvas)
    i = 0
    while True:
        j1 = data.find(b"\x48\x8d", i)
        j2 = data.find(b"\x4c\x8d", i)
        if j1 < 0:
            i = j2
        elif j2 < 0:
            i = j1
        else:
            i = j1 if j1 < j2 else j2
        if i < 0 or i + 7 > n:
            break
        if (data[i + 2] & 0xC7) == 0x05:
            insn_rva = off_to_rva(i)
            if insn_rva is not None:
                disp = struct.unpack_from("<i", data, i + 3)[0]
                target = insn_rva + 7 + disp
                if target in string_rva_set:
                    ref_offs.append((i, insn_rva, target))
        i += 1

    if not ref_offs:
        return {"error": "未找到 MMV1 的 LEA 引用", "fingerprint": fingerprint(exe_path, STRATEGY_DIR),
                "strings": string_rvas}

    candidates = {}
    for file_off, insn_rva, target_rva in ref_offs:
        starts = _function_start_candidates(data, file_off, off_to_rva)
        for s_off in starts:
            s_rva = off_to_rva(s_off)
            if s_rva is None:
                continue
            if s_rva not in candidates:
                candidates[s_rva] = {"rva": s_rva, "refs": [],
                                     "cc_pad": _has_cc_pad(data, s_off)}
            candidates[s_rva]["refs"].append({"lea_rva": insn_rva, "string_rva": target_rva})

    if not candidates:
        return {"error": "未能从引用回推函数入口", "fingerprint": fingerprint(exe_path, STRATEGY_DIR),
                "strings": string_rvas}

    cand_list = []
    for c in candidates.values():
        c["refs"] = sorted(c["refs"], key=lambda x: x["lea_rva"])
        dist = min(abs(c["rva"] - r["lea_rva"]) for r in c["refs"])
        # 排序优先级：expected 命中 > 前面有 0xCC 填充（真函数边界）> 引用数多 > 距离近
        score = (0 if expected and c["rva"] == expected else 1,
                 0 if c["cc_pad"] else 1,
                 -len(c["refs"]), dist, c["rva"])
        c["score"] = score
        cand_list.append(c)
    cand_list.sort(key=lambda x: x["score"])
    for i, c in enumerate(cand_list):
        c["rank"] = i + 1

    result = {
        "dll_path": dll,
        "fingerprint": fingerprint(exe_path, STRATEGY_DIR),
        "strings": string_rvas,
        "candidates": cand_list,
        "expected": expected,
        "expected_found": any(c["rva"] == expected for c in cand_list) if expected else None,
    }
    if dump_file:
        os.makedirs(os.path.dirname(os.path.abspath(dump_file)), exist_ok=True)
        with open(dump_file, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
    return result


# --------------------------------------------------------------------------
# 策略库
# --------------------------------------------------------------------------

def load_strategies(path=DEFAULT_STRATEGY_FILE):
    if not os.path.exists(path):
        return {"strategies": {}}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"strategies": {}}


def save_strategies(store, path=DEFAULT_STRATEGY_FILE):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(store, f, ensure_ascii=False, indent=2)


def find_strategy(store, fp):
    """按 dll_size + sha256 精确匹配。"""
    for k, s in store.get("strategies", {}).items():
        if (s.get("dll_size") == fp.get("dll_size") and
                s.get("dll_sha256") == fp.get("dll_sha256")):
            return k, s
    return None, None


def promote_candidate(fp, codec_offset, relocate_result=None, path=DEFAULT_STRATEGY_FILE):
    """候选偏移经 HMAC 验证通过后，提升为已验证策略。"""
    store = load_strategies(path)
    key = "wechat-" + (fp.get("dll_sha256") or "unknown")[:16]
    old = store.get("strategies", {}).get(key, {})
    old.update({
        "version": fp.get("dll_version") or fp.get("exe_version") or old.get("version", "unknown"),
        "dll_path": fp.get("dll_path"),
        "dll_size": fp.get("dll_size"),
        "dll_sha256": fp.get("dll_sha256"),
        "verified": True,
        "verified_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "offsets": {**old.get("offsets", {}), "codec": codec_offset},
        "kdf": old.get("kdf", {
            "pbkdf2_hash": "sha512",
            "iterations": 256000,
            "dklen": 32,
            "mac_salt_xor": "0x3A",
            "mac_iterations": 2,
            "page_size": 4096,
            "reserve": 80,
        }),
    })
    if relocate_result:
        old["mmv1_strings"] = relocate_result.get("strings", [])
        old["candidates"] = relocate_result.get("candidates", [])
    store.setdefault("strategies", {})[key] = old
    save_strategies(store, path)
    return key


if __name__ == "__main__":
    import argparse
    if hasattr(sys.stdout, "buffer"):
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="微信自适应重定位")
    ap.add_argument("offset", nargs="?", default=None, help="已知正确偏移（自检用，可选）")
    ap.add_argument("--force", action="store_true", help="跳过策略库命中，强制现场侦察")
    ap.add_argument("--promote", default=None, help="把 0xOFFSET 转正写入策略库")
    ap.add_argument("--wechat-exe", default=DEFAULT_WEIXIN_EXE)
    args = ap.parse_args()

    fp = fingerprint(args.wechat_exe, STRATEGY_DIR)
    if fp.get("error"):
        print("ERROR:", fp["error"], f"(exe={args.wechat_exe})")
        sys.exit(1)

    # 策略库命中
    if not args.force and not args.promote:
        k, s = find_strategy(load_strategies(), fp)
        if s and s.get("verified"):
            off = s["offsets"].get("codec")
            print("[策略库命中] version=%s sha256=%s" % (s.get("version"), fp["dll_sha256"][:16]))
            print("              codec = +0x%X（已验证，可直接抓取）" % off)
            sys.exit(0)

    # 转正
    if args.promote:
        try:
            off = int(args.promote, 0)
        except ValueError:
            print("ERROR: --promote 需要 0x 开头的十六进制偏移")
            sys.exit(1)
        res = relocate(args.wechat_exe, expected=off, dump_file=DEFAULT_RELOCATE_FILE)
        # 防误配：偏移必须是当前 DLL 的候选，否则版本升级后会把旧偏移配到新指纹
        if "error" not in res and res.get("candidates"):
            cand_rvas = [c["rva"] for c in res["candidates"]]
            if off not in cand_rvas:
                print("ERROR: +0x%X 不是当前 DLL（%s %s）的候选偏移。" %
                      (off, fp.get("dll_version"), fp["dll_sha256"][:16]))
                for c in res["candidates"][:5]:
                    print("  候选 rank%d +0x%X" % (c["rank"], c["rva"]))
                print("微信可能已升级，--promote 的偏移与当前 DLL 不符，已拒绝写入。")
                print("请用当前 rank1 偏移重新抓密钥、HMAC 验证后，再 --promote 该偏移。")
                sys.exit(2)
        key = promote_candidate(fp, off, res if "error" not in res else None)
        print("[转正] 已写入策略库 key=%s codec=+0x%X" % (key, off))
        sys.exit(0)

    # 现场侦察
    expected = int(args.offset, 0) if args.offset else None
    res = relocate(args.wechat_exe, expected=expected, dump_file=DEFAULT_RELOCATE_FILE)
    if "error" in res:
        print("ERROR:", res["error"])
        sys.exit(1)

    print("fingerprint: %s size=%d" % (fp["dll_sha256"][:16], fp["dll_size"]))
    print("version:     exe=%s dll=%s" % (fp.get("exe_version"), fp.get("dll_version")))
    print("MMV1 strings:", [hex(x) for x in res["strings"]])
    print("expected found:", res.get("expected_found"))
    print("candidates:")
    for c in res["candidates"][:10]:
        print("  rank%d +0x%X refs=%d nearest_lea=+0x%X" %
              (c["rank"], c["rva"], len(c["refs"]), c["refs"][0]["lea_rva"]))
    print()
    print("下一步：用 rank1 偏移抓密钥，HMAC 验证通过后")
    print("  python wechat_adaptive.py --promote 0x%X" % res["candidates"][0]["rva"])
