# -*- coding: utf-8 -*-
"""三个页面：数据总览 / 聊天记录 / 报告与导出（PySide6 原生控件）。"""
from __future__ import annotations

import html
import os
import subprocess
import sys
import zipfile

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import (QColor, QDesktopServices, QFont, QIcon, QPainter,
                           QPainterPath, QPen, QPixmap, QTextDocument)
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QCheckBox, QComboBox,
                               QFileDialog, QFrame, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
                               QPushButton, QSplitter, QTabWidget, QTableWidget,
                               QTableWidgetItem, QTextBrowser, QVBoxLayout, QWidget)

from . import data as D
from .media import ImageStore, MediaStore
from .voice import VoiceStore

WXID_PREFIX = __import__("re").compile(r"^wxid_[A-Za-z0-9_\-]+:\s*")

TYPE_NAMES = {
    "1": "文本", "3": "图片", "34": "语音", "43": "视频", "42": "名片", "47": "表情",
    "49": "应用", "10000": "系统", "10002": "系统",
}


def _fmt(n: int) -> str:
    return f"{n:,}"


def setup_columns(table, widths):
    """widths: 数字=固定宽度，None=拉伸占满剩余空间。"""
    hh = table.horizontalHeader()
    hh.setStretchLastSection(False)
    hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    table.setWordWrap(False)
    for i, w in enumerate(widths):
        if w is None:
            hh.setSectionResizeMode(i, QHeaderView.Stretch)
        else:
            hh.setSectionResizeMode(i, QHeaderView.Interactive)
            table.setColumnWidth(i, w)


class StatCard(QFrame):
    def __init__(self, title: str, value: str, hint: str = ""):
        super().__init__()
        self.setObjectName("statCard")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(2)
        t = QLabel(title)
        t.setObjectName("statTitle")
        v = QLabel(value)
        v.setObjectName("statValue")
        lay.addWidget(t)
        lay.addWidget(v)
        if hint:
            h = QLabel(hint)
            h.setObjectName("statHint")
            lay.addWidget(h)


