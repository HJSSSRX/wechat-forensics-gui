# -*- coding: utf-8 -*-
"""扩展工具箱页面（PySide6 原生，独立模块）。

把旧版 .bat 里的扩展能力收进 GUI：公众号与收藏导出、朋友圈导出、聊天多媒体导出、
独立图片解密、网页版聊天查看；「搜索 / 敏感信息」已由内置页面覆盖，这里只放入口。

宿主接入（MainWindow 已完成）::

    from .toolbox_page import ToolboxPage
    self.page_toolbox = ToolboxPage()
    self.page_toolbox.openPageRequested.connect(self.navigate)
    self.page_toolbox.dataChanged.connect(self.reload)
    self.page_toolbox.load(self.report_dir)   # 或 page_toolbox.refresh()

信号：
- ``statusMessage(str)``  给主窗口状态栏的一句话；
- ``dataChanged()``       有导出产物 / 数据变化，宿主可 reload；
- ``outputReady(str)``    本次产物目录（图片解密为 images 目录）；
- ``openPageRequested(str)`` 请求切换到内置页面（"chats" / "entities"）。

页面只做：发现账号 → 参数对话框 → 构造命令 → QProcess 异步执行 → 实时日志 /
停止 / 结果与输出目录提示。CLI 参数构造与日志解析在 app/tool_runner.py（可单测）。
"""
from __future__ import annotations

import codecs
import os
import time
from typing import Any

from PySide6.QtCore import (QProcess, QProcessEnvironment, Qt, QTimer,
                            QUrl, Signal)
from PySide6.QtGui import (QColor, QDesktopServices, QFont, QIcon, QPixmap,
                           QTextCursor)
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog,
                               QFileDialog, QFormLayout, QFrame, QHBoxLayout,
                               QLabel, QLineEdit, QPlainTextEdit, QPushButton,
                               QScrollArea, QSizePolicy, QSpinBox, QToolButton,
                               QVBoxLayout, QWidget)

from . import tool_runner as R

try:  # 图标模块由主界面提供；缺失时页面仍可用（只是没有图标）
    from . import icons as _icons
except Exception:  # noqa: BLE001
    _icons = None

TOOL_DIR = R.DEFAULT_TOOL_DIR

_LOG_PLACEHOLDER = "点击工具的「运行」按钮，执行日志会实时显示在这里。"
_STATE_PREFIX = {"success": "✓ ", "warning": "⚠ ", "failed": "✗ ", "cancelled": "■ "}
_STATUS_WORD = {"success": "完成", "warning": "完成（有警告）", "failed": "失败", "cancelled": "已停止"}

_INFO_CARDS: tuple[dict, ...] = (
    dict(
        icon_name="search",
        title="关键词检索（已内置）",
        desc="「聊天记录」页的「检索」支持跨会话全文搜索消息内容（关键词 / 手机号 / 卡号等），"
             "双击命中可跳到对应消息；「案件工作区」还支持跨账号统一检索并导出 CSV。",
        button_text="打开聊天记录页",
        page_key="chats",
    ),
    dict(
        icon_name="shield",
        title="敏感信息线索（已内置）",
        desc="「敏感信息线索」页从 analysis.db 提取手机号、身份证、银行卡、账号、钱包地址等，"
             "支持搜索、按类型筛选、查看上下文并导出 CSV。",
        button_text="打开敏感信息线索页",
        page_key="entities",
    ),
)


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def _pixmap(name: str, color: str, size: int = 20) -> QPixmap:
    if _icons is not None:
        try:
            return _icons.pixmap(name, color, size)
        except Exception:  # noqa: BLE001
            pass
    return QPixmap()


def _icon(name: str, color: str = "#64748b", selected: str = "#ffffff",
          size: int = 18) -> QIcon:
    if _icons is not None:
        try:
            return _icons.icon(name, color, selected, size)
        except Exception:  # noqa: BLE001
            pass
    return QIcon()


def _button(text: str, role: str = "", icon_name: str = "",
            icon_color: str = "#334155") -> QPushButton:
    btn = QPushButton(text)
    if role:
        btn.setProperty("role", role)
    btn.setCursor(Qt.PointingHandCursor)
    if icon_name:
        btn.setIcon(_icon(icon_name, icon_color, "#ffffff", 16))
    return btn


