# -*- coding: utf-8 -*-
"""用 Frida 钩住微信的对称密钥生成/导入，抓取 16/32 字节 AES 密钥并验证是否为图片密钥。

原理：图片 .dat 是 AES-128-ECB。微信通过 Windows CNG 创建 AES 密钥，
     钩住 BCryptGenerateSymmetricKey / BCryptImportKey 就能拿到密钥字节。
     拿到后立刻用已知 V2 密文块验证，避免一堆无关密钥。

用法：
    python frida_image_key.py --timeout 60
    python frida_image_key.py --pid 1234 --dat x.dat --out reports/.image_keys.json
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import image_decrypt as ID  # noqa: E402

AGENT = r"""
var sendKey = function (fn, size, ptr) {
  try {
    var bytes = new Uint8Array(ptr.readByteArray(size));
    var arr = [];
    for (var i = 0; i < bytes.length; i++) arr.push(bytes[i]);
    send({type: 'key', fn: fn, size: size, bytes: arr});
  } catch (e) { send({type: 'err', msg: '' + e}); }
};

function findExport(mod, name) {
  try { return Process.getModuleByName(mod).getExportByName(name); }
  catch (e) { try { return Module.getExportByName(mod, name); } catch (e2) { return null; } }
}

function hookGen(name) {
  var addr = findExport('bcrypt.dll', name);
  if (addr === null) { send({type: 'info', msg: '未找到 ' + name}); return; }
  Interceptor.attach(addr, {
    onEnter: function (args) {
      try {
        var cb = args[5].toInt32();
        var p = args[4];
        if ((cb === 16 || cb === 32) && !p.isNull()) sendKey(name, cb, p);
      } catch (e) { send({type: 'err', msg: '' + e}); }
    }
  });
  send({type: 'info', msg: '已挂钩 ' + name});
}

function hookImport(name, keyArg, sizeArg) {
  var addr = findExport('bcrypt.dll', name);
  if (addr === null) return;
  Interceptor.attach(addr, {
    onEnter: function (args) {
      try {
        var cb = args[sizeArg].toInt32();
        var p = args[keyArg];
        if ((cb === 16 || cb === 32) && !p.isNull()) sendKey(name, cb, p);
      } catch (e) { send({type: 'err', msg: '' + e}); }
    }
  });
  send({type: 'info', msg: '已挂钩 ' + name});
}

hookGen('BCryptGenerateSymmetricKey');
hookImport('BCryptImportKey', 3, 4);

// 解密调用计数：用于确认「触发到了」
(function () {
  var addr = findExport('bcrypt.dll', 'BCryptDecrypt');
  if (addr === null) return;
  var n = 0;
  Interceptor.attach(addr, {
    onEnter: function () {
      n++;
      if (n === 1 || n % 20 === 0) send({type: 'info', msg: 'BCryptDecrypt 调用 ' + n + ' 次'});
    }
  });
})();
send({type: 'ready'});
"""


def find_weixin_pid(frida_mod, want_pid=0):
    dev = frida_mod.get_local_device()
    procs = [p for p in dev.enumerate_processes()
             if p.name.lower() in ("weixin.exe", "wechat.exe")]
    if want_pid:
        for p in procs:
            if p.pid == want_pid:
                return dev, p.pid
        return dev, want_pid
    if not procs:
        return dev, None
    return dev, procs[0].pid


def pick_blocks(msg_dir, count=3):
    out = []
    for f in sorted(glob.glob(os.path.join(msg_dir, "**", "*.dat"), recursive=True))[:600]:
        try:
            with open(f, "rb") as fp:
                h = fp.read(31)
        except OSError:
            continue
        if h[:6] == ID.V2_MAGIC and len(h) >= 31 and h[15:31] not in out:
            out.append(h[15:31])
        if len(out) >= count:
            break
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Frida 抓取微信图片 AES 密钥")
    ap.add_argument("--pid", type=int, default=0)
    ap.add_argument("--timeout", type=int, default=60)
    ap.add_argument("--dat", default="")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)

    import frida

    msg_dir, acc = ID.detect_msg_dir()
    blocks = []
    if args.dat:
        with open(args.dat, "rb") as f:
            blocks = [f.read(31)[15:31]]
    elif msg_dir:
        blocks = pick_blocks(msg_dir)
    if not blocks:
        print("[错误] 找不到 V2 样本 .dat", file=sys.stderr)
        return 2
    print(f"验证样本 {len(blocks)} 个")

    dev, pid = find_weixin_pid(frida, args.pid)
    if not pid:
        print("[错误] 微信没在运行", file=sys.stderr)
        return 3
    print(f"attach pid {pid}", flush=True)
    session = dev.attach(pid)
    script = session.create_script(AGENT)

    found = {"key": None}
    seen = set()

    def on_message(msg, data):
        if msg.get("type") != "send":
            return
        p = msg.get("payload") or {}
        t = p.get("type")
        if t == "info":
            print("  " + p.get("msg", ""), flush=True)
        elif t == "err":
            print("  [agent错误] " + p.get("msg", ""), flush=True)
        elif t == "key" and not found["key"]:
            raw = bytes(p["bytes"])
            for cand, desc in ((raw, "ascii"),):
                try:
                    ak = cand.decode("latin-1")
                except Exception:  # noqa: BLE001
                    continue
                if all(ID._is_valid_image_head(ID._aes_dec_block(b, ak)) for b in blocks):
                    found["key"] = (ak, desc, p.get("fn"))
                    print(f"\n[命中] {p.get('fn')} 图片密钥（{len(raw)}B/{desc}，出于安全考虑不打印密钥）", flush=True)
                    return
            if len(raw) == 32:
                try:
                    ak = raw.hex()
                    if all(ID._is_valid_image_head(ID._aes_dec_block(b, ak[:16])) for b in blocks):
                        found["key"] = (ak[:16], "hex-of-32", p.get("fn"))
                        print(f"\n[命中] {p.get('fn')} 图片密钥（32B→hex，出于安全考虑不打印密钥）", flush=True)
                        return
                except ValueError:
                    pass
            sig = raw.hex()
            if sig not in seen:
                seen.add(sig)
                if len(seen) <= 20:
                    print(f"  捕获密钥候选 {len(raw)}B: {sig[:8]}…（已截断）", flush=True)

    script.on("message", on_message)
    script.load()
    print(f"开始在 {args.timeout}s 内捕获（请在微信里点开任意一张图片以触发解密）…", flush=True)
    deadline = time.time() + args.timeout
    while time.time() < deadline and not found["key"]:
        time.sleep(0.3)
    session.detach()

    if not found["key"]:
        print("\n[未命中] 时间内没有捕获到能解开样本的密钥", file=sys.stderr)
        return 1

    ak = found["key"][0]
    out = {"account": acc or "", "msg_dir": msg_dir or "", "aes_key": ak,
           "source": "frida", "verified_blocks": len(blocks)}
    out_path = args.out or os.path.join(HERE, "..", "reports", ".image_keys.json")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(f"已写入 {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
