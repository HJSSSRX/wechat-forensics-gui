# -*- coding: utf-8 -*-
"""主窗口：品牌侧栏 + 页面标题栏 + 内容区（PySide6 原生，无浏览器）。

v2.0.0 起首页改为「取证中心」：第一次打开有明确入口，已有数据时展示最近报告摘要。
所有扩展工具（朋友圈、公众号收藏、多媒体导出、网页版视图）在「扩展工具箱」页面。
"""
from __future__ import annotations

import os
import sys
import datetime

from PySide6.QtCore import QProcess, QSize, Qt
from PySide6.QtGui import QAction, QDesktopServices, QFont, QIcon, QPixmap
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QFrame,
                               QHBoxLayout, QLabel, QMainWindow, QMenu,
                               QMessageBox, QPushButton, QStackedWidget,
                               QTextBrowser, QToolButton, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)
from PySide6.QtCore import QUrl

from . import data as D
from . import icons
from .audit import log_event
from .envdialog import EnvCheckDialog
from .home_page import HomePage
from .pages import (CasePage, ChatsPage, ContactsPage, EntitiesPage, MoneyPage,
                    OverviewPage, ReportPage, TimelinePage)
from .task_dialog import TaskRunnerDialog, kill_process_tree
from .wizard_dialog import ForensicsWizard
from .step_dialogs import DecryptOnlyDialog, ExtractKeyDialog
from . import updater

try:  # 工具箱页是可独立开发的模块；缺失时给出可见提示而不是让整个程序打不开
    from .toolbox_page import ToolboxPage
except Exception as _toolbox_import_error:  # noqa: BLE001
    ToolboxPage = None
    _TOOLBOX_IMPORT_ERROR = _toolbox_import_error
else:
    _TOOLBOX_IMPORT_ERROR = None

TOOL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def tool_version() -> str:
    """读取 version.json 里的版本号（读不到就返回 “(未知)”）。"""
    try:
        import json
        with open(os.path.join(TOOL_DIR, "version.json"), encoding="utf-8") as f:
            return str(json.load(f).get("version") or "(未知)")
    except Exception:  # noqa: BLE001
        return "(未知)"


