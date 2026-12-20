# -*- coding: utf-8 -*-
"""取证固定：把源 db_storage（.db + -wal + -shm 三件套）复制成只读快照，逐文件 SHA256 留痕。

用法（在工具根目录）：
    python evidence.py [--wxid wxid_xxx] [--input DB_STORAGE] [--operator 张三]
                       [--out-dir evidence] [--case-dir evidence/<wxid>_<ts>]

输出（案例目录）：
    manifest.json   源文件哈希清单 + 元信息（操作人/时间/源根/工具版本）
    storage/        只读快照（完整复制 db_storage，含 -wal/-shm）

末尾打印 EVIDENCE_DIR=<绝对路径>，供 oneclick.py 或人工解析。
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil

import audit

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
TOOL_VERSION = "1.0"


def _all_keys_file_of(wxid: str | None) -> str:
    if wxid:
        return os.path.join(SCRIPT_DIR, "wechat", "keys", wxid, "all_keys.json")
    return os.path.join(SCRIPT_DIR, "wechat", "all_keys.json")


def _auto_detect_wxid() -> str | None:
    """复用 decrypt 的做法：keys/ 下唯一账号则自动采用。"""
    keys_dir = os.path.join(SCRIPT_DIR, "wechat", "keys")
    if not os.path.isdir(keys_dir):
        return None
    wxs = [d for d in os.listdir(keys_dir)
           if os.path.isdir(os.path.join(keys_dir, d))
           and os.path.exists(os.path.join(keys_dir, d, "wechat_passphrase.json"))]
    return wxs[0] if len(wxs) == 1 else None


def _auto_detect_db_dir(wxid: str | None) -> str | None:
    """从 all_keys.json 的 _db_dir 读源 db_storage 路径（与 decrypt 一致）。"""
    ak = _all_keys_file_of(wxid)
    if not os.path.isfile(ak):
        return None
    try:
        with open(ak, encoding="utf-8") as f:
            data = json.load(f)
        d = data.get("_db_dir")
        return d if d and os.path.isdir(d) else None
    except Exception:
        return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="取证固定：只读快照 + SHA256 哈希留痕")
    ap.add_argument("--wxid", default=None, help="目标账号 wxid")
    ap.add_argument("--input", "-i", default=None,
                    help="源 db_storage 目录（默认从 all_keys.json _db_dir 自动探测）")
    ap.add_argument("--operator", default=None, help="操作人姓名（默认系统用户名）")
    ap.add_argument("--out-dir", default=None, help="输出根目录（默认 evidence/）")
    ap.add_argument("--case-dir", default=None,
                    help="直接指定案例目录（跳过自动命名），供 oneclick 复用")
    args = ap.parse_args(argv)

    operator = audit.get_operator(args.operator)

    src = args.input or _auto_detect_db_dir(args.wxid)
    if not src:
        print("ERROR: 未指定 --input 且无法从 all_keys.json 自动探测 db_storage。")
        print("  请先提密钥（01/01b），或显式传 --input 指向 db_storage。")
        return 1
    src = os.path.abspath(src)
    if not os.path.isdir(src):
        print(f"ERROR: 源目录不存在：{src}")
        return 1

    wxid = args.wxid or _auto_detect_wxid() or "unknown"
    if args.case_dir:
        case_dir = os.path.abspath(args.case_dir)
    else:
        out_root = os.path.abspath(args.out_dir or os.path.join(SCRIPT_DIR, "evidence"))
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        case_dir = os.path.join(out_root, f"{wxid}_{ts}")
    storage_dir = os.path.join(case_dir, "storage")

    print(f"取证固定：{src}")
    print(f"  -> {storage_dir}")
    os.makedirs(case_dir, exist_ok=True)

    # 完整复制（含 -wal/-shm 三件套）
    shutil.copytree(src, storage_dir)

    # 逐文件哈希
    files = []
    for root, _dirs, names in os.walk(storage_dir):
        for name in names:
            p = os.path.join(root, name)
            rel = os.path.relpath(p, storage_dir).replace("\\", "/")
            sha, size = audit.hash_file(p)
            files.append({"path": rel, "size": size, "sha256": sha})
    files.sort(key=lambda x: x["path"])

    manifest = {
        "case_id": os.path.basename(case_dir),
        "operator": operator,
        "captured_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "tool_version": TOOL_VERSION,
        "source_root": src,
        "file_count": len(files),
        "total_bytes": sum(f["size"] for f in files),
        "note": "快照复制自微信 db_storage（.db + -wal + -shm 三件套一并复制），"
                "解密只跑在此快照上、不改动源。若微信仍在运行，-wal 可能变化；"
                "建议先退出登录再固定，本清单记录的是复制时刻的状态。",
        "files": files,
    }
    with open(os.path.join(case_dir, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)

    print(f"  已固定 {len(files)} 个文件，{manifest['total_bytes']:,} 字节。")
    print(f"  操作人：{operator}")
    print(f"  manifest.json 已写入。")
    print(f"EVIDENCE_DIR={case_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
