# -*- coding: utf-8 -*-
"""扩展工具箱的纯逻辑层（不依赖 Qt，便于单测与复用）。

只做四件事：
1. 工具注册表：与现有 CLI 的 argparse 参数严格对齐；
2. 账号 / 报告发现与运行前预检（缺数据时给出明确原因，不启动进程、不假成功）；
3. 命令构造（runtime/python.exe -u <script> ...）；
4. 从日志定位产物目录 / 服务地址，并把退出码 + 日志翻译成结果提示。

进程启动、界面交互、打开目录由 app/toolbox_page.py 负责。
"""
from __future__ import annotations

import datetime
import glob
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from urllib.parse import quote

DEFAULT_TOOL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPORTS_DIRNAME = "reports"
DECRYPTED_WECHAT = os.path.join("decrypted", "wechat")
DEFAULT_PORT = 8753


# ---------------------------------------------------------------------------
# 数据模型
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class FlagOption:
    """一个开关型选项（对应 CLI 的一个 --flag）。flag 为空表示仅界面选项。"""

    key: str
    flag: str
    label: str
    detail: str = ""
    network: bool = False
    default: bool = False


@dataclass(frozen=True)
class TextOption:
    """一个需要填写的参数（目录 / 端口等）。"""

    key: str
    flag: str
    label: str
    placeholder: str = ""
    default: str = ""
    detail: str = ""
    kind: str = "text"       # "text" | "dir" | "int"
    minimum: int = 0
    maximum: int = 65535


@dataclass(frozen=True)
class ToolSpec:
    """一个扩展工具的描述。"""

    id: str
    title: str
    summary: str
    script: str              # 相对应用根目录
    icon: str                # app/icons.py 里的图标名
    accent: str              # 主色（hex）
    network: str             # "none" | "optional" | "required"
    estimate: str            # 耗时说明
    output: str              # 输出位置说明
    kind: str = "job"        # "job" | "server"
    needs: str = ""          # "" | "favorite" | "sns" | "media" | "report"
    flags: tuple[FlagOption, ...] = ()
    texts: tuple[TextOption, ...] = ()
    note: str = ""
    hint: str = ""


@dataclass(frozen=True)
class AccountInfo:
    """decrypted/wechat 下一个实际账号目录的能力探测结果。"""

    wxid: str
    label: str = ""
    favorite: bool = False
    sns: bool = False
    media: bool = False
    message: bool = False
    biz: bool = False
    contact: bool = False

    @property
    def display(self) -> str:
        if self.label:
            return f"{self.label}（{self.wxid}）"
        return self.wxid

    def has_need(self, need: str) -> bool:
        if not need:
            return True
        return {
            "favorite": self.favorite,
            "sns": self.sns,
            "media": self.media,
            "message": self.message,
        }.get(need, True)


@dataclass(frozen=True)
class AccountChoice:
    """参数对话框账号下拉框的一项。ok=False 时会给出 reason 并禁止运行。"""

    value: str
    label: str
    ok: bool = True
    reason: str = ""


@dataclass(frozen=True)
class ReportAccount:
    """reports/<目录>/analysis.db 对应的一个分析报告账号。"""

    owner: str
    report_dir: str
    mtime: float = 0.0


@dataclass(frozen=True)
class ToolResult:
    """一次执行的结果判定。status: success / warning / failed / cancelled。"""

    status: str
    message: str

    @property
    def ok(self) -> bool:
        """进程正常完成（含“完成但结果为空”的 warning）。"""
        return self.status in ("success", "warning")