class OverviewPage(QWidget):
    def __init__(self):
        super().__init__()
        self.report_dir = ""
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(14)

        self.cards = QHBoxLayout()
        self.cards.setSpacing(12)
        root.addLayout(self.cards)

        title = QLabel("活跃会话 Top 30（按消息数）")
        title.setObjectName("sectionTitle")
        root.addWidget(title)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["会话 / 联系人", "消息数", "最近时间"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        setup_columns(self.table, [None, 90, 160])
        root.addWidget(self.table, 1)

        self.hint = QLabel("")
        self.hint.setObjectName("muted")
        root.addWidget(self.hint)

    def load(self, report_dir: str):
        self.report_dir = report_dir
        while self.cards.count():
            w = self.cards.takeAt(0).widget()
            if w:
                w.deleteLater()
        ov = D.overview(report_dir)
        self.cards.addWidget(StatCard("消息", _fmt(ov["messages"])))
        self.cards.addWidget(StatCard("联系人", _fmt(ov["contacts"])))
        self.cards.addWidget(StatCard("会话", _fmt(ov["sessions"]), f"群聊 {ov['groups']}"))
        span = f"{ov['first'][:10]} ~ {ov['last'][:10]}" if ov["first"] else "-"
        self.cards.addWidget(StatCard("时间跨度", span.replace(" ~ ", "\n~ ") if span != "-" else "-"))
        self.cards.addWidget(StatCard("账号", ov["owner"]))
        self.cards.addStretch(1)

        self.table.setRowCount(0)
        for row in ov["top"]:
            r = self.table.rowCount()
            self.table.insertRow(r)
            self.table.setItem(r, 0, QTableWidgetItem(row["name"]))
            it = QTableWidgetItem(_fmt(row["count"]))
            it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.table.setItem(r, 1, it)
            self.table.setItem(r, 2, QTableWidgetItem(row["last"]))
        self.hint.setText("数据源：" + report_dir)


class ChatsPage(QWidget):
    def __init__(self):
        super().__init__()
        self.report_dir = ""
        self._wxid_hint = ""
        self.sessions: list[dict] = []

        splitter = QSplitter(Qt.Horizontal)
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(8, 8, 4, 8)
        lv.setSpacing(6)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索会话名…")
        self.search.textChanged.connect(self._filter)
        lv.addWidget(self.search)

        img_bar = QHBoxLayout()
        self.chk_images = QCheckBox("显示图片")
        self.chk_images.setToolTip("勾选后按消息 md5 解密 attach/*.dat 并在气泡里显示图片")
        self.chk_images.stateChanged.connect(self._toggle_images)
        img_bar.addWidget(self.chk_images)
        self.lbl_img = QLabel("")
        self.lbl_img.setObjectName("muted")
        img_bar.addWidget(self.lbl_img, 1)
        self.btn_scan = QPushButton("抓取密钥")
        self.btn_scan.setToolTip("从运行中的微信进程内存里扫描图片密钥\n（需先在微信里打开一张图片）")
        self.btn_scan.clicked.connect(self._scan_keys)
        self.btn_scan.hide()
        img_bar.addWidget(self.btn_scan)
        lv.addLayout(img_bar)
        self.store = ImageStore()
        self.mstore = MediaStore()
        self.vstore = VoiceStore()
        self._scan_proc = None
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["会话 / 联系人", "消息", "最近"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        setup_columns(self.table, [None, 48, 92])
        self.table.itemSelectionChanged.connect(self._on_pick)
        lv.addWidget(self.table, 1)
        splitter.addWidget(left)

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(4, 8, 4, 8)
        rv.setSpacing(6)
        head = QHBoxLayout()
        self.title = QLabel("（选择左侧会话）")
        self.title.setObjectName("sectionTitle")
        head.addWidget(self.title, 1)
        self.search_msg = QLineEdit()
        self.search_msg.setPlaceholderText("在本会话中搜索…")
        self.search_msg.setMaximumWidth(220)
        self.search_msg.returnPressed.connect(self._search_in_session)
        head.addWidget(self.search_msg)
        self.btn_more = QPushButton("加载更早")
        self.btn_more.setToolTip("向上加载更早的消息（大群默认先显示最近 300 条）")
        self.btn_more.clicked.connect(self._load_more)
        self.btn_more.hide()
        head.addWidget(self.btn_more)
        rv.addLayout(head)

        # ── 消息流筛选（对齐网页版 filter chips）
        filt = QHBoxLayout()
        filt.setSpacing(4)
        self._msg_filter = ""      # 消息流筛选键（注意：不能叫 _filter，会覆盖会话搜索方法）
        self._filter_group = QButtonGroup(self)
        self._filter_group.setExclusive(True)
        self._filter_btns: dict[str, QPushButton] = {}
        for key, label in (("", "全部"), ("image", "图片"), ("video", "视频"),
                           ("voice", "语音"), ("file", "文件"), ("money", "资金"),
                           ("link", "链接")):
            b = QPushButton(label)
            b.setCheckable(True)
            b.setChecked(key == "")
            b.setCursor(Qt.PointingHandCursor)
            b.setStyleSheet(
                "QPushButton{border:1px solid #d8dbe0;border-radius:11px;padding:3px 12px;"
                "background:#fff;color:#444;font-size:12px}"
                "QPushButton:checked{background:#e8f6ec;border-color:#7ac58f;color:#0a7a34;"
                "font-weight:600}")
            b.clicked.connect(lambda _c=False, k=key: self._set_filter(k))
            self._filter_group.addButton(b)
            self._filter_btns[key] = b
            filt.addWidget(b)
        filt.addStretch(1)
        rv.addLayout(filt)

        self.view = QTextBrowser()
        self.view.setObjectName("chatView")
        self.view.setOpenExternalLinks(False)
        self.view.setFont(QFont("Microsoft YaHei UI", 10))
        self.view.anchorClicked.connect(self._open_anchor)
        self.view.setOpenLinks(False)
        self.view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self._ctx_menu)
        rv.addWidget(self.view, 1)
        splitter.addWidget(right)

        # ── 右侧面板：图片墙 / 文件 / 视频 / 资金（对齐网页版）
        side = QWidget()
        side.setMinimumWidth(315)
        sv = QVBoxLayout(side)
        sv.setContentsMargins(4, 8, 8, 8)
        sv.setSpacing(6)
        self.side_tabs = QTabWidget()
        # 检索页签：跨会话全文检索
        self.search_box = QWidget()
        sb = QVBoxLayout(self.search_box)
        sb.setContentsMargins(4, 4, 4, 4)
        sb.setSpacing(4)
        row = QHBoxLayout()
        self.le_query = QLineEdit()
        self.le_query.setPlaceholderText("跨会话搜索：关键词 / 手机号 / 卡号…")
        self.le_query.returnPressed.connect(self._do_search)
        self.btn_do_search = QPushButton("检索")
        self.btn_do_search.clicked.connect(self._do_search)
        row.addWidget(self.le_query, 1)
        row.addWidget(self.btn_do_search)
        sb.addLayout(row)
        self.lbl_hits = QLabel("")
        self.lbl_hits.setObjectName("muted")
        sb.addWidget(self.lbl_hits)
        self.lst_hits = QListWidget()
        self.lst_hits.setWordWrap(True)
        self.lst_hits.setTextElideMode(Qt.ElideNone)
        self.lst_hits.itemDoubleClicked.connect(self._on_hit)
        sb.addWidget(self.lst_hits, 1)
        self.side_tabs.addTab(self.search_box, "检索")
        self.lst_images = QListWidget()
        self.lst_files = QListWidget()
        self.lst_videos = QListWidget()
        self.lst_money = QListWidget()
        for w, lbl in ((self.lst_images, "图片"), (self.lst_files, "文件"),
                       (self.lst_videos, "视频"), (self.lst_money, "资金")):
            w.setWordWrap(True)
            self.side_tabs.addTab(w, lbl)
        self.lst_images.itemDoubleClicked.connect(self._side_open)
        self.lst_files.itemDoubleClicked.connect(self._side_open)
        self.lst_videos.itemDoubleClicked.connect(self._side_open)
        sv.addWidget(self.side_tabs, 1)
        splitter.addWidget(side)

        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 3)
        splitter.setStretchFactor(2, 1)
        splitter.setSizes([292, 640, 340])

        self._limit = 300
        self._cur_session = ""
        self._hl = ""
        self._avatar_cache: dict[str, QPixmap] = {}

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(splitter)

    def load(self, report_dir: str):
        self.report_dir = report_dir
        # 报告目录可能被复制/改名；优先使用 analysis.db 的 owner，目录名仅兜底
        self._wxid_hint = (D.report_owner(report_dir) or
                           os.path.basename(report_dir.rstrip("\\/")).rsplit("_", 2)[0])
        self.mstore.init(self._wxid_hint)
        self.vstore.init(report_dir)
        try:
            self._avatars = D.avatars()
        except Exception:  # noqa: BLE001
            self._avatars = {}
        self._avatar_cache.clear()
        self.sessions = D.sessions(report_dir)
        if not self.sessions:
            # 切到一份没有消息的报告时把上一份报告的会话、气泡、检索结果都清掉
            self._fill([], select=False)
            self.search.clear()
            self._cur_session = ""
            self._hl = ""
            self._viewer_items = []
            self._limit = 300
            self.title.setText("（这份报告没有消息会话）")
            self.view.setHtml("<p style='color:#8a93a3;padding:24px'>这份分析报告没有可显示的聊天消息。</p>")
            self.btn_more.hide()
            self.search_msg.clear()
            self._msg_filter = ""
            for k, b in self._filter_btns.items():
                b.setChecked(k == "")
            self._update_filter_counts([])
            self._fill_right([])
            self.lst_hits.clear()
            self.lbl_hits.setText("")
            self.lbl_img.setText("")
            return
        self._fill(self.sessions)
        if self.chk_images.isChecked():
            self._toggle_images()

    def _ctx_menu(self, pos):
        """消息区右键菜单：复制 / 打开图片 / 在文件夹中显示 / 全选。"""
        from urllib.parse import unquote
        from PySide6.QtWidgets import QMenu
        anchor = self.view.anchorAt(pos)
        menu = QMenu(self)
        cur = self.view.textCursor()
        has_sel = cur.hasSelection()
        act_copy = menu.addAction("复制选中文字" if has_sel else "复制全部文字")
        menu.addSeparator()
        path = ""
        if anchor.startswith("wxlocal:"):
            path = unquote(anchor[len("wxlocal:"):])
        elif anchor.startswith("wximg:"):
            try:
                path = self._viewer_items[int(anchor[len("wximg:"):])][1]
            except (ValueError, IndexError):
                path = ""
        act_open = act_show = None
        if path:
            act_open = menu.addAction("用系统看图器打开")
            act_show = menu.addAction("在文件夹中显示")
            menu.addSeparator()
        act_sel = menu.addAction("全选")
        act = menu.exec(self.view.mapToGlobal(pos))
        if act is None:
            return
        if act is act_copy:
            text = cur.selectedText() if has_sel else self.view.toPlainText()
            from PySide6.QtWidgets import QApplication as _QApp
            _QApp.clipboard().setText(text.replace("\u2029", "\n"))
        elif act is act_open and path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))
        elif act is act_show and path:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        elif act is act_sel:
            self.view.selectAll()

    def _open_anchor(self, url):
        s = url.toString()
        if s.startswith("wxvoice:"):
            try:
                lid = int(s[len("wxvoice:"):])
            except ValueError:
                return
            wav = self.vstore.wav_for(lid)
            if not wav:
                QMessageBox.information(self, "提示", "这条语音本地没有缓存，无法还原。")
                return
            try:
                import winsound
                winsound.PlaySound(wav, winsound.SND_FILENAME | winsound.SND_ASYNC)
                self.lbl_img.setText(f"正在播放语音（{self.vstore.duration(lid):.1f} 秒）")
            except Exception as e:  # noqa: BLE001
                QDesktopServices.openUrl(QUrl.fromLocalFile(wav))
                self.lbl_img.setText(f"已用系统播放器打开：{e}")
            return
        if s.startswith("wximg:"):
            try:
                idx = int(s[len("wximg:"):])
            except ValueError:
                return
            items = getattr(self, "_viewer_items", [])
            if not items:
                return
            from .image_viewer import ImageViewer
            dlg = ImageViewer(self)
            start = items[idx][1] if 0 <= idx < len(items) else ""
            dlg.set_images(items, start)
            dlg.exec()
            return
        if s.startswith("wxlocal:"):
            from urllib.parse import unquote
            path = unquote(s[len("wxlocal:"):])
            if os.path.exists(path):
                QDesktopServices.openUrl(QUrl.fromLocalFile(path))
                return
            QMessageBox.information(self, "提示", "文件不存在：\n" + path)
            return
        QDesktopServices.openUrl(url)

    def _fill(self, rows: list[dict], select: bool = True):
        self.table.setRowCount(0)
        for s in rows:
            r = self.table.rowCount()
            self.table.insertRow(r)
            name = s["name"] + ("  [群]" if s["is_group"] else "")
            self.table.setItem(r, 0, QTableWidgetItem(name))
            it = QTableWidgetItem(_fmt(s["count"]))
            it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.table.setItem(r, 1, it)
            # 会话列表较窄：只显示“月-日 时:分”，完整时间放到 tooltip，避免把名称挤没
            last = s["last"] or ""
            short = last[5:] if len(last) >= 16 else last
            last_item = QTableWidgetItem(short)
            last_item.setToolTip(last)
            self.table.setItem(r, 2, last_item)
            self.table.item(r, 0).setData(Qt.UserRole, s["username"])
        if rows and select:
            self.table.selectRow(0)

    def _filter(self, text: str):
        """左侧「搜索会话名」：边输入边过滤（不自动切换会话，避免每敲一下都重渲染）。"""
        q = text.strip().lower()
        rows = [s for s in self.sessions
                if q in s["name"].lower() or q in s["username"].lower()
                or q in (s.get("remark") or "").lower()] if q else self.sessions
        self._fill(rows, select=False)
        if q:
            self.lbl_img.setText("会话筛选「%s」：%d / %d" % (text.strip(), len(rows), len(self.sessions)))
        else:
            self.lbl_img.setText("")

    def _toggle_images(self, _state=None):
        if self.chk_images.isChecked():
            self.lbl_img.setText("正在准备图片解密…")
            self.repaint()
            ok = self.store.init(self._wxid_hint)
            if not ok:
                self.lbl_img.setText((self.store.error or "图片不可用") +
                                     "  → 可点右侧「抓取密钥」（先打开微信里的图片）")
                self.btn_scan.show()
                self.chk_images.setChecked(False)
                return
            self.btn_scan.hide()
            self.lbl_img.setText(f"图片已启用（密钥就绪，{len(self.store.dat_index):,} 个 .dat）")
        else:
            self.lbl_img.setText(self.store.error if self.store.error else "")
        if self.table.selectedItems():
            self._on_pick()

    def _scan_keys(self):
        """调 wechat/scan_image_key.py，从微信进程内存里扫图片密钥。"""
        from PySide6.QtCore import QProcess
        script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              "wechat", "scan_image_key.py")
        py = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "runtime", "python.exe")
        if not os.path.isfile(script):
            QMessageBox.warning(self, "缺失", "找不到 wechat/scan_image_key.py")
            return
        self.btn_scan.setEnabled(False)
        self.lbl_img.setText("正在扫描微信内存…（先打开微信里的任意一张图片）")
        self._scan_proc = QProcess(self)
        self._scan_proc.setProcessChannelMode(QProcess.MergedChannels)
        self._scan_proc.finished.connect(self._scan_done)
        self._scan_proc.start(py, [script, "--out", self.store._keys_file()])

    def _scan_done(self, code, _status=None):
        self.btn_scan.setEnabled(True)
        self.btn_scan.hide()
        if self.store.init(self._wxid_hint):
            self.lbl_img.setText("密钥已抓到，正在显示图片…")
            self.chk_images.setChecked(True)
        else:
            self.lbl_img.setText("扫描未命中：" + (self.store.error or ""))

    def _on_pick(self):
        items = self.table.selectedItems()
        if not items:
            return
        row = items[0].row()
        username = self.table.item(row, 0).data(Qt.UserRole)
        name = self.table.item(row, 0).text()
        self.title.setText(f"{name}    （{username}）")
        self._render(username)

    # ---------- 辅助：头像 / 侧栏 / 分页 ----------
    def _avatar(self, name: str, out: bool, username: str = "") -> QPixmap:
        """优先用 head_image 库里的真实头像（圆形裁剪），否则退回首字彩色圆。"""
        key = ("o:" if out else "i:") + (username or name or "?")
        if key in self._avatar_cache:
            return self._avatar_cache[key]
        size = 36
        raw = getattr(self, "_avatars", {}).get(username or "")
        if raw:
            src = QPixmap()
            if src.loadFromData(raw) and not src.isNull():
                src = src.scaled(size, size, Qt.KeepAspectRatioByExpanding,
                                 Qt.SmoothTransformation)
                x0 = max(0, (src.width() - size) // 2)
                y0 = max(0, (src.height() - size) // 2)
                src = src.copy(x0, y0, size, size)
                pm = QPixmap(size, size)
                pm.fill(Qt.transparent)
                pp = QPainter(pm)
                pp.setRenderHint(QPainter.Antialiasing, True)
                path = QPainterPath()
                path.addEllipse(0, 0, size, size)
                pp.setClipPath(path)
                pp.drawPixmap(0, 0, src)
                pp.end()
                self._avatar_cache[key] = pm
                return pm
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        pal = ["#5b8def", "#e2694a", "#3aa76d", "#8b6ad9", "#c9a227", "#2f9fb5"]
        color = QColor(pal[abs(hash(name or "?")) % len(pal)])
        p.setBrush(color)
        p.setPen(Qt.NoPen)
        p.drawEllipse(0, 0, size, size)
        p.setPen(QPen(QColor("#ffffff")))
        f = QFont("Microsoft YaHei UI", 12)
        f.setBold(True)
        p.setFont(f)
        ch = (name or "?")[:1]
        p.drawText(pm.rect(), Qt.AlignCenter, ch)
        p.end()
        self._avatar_cache[key] = pm
        return pm

    def _search_in_session(self):
        """会话内检索：高亮命中并把视图跳到第一条命中。"""
        key = self.search_msg.text().strip()
        self._hl = key
        if not self._cur_session:
            return
        self._limit = max(self._limit, 800)
        self._render(self._cur_session)
        if not key:
            self.lbl_img.setText("")
            return
        from PySide6.QtGui import QTextDocument
        doc = self.view.document()
        # 统计命中数（Qt 的 find 每次从指定位置向后找）
        n, pos = 0, 0
        first = None
        while True:
            c = doc.find(key, pos, QTextDocument.FindFlags())
            if c.isNull():
                break
            n += 1
            if first is None:
                first = c.selectionStart()
            pos = c.selectionEnd()
            if n > 500:
                break
        if n == 0:
            self.lbl_img.setText("本会话未找到：%s（可在右侧「检索」里跨会话搜）" % key)
            return
        cur = self.view.textCursor()
        cur.setPosition(first)
        self.view.setTextCursor(cur)
        self.view.ensureCursorVisible()
        # 命中可能刚好在顶部，ensureCursorVisible 不会滚，手动挪一点让它可见于视野中部
        sb = self.view.verticalScrollBar()
        sb.setValue(max(0, sb.value() - 120))
        self.lbl_img.setText("会话内命中 %d 处，已定位第 1 处：%s" % (n, key))

    @staticmethod
    def _match_filter(m: dict, key: str) -> bool:
        t, sub = str(m.get("type")), str(m.get("subtype") or "")
        if not key:
            return True
        if key == "image":
            return t == "3"
        if key == "video":
            return t == "43"
        if key == "voice":
            return t == "34"
        if key == "file":
            return t == "49" and sub == "6"
        if key == "money":
            return t == "49" and sub in ("2000", "2001", "2003")
        if key == "link":
            return t == "49" and sub in ("5", "8", "33", "36", "51")
        return True

    def _set_filter(self, key: str):
        self._msg_filter = key
        for k, b in self._filter_btns.items():
            b.setChecked(k == key)
        if self._cur_session:
            self._render(self._cur_session)

    def _update_filter_counts(self, msgs: list[dict]):
        labels = {"": "全部", "image": "图片", "video": "视频", "voice": "语音",
                  "file": "文件", "money": "资金", "link": "链接"}
        for key, label in labels.items():
            n = len(msgs) if key == "" else sum(1 for m in msgs if self._match_filter(m, key))
            b = self._filter_btns.get(key)
            if b is not None:
                b.setText((label + " " + str(n)) if key else ("全部 " + str(n)))


    def _do_search(self):
        q = self.le_query.text().strip()
        if not q:
            return
        self.side_tabs.setCurrentWidget(self.search_box)
        self.lst_hits.clear()
        try:
            hits = D.search_messages(self.report_dir, q, limit=500)
        except Exception as e:  # noqa: BLE001
            self.lbl_hits.setText("检索失败：" + str(e))
            return
        for h in hits:
            snippet = (h["text"] or "").replace("\n", " ")
            if len(snippet) > 70:
                snippet = snippet[:70] + "…"
            it = QListWidgetItem(h["session_name"] + "　" + h["time"]
                                 + ("　" + h["who"] if h["who"] else "")
                                 + "\n" + snippet)
            it.setData(Qt.UserRole, (h["session"], h["local_id"], h["time"]))
            self.lst_hits.addItem(it)
        self.lbl_hits.setText(f"命中 {len(hits)} 条（双击跳转到该消息）")

    def _on_hit(self, item):
        data = item.data(Qt.UserRole)
        if not data:
            return
        session, local_id, _t = data
        # 选中左侧会话
        for r in range(self.table.rowCount()):
            if self.table.item(r, 0).data(Qt.UserRole) == session:
                self.table.selectRow(r)
                break
        self._limit = max(self._limit, 1500)
        self._render(session)
        from PySide6.QtCore import QTimer
        QTimer.singleShot(80, lambda: self._scroll_to(local_id, _t))

    def _scroll_to(self, local_id, stamp: str = ""):
        """先试锚点，再退回「按时间戳文本查找」定位。"""
        try:
            self.view.scrollToAnchor("m" + str(local_id))
        except Exception:  # noqa: BLE001
            pass
        cur = self.view.textCursor()
        cur.setPosition(cur.position())
        if stamp:
            from PySide6.QtGui import QTextDocument
            found = self.view.document().find(stamp, 0, QTextDocument.FindFlags())
            if not found.isNull():
                c2 = self.view.textCursor()
                c2.setPosition(found.selectionStart())
                self.view.setTextCursor(c2)
                self.view.ensureCursorVisible()
                # 再往上挪一点，让命中内容出现在视野中部
                sb = self.view.verticalScrollBar()
                sb.setValue(max(0, sb.value() - 120))

    def _load_more(self):
        self._limit += 300
        if self._cur_session:
            self._render(self._cur_session)

    def _fill_right(self, msgs: list[dict]):
        """右侧面板：本会话的图片 / 文件 / 视频 / 资金。"""
        for w in (self.lst_images, self.lst_files, self.lst_videos, self.lst_money):
            w.clear()
        for m in msgs:
            t, sub = m.get("type"), str(m.get("subtype") or "")
            item = None
            if t == 3 and m.get("md5") and self.chk_images.isChecked() and self.store.ready:
                path = self.store.image_path(m["md5"])
                if path:
                    item = QListWidgetItem(f"{m['time']}　{m.get('who') or ''}")
                    item.setData(Qt.UserRole, path)
                    item.setIcon(QIcon(path))
                    self.lst_images.addItem(item)
            elif t == 49 and sub == "6" and m.get("media_name"):
                fp = self.mstore.file_path(m["media_name"])
                item = QListWidgetItem(f"{m.get('media_name')}　{m['time']}")
                item.setData(Qt.UserRole, fp or "")
                self.lst_files.addItem(item)
            elif t == 43 and m.get("md5"):
                vp = self.mstore.video_path(m["md5"])
                item = QListWidgetItem(f"{m['time']}　{m.get('who') or ''}")
                item.setData(Qt.UserRole, vp or "")
                self.lst_videos.addItem(item)
            elif t == 49 and sub in ("2000", "2001", "2003"):
                txt = WXID_PREFIX.sub("", m.get("text") or "", count=1)
                kind_name = {"2000": "转账", "2001": "红包", "2003": "群收款"}[sub]
                if sub == "2001" and "群收款" in (m.get("text") or ""):
                    kind_name = "群收款"
                head = ("💰 " if kind_name == "转账" else "🧧 ") + kind_name
                self.lst_money.addItem(head + "　" + m["time"] + "\n" + txt[:60])
        self.side_tabs.setTabText(1, f"图片 {self.lst_images.count()}")
        self.side_tabs.setTabText(2, f"文件 {self.lst_files.count()}")
        self.side_tabs.setTabText(3, f"视频 {self.lst_videos.count()}")
        self.side_tabs.setTabText(4, f"资金 {self.lst_money.count()}")

    def _side_open(self, item):
        from urllib.parse import unquote
        path = item.data(Qt.UserRole)
        if not path or not os.path.isfile(path):
            return
        if item.listWidget() is self.lst_images:
            from .image_viewer import ImageViewer
            dlg = ImageViewer(self)
            dlg.set_images([(os.path.basename(path), path)], path)
            dlg.exec()
            return
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _render(self, username: str):
        try:
            self._render_inner(username)
        except Exception as e:  # noqa: BLE001
            self.view.setHtml("<p style='color:#b3261e'>渲染失败："
                              + html.escape(f"{type(e).__name__}: {e}") + "</p>")

    def _bubble_body(self, m: dict, resources: list, show_img: bool) -> str:
        """按类型生成气泡内容（对齐网页版 chat.js 的 bubbleBody）。"""
        from urllib.parse import quote as _q
        t = str(m.get("type"))
        sub = str(m.get("subtype") or "")
        raw = WXID_PREFIX.sub("", m.get("text") or "", count=1)
        plain = html.escape(raw).replace("\n", "<br>")

        def hl(s: str) -> str:
            if not self._hl or self._hl.lower() not in raw.lower():
                return s
            # Qt 富文本不支持 <mark>，用带底色的 span 才能看见高亮
            marked = ("<span style='background-color:#ffe58a;color:#000'>"
                      + html.escape(self._hl) + "</span>")
            return s.replace(html.escape(self._hl), marked)

        if t == "3":
            if show_img and m.get("md5"):
                path = self.store.image_path(m["md5"])
                pm = QPixmap(path) if path else None
                if pm is not None and not pm.isNull():
                    if pm.width() > 320:
                        pm = pm.scaledToWidth(320, Qt.SmoothTransformation)
                    url = QUrl("wximg:" + str(abs(hash(path))))
                    resources.append((url, pm))
                    hint = ""
                    if path and "_t." in os.path.basename(path):
                        hint = "<span style='color:#9aa;font-size:10px'>（缩略图）</span>"
                    idx = len(self._viewer_items)
                    self._viewer_items.append((m["time"] + " · " + (m.get("who") or ""), path or ""))
                    return ("<a href='wximg:" + str(idx) + "'><img src='" + url.toString() + "' /></a>" + hint)
            return "<span style='color:#999'>[图片]</span>"
        if t == "34":
            lid = m.get("local_id")
            if lid and self.vstore.ready:
                dur = ""
                if self.vstore.wav_for(lid):
                    d = self.vstore.duration(lid)
                    dur = "（%.1f 秒）" % d if d else ""
                return ("<a href='wxvoice:" + str(lid) + "'>▶ 播放语音</a>"
                        "<span style='color:#9aa;font-size:11px'>" + dur + "</span>")
            return "<span style='color:#999'>[语音]</span>"
        if t == "43":
            out = []
            if m.get("md5"):
                thumb = self.mstore.video_thumb(m["md5"])
                if thumb and os.path.isfile(thumb):
                    pm = QPixmap(thumb)
                    if not pm.isNull():
                        if pm.width() > 220:
                            pm = pm.scaledToWidth(220, Qt.SmoothTransformation)
                        u = QUrl("wxthumb:" + str(abs(hash(thumb))))
                        resources.append((u, pm))
                        out.append("<img src='" + u.toString() + "' />")
                vp = self.mstore.video_path(m["md5"])
                if vp:
                    out.append("<a href='wxlocal:" + _q(vp) + "'>▶ 播放视频</a>"
                               "<span style='color:#9aa;font-size:11px'> "
                               + ("%.1f MB" % (os.path.getsize(vp) / 1024 / 1024)) + "</span>")
            return "<br>".join(out) if out else "[视频]"
        if t == "49":
            if sub == "6":
                name = m.get("media_name") or ""
                fp = self.mstore.file_path(name) if name else None
                if fp:
                    return ("📎 <a href='wxlocal:" + _q(fp) + "'>" + html.escape(name) + "</a>"
                            "<span style='color:#9aa;font-size:11px'> "
                            + ("%.1f MB" % (os.path.getsize(fp) / 1024 / 1024)) + "</span>")
                return "📎 " + html.escape(name or "[文件]")
            if sub in ("2000", "2001", "2003"):
                import re as _re
                kind_name = {"2000": "转账", "2001": "红包", "2003": "群收款"}[sub]
                if sub == "2001" and "群收款" in raw:
                    kind_name = "群收款"
                head = ("💰 " if kind_name == "转账" else "🧧 ") + kind_name
                amt = _re.search(r"([0-9][0-9,]*\.?[0-9]*)\s*元", raw)
                body_line = ""
                for seg in raw.replace("\n", " ").split("｜"):
                    seg = seg.strip()
                    if seg and not seg.startswith("http"):
                        body_line = seg
                        break
                out = "<b>" + head + "</b>"
                if amt:
                    out += ("　<span style='font-size:15px;color:#0a0'>¥"
                            + amt.group(1) + "</span>")
                if body_line and not amt:
                    out += ("<br><span style='font-size:12px;color:#666'>"
                            + html.escape(body_line[:60]) + "</span>")
                return out
            if sub in ("5", "8", "33", "36", "51"):
                first = (raw.split("\n")[0] or "[链接]").strip()
                return "🔗 " + html.escape(first[:80])
            if sub == "19":
                return "📦 [合并转发]"
            return hl(plain) if plain else "<span style='color:#999'>[应用消息]</span>"
        labels = {"37": "[好友验证]", "47": "[动画表情]", "48": "[位置]",
                  "42": "[名片]", "50": "[通话]", "62": "[状态]", "10000": "", "10002": ""}
        if t in labels:
            return "<span style='color:#666'>" + labels[t] + "</span>"
        if not plain:
            return "<span style='color:#999'>[" + TYPE_NAMES.get(t, "附件") + "]</span>"
        return hl(plain)

    def _render_inner(self, username: str):
        self._cur_session = username
        msgs = D.messages(self.report_dir, username, limit=self._limit)
        if not msgs:
            self.view.setHtml("<p style='color:#888'>这个会话没有可显示的消息。</p>")
            self.btn_more.hide()
            return
        self._update_filter_counts(msgs)
        shown = ([m for m in msgs if self._match_filter(m, self._msg_filter)]
                 if self._msg_filter else msgs)
        self.btn_more.setVisible(len(msgs) >= self._limit)
        self._viewer_items: list[tuple[str, str]] = []
        parts = ["<div style='font-family:Microsoft YaHei UI;font-size:13px'>"]
        resources = []
        show_img = bool(self.chk_images.isChecked() and self.store.ready)
        last_day = ""
        for m in shown:
            day = m["time"][:10]
            if day and day != last_day:
                last_day = day
                parts.append("<div style='text-align:center;color:#9aa;margin:14px 0 8px;"
                             "font-size:12px'>" + day + "</div>")
            t = str(m.get("type"))
            if t in ("10000", "10002"):
                stext = WXID_PREFIX.sub("", m.get("text") or "", count=1).replace("\n", " ")
                if stext.startswith("<"):
                    stext = "[系统消息]"
                parts.append("<div style='text-align:center;color:#999;font-size:12px;margin:6px 0'>"
                             + html.escape(stext[:120]) + "</div>")
                continue
            body = self._bubble_body(m, resources, show_img)
            anchor = ("<a name='m" + str(m.get("local_id") or "") + "'></a>")
            body = anchor + body
            av = self._avatar(m.get("who") or ("我" if m["out"] else "?"), m["out"],
                              m.get("sender") or "")
            au = QUrl("wxav:" + str(abs(hash((m.get("who") or "") + str(m["out"])))))
            resources.append((au, av))
            avimg = "<img src='" + au.toString() + "' width='36' height='36' />"
            # 昵称与时间放气泡上方（与主流 IM 一致）；日期分隔线已单独显示，这里只留时分
            hhmm = m["time"][11:16] if len(m["time"]) >= 16 else m["time"]
            stamp = "<span style='color:#9aa;font-size:11px'>" + html.escape(hhmm) + "</span>"
            if m["out"]:
                head = "<div align='right' style='margin:0 2px 3px 0'>" + stamp + "</div>"
                parts.append(
                    "<table width='100%' cellspacing='0' cellpadding='0' style='margin-bottom:10px'><tr>"
                    "<td width='12%'></td><td align='right'>" + head +
                    "<table cellspacing='0' cellpadding='6'><tr><td bgcolor='#95ec69'>"
                    + body + "</td></tr></table>"
                    "</td>"
                    "<td width='44' align='left' valign='top'>" + avimg + "</td></tr></table>")
            else:
                who = ""
                if m.get("who") and m.get("who") != "我":
                    who = ("<span style='color:#4a8;font-size:11px'>"
                           + html.escape(m["who"]) + "</span>&nbsp;&nbsp;")
                head = "<div style='margin:0 0 3px 2px'>" + who + stamp + "</div>"
                parts.append(
                    "<table width='100%' cellspacing='0' cellpadding='0' style='margin-bottom:10px'><tr>"
                    "<td width='44' align='left' valign='top'>" + avimg + "</td>"
                    "<td align='left'>" + head +
                    "<table cellspacing='0' cellpadding='6'><tr><td bgcolor='#ffffff'>"
                    + body + "</td></tr></table>"
                    "</td><td width='12%'></td></tr></table>")
        parts.append("</div>")
        doc = self.view.document()
        for url, pm in resources:
            doc.addResource(QTextDocument.ImageResource, url, pm)
        self.view.setHtml("".join(parts))
        self._fill_right(msgs)
        # 布局完成后再滚到底，否则 maximum() 还是旧值
        from PySide6.QtCore import QTimer
        sb = self.view.verticalScrollBar()
        if self._limit <= 300:
            QTimer.singleShot(0, lambda: sb.setValue(sb.maximum()))


class ReportPage(QWidget):
    def __init__(self):
        super().__init__()
        self.report_dir = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(8)

        bar = QHBoxLayout()
        self.btn_open = QPushButton("打开报告目录")
        self.btn_open.clicked.connect(self._open_dir)
        self.btn_zip = QPushButton("导出报告 ZIP")
        self.btn_zip.clicked.connect(self._export_zip)
        self.btn_export = QPushButton("导出报告…")
        self.btn_export.setToolTip("选择格式（Word / PDF）与范围（当前账号 / 案件汇总）")
        self.btn_export.clicked.connect(self._export_report)
        self.btn_manifest = QPushButton("生成证据清单")
        self.btn_manifest.setToolTip("对解密数据库与导出产物计算 SHA256，生成可核对的 CSV 清单")
        self.btn_manifest.clicked.connect(self._make_manifest)
        bar.addWidget(self.btn_open)
        bar.addWidget(self.btn_zip)
        bar.addWidget(self.btn_export)
        bar.addWidget(self.btn_manifest)
        bar.addStretch(1)
        lay.addLayout(bar)

        self.view = QTextBrowser()
        self.view.setFont(QFont("Microsoft YaHei UI", 10))
        lay.addWidget(self.view, 1)

    def load(self, report_dir: str):
        self.report_dir = report_dir
        md = os.path.join(report_dir, "report.md")
        if os.path.isfile(md):
            with open(md, encoding="utf-8") as f:
                self.view.setMarkdown(f.read())
        else:
            self.view.setPlainText("没有 report.md。")

    def _open_dir(self):
        if self.report_dir and os.path.isdir(self.report_dir):
            os.startfile(self.report_dir)

    def _export_report(self):
        """统一导出入口：Word / PDF × 当前账号 / 案件汇总。"""
        from PySide6.QtWidgets import QInputDialog
        from . import case as C
        from . import report_doc, report_pdf

        fmt, ok = QInputDialog.getItem(self, "导出报告", "格式：", ["Word (.docx)", "PDF"], 0, False)
        if not ok:
            return
        scope_opts = ["当前账号"]
        names = C.list_cases()
        if names:
            scope_opts.append("案件汇总")
        scope, ok2 = QInputDialog.getItem(self, "导出范围", "范围：", scope_opts, 0, False)
        if not ok2:
            return

        is_pdf = fmt.startswith("PDF")
        ext = ".pdf" if is_pdf else ".docx"
        filt = "PDF (*.pdf)" if is_pdf else "Word 文档 (*.docx)"
        base_dir = os.path.dirname(self.report_dir) if self.report_dir else os.getcwd()

        if scope == "当前账号":
            if not self.report_dir:
                QMessageBox.information(self, "提示", "还没有分析结果。")
                return
            default = os.path.join(base_dir, os.path.basename(self.report_dir) + "_取证报告" + ext)
            path, _ = QFileDialog.getSaveFileName(self, "导出当前账号报告", default, filt)
            if not path:
                return
            try:
                if is_pdf:
                    report_pdf.build_account_pdf(self.report_dir, path)
                else:
                    report_doc.build_account_docx(self.report_dir, path)
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, "导出失败", f"{type(e).__name__}: {e}")
                return
        else:
            name, ok3 = QInputDialog.getItem(self, "选择案件", "导出哪个案件的汇总报告：", names, 0, False)
            if not ok3 or not name:
                return
            default = os.path.join(base_dir, f"{name}_案件取证报告" + ext)
            path, _ = QFileDialog.getSaveFileName(self, "导出案件汇总报告", default, filt)
            if not path:
                return
            try:
                if is_pdf:
                    report_pdf.build_case_pdf(name, path)
                else:
                    report_doc.build_case_docx(name, path)
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, "导出失败", f"{type(e).__name__}: {e}")
                return
        QMessageBox.information(self, "完成", f"已生成：\n{path}")

    def _export_word_account(self):
        if not self.report_dir:
            QMessageBox.information(self, "提示", "还没有分析结果。")
            return
        from . import report_doc
        default = os.path.join(os.path.dirname(self.report_dir),
                               os.path.basename(self.report_dir) + "_取证报告.docx")
        path, _ = QFileDialog.getSaveFileName(self, "导出 Word 取证报告", default,
                                              "Word 文档 (*.docx)")
        if not path:
            return
        try:
            report_doc.build_account_docx(self.report_dir, path)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "导出失败", f"{type(e).__name__}: {e}")
            return
        QMessageBox.information(self, "完成", f"已生成：\n{path}")
        if os.path.isfile(path):
            os.startfile(os.path.dirname(path))

    def _export_word_case(self):
        from . import case as C
        from . import report_doc
        names = C.list_cases()
        if not names:
            QMessageBox.information(self, "提示", "还没有案件。请到「案件工作区」新建。")
            return
        from PySide6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getItem(self, "选择案件", "导出哪个案件的汇总报告：", names, 0, False)
        if not ok or not name:
            return
        default = os.path.join(os.path.dirname(self.report_dir), f"{name}_案件取证报告.docx")
        path, _ = QFileDialog.getSaveFileName(self, "导出案件汇总报告", default,
                                              "Word 文档 (*.docx)")
        if not path:
            return
        try:
            report_doc.build_case_docx(name, path)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "导出失败", f"{type(e).__name__}: {e}")
            return
        QMessageBox.information(self, "完成", f"已生成：\n{path}")

    def _make_manifest(self):
        """生成证据清单 CSV（含每个文件的 SHA256），放进报告目录并打开。"""
        from .audit import write_manifest
        target_dir = self.report_dir or os.path.join(
            D.TOOL_DIR, "reports", "证据清单_" + __import__("time").strftime("%Y%m%d_%H%M%S"))
        csv_path = os.path.join(target_dir, "证据清单.csv")
        try:
            stat = write_manifest(csv_path)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "生成失败", f"{type(e).__name__}: {e}")
            return
        size_mb = stat["total_bytes"] / 1024 / 1024
        QMessageBox.information(
            self, "证据清单已生成",
            "共 %d 个文件，合计 %.1f MB\n\n%s\n\n已记录到操作日志 audit/ 目录。"
            % (stat["count"], size_mb, csv_path))
        try:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(csv_path)])
        except Exception:  # noqa: BLE001
            pass

    def _export_zip(self):
        if not self.report_dir:
            return
        default = os.path.join(os.path.dirname(self.report_dir),
                               os.path.basename(self.report_dir) + ".zip")
        path, _ = QFileDialog.getSaveFileName(self, "导出整案", default, "ZIP (*.zip)")
        if not path:
            return
        try:
            with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
                for root, _dirs, files in os.walk(self.report_dir):
                    for name in files:
                        p = os.path.join(root, name)
                        z.write(p, os.path.relpath(p, self.report_dir))
            QMessageBox.information(self, "完成", f"已导出：\n{path}")
        except OSError as e:
            QMessageBox.warning(self, "导出失败", str(e))

