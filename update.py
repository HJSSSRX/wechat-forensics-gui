# -*- coding: utf-8 -*-
"""自动更新客户端：检测新版本 -> 弹窗提示 -> 下载校验 -> 覆盖安装。

既可在启动时被 oneclick.py / gui.py 调用（maybe_check_update），
也可独立运行（update.bat）：python update.py [--check]

更新源在 update_config.json 里配置（HTTP 或本地/UNC 文件路径）。
安全：release.json 带 Ed25519 签名（update_pubkey.pem 校验）+ zip 的 sha256 校验，
两者都通过才安装；只覆盖代码文件，绝不碰 decrypted/reports/keys 等数据目录。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import ssl
import sys
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
VERSION_FILE = os.path.join(HERE, "version.json")
CONFIG_FILE = os.path.join(HERE, "update_config.json")
PUBKEY_FILE = os.path.join(HERE, "update_pubkey.pem")
STAGING = os.path.join(HERE, "_update_staging")

# 更新时绝不覆盖的数据目录 / 文件（即便 zip 里意外出现也跳过）
DATA_DIRS = {"decrypted", "reports", "audit", "evidence", "keys",
             "config", "cc-deploy", "runtime", "wheels",
             "__pycache__", "_dev", "_release", "_update_staging", "文档"}
NEVER_OVERWRITE = {"update_config.json"}

UA = "wechat-qq-forensics-updater/1.0"


def load_config() -> dict:
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"enabled": False, "source": "", "channel": "stable",
                "auto_check": False, "timeout_sec": 15}


def current_version() -> str:
    try:
        with open(VERSION_FILE, "r", encoding="utf-8") as f:
            return json.load(f).get("version", "0.0.0")
    except Exception:
        return "0.0.0"


def parse_version(v: str) -> tuple[int, ...]:
    m = re.findall(r"\d+", str(v))
    return tuple(int(x) for x in m[:3]) or (0, 0, 0)


def is_newer(remote: str, local: str) -> bool:
    return parse_version(remote) > parse_version(local)


def _is_url(s: str) -> bool:
    return str(s).lower().startswith(("http://", "https://"))


def _ssl_context():
    """TLS 上下文：优先用 certifi 内置的 Mozilla CA 证书包（跨机器一致，
    不依赖 Windows 系统证书存储——干净/无人值守的 Windows 上系统根证书常不完整）。
    证书包缺失时回退系统默认证书。始终保持 TLS 校验，绝不降级为不校验。"""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _urlopen(url: str, timeout: int):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    return urllib.request.urlopen(req, timeout=timeout, context=_ssl_context())


def fetch_release(source: str, timeout: int = 15) -> dict:
    if _is_url(source):
        with _urlopen(source, timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    with open(source, "r", encoding="utf-8") as f:
        return json.load(f)


def _resolve_package_url(pkg_url: str, source: str) -> str:
    if _is_url(pkg_url):
        return pkg_url
    if _is_url(source):
        from urllib.parse import urljoin
        return urljoin(source, pkg_url)
    return os.path.join(os.path.dirname(os.path.abspath(source)), pkg_url)


def _download(url: str, dest: str) -> None:
    if _is_url(url):
        with _urlopen(url, 120) as r, open(dest, "wb") as f:
            shutil.copyfileobj(r, f)
    else:
        shutil.copyfile(url, dest)


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _canonical(d: dict) -> bytes:
    return json.dumps(d, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")


def _crypto_available() -> bool:
    """全新解压、还没跑过 安装.bat 时 runtime 里没有 pycryptodome。"""
    try:
        import Crypto  # noqa: F401
        return True
    except ImportError:
        return False


def verify_release(release: dict) -> bool:
    sig_hex = release.get("signature")
    if not sig_hex:
        return False
    if not _crypto_available():
        # 依赖缺失 ≠ 签名被篡改：说清楚，别让用户以为更新源被黑
        print("[FAIL] 无法校验签名：runtime 里缺少 pycryptodome。")
        print("       这通常是因为解压后还没初始化环境。")
        print("       请先运行 安装.bat（或 开始.bat）完成一次性安装，再重试更新。")
        return False
    body = {k: v for k, v in release.items() if k not in ("signature", "sig_alg")}
    try:
        from Crypto.PublicKey import ECC
        from Crypto.Signature import eddsa
        with open(PUBKEY_FILE, "r", encoding="utf-8") as f:
            pub = f.read()
        eddsa.new(ECC.import_key(pub), "rfc8032").verify(
            _canonical(body), bytes.fromhex(sig_hex))
        return True
    except Exception:
        return False


def apply_update(release: dict, source: str) -> bool:
    if not verify_release(release):
        print("[FAIL] 签名校验失败，拒绝更新（更新源可能被篡改）。")
        return False
    pkg_url = _resolve_package_url(release["package"]["url"], source)
    os.makedirs(STAGING, exist_ok=True)
    tmp = os.path.join(STAGING, "download.zip")
    _download(pkg_url, tmp)
    if sha256_file(tmp) != release["package"]["sha256"]:
        print("[FAIL] 文件校验（sha256）失败，拒绝更新。")
        return False
    extract = os.path.join(STAGING, "extract")
    shutil.rmtree(extract, ignore_errors=True)
    with zipfile.ZipFile(tmp) as z:
        z.extractall(extract)
    # 完整发布包带单一顶层目录（如 WeChat-QQ-Forensics-便携版/），覆盖前剥掉该前缀；
    # 平铺 zip 无此前缀，base 保持 extract 不变，两种情况都兼容。
    base = extract
    entries = os.listdir(extract)
    if len(entries) == 1 and os.path.isdir(os.path.join(extract, entries[0])):
        base = os.path.join(extract, entries[0])
    n = 0
    for root, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in DATA_DIRS]
        for f in files:
            if f in NEVER_OVERWRITE:
                continue
            src = os.path.join(root, f)
            rel = os.path.relpath(src, base)
            dst = os.path.join(HERE, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(src, dst)
            n += 1
    shutil.rmtree(extract, ignore_errors=True)
    print(f"[OK] 更新完成，已覆盖 {n} 个文件。")
    return True


def check_for_update(cfg: dict | None = None) -> dict:
    cfg = cfg if cfg is not None else load_config()
    if not cfg.get("enabled"):
        return {"enabled": False}
    source = (cfg.get("source") or "").strip()
    if not source:
        return {"enabled": True, "error": "未配置更新源 source"}
    try:
        release = fetch_release(source, int(cfg.get("timeout_sec", 15)))
    except Exception as e:  # noqa: BLE001
        return {"enabled": True, "error": f"获取更新信息失败：{e}"}
    local = current_version()
    remote = release.get("version", "0.0.0")
    if not is_newer(remote, local):
        return {"enabled": True, "newer": False, "local": local, "remote": remote}
    return {"enabled": True, "newer": True, "local": local, "remote": remote,
            "release": release, "source": source}


def show_update_dialog(remote: str, local: str, release: dict, source: str) -> bool:
    """弹窗提示新版本；返回是否已应用更新。无 GUI 时降级为控制台提示。"""
    try:
        import tkinter as tk
    except Exception:
        print(f"\n[更新] 发现新版本 {remote}（当前 {local}），请运行 update.bat 更新。")
        return False

    result = {"update": False}
    root = tk.Tk()
    root.title("发现新版本")
    root.resizable(False, False)
    root.attributes("-topmost", True)

    pad = 16
    tk.Label(root, text="有最新版本，请前往更新",
             font=("Microsoft YaHei UI", 15, "bold")).pack(anchor="w", padx=pad, pady=(pad, 2))
    tk.Label(root, text=f"当前版本 {local}   →   最新版本 {remote}",
             font=("Microsoft YaHei UI", 10), foreground="#333").pack(anchor="w", padx=pad)

    notes = release.get("notes") or []
    if notes:
        box = tk.Frame(root)
        box.pack(fill="both", expand=True, padx=pad, pady=(10, 4))
        tk.Label(box, text="本次更新内容：", font=("Microsoft YaHei UI", 10, "bold"),
                 anchor="w").pack(anchor="w")
        text = "\n".join(f"  · {n}" for n in notes)
        tk.Label(box, text=text, font=("Microsoft YaHei UI", 10),
                 justify="left", anchor="w", wraplength=440).pack(anchor="w", pady=(2, 0))

    def do_update():
        result["update"] = True
        root.destroy()

    def do_later():
        root.destroy()

    btns = tk.Frame(root)
    btns.pack(pady=(10, pad))
    tk.Button(btns, text="立即更新", command=do_update,
              width=12, height=1, bg="#0a7", fg="white",
              activebackground="#086", activeforeground="white").pack(side="left", padx=6)
    tk.Button(btns, text="暂不更新", command=do_later,
              width=12, height=1).pack(side="left", padx=6)

    root.update_idletasks()
    w, h = root.winfo_width(), root.winfo_height()
    x = (root.winfo_screenwidth() - w) // 2
    y = (root.winfo_screenheight() - h) // 3
    root.geometry(f"+{x}+{y}")
    root.mainloop()

    if not result["update"]:
        return False
    ok = apply_update(release, source)
    try:
        import tkinter as tk2
        import tkinter.messagebox as mb
        tmp_root = tk2.Tk()
        tmp_root.withdraw()
        if ok:
            mb.showinfo("更新完成", f"已更新到 {remote}。\n请重新启动工具以生效。", parent=tmp_root)
        else:
            mb.showerror("更新失败", "更新未成功，详见控制台日志。", parent=tmp_root)
        tmp_root.destroy()
    except Exception:
        pass
    return ok


def maybe_check_update() -> None:
    """启动时调用：开启自动检查且发现新版本时弹窗；绝不影响主流程。"""
    try:
        cfg = load_config()
        if not cfg.get("enabled") or not cfg.get("auto_check"):
            return
        res = check_for_update(cfg)
        if res.get("newer"):
            show_update_dialog(res["remote"], res["local"], res["release"], res["source"])
    except Exception:
        pass


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="微信取证工具 — 自动更新")
    ap.add_argument("--check", action="store_true", help="只检查是否有新版本（不弹窗、不安装）")
    ap.add_argument("-y", "--yes", action="store_true", help="发现新版本直接更新（不弹窗）")
    args = ap.parse_args(argv)

    cfg = load_config()
    if not cfg.get("enabled"):
        print("自动更新未开启（update_config.json 里 enabled=false）。")
        return 1
    if not (cfg.get("source") or "").strip():
        print("未配置更新源（update_config.json 里 source 为空）。")
        return 1

    res = check_for_update(cfg)
    if "error" in res:
        print(f"[FAIL] {res['error']}")
        return 1
    if not res.get("newer"):
        print(f"当前已是最新版本（{res['local']}）。")
        return 0

    print(f"发现新版本：{res['remote']}（当前 {res['local']}）")
    for n in (res["release"].get("notes") or []):
        print(f"  · {n}")

    if args.check:
        return 0

    if args.yes:
        ok = apply_update(res["release"], res["source"])
    else:
        ok = show_update_dialog(res["remote"], res["local"], res["release"], res["source"])

    print("更新完成。" if ok else "未更新。")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