# ---------------------------------------------------------------------------
# 工具注册表 —— 参数与各 CLI 的 argparse 一一对应（已用 --help 核对）
# ---------------------------------------------------------------------------
TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        id="fav_biz",
        title="导出公众号与收藏",
        summary="把公众号推送和收藏夹整理成可离线浏览的 HTML，并打包成 zip 归档。",
        script="export_fav_biz.py",
        icon="spark",
        accent="#2563eb",
        network="optional",
        estimate="约 10–60 秒；联网抓取正文 / 媒体时更久",
        output="reports/<账号>_公众号收藏_<时间>/ + 同名 .zip",
        needs="favorite",
        flags=(
            FlagOption("download_covers", "--download-covers",
                       "下载封面图 / 缩略图到本地",
                       "需联网。把公众号封面与收藏缩略图存到 assets/，断网也能看图。",
                       network=True),
            FlagOption("with_snapshot", "--with-snapshot",
                       "抓取文章正文快照",
                       "需联网。逐篇抓取公众号文章正文存成离线 HTML；文章多时明显更慢。",
                       network=True),
            FlagOption("with_media", "--with-media",
                       "从 CDN 还原收藏的图片 / 文件 / 视频",
                       "需联网。下载收藏媒体本体并解密；旧数据的 CDN 链接多已失效。",
                       network=True),
        ),
        note="读取 decrypted/wechat/<账号>/favorite/favorite.db 与 message/biz_message_*.db。"
             "不勾选联网项时全程只读本机数据，不访问网络。",
        hint="公众号与收藏导出 · 图形界面版",
    ),
    ToolSpec(
        id="moments",
        title="导出朋友圈",
        summary="导出朋友圈文字与图片，生成可离线浏览的 HTML 归档和同名 zip。",
        script="export_moments.py",
        icon="clock",
        accent="#7c3aed",
        network="optional",
        estimate="约 10–60 秒；下载图片时更久",
        output="reports/<账号>_朋友圈_<时间>/ + 同名 .zip",
        needs="sns",
        flags=(
            FlagOption("download_media", "--download-media",
                       "下载朋友圈图片到本地",
                       "需联网。勾选后把仍存活的图片下载到 assets/；不勾选只导出文字与图片链接。",
                       network=True),
        ),
        note="读取 decrypted/wechat/<账号>/sns/sns.db。只有勾选「下载朋友圈图片」时才会访问网络。",
        hint="朋友圈导出 · 图形界面版",
    ),
    ToolSpec(
        id="media",
        title="导出聊天多媒体",
        summary="导出语音、图片、视频、文件本体，按会话挂接并生成画廊式 HTML + zip。",
        script="wechat/media_export.py",
        icon="folder",
        accent="#0d9488",
        network="none",
        estimate="约 10–90 秒，取决于附件数量",
        output="reports/<账号>_多媒体_<时间>/ + 同名 .zip",
        needs="media",
        flags=(
            FlagOption("with_wav", "--with-wav",
                       "语音 .silk 转 .wav（需 runtime 已安装 pilk）",
                       "未安装 pilk 或转码失败时会自动跳过，仍保留原始 .silk，不影响其他导出。",
                       default=False),
        ),
        texts=(
            TextOption("msg_dir", "--msg-dir", "源 msg 目录（可选）",
                       placeholder="留空 = 自动探测",
                       detail="图片 / 视频 / 文件来自微信原始数据目录的 msg 子目录（含 attach / video / file）。"
                              "自动探测不到时请选到该账号的 msg 目录；留空则只导出语音。",
                       kind="dir"),
        ),
        note="读取 decrypted/wechat/<账号>/message/（语音 + 消息挂接）。全程本地离线，不访问网络。",
        hint="聊天多媒体导出 · 图形界面版",
    ),
    ToolSpec(
        id="image_decrypt",
        title="独立图片解密",
        summary="批量解密微信图片缓存 .dat（V2 / V1 / 旧 XOR），输出原图并统计成功与失败数量。",
        script="wechat/image_decrypt.py",
        icon="download",
        accent="#d97706",
        network="none",
        estimate="约 5–60 秒，取决于图片数量",
        output="decrypted/wechat/<账号>/images/",
        needs="",
        texts=(
            TextOption("msg_dir", "--msg-dir", "源 msg 目录（可选）",
                       placeholder="留空 = 自动探测（含 attach/**/*.dat 的 msg 目录）",
                       detail="留空会自动探测微信数据目录（含自定义位置）。"
                              "仍找不到时，请选到该账号的 msg 目录（里面应有 attach 文件夹）。",
                       kind="dir"),
        ),
        note="只在本机离线解密，不联网。输出到 decrypted/wechat/<账号>/images/，保留 .dat 原来的子目录结构。",
        hint="图片缓存解密 · 图形界面版",
    ),
    ToolSpec(
        id="web_view",
        title="网页版聊天查看",
        summary="启动本地只读网页服务，在浏览器里按微信聊天界面查看会话、图片与文件。",
        script="web/server.py",
        icon="chat",
        accent="#0891b2",
        network="none",
        estimate="常驻运行；点「停止」后结束",
        output="不生成文件；只读 reports/*/analysis.db",
        kind="server",
        needs="report",
        texts=(
            TextOption("port", "--port", "本地端口", default=str(DEFAULT_PORT),
                       detail="默认 8753；被占用时服务会自动改用后续端口（最多顺延 20 个）。",
                       kind="int", minimum=1024, maximum=65535),
        ),
        flags=(
            FlagOption("auto_open", "", "启动后自动在浏览器打开",
                       "收到服务启动地址后，用系统默认浏览器打开聊天查看页面。", default=True),
        ),
        note="只监听本机 127.0.0.1，不访问网络。需要 reports/ 下已有分析结果（analysis.db）；"
             "网页里可按账号切换查看会话、搜索消息、查看图片 / 视频 / 文件与转账流水，"
             "并可打开完整分析报告。",
        hint="浏览器聊天查看 · 图形界面版",
    ),
)

