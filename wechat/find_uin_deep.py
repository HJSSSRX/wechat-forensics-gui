
# -*- coding: utf-8 -*-
"""深度搜索 uin：在 [0, 2^32) 内找 md5(str(uin))[:4] == suffix 的候选，并用 V2 密文块验证 aes_key。

用于新版微信（4.2+）在原「uin&0xFF==xor_key」约束下搜不到时的兜底。
用法：python find_uin_deep.py --suffix 81f8 --wxid wxid_xxx --msg-dir DIR [--out FILE]
"""
from __future__ import annotations
import argparse, glob, hashlib, json, os, sys, time
import concurrent.futures as cf

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import image_decrypt as ID


def scan(lo, hi, suffix):
    hits = []
    md5 = hashlib.md5
    for u in range(lo, hi):
        if md5(str(u).encode()).hexdigest()[:4] == suffix:
            hits.append(u)
    return hits


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--suffix", required=True)
    ap.add_argument("--wxid", required=True, help="干净 wxid（不含 _XXXX 后缀）")
    ap.add_argument("--msg-dir", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--workers", type=int, default=0)
    args = ap.parse_args(argv)

    total = 1 << 32
    workers = args.workers or min(os.cpu_count() or 4, 16)
    chunk = total // workers
    ranges = [(i * chunk, min((i + 1) * chunk, total)) for i in range(workers)]

    # 取 3 个 V2 密文块做验证
    blocks = []
    for f in sorted(glob.glob(os.path.join(args.msg_dir, "**", "*.dat"), recursive=True))[:400]:
        try:
            with open(f, "rb") as fp:
                h = fp.read(31)
        except OSError:
            continue
        if h[:6] == ID.V2_MAGIC and len(h) >= 31:
            b = h[15:31]
            if b not in blocks:
                blocks.append(b)
            if len(blocks) >= 3:
                break
    print(f"验证块 {len(blocks)} 个，候选空间 {total:,}，{workers} 进程", flush=True)

    t0 = time.time()
    hits = []
    with cf.ProcessPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(scan, lo, hi, args.suffix) for lo, hi in ranges]
        done = 0
        for fu in cf.as_completed(futs):
            hits.extend(fu.result())
            done += 1
            print(f"  已完成 {done}/{workers} 段，累计候选 {len(hits)}，{time.time()-t0:.0f}s", flush=True)

    print(f"候选 {len(hits)} 个，耗时 {time.time()-t0:.0f}s", flush=True)

    found = None
    for u in hits:
        ak = hashlib.md5(f"{u}{args.wxid}".encode()).hexdigest()[:16]
        if all(ID._is_valid_image_head(ID._aes_dec_block(b, ak)) for b in blocks):
            found = (u, ak)
            break

    out = {"suffix": args.suffix, "wxid": args.wxid, "candidates": len(hits),
           "uin": found[0] if found else None,
           "aes_key": found[1] if found else None,
           "xor_key": (found[0] & 0xFF) if found else None,
           "elapsed_s": round(time.time() - t0, 1)}
    print(json.dumps(out, ensure_ascii=False), flush=True)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
    return 0 if found else 1


if __name__ == "__main__":
    raise SystemExit(main())
