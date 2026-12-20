# -*- coding: utf-8 -*-
"""微信取证一键全流程编排：提密钥 -> 解密 -> 分析 -> 打开仪表盘。

用法（在工具根目录）：
    python oneclick.py [--fresh] [--wxid wxid_xxx] [--label 备注名] [--redact] [--no-open]
                        [--key-method {frida,wxkeydll,memoryscan}] [--operator 张三] [--no-evidence]
                        [--media] [--moments-media]

    不指定 --wxid/--label 时，进入交互菜单：列出已保存账号 + 「新账号重新登录」。

退出码：
    0  全流程成功
    1  提密钥失败
    2  解密失败
    3  分析失败
"""
from __future__ import annotations

import argparse
import datetime
import glob
import json
import os
import shutil
import subprocess
import sys
import webbrowser

import accounts
import audit

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
LEGACY_KEY_FILE = os.path.join(SCRIPT_DIR, "wechat", "wechat_passphrase.json")
LEGACY_DEC_DIR = os.path.join(SCRIPT_DIR, "decrypted", "wechat")
REPORTS_DIR = os.path.join(SCRIPT_DIR, "reports")


def _step(title: str) -> None:
    print(f"\n===== {title} =====", flush=True)


def _run_step(audit_log, step: str, args: list[str]) -> int:
    """运行一个子进程步骤，写审计（start/end/exit_code），返回 returncode。"""
    audit_log.log(step, event="start", cmd=args)
    # GUI 通过 QProcess 启动本脚本时没有控制台；若不指定 CREATE_NO_WINDOW，
    # 子步骤的 python.exe 可能各自闪出黑色控制台窗口。stdout/stderr 仍可被父进程继承。
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    rc = subprocess.run(args, cwd=SCRIPT_DIR, creationflags=flags).returncode
    audit_log.log(step, event="end", exit_code=rc)
    return rc


# 提密钥方式：Frida（开源、抗版本升级）为主选；wx_key.dll（闭源黑盒）为备选；
# memoryscan（被动内存扫描，读已派生 enc_key）为可选第三路线
KEY_METHODS = {
    "frida": ("wechat", "frida_capture.py", "Frida hook（开源，抗版本升级）"),
    "wxkeydll": ("wechat", "extract_key_wechat.py", "wx_key.dll（闭源黑盒）"),
    "memoryscan": ("wechat", "memory_scan_key.py",
                   "内存扫描（被动读 enc_key；实测微信 4.x 无效，仅 3.x/诊断用）"),
}

# 默认回退链：frida -> wxkeydll；memoryscan 仅显式 --key-method memoryscan 启用
# （本机微信 4.1.15.13 实测 0 个 x'...' 匹配，密钥不以 hex 字面量驻留内存）
DEFAULT_KEY_CHAIN = ["frida", "wxkeydll"]


def _extract_key_cmd(py: str, wxid: str | None, label: str, method: str,
                     attach: bool = False) -> list[str]:
    subdir, script, _desc = KEY_METHODS[method]
    cmd = [py, os.path.join(SCRIPT_DIR, subdir, script)]
    if wxid:
        cmd += ["--wxid", wxid]
    if label:
        cmd += ["--label", label]
    if attach and method == "frida":
        cmd.append("--attach")
    return cmd


def _key_file_of(wxid: str | None) -> str:
    if wxid:
        return os.path.join(SCRIPT_DIR, "wechat", "keys", wxid, "wechat_passphrase.json")
    return LEGACY_KEY_FILE


def _dec_dir_of(wxid: str | None) -> str:
    if wxid:
        return os.path.join(SCRIPT_DIR, "decrypted", "wechat", wxid)
    return LEGACY_DEC_DIR


def _ask_label() -> str:
    try:
        return input("这是谁的账号？请给个备注名（例如：张三，回车跳过）: ").strip()
    except (EOFError, KeyboardInterrupt):
        return ""


def _interactive_select() -> tuple[str | None, str]:
    """交互菜单：返回 (wxid, label)。wxid=None 表示新账号（提密钥）。"""
    accts = accounts.list_accounts()
    if accts:
        print("已保存的账号密钥：")
        for i, a in enumerate(accts, 1):
            print(f"  {i}. {accounts.display_name(a)}")
    print("  0. 新账号：重新登录微信提密钥")
    print()
    if not accts:
        return None, _ask_label()
    choice = input("请选择序号（回车=自动探测）: ").strip()
    if choice == "":
        return None, ""
    if choice == "0":
        return None, _ask_label()
    try:
        idx = int(choice) - 1
        if 0 <= idx < len(accts):
            return accts[idx]["wxid"], ""
    except ValueError:
        pass
    print("无效选择，按自动探测处理。")
    return None, ""


