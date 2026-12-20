"""
WeChat DB Decryptor — decrypts SQLCipher4-encrypted WCDB databases.

Usage:
    python decrypt_wechat_db.py --key-file wechat_passphrase.json --input DB_DIR --output DECRYPTED_DIR
    python decrypt_wechat_db.py --passphrase HEX_KEY --input single.db --output decrypted.db
"""
from __future__ import annotations
import io, os, sys, json, hashlib, hmac as hmac_mod, struct, argparse, sqlite3, datetime

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

try:
    from Crypto.Cipher import AES
except ImportError:
    print("ERROR: pycryptodome not installed. Run: pip install pycryptodome")
    sys.exit(1)

PAGE_SZ, KEY_SZ, SALT_SZ = 4096, 32, 16
SQLITE_HDR = b'SQLite format 3\x00'
WAL_MAGIC = 0x377F0682


def derive_keys(passphrase: bytes, salt: bytes):
    """Derive enc_key and mac_key from passphrase and salt."""
    enc_key = hashlib.pbkdf2_hmac("sha512", passphrase, salt, 256000, dklen=KEY_SZ)
    mac_salt = bytes(b ^ 0x3A for b in salt)
    mac_key = hashlib.pbkdf2_hmac("sha512", enc_key, mac_salt, 2, dklen=KEY_SZ)
    return enc_key, mac_key


def verify_page(page_data: bytes, pgno: int, mac_key: bytes) -> bool:
    """Verify HMAC-SHA512 of a database page."""
    hmac_data = page_data[SALT_SZ: PAGE_SZ - 80 + 16]
    stored_hmac = page_data[PAGE_SZ - 64: PAGE_SZ]
    hm = hmac_mod.new(mac_key, hmac_data, hashlib.sha512)
    hm.update(struct.pack("<I", pgno))
    return hm.digest() == stored_hmac


def _decrypt_page(page: bytes, pgno: int, enc_key: bytes) -> bytes:
    """Decrypt one SQLCipher4 page (main-db page or WAL frame page)."""
    iv = page[PAGE_SZ - 80:PAGE_SZ - 64]
    cipher = AES.new(enc_key, AES.MODE_CBC, iv)
    if pgno == 1:
        return SQLITE_HDR + cipher.decrypt(page[16:PAGE_SZ - 80]) + b'\x00' * 80
    return cipher.decrypt(page[:PAGE_SZ - 80]) + b'\x00' * 80


def _parse_wal(wal_path: str):
    """Parse a SQLCipher WAL file.

    Returns (salt1, salt2, frames) or None. `frames` is a list of
    (pgno, dbpages, frame_salt1, frame_salt2, cipher_page).
    """
    try:
        with open(wal_path, 'rb') as f:
            data = f.read()
    except OSError:
        return None
    if len(data) < 32 or struct.unpack('>I', data[0:4])[0] != WAL_MAGIC:
        return None
    salt1 = struct.unpack('>I', data[16:20])[0]
    salt2 = struct.unpack('>I', data[20:24])[0]
    frames = []
    off = 32
    while off + 24 + PAGE_SZ <= len(data):
        pgno, dbpages, fs1, fs2, _, _ = struct.unpack('>6I', data[off:off + 24])
        frames.append((pgno, dbpages, fs1, fs2, data[off + 24:off + 24 + PAGE_SZ]))
        off += 24 + PAGE_SZ
    return salt1, salt2, frames


def _apply_wal(pages: dict, wal_path: str, enc_key: bytes) -> str:
    """Merge live (uncheckpointed) WAL frames into the decrypted page dict.

    A frame is "live" when its header salt matches the WAL header salt
    (the current generation). Frames from earlier generations are stale —
    they were already checkpointed into the main db and must not be applied.
    Returns a status note.
    """
    parsed = _parse_wal(wal_path)
    if parsed is None:
        return "no-wal"
    salt1, salt2, frames = parsed
    if not frames:
        return "wal-empty"
    live = [(pg, page) for (pg, db, fs1, fs2, page) in frames
            if fs1 == salt1 and fs2 == salt2]
    if not live:
        return "wal-checkpointed"
    for pg, page in live:
        if pg >= 1:
            pages[pg] = _decrypt_page(page, pg, enc_key)
    # WAL 里的 page-1 其 pagecount 字段可能滞后，按实际页数修正
    p1 = bytearray(pages[1])
    p1[28:32] = struct.pack('>I', max(pages))
    pages[1] = bytes(p1)
    return f"wal-merged:{len(live)}"