class ContactsPage(QWidget):
    def __init__(self):
        super().__init__()
        self.report_dir = ""
        self.rows: list[dict] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(8)
        top = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索名称 / 微信号 / 备注…")
        self.search.textChanged.connect(self._filter)
        top.addWidget(self.search, 1)
        self.count_lbl = QLabel("")
        self.count_lbl.setObjectName("muted")
        top.addWidget(self.count_lbl)
        lay.addLayout(top)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["名称 / 备注", "微信号", "类型", "消息数", "最近联系"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        setup_columns(self.table, [None, 210, 70, 80, 140])
        lay.addWidget(self.table, 1)

    def load(self, report_dir: str):
        self.report_dir = report_dir
        self.rows = D.contacts(report_dir)
        self._filter(self.search.text())

    def _filter(self, q: str = ""):
        q = (q or "").strip().lower()
        rows = [r for r in self.rows
                if not q or q in r["name"].lower() or q in r["username"].lower()
                or q in r["alias"].lower()] if q else self.rows
        self.table.setRowCount(0)
        for r in rows:
            i = self.table.rowCount()
            self.table.insertRow(i)
            self.table.setItem(i, 0, QTableWidgetItem(r["name"]))
            self.table.setItem(i, 1, QTableWidgetItem(r["alias"] or r["username"]))
            self.table.setItem(i, 2, QTableWidgetItem(r["kind"]))
            it = QTableWidgetItem(_fmt(r["count"]) if r["count"] else "")
            it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.table.setItem(i, 3, it)
            self.table.setItem(i, 4, QTableWidgetItem(r["last"]))
        self.count_lbl.setText(f"显示 {len(rows):,} / 共 {len(self.rows):,}")


class EntitiesPage(QWidget):
    def __init__(self):
        super().__init__()
        self.report_dir = ""
        self.data: dict = {}
        self.items: list[dict] = []
        self.shown: list[dict] = []
        self.sort_col = ""
        self.sort_desc = True

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(8)

        top = QHBoxLayout()
        top.addWidget(QLabel("类型"))
        self.cmb = QComboBox()
        self.cmb.setMinimumWidth(150)
        self.cmb.currentIndexChanged.connect(lambda _i: self._filter())
        top.addWidget(self.cmb)
        top.addSpacing(10)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索号码 / 地址 / 发送者…")
        self.search.textChanged.connect(lambda _t: self._filter())
        top.addWidget(self.search, 1)
        self.count_lbl = QLabel("")
        self.count_lbl.setObjectName("muted")
        top.addWidget(self.count_lbl)
        btn_csv = QPushButton("导出 CSV")
        btn_csv.clicked.connect(self._export_csv)
        top.addWidget(btn_csv)
        lay.addLayout(top)

        split = QSplitter(Qt.Vertical)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["类型", "值", "次数", "时间范围", "主要发送者"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        setup_columns(self.table, [90, None, 60, 300, 150])
        self.table.itemSelectionChanged.connect(self._show_detail)
        split.addWidget(self.table)

        self.detail = QTextBrowser()
        self.detail.setFont(QFont("Consolas", 10))
        split.addWidget(self.detail)
        split.setSizes([520, 180])
        lay.addWidget(split, 1)

    def load(self, report_dir: str):
        self.report_dir = report_dir
        self.data = D.ensure_entities(report_dir)
        self.items = self.data.get("items", [])
        self.cmb.blockSignals(True)
        self.cmb.clear()
        self.cmb.addItem("全部", "")
        for k in self.data.get("by_kind", []):
            self.cmb.addItem(f"{k['label']} ({k['count']})", k["kind"])
        self.cmb.blockSignals(False)
        self._filter()

    def _filter(self):
        want = self.cmb.currentData() if self.cmb.count() else ""
        q = self.search.text().strip().lower()
        rows = []
        for it in self.items:
            if want and it.get("kind") != want:
                continue
            if q:
                hay = " ".join([it.get("value", ""), it.get("kind_label", ""),
                                " ".join(n for n, _ in it.get("senders", [])),
                                " ".join(n for n, _ in it.get("sessions", []))]).lower()
                if q not in hay:
                    continue
            rows.append(it)
        self.shown = rows
        self.table.setRowCount(0)
        for it in rows:
            i = self.table.rowCount()
            self.table.insertRow(i)
            self.table.setItem(i, 0, QTableWidgetItem(it.get("kind_label", "")))
            self.table.setItem(i, 1, QTableWidgetItem(it.get("value", "")))
            c = QTableWidgetItem(_fmt(it.get("count", 0)))
            c.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.table.setItem(i, 2, c)
            span = f'{it.get("first_time") or "-"} ~ {it.get("last_time") or "-"}'
            self.table.setItem(i, 3, QTableWidgetItem(span))
            self.table.setItem(i, 4, QTableWidgetItem(
                "、".join(n for n, _ in it.get("senders", [])[:3])))
        self.count_lbl.setText(f"显示 {len(rows):,} / 共 {len(self.items):,} 个实体")

    def _show_detail(self):
        sel = self.table.selectedItems()
        if not sel:
            return
        row = sel[0].row()
        if row >= len(self.shown):
            return
        it = self.shown[row]
        lines = [f"{it.get('kind_label','')}  {it.get('value','')}",
                 f"出现 {it.get('count', 0):,} 次   "
                 f"{it.get('first_time') or '-'} ~ {it.get('last_time') or '-'}", ""]
        for ex in it.get("examples", []):
            lines.append(f"[{ex.get('time') or '-'}] {ex.get('who') or '-'} @ {ex.get('session') or '-'}")
            lines.append("   " + (ex.get("text") or "").replace("\n", " "))
            lines.append("")
        self.detail.setPlainText("\n".join(lines))

    def _export_csv(self):
        if not self.shown:
            QMessageBox.information(self, "提示", "当前没有可导出的行。")
            return
        import csv
        path, _ = QFileDialog.getSaveFileName(self, "导出线索表", "entities_filtered.csv", "CSV (*.csv)")
        if not path:
            return
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(["类型", "值", "出现次数", "首次出现", "最后出现", "主要发送者", "主要会话"])
            for it in self.shown:
                w.writerow([it.get("kind_label", ""), it.get("value", ""), it.get("count", 0),
                            it.get("first_time") or "", it.get("last_time") or "",
                            " / ".join(n for n, _ in it.get("senders", [])[:3]),
                            " / ".join(n for n, _ in it.get("sessions", [])[:2])])
        QMessageBox.information(self, "完成", f"已导出 {len(self.shown):,} 行：\n{path}")


class MoneyPage(QWidget):
    def __init__(self):
        super().__init__()
        self.report_dir = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 12)
        lay.setSpacing(12)
        self.cards = QHBoxLayout()
        self.cards.setSpacing(12)
        lay.addLayout(self.cards)

        title = QLabel("转账流水")
        title.setObjectName("sectionTitle")
        lay.addWidget(title)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["时间", "类型", "方向", "金额", "对手方", "单号", "备注"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        setup_columns(self.table, [145, 70, 45, 95, None, 170, 160])
        lay.addWidget(self.table, 1)

    def load(self, report_dir: str):
        self.report_dir = report_dir
        d = D.transfers(report_dir)
        items = d["items"]
        while self.cards.count():
            w = self.cards.takeAt(0).widget()
            if w:
                w.deleteLater()
        recv = sum(float(x.get("amount") or 0) for x in items if x.get("direction") == "收")
        send = sum(float(x.get("amount") or 0) for x in items if x.get("direction") == "发")
        groups = [x for x in items if (x.get("kind") or "") == "群收款"]
        self.cards.addWidget(StatCard("转账笔数", _fmt(len(items))))
        self.cards.addWidget(StatCard("其中群收款", _fmt(len(groups))))
        self.cards.addWidget(StatCard("我收", f"¥{recv:,.2f}"))
        self.cards.addWidget(StatCard("我发", f"¥{send:,.2f}"))
        self.cards.addWidget(StatCard("净额", f"¥{recv - send:,.2f}"))
        self.cards.addStretch(1)

        self.table.setRowCount(0)
        for x in sorted(items, key=lambda y: -(y.get("time") or 0)):
            i = self.table.rowCount()
            self.table.insertRow(i)
            ts = x.get("time")
            when = ""
            if ts:
                import datetime as _dt
                try:
                    when = _dt.datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")
                except (ValueError, OSError, OverflowError):
                    when = ""
            kind = x.get("kind") or "转账"
            self.table.setItem(i, 0, QTableWidgetItem(when))
            kitem = QTableWidgetItem(kind)
            if kind == "群收款":
                kitem.setForeground(QColor("#0a8f4d"))
            self.table.setItem(i, 1, kitem)
            self.table.setItem(i, 2, QTableWidgetItem(x.get("direction") or ""))
            amt = QTableWidgetItem(f'{float(x.get("amount") or 0):,.2f}')
            amt.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.table.setItem(i, 3, amt)
            self.table.setItem(i, 4, QTableWidgetItem(x.get("counterparty") or x.get("counterparty_wxid") or ""))
            self.table.setItem(i, 5, QTableWidgetItem(x.get("txn_id") or ""))
            self.table.setItem(i, 6, QTableWidgetItem(x.get("memo") or ""))

class TimelinePage(QWidget):
    """时间线：左侧按天列表，右侧当天事件；顶部可跨全部事件搜索。"""

    def __init__(self):
        super().__init__()
        self.report_dir = ""
        self.days: list[dict] = []
        self.by_day: dict[str, list[dict]] = {}
        self.all_events: list[dict] = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(8)

        top = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("跨全部事件搜索（内容 / 会话 / 发送者），回车执行…")
        self.search.returnPressed.connect(self._search_all)
        top.addWidget(self.search, 1)
        btn = QPushButton("搜索")
        btn.clicked.connect(self._search_all)
        top.addWidget(btn)
        self.count_lbl = QLabel("")
        self.count_lbl.setObjectName("muted")
        top.addWidget(self.count_lbl)
        lay.addLayout(top)

        split = QSplitter(Qt.Horizontal)
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 6, 0)
        lv.setSpacing(6)
        t1 = QLabel("按天")
        t1.setObjectName("sectionTitle")
        lv.addWidget(t1)
        self.day_tbl = QTableWidget(0, 4)
        self.day_tbl.setHorizontalHeaderLabels(["日期", "条数", "分布", "亮点"])
        self.day_tbl.verticalHeader().setVisible(False)
        self.day_tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.day_tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        setup_columns(self.day_tbl, [96, 56, 92, None])
        self.day_tbl.itemSelectionChanged.connect(self._on_day)
        lv.addWidget(self.day_tbl, 1)
        split.addWidget(left)

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(6, 0, 0, 0)
        rv.setSpacing(6)
        self.title = QLabel("（选择左侧某天，或直接搜索）")
        self.title.setObjectName("sectionTitle")
        rv.addWidget(self.title)
        self.ev_tbl = QTableWidget(0, 4)
        self.ev_tbl.setHorizontalHeaderLabels(["时间", "会话 / 发送者", "类型", "内容"])
        self.ev_tbl.verticalHeader().setVisible(False)
        self.ev_tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.ev_tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        setup_columns(self.ev_tbl, [140, 230, 60, None])
        self.ev_tbl.itemSelectionChanged.connect(self._show_text)
        rv.addWidget(self.ev_tbl, 1)
        self.detail = QTextBrowser()
        self.detail.setFont(QFont("Consolas", 10))
        self.detail.setFixedHeight(110)
        rv.addWidget(self.detail)
        split.addWidget(right)
        split.setSizes([430, 950])
        lay.addWidget(split, 1)

    # ---------- 数据 ----------
    def load(self, report_dir: str):
        self.report_dir = report_dir
        d = D.load_json(report_dir, "timeline.json")
        self.days = d.get("days", [])
        self.all_events = d.get("events", [])
        self.by_day = {}
        for e in self.all_events:
            day = (e.get("time") or "")[:10]
            self.by_day.setdefault(day, []).append(e)
        self._fill_days()
        self.count_lbl.setText(f"{len(self.days):,} 天 / {len(self.all_events):,} 条事件")
        if self.day_tbl.rowCount():
            self.day_tbl.selectRow(0)   # 默认展示最近一天

    def _fill_days(self):
        self.day_tbl.setRowCount(0)
        for d in sorted(self.days, key=lambda x: x.get("date") or "", reverse=True):
            i = self.day_tbl.rowCount()
            self.day_tbl.insertRow(i)
            self.day_tbl.setItem(i, 0, QTableWidgetItem(d.get("date") or ""))
            c = QTableWidgetItem(_fmt(d.get("count", 0)))
            c.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.day_tbl.setItem(i, 1, c)
            dist = f'{d.get("out", 0)}发/{d.get("in", 0)}收'
            self.day_tbl.setItem(i, 2, QTableWidgetItem(dist))
            notable = d.get("notable") or {}
            note = "、".join(f"{k}{v}" for k, v in list(notable.items())[:3])
            self.day_tbl.setItem(i, 3, QTableWidgetItem(note))

    # ---------- 交互 ----------
    def _on_day(self):
        sel = self.day_tbl.selectedItems()
        if not sel:
            return
        date = self.day_tbl.item(sel[0].row(), 0).text()
        evs = self.by_day.get(date, [])
        self.title.setText(f"{date}    共 {len(evs):,} 条")
        self._fill_events(evs)

    def _search_all(self):
        q = self.search.text().strip().lower()
        if not q:
            return
        hits = [e for e in self.all_events
                if q in (e.get("text") or "").lower()
                or q in (e.get("session") or "").lower()
                or q in (e.get("sender") or "").lower()]
        self.title.setText(f'搜索「{q}」   命中 {len(hits):,} 条   最多显示前 2000 条')
        self._fill_events(hits[:2000])

    def _fill_events(self, evs):
        self.ev_tbl.setRowCount(0)
        type_names = {1: "文本", 3: "图片", 34: "语音", 43: "视频", 47: "表情",
                      49: "应用", 10000: "系统", 10002: "系统"}
        for e in evs:
            i = self.ev_tbl.rowCount()
            self.ev_tbl.insertRow(i)
            self.ev_tbl.setItem(i, 0, QTableWidgetItem(e.get("time") or ""))
            who = e.get("sender") or ""
            sess = e.get("session") or ""
            self.ev_tbl.setItem(i, 1, QTableWidgetItem(f"{sess} / {who}" if sess else who))
            ty = e.get("type")
            self.ev_tbl.setItem(i, 2, QTableWidgetItem(type_names.get(ty, str(ty))))
            text = (e.get("text") or "").replace("\n", " ")
            if len(text) > 120:
                text = text[:120] + "…"
            item = QTableWidgetItem(text)
            item.setData(Qt.UserRole, (e.get("text") or ""))
            self.ev_tbl.setItem(i, 3, item)

    def _show_text(self):
        sel = self.ev_tbl.selectedItems()
        if not sel:
            return
        row = sel[0].row()
        item = self.ev_tbl.item(row, 3)
        full = item.data(Qt.UserRole) if item else ""
        head = " | ".join([self.ev_tbl.item(row, 0).text(),
                           self.ev_tbl.item(row, 1).text(),
                           self.ev_tbl.item(row, 2).text()])
        self.detail.setPlainText(head + "\n\n" + (full or ""))

class CasePage(QWidget):
    """案件工作区：一案多账号 + 跨账号统一检索。"""

    def __init__(self):
        super().__init__()
        from . import case as C
        self.C = C
        self.case_name = ""
        self.data: dict = {}
        self.results: list[dict] = []
        self.report_dir = ""      # 供主窗口状态栏用

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(8)

        top = QHBoxLayout()
        top.addWidget(QLabel("案件"))
        self.cmb_cases = QComboBox()
        self.cmb_cases.setMinimumWidth(220)
        self.cmb_cases.currentTextChanged.connect(self._on_case_changed)
        top.addWidget(self.cmb_cases)
        btn_new = QPushButton("新建案件")
        btn_new.clicked.connect(self._new_case)
        top.addWidget(btn_new)
        btn_add = QPushButton("加入账号")
        btn_add.clicked.connect(self._add_account)
        top.addWidget(btn_add)
        btn_del = QPushButton("移除账号")
        btn_del.clicked.connect(self._remove_account)
        top.addWidget(btn_del)
        top.addStretch(1)
        lay.addLayout(top)

        split = QSplitter(Qt.Horizontal)

        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 6, 0)
        lv.setSpacing(6)
        t = QLabel("案件内的账号")
        t.setObjectName("sectionTitle")
        lv.addWidget(t)
        self.acc_tbl = QTableWidget(0, 4)
        self.acc_tbl.setHorizontalHeaderLabels(["标签", "账号", "消息", "时间跨度"])
        self.acc_tbl.verticalHeader().setVisible(False)
        self.acc_tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.acc_tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        setup_columns(self.acc_tbl, [96, None, 60, 150])
        lv.addWidget(self.acc_tbl, 1)
        split.addWidget(left)

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(6, 0, 0, 0)
        rv.setSpacing(6)
        srow = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("跨所有账号检索：手机号 / 卡号 / 昵称 / 关键词…（回车执行）")
        self.search.returnPressed.connect(self._do_search)
        srow.addWidget(self.search, 1)
        btn_s = QPushButton("检索")
        btn_s.clicked.connect(self._do_search)
        srow.addWidget(btn_s)
        btn_csv = QPushButton("导出结果")
        btn_csv.clicked.connect(self._export)
        srow.addWidget(btn_csv)
        rv.addLayout(srow)

        self.lbl = QLabel("")
        self.lbl.setObjectName("muted")
        rv.addWidget(self.lbl)

        self.res_tbl = QTableWidget(0, 5)
        self.res_tbl.setHorizontalHeaderLabels(["账号", "时间", "会话", "发送者", "内容"])
        self.res_tbl.verticalHeader().setVisible(False)
        self.res_tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.res_tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        setup_columns(self.res_tbl, [130, 130, 210, 110, None])
        self.res_tbl.itemSelectionChanged.connect(self._show_text)
        rv.addWidget(self.res_tbl, 1)

        self.detail = QTextBrowser()
        self.detail.setFont(QFont("Consolas", 10))
        self.detail.setFixedHeight(110)
        rv.addWidget(self.detail)
        split.addWidget(right)
        split.setSizes([520, 900])
        lay.addWidget(split, 1)

        self._reload_cases()

    # ---------- 案件 ----------
    def _reload_cases(self):
        names = self.C.list_cases()
        self.cmb_cases.blockSignals(True)
        self.cmb_cases.clear()
        self.cmb_cases.addItems(names)
        if names:
            self.cmb_cases.setCurrentIndex(0)
            self.case_name = names[0]
            self.data = self.C.load_case(names[0])
        else:
            self.cmb_cases.addItem("（还没有案件）")
            self.case_name = ""
            self.data = {}
        self.cmb_cases.blockSignals(False)
        self._refresh_accounts()

    def _on_case_changed(self, name: str):
        if not name or name.startswith("（"):
            self.case_name, self.data = "", {}
        else:
            self.case_name = name
            self.data = self.C.load_case(name)
        self._refresh_accounts()

    def _new_case(self):
        from PySide6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getText(self, "新建案件", "案件名称（如：2026-001 电信诈骗案）：")
        if not ok or not name.strip():
            return
        self.C.create_case(name.strip())
        self._reload_cases()
        idx = self.cmb_cases.findText(self.C._safe_name(name.strip()))
        if idx >= 0:
            self.cmb_cases.setCurrentIndex(idx)

    def _add_account(self):
        if not self.case_name:
            QMessageBox.information(self, "提示", "请先新建或选择一个案件。")
            return
        from PySide6.QtWidgets import QInputDialog
        dirs = self.C.suggest_report_dirs()
        if not dirs:
            QMessageBox.information(self, "提示", "还没有可加入的分析结果，请先跑一次「一键分析」。")
            return
        labels = [os.path.basename(d) for d in dirs]
        pick, ok = QInputDialog.getItem(self, "加入账号", "选择分析结果目录：", labels, 0, False)
        if not ok:
            return
        rd = dirs[labels.index(pick)]
        # 允许起个便于识别的标签（如“嫌疑人A”）
        default = os.path.basename(rd).rsplit("_", 2)[0]
        label, ok2 = QInputDialog.getText(self, "账号标签", "便于识别的标签：", text=default)
        if not ok2:
            label = default
        self.data = self.C.add_account(self.case_name, rd, label.strip() or default)
        self._refresh_accounts()

    def _remove_account(self):
        if not self.case_name:
            return
        sel = self.acc_tbl.selectedItems()
        if not sel:
            QMessageBox.information(self, "提示", "先在左侧选中一个账号。")
            return
        rd = self.acc_tbl.item(sel[0].row(), 1).data(Qt.UserRole)
        if rd:
            self.data = self.C.remove_account(self.case_name, rd)
            self._refresh_accounts()

    def _refresh_accounts(self):
        rows = self.C.accounts_with_stats(self.data) if self.data else []
        self.acc_tbl.setRowCount(0)
        for r in rows:
            i = self.acc_tbl.rowCount()
            self.acc_tbl.insertRow(i)
            self.acc_tbl.setItem(i, 0, QTableWidgetItem(r.get("label") or ""))
            name_item = QTableWidgetItem(r.get("wxid") or os.path.basename(r.get("report_dir", "")))
            name_item.setData(Qt.UserRole, r.get("report_dir", ""))
            self.acc_tbl.setItem(i, 1, name_item)
            it = QTableWidgetItem(_fmt(r.get("messages", 0)))
            it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.acc_tbl.setItem(i, 2, it)
            span = f'{r.get("first") or "-"} ~ {r.get("last") or "-"}'
            self.acc_tbl.setItem(i, 3, QTableWidgetItem(span))
        if rows:
            self.report_dir = rows[0].get("report_dir", "")
            self.lbl.setText(f"案件「{self.case_name}」· {len(rows)} 个账号")
        else:
            self.lbl.setText(f"案件「{self.case_name or '未选择'}」还没有账号，点「加入账号」")

    # ---------- 检索 ----------
    def _do_search(self):
        kw = self.search.text().strip()
        if not self.data:
            QMessageBox.information(self, "提示", "请先选择案件并加入账号。")
            return
        if not kw:
            return
        self.results = self.C.search(self.data, kw, per_account=300)
        self.res_tbl.setRowCount(0)
        for r in self.results[:3000]:
            i = self.res_tbl.rowCount()
            self.res_tbl.insertRow(i)
            self.res_tbl.setItem(i, 0, QTableWidgetItem(r["account"]))
            self.res_tbl.setItem(i, 1, QTableWidgetItem(r["time"]))
            self.res_tbl.setItem(i, 2, QTableWidgetItem(r["session"]))
            self.res_tbl.setItem(i, 3, QTableWidgetItem(r["sender"]))
            text = r["text"]
            item = QTableWidgetItem(text[:120] + ("…" if len(text) > 120 else ""))
            item.setData(Qt.UserRole, text)
            self.res_tbl.setItem(i, 4, item)
        accts = len({r["account"] for r in self.results})
        self.lbl.setText(f'「{kw}」命中 {len(self.results):,} 条，涉及 {accts} 个账号'
                         + ("（仅显示前 3000 条）" if len(self.results) > 3000 else ""))

    def _show_text(self):
        sel = self.res_tbl.selectedItems()
        if not sel:
            return
        row = sel[0].row()
        item = self.res_tbl.item(row, 4)
        head = " | ".join(self.res_tbl.item(row, c).text() for c in range(4))
        self.detail.setPlainText(head + "\n\n" + (item.data(Qt.UserRole) if item else ""))

    def _export(self):
        if not self.results:
            QMessageBox.information(self, "提示", "先检索再导出。")
            return
        import csv
        path, _ = QFileDialog.getSaveFileName(self, "导出检索结果", "case_search.csv", "CSV (*.csv)")
        if not path:
            return
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(["账号", "账号ID", "时间", "会话", "发送者", "内容"])
            for r in self.results:
                w.writerow([r["account"], r["wxid"], r["time"], r["session"], r["sender"], r["text"]])
        QMessageBox.information(self, "完成", f"已导出 {len(self.results):,} 条：\n{path}")

    def load(self, report_dir: str):
        # 主窗口刷新时调用：案件页自己管理数据源，这里只保证下拉框最新
        names = self.C.list_cases()
        if not names:
            return
        if self.cmb_cases.count() != len(names) or self.cmb_cases.itemText(0) != names[0]:
            cur = self.case_name
            self._reload_cases()
            idx = self.cmb_cases.findText(cur)
            if idx >= 0:
                self.cmb_cases.setCurrentIndex(idx)
