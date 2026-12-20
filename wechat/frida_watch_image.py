# -*- coding: utf-8 -*-
r"""盯 WeChat 读取 .dat 的缓冲区，捕捉「原地解密」前后的字节，用于已知明文分析。

用法：
    python frida_watch_image.py --timeout 90 --out E:\vm\img_watch.json
运行后在微信里点开一张图片。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

AGENT = r"""
function findExport(mod, name) {
  try { return Process.getModuleByName(mod).getExportByName(name); }
  catch (e) { try { return Module.getExportByName(mod, name); } catch (e2) { return null; } }
}

var GetFinalPathNameByHandleW = null;
try {
  GetFinalPathNameByHandleW = new NativeFunction(
    findExport('kernel32.dll', 'GetFinalPathNameByHandleW'),
    'uint32', ['pointer', 'pointer', 'uint32', 'uint32']);
} catch (e) {}

var SetFilePointerEx = null;
try {
  SetFilePointerEx = new NativeFunction(findExport('kernel32.dll', 'SetFilePointerEx'),
    'int', ['pointer', 'int64', 'pointer', 'uint32']);
} catch (e) {}

var ReadFilePtr = findExport('kernel32.dll', 'ReadFile');
var watched = [];
var MAXW = 6;

function pathOf(h) {
  if (GetFinalPathNameByHandleW === null) return '';
  try {
    var buf = Memory.alloc(1024);
    var n = GetFinalPathNameByHandleW(h, buf, 512, 0);
    if (n <= 0) return '';
    return buf.readUtf16String(Math.min(n, 512));
  } catch (e) { return ''; }
}

if (ReadFilePtr !== null) {
  Interceptor.attach(ReadFilePtr, {
    onEnter: function (args) {
      this.h = args[0];
      this.buf = args[1];
      this.cap = args[2].toInt32();
      this.readPtr = args[3];
      this.p = pathOf(args[0]);
      this.offset = -1;
      try {
        if (SetFilePointerEx !== null) {
          var out = Memory.alloc(8);
          if (SetFilePointerEx(args[0], int64(0), out, 1) !== 0) {
            this.offset = out.readS64().valueOf();
          }
        }
      } catch (e) {}
    },
    onLeave: function (retval) {
      try {
        if (retval.toInt32() === 0) return;
        if (!this.p || this.p.indexOf('.dat') < 0) return;
        var n = this.readPtr.isNull() ? this.cap : this.readPtr.readU32();
        if (n < 2000) return;
        if (watched.length >= MAXW) return;
        var rel = (this.offset === 0 && n > 1040) ? 1040 : 0;
        var start = this.buf.add(rel);
        var size = Math.min(n - rel, 8192);
        watched.push({ path: this.p, ptr: start, size: size, rel: rel,
                       off: this.offset, n: n,
                       orig: start.readByteArray(64), polls: 0 });
        send({type: 'watch', path: this.p, n: n, offset: this.offset, rel: rel});
      } catch (e) { send({type: 'err', msg: '' + e}); }
    }
  });
  send({type: 'info', msg: 'ReadFile 已挂钩'});
} else {
  send({type: 'info', msg: 'ReadFile 未找到'});
}

// 内存映射方式：MapViewOfFile 返回的地址就是要盯的缓冲区
var MapViewPtr = findExport('kernel32.dll', 'MapViewOfFile');
if (MapViewPtr !== null) {
  Interceptor.attach(MapViewPtr, {
    onEnter: function (args) {
      this.hMap = args[0];
    },
    onLeave: function (retval) {
      try {
        if (retval.isNull()) return;
        if (watched.length >= MAXW) return;
        var start = retval.add(1040);
        watched.push({ path: '(mapped)', ptr: start, size: 4096,
                       orig: start.readByteArray(64), polls: 0 });
        send({type: 'watch', path: '(mapped)', n: 0});
      } catch (e) {}
    }
  });
  send({type: 'info', msg: 'MapViewOfFile 已挂钩'});
}

setInterval(function () {
  for (var i = watched.length - 1; i >= 0; i--) {
    var w = watched[i];
    w.polls++;
    try {
      var now = w.ptr.readByteArray(64);
      var changed = false;
      var a = new Uint8Array(w.orig), b = new Uint8Array(now);
      for (var k = 0; k < 64; k++) { if (a[k] !== b[k]) { changed = true; break; } }
      if (changed) {
        var full = w.ptr.readByteArray(w.size);
        var origHex = Array.from(new Uint8Array(w.orig)).map(
          function (x) { return ('0' + x.toString(16)).slice(-2); }).join('');
        send({type: 'changed', path: w.path, hex: Array.from(new Uint8Array(full)).map(
          function (x) { return ('0' + x.toString(16)).slice(-2); }).join(''),
          origHex: origHex, offset: w.off, rel: w.rel, total: w.n});
        watched.splice(i, 1);
      } else if (w.polls > 75) {
        watched.splice(i, 1);
      }
    } catch (e) {
      watched.splice(i, 1);
    }
  }
}, 20);

send({type: 'ready'});
"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pid", type=int, default=0)
    ap.add_argument("--timeout", type=int, default=90)
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    import frida

    dev = frida.get_local_device()
    procs = [p for p in dev.enumerate_processes() if p.name.lower() in ("weixin.exe", "wechat.exe")]
    if not procs:
        print("[错误] 微信没运行", file=sys.stderr)
        return 3
    pid = args.pid or procs[0].pid
    print(f"attach {pid}，{args.timeout}s 内请点开一张图片…", flush=True)
    session = dev.attach(pid)
    script = session.create_script(AGENT)
    out = []

    def on_message(msg, data):
        if msg.get("type") == "error":
            print("[脚本错误]", msg.get("description"), flush=True)
            return
        p = msg.get("payload") or {}
        t = p.get("type")
        if t == "info":
            print("  " + str(p.get("msg")), flush=True)
        elif t == "watch":
            print("  监听到 .dat 读取:", os.path.basename(str(p.get("path"))),
                  f'n={p.get("n")} offset={p.get("offset")} rel={p.get("rel")}', flush=True)
        elif t == "changed":
            print("  捕获到原地解密!", os.path.basename(str(p.get("path"))), flush=True)
            rec = {"path": p.get("path"), "hex": p.get("hex"),
                   "origHex": p.get("origHex"), "offset": p.get("offset"),
                   "rel": p.get("rel"), "total": p.get("total")}
            out.append(rec)
            # 边抓边写，避免结束时丢失
            if args.out:
                try:
                    with open(args.out, "a", encoding="utf-8") as fp:
                        fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
                except OSError:
                    pass
        elif t == "err":
            print("  [agent]", p.get("msg"), flush=True)

    script.on("message", on_message)
    script.load()
    deadline = time.time() + args.timeout
    while time.time() < deadline:
        time.sleep(0.3)
    try:
        script.unload()
    except Exception:  # noqa: BLE001
        pass
    session.detach()
    print(f"\n捕获 {len(out)} 组", flush=True)
    if args.out and out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(out, f)
        print("已保存", args.out)
    return 0 if out else 1


if __name__ == "__main__":
    raise SystemExit(main())