TOOL_IDS = tuple(t.id for t in TOOLS)
_BY_ID = {t.id: t for t in TOOLS}


def get_tool(tool_id: str) -> ToolSpec:
    try:
        return _BY_ID[str(tool_id)]
    except KeyError:
        raise KeyError(f"未知的工具：{tool_id}") from None


# ---------------------------------------------------------------------------
# 账号发现 / 报告账号发现
# ---------------------------------------------------------------------------
_ACCOUNT_MARKERS = ("message", "contact", "favorite", "sns", "head_image", "FileStorage")
# 这些名字如果直接出现在 decrypted/wechat 下，是“旧单账号布局”里的子目录（不是账号目录）
_RESERVED_DIRS = {
    "sns", "images", "msg_decrypted", "cache", "attach", "video", "file", "temp", "tmp",
    "message", "contact", "favorite", "head_image", "general", "session", "msg",
    "filestorage", "db_storage",
}
_HEX4_RE = re.compile(r"_[0-9a-fA-F]{4}$")


def clean_wxid(name: str) -> str:
    """目录名 → 干净 wxid（去掉末尾 _XXXX 四位十六进制后缀），与 web/server.py 一致。"""
    return _HEX4_RE.sub("", (name or "").strip())


def _looks_like_account_dir(path: str) -> bool:
    try:
        names = os.listdir(path)
    except OSError:
        return False
    if not names:
        return False
    if any(os.path.isdir(os.path.join(path, m)) for m in _ACCOUNT_MARKERS):
        return True
    # 老布局兜底：目录里直接放着 *.db
    return any(n.lower().endswith((".db", ".sqlite"))
               and os.path.isfile(os.path.join(path, n)) for n in names)


