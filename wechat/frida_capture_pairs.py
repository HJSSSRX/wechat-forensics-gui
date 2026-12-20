# -*- coding: utf-8 -*-
r"""抓 BCryptDecrypt 的「密文 → 明文」对照，用于逆向微信 4.2 的图片容器切分。

用法：
    python frida_capture_pairs.py --timeout 120 --out e:\tmp\pairs.json
运行后请在微信里点开一张图片以触发解密。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

AGENT = r"""
var MAX = 400, n = 0;
function findExport(mod, name) {
  try {
    return Process.getModuleByName(mod).getExportByName(name);
  } catch (e) {
    try { return Module.getExportByName(mod, name); } catch (e2) { return null; }
  }
}
var addr = findExport('bcrypt.dll', 'BCryptDecrypt');
function hexOf(ptr, n) {
  if (ptr.isNull() || n <= 0) return '';
  var len = Math.min(n, 64);
  var b = new Uint8Array(ptr.readByteArray(len));
  var s = '';
  for (var i = 0; i < b.length; i++) {
    var h = b[i].toString(16);
    s += (h.length === 1 ? '0' : '') + h;
  }
  return s;
}
if (addr === null) {
  send({type: 'err', msg: 'bcrypt.dll!BCryptDecrypt 未找到'});
} else {
  Interceptor.attach(addr, {
    onEnter: function (args) {
      if (n >= MAX) return;
      this.input = args[1];
      this.cbInput = args[2].toInt32();
      this.iv = args[4];
      this.cbIV = args[5].toInt32();
      this.out = args[6];
      this.cbOut = args[7].toInt32();
      this.inHex = hexOf(args[1], this.cbInput);
    },
    onLeave: function (retval) {
      if (n >= MAX) return;
      n++;
      var ok = retval.toInt32() === 0;
      send({
        type: 'pair', n: n, ok: ok,
        cbInput: this.cbInput, cbIV: this.cbIV, cbOut: this.cbOut,
        inHex: this.inHex,
        ivHex: hexOf(this.iv, this.cbIV),
        outHex: ok ? hexOf(this.out, this.cbOut) : ''
      });
    }
  });
  send({type: 'ready'});
}
"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pid", type=int, default=0)
    ap.add_argument("--timeout", type=int, default=120)
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)

    import frida

    dev = frida.get_local_device()
    procs = [p for p in dev.enumerate_processes() if p.name.lower() in ("weixin.exe", "wechat.exe")]
    if args.pid:
        pid = args.pid
    elif procs:
        pid = max(procs, key=lambda p: 0).pid
    else:
        print("[错误] 微信没运行", file=sys.stderr)
        return 3
    print(f"attach pid {pid}，最多 120s（请现在去微信里点开一张图片）", flush=True)

    session = dev.attach(pid)
    script = session.create_script(AGENT)
    pairs = []

    def on_message(msg, data):
        if msg.get("type") != "send":
            if msg.get("type") == "error":
                print("[agent 脚本错误] " + str(msg.get("description")) +
                      " @" + str(msg.get("lineNumber")), flush=True)
            return
        p = msg.get("payload") or {}
        t = p.get("type")
        if t == "ready":
            print("hook 就绪，等待解密…", flush=True)
        elif t == "err":
            print("[agent] " + p.get("msg", ""), flush=True)
        elif t == "pair":
            pairs.append(p)
            if p.get("ok") and p.get("outHex", "")[:6] in ("ffd8ff", "89504e"):
                print(f"  #{p['n']} 解出图片头! in={p['inHex'][:32]}… out={p['outHex'][:32]}…", flush=True)
            elif p["n"] % 20 == 0:
                print(f"  已捕获 {p['n']} 次调用", flush=True)

    script.on("message", on_message)
    script.load()
    print("脚本已加载（等 ready 回包）…", flush=True)
    deadline = time.time() + args.timeout
    while time.time() < deadline:
        time.sleep(0.3)
        if not pairs and time.time() > deadline - args.timeout + 20:
            pass
    session.detach()

    print(f"\n共捕获 {len(pairs)} 次 BCryptDecrypt 调用", flush=True)
    good = [p for p in pairs if p.get("ok")]
    starts = {}
    for p in good:
        if p.get("outHex"):
            starts[p["outHex"][:8]] = starts.get(p["outHex"][:8], 0) + 1
    print("输出前 4 字节分布 Top8:", sorted(starts.items(), key=lambda kv: -kv[1])[:8], flush=True)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(pairs, f, ensure_ascii=False)
        print("已保存", args.out)
    return 0 if good else 1


if __name__ == "__main__":
    raise SystemExit(main())