QSS = """
* { outline: 0; }
QWidget { font-family: "Microsoft YaHei UI", "Segoe UI"; font-size: 13px; color: #1e293b; }
QMainWindow { background: #f4f7fb; }
QToolTip { background: #0f172a; color: #ffffff; border: 1px solid #334155; padding: 6px 8px; }

/* ── 左侧品牌栏 ───────────────────────────────────────────── */
QFrame#sidebar { background: #0c1a32; border: none; }
QLabel#brandTitle { color: #ffffff; font-size: 17px; font-weight: 700; }
QLabel#brandSub { color: #8197b8; font-size: 10px; letter-spacing: 1px; }
QLabel#sideSection { color: #6d84a6; font-size: 10px; font-weight: 600; padding: 4px 20px 4px 22px; letter-spacing: 1px; }
QTreeWidget#nav { background: transparent; border: none; outline: 0; color: #c8d5e8; font-size: 13px; padding: 0 6px; }
QTreeWidget#nav::item { padding: 10px 9px; border-radius: 8px; margin: 2px 4px; color: #c8d5e8; }
QTreeWidget#nav::item:hover { background: #172b4d; color: #ffffff; }
QTreeWidget#nav::item:selected { background: #2563eb; color: #ffffff; font-weight: 600; }
QTreeWidget#nav::item:disabled { color: #4a5f7d; }
QFrame#sidebarFoot { background: #0a162b; border: 1px solid #193154; border-radius: 10px; }
QLabel#sideFootTitle { color: #d6e2f5; font-size: 11px; font-weight: 600; }
QLabel#sideFootHint { color: #6f87a9; font-size: 10px; }

/* ── 顶部标题栏与状态栏 ────────────────────────────────────── */
QFrame#topBar { background: #f4f7fb; border: none; border-bottom: 1px solid #e4eaf2; }
QLabel#pageTitle { color: #0f172a; font-size: 22px; font-weight: 700; }
QLabel#pageSubtitle { color: #6b7c93; font-size: 12px; }
QFrame#slimStatus { background: #eef3f9; border: none; border-top: 1px solid #e1e8f1; }
QLabel#statusText { color: #64748b; font-size: 11px; }
QLabel#statusBrand { color: #3b82f6; font-size: 11px; font-weight: 600; }
QStackedWidget#pages { background: transparent; }

/* ── 按钮 / 输入控件 ──────────────────────────────────────── */
QPushButton { background: #ffffff; border: 1px solid #d6dfeb; border-radius: 8px; padding: 7px 14px; color: #1e293b; font-weight: 500; }
QPushButton:hover { background: #f8fafc; border-color: #b8c7db; }
QPushButton:pressed { background: #eef3f9; }
QPushButton:disabled { color: #9aa8ba; background: #f1f5f9; border-color: #e2e8f0; }
QPushButton[role="primary"] { background: #2563eb; color: #ffffff; border: 1px solid #2563eb; font-weight: 600; padding: 8px 16px; }
QPushButton[role="primary"]:hover { background: #1d4ed8; border-color: #1d4ed8; }
QPushButton[role="primary"]:pressed { background: #1e40af; }
QPushButton[role="primary"]:disabled { background: #9bbcf6; border-color: #9bbcf6; color: #eff6ff; }
QPushButton[role="ghost"] { background: #ffffff; color: #334155; }
QPushButton[role="danger"] { background: #ffffff; color: #b91c1c; border-color: #f0c4c4; }
QToolButton { border: none; border-radius: 7px; padding: 5px 8px; color: #475569; background: transparent; }
QToolButton:hover { background: #e9eff7; color: #1d4ed8; }
QToolButton::menu-indicator { image: none; width: 0; }
QLineEdit, QComboBox { background: #ffffff; border: 1px solid #d6dfeb; border-radius: 8px; padding: 7px 10px; selection-background-color: #bfdbfe; selection-color: #0f172a; min-height: 18px; }
QLineEdit:focus, QComboBox:focus { border: 1px solid #3b82f6; }
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView { background: #ffffff; border: 1px solid #cbd5e1; outline: 0; selection-background-color: #dbeafe; selection-color: #0f172a; padding: 4px; }
QCheckBox { spacing: 8px; color: #334155; }
QCheckBox::indicator { width: 16px; height: 16px; }

/* ── 数据展示 ──────────────────────────────────────────────── */
QTableWidget, QTableView { background: #ffffff; alternate-background-color: #f9fbfd; border: 1px solid #e0e7f0; border-radius: 10px; gridline-color: #eef2f7; selection-background-color: #e3edff; selection-color: #0f172a; }
QTableWidget::item { padding: 6px 8px; border: none; }
QHeaderView::section { background: #f8fafc; border: none; border-bottom: 1px solid #e2e8f0; padding: 8px 8px; font-weight: 600; color: #64748b; font-size: 12px; }
QTableCornerButton::section { background: #f8fafc; border: none; }
QTextBrowser { background: #ffffff; border: 1px solid #e0e7f0; border-radius: 10px; padding: 10px; }
QTextBrowser#chatView { background: #f4f7fb; border: 1px solid #dfe7f1; border-radius: 10px; padding: 8px; }
QListWidget { background: #ffffff; border: 1px solid #e0e7f0; border-radius: 9px; outline: 0; padding: 3px; }
QListWidget::item { padding: 5px; border-radius: 6px; }
QListWidget::item:selected { background: #e3edff; color: #0f172a; }
QTabWidget::pane { border: none; background: transparent; top: -1px; }
QTabBar::tab { padding: 7px 10px; margin-right: 2px; color: #64748b; border: none; border-bottom: 2px solid transparent; background: transparent; font-size: 12px; }
QTabBar::tab:selected { color: #2563eb; border-bottom: 2px solid #2563eb; font-weight: 600; }
QTabBar::tab:hover { color: #1d4ed8; }
QSplitter::handle { background: transparent; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #c7d3e2; border-radius: 4px; min-height: 28px; }
QScrollBar::handle:vertical:hover { background: #9cafc7; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: #c7d3e2; border-radius: 4px; min-width: 28px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }

/* 原有页面使用的语义 objectName */
#statCard { background: #ffffff; border: 1px solid #e0e7f0; border-radius: 10px; }
#statTitle { color: #7c8ba1; font-size: 12px; }
#statValue { color: #0f172a; font-size: 19px; font-weight: 700; }
#statHint { color: #9aa8bb; font-size: 11px; }
#sectionTitle { font-size: 14px; font-weight: 600; color: #0f172a; }
#muted { color: #7c8ba1; font-size: 12px; }

/* ── 首页 / 取证中心 ──────────────────────────────────────── */
QScrollArea#homeScroll { background: transparent; border: none; }
QWidget#homeContent { background: transparent; }
QFrame#heroCard { border-radius: 18px; background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #0f2e6e, stop:0.55 #1a4bb8, stop:1 #2563eb); border: none; }
QLabel#heroEyebrow { color: #a9c5ff; font-size: 10px; font-weight: 600; letter-spacing: 2px; }
QLabel#heroTitle { color: #ffffff; font-size: 27px; font-weight: 700; }
QLabel#heroDesc { color: #dce8ff; font-size: 13px; }
QLabel#heroPanelTitle { color: #bfd4ff; font-size: 11px; font-weight: 600; }
QLabel#heroBullet { color: #f1f6ff; font-size: 12px; }
QLabel#heroBulletNum { color: #7eb0ff; font-size: 11px; font-weight: 700; }
QFrame#heroPanel { background: rgba(255, 255, 255, 18); border: 1px solid rgba(255, 255, 255, 45); border-radius: 12px; }
QPushButton#heroPrimary { background: #ffffff; color: #1e40af; border: none; border-radius: 8px; padding: 9px 19px; font-weight: 700; }
QPushButton#heroPrimary:hover { background: #eff6ff; }
QPushButton#heroSecondary { background: rgba(255, 255, 255, 25); color: #ffffff; border: 1px solid rgba(255, 255, 255, 80); border-radius: 8px; padding: 9px 17px; }
QPushButton#heroSecondary:hover { background: rgba(255, 255, 255, 45); }
QLabel#homeSection { font-size: 15px; font-weight: 700; color: #0f172a; }
QFrame#stepCard { background: #ffffff; border: 1px solid #e0e7f0; border-radius: 11px; }
QLabel#stepNum { background: #e8f0ff; color: #2563eb; border-radius: 12px; font-weight: 700; font-size: 11px; }
QLabel#stepTitle { font-size: 14px; font-weight: 700; color: #0f172a; }
QLabel#stepDesc { color: #64748b; font-size: 12px; }
QFrame#emptyCard, QFrame#dataCard { background: #ffffff; border: 1px solid #e0e7f0; border-radius: 13px; }
QLabel#emptyIcon { background: #edf4ff; border-radius: 16px; }
QLabel#emptyTitle { font-size: 17px; font-weight: 700; color: #0f172a; }
QLabel#emptyDesc { color: #64748b; font-size: 12px; }
QLabel#dataTitle { font-size: 15px; font-weight: 700; color: #0f172a; }
QLabel#dataOwner { font-size: 16px; font-weight: 700; color: #1d4ed8; }
QFrame#statBox { background: #f8fafc; border: 1px solid #e7edf5; border-radius: 9px; }
QLabel#statBoxTitle { color: #7c8ba1; font-size: 11px; }
QLabel#statBoxValue { color: #0f172a; font-size: 21px; font-weight: 700; }
QFrame#homeNotice { background: #fffaf0; border: 1px solid #f5e1b9; border-radius: 9px; }
QLabel#noticeText { color: #855b1a; font-size: 11px; }

/* ── 对话框 / 任务窗口 / 取证向导 ─────────────────────────── */
QDialog { background: #f8fafc; }
QLabel#dialogTitle { font-size: 20px; font-weight: 700; color: #0f172a; }
QLabel#taskBadge { background: #e2edff; border-radius: 23px; }
QLabel#wizardBadge { background: #e2edff; border-radius: 22px; }
QLabel#taskStatus { font-size: 15px; font-weight: 600; color: #0f172a; }
QProgressBar { background: #e2e8f0; border: none; border-radius: 4px; }
QProgressBar::chunk { background: #2563eb; border-radius: 4px; }
QFrame#hintFrame { background: #fff7ed; border: 1px solid #fed7aa; border-radius: 10px; }
QLabel#hintTitle { color: #9a3412; font-weight: 700; font-size: 13px; }
QLabel#hintBody { color: #7c2d12; font-size: 12px; }
QFrame#wizardCard { background: #ffffff; border: 1px solid #e0e7f0; border-radius: 12px; }
QLabel#fieldLabel { color: #334155; font-weight: 600; }
QLabel#wizardState { border-radius: 9px; padding: 11px 14px; font-size: 12px; }
QLabel#wizardState[state="ok"] { background: #eff8f2; border: 1px solid #b9dfca; color: #135c3a; }
QLabel#wizardState[state="warn"] { background: #fffaeb; border: 1px solid #f4d99a; color: #84560e; }
QPlainTextEdit { background: #0f172a; color: #d8e2f1; border: 1px solid #1e293b; border-radius: 10px; padding: 10px; selection-background-color: #2563eb; }
QTextBrowser#helpView { background: #ffffff; border: 1px solid #e0e7f0; border-radius: 10px; padding: 16px; }
"""