def _latest_report_html() -> str | None:
    dirs = sorted(glob.glob(os.path.join(REPORTS_DIR, "*")),
                  key=os.path.getmtime, reverse=True)
    for d in dirs:
        p = os.path.join(d, "report.html")
        if os.path.exists(p):
            return p
    return None


def _latest_fav_index() -> str | None:
    dirs = sorted(glob.glob(os.path.join(REPORTS_DIR, "*公众号收藏*")),
                  key=os.path.getmtime, reverse=True)
    for d in dirs:
        p = os.path.join(d, "index.html")
        if os.path.exists(p):
            return p
    return None


def _latest_media_index() -> str | None:
    dirs = sorted(glob.glob(os.path.join(REPORTS_DIR, "*多媒体*")),
                  key=os.path.getmtime, reverse=True)
    for d in dirs:
        p = os.path.join(d, "index.html")
        if os.path.exists(p):
            return p
    return None


def _latest_moments_index() -> str | None:
    dirs = sorted(glob.glob(os.path.join(REPORTS_DIR, "*朋友圈*")),
                  key=os.path.getmtime, reverse=True)
    for d in dirs:
        p = os.path.join(d, "index.html")
        if os.path.exists(p):
            return p
    return None


def _launch_chat_viewer(wxid: str | None = None) -> None:
    """起 web/server.py 分离进程（server 自动开浏览器到仿真微信聊天界面）。

    带上 --account：浏览器直接落在这次的账号上；server 会独占端口，
    旧实例能接管就接管、接管不了就换端口，绝不会把陈旧的账号快照当最新结果。
    """
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    cmd = [sys.executable, os.path.join(SCRIPT_DIR, "web", "server.py")]
    if wxid:
        cmd += ["--account", wxid]
    try:
        subprocess.Popen(
            cmd, cwd=SCRIPT_DIR, creationflags=flags,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL)
    except Exception:
        pass