def _read_key_label(tool_dir: str, wxid: str) -> str:
    """从密钥台账 wechat/keys/<wxid>/wechat_passphrase.json 读备注名（读不到返回空）。"""
    path = os.path.join(tool_dir, "wechat", "keys", wxid, "wechat_passphrase.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return str(data.get("label") or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def discover_accounts(tool_dir: str = DEFAULT_TOOL_DIR) -> list[AccountInfo]:
    """扫描 decrypted/wechat 下的实际账号目录，返回可用账号及数据能力。"""
    root = os.path.join(tool_dir, DECRYPTED_WECHAT)
    if not os.path.isdir(root):
        return []
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    out: list[AccountInfo] = []
    for name in names:
        if not name or name.startswith(".") or name.lower() in _RESERVED_DIRS:
            continue
        path = os.path.join(root, name)
        if not os.path.isdir(path) or not _looks_like_account_dir(path):
            continue
        try:
            favorite = os.path.isfile(os.path.join(path, "favorite", "favorite.db"))
            sns = os.path.isfile(os.path.join(path, "sns", "sns.db"))
            media = os.path.isfile(os.path.join(path, "message", "media_0.db"))
            message = any(os.path.isfile(p) for p in
                          glob.glob(os.path.join(path, "message", "message_*.db")))
            biz = any(os.path.isfile(p) for p in
                      glob.glob(os.path.join(path, "message", "biz_message_*.db")))
            contact = os.path.isfile(os.path.join(path, "contact", "contact.db"))
        except OSError:
            continue
        out.append(AccountInfo(
            wxid=name, label=_read_key_label(tool_dir, name),
            favorite=favorite, sns=sns, media=media, message=message,
            biz=biz, contact=contact,
        ))
    return out


# summary.json 的 (路径, mtime_ns, size) → owner，避免每次 reload 重复解析大 JSON
_OWNER_CACHE: dict[tuple[str, int, int], str] = {}


def _read_report_owner(report_dir: str) -> str:
    """读一份分析报告的 owner：summary.json → analysis.db.meta → 目录名。"""
    if not report_dir:
        return ""
    summary = os.path.join(report_dir, "summary.json")
    try:
        st = os.stat(summary)
        key = (summary, st.st_mtime_ns, st.st_size)
        cached = _OWNER_CACHE.get(key)
        if cached:
            return cached
        with open(summary, encoding="utf-8") as f:
            data = json.load(f)
        owner = ""
        if isinstance(data, dict):
            meta = data.get("meta")
            if isinstance(meta, dict):
                owner = str(meta.get("owner") or "").strip()
            if not owner:
                owner = str(data.get("owner") or "").strip()
        if owner:
            if len(_OWNER_CACHE) > 256:
                _OWNER_CACHE.clear()
            _OWNER_CACHE[key] = owner
            return owner
    except Exception:  # noqa: BLE001
        pass
    # 兜底：只读 analysis.db 的 meta 表
    db = os.path.join(report_dir, "analysis.db")
    if os.path.isfile(db):
        try:
            import sqlite3
            uri = "file:" + quote(os.path.abspath(db).replace("\\", "/")) + "?mode=ro&immutable=1"
            conn = sqlite3.connect(uri, uri=True)
            try:
                row = conn.execute("SELECT value FROM meta WHERE key='owner'").fetchone()
            finally:
                conn.close()
            if row and str(row[0]).strip():
                return str(row[0]).strip()
        except Exception:  # noqa: BLE001
            pass
    base = os.path.basename(os.path.normpath(report_dir))
    return base.rsplit("_", 2)[0] if base.count("_") >= 2 else base


def report_owner(report_dir: str) -> str:
    """公开小工具：读一份报告目录的 owner（读不到返回空）。"""
    try:
        return _read_report_owner(report_dir or "")
    except Exception:  # noqa: BLE001
        return ""


def discover_report_accounts(tool_dir: str = DEFAULT_TOOL_DIR) -> list[ReportAccount]:
    """扫描 reports/*/analysis.db，每个 owner 取最新一份报告，按时间倒序。"""
    root = os.path.join(tool_dir, REPORTS_DIRNAME)
    if not os.path.isdir(root):
        return []
    try:
        names = os.listdir(root)
    except OSError:
        return []
    by_owner: dict[str, ReportAccount] = {}
    for name in names:
        report_dir = os.path.join(root, name)
        db = os.path.join(report_dir, "analysis.db")
        if not os.path.isdir(report_dir) or not os.path.isfile(db):
            continue
        try:
            mtime = os.path.getmtime(db)
        except OSError:
            mtime = 0.0
        owner = _read_report_owner(report_dir) or name
        prev = by_owner.get(owner)
        if prev is None or mtime > prev.mtime:
            by_owner[owner] = ReportAccount(owner=owner,
                                            report_dir=os.path.abspath(report_dir),
                                            mtime=mtime)
    return sorted(by_owner.values(), key=lambda r: (-r.mtime, r.owner))


def match_account_for_report(accounts: list[AccountInfo], report_dir: str) -> str:
    """报告目录对应的 decrypted 账号目录名（匹配不到返回空字符串）。"""
    if not accounts or not report_dir:
        return ""
    base = os.path.basename(os.path.normpath(report_dir))
    candidates = []
    owner = _read_report_owner(report_dir)
    if owner:
        candidates.append(owner)
    if base:
        candidates.append(base)
        if base.count("_") >= 2:
            candidates.append(base.rsplit("_", 2)[0])
    for cand in candidates:
        for acc in accounts:
            if acc.wxid == cand:
                return acc.wxid
    for cand in candidates:
        cc = clean_wxid(cand)
        for acc in accounts:
            if clean_wxid(acc.wxid) == cc:
                return acc.wxid
    return ""


def label_for_wxid(accounts: list[AccountInfo], wxid: str) -> str:
    """按 wxid（允许 clean 匹配）找备注名。"""
    if not wxid:
        return ""
    for acc in accounts:
        if acc.wxid == wxid:
            return acc.label
    cw = clean_wxid(wxid)
    for acc in accounts:
        if clean_wxid(acc.wxid) == cw:
            return acc.label
    return ""


# ---------------------------------------------------------------------------
# 预检
# ---------------------------------------------------------------------------
_NEED_LABEL = {
    "favorite": "收藏库 favorite/favorite.db",
    "sns": "朋友圈库 sns/sns.db",
    "media": "聊天语音库 message/media_0.db",
}


def account_reason(spec: ToolSpec, account: AccountInfo | None) -> str:
    """账号不满足工具数据条件的明确原因；可运行返回空字符串。"""
    if spec.needs == "report":
        return ""
    if account is None:
        return "无可用账号：请先完成解密（decrypted/wechat）"
    if spec.needs in _NEED_LABEL and not account.has_need(spec.needs):
        return f"当前账号缺少{_NEED_LABEL[spec.needs]}，请先完成解密或换一个账号"
    return ""


def tool_state(spec: ToolSpec, account: AccountInfo | None = None,
               report_accounts: list[ReportAccount] | tuple = ()) -> tuple[bool, str]:
    """返回 (是否可运行, 不可运行原因)。"""
    if spec.kind == "server" or spec.needs == "report":
        if not report_accounts:
            return False, "需要先在 reports/ 下生成分析结果（请先完成「开始取证」或「一键分析」）"
        return True, ""
    if account is None:
        return False, "无可用账号：请先完成解密（decrypted/wechat）"
    reason = account_reason(spec, account)
    return (not reason), reason


def build_account_choices(spec: ToolSpec, accounts: list[AccountInfo],
                          report_accounts: list[ReportAccount] | tuple = ()) -> list[AccountChoice]:
    """参数对话框的账号选项（含不可用原因）。"""
    if spec.kind == "server" or spec.needs == "report":
        out: list[AccountChoice] = []
        for rep in report_accounts:
            label = rep.owner
            name = label_for_wxid(accounts, rep.owner)
            if name:
                label = f"{name}（{rep.owner}）"
            when = ""
            if rep.mtime:
                try:
                    when = datetime.datetime.fromtimestamp(rep.mtime).strftime("%m-%d %H:%M")
                except (ValueError, OSError, OverflowError):
                    when = ""
            out.append(AccountChoice(rep.owner, label + (f" · 报告 {when}" if when else ""), True, ""))
        return out
    out = []
    for acc in accounts:
        reason = account_reason(spec, acc)
        out.append(AccountChoice(acc.wxid, acc.display, not reason, reason))
    return out


# ---------------------------------------------------------------------------
# 命令构造
# ---------------------------------------------------------------------------
def default_python_exe(tool_dir: str = DEFAULT_TOOL_DIR) -> str:
    """优先用随包 runtime/python.exe；不存在时退回当前解释器。"""
    py = os.path.join(tool_dir, "runtime", "python.exe")
    return py if os.path.isfile(py) else sys.executable


def normalise_dir(raw: str, tool_dir: str = DEFAULT_TOOL_DIR) -> str:
    """把用户填的目录规范成绝对路径（相对路径按应用根目录解析，与 QProcess cwd 一致）。"""
    s = os.path.expanduser(str(raw or "").strip().strip('"').strip("'"))
    if not s:
        return ""
    if not os.path.isabs(s):
        s = os.path.join(tool_dir, s)
    return os.path.normpath(s)


def _opt_bool(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "y")
    return bool(value)


def build_args(spec: ToolSpec | str, *, account: str = "",
               options: dict | None = None,
               tool_dir: str = DEFAULT_TOOL_DIR) -> list[str]:
    """构造脚本之后的参数（不含 python 解释器与 -u）。"""
    spec = get_tool(spec) if isinstance(spec, str) else spec
    opts = dict(options or {})
    acct = str(account or opts.get("account") or "").strip()
    args: list[str] = [spec.script]

    if spec.kind == "server":
        # web/server.py: [--account] [--port] --no-open
        # --no-open 恒开：由 GUI 收到「聊天查看服务已启动：http://...」后用系统浏览器打开，
        # 这样按钮可复用同一个地址，也避免服务端再弹一次浏览器。
        if acct:
            args += ["--account", acct]
        for opt in spec.texts:
            raw = opts.get(opt.key, opt.default)
            if raw is None or str(raw).strip() == "":
                continue
            text = str(raw).strip()
            if opt.kind == "int":
                try:
                    text = str(int(text))
                except (TypeError, ValueError):
                    continue
            elif opt.kind == "dir":
                text = normalise_dir(text, tool_dir)
            args += [opt.flag, text]
        args.append("--no-open")
        return args

    # 导出 / 解密类：--wxid + 文本选项 + 布尔开关
    if acct:
        args += ["--wxid", acct]
    for opt in spec.texts:
        raw = opts.get(opt.key, opt.default)
        if raw is None or str(raw).strip() == "":
            continue
        text = str(raw).strip()
        if opt.kind == "dir":
            text = normalise_dir(text, tool_dir)
        args += [opt.flag, text]
    for flag in spec.flags:
        if flag.flag and _opt_bool(opts.get(flag.key, flag.default)):
            args.append(flag.flag)
    return args


def build_command(spec: ToolSpec | str, *, python_exe: str = "",
                  account: str = "", options: dict | None = None,
                  tool_dir: str = DEFAULT_TOOL_DIR) -> list[str]:
    """完整命令行：``[python, "-u", script, ...args]``。"""
    spec = get_tool(spec) if isinstance(spec, str) else spec
    py = python_exe or default_python_exe(tool_dir)
    return [py, "-u", *build_args(spec, account=account, options=options, tool_dir=tool_dir)]


def format_command(args) -> str:
    """给日志看的单行命令预览（Windows 引号规则）。"""
    try:
        return subprocess.list2cmdline([str(a) for a in args])
    except Exception:  # noqa: BLE001
        return " ".join(str(a) for a in args)


# ---------------------------------------------------------------------------
# 日志解析
# ---------------------------------------------------------------------------
_DIR_ARROW_RE = re.compile(
    r"(?:HTML\s*生成完成|生成完成|索引生成完成)\s*(?:→|->|=>)\s*(?P<dir>[^\r\n]+?)\s*$", re.M)
_MEDIA_DIR_RE = re.compile(r"^\s*目录[：:]\s*(?P<dir>[^\r\n]+?)\s*$", re.M)
_OUTPUT_DIR_RE = re.compile(r"^\s*输出目录[：:]\s*(?P<dir>[^\r\n]+?)\s*$", re.M)
_ANY_DIR_RE = re.compile(r"^\s*(?:输出目录|输出路径|目录)[：:]\s*(?P<dir>[^\r\n]+?)\s*$", re.M)
_INDEX_RE = re.compile(r"(?:打开|查看)\s+(?P<index>[^\r\n]*?index\.html)", re.M)
_FILE_COUNT_SUFFIX_RE = re.compile(r"\s*[（(]\s*\d+\s*个文件\s*[）)]\s*$")

_SERVER_URL_RE = re.compile(r"聊天查看服务已启动\s*[：:]\s*(?P<url>https?://[^\s]+)")


def _clean_output_path(raw: str, *, is_index: bool = False) -> str:
    p = (raw or "").strip().strip('"').strip("'").strip()
    p = _FILE_COUNT_SUFFIX_RE.sub("", p).strip()
    p = p.rstrip("。；;，,")
    if is_index:
        p = os.path.dirname(p)
    return p.strip()


def parse_output_dir(tool_id: str, text: str, tool_dir: str = DEFAULT_TOOL_DIR) -> str:
    """从工具日志里解析输出目录（绝对路径）；解析不到返回空字符串。"""
    if not text:
        return ""
    if tool_id in ("fav_biz", "moments"):
        patterns = (_DIR_ARROW_RE, _ANY_DIR_RE, _INDEX_RE)
    elif tool_id == "media":
        patterns = (_MEDIA_DIR_RE, _DIR_ARROW_RE, _ANY_DIR_RE, _INDEX_RE)
    elif tool_id == "image_decrypt":
        patterns = (_OUTPUT_DIR_RE, _ANY_DIR_RE)
    else:
        patterns = (_DIR_ARROW_RE, _ANY_DIR_RE, _INDEX_RE)

    for pattern in patterns:
        matches = list(pattern.finditer(text))
        if not matches:
            continue
        match = matches[-1]
        groups = match.groupdict()
        if groups.get("index") is not None:
            raw = _clean_output_path(groups["index"], is_index=True)
        else:
            raw = _clean_output_path(groups.get("dir") or "")
        if not raw:
            continue
        if not os.path.isabs(raw):
            raw = os.path.normpath(os.path.join(tool_dir, raw))
        return raw
    return ""


def parse_server_url(text: str) -> str:
    """从 web/server.py 日志里解析聊天查看地址；解析不到返回空字符串。"""
    if not text:
        return ""
    matches = list(_SERVER_URL_RE.finditer(text))
    if not matches:
        return ""
    url = matches[-1].group("url").strip().rstrip("。；;，,")
    return url


def parse_counts(tool_id: str, text: str) -> dict:
    """解析各 CLI 的完成统计行（用于结果摘要 / 空结果告警）。"""
    out: dict[str, int] = {}
    if not text:
        return out
    if tool_id == "fav_biz":
        m = list(re.finditer(r"公众号\s*(\d+)\s*个\s*/\s*收藏\s*(\d+)\s*条", text))
        if m:
            out["accounts"] = int(m[-1].group(1))
            out["favorites"] = int(m[-1].group(2))
    elif tool_id == "moments":
        m = list(re.finditer(r"朋友圈\s*(\d+)\s*条", text))
        if m:
            out["moments"] = int(m[-1].group(1))
    elif tool_id == "media":
        m = list(re.finditer(
            r"\[完成\]\s*语音\s*(\d+)\s*/\s*图片\s*(\d+)\s*/\s*视频\s*(\d+)\s*/\s*文件\s*(\d+)",
            text))
        if m:
            out.update(voice=int(m[-1].group(1)), image=int(m[-1].group(2)),
                       video=int(m[-1].group(3)), file=int(m[-1].group(4)))
    elif tool_id == "image_decrypt":
        m = list(re.finditer(r"总数\s*(\d+)\s*/\s*成功\s*(\d+)\s*/\s*失败\s*(\d+)", text))
        if m:
            out.update(total=int(m[-1].group(1)), ok=int(m[-1].group(2)),
                       failed=int(m[-1].group(3)))
    return out


_ERROR_LINE_RE = re.compile(
    r"\[(?:错误|失败|ERROR|Error)\]|Traceback \(most recent call last\)"
    r"|^(?:[\w.]+)?(?:Error|Exception):")


def extract_error_line(text: str) -> str:
    """从失败日志里挑一条最像原因的行（去掉 [错误] 前缀）。"""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    for line in reversed(lines):
        if _ERROR_LINE_RE.search(line):
            return re.sub(r"^\[(?:错误|失败|ERROR|Error)\]\s*", "", line).strip()[:180]
    return lines[-1][:180] if lines else ""


def assess_result(tool_id: str, exit_code, text: str,
                  cancelled: bool = False) -> ToolResult:
    """把退出码 + 日志翻译成结果判定（不把失败/空结果说成成功）。"""
    if cancelled:
        return ToolResult("cancelled", "已停止（用户主动停止）")
    try:
        code = int(exit_code)
    except (TypeError, ValueError):
        code = -1
    if code != 0:
        reason = extract_error_line(text)
        msg = f"失败（退出码 {code}）"
        if reason:
            msg += f"：{reason}"
        return ToolResult("failed", msg)

    counts = parse_counts(tool_id, text)

    if tool_id == "fav_biz" and counts:
        accounts = counts.get("accounts", 0)
        favorites = counts.get("favorites", 0)
        if accounts == 0 and favorites == 0:
            return ToolResult("warning", "完成，但没有可导出的公众号或收藏（空归档）")
        return ToolResult("success", f"导出完成：公众号 {accounts} 个 / 收藏 {favorites} 条")

    if tool_id == "moments" and counts:
        n = counts.get("moments", 0)
        if n <= 0:
            return ToolResult("warning", "完成，但朋友圈为 0 条（空归档）")
        return ToolResult("success", f"导出完成：朋友圈 {n} 条")

    if tool_id == "media" and counts:
        voice, image = counts.get("voice", 0), counts.get("image", 0)
        video, files = counts.get("video", 0), counts.get("file", 0)
        if voice + image + video + files == 0:
            return ToolResult("warning", "完成，但没有导出任何多媒体（语音 0 / 图片 0 / 视频 0 / 文件 0）")
        return ToolResult("success", f"导出完成：语音 {voice} / 图片 {image} / 视频 {video} / 文件 {files}")

    if tool_id == "image_decrypt" and counts:
        total, ok, failed = counts.get("total", 0), counts.get("ok", 0), counts.get("failed", 0)
        if total <= 0:
            return ToolResult("warning", "完成，但未找到可解密的 .dat 图片")
        if ok <= 0:
            return ToolResult("warning", f"未解密出图片（成功 0 / 总数 {total}，失败 {failed}）")
        if failed > 0:
            return ToolResult("warning", f"解密完成，但有 {failed} 张失败（成功 {ok} / 总数 {total}）")
        return ToolResult("success", f"解密完成：成功 {ok} / 总数 {total}")

    if tool_id == "web_view":
        return ToolResult("success", "网页查看服务已结束")

    return ToolResult("success", "执行完成")


# ---------------------------------------------------------------------------
# 输出目录定位（日志解析优先；其次找本次新增目录；最后回退 reports 根）
# ---------------------------------------------------------------------------
def _norm_path(path: str) -> str:
    try:
        return os.path.normcase(os.path.abspath(path))
    except Exception:  # noqa: BLE001
        return str(path)


def snapshot_output_dirs(tool_id: str, tool_dir: str = DEFAULT_TOOL_DIR) -> set[str]:
    """运行前记录已有产物目录，运行结束后据此找“本次新增”的目录。"""
    if tool_id == "web_view":
        return set()
    if tool_id == "image_decrypt":
        pattern = os.path.join(tool_dir, "decrypted", "wechat", "*", "images")
    else:
        pattern = os.path.join(tool_dir, REPORTS_DIRNAME, "*")
    try:
        return {_norm_path(p) for p in glob.glob(pattern) if os.path.isdir(p)}
    except Exception:  # noqa: BLE001
        return set()


def newest_new_output_dir(tool_id: str, tool_dir: str = DEFAULT_TOOL_DIR,
                          preexisting=()) -> str:
    """找本次运行新出现（不在 preexisting 里）的产物目录；没有返回空。"""
    if tool_id == "web_view":
        return ""
    if tool_id == "image_decrypt":
        pattern = os.path.join(tool_dir, "decrypted", "wechat", "*", "images")
    else:
        pattern = os.path.join(tool_dir, REPORTS_DIRNAME, "*")
    old = {_norm_path(p) for p in (preexisting or ())}
    candidates = []
    try:
        paths = glob.glob(pattern)
    except Exception:  # noqa: BLE001
        return ""
    for path in paths:
        if not os.path.isdir(path) or _norm_path(path) in old:
            continue
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = 0.0
        try:
            nonempty = bool(os.listdir(path))
        except OSError:
            nonempty = False
        has_index = os.path.isfile(os.path.join(path, "index.html"))
        candidates.append((1 if has_index else 0, 1 if nonempty else 0, mtime, path))
    if not candidates:
        return ""
    candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]), reverse=True)
    return os.path.abspath(candidates[0][3])