class MainWindow(QMainWindow):
    def __init__(self, show_images: bool = False):
        super().__init__()
        self._version = tool_version()
        self.setWindowTitle(f"微信取证分析系统  v{self._version}")
        try:
            log_event("app_start", version=self._version)
        except Exception:  # noqa: BLE001
            pass

        ico = os.path.join(TOOL_DIR, "app.ico")
        if os.path.isfile(ico):
            self.setWindowIcon(QIcon(ico))
        # 默认大小不超过当前屏幕的可用工作区，照顾 1366×768 等常见笔记本屏幕
        avail = QApplication.primaryScreen().availableGeometry() if QApplication.primaryScreen() else None
        if avail is not None and avail.width() > 0 and avail.height() > 0:
            self.resize(min(1460, max(1120, avail.width() - 40)),
                        min(920, max(640, avail.height() - 60)))
        else:
            self.resize(1460, 920)
        self.setMinimumSize(1120, 640)

        self.report_dir = ""
        self._pinned_report = ""
        self._active_task = None
        self._pages: dict[str, QWidget] = {}
        self._meta: dict[str, tuple[str, str]] = {}

        # 页面顺序与侧栏一一对应
        self.page_home = HomePage()
        self.page_case = CasePage()
        self.page_overview = OverviewPage()
        self.page_chats = ChatsPage()
        self.page_contacts = ContactsPage()
        self.page_timeline = TimelinePage()
        self.page_entities = EntitiesPage()
        self.page_money = MoneyPage()
        self.page_report = ReportPage()
        if ToolboxPage is not None:
            try:
                self.page_toolbox = ToolboxPage()
            except Exception as exc:  # noqa: BLE001
                self.page_toolbox = self._missing_page(
                    "扩展工具箱", f"工具箱页面初始化失败：{type(exc).__name__}: {exc}")
        else:
            self.page_toolbox = self._missing_page(
                "扩展工具箱",
                f"工具箱组件加载失败：{_TOOLBOX_IMPORT_ERROR}")

        nav_rows = [
            ("home", "取证中心", "home", self.page_home,
             ("取证中心", "从一个入口开始取证，或继续查看已有案件。")),
            ("case", "案件工作区", "case", self.page_case,
             ("案件工作区", "一案多账号管理，跨账号统一检索。")),
            ("overview", "数据总览", "overview", self.page_overview,
             ("数据总览", "消息、联系人、会话与时间跨度概览。")),
            ("chats", "聊天记录", "chat", self.page_chats,
             ("聊天记录", "按会话还原聊天，支持筛选、图片、语音、文件与检索。")),
            ("contacts", "联系人", "contacts", self.page_contacts,
             ("联系人", "通讯录、备注、消息数与最近联系时间。")),
            ("timeline", "时间线", "clock", self.page_timeline,
             ("时间线", "按天回看事件，或跨全部事件搜索。")),
            ("entities", "敏感信息线索", "search", self.page_entities,
             ("敏感信息线索", "从消息中提取手机号、证件号、银行卡、账号等线索。")),
            ("money", "资金流水", "money", self.page_money,
             ("资金流水", "转账、红包与群收款记录汇总。")),
            ("report", "报告与导出", "report", self.page_report,
             ("报告与导出", "查看文字报告，导出 Word / PDF、证据清单与报告压缩包。")),
            ("toolbox", "扩展工具箱", "toolbox", self.page_toolbox,
             ("扩展工具箱", "导出朋友圈、公众号收藏、聊天多媒体，或用浏览器查看。")),
        ]

        central = QWidget()
        central.setObjectName("body")
        outer = QHBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ── 左侧品牌栏 ──────────────────────────────────────────────────────
        side = QFrame()
        side.setObjectName("sidebar")
        side.setFixedWidth(228)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(0, 20, 0, 14)
        sl.setSpacing(0)

        bh = QHBoxLayout()
        bh.setContentsMargins(20, 0, 14, 0)
        bh.setSpacing(10)
        logo = QLabel()
        logo.setFixedSize(40, 40)
        if os.path.isfile(ico):
            logo.setPixmap(QPixmap(ico).scaled(38, 38, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            logo.setPixmap(icons.pixmap("shield", "#60a5fa", 34))
        bh.addWidget(logo)
        brand = QVBoxLayout()
        brand.setSpacing(0)
        bt = QLabel("微信取证分析系统")
        bt.setObjectName("brandTitle")
        brand.addWidget(bt)
        bs = QLabel(f"v{self._version}  ·  本地取证工作台")
        bs.setObjectName("brandSub")
        brand.addWidget(bs)
        bh.addLayout(brand, 1)
        sl.addLayout(bh)
        sl.addSpacing(24)

        sec = QLabel("工  作  台")
        sec.setObjectName("sideSection")
        sl.addWidget(sec)
        sl.addSpacing(4)

        self.nav = QTreeWidget()
        self.nav.setObjectName("nav")
        self.nav.setHeaderHidden(True)
        self.nav.setRootIsDecorated(False)
        self.nav.setIndentation(0)
        self.nav.setIconSize(QSize(19, 19))
        self.nav.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.nav.setFocusPolicy(Qt.NoFocus)
        self.nav.setFixedWidth(228)
        self.nav.setStyleSheet("QTreeWidget#nav { padding-left: 4px; }")
        sl.addWidget(self.nav, 1)

        for key, label, icon_name, widget, (title, subtitle) in nav_rows:
            item = QTreeWidgetItem([label])
            item.setData(0, Qt.UserRole, key)
            item.setIcon(0, icons.icon(icon_name, "#8fa6c8", "#ffffff", 19))
            self.nav.addTopLevelItem(item)
            self._pages[key] = widget
            self._meta[key] = (title, subtitle)

        self.nav.currentItemChanged.connect(self._on_nav_changed)

        foot_wrap = QHBoxLayout()
        foot_wrap.setContentsMargins(12, 10, 12, 0)
        foot = QFrame()
        foot.setObjectName("sidebarFoot")
        fl = QHBoxLayout(foot)
        fl.setContentsMargins(11, 9, 9, 9)
        fl.setSpacing(8)
        fico = QLabel()
        fico.setPixmap(icons.pixmap("shield", "#6ba6ff", 20))
        fl.addWidget(fico)
        fv = QVBoxLayout()
        fv.setSpacing(0)
        f1 = QLabel("本地离线 · 数据不出电脑")
        f1.setObjectName("sideFootTitle")
        fv.addWidget(f1)
        f2 = QLabel("仅限本人 / 已授权账号")
        f2.setObjectName("sideFootHint")
        fv.addWidget(f2)
        fl.addLayout(fv, 1)
        foot_wrap.addWidget(foot)
        sl.addLayout(foot_wrap)

        outer.addWidget(side)

        # ── 右侧：顶栏 + 页面 + 状态栏 ───────────────────────────────────────
        right = QWidget()
        right.setObjectName("contentRoot")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)

        top = QFrame()
        top.setObjectName("topBar")
        tl = QHBoxLayout(top)
        tl.setContentsMargins(24, 13, 22, 12)
        tl.setSpacing(8)
        tv = QVBoxLayout()
        tv.setSpacing(1)
        self.lbl_page_title = QLabel("取证中心")
        self.lbl_page_title.setObjectName("pageTitle")
        tv.addWidget(self.lbl_page_title)
        self.lbl_page_sub = QLabel("")
        self.lbl_page_sub.setObjectName("pageSubtitle")
        tv.addWidget(self.lbl_page_sub)
        tl.addLayout(tv, 1)

        self.btn_help = QPushButton("使用帮助")
        self.btn_help.setProperty("role", "ghost")
        self.btn_help.setIcon(icons.icon("help", "#64748b", "#2563eb", 17))
        self.btn_help.clicked.connect(self.show_help)
        tl.addWidget(self.btn_help)
        self.btn_env = QPushButton("环境自检")
        self.btn_env.setProperty("role", "ghost")
        self.btn_env.setIcon(icons.icon("settings", "#64748b", "#2563eb", 17))
        self.btn_env.setToolTip("检查微信、数据目录、取密钥组件、权限与磁盘")
        self.btn_env.clicked.connect(self.open_env_dialog)
        tl.addWidget(self.btn_env)
        self.btn_start = QPushButton("开始取证")
        self.btn_start.setProperty("role", "primary")
        self.btn_start.setIcon(icons.icon("play", "#ffffff", "#ffffff", 17))
        self.btn_start.setToolTip("打开一键取证向导")
        self.btn_start.clicked.connect(self.run_oneclick)
        tl.addWidget(self.btn_start)
        self.btn_more = QToolButton()
        self.btn_more.setText("更多")
        self.btn_more.setToolTip("分步操作、打开已有报告、关于本软件")
        self.btn_more.setPopupMode(QToolButton.InstantPopup)
        self.btn_more.setMenu(self._build_more_menu())
        tl.addWidget(self.btn_more)
        rl.addWidget(top)

        self.pages = QStackedWidget()
        self.pages.setObjectName("pages")
        for key, *_rest in nav_rows:
            self.pages.addWidget(self._pages[key])
        rl.addWidget(self.pages, 1)

        slim = QFrame()
        slim.setObjectName("slimStatus")
        sl2 = QHBoxLayout(slim)
        sl2.setContentsMargins(24, 5, 24, 5)
        sl2.setSpacing(10)
        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("statusText")
        self.lbl_status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        sl2.addWidget(self.lbl_status, 1)
        sbr = QLabel(f"微信取证分析系统 v{self._version}  ·  本地处理")
        sbr.setObjectName("statusBrand")
        sl2.addWidget(sbr)
        rl.addWidget(slim)
        outer.addWidget(right, 1)
        self.setCentralWidget(central)

        # ── 页面信号 ────────────────────────────────────────────────────────
        self.page_home.start_requested.connect(self.run_oneclick)
        self.page_home.env_requested.connect(self.open_env_dialog)
        self.page_home.open_existing_requested.connect(self.open_existing_report)
        self.page_home.navigate_requested.connect(self.navigate)
        if hasattr(self.page_toolbox, "openPageRequested"):
            self.page_toolbox.openPageRequested.connect(self.navigate)
        if hasattr(self.page_toolbox, "dataChanged"):
            self.page_toolbox.dataChanged.connect(self.reload)
        if hasattr(self.page_toolbox, "statusMessage"):
            self.page_toolbox.statusMessage.connect(self._on_toolbox_status)

        # 首次进入取证中心；shell 初始化完再加载数据
        self.navigate("home")
        self.reload()
        if show_images and self.report_dir:
            self.page_chats.chk_images.setChecked(True)

    # ------------------------------------------------------------------ 构建
    @staticmethod
    def _missing_page(title: str, detail: str) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(24, 24, 24, 24)
        lab = QLabel(f"{title}暂时不可用\n\n{detail}\n\n请重新安装完整版本。")
        lab.setWordWrap(True)
        lab.setStyleSheet("color:#b91c1c; font-size:14px;")
        lay.addWidget(lab)
        lay.addStretch(1)
        return w

    def _build_more_menu(self) -> QMenu:
        menu = QMenu(self)
        act_extract = menu.addAction("仅提取密钥…")
        act_extract.triggered.connect(self.run_extract_only)
        act_decrypt = menu.addAction("仅解密数据库…")
        act_decrypt.triggered.connect(self.run_decrypt_only)
        menu.addSeparator()
        act_reanalyze = menu.addAction("仅分析 / 重新生成最新报告")
        act_reanalyze.triggered.connect(self.run_reanalyze)
        menu.addSeparator()
        act_existing = menu.addAction("打开已有报告目录…")
        act_existing.triggered.connect(self.open_existing_report)
        act_data = menu.addAction("打开应用数据目录")
        act_data.triggered.connect(self.open_data_dir)
        act_report = menu.addAction("打开当前报告目录")
        act_report.triggered.connect(self.open_dir)
        menu.addSeparator()
        act_update = menu.addAction("检查更新")
        act_update.triggered.connect(lambda: self.check_update(manual=True))
        act_about = menu.addAction("关于本软件")
        act_about.triggered.connect(self.show_about)
        return menu

    # ------------------------------------------------------------------ 导航
    def _on_nav_changed(self, cur, _prev):
        if cur is None:
            return
        key = cur.data(0, Qt.UserRole)
        if key in self._pages:
            self._show_page(key, update_nav=False)

    def _on_toolbox_status(self, text: str):
        if text:
            self.lbl_status.setText(str(text)[:300])

    def navigate(self, key: str):
        """按 key / 中文旧别名切换页面。"""
        key = self._resolve_key(key)
        if not key:
            return
        self._show_page(key, update_nav=True)

    def _resolve_key(self, key: str) -> str | None:
        if not key:
            return None
        key = str(key).strip()
        if key in self._pages:
            return key
        aliases = {"案件": "case", "总览": "overview", "聊天": "chats",
                   "联系人": "contacts", "时间线": "timeline", "线索": "entities",
                   "资金": "money", "报告": "report", "工具箱": "toolbox",
                   "首页": "home", "主页": "home"}
        return aliases.get(key)

    def _show_page(self, key: str, update_nav: bool = True):
        self.pages.setCurrentIndex(self._page_keys().index(key))
        if update_nav:
            idx = self._page_keys().index(key)
            item = self.nav.topLevelItem(idx)
            if item is not None and self.nav.currentItem() is not item:
                self.nav.blockSignals(True)
                self.nav.setCurrentItem(item)
                self.nav.blockSignals(False)
        title, sub = self._meta[key]
        self.lbl_page_title.setText(title)
        self.lbl_page_sub.setText(sub)

    def _page_keys(self) -> list[str]:
        return [self.nav.topLevelItem(i).data(0, Qt.UserRole)
                for i in range(self.nav.topLevelItemCount())]

    def _set_data_pages_enabled(self, enabled: bool):
        """没有分析数据时禁用需要数据的导航页，避免点进去只看到空表格。"""
        for i in range(self.nav.topLevelItemCount()):
            item = self.nav.topLevelItem(i)
            key = item.data(0, Qt.UserRole)
            if key in ("home", "toolbox"):
                continue
            flags = item.flags()
            if enabled:
                item.setFlags(flags | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            else:
                item.setFlags(flags & ~Qt.ItemIsEnabled & ~Qt.ItemIsSelectable)

    # ------------------------------------------------------------------ 数据
    def reload(self):
        latest = D.latest_report_dir()
        rd = self._pinned_report if (self._pinned_report and
                                     os.path.isfile(os.path.join(self._pinned_report, "analysis.db"))) else latest
        if not rd and self._pinned_report:
            self._pinned_report = ""
        self.report_dir = rd or ""

        # 首页始终可加载（内部处理空数据）
        try:
            self.page_home.load(self.report_dir)
        except Exception as exc:  # noqa: BLE001
            log_event("home_load_failed", error=f"{type(exc).__name__}: {exc}")

        if not self.report_dir:
            self._set_data_pages_enabled(False)
            try:
                cur_key = self._page_keys()[self.pages.currentIndex()]
                if cur_key not in ("home", "toolbox"):
                    self.navigate("home")
            except Exception:  # noqa: BLE001
                pass
            try:
                self.page_toolbox.load("")
            except Exception:  # noqa: BLE001
                pass
            self.lbl_status.setText("尚未生成分析结果。点右上角「开始取证」，首次使用可先点「环境自检」。")
            return
        self._set_data_pages_enabled(True)

        loaders = [("案件工作区", self.page_case), ("数据总览", self.page_overview),
                   ("聊天记录", self.page_chats), ("联系人", self.page_contacts),
                   ("时间线", self.page_timeline), ("敏感信息线索", self.page_entities),
                   ("资金流水", self.page_money), ("报告与导出", self.page_report),
                   ("扩展工具箱", self.page_toolbox)]
        errors: list[str] = []
        for label, page in loaders:
            try:
                if hasattr(page, "load"):
                    page.load(self.report_dir)
            except Exception as exc:  # noqa: BLE001
                errors.append(label)
                try:
                    log_event("page_load_failed", page=label,
                              error=f"{type(exc).__name__}: {exc}")
                except Exception:  # noqa: BLE001
                    pass
        try:
            ov = D.overview(self.report_dir)
            msg = (f"账号 {ov.get('owner') or '未知'}   ·   消息 {int(ov.get('messages') or 0):,}   ·   "
                   f"会话 {int(ov.get('sessions') or 0):,}   ·   数据源 {self.report_dir}")
        except Exception:  # noqa: BLE001
            msg = f"数据源 {self.report_dir}"
        if errors:
            msg += "   ·   部分页面加载失败：" + "、".join(errors)
            self.lbl_status.setToolTip("部分页面加载失败，详情见 audit 操作日志")
        else:
            self.lbl_status.setToolTip(self.report_dir)
        self.lbl_status.setText(msg)

    # ------------------------------------------------------------------ 动作
    def open_env_dialog(self):
        dlg = EnvCheckDialog(self)
        dlg.start()
        dlg.exec()
        self.reload()

    def run_oneclick(self):
        if not self._ensure_idle():
            return
        wizard = ForensicsWizard(self)
        if wizard.exec() != QDialog.Accepted or not wizard.args:
            return
        self._start_wizard_task(wizard.args, wizard.result_summary)

    def _ensure_idle(self) -> bool:
        t = getattr(self, "_active_task", None)
        main_running = t is not None and getattr(t, "running", False)
        toolbox_running = bool(getattr(self.page_toolbox, "running", False))
        if main_running or toolbox_running:
            what = "扩展工具箱" if toolbox_running else "取证"
            QMessageBox.information(
                self, "已有任务在运行",
                f"当前有{what}任务正在进行（可能在后台）。请等待它完成后再启动另一个任务，"
                "以免两个任务同时操作同一份数据。")
            return False
        return True

    def _wire_task(self, dlg: TaskRunnerDialog, success_slot=None, view: bool = True) -> bool:
        if not self._ensure_idle():
            dlg.deleteLater()
            return False
        dlg.succeeded.connect(success_slot or (lambda: self._on_task_succeeded(dlg)))
        dlg.failed.connect(lambda _code: self._on_task_failed(dlg))
        dlg.ended.connect(lambda _ok: self._on_task_ended())
        if view:
            dlg.view_requested.connect(lambda: self.navigate("overview"))
        self._active_task = dlg
        # 取证主流程运行时，暂时锁住扩展工具箱，防止两边同时处理同一份解密数据
        try:
            self.page_toolbox.setEnabled(False)
        except Exception:  # noqa: BLE001
            pass
        dlg.show()
        dlg.start()
        return True

    def _on_task_ended(self):
        try:
            self.page_toolbox.setEnabled(True)
        except Exception:  # noqa: BLE001
            pass

    def _start_wizard_task(self, args: list[str], summary: dict):
        title = f"正在执行一键取证  v{self._version}"
        if summary.get("new_account"):
            subtitle = "按提示在微信中扫码登录。程序会依次提密钥、制作只读快照、解密、分析并生成报告。"
        elif summary.get("fresh"):
            subtitle = "将重新启动微信并提取密钥；扫码登录后自动完成快照、解密、分析与报告。"
        else:
            subtitle = "使用已保存的密钥，依次制作只读快照、解密、分析并生成报告。"
        dlg = TaskRunnerDialog(title, subtitle, args, self,
                               success_text="取证完成，最新报告已载入。")
        self._wire_task(dlg)

    def _on_task_succeeded(self, dlg, clear_pinned: bool = True, go_home: bool = True,
                           status_text: str = "取证完成，最新报告已载入。",
                           alert_title: str = "取证完成",
                           alert_text: str = "最新报告已生成并刷新，可在「取证中心」或左侧各页面查看。"):
        if clear_pinned:
            self._pinned_report = ""
        self.reload()
        if go_home:
            self.navigate("home")
        if status_text:
            self.lbl_status.setText(status_text)
        try:
            QApplication.alert(self, 2500)
        except Exception:  # noqa: BLE001
            pass
        if not dlg.isVisible():
            QMessageBox.information(self, alert_title, alert_text)

    def _on_task_failed(self, dlg):
        try:
            QApplication.alert(self, 2500)
        except Exception:  # noqa: BLE001
            pass
        if not dlg.isVisible():
            QMessageBox.warning(self, "取证未完成",
                                "后台取证没有完成。请重新打开一键取证，按环境自检的提示处理后重试。")

    def run_reanalyze(self):
        """只根据已有的解密数据重新生成报告，不重新提密钥、不重新解密。"""
        if not self._ensure_idle():
            return
        dec_root = os.path.join(TOOL_DIR, "decrypted", "wechat")
        if not os.path.isdir(dec_root):
            QMessageBox.information(self, "没有可分析的数据",
                                    "还没有解密后的数据。请先完成一次「开始取证」。")
            return
        cands = [d for d in os.listdir(dec_root)
                 if os.path.isdir(os.path.join(dec_root, d, "message"))]
        if not cands:
            QMessageBox.information(self, "没有可分析的数据",
                                    "在 decrypted\\wechat 下没有找到解密后的 message 数据库。"
                                    "请先完成一次「开始取证」。")
            return
        target = cands[0]
        if len(cands) > 1:
            owner = ""
            if self.report_dir:
                try:
                    owner = D.overview(self.report_dir).get("owner") or ""
                except Exception:  # noqa: BLE001
                    owner = ""
            same_owner = [c for c in cands if c == owner or (owner and c.startswith(owner + "_"))]
            if same_owner:
                target = same_owner[0]
            else:
                from PySide6.QtWidgets import QInputDialog
                target, ok = QInputDialog.getItem(self, "重新分析", "选择要重新分析的账号：",
                                                  cands, 0, False)
                if not ok or not target:
                    return
        args = ["-u", "-m", "analyze.main", "--input", os.path.join(dec_root, target)]
        dlg = TaskRunnerDialog("仅重新分析最新解密数据",
                               "不会重新提取密钥或解密，只根据已有解密数据更新统计、线索与报告。",
                               args, self, success_text="分析报告已重新生成。")
        self._wire_task(dlg)

    def run_extract_only(self):
        """分步能力：只重新提取密钥，不进入解密/分析。"""
        if not self._ensure_idle():
            return
        wiz = ExtractKeyDialog(self)
        if wiz.exec() != QDialog.Accepted or not wiz.args:
            return
        dlg = TaskRunnerDialog(
            "仅提取微信密钥",
            "程序会重启微信并引导你扫码登录；登录成功后只保存密钥，不进行快照、解密或分析。",
            wiz.args, self, success_text="密钥已提取并保存。", view_label="")
        self._wire_task(
            dlg,
            success_slot=lambda: self._on_task_succeeded(
                dlg, clear_pinned=False, go_home=False,
                status_text="密钥已提取并保存。现在可以在「开始取证」向导里选择该账号继续。",
                alert_title="密钥提取完成",
                alert_text="密钥已保存到本机。可关闭本窗口，再点「开始取证」选择该账号继续。"),
            view=False)

    def run_decrypt_only(self):
        """分步能力：使用已保存密钥只解密数据库。"""
        if not self._ensure_idle():
            return
        wiz = DecryptOnlyDialog(self)
        if wiz.exec() != QDialog.Accepted or not wiz.args:
            return
        dlg = TaskRunnerDialog(
            "仅解密数据库",
            "使用已保存的密钥解密该账号的数据库；不会重新提密钥，也不会自动生成分析报告。",
            wiz.args, self, success_text="数据库解密完成。", view_label="")
        self._wire_task(
            dlg,
            success_slot=lambda: self._on_task_succeeded(
                dlg, clear_pinned=False, go_home=False,
                status_text="数据库已解密。可用「更多 → 仅分析 / 重新生成最新报告」生成分析结果。",
                alert_title="数据库解密完成",
                alert_text="数据库已解密。要生成报告，请用「更多 → 仅分析 / 重新生成最新报告」。"),
            view=False)

    def open_existing_report(self):
        start = os.path.join(TOOL_DIR, "reports")
        if not os.path.isdir(start):
            start = TOOL_DIR
        path = QFileDialog.getExistingDirectory(self, "选择已有的分析结果目录（包含 analysis.db）", start)
        if not path:
            return
        if not os.path.isfile(os.path.join(path, "analysis.db")):
            QMessageBox.warning(self, "不是有效的报告目录",
                                "所选目录里没有 analysis.db。\n请选择由本软件生成的、以账号和时间戳命名的报告目录。")
            return
        self._pinned_report = os.path.abspath(path)
        self.reload()
        self.navigate("overview")

    def open_dir(self):
        if self.report_dir and os.path.isdir(self.report_dir):
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.report_dir))
        else:
            QMessageBox.information(self, "还没有报告", "请先完成一次取证。")

    def open_data_dir(self):
        os.makedirs(TOOL_DIR, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(TOOL_DIR))

    def open_entities(self):
        self.navigate("entities")
        if self.report_dir:
            try:
                self.page_entities.load(self.report_dir)
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "加载失败", f"{type(exc).__name__}: {exc}")

    def show_help(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("使用帮助")
        dlg.resize(860, 680)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)
        view = QTextBrowser()
        view.setObjectName("helpView")
        view.setOpenExternalLinks(True)
        text = ""
        for name in ("使用说明.md", "README.md"):
            p = os.path.join(TOOL_DIR, name)
            if os.path.isfile(p):
                try:
                    with open(p, encoding="utf-8") as f:
                        text = f.read()
                    break
                except OSError:
                    pass
        if text:
            view.setMarkdown(text)
        else:
            view.setPlainText("使用帮助文件缺失。请重新安装完整版本。")
        lay.addWidget(view, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        btn = QPushButton("关闭")
        btn.clicked.connect(dlg.accept)
        row.addWidget(btn)
        lay.addLayout(row)
        dlg.exec()

    def show_about(self):
        QMessageBox.about(
            self, "关于微信取证分析系统",
            f"<h3>微信取证分析系统</h3>"
            f"<p>版本 v{self._version}（GUI 安装版）</p>"
            "<p>微信 / QQ 本地数据库取证研究工具。核心链路："
            "提取密钥 → 只读快照 → 解密 → 归一化分析 → 报告与导出。</p>"
            "<p style='color:#64748b'>仅用于本人设备与本人 / 已获授权账号的合法取证与安全研究。<br>"
            "默认全程本地处理，不上传数据。</p>"
            "<p style='color:#64748b'>安装目录：<br>" + TOOL_DIR + "</p>")

    # ------------------------------------------------------------------ 更新（保留手动检查）
    def check_update(self, manual: bool = False):
        w_exist = getattr(self, "_check_worker", None)
        if w_exist is not None and w_exist.isRunning():
            return
        if manual:
            self.lbl_status.setText("正在检查更新…")
        w = updater.CheckWorker(self)
        self._check_worker = w
        w.done.connect(lambda res: self._on_check_done(res, manual))
        w.start()

    def _on_check_done(self, res: dict, manual: bool):
        res = res or {}
        if not res.get("enabled"):
            if manual:
                self.lbl_status.setText("在线更新未启用")
                QMessageBox.information(
                    self, "检查更新",
                    "当前安装版未启用在线上传 / 自助更新通道。\n"
                    "如需升级，请使用新版安装程序覆盖安装；已有报告、案件和密钥数据会保留。")
            return
        if res.get("error"):
            if manual:
                self.lbl_status.setText("检查更新失败")
                QMessageBox.warning(self, "检查更新失败", res["error"])
            return
        local = res.get("local", "")
        if not res.get("newer"):
            if manual:
                self.lbl_status.setText("已是最新版本 v%s" % local)
                QMessageBox.information(self, "检查更新", "当前已是最新版本（v%s）。" % local)
            return
        remote = res.get("remote", "")
        self.lbl_status.setText("发现新版本 v%s（当前 v%s）" % (remote, local))
        from .update_dialog import UpdateDialog
        dlg = UpdateDialog(res, self, auto_check=not manual)
        dlg.exec()
        self.reload()

    def closeEvent(self, event):
        t = getattr(self, "_active_task", None)
        tb_running = bool(getattr(self.page_toolbox, "running", False))
        if (t is not None and getattr(t, "running", False)) or tb_running:
            ret = QMessageBox.question(
                self, "任务仍在运行",
                "取证 / 导出任务仍在运行。现在退出会中断任务（已写入的数据不会被自动清理）。\n"
                "确定要退出吗？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ret != QMessageBox.Yes:
                event.ignore()
                return
            try:
                if t is not None and getattr(t, "running", False):
                    kill_process_tree(t.proc)
                if tb_running and hasattr(self.page_toolbox, "shutdown"):
                    self.page_toolbox.shutdown()
            except Exception:  # noqa: BLE001
                pass
        else:
            try:
                if hasattr(self.page_toolbox, "shutdown"):
                    self.page_toolbox.shutdown()
            except Exception:  # noqa: BLE001
                pass
        event.accept()


PAGE_ALIASES = {"home": 0, "case": 1, "overview": 2, "chats": 3, "contacts": 4,
                "timeline": 5, "entities": 6, "money": 7, "report": 8, "toolbox": 9,
                "案件": 1, "总览": 2, "聊天": 3, "联系人": 4, "时间线": 5,
                "线索": 6, "资金": 7, "报告": 8, "工具箱": 9}


def run(page: str = "", show_images: bool = False) -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("微信取证分析系统")
    app.setApplicationDisplayName("微信取证分析系统")
    app.setApplicationVersion(tool_version())

    def _excepthook(exc_type, exc_value, exc_tb):
        import traceback
        text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        try:
            log_event("ui_exception", error=text[-6000:])
        except Exception:  # noqa: BLE001
            pass
        try:
            QMessageBox.critical(
                None, "程序遇到问题",
                "操作过程中出现了一个未处理的错误，当前数据不会被删除。\n\n"
                f"{exc_type.__name__}: {exc_value}\n\n"
                "如果问题反复出现，请记录以上报错并重新运行安装程序修复。")
        except Exception:  # noqa: BLE001
            pass

    sys.excepthook = _excepthook
    ico = os.path.join(TOOL_DIR, "app.ico")
    if os.path.isfile(ico):
        app.setWindowIcon(QIcon(ico))
    app.setStyle("Fusion")
    app.setFont(QFont("Microsoft YaHei UI", 10))
    app.setStyleSheet(QSS)
    w = MainWindow(show_images=show_images)
    if page:
        key = PAGE_ALIASES.get((page or "").strip())
        if isinstance(key, int) and 0 <= key < w.nav.topLevelItemCount():
            w.navigate(w.nav.topLevelItem(key).data(0, Qt.UserRole))
    w.show()
    return app.exec()