def _field_label(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("fieldLabel")
    return lbl


def _repolish(widget: QWidget) -> None:
    try:
        style = widget.style()
        style.unpolish(widget)
        style.polish(widget)
        widget.update()
    except Exception:  # noqa: BLE001
        pass


def _set_state_text(label: QLabel, state: str, text: str) -> None:
    """给 #wizardState / #toolState 标签切换 state 属性并重刷样式。"""
    label.setText(text)
    if label.property("state") != state:
        label.setProperty("state", state)
        _repolish(label)


def _tint(hex_color: str, ratio: float = 0.88) -> str:
    """把主色混白，得到图标底块的浅色。"""
    try:
        c = QColor(hex_color)
        r = int(round(c.red() + (255 - c.red()) * ratio))
        g = int(round(c.green() + (255 - c.green()) * ratio))
        b = int(round(c.blue() + (255 - c.blue()) * ratio))
        return QColor(r, g, b).name()
    except Exception:  # noqa: BLE001
        return "#eef3f9"


class ElidedLabel(QLabel):
    """单行路径标签：空间不够时中间省略；tooltip 始终显示完整文本。"""

    def __init__(self, text: str = "", parent=None):
        super().__init__(parent)
        self._full = ""
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(60)
        self.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.setFullText(text)

    @property
    def full_text(self) -> str:
        return self._full

    def setFullText(self, text: str) -> None:
        self._full = str(text or "")
        self.setToolTip(self._full)
        self._update_elide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_elide()

    def _update_elide(self) -> None:
        width = max(40, self.width() - 4)
        shown = self.fontMetrics().elidedText(self._full, Qt.ElideMiddle, width) if self._full else ""
        if shown != self.text():
            super().setText(shown)


# ---------------------------------------------------------------------------
# 页面局部样式（只定义本页自己的 objectName，不覆盖主窗口的 QPushButton 等全局规则）
# ---------------------------------------------------------------------------
_PAGE_QSS = """
QWidget#toolboxPage { background: transparent; }
QScrollArea#toolboxScroll { background: transparent; border: none; }
QWidget#toolboxContent { background: transparent; }

QFrame#accountBar { background: #ffffff; border: 1px solid #e0e7f0; border-radius: 12px; }
QLabel#barTitle { font-size: 13px; font-weight: 700; color: #0f172a; }

QFrame#toolCard { background: #ffffff; border: 1px solid #e0e7f0; border-radius: 12px; }
QFrame#toolCard:hover { border-color: #b9d0f2; }
QLabel#toolTitle { font-size: 14px; font-weight: 700; color: #0f172a; }
QLabel#toolDesc { font-size: 12px; color: #475569; }
QLabel#toolMeta { font-size: 11px; color: #7c8ba1; }
QLabel#toolState { font-size: 12px; font-weight: 600; }
QLabel#toolState[state="idle"] { color: #64748b; }
QLabel#toolState[state="blocked"] { color: #b45309; }
QLabel#toolState[state="running"] { color: #2563eb; }
QLabel#toolState[state="success"] { color: #15803d; }
QLabel#toolState[state="warning"] { color: #b45309; }
QLabel#toolState[state="failed"] { color: #b91c1c; }
QLabel#toolState[state="cancelled"] { color: #64748b; }

QLabel#badgeNet, QLabel#badgeOptional, QLabel#badgeLocal {
    font-size: 10px; font-weight: 600; border-radius: 7px; padding: 2px 7px;
}
QLabel#badgeNet { background: #fff7ed; color: #b45309; border: 1px solid #fed7aa; }
QLabel#badgeOptional { background: #eff6ff; color: #1d4ed8; border: 1px solid #bfdbfe; }
QLabel#badgeLocal { background: #eff8f2; color: #15803d; border: 1px solid #b9dfca; }

QFrame#infoCard { background: #f8fafc; border: 1px solid #e7edf5; border-radius: 11px; }
QLabel#infoTitle { font-size: 13px; font-weight: 600; color: #0f172a; }
QLabel#infoDesc { font-size: 12px; color: #64748b; }

QFrame#logPanel { background: #ffffff; border: 1px solid #e0e7f0; border-radius: 12px; }
QLabel#outputLabel { font-size: 11px; color: #64748b; }
QToolButton#logToggle { font-size: 13px; font-weight: 700; color: #0f172a; padding: 4px 6px; border-radius: 7px; }
QToolButton#logToggle:hover { background: #eef3f9; }
QPlainTextEdit#toolLog { font-family: Consolas, "Courier New", monospace; font-size: 12px; }
"""


# ---------------------------------------------------------------------------
# 参数对话框
# ---------------------------------------------------------------------------
class ToolDialog(QDialog):
    """工具参数对话框：账号 + 联网选项 + 可选目录 / 端口。

    通过 ``selected_account()`` / ``selected_options()`` 把结果交给 ToolboxPage；
    ``command()`` 可预览将执行的完整命令行；``validate()`` 返回错误文本（空 = 可运行），
    同时同步警告条与「开始运行」按钮的可用状态。
    """

    def __init__(self, spec: R.ToolSpec, account_choices=None, *,
                 default_account: str = "", python_exe: str = "",
                 tool_dir: str = TOOL_DIR, parent=None):
        super().__init__(parent)
        self.spec = spec
        self.tool_dir = os.path.abspath(tool_dir or TOOL_DIR)
        self.python_exe = python_exe or R.default_python_exe(self.tool_dir)
        self.account_choices: list[R.AccountChoice] = list(account_choices or [])
        if not self.account_choices:
            if spec.kind == "server" or spec.needs == "report":
                fallback_reason = "需要先在 reports/ 下生成分析结果（请先完成「开始取证」或「一键分析」）"
            else:
                fallback_reason = "当前没有可用账号，请先完成解密（decrypted/wechat）。"
            self.account_choices = [
                R.AccountChoice("", "（暂无可用账号）", False, fallback_reason)]
        self.text_widgets: dict[str, Any] = {}
        self.flag_checks: dict[str, QCheckBox] = {}
        self._browse_buttons: dict[str, QPushButton] = {}
        self._last_error = ""

        self.setWindowTitle(spec.title)
        self.setModal(True)
        self.setMinimumWidth(620)
        self.setSizeGripEnabled(False)

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 18)
        root.setSpacing(12)

        # ── 头部：图标 + 标题 + 一句话用途 ──
        head = QHBoxLayout()
        head.setSpacing(12)
        badge = QLabel()
        badge.setObjectName("taskBadge")
        badge.setAlignment(Qt.AlignCenter)
        badge.setFixedSize(46, 46)
        badge.setPixmap(_pixmap(spec.icon, spec.accent, 23))
        head.addWidget(badge)
        hv = QVBoxLayout()
        hv.setSpacing(2)
        ht = QLabel(spec.title)
        ht.setObjectName("dialogTitle")
        hv.addWidget(ht)
        hs = QLabel(spec.summary)
        hs.setObjectName("muted")
        hs.setWordWrap(True)
        hv.addWidget(hs)
        head.addLayout(hv, 1)
        root.addLayout(head)

        # ── 表单卡片 ──
        card = QFrame()
        card.setObjectName("wizardCard")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(10)
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)

        self.account_combo = QComboBox()
        self.account_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.account_combo.setMinimumHeight(32)
        for choice in self.account_choices:
            self.account_combo.addItem(choice.label, choice.value)
            if not choice.ok and choice.reason:
                self.account_combo.setItemData(
                    self.account_combo.count() - 1, choice.reason, Qt.ToolTipRole)
        form.addRow(_field_label("报告账号" if spec.kind == "server" else "目标账号"),
                    self.account_combo)

        # 文本 / 数字参数
        for opt in spec.texts:
            if opt.kind == "int":
                spin = QSpinBox()
                spin.setObjectName("toolSpin")
                spin.setRange(int(opt.minimum), int(opt.maximum))
                try:
                    default_val = int(str(opt.default or "0").strip())
                except (TypeError, ValueError):
                    default_val = int(opt.minimum)
                spin.setValue(max(int(opt.minimum), min(int(opt.maximum), default_val)))
                spin.setMaximumWidth(150)
                spin.setButtonSymbols(QSpinBox.NoButtons)
                spin.setMinimumHeight(32)
                spin.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
                if opt.detail:
                    spin.setToolTip(opt.detail)
                spin.valueChanged.connect(self._on_changed)
                form.addRow(_field_label(opt.label), spin)
                self.text_widgets[opt.key] = spin
            else:
                holder = QWidget()
                hl = QHBoxLayout(holder)
                hl.setContentsMargins(0, 0, 0, 0)
                hl.setSpacing(6)
                edit = QLineEdit()
                edit.setText(str(opt.default or ""))
                edit.setPlaceholderText(opt.placeholder or "留空 = 自动探测")
                edit.setClearButtonEnabled(True)
                edit.setMinimumHeight(32)
                if opt.detail:
                    edit.setToolTip(opt.detail)
                edit.textChanged.connect(self._on_changed)
                hl.addWidget(edit, 1)
                if opt.kind == "dir":
                    browse = _button("浏览…", "ghost")
                    browse.setToolTip("选择目录")
                    browse.clicked.connect(
                        lambda _checked=False, key=opt.key: self._browse_dir(key))
                    hl.addWidget(browse)
                    self._browse_buttons[opt.key] = browse
                form.addRow(_field_label(opt.label), holder)
                self.text_widgets[opt.key] = edit
            if opt.detail:
                hint = QLabel(opt.detail)
                hint.setObjectName("muted")
                hint.setWordWrap(True)
                hint.setContentsMargins(0, 0, 0, 0)
                form.addRow(hint)

        # 布尔选项（联网选项会在标签里明确写「需联网」）
        if spec.flags:
            wrap = QWidget()
            ol = QVBoxLayout(wrap)
            ol.setContentsMargins(0, 0, 0, 0)
            ol.setSpacing(7)
            for flag in spec.flags:
                text = flag.label + ("（需联网）" if flag.network else "")
                cb = QCheckBox(text)
                cb.setChecked(bool(flag.default))
                if flag.detail:
                    cb.setToolTip(flag.detail)
                cb.toggled.connect(self._on_changed)
                ol.addWidget(cb)
                self.flag_checks[flag.key] = cb
            form.addRow(_field_label("选项"), wrap)

        cl.addLayout(form)

        self.net_label = QLabel("")
        self.net_label.setObjectName("wizardState")
        self.net_label.setWordWrap(True)
        cl.addWidget(self.net_label)

        if spec.note:
            note = QLabel(spec.note)
            note.setObjectName("muted")
            note.setWordWrap(True)
            cl.addWidget(note)

        root.addWidget(card)

        # ── 输出 / 耗时提示 ──
        meta = QLabel(f"输出：{spec.output}　·　耗时：{spec.estimate}")
        meta.setObjectName("muted")
        meta.setWordWrap(True)
        root.addWidget(meta)

        # ── 校验 / 提示条 ──
        self.warn_label = QLabel("")
        self.warn_label.setObjectName("wizardState")
        self.warn_label.setWordWrap(True)
        self.warn_label.hide()
        root.addWidget(self.warn_label)

        # ── 按钮 ──
        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.addStretch(1)
        self.btn_cancel = _button("取消", "ghost")
        self.btn_cancel.clicked.connect(self.reject)
        btns.addWidget(self.btn_cancel)
        self.btn_start = QPushButton("启动服务" if spec.kind == "server" else "开始运行")
        self.btn_start.setProperty("role", "primary")
        self.btn_start.setCursor(Qt.PointingHandCursor)
        self.btn_start.setIcon(_icon("play", "#ffffff", "#ffffff", 16))
        self.btn_start.setDefault(True)
        self.btn_start.clicked.connect(self.accept)
        btns.addWidget(self.btn_start)
        root.addLayout(btns)

        # 默认账号：指定值 → 第一个可用 → 第一个
        idx = self.account_combo.findData(default_account) if default_account else -1
        if idx < 0:
            idx = next((i for i, c in enumerate(self.account_choices) if c.ok), 0)
        self.account_combo.setCurrentIndex(max(0, idx))
        self.account_combo.currentIndexChanged.connect(self._on_changed)

        self._on_changed()
        self.adjustSize()

    # ------------------------------------------------------------------ 数据
    def selected_account(self) -> str:
        value = self.account_combo.currentData()
        return "" if value is None else str(value)

    def selected_options(self) -> dict:
        opts: dict[str, Any] = {"account": self.selected_account()}
        for flag in self.spec.flags:
            cb = self.flag_checks.get(flag.key)
            opts[flag.key] = bool(cb.isChecked()) if cb is not None else bool(flag.default)
        for opt in self.spec.texts:
            widget = self.text_widgets.get(opt.key)
            if isinstance(widget, QSpinBox):
                opts[opt.key] = int(widget.value())
            elif isinstance(widget, QLineEdit):
                raw = widget.text().strip()
                if opt.kind == "dir" and raw:
                    opts[opt.key] = R.normalise_dir(raw, self.tool_dir)
                else:
                    opts[opt.key] = raw
        return opts

    def command(self) -> list[str]:
        """将执行的完整命令（用于测试 / 预览）。"""
        return R.build_command(self.spec, python_exe=self.python_exe,
                               account=self.selected_account(),
                               options=self.selected_options(), tool_dir=self.tool_dir)

    # ------------------------------------------------------------------ 校验
    def validate(self) -> str:
        """返回校验错误（空 = 可运行），并同步警告条与开始按钮。"""
        msg = ""
        idx = self.account_combo.currentIndex()
        if idx < 0 or idx >= len(self.account_choices):
            msg = "请选择目标账号。"
        else:
            choice = self.account_choices[idx]
            if not choice.ok:
                msg = choice.reason or "当前账号缺少该工具所需的数据。"
        if not msg:
            for opt in self.spec.texts:
                widget = self.text_widgets.get(opt.key)
                if opt.kind == "dir" and isinstance(widget, QLineEdit):
                    raw = widget.text().strip()
                    if raw:
                        path = R.normalise_dir(raw, self.tool_dir)
                        if not os.path.isdir(path):
                            msg = f"目录不存在：{path}"
                            break
        self._last_error = msg
        if msg:
            _set_state_text(self.warn_label, "warn", msg)
            self.warn_label.show()
        else:
            self.warn_label.hide()
        self.btn_start.setEnabled(not msg)
        return msg

    def _update_net_label(self) -> None:
        spec = self.spec
        if spec.network == "optional":
            chosen = [
                flag for flag in spec.flags
                if flag.network and flag.key in self.flag_checks
                and self.flag_checks[flag.key].isChecked()
            ]
            if chosen:
                names = "、".join(flag.label for flag in chosen)
                _set_state_text(
                    self.net_label, "warn",
                    f"已选择联网选项（{names}）：运行时将访问网络，请确认网络环境与合规要求；"
                    "不勾选这些选项时全程只读本机数据。")
            else:
                _set_state_text(
                    self.net_label, "ok",
                    "未选择联网选项：本次只读取本机数据，不会访问网络。")
        elif spec.network == "required":
            _set_state_text(self.net_label, "warn", "该工具需要联网：运行时将访问网络。")
        elif spec.kind == "server":
            _set_state_text(self.net_label, "ok",
                            "只监听本机 127.0.0.1，不访问网络；网页服务只读 reports/ 下已有分析结果。")
        else:
            _set_state_text(self.net_label, "ok", "本地离线运行，不访问网络。")

    def _on_changed(self, *_args) -> None:
        self._update_net_label()
        self.validate()

    def _browse_dir(self, key: str) -> None:
        widget = self.text_widgets.get(key)
        if not isinstance(widget, QLineEdit):
            return
        start = self.tool_dir
        raw = widget.text().strip()
        if raw:
            candidate = R.normalise_dir(raw, self.tool_dir)
            if os.path.isdir(candidate):
                start = candidate
        chosen = QFileDialog.getExistingDirectory(self, "选择目录", start)
        if chosen:
            widget.setText(os.path.normpath(chosen))

    def accept(self) -> None:
        if self.validate():
            return
        super().accept()


