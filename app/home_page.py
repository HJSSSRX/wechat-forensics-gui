# -*- coding: utf-8 -*-
"""取证中心（首页）。

给第一次打开软件的人一个明确起点：开始取证 / 检查环境 / 打开已有报告；
已经有分析结果时，则显示最近一次取证的摘要和常用入口。
"""
from __future__ import annotations

import datetime
import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton,
                               QScrollArea, QSizePolicy, QStackedWidget,
                               QVBoxLayout, QWidget)

from . import data as D
from . import icons


def _button(text: str, role: str = "", icon_name: str = "", icon_color: str = "#334155") -> QPushButton:
    b = QPushButton(text)
    if role:
        b.setProperty("role", role)
    b.setCursor(Qt.PointingHandCursor)
    if icon_name:
        b.setIcon(icons.icon(icon_name, icon_color, "#ffffff", 17))
    return b


class HomePage(QWidget):
    start_requested = Signal()
    env_requested = Signal()
    open_existing_requested = Signal()
    navigate_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.report_dir = ""
        self._overview: dict = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setObjectName("homeScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        outer.addWidget(scroll)

        content = QWidget()
        content.setObjectName("homeContent")
        scroll.setWidget(content)
        root = QVBoxLayout(content)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(16)

        # ── Hero ────────────────────────────────────────────────────────────
        hero = QFrame()
        hero.setObjectName("heroCard")
        hero.setMinimumHeight(194)
        hl = QHBoxLayout(hero)
        hl.setContentsMargins(30, 25, 26, 25)
        hl.setSpacing(26)

        left = QVBoxLayout()
        left.setSpacing(8)
        eyebrow = QLabel("LOCAL  FORENSICS  WORKSPACE")
        eyebrow.setObjectName("heroEyebrow")
        left.addWidget(eyebrow)
        title = QLabel("把聊天记录，变成可用的证据。")
        title.setObjectName("heroTitle")
        left.addWidget(title)
        desc = QLabel("微信 / QQ 本地取证工作台 —— 从密钥、快照、解密到分析报告，全过程在本机完成。")
        desc.setObjectName("heroDesc")
        desc.setWordWrap(True)
        left.addWidget(desc)
        left.addSpacing(6)

        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        self.btn_start = _button("开始取证", "heroPrimary", "play", "#1e40af")
        self.btn_start.clicked.connect(self.start_requested.emit)
        buttons.addWidget(self.btn_start)
        self.btn_env = _button("检查本机环境", "heroSecondary")
        self.btn_env.clicked.connect(self.env_requested.emit)
        buttons.addWidget(self.btn_env)
        buttons.addStretch(1)
        left.addLayout(buttons)
        hl.addLayout(left, 1)

        panel = QFrame()
        panel.setObjectName("heroPanel")
        panel.setFixedWidth(300)
        pl = QVBoxLayout(panel)
        pl.setContentsMargins(18, 15, 18, 15)
        pl.setSpacing(10)
        ph = QLabel("为什么可以放心用")
        ph.setObjectName("heroPanelTitle")
        pl.addWidget(ph)
        for num, text in (("01", "本地离线处理，数据不出电脑"),
                          ("02", "先做只读快照，再用快照取证"),
                          ("03", "哈希与审计日志留痕，可复核")):
            row = QHBoxLayout()
            row.setSpacing(9)
            n = QLabel(num)
            n.setObjectName("heroBulletNum")
            n.setFixedWidth(24)
            row.addWidget(n)
            t = QLabel(text)
            t.setObjectName("heroBullet")
            t.setWordWrap(True)
            row.addWidget(t, 1)
            pl.addLayout(row)
        hl.addWidget(panel, 0, Qt.AlignVCenter)
        root.addWidget(hero)

        # ── 三步流程 ────────────────────────────────────────────────────────
        sec = QHBoxLayout()
        sh = QLabel("三步开始")
        sh.setObjectName("homeSection")
        sec.addWidget(sh)
        st = QLabel("如果第一次使用，照这个顺序就可以")
        st.setObjectName("muted")
        sec.addWidget(st)
        sec.addStretch(1)
        root.addLayout(sec)

        steps = QHBoxLayout()
        steps.setSpacing(12)
        steps.addWidget(self._step_card("1", "连接账号", "选择已保存的账号；新账号由程序引导微信重新登录并提取密钥。"), 1)
        steps.addWidget(self._step_card("2", "自动取证", "只读快照与哈希 → 解密数据库 → 归一化分析 → 生成报告。"), 1)
        steps.addWidget(self._step_card("3", "研读证据", "在聊天、时间线、资金流水和敏感线索中检索，并导出报告。"), 1)
        root.addLayout(steps)

        # ── 数据状态区 ──────────────────────────────────────────────────────
        self.stack = QStackedWidget()
        self.stack.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        self.stack.addWidget(self._build_empty_card())
        self.stack.addWidget(self._build_data_card())
        root.addWidget(self.stack)

        # ── 底部合规提示 ────────────────────────────────────────────────────
        foot = QFrame()
        foot.setObjectName("homeNotice")
        fl = QHBoxLayout(foot)
        fl.setContentsMargins(14, 10, 14, 10)
        fl.setSpacing(8)
        ic = QLabel()
        ic.setPixmap(icons.pixmap("shield", "#8b5e12", 18))
        fl.addWidget(ic)
        note = QLabel("仅用于本人设备与本人 / 已获授权账号的合法取证研究。"
                      "解密产物、密钥和报告属于敏感数据，请按证据管理要求保管，用毕及时清理。")
        note.setObjectName("noticeText")
        note.setWordWrap(True)
        fl.addWidget(note, 1)
        root.addWidget(foot)
        root.addStretch(1)

    # ------------------------------------------------------------------ 组件
    def _step_card(self, num: str, title: str, desc: str) -> QFrame:
        card = QFrame()
        card.setObjectName("stepCard")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 13, 16, 13)
        lay.setSpacing(4)
        head = QHBoxLayout()
        head.setSpacing(8)
        n = QLabel(num)
        n.setObjectName("stepNum")
        n.setAlignment(Qt.AlignCenter)
        n.setFixedSize(24, 24)
        head.addWidget(n)
        t = QLabel(title)
        t.setObjectName("stepTitle")
        head.addWidget(t)
        head.addStretch(1)
        lay.addLayout(head)
        d = QLabel(desc)
        d.setObjectName("stepDesc")
        d.setWordWrap(True)
        lay.addWidget(d)
        return card

    def _build_empty_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("emptyCard")
        lay = QHBoxLayout(card)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(18)
        badge = QLabel()
        badge.setObjectName("emptyIcon")
        badge.setAlignment(Qt.AlignCenter)
        badge.setFixedSize(64, 64)
        badge.setPixmap(icons.pixmap("folder", "#2563eb", 30))
        lay.addWidget(badge)

        text = QVBoxLayout()
        text.setSpacing(4)
        self._empty_title = QLabel("还没有分析数据")
        self._empty_title.setObjectName("emptyTitle")
        text.addWidget(self._empty_title)
        self._empty_desc = QLabel("连接已登录的微信账号，或打开之前生成的报告目录。第一次取证大约需要 1–3 分钟。")
        self._empty_desc.setObjectName("emptyDesc")
        self._empty_desc.setWordWrap(True)
        text.addWidget(self._empty_desc)
        lay.addLayout(text, 1)

        btns = QVBoxLayout()
        btns.setSpacing(7)
        b1 = _button("开始第一次取证", "primary", "play", "#ffffff")
        b1.clicked.connect(self.start_requested.emit)
        btns.addWidget(b1)
        b2 = _button("打开已有报告…", "ghost")
        b2.clicked.connect(self.open_existing_requested.emit)
        self.btn_open_existing = b2
        btns.addWidget(b2)
        lay.addLayout(btns)
        return card

    def _build_data_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("dataCard")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(13)

        head = QHBoxLayout()
        ht = QLabel("最近一次分析")
        ht.setObjectName("dataTitle")
        head.addWidget(ht)
        head.addStretch(1)
        self.lbl_when = QLabel("")
        self.lbl_when.setObjectName("muted")
        head.addWidget(self.lbl_when)
        lay.addLayout(head)

        self.lbl_owner = QLabel("")
        self.lbl_owner.setObjectName("dataOwner")
        lay.addWidget(self.lbl_owner)

        stats = QHBoxLayout()
        stats.setSpacing(10)
        self.stat_values: dict[str, QLabel] = {}
        for key, title in (("messages", "消息"), ("contacts", "联系人"),
                           ("sessions", "会话"), ("groups", "群聊")):
            box = QFrame()
            box.setObjectName("statBox")
            bl = QVBoxLayout(box)
            bl.setContentsMargins(14, 10, 14, 10)
            bl.setSpacing(1)
            t = QLabel(title)
            t.setObjectName("statBoxTitle")
            bl.addWidget(t)
            v = QLabel("—")
            v.setObjectName("statBoxValue")
            bl.addWidget(v)
            self.stat_values[key] = v
            stats.addWidget(box, 1)
        lay.addLayout(stats)

        acts = QHBoxLayout()
        acts.setSpacing(8)
        for label, key in (("进入数据总览", "overview"), ("查看聊天记录", "chats"),
                           ("报告与导出", "report"), ("案件工作区", "case")):
            b = _button(label, "ghost")
            b.clicked.connect(lambda _c=False, k=key: self.navigate_requested.emit(k))
            acts.addWidget(b)
        acts.addStretch(1)
        again = _button("重新取证", "primary", "refresh", "#ffffff")
        again.clicked.connect(self.start_requested.emit)
        acts.addWidget(again)
        lay.addLayout(acts)
        return card

    # ------------------------------------------------------------------ 数据
    def load(self, report_dir: str):
        """report_dir 可以为空字符串。不抛异常，坏数据时退回引导状态。"""
        self.report_dir = report_dir or ""
        self._overview = {}
        if not self.report_dir or not os.path.isfile(os.path.join(self.report_dir, "analysis.db")):
            self._empty_title.setText("还没有分析数据")
            self._empty_desc.setText(
                "连接已登录的微信账号，或打开之前生成的报告目录。第一次取证大约需要 1–3 分钟。")
            self.stack.setCurrentIndex(0)
            return
        try:
            ov = D.overview(self.report_dir)
            self._overview = ov
        except Exception as exc:  # noqa: BLE001
            self.stack.setCurrentIndex(0)
            self._empty_title.setText("这份分析结果暂时无法读取")
            self._empty_desc.setText(
                "analysis.db 可能被移动、占用或损坏。可以重新分析，或打开另一份报告。\n"
                f"{type(exc).__name__}: {exc}")
            return
        owner = ov.get("owner") or "未知账号"
        label = ""
        try:
            import accounts
            for a in accounts.list_accounts():
                if a.get("wxid") == owner:
                    label = (a.get("label") or "").strip()
                    break
        except Exception:  # noqa: BLE001
            pass
        self.lbl_owner.setText(f"{label}  ·  {owner}" if label else str(owner))
        for key, lbl in self.stat_values.items():
            value = ov.get(key, 0)
            lbl.setText(f"{value:,}" if isinstance(value, int) else str(value))
        try:
            when = datetime.datetime.fromtimestamp(os.path.getmtime(self.report_dir))
            self.lbl_when.setText("生成于 " + when.strftime("%Y-%m-%d %H:%M"))
        except OSError:
            self.lbl_when.setText("")
        self.stack.setCurrentIndex(1)

    def show_default_empty(self):
        self.stack.setCurrentIndex(0)
