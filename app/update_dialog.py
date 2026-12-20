# -*- coding: utf-8 -*-
"""更新提示对话框：显示版本与更新内容，可直接安装并重启。"""
from __future__ import annotations

import html

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QApplication, QDialog, QHBoxLayout, QLabel,
                               QMessageBox, QProgressBar, QPushButton,
                               QTextBrowser, QVBoxLayout)

from . import updater


class UpdateDialog(QDialog):
    """res 来自 update.check_for_update()：{newer, local, remote, release, source}"""

    def __init__(self, res: dict, parent=None, auto_check: bool = False):
        super().__init__(parent)
        self.res = res or {}
        self.auto_check = auto_check
        self._worker = None
        remote = self.res.get("remote", "")
        local = self.res.get("local", "")

        self.setWindowTitle("发现新版本" if not auto_check else "有新的版本可用")
        self.resize(680, 520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)

        head = QLabel("有最新版本，建议更新")
        f = QFont("Microsoft YaHei UI", 14)
        f.setBold(True)
        head.setFont(f)
        lay.addWidget(head)

        ver = QLabel("当前版本 <b>%s</b>　→　最新版本 <b style='color:#0a7a34'>%s</b>"
                     % (html.escape(local), html.escape(remote)))
        ver.setStyleSheet("font-size:13px")
        lay.addWidget(ver)

        notes = (self.res.get("release") or {}).get("notes") or []
        body = QTextBrowser()
        body.setStyleSheet("font-size:13px")
        if notes:
            items = "".join("<li style='margin-bottom:4px'>%s</li>" % html.escape(str(n))
                            for n in notes)
            body.setHtml("<div style='color:#4a5361;margin-bottom:6px'>本版更新内容：</div>"
                         "<ul style='margin-left:18px'>%s</ul>" % items)
        else:
            body.setHtml("<p style='color:#666'>（本次发布没有提供更新说明）</p>")
        lay.addWidget(body, 1)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setVisible(False)
        lay.addWidget(self.progress)

        self.tip = QLabel("")
        self.tip.setObjectName("muted")
        self.tip.setStyleSheet("color:#6b7280;font-size:12px")
        lay.addWidget(self.tip)

        bar = QHBoxLayout()
        bar.addStretch(1)
        self.btn_skip = QPushButton("跳过此版本")
        self.btn_skip.setToolTip("不再提示这个版本，直到发布更新的版本")
        self.btn_skip.clicked.connect(self._skip)
        self.btn_later = QPushButton("稍后再说")
        self.btn_later.clicked.connect(self.reject)
        self.btn_go = QPushButton("立即更新")
        self.btn_go.setDefault(True)
        self.btn_go.setStyleSheet("QPushButton{background:#07c160;color:#fff;border:none;"
                                  "border-radius:6px;padding:7px 18px;font-weight:600}")
        self.btn_go.clicked.connect(self._start_update)
        for b in (self.btn_skip, self.btn_later, self.btn_go):
            bar.addWidget(b)
        lay.addLayout(bar)

    # ---------- 动作 ----------
    def _skip(self):
        updater.set_skipped_version(self.res.get("remote", ""))
        self.tip.setText("已跳过 %s，下次发布新版本时仍会提示。" % self.res.get("remote", ""))
        self.accept()

    def _start_update(self):
        release = self.res.get("release") or {}
        source = self.res.get("source", "")
        if not release:
            QMessageBox.warning(self, "无法更新", "没有拿到发布信息，请稍后重试。")
            return
        for b in (self.btn_go, self.btn_later, self.btn_skip):
            b.setEnabled(False)
        self.btn_go.setText("正在更新…")
        self.progress.setVisible(True)
        self.tip.setText("正在下载并应用更新（约 100 MB），请勿关闭程序…")
        self._worker = updater.ApplyWorker(release, source, self)
        self._worker.done.connect(self._on_applied)
        self._worker.start()

    def _on_applied(self, ok: bool, err: str):
        self.progress.setVisible(False)
        if not ok:
            for b in (self.btn_go, self.btn_later, self.btn_skip):
                b.setEnabled(True)
            self.btn_go.setText("立即更新")
            self.tip.setText("")
            QMessageBox.warning(self, "更新失败", err or "更新未完成，请稍后重试或重新下载完整包。")
            return
        new_ver = self.res.get("remote", "")
        ask = QMessageBox.question(
            self, "更新完成",
            "已更新到 v%s。\n\n需要重启程序才能生效，现在重启吗？" % new_ver,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
        if ask == QMessageBox.Yes:
            if updater.restart_app():
                QApplication.quit()
                return
            QMessageBox.information(self, "请手动重启",
                                    "自动重启失败，请关闭程序后重新打开即可。")
        self.accept()