def _write_pages(pages: dict, dst_path: str) -> None:
    with open(dst_path, 'wb') as fout:
        for pgno in sorted(pages):
            fout.write(pages[pgno])


def _is_valid_db(path: str) -> bool:
    try:
        c = sqlite3.connect(path)
        r = c.execute("PRAGMA integrity_check").fetchone()
        c.close()
        return bool(r and r[0] == "ok")
    except Exception:
        return False


def decrypt_database(src_path: str, dst_path: str, enc_key: bytes, mac_key: bytes | None = None) -> bool:
    """Decrypt a single SQLCipher4-encrypted database file (merging live WAL if present)."""
    with open(src_path, 'rb') as f:
        data = f.read()

    if len(data) < PAGE_SZ:
        return False

    total_pages = len(data) // PAGE_SZ + (1 if len(data) % PAGE_SZ else 0)
    pages: dict = {}
    verified = 0
    for pgno in range(1, total_pages + 1):
        offset = (pgno - 1) * PAGE_SZ
        page = data[offset:offset + PAGE_SZ]
        if len(page) < PAGE_SZ:
            page += b'\x00' * (PAGE_SZ - len(page))
        if mac_key and verify_page(page, pgno, mac_key):
            verified += 1
        pages[pgno] = _decrypt_page(page, pgno, enc_key)

    main_pages = dict(pages)
    wal_note = "no-wal"
    wal_path = src_path + '-wal'
    if os.path.exists(wal_path):
        wal_note = _apply_wal(pages, wal_path, enc_key)

    os.makedirs(os.path.dirname(dst_path) if os.path.dirname(dst_path) else '.', exist_ok=True)
    _write_pages(pages, dst_path)

    # 合并了活跃帧后做完整性校验，失败则回退到仅主库（宁缺勿错）
    if wal_note.startswith("wal-merged") and not _is_valid_db(dst_path):
        _write_pages(main_pages, dst_path)
        print(f"    [WAL] 合并后校验失败，回退为仅主库: {os.path.basename(src_path)}")
        return True
    if wal_note.startswith("wal-merged"):
        print(f"    [WAL] 合并 {wal_note.split(':')[1]} 个活跃帧: {os.path.basename(src_path)}")
    elif wal_note == "wal-checkpointed":
        print(f"    [WAL] 已 checkpoint（主库即最新）: {os.path.basename(src_path)}")

    return True


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _audit(audit_file: str | None, step: str, **fields) -> None:
    """可选审计：向 --audit-file 追加一行 JSONL（记录每个库的输入/输出哈希）。"""
    if not audit_file:
        return
    rec = {"ts": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "step": step}
    rec.update(fields)
    d = os.path.dirname(audit_file)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(audit_file, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def main():
    parser = argparse.ArgumentParser(description="Decrypt WeChat SQLCipher4 databases")
    parser.add_argument("--wxid", default=None,
                        help="目标账号 wxid（默认自动探测 keys/ 下唯一账号）")
    parser.add_argument("--key-file", default=None,
                        help="JSON file with passphrase (default: keys/<wxid>/wechat_passphrase.json)")
    parser.add_argument("--passphrase", default=None,
                        help="Passphrase as hex string")
    parser.add_argument("--input", "-i", default=None,
                        help="Input: single .db file or directory of .db files "
                             "(default: auto-detect from all_keys.json _db_dir)")
    parser.add_argument("--output", "-o", default=None,
                        help="Output: decrypted .db file or directory "
                             "(default: decrypted/wechat/<wxid>)")
    parser.add_argument("--audit-file", default=None,
                        help="可选：审计日志路径（记录每个库的输入/输出 SHA256）")
    args = parser.parse_args()

    script_dir = os.path.dirname(os.path.abspath(__file__))

    # 1) 确定 wxid
    wxid = args.wxid
    if not wxid:
        keys_dir = os.path.join(script_dir, "keys")
        if os.path.isdir(keys_dir):
            wxs = [d for d in os.listdir(keys_dir)
                   if os.path.isdir(os.path.join(keys_dir, d))
                   and os.path.exists(os.path.join(keys_dir, d, "wechat_passphrase.json"))]
            if len(wxs) == 1:
                wxid = wxs[0]
            elif len(wxs) > 1:
                print(f"ERROR: 检测到多个账号密钥，请用 --wxid 指定：{', '.join(sorted(wxs))}")
                sys.exit(1)
    if wxid:
        print(f"Account wxid: {wxid}")

    # 2) 定位密钥文件与 all_keys.json
    if args.key_file:
        key_file = args.key_file
    elif wxid:
        key_file = os.path.join(script_dir, "keys", wxid, "wechat_passphrase.json")
    else:
        key_file = os.path.join(script_dir, "wechat_passphrase.json")  # 旧单账号回退

    all_keys_file = (os.path.join(script_dir, "keys", wxid, "all_keys.json")
                     if wxid else os.path.join(script_dir, "all_keys.json"))

    # 旧单账号密钥回退（该账号尚未用新版 keys/ 提取过时）
    if wxid and not os.path.exists(key_file):
        legacy_kf = os.path.join(script_dir, "wechat_passphrase.json")
        legacy_ak = os.path.join(script_dir, "all_keys.json")
        if os.path.exists(legacy_kf):
            print(f"[回退] 未找到 {key_file}，改用旧单账号密钥 wechat_passphrase.json")
            key_file = legacy_kf
            all_keys_file = legacy_ak

    # 3) 加载 passphrase
    passphrase = None
    if args.passphrase:
        try:
            passphrase = bytes.fromhex(args.passphrase)
        except ValueError:
            print("ERROR: Invalid hex passphrase")
            sys.exit(1)
    elif os.path.exists(key_file):
        with open(key_file, encoding='utf-8') as f:
            data = json.load(f)
        pf = data.get("passphrase") or data.get("_passphrase")
        if pf:
            passphrase = bytes.fromhex(pf)
    else:
        print(f"ERROR: 未找到密钥文件 {key_file}")
        print("  Run 01-extract-key first, or pass --passphrase / --key-file.")
        sys.exit(1)

    if not passphrase or len(passphrase) < 16:
        print(f"ERROR: Invalid passphrase (len={len(passphrase) if passphrase else 0})")
        sys.exit(1)

    print("Passphrase: 已加载（出于安全考虑不在日志中显示）")

    # 4) 解析 input：复用提密钥时记录的 db_storage
    if not args.input:
        if os.path.exists(all_keys_file):
            try:
                with open(all_keys_file, encoding='utf-8') as f:
                    _kd = json.load(f)
                args.input = _kd.get("_db_dir")
            except Exception:
                args.input = None
        if not args.input or not os.path.exists(args.input):
            print("ERROR: No --input given and cannot auto-detect db_storage.")
            print("  Run 01-extract-key first (writes all_keys.json with _db_dir),")
            print("  or pass --input PATH explicitly.")
            sys.exit(1)
        print(f"Input (auto-detected): {args.input}")

    # 5) 解析 output：按账号分目录
    if not args.output:
        args.output = (os.path.join(script_dir, "decrypted", "wechat", wxid)
                       if wxid else os.path.join(script_dir, "decrypted", "wechat"))
    print(f"Output: {args.output}")

    # 6) 确定输入模式
    if os.path.isfile(args.input):
        # Single file mode
        src = args.input
        dst = args.output
        in_hash = _sha256(src) if args.audit_file else None
        salt = None
        with open(src, 'rb') as f:
            page1 = f.read(PAGE_SZ)
            salt = page1[:SALT_SZ]
        enc_key, mac_key = derive_keys(passphrase, salt)
        if decrypt_database(src, dst, enc_key, mac_key):
            print(f"  Decrypted: {src} -> {dst}")
            if args.audit_file:
                _audit(args.audit_file, "decrypt_db", file=os.path.basename(src), ok=True,
                       input=src, input_sha256=in_hash,
                       output=dst, output_sha256=_sha256(dst), size=os.path.getsize(dst))
        else:
            print(f"  FAILED: {src}")
            if args.audit_file:
                _audit(args.audit_file, "decrypt_db", file=os.path.basename(src), ok=False,
                       input=src, input_sha256=in_hash)
            sys.exit(1)
    else:
        # Directory mode — also load all_keys.json for per-DB keys
        known_keys = {}
        if os.path.exists(all_keys_file):
            with open(all_keys_file, encoding='utf-8') as f:
                kd = json.load(f)
            for rel, info in kd.items():
                if rel.startswith("_"):
                    continue
                known_keys[rel] = info

        db_files = []
        for root, dirs, files in os.walk(args.input):
            for name in files:
                if name.endswith(".db") and not name.endswith("-wal") and not name.endswith("-shm"):
                    db_files.append(os.path.join(root, name))

        if not db_files:
            print(f"ERROR: No .db files found in {args.input}")
            sys.exit(1)

        print(f"Decrypting {len(db_files)} databases...")
        ok, fail = 0, 0
        for src in db_files:
            rel = os.path.relpath(src, args.input)
            dst = os.path.join(args.output, rel)
            fname = os.path.basename(src)

            in_hash = _sha256(src) if args.audit_file else None
            wal_path = src + "-wal"
            wal_hash = (_sha256(wal_path)
                        if args.audit_file and os.path.exists(wal_path) else None)

            # Try known key first, then derive from passphrase
            enc_key = None
            if rel in known_keys:
                enc_key = bytes.fromhex(known_keys[rel]["enc_key"])
                salt = bytes.fromhex(known_keys[rel]["salt"])
                mac_salt = bytes(b ^ 0x3A for b in salt)
                mac_key = hashlib.pbkdf2_hmac("sha512", enc_key, mac_salt, 2, dklen=KEY_SZ)
            else:
                with open(src, 'rb') as f:
                    page1 = f.read(PAGE_SZ)
                    salt = page1[:SALT_SZ]
                enc_key, mac_key = derive_keys(passphrase, salt)

            ok_flag = False
            try:
                if decrypt_database(src, dst, enc_key, mac_key):
                    sz_mb = round(os.path.getsize(dst) / 1024 / 1024, 1)
                    print(f"  OK: {fname} ({sz_mb}MB)")
                    ok += 1
                    ok_flag = True
                else:
                    print(f"  FAIL: {fname} (file too small)")
                    fail += 1
            except Exception as e:
                print(f"  FAIL: {fname} — {e}")
                fail += 1

            if args.audit_file:
                out_hash = _sha256(dst) if (ok_flag and os.path.exists(dst)) else None
                _audit(args.audit_file, "decrypt_db", file=rel, ok=ok_flag,
                       input=src, input_sha256=in_hash,
                       wal=wal_path if wal_hash else None, wal_sha256=wal_hash,
                       output=dst, output_sha256=out_hash,
                       size=os.path.getsize(dst) if (ok_flag and os.path.exists(dst)) else None)

        print(f"\nResult: {ok} decrypted, {fail} failed")
        print(f"Output: {args.output}")
        if ok == 0:
            print("\nFAILED: no database could be decrypted.")
            print("  Check that the key/passphrase is valid and the input dir is the real db_storage.")
            sys.exit(1)
        print("\nSUCCESS: databases decrypted.")
        print("  Next step: use GUI「更多 → 仅分析 / 重新生成最新报告」或运行 `python -m analyze.main` 生成报告。")


if __name__ == "__main__":
    main()
