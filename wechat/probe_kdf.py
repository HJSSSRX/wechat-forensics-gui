# -*- coding: utf-8 -*-
"""探测：hook Windows CNG 的 PBKDF2，直接截获 SQLCipher 口令（与微信版本无关）。

用法： python probe_kdf.py [--seconds 120]
"""
from __future__ import annotations
import argparse, json, sys, time

AGENT = r"""
function ex(mod, name) {
    try { return Process.getModuleByName(mod).getExportByName(name); }
    catch (e) { return null; }
}
var names = ["bcrypt.dll", "bcryptprimitives.dll", "ncrypt.dll", "crypt32.dll"];
var targets = [];
names.forEach(function (m) {
    ["BCryptDeriveKeyPBKDF2", "BCryptDeriveKey", "BCryptGenerateSymmetricKey",
     "BCryptDecrypt", "CryptDeriveKey", "CryptDecrypt"].forEach(function (f) {
        var a = ex(m, f);
        if (a) targets.push({mod: m, fn: f, addr: a});
    });
});

var seen = {};
targets.forEach(function (t) {
    send({type: "log", msg: "hook " + t.mod + "!" + t.fn + " @ " + t.addr});
    try {
        Interceptor.attach(t.addr, {
            onEnter: function (args) {
                try {
                    if (t.fn === "BCryptDeriveKeyPBKDF2") {
                        var cb = args[2].toInt32();
                        var hex = "";
                        for (var i = 0; i < cb && i < 128; i++) {
                            hex += ("0" + args[1].add(i).readU8().toString(16)).slice(-2);
                        }
                        var salt = "";
                        var scb = args[4].toInt32();
                        for (var j = 0; j < scb && j < 32; j++) {
                            salt += ("0" + args[3].add(j).readU8().toString(16)).slice(-2);
                        }
                        send({type: "pw", hex: hex, len: cb, salt: salt, iters: args[5].toInt32()});
                    } else if (t.fn === "BCryptGenerateSymmetricKey") {
                        var clen = args[3].toInt32();
                        if (clen === 32 || clen === 16) {
                            var k = "";
                            for (var i2 = 0; i2 < clen; i2++) {
                                k += ("0" + args[2].add(i2).readU8().toString(16)).slice(-2);
                            }
                            send({type: "key", hex: k, len: clen});
                        }
                    }
                } catch (e) { }
            }
        });
    } catch (e) { send({type: "log", msg: "attach 失败 " + t.fn + ": " + e}); }
});
send({type: "log", msg: "就绪：请在微信里切换几个聊天触发数据库读取"});
"""


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=120)
    args = ap.parse_args(argv)
    import frida
    dev = frida.get_local_device()
    procs = [p for p in dev.enumerate_processes() if p.name.lower() in ("weixin.exe", "wechat.exe")]
    if not procs:
        print("[!] 微信未运行", flush=True)
        return 1
    pid = procs[0].pid
    print(f"[+] attach {pid}", flush=True)
    session = dev.attach(pid)
    script = session.create_script(AGENT)

    def on_msg(msg, data):
        if msg.get("type") == "error":
            print("[script-error]", msg.get("description"), flush=True)
            return
        p = msg.get("payload") or {}
        t = p.get("type")
        if t == "log":
            print("  " + str(p.get("msg")), flush=True)
        elif t == "pw":
            print(f"[PBKDF2] len={p.get('len')} iters={p.get('iters')} "
                  f"salt={p.get('salt')}\n         pass={p.get('hex')}", flush=True)
        elif t == "key":
            print(f"[AESKEY] len={p.get('len')} {p.get('hex')}", flush=True)

    script.on("message", on_msg)
    script.load()
    end = time.time() + args.seconds
    while time.time() < end:
        time.sleep(0.5)
    session.detach()
    print("结束", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
