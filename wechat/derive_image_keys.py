# -*- coding: utf-8 -*-
"""派生微信图片 .dat 的解密密钥（独立进程运行，避免 GUI 进程被 spawn 干扰）。

输出 JSON：{"msg_dir":..., "account":..., "xor_key":4, "uin":..., "aes_key":"..."}
用法：python derive_image_keys.py [--wxid WXID] [--out FILE]
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import image_decrypt as ID  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wxid", default="")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)

    msg_dir, account = ID.detect_msg_dir(args.wxid)
    if not msg_dir:
        print(json.dumps({"error": "未找到含 .dat 的微信 msg 目录"}, ensure_ascii=False))
        return 2

    dats = sorted(glob.glob(os.path.join(msg_dir, "**", "*.dat"), recursive=True))
    dk = ID.derive_image_keys(account, dats)
    out = {
        "msg_dir": msg_dir,
        "account": account,
        "dat_count": len(dats),
        "xor_key": dk.get("xor_key"),
        "uin": dk.get("uin"),
        "aes_key": dk.get("aes_key"),
    }
    text = json.dumps(out, ensure_ascii=False)
    print(text)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
