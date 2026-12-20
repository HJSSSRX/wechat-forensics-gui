"""
QQ NT Database Decryptor — AES-256-CBC, page-level decryption.
Supports NTQQ 9.x encrypted databases (wrapper.node format).

Usage:
    python decrypt_qq_db.py --key "16CHARKEY" --input RAW_DB_DIR --output DECRYPTED_DIR
    python decrypt_qq_db.py --key-file qq_key.txt --input single.db --output decrypted.db
"""
from __future__ import annotations
import io, os, sys, json, hashlib, hmac as hmac_mod, struct, argparse

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

try:
    from Crypto.Cipher import AES
except ImportError:
    print("ERROR: pycryptodome not installed. Run: pip install pycryptodome")
    sys.exit(1)

PAGE_SZ = 4096
SQLITE_HDR = b'SQLite format 3\x00'
HEADER_SIZE = 1024


def derive_key(passphrase: str, salt: bytes) -> bytes:
    """Derive AES-256 key from passphrase (16-char ASCII)."""
    key = passphrase.encode('utf-8')
    if len(key) < 32:
        key = key.ljust(32, b'\x00')
    return key[:32]


def derive_mac_key(enc_key: bytes, salt: bytes) -> bytes:
    """Derive HMAC key (mac_salt = salt XOR 0x3A)."""
    mac_salt = bytes(b ^ 0x3A for b in salt)
    return hashlib.pbkdf2_hmac('sha1', enc_key, mac_salt, 4000, dklen=20)


def verify_hmac(page_data: bytes, pgno: int, mac_key: bytes) -> bool:
    """Verify page HMAC-SHA1."""
    hmac_data = page_data[16:PAGE_SZ - 36]
    stored_hmac = page_data[PAGE_SZ - 20:PAGE_SZ]
    hm = hmac_mod.new(mac_key, hmac_data, 'sha1')
    hm.update(struct.pack('<I', pgno))
    return hm.digest() == stored_hmac


def decrypt_database(src_path: str, dst_path: str, key_str: str) -> bool:
    """Decrypt a single QQ NT database file."""
    with open(src_path, 'rb') as f:
        data = f.read()

    if len(data) <= HEADER_SIZE:
        return False

    enc_data = data[HEADER_SIZE:]
    page1 = enc_data[:PAGE_SZ]
    salt = page1[:16]

    enc_key = derive_key(key_str, salt)
    mac_key = derive_mac_key(enc_key, salt)

    total_pages = len(enc_data) // PAGE_SZ

    os.makedirs(os.path.dirname(dst_path) if os.path.dirname(dst_path) else '.', exist_ok=True)

    with open(dst_path, 'wb') as fout:
        for pgno in range(1, total_pages + 1):
            offset = (pgno - 1) * PAGE_SZ
            page = enc_data[offset:offset + PAGE_SZ]
            if len(page) < PAGE_SZ:
                page += b'\x00' * (PAGE_SZ - len(page))

            iv = page[PAGE_SZ - 96:PAGE_SZ - 80]
            cipher = AES.new(enc_key, AES.MODE_CBC, iv)

            if pgno == 1:
                dec = cipher.decrypt(page[16:PAGE_SZ - 96])
                fout.write(SQLITE_HDR + dec + b'\x00' * 96)
            else:
                dec = cipher.decrypt(page[:PAGE_SZ - 96])
                fout.write(dec + b'\x00' * 96)

    return True


def main():
    parser = argparse.ArgumentParser(description="Decrypt QQ NT databases")
    parser.add_argument("--key", default=None, help="16-character ASCII encryption key")
    parser.add_argument("--key-file", default=None, help="File containing the key")
    parser.add_argument("--input", "-i", required=True, help="Input: .db file or directory")
    parser.add_argument("--output", "-o", required=True, help="Output: decrypted file or directory")
    args = parser.parse_args()

    # Load key
    key_str = None
    if args.key:
        key_str = args.key.strip()
    elif args.key_file and os.path.exists(args.key_file):
        with open(args.key_file, 'r') as f:
            key_str = f.read().strip()
    else:
        # Try default locations
        for loc in ["qq_key.txt", "keys/qq_key.txt", "qq_passphrase.json"]:
            if os.path.exists(loc):
                if loc.endswith('.json'):
                    with open(loc) as f:
                        data = json.load(f)
                    key_str = data.get("key") or data.get("passphrase", "")
                else:
                    with open(loc) as f:
                        key_str = f.read().strip()
                if key_str:
                    break

    if not key_str:
        print("ERROR: No key provided. Use --key, --key-file, or run extract_key first.")
        print("  Extract key: powershell -File qq/extract_key_qq.ps1")
        sys.exit(1)

    if len(key_str) != 16:
        print(f"WARNING: Key is {len(key_str)} chars (expected 16). Trying anyway...")

    print(f"Key: {key_str}")

    if os.path.isfile(args.input):
        # Single file mode
        if decrypt_database(args.input, args.output, key_str):
            print(f"  OK: {args.input} -> {args.output}")
        else:
            print(f"  FAIL: {args.input}")
            sys.exit(1)
    else:
        # Directory mode
        db_files = []
        for root, dirs, files in os.walk(args.input):
            for name in files:
                if name.endswith('.db') and not name.endswith('-wal') and not name.endswith('-shm'):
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
            try:
                if decrypt_database(src, dst, key_str):
                    sz_mb = round(os.path.getsize(dst) / 1024 / 1024, 1)
                    print(f"  OK: {fname} ({sz_mb}MB)")
                    ok += 1
                else:
                    print(f"  FAIL: {fname} (too small)")
                    fail += 1
            except Exception as e:
                print(f"  FAIL: {fname} - {e}")
                fail += 1

        print(f"\nResult: {ok} decrypted, {fail} failed")
        print(f"Output: {args.output}")


if __name__ == "__main__":
    main()