# ---------------------------------------------------------------------------
# 工具卡片控件集合
# ---------------------------------------------------------------------------
class ToolCard:
    """一张工具卡片上的控件引用（非 QWidget）。"""

    def __init__(self, spec: R.ToolSpec, frame: QFrame, button: QPushButton,
                 state_label: QLabel):
        self.spec = spec
        self.frame = frame
        self.button = button
        self.state_label = state_label


# ---------------------------------------------------------------------------
# 工具箱页面
# ---------------------------------------------------------------------------
class ToolboxPage(QWidget):
    """扩展工具箱页面。可独立实例化，不依赖 MainWindow。"""

    statusMessage = Signal(str)
    dataChanged = Signal()
    outputReady = Signal(str)
    openPageRequested = Signal(str)

    def __init__(self, parent=None, *, tool_dir: str | None = None,
                 python_exe: str | None = None, opener=None):
        super().__init__(parent)
        self.setObjectName("toolboxPage")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.tool_dir = os.path.abspath(tool_dir or TOOL_DIR)
        self.python_exe = python_exe or R.default_python_exe(self.tool_dir)
        self._opener = opener or self._default_opener

        # 数据 / 状态
        self.report_dir = ""
        self.accounts: list[R.AccountInfo] = []
        self.report_accounts: list[R.ReportAccount] = []
        self._selected_account = ""
        self._result_states: dict[str, dict] = {}
        self.last_output_dir = ""
        self.last_result: dict = {}
        self.active_command: list[str] = []
        self.server_url = ""

        self._running = False
        self._active_tool: R.ToolSpec | None = None
        self._active_account = ""
        self._active_options: dict = {}
        self._proc = None
        self._decoder = None
        self._finished_handled = False
        self._stop_requested = False
        self._log_text = ""
        self._progress_hint = ""
        self._run_t0 = 0.0
        self._preexisting: set[str] = set()
        self._browser_opened = False
        self._auto_open = True
        self._last_tool_id = ""
        self._last_account = ""
        self._updating_combo = False

        self.setStyleSheet(_PAGE_QSS)
        self._build_ui()

        self._tick = QTimer(self)
        self._tick.setInterval(500)
        self._tick.timeout.connect(self._refresh_running_text)

        app = QApplication.instance()
        if app is not None:
            try:
                app.aboutToQuit.connect(self.shutdown)
            except Exception:  # noqa: BLE001
                pass

        self._apply_discovery(prefer_report=False)
        self._update_output_ui()
        self._update_log_controls()

    # ------------------------------------------------------------------ 构建 UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(10)

        # ── 可用账号条 ──
        bar = QFrame()
        bar.setObjectName("accountBar")
        bl = QVBoxLayout(bar)
        bl.setContentsMargins(14, 10, 14, 10)
        bl.setSpacing(4)
        row = QHBoxLayout()
        row.setSpacing(8)
        bar_title = QLabel("可用账号")
        bar_title.setObjectName("barTitle")
        row.addWidget(bar_title)
        self.account_combo = QComboBox()
        self.account_combo.setObjectName("accountCombo")
        self.account_combo.setMinimumWidth(260)
        self.account_combo.setMaximumWidth(560)
        self.account_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.account_combo.setMinimumHeight(32)
        self.account_combo.setToolTip("从 decrypted/wechat 发现的已解密账号；导出类工具默认使用该账号。")
        self.account_combo.currentIndexChanged.connect(self._on_account_changed)
        row.addWidget(self.account_combo, 1)
        self.btn_refresh = _button("刷新账号", "ghost", "refresh", "#475569")
        self.btn_refresh.setToolTip("重新扫描 decrypted/wechat 与 reports/（有新解密数据或新报告后点这里）")
        self.btn_refresh.clicked.connect(self._on_refresh_clicked)
        row.addWidget(self.btn_refresh)
        row.addStretch(1)
        bl.addLayout(row)
        self.account_hint = QLabel("")
        self.account_hint.setObjectName("muted")
        self.account_hint.setWordWrap(True)
        bl.addWidget(self.account_hint)
        root.addWidget(bar)

        # ── 可滚动的工具卡片区 ──
        self.scroll = QScrollArea()
        self.scroll.setObjectName("toolboxScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.viewport().setAutoFillBackground(False)
        root.addWidget(self.scroll, 1)

        content = QWidget()
        content.setObjectName("toolboxContent")
        self.scroll.setWidget(content)
        self._content = content
        cl = QVBoxLayout(content)
        cl.setContentsMargins(0, 0, 4, 0)
        cl.setSpacing(8)

        # 空状态（没有任何已解密账号时显示）
        self.empty_card = self._build_empty_card()
        cl.addWidget(self.empty_card)

        # 工具区标题
        head = QHBoxLayout()
        head.setSpacing(10)
        st = QLabel("扩展工具")
        st.setObjectName("sectionTitle")
        head.addWidget(st)
        sn = QLabel("复用现有命令行能力；导出产物写入 reports/，图片解密写入 decrypted/wechat/<账号>/images/。")
        sn.setObjectName("muted")
        sn.setWordWrap(True)
        head.addWidget(sn, 1)
        cl.addLayout(head)

        self.tool_cards: dict[str, ToolCard] = {}
        for spec in R.TOOLS:
            card = self._make_tool_card(spec)
            self.tool_cards[spec.id] = card
            cl.addWidget(card.frame)

        # 已内置页面入口
        head2 = QHBoxLayout()
        head2.setSpacing(10)
        st2 = QLabel("已内置的检索与线索")
        st2.setObjectName("sectionTitle")
        head2.addWidget(st2)
        sn2 = QLabel("关键词检索与敏感信息线索已由内置页面提供，这里只放入口，不重复实现。")
        sn2.setObjectName("muted")
        sn2.setWordWrap(True)
        head2.addWidget(sn2, 1)
        cl.addLayout(head2)

        self.info_cards: list[QFrame] = []
        for item in _INFO_CARDS:
            card = self._make_info_card(item)
            self.info_cards.append(card)
            cl.addWidget(card)

        # 底部说明 / 合规提示
        notice = QFrame()
        notice.setObjectName("homeNotice")
        nl = QHBoxLayout(notice)
        nl.setContentsMargins(14, 10, 14, 10)
        nl.setSpacing(8)
        nic = QLabel()
        nic.setPixmap(_pixmap("shield", "#8b5e12", 17))
        nl.addWidget(nic)
        nt = QLabel(
            "带联网选项的工具只有在你主动勾选后才会访问网络，其余均在本机离线完成。"
            "导出产物含明文隐私，请按证据管理要求妥善保管、用毕清理。")
        nt.setObjectName("noticeText")
        nt.setWordWrap(True)
        nl.addWidget(nt, 1)
        cl.addWidget(notice)
        cl.addStretch(1)

        # ── 底部：可折叠日志区 + 结果操作 ──
        root.addWidget(self._build_log_panel())

    def _build_empty_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("emptyCard")
        lay = QHBoxLayout(card)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(16)
        badge = QLabel()
        badge.setObjectName("emptyIcon")
        badge.setAlignment(Qt.AlignCenter)
        badge.setFixedSize(56, 56)
        badge.setPixmap(_pixmap("folder", "#2563eb", 27))
        lay.addWidget(badge)

        tv = QVBoxLayout()
        tv.setSpacing(3)
        t = QLabel("尚未发现已解密账号")
        t.setObjectName("emptyTitle")
        tv.addWidget(t)
        d = QLabel("")
        d.setObjectName("emptyDesc")
        d.setWordWrap(True)
        tv.addWidget(d)
        self.empty_desc = d
        lay.addLayout(tv, 1)

        btn = _button("刷新账号", "ghost", "refresh", "#475569")
        btn.clicked.connect(self._on_refresh_clicked)
        lay.addWidget(btn, 0, Qt.AlignVCenter)
        card.hide()
        return card

    def _make_tool_card(self, spec: R.ToolSpec) -> ToolCard:
        frame = QFrame()
        frame.setObjectName("toolCard")
        lay = QHBoxLayout(frame)
        lay.setContentsMargins(14, 11, 14, 11)
        lay.setSpacing(12)

        icon_box = QLabel()
        icon_box.setObjectName("toolIconBox")
        icon_box.setFixedSize(40, 40)
        icon_box.setAlignment(Qt.AlignCenter)
        icon_box.setStyleSheet(f"background: {_tint(spec.accent)}; border-radius: 10px;")
        icon_box.setPixmap(_pixmap(spec.icon, spec.accent, 21))
        lay.addWidget(icon_box, 0, Qt.AlignTop)

        tv = QVBoxLayout()
        tv.setSpacing(3)

        tr = QHBoxLayout()
        tr.setSpacing(7)
        title = QLabel(spec.title)
        title.setObjectName("toolTitle")
        tr.addWidget(title)
        if spec.network == "optional":
            badge = QLabel("可选联网")
            badge.setObjectName("badgeOptional")
            badge.setToolTip("默认不联网；只有勾选对话框里的联网选项时才会访问网络。")
        elif spec.network == "required":
            badge = QLabel("需联网")
            badge.setObjectName("badgeNet")
            badge.setToolTip("运行时需要联网。")
        else:
            badge = QLabel("本地离线")
            badge.setObjectName("badgeLocal")
            badge.setToolTip("只在本机离线运行，不访问网络。")
        tr.addWidget(badge, 0, Qt.AlignVCenter)
        tr.addStretch(1)
        tv.addLayout(tr)

        desc = QLabel(spec.summary)
        desc.setObjectName("toolDesc")
        desc.setWordWrap(True)
        tv.addWidget(desc)

        meta = QLabel(f"耗时：{spec.estimate}　·　输出：{spec.output}")
        meta.setObjectName("toolMeta")
        meta.setWordWrap(True)
        tv.addWidget(meta)

        state = QLabel("就绪")
        state.setObjectName("toolState")
        state.setProperty("state", "idle")
        state.setWordWrap(True)
        tv.addWidget(state)

        lay.addLayout(tv, 1)

        btn = _button("运行", "primary", "play", "#ffffff")
        btn.setMinimumWidth(84)
        btn.setMinimumHeight(34)
        btn.setToolTip(spec.hint or f"运行「{spec.title}」")
        btn.clicked.connect(lambda _checked=False, tid=spec.id: self._on_run_clicked(tid))
        lay.addWidget(btn, 0, Qt.AlignVCenter)
        return ToolCard(spec, frame, btn, state)

    def _make_info_card(self, item: dict) -> QFrame:
        card = QFrame()
        card.setObjectName("infoCard")
        lay = QHBoxLayout(card)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(10)

        ic = QLabel()
        ic.setAlignment(Qt.AlignCenter)
        ic.setFixedSize(32, 32)
        ic.setStyleSheet("background: #eef3f9; border-radius: 9px;")
        ic.setPixmap(_pixmap(item.get("icon_name", "search"), "#64748b", 17))
        lay.addWidget(ic)

        tv = QVBoxLayout()
        tv.setSpacing(1)
        t = QLabel(item.get("title", ""))
        t.setObjectName("infoTitle")
        tv.addWidget(t)
        d = QLabel(item.get("desc", ""))
        d.setObjectName("infoDesc")
        d.setWordWrap(True)
        tv.addWidget(d)
        lay.addLayout(tv, 1)

        key = item.get("page_key", "")
        btn = _button(item.get("button_text", "打开页面"), "ghost", "external", "#475569")
        btn.clicked.connect(lambda _checked=False, k=key: self._on_open_page(k))
        lay.addWidget(btn, 0, Qt.AlignVCenter)
        return card

    def _build_log_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("logPanel")
        pl = QVBoxLayout(panel)
        pl.setContentsMargins(12, 8, 12, 10)
        pl.setSpacing(6)

        head = QHBoxLayout()
        head.setSpacing(6)
        self.btn_log_toggle = QToolButton()
        self.btn_log_toggle.setObjectName("logToggle")
        self.btn_log_toggle.setCheckable(True)
        self.btn_log_toggle.setChecked(False)
        self.btn_log_toggle.setCursor(Qt.PointingHandCursor)
        self.btn_log_toggle.setToolTip("展开 / 收起实时日志")
        self.btn_log_toggle.setText("▶ 运行日志")
        self.btn_log_toggle.toggled.connect(self._on_log_toggled)
        head.addWidget(self.btn_log_toggle)

        self.run_status_label = QLabel("空闲")
        self.run_status_label.setObjectName("muted")
        self.run_status_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.run_status_label.setMinimumWidth(80)
        head.addWidget(self.run_status_label, 1)

        self.btn_copy_log = _button("复制日志", "ghost")
        self.btn_copy_log.setToolTip("把当前日志复制到剪贴板")
        self.btn_copy_log.clicked.connect(self._copy_log)
        head.addWidget(self.btn_copy_log)

        self.btn_clear_log = _button("清空日志", "ghost")
        self.btn_clear_log.setToolTip("清空日志显示（运行中不可清空）")
        self.btn_clear_log.clicked.connect(self._clear_log)
        head.addWidget(self.btn_clear_log)

        self.btn_stop = _button("停止", "danger", "close", "#b91c1c")
        self.btn_stop.setToolTip("停止正在运行的任务 / 关闭网页查看服务")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.stop_current)
        head.addWidget(self.btn_stop)
        pl.addLayout(head)

        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("toolLog")
        self.log_view.setReadOnly(True)
        self.log_view.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.log_view.setMaximumBlockCount(4000)
        self.log_view.setPlaceholderText(_LOG_PLACEHOLDER)
        self.log_view.setMinimumHeight(112)
        self.log_view.setMaximumHeight(144)
        try:
            self.log_view.setFont(QFont("Consolas", 10))
        except Exception:  # noqa: BLE001
            pass
        pl.addWidget(self.log_view)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        self.output_label = ElidedLabel("最近输出：—")
        self.output_label.setObjectName("outputLabel")
        foot.addWidget(self.output_label, 1)

        self.btn_open_url = _button("在浏览器打开", "ghost", "external", "#1d4ed8")
        self.btn_open_url.setToolTip("用系统默认浏览器打开本地聊天查看页面")
        self.btn_open_url.clicked.connect(self.open_browser)
        self.btn_open_url.hide()
        foot.addWidget(self.btn_open_url)

        self.btn_open_output = _button("打开输出目录", "ghost", "folder", "#475569")
        self.btn_open_output.setToolTip("打开最近一次的输出目录；不确定时打开 reports 根目录")
        self.btn_open_output.clicked.connect(self.open_output_dir)
        foot.addWidget(self.btn_open_output)
        pl.addLayout(foot)

        self._on_log_toggled(False)
        return panel

    # ------------------------------------------------------------------ 宿主接口
    def refresh(self) -> None:
        """重新扫描账号、分析报告与各工具可用状态（不改变正在运行的任务）。"""
        self._apply_discovery(prefer_report=False)

    def load(self, report_dir: str = "") -> None:
        """宿主加载报告时调用；report_dir 可以为空字符串，不抛异常。"""
        new_dir = report_dir or ""
        if new_dir and not os.path.isabs(new_dir):
            new_dir = os.path.normpath(os.path.join(self.tool_dir, new_dir))
        changed = (new_dir != self.report_dir)
        self.report_dir = new_dir
        self._apply_discovery(prefer_report=bool(changed) and not self._running)

    # ------------------------------------------------------------------ 发现 / 状态
    def _apply_discovery(self, *, prefer_report: bool = False) -> None:
        old_selected = self._selected_account
        old_accounts = list(self.accounts)
        old_reports = list(self.report_accounts)
        try:
            new_accounts = R.discover_accounts(self.tool_dir)
        except Exception:  # noqa: BLE001
            new_accounts = []
        try:
            new_reports = R.discover_report_accounts(self.tool_dir)
        except Exception:  # noqa: BLE001
            new_reports = []

        changes = (new_accounts != old_accounts) or (new_reports != old_reports)
        values = [a.wxid for a in new_accounts]
        selected = old_selected if old_selected in values else ""
        if (prefer_report or not selected) and not self._running:
            matched = R.match_account_for_report(new_accounts, self.report_dir)
            if matched:
                selected = matched
        if not selected and values:
            selected = values[0]

        self.accounts = new_accounts
        self.report_accounts = new_reports
        selection_changed = (selected != old_selected)
        if not self._running and (changes or selection_changed):
            self._result_states.clear()
        self._selected_account = selected

        self._updating_combo = True
        try:
            self.account_combo.clear()
            for acc in new_accounts:
                self.account_combo.addItem(acc.display, acc.wxid)
                self.account_combo.setItemData(
                    self.account_combo.count() - 1, self._account_tooltip(acc), Qt.ToolTipRole)
            idx = self.account_combo.findData(selected)
            if idx >= 0:
                self.account_combo.setCurrentIndex(idx)
        finally:
            self._updating_combo = False

        self._update_account_hint()
        self._update_empty_state()
        self._refresh_cards()

    @staticmethod
    def _account_tooltip(acc: R.AccountInfo) -> str:
        marks = [
            f"收藏：{'有' if acc.favorite else '无'}",
            f"朋友圈：{'有' if acc.sns else '无'}",
            f"聊天多媒体：{'有' if acc.media else '无'}",
            f"聊天库：{'有' if acc.message else '无'}",
        ]
        label = f"{acc.label}\n" if acc.label else ""
        return f"{label}{acc.wxid}\n" + " · ".join(marks)

    def _current_account(self) -> R.AccountInfo | None:
        for acc in self.accounts:
            if acc.wxid == self._selected_account:
                return acc
        return None

    def _tool_state(self, spec: R.ToolSpec) -> tuple[bool, str]:
        if spec.kind == "server" or spec.needs == "report":
            return R.tool_state(spec, None, self.report_accounts)
        return R.tool_state(spec, self._current_account(), self.report_accounts)

    def _default_account_for(self, spec: R.ToolSpec) -> str:
        if spec.kind == "server":
            if not self.report_accounts:
                return ""
            owner = R.report_owner(self.report_dir) if self.report_dir else ""
            if owner:
                cw = R.clean_wxid(owner)
                for rep in self.report_accounts:
                    if rep.owner == owner or R.clean_wxid(rep.owner) == cw:
                        return rep.owner
            return self.report_accounts[0].owner
        return self._selected_account

    def _update_account_hint(self) -> None:
        acc = self._current_account()
        if not self.accounts:
            text = "尚未发现已解密账号 — 请先完成解密后点「刷新账号」。"
        else:
            text = f"从 decrypted/wechat 发现 {len(self.accounts)} 个已解密账号"
            if acc is not None:
                marks = []
                for name, has in (("收藏", acc.favorite), ("朋友圈", acc.sns),
                                  ("聊天多媒体", acc.media), ("聊天库", acc.message)):
                    marks.append(f"{name} {'✓' if has else '—'}")
                text += "　·　当前账号：" + " / ".join(marks)
                if not (acc.favorite or acc.sns or acc.media):
                    text += "（未发现可导出的数据）"
            if self.report_accounts:
                text += f"　·　分析报告 {len(self.report_accounts)} 份"
        self.account_hint.setText(text)

    def _update_empty_state(self) -> None:
        has_accounts = bool(self.accounts)
        self.empty_card.setVisible(not has_accounts)
        if has_accounts:
            return
        if self.report_accounts:
            self.empty_desc.setText(
                "未发现 decrypted/wechat 下的已解密账号。已有分析报告，可先使用「网页版聊天查看」；"
                "公众号与收藏、朋友圈、多媒体导出与图片解密需要先完成一次「开始取证」"
                "（或「更多 → 仅解密数据库」）。完成后点「刷新账号」。")
        else:
            self.empty_desc.setText(
                "导出类工具需要 decrypted/wechat/<账号> 下的已解密数据。请先在主界面点「开始取证」"
                "（一键全流程），或「更多 → 仅解密数据库」，完成后回到本页点「刷新账号」。")

    # ------------------------------------------------------------------ 卡片状态
    def _card_idle_state(self, card: ToolCard) -> tuple[str, str]:
        stored = self._result_states.get(card.spec.id)
        if stored:
            return stored.get("state", "idle"), stored.get("text", "")
        ok, reason = self._tool_state(card.spec)
        if ok:
            return "idle", ("就绪 · 本机只读服务" if card.spec.kind == "server" else "就绪")
        return "blocked", reason

    def _set_card_state(self, card: ToolCard, state: str, text: str) -> None:
        _set_state_text(card.state_label, state, text)

    def _refresh_cards(self) -> None:
        for tid, card in self.tool_cards.items():
            if self._running:
                card.button.setEnabled(False)
                card.button.setToolTip("当前有任务正在运行，请等待完成或先点「停止」。")
                if self._active_tool is not None and tid == self._active_tool.id:
                    card.button.setText("运行中…")
                    self._set_card_state(card, "running", self._running_state_text())
                else:
                    card.button.setText("运行")
                    state, text = self._card_idle_state(card)
                    self._set_card_state(card, state, text)
                continue
            ok, reason = self._tool_state(card.spec)
            card.button.setText("运行")
            card.button.setEnabled(bool(ok))
            card.button.setToolTip("" if ok else reason)
            state, text = self._card_idle_state(card)
            self._set_card_state(card, state, text)

    def _running_state_text(self) -> str:
        if self._stop_requested:
            return "正在停止…"
        elapsed = max(0, int(time.monotonic() - self._run_t0))
        return f"运行中… {elapsed // 60:02d}:{elapsed % 60:02d}"

    def _refresh_running_text(self) -> None:
        if not self._running or self._active_tool is None:
            return
        spec = self._active_tool
        if spec.kind == "server" and self.server_url:
            self.run_status_label.setText(f"网页查看服务运行中 · {self.server_url}")
            self.run_status_label.setToolTip(self.server_url)
            return
        if self._stop_requested:
            self.run_status_label.setText("正在停止…")
            card = self.tool_cards.get(spec.id)
            if card is not None:
                self._set_card_state(card, "running", "正在停止…")
            return
        elapsed = max(0, int(time.monotonic() - self._run_t0))
        clock = f"{elapsed // 60:02d}:{elapsed % 60:02d}"
        text = f"正在运行：{spec.title} · {clock}"
        hint = self._progress_hint.strip()
        if hint:
            if len(hint) > 56:
                hint = hint[:54] + "…"
            text += f" · {hint}"
        self.run_status_label.setText(text)
        self.run_status_label.setToolTip(text)
        card = self.tool_cards.get(spec.id)
        if card is not None:
            card.state_label.setText(f"运行中… {clock}")

    # ------------------------------------------------------------------ 账号 / 刷新交互
    def _on_account_changed(self, index: int) -> None:
        if self._updating_combo:
            return
        value = self.account_combo.itemData(index)
        wxid = "" if value is None else str(value)
        if wxid == self._selected_account:
            return
        self._selected_account = wxid
        if not self._running:
            self._result_states.clear()
        self._update_account_hint()
        self._refresh_cards()

    def _on_refresh_clicked(self) -> None:
        if self._running:
            return
        self.refresh()
        self.statusMessage.emit(
            f"已刷新：发现 {len(self.accounts)} 个已解密账号、{len(self.report_accounts)} 份分析报告")

    def _on_open_page(self, key: str) -> None:
        self.openPageRequested.emit(str(key))

    def _on_log_toggled(self, checked: bool) -> None:
        try:
            self.log_view.setVisible(bool(checked))
        except Exception:  # noqa: BLE001
            pass
        self.btn_log_toggle.setText(("▼ " if checked else "▶ ") + "运行日志")

    def _copy_log(self) -> None:
        text = self._log_text or self.log_view.toPlainText()
        if not text:
            self.statusMessage.emit("暂无日志可复制")
            return
        try:
            QApplication.clipboard().setText(text)
        except Exception:  # noqa: BLE001
            return
        self.statusMessage.emit("已复制运行日志到剪贴板")

    def _clear_log(self) -> None:
        if self._running:
            return
        self._log_text = ""
        self._progress_hint = ""
        self.log_view.clear()
        self.log_view.setPlaceholderText(_LOG_PLACEHOLDER)
        self._update_log_controls()

    def _update_log_controls(self) -> None:
        self.btn_stop.setEnabled(bool(self._running))
        self.btn_clear_log.setEnabled((not self._running) and bool(self._log_text))
        self.btn_copy_log.setEnabled(bool(self._log_text))

    # ------------------------------------------------------------------ 参数对话框
    def create_dialog(self, tool_id: str) -> ToolDialog:
        """按当前账号 / 报告状态创建参数对话框（不 exec，便于测试）。"""
        spec = R.get_tool(tool_id)
        choices = R.build_account_choices(spec, self.accounts, self.report_accounts)
        default = self._default_account_for(spec)
        return ToolDialog(spec, choices, default_account=default,
                          python_exe=self.python_exe, tool_dir=self.tool_dir, parent=self)

    def _on_run_clicked(self, tool_id: str) -> None:
        if self._running:
            self.statusMessage.emit("已有任务正在运行，请先等待完成或点击「停止」。")
            return
        try:
            spec = R.get_tool(tool_id)
        except KeyError:
            return
        ok, reason = self._tool_state(spec)
        if not ok:
            self._show_blocked(spec, reason)
            return
        dlg = self.create_dialog(tool_id)
        if dlg.exec() != QDialog.Accepted:
            return
        self.start_tool(tool_id, dlg.selected_account(), dlg.selected_options())

    def _show_blocked(self, spec: R.ToolSpec, reason: str) -> None:
        # 不写持久“结果”：卡片阻塞态由当前账号/报告实时推导（_refresh_cards），
        # 这样换账号或补数据后不会残留过期的阻塞提示，也不会假成功。
        self.statusMessage.emit(f"{spec.title}：{reason}")

    # ------------------------------------------------------------------ 启动 / 停止
    def start_tool(self, tool_id: str, account: str | None = None,
                   options: dict | None = None) -> bool:
        """启动工具（不弹参数对话框）。已成功让 QProcess 启动则返回 True。"""
        try:
            spec = R.get_tool(tool_id)
        except KeyError:
            self.statusMessage.emit(f"未知工具：{tool_id}")
            return False
        if self._running:
            self.statusMessage.emit("已有任务正在运行，请先等待完成或点击「停止」。")
            return False

        opts = dict(options or {})
        if account is None and opts.get("account"):
            account = str(opts["account"])
        acct = self._selected_account if account is None else str(account)

        if spec.kind == "server":
            ok, reason = R.tool_state(spec, None, self.report_accounts)
            if not ok:
                self._show_blocked(spec, reason)
                return False
            if acct and not any(rep.owner == acct for rep in self.report_accounts):
                cw = R.clean_wxid(acct)
                matched = next((rep.owner for rep in self.report_accounts
                                if R.clean_wxid(rep.owner) == cw), "")
                if matched:
                    acct = matched
                else:
                    self._show_blocked(spec, f"没有找到账号 {acct} 的分析报告（请先完成该账号的分析）")
                    return False
            if not acct:
                acct = self._default_account_for(spec)
        else:
            acct = acct or self._selected_account
            acc = next((a for a in self.accounts if a.wxid == acct), None)
            ok, reason = R.tool_state(spec, acc, self.report_accounts)
            if not ok:
                self._show_blocked(spec, reason)
                return False

        # 安装完整性检查：脚本 / Python 不存在时明确报错，不假成功
        if not os.path.isfile(os.path.join(self.tool_dir, spec.script)):
            self._abort_start(spec, acct, "未找到工具脚本，安装可能不完整",
                              f"找不到脚本：{os.path.join(self.tool_dir, spec.script)}\n"
                              f"请重新安装完整版本后再试。")
            return False
        if not os.path.isfile(self.python_exe):
            self._abort_start(spec, acct, "未找到 Python 运行环境（runtime/python.exe）",
                              f"找不到 Python：{self.python_exe}\n请重新运行安装程序修复运行环境。")
            return False

        # 在参数对话框里换了账号：同步顶部“当前账号”，让结果状态与账号一致
        if spec.kind != "server" and acct and acct != self._selected_account:
            self._selected_account = acct
            self._updating_combo = True
            try:
                idx = self.account_combo.findData(acct)
                if idx >= 0:
                    self.account_combo.setCurrentIndex(idx)
            finally:
                self._updating_combo = False
            self._result_states.clear()
            self._update_account_hint()

        command = R.build_command(spec, python_exe=self.python_exe, account=acct,
                                  options=opts, tool_dir=self.tool_dir)

        # 初始化本次运行状态
        self._active_tool = spec
        self._active_account = acct
        self._active_options = opts
        self._last_tool_id = spec.id
        self._last_account = acct
        self.active_command = list(command)
        self._preexisting = R.snapshot_output_dirs(spec.id, self.tool_dir)
        self._log_text = ""
        self._progress_hint = ""
        self.server_url = ""
        self._browser_opened = False
        self._auto_open = bool(opts.get("auto_open", True))
        self._stop_requested = False
        self._finished_handled = False
        self._run_t0 = time.monotonic()
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.last_output_dir = ""
        self.last_result = {}
        self._result_states.pop(spec.id, None)
        self._running = True

        # 日志区：自动展开 + 清空 + 写头
        self.log_view.clear()
        if not self.btn_log_toggle.isChecked():
            self.btn_log_toggle.setChecked(True)
        header = f"▶ {spec.title}\n"
        if acct:
            header += f"   账号：{acct}\n"
        header += f"   命令：{R.format_command(command)}\n\n"
        self._append_log(header)

        # UI 切到“运行中”
        self.account_combo.setEnabled(False)
        self.btn_refresh.setEnabled(False)
        self._update_output_ui()
        self._refresh_cards()
        self._refresh_running_text()
        self._tick.start()
        self._update_log_controls()
        self.statusMessage.emit(f"正在运行：{spec.title}…")

        # 启动 QProcess（异步；UI 不阻塞）
        proc = QProcess(self)
        self._proc = proc
        try:
            proc.setWorkingDirectory(self.tool_dir)
            proc.setProcessChannelMode(QProcess.MergedChannels)
            env = QProcessEnvironment.systemEnvironment()
            env.insert("PYTHONIOENCODING", "utf-8")
            env.insert("PYTHONUTF8", "1")
            env.insert("PYTHONUNBUFFERED", "1")
            proc.setProcessEnvironment(env)
            proc.readyReadStandardOutput.connect(self._on_proc_output)
            proc.readyReadStandardError.connect(self._on_proc_output)
            proc.finished.connect(self._on_proc_finished)
            proc.errorOccurred.connect(self._on_proc_error)
            proc.start(self.python_exe, command[1:])
        except Exception as exc:  # noqa: BLE001
            self._append_log(f"\n[启动失败] {type(exc).__name__}: {exc}\n")
            self._finish_run(exit_code=-1, start_failed=True)
            return False
        return True

    def stop_current(self) -> bool:
        """停止当前任务 / 网页查看服务；返回是否发出了停止请求。"""
        if not self._running:
            return False
        proc = self._proc
        self._stop_requested = True
        self._progress_hint = "正在停止…"
        self.run_status_label.setText("正在停止…")
        self._append_log("\n[停止] 正在结束进程…\n")
        if proc is not None:
            # 必须连子进程树一起停止：图片解密的 ProcessPoolExecutor worker 等
            # 若只 terminate/kill 直系 QProcess 会继续在后台运行。
            self._kill_tree(proc)
            # 兜底：极少数情况下 taskkill 未生效时 1.2s 后再试一次
            QTimer.singleShot(1200, lambda p=proc: self._force_kill(p))
        return True

    @staticmethod
    def _kill_tree(proc) -> None:
        try:
            from .task_dialog import kill_process_tree
            kill_process_tree(proc)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass

    def _force_kill(self, proc) -> None:
        if not self._running or self._proc is not proc:
            return
        try:
            self._kill_tree(proc)
        except Exception:  # noqa: BLE001
            return
        try:
            self._append_log("[停止] 进程未响应，已强制结束。\n")
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ QProcess 回调
    def _on_proc_output(self, *_args) -> None:
        self._drain_output()

    def _drain_output(self) -> None:
        proc = self._proc
        if proc is None:
            return
        parts: list[bytes] = []
        names = ["readAllStandardOutput"]
        try:
            if proc.processChannelMode() != QProcess.MergedChannels:
                names.append("readAllStandardError")
        except Exception:  # noqa: BLE001
            pass
        for name in names:
            fn = getattr(proc, name, None)
            if fn is None:
                continue
            try:
                data = fn()
            except Exception:  # noqa: BLE001
                continue
            if not data:
                continue
            if isinstance(data, str):
                data = data.encode("utf-8", "replace")
            try:
                parts.append(bytes(data))
            except Exception:  # noqa: BLE001
                continue
        if not parts:
            return
        raw = b"".join(parts)
        try:
            if self._decoder is not None:
                text = self._decoder.decode(raw, final=False)
            else:
                text = raw.decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            text = raw.decode("utf-8", "replace")
        self._append_log(text)

    def _flush_decoder(self) -> None:
        if self._decoder is None:
            return
        try:
            tail = self._decoder.decode(b"", final=True)
        except Exception:  # noqa: BLE001
            tail = ""
        if tail:
            self._append_log(tail)

    def _append_log(self, text: str) -> None:
        if not text:
            return
        self._log_text = (self._log_text + text)[-400000:]
        try:
            self.log_view.moveCursor(QTextCursor.End)
            self.log_view.insertPlainText(text)
            self.log_view.moveCursor(QTextCursor.End)
            self.log_view.ensureCursorVisible()
        except Exception:  # noqa: BLE001
            pass
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if lines:
            self._progress_hint = lines[-1][:64]
        self._update_from_log()
        if self._running:
            self._refresh_running_text()
        self._update_log_controls()

    def _update_from_log(self) -> None:
        spec = self._active_tool
        if spec is None:
            return
        if spec.kind == "server":
            if not self.server_url:
                url = R.parse_server_url(self._log_text)
                if url:
                    self._handle_server_url(url)
            return
        parsed = R.parse_output_dir(spec.id, self._log_text, self.tool_dir)
        if parsed and parsed != self.last_output_dir and os.path.isdir(parsed):
            self.last_output_dir = parsed
            if self._running:
                self._update_output_ui("输出目录：")

    def _handle_server_url(self, url: str) -> None:
        self.server_url = url
        self._update_output_ui()
        self._refresh_running_text()
        card = self.tool_cards.get("web_view")
        if card is not None:
            self._set_card_state(card, "running", "运行中 · 服务已启动，可点「停止」结束")
        self.statusMessage.emit(f"网页版聊天查看已启动：{url}")
        if self._auto_open and not self._browser_opened:
            self._browser_opened = True
            self.open_browser()

    def _on_proc_error(self, err) -> None:
        if not self._running or self._finished_handled:
            return
        try:
            e = QProcess.ProcessError(err)
        except Exception:  # noqa: BLE001
            e = err
        if e == QProcess.FailedToStart:
            self._append_log(
                f"\n[启动失败] 无法启动 Python 进程：{self.python_exe}\n"
                "请检查 runtime/python.exe 是否完好，或重新运行安装程序修复。\n")
            self._finish_run(exit_code=-1, start_failed=True)
        elif e == QProcess.Crashed:
            # 通常随后会发 finished；若没有（极少见），250ms 后兜底收尾。
            proc = self._proc
            if proc is not None:
                QTimer.singleShot(250, lambda p=proc: self._on_crashed(p))

    def _on_crashed(self, proc) -> None:
        if not self._running or self._finished_handled or self._proc is not proc:
            return
        try:
            code = int(proc.exitCode())
        except Exception:  # noqa: BLE001
            code = -1
        self._finish_run(exit_code=(code if code else -1))

    def _on_proc_finished(self, code, exit_status=None) -> None:
        if not self._running or self._finished_handled:
            return
        try:
            code_int = int(code)
        except (TypeError, ValueError):
            code_int = -1
        self._finish_run(exit_code=code_int, exit_status=exit_status)

    def _state_text(self, result: R.ToolResult) -> str:
        return _STATE_PREFIX.get(result.status, "") + result.message

    def _abort_start(self, spec: R.ToolSpec, account: str, message: str, detail: str) -> None:
        """未启动 QProcess 的启动前失败：写日志、标红、不假成功。"""
        self._last_tool_id = spec.id
        self._last_account = account
        self._active_tool = spec
        self._active_account = account
        self.last_output_dir = ""
        self.server_url = ""
        text = f"▶ {spec.title}\n{detail}\n\n── 失败 · 未启动 ──\n"
        self._log_text = text
        try:
            self.log_view.setPlainText(text)
            self.log_view.moveCursor(QTextCursor.End)
        except Exception:  # noqa: BLE001
            pass
        if not self.btn_log_toggle.isChecked():
            self.btn_log_toggle.setChecked(True)
        self.last_result = {
            "tool_id": spec.id, "account": account, "status": "failed",
            "message": message, "exit_code": None, "output_dir": "",
            "url": "", "cancelled": False,
        }
        self._result_states[spec.id] = {
            "state": "failed", "text": self._state_text(R.ToolResult("failed", message))}
        self.run_status_label.setText(f"✗ {message}")
        self.run_status_label.setToolTip(f"{spec.title}：{message}")
        self._refresh_cards()
        self._update_log_controls()
        self._update_output_ui()
        self.statusMessage.emit(f"{spec.title}：{message}")

    def _finish_run(self, *, exit_code=None, start_failed: bool = False,
                    exit_status=None) -> None:
        if self._finished_handled:
            return
        self._finished_handled = True
        spec = self._active_tool
        if spec is None:
            return
        acct = self._active_account
        proc = self._proc

        if not start_failed:
            # 收干最后一段输出（含跨 chunk 的 UTF-8 尾巴）
            self._drain_output()
            self._flush_decoder()

        self._proc = None
        try:
            self._tick.stop()
        except Exception:  # noqa: BLE001
            pass
        self._running = False
        cancelled = self._stop_requested
        server = (spec.kind == "server")
        url = self.server_url

        if cancelled:
            result = R.ToolResult("cancelled", "已停止（用户主动停止）")
        elif start_failed:
            result = R.ToolResult("failed",
                                  "无法启动 Python 进程，请检查 runtime/python.exe 是否完好")
        else:
            result = R.assess_result(spec.id, exit_code, self._log_text)

        # 定位输出目录（仅非网页工具）
        output_dir = ""
        if not server:
            try:
                output_dir = R.resolve_output_dir(spec.id, self._log_text, self.tool_dir,
                                                  account=acct, preexisting=self._preexisting)
            except Exception:  # noqa: BLE001
                output_dir = ""
            if output_dir:
                self.last_output_dir = output_dir

        # 收尾日志
        try:
            tail = ""
            if output_dir:
                tail += f"\n输出目录：{output_dir}\n"
            code_txt = str(exit_code) if exit_code is not None else "—"
            tail += f"\n── {_STATUS_WORD.get(result.status, '结束')} · 退出码 {code_txt} ──\n"
            self._append_log(tail)
        except Exception:  # noqa: BLE001
            pass

        self.server_url = ""
        self._stop_requested = False
        self._decoder = None

        self.last_result = {
            "tool_id": spec.id, "account": acct, "status": result.status,
            "message": result.message, "exit_code": exit_code,
            "output_dir": output_dir, "url": url, "cancelled": bool(cancelled),
        }
        self._result_states[spec.id] = {"state": result.status, "text": self._state_text(result)}

        if proc is not None:
            try:
                proc.deleteLater()
            except Exception:  # noqa: BLE001
                pass

        self.account_combo.setEnabled(True)
        self.btn_refresh.setEnabled(True)
        self._update_output_ui()
        self._refresh_cards()
        self._update_log_controls()

        # 日志区顶部的一句话状态
        if server and cancelled:
            status_text = "■ 网页查看服务已停止"
        elif server and result.status == "success":
            status_text = "■ 网页查看服务已结束"
        else:
            status_text = self._state_text(result)
        self.run_status_label.setText(status_text)
        self.run_status_label.setToolTip(f"{spec.title}：{result.message}")

        # 信号：成功 / 完成但有告警时通知宿主刷新
        if result.status in ("success", "warning"):
            if output_dir:
                self.outputReady.emit(output_dir)
            if not server:
                self.dataChanged.emit()
        self.statusMessage.emit(f"{spec.title}：{result.message}")

    # ------------------------------------------------------------------ 输出 / 浏览器
    @staticmethod
    def _default_opener(url: str) -> bool:
        try:
            return bool(QDesktopServices.openUrl(QUrl(url)))
        except Exception:  # noqa: BLE001
            return False

    def _fallback_open_dir(self) -> str:
        tid = self._active_tool.id if self._active_tool is not None else (self._last_tool_id or "")
        acct = (self._active_account if self._active_tool is not None
                else (self._last_account or self._selected_account))
        return R.fallback_output_dir(tid, self.tool_dir, acct)

    def _update_output_ui(self, prefix: str = "最近输出：") -> None:
        if self.server_url and self._active_tool is not None and self._active_tool.kind == "server":
            self.output_label.setFullText("服务地址：" + self.server_url)
            self.btn_open_url.setVisible(True)
            return
        self.btn_open_url.setVisible(False)
        if self.last_output_dir:
            self.output_label.setFullText(prefix + self.last_output_dir)
        elif prefix and prefix != "最近输出：":
            self.output_label.setFullText(prefix + "（等待程序输出…）")
        else:
            self.output_label.setFullText("最近输出：—")
        self.btn_open_output.setToolTip(
            "打开最近一次的输出目录；尚未确定时打开 reports 根目录")

    def open_output_dir(self) -> str:
        """打开最近一次的输出目录；不确定时打开 reports 根目录。返回实际打开的目标。"""
        target = ""
        if self.last_output_dir and os.path.isdir(self.last_output_dir):
            target = os.path.abspath(self.last_output_dir)
        if not target:
            target = self._fallback_open_dir()
        if not target:
            self.statusMessage.emit("没有可打开的输出目录")
            return ""
        try:
            self._opener(QUrl.fromLocalFile(target).toString())
        except Exception:  # noqa: BLE001
            pass
        return target

    def open_browser(self) -> bool:
        """用系统默认浏览器打开当前网页查看地址。"""
        if not self.server_url:
            return False
        try:
            opened = self._opener(self.server_url)
        except Exception:  # noqa: BLE001
            return False
        return bool(opened) if opened is not None else True

    # ------------------------------------------------------------------ 生命周期
    def shutdown(self) -> None:
        """应用退出 / 页面销毁前停止子进程，避免残留 Python 服务或导出任务。"""
        try:
            self._tick.stop()
        except Exception:  # noqa: BLE001
            pass
        proc = self._proc
        self._running = False
        self._proc = None
        self._stop_requested = True
        if proc is not None:
            try:
                self._kill_tree(proc)
                if not proc.waitForFinished(1000):
                    proc.kill()
                    proc.waitForFinished(500)
            except Exception:  # noqa: BLE001
                pass

    def closeEvent(self, event):
        self.shutdown()
        super().closeEvent(event)

    # ------------------------------------------------------------------ 只读属性
    @property
    def running(self) -> bool:
        return self._running

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def active_tool_id(self) -> str:
        return self._active_tool.id if self._active_tool is not None else ""

    @property
    def log_text(self) -> str:
        return self._log_text


__all__ = ["ToolboxPage", "ToolDialog", "ToolCard", "ElidedLabel"]