def resolve_output_dir(tool_id: str, log_text: str, tool_dir: str = DEFAULT_TOOL_DIR,
                       account: str = "", preexisting=()) -> str:
    """综合日志与文件系统，定位本次产物的目录（只返回实际存在的目录）。"""
    parsed = parse_output_dir(tool_id, log_text, tool_dir)
    if parsed and os.path.isdir(parsed):
        return parsed
    new_dir = newest_new_output_dir(tool_id, tool_dir, preexisting)
    if new_dir:
        return new_dir
    if tool_id == "image_decrypt":
        if account:
            cand = os.path.join(tool_dir, "decrypted", "wechat", os.path.basename(account), "images")
            if os.path.isdir(cand):
                return os.path.abspath(cand)
        try:
            found = [p for p in glob.glob(os.path.join(tool_dir, "decrypted", "wechat", "*", "images"))
                     if os.path.isdir(p)]
            if found:
                found.sort(key=lambda p: os.path.getmtime(p), reverse=True)
                return os.path.abspath(found[0])
        except OSError:
            pass
    return ""


def fallback_output_dir(tool_id: str, tool_dir: str = DEFAULT_TOOL_DIR,
                        account: str = "") -> str:
    """“不确定输出目录”时的打开目标：优先 reports/ 根目录（图片解密优先其 images 目录）。"""
    candidates: list[str] = []
    if tool_id == "image_decrypt":
        if account:
            candidates += [
                os.path.join(tool_dir, "decrypted", "wechat", os.path.basename(account), "images"),
                os.path.join(tool_dir, "decrypted", "wechat", os.path.basename(account)),
            ]
        candidates += [os.path.join(tool_dir, "decrypted", "wechat"),
                       os.path.join(tool_dir, REPORTS_DIRNAME), tool_dir]
    else:
        candidates += [os.path.join(tool_dir, REPORTS_DIRNAME), tool_dir]
    for cand in candidates:
        if cand and os.path.isdir(cand):
            return os.path.abspath(cand)
    return ""


__all__ = [
    "DEFAULT_TOOL_DIR", "DEFAULT_PORT", "TOOLS", "TOOL_IDS",
    "FlagOption", "TextOption", "ToolSpec", "AccountInfo", "AccountChoice",
    "ReportAccount", "ToolResult",
    "get_tool", "clean_wxid", "discover_accounts", "discover_report_accounts",
    "report_owner", "match_account_for_report", "label_for_wxid",
    "account_reason", "tool_state", "build_account_choices",
    "default_python_exe", "normalise_dir", "build_args", "build_command",
    "format_command",
    "parse_output_dir", "parse_server_url", "parse_counts", "extract_error_line",
    "assess_result",
    "snapshot_output_dirs", "newest_new_output_dir", "resolve_output_dir",
    "fallback_output_dir",
]