def _write_output_hashes(case_dir: str, dec_dir: str, operator: str | None) -> None:
    """解密产物（*.db）哈希清单，写进案例目录 output_hashes.json。"""
    if not os.path.isdir(dec_dir):
        return
    files = []
    for root, _dirs, names in os.walk(dec_dir):
        for name in names:
            if name.endswith(".db") and not name.endswith("-wal") and not name.endswith("-shm"):
                p = os.path.join(root, name)
                rel = os.path.relpath(p, dec_dir).replace("\\", "/")
                sha, size = audit.hash_file(p)
                files.append({"path": rel, "size": size, "sha256": sha})
    files.sort(key=lambda x: x["path"])
    out = {
        "generated": datetime.datetime.now().isoformat(timespec="seconds"),
        "operator": audit.get_operator(operator),
        "output_dir": dec_dir,
        "files": files,
    }
    os.makedirs(case_dir, exist_ok=True)
    with open(os.path.join(case_dir, "output_hashes.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)


def _finalize_audit(audit_log, case_dir: str) -> None:
    """把本次运行的审计日志复制进案例目录，使案例自包含。"""
    if os.path.isfile(audit_log.path):
        os.makedirs(case_dir, exist_ok=True)
        shutil.copy(audit_log.path, os.path.join(case_dir, "audit.jsonl"))


def _maybe_check_update() -> None:
    """启动时检查自动更新（发现新版弹窗）；绝不阻塞主流程。"""
    try:
        import update
        update.maybe_check_update()
    except Exception:
        pass


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="微信取证一键全流程")
    ap.add_argument("--fresh", action="store_true", help="强制重新提取密钥")
    ap.add_argument("--wxid", default=None, help="指定已有账号 wxid")
    ap.add_argument("--label", default=None, help="新账号备注名（配合提密钥）")
    ap.add_argument("--key-attach", action="store_true",
                    help="附加到已登录的微信抓密钥（不重启、无需重新扫码）")
    ap.add_argument("--key-method", choices=["frida", "wxkeydll", "memoryscan"], default=None,
                    help="提密钥方式：默认 frida→wxkeydll→memoryscan 回退链；显式指定则只用该方式")
    ap.add_argument("--redact", action="store_true", help="对非本人账号身份脱敏")
    ap.add_argument("--operator", default=None, help="操作人姓名（写入审计日志与证据清单）")
    ap.add_argument("--no-evidence", action="store_true", help="跳过取证固定快照（快速路径）")
    ap.add_argument("--media", action="store_true", help="同时导出聊天多媒体（语音/图片/视频/文件，图片解密约 1 分钟）")
    ap.add_argument("--moments-media", action="store_true",
                    help="朋友圈导出时尝试下载图片（qpic.cn 老图多已失效，默认跳过）")
    ap.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    ap.add_argument("--no-update-check", action="store_true", help="跳过启动时的自动更新检查")
    ap.add_argument("--extract-only", action="store_true",
                    help="仅提取账号密钥后退出（不制作快照、不解密、不分析）")
    args = ap.parse_args(argv)

    if not args.no_update_check:
        _maybe_check_update()

    wxid = args.wxid
    label = (args.label or "").strip()

    # 交互菜单（未显式指定 wxid/label 且是交互终端时）
    if not wxid and not label and sys.stdin.isatty():
        wxid, label = _interactive_select()

    if wxid:
        acct = accounts.load_account(wxid)
        shown = accounts.display_name(acct) if acct else wxid
    else:
        shown = label or "新账号（重新登录）"

    print("=" * 60)
    print("  WeChat forensics one-click: key -> evidence -> decrypt -> analyze -> dashboard")
    print(f"  Account: {shown}")
    print("=" * 60)

    py = sys.executable

    # 审计日志（每次运行一份，全程追加）
    run_ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    audit_log = audit.AuditLog(os.path.join(SCRIPT_DIR, "audit", run_ts, "audit.jsonl"),
                               args.operator)

    method = args.key_method or "frida"
    explicit_method = args.key_method is not None
    if args.key_attach and not explicit_method:
        # 附加模式：不重启微信，失败也不回退到会重启的方式
        chain = ["frida"]
    else:
        chain = [method] if explicit_method else DEFAULT_KEY_CHAIN

    # 1) 提密钥（已有密钥且非 --fresh 则跳过）
    _step("1/5  Extract key")
    key_file = _key_file_of(wxid)
    if wxid and os.path.exists(key_file) and not args.fresh:
        print("已有密钥，跳过提取。")
        audit_log.log("extract_key", event="skip", reason="已有密钥")
    else:
        print("启动微信提取密钥... 请在弹出的微信窗口完成登录。")
        rc = 1
        for i, m in enumerate(chain):
            print(f"  提密钥方式：{KEY_METHODS[m][2]}")
            rc = _run_step(audit_log, "extract_key",
                           _extract_key_cmd(py, wxid, label, m, args.key_attach))
            if rc == 0:
                break
            if i < len(chain) - 1:
                print(f"\n[!] {m} 路线失败，自动回退 {chain[i + 1]} 路线再试...")
        if rc != 0:
            print("\n[FAIL] 提密钥失败。")
            return 1
        if not wxid:
            # 提密钥后重新探测 wxid（多账号时取最新提取的）
            accts = accounts.list_accounts()
            if accts:
                accts.sort(key=lambda a: a.get("created_at") or "", reverse=True)
                wxid = accts[0]["wxid"]
        key_file = _key_file_of(wxid)

    if args.extract_only:
        print("\n[完成] 仅提取密钥完成，密钥已保存；未进行快照、解密或分析。")
        return 0

    dec_dir = _dec_dir_of(wxid)
    case_dir = os.path.join(SCRIPT_DIR, "evidence", f"{wxid or 'unknown'}_{run_ts}")

    # 2) 取证固定（可选）
    if args.no_evidence:
        print("\n[跳过] 取证固定（--no-evidence）。")
        os.makedirs(case_dir, exist_ok=True)
        audit_log.log("evidence", event="skip", reason="--no-evidence")
    else:
        _step("2/5  Evidence fixation (snapshot + SHA256)")
        rc = _run_step(audit_log, "evidence",
                       [py, os.path.join(SCRIPT_DIR, "evidence.py"),
                        "--case-dir", case_dir, "--operator", audit_log.operator]
                       + (["--wxid", wxid] if wxid else []))
        if rc != 0:
            print("\n[FAIL] 取证固定失败。")
            return 2

    storage_dir = os.path.join(case_dir, "storage")
    use_snapshot = (not args.no_evidence) and os.path.isdir(storage_dir)

    # 3) 解密（读快照）
    _step("3/5  Decrypt databases")
    dec_cmd = [py, os.path.join(SCRIPT_DIR, "wechat", "decrypt_wechat_db.py"),
               "--key-file", key_file, "--output", dec_dir]
    if wxid:
        dec_cmd += ["--wxid", wxid]
    if use_snapshot:
        dec_cmd += ["--input", storage_dir]
    rc = _run_step(audit_log, "decrypt", dec_cmd)
    if rc != 0:
        print("\n[FAIL] 解密失败。")
        return 2

    # 解密产物哈希（写进案例目录）
    _write_output_hashes(case_dir, dec_dir, args.operator)

    # 4) 分析并生成仪表盘
    _step("4/5  Analyze and build dashboard")
    cmd = [py, "-m", "analyze.main", "--input", dec_dir]
    if args.redact:
        cmd.append("--redact")
    if not args.no_evidence:
        cmd += ["--evidence-dir", case_dir]
    rc = _run_step(audit_log, "analyze", cmd)
    if rc != 0:
        print("\n[FAIL] 分析失败。")
        return 3

    # 5) 导出公众号 + 收藏夹（有收藏库才做；失败不影响主流程）
    fav_html = None
    fav_db = os.path.join(dec_dir, "favorite", "favorite.db")
    if os.path.exists(fav_db):
        _step("5/5  Export favorites & 公众号")
        fav_cmd = [py, os.path.join(SCRIPT_DIR, "export_fav_biz.py")]
        if wxid:
            fav_cmd += ["--wxid", wxid]
        fav_rc = _run_step(audit_log, "export_fav_biz", fav_cmd)
        if fav_rc == 0:
            fav_html = _latest_fav_index()
        else:
            print("  [warn] 公众号/收藏导出失败，已跳过（不影响主流程）。")
    else:
        print("\n[跳过] 无收藏库，跳过公众号/收藏导出。")

    # 6) 导出朋友圈（有 sns 库才做；失败不影响主流程）
    moments_html = None
    sns_db = os.path.join(dec_dir, "sns", "sns.db")
    if os.path.exists(sns_db):
        _step("6/7  Export 朋友圈")
        moments_cmd = [py, os.path.join(SCRIPT_DIR, "export_moments.py")]
        if wxid:
            moments_cmd += ["--wxid", wxid]
        if args.moments_media:
            moments_cmd += ["--download-media"]
        moments_rc = _run_step(audit_log, "export_moments", moments_cmd)
        if moments_rc == 0:
            moments_html = _latest_moments_index()
        else:
            print("  [warn] 朋友圈导出失败，已跳过（不影响主流程）。")
    else:
        print("\n[跳过] 无朋友圈库（sns.db），跳过朋友圈导出。")

    # 7) 导出聊天多媒体（--media 才做；图片解密约 1 分钟）
    media_html = None
    if args.media:
        _step("7/7 导出多媒体（语音/图片/视频/文件）")
        media_cmd = [py, os.path.join(SCRIPT_DIR, "wechat", "media_export.py")]
        if wxid:
            media_cmd += ["--wxid", wxid]
        media_rc = _run_step(audit_log, "media_export", media_cmd)
        if media_rc == 0:
            media_html = _latest_media_index()
        else:
            print("  [warn] 多媒体导出失败，已跳过（不影响主流程）。")

    # 审计日志复制进案例目录，使案例自包含
    _finalize_audit(audit_log, case_dir)

    # 打开仿真微信聊天查看器（深度分析入口在右栏「深度」页；公众号/收藏仍独立打开）
    html = _latest_report_html()
    print("\n" + "=" * 60)
    print("  DONE: full pipeline succeeded.")
    print(f"  证据目录: {case_dir}")
    print("=" * 60)
    if not args.no_open:
        _launch_chat_viewer(wxid)
        print("  Chat viewer: 已启动（浏览器自动打开；端口被占时自动接管或换端口）")
        if fav_html:
            print(f"  公众号/收藏: {fav_html}")
            webbrowser.open("file:///" + fav_html.replace("\\", "/"))
        if moments_html:
            print(f"  朋友圈: {moments_html}")
            webbrowser.open("file:///" + moments_html.replace("\\", "/"))
        if media_html:
            print(f"  多媒体归档: {media_html}")
            webbrowser.open("file:///" + media_html.replace("\\", "/"))
    else:
        if html:
            print(f"  Dashboard: {html}")
        if fav_html:
            print(f"  公众号/收藏: {fav_html}")
        if moments_html:
            print(f"  朋友圈: {moments_html}")
        if media_html:
            print(f"  多媒体归档: {media_html}")
    if not html:
        print("  Warning: report.html not found under reports/.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
