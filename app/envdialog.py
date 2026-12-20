# -*- coding: utf-8 -*-
"""环境自检对话框：在后台线程跑检查，逐项显示「通过 / 留意 / 需处理」与人话建议。"""
from __future__ import annotations

from PySide6.QtCore import QThread, Signal, Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (QApplication, QDialog, QHBoxLayout, QLabel,
                               QListWidget, QListWidgetItem, QPushButton,
                               QTextBrowser, QVBoxLayout)

from . import envcheck as EC


class _Worker(QThread):
    done = Signal(list)

    def run(self):
        try:
            items = EC.run_all()
        except Exception as e:  # noqa: BLE001
            items = [EC._mk("err", "自检", EC.FAIL, f"{type(e).__name__}: {e}",
                            "请复制诊断信息发给维护同学。")]
        self.done.emit(items)


STATUS_STYLE = {
    EC.OK: ("✔", "#0a7a34", "通过"),
    EC.WARN: ("!", "#b7791f", "留意"),
    EC.FAIL: ("✘", "#b3261e", "需处理"),
    EC.INFO: ("i", "#2f6fbf", "信息"),
}


class EnvCheckDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("环境自检 — 使用前检查这台电脑是否就绪")
        self.resize(900, 620)
        self._items: list[dict] = []
        self._worker = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        self.lbl_head = QLabel("正在检查…")
        self.lbl_head.setObjectName("sectionTitle")
        lay.addWidget(self.lbl_head)

        self.lbl_sub = QLabel("检查这台电脑能否正常取证：微信、数据目录、取密钥组件、权限、磁盘。")
        self.lbl_sub.setObjectName("muted")
        lay.addWidget(self.lbl_sub)

        self.lst = QListWidget()
        self.lst.setFont(QFont("Microsoft YaHei UI", 10))
        self.lst.itemSelectionChanged.connect(self._show_hint)
        lay.addWidget(self.lst, 3)

        self.detail = QTextBrowser()
        self.detail.setMaximumHeight(160)
        lay.addWidget(self.detail, 2)

        bar = QHBoxLayout()
        self.btn_recheck = QPushButton("重新检测")
        self.btn_recheck.clicked.connect(self.start)
        self.btn_copy = QPushButton("复制诊断信息")
        self.btn_copy.clicked.connect(self._copy)
        self.btn_close = QPushButton("关闭")
        self.btn_close.clicked.connect(self.accept)
        for b in (self.btn_recheck, self.btn_copy):
            bar.addWidget(b)
        bar.addStretch(1)
        bar.addWidget(self.btn_close)
        lay.addLayout(bar)

    # ---------- 执行 ----------
    def start(self):
        self.btn_recheck.setEnabled(False)
        self.lst.clear()
        self.detail.setHtml("<p style='color:#888'>检查中…</p>")
        self.lbl_head.setText("正在检查…")
        self._worker = _Worker(self)
        self._worker.done.connect(self._on_done)
        self._worker.start()

    def _on_done(self, items: list[dict]):
        self._items = items
        self.lbl_head.setText(EC.summarize(items))
        self.btn_recheck.setEnabled(True)
        order = {EC.FAIL: 0, EC.WARN: 1, EC.INFO: 2, EC.OK: 3}
        for it in sorted(items, key=lambda x: order.get(x["status"], 9)):
            icon, color, word = STATUS_STYLE.get(it["status"], ("i", "#666", "信息"))
            item = QListWidgetItem(f"{icon}  {it['title']}　—　{it['detail']}")
            item.setForeground(QColor(color))
            item.setData(Qt.UserRole, it)
            self.lst.addItem(item)
        # 自动选中第一项（最需要处理的）
        if self.lst.count():
            self.lst.setCurrentRow(0)

    def _show_hint(self):
        cur = self.lst.currentItem()
        if cur is None:
            return
        it = cur.data(Qt.UserRole) or {}
        _icon, color, word = STATUS_STYLE.get(it.get("status"), ("i", "#666", "信息"))
        html = [f"<div style='font-size:13px;color:{color}'><b>{word}</b>　"
                f"{it.get('title','')}</div>",
                f"<p style='margin:6px 0 0 0'>{it.get('detail','')}</p>"]
        if it.get("hint"):
            html.append(f"<p style='margin:8px 0 0 0;color:#16202e'><b>怎么办：</b>"
                        f"{it['hint']}</p>")
        self.detail.setHtml("".join(html))

    def _copy(self):
        QApplication.clipboard().setText(EC.report_text(self._items))
        self.lbl_sub.setText("诊断信息已复制到剪贴板，可以直接粘贴发给维护同学。")
