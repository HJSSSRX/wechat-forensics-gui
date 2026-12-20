# -*- coding: utf-8 -*-
"""内置图片查看器：缩放 / 拖动 / 左右翻页 / 自适应窗口。"""
from __future__ import annotations

import os

from PySide6.QtCore import Qt, QPoint
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QLabel, QVBoxLayout, QHBoxLayout, QPushButton


class ImageViewer(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("图片查看")
        self.resize(1000, 760)
        self.setStyleSheet("background:#1e1e22;")
        self._items: list[tuple[str, str]] = []   # (label, path)
        self._idx = 0
        self._zoom = 1.0
        self._pm: QPixmap | None = None
        self._drag_from: QPoint | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        self.view = QLabel(alignment=Qt.AlignCenter)
        self.view.setStyleSheet("color:#ddd; font-size:13px;")
        self.view.setMinimumSize(200, 200)
        lay.addWidget(self.view, 1)

        bar = QHBoxLayout()
        self.btn_prev = QPushButton("◀ 上一张")
        self.btn_next = QPushButton("下一张 ▶")
        self.btn_fit = QPushButton("适应窗口")
        self.btn_100 = QPushButton("1:1")
        self.btn_open = QPushButton("用系统看图器打开")
        for b in (self.btn_prev, self.btn_next, self.btn_fit, self.btn_100, self.btn_open):
            b.setStyleSheet("QPushButton{background:#2f3136;color:#e6e6e6;border:1px solid #444;"
                            "border-radius:6px;padding:6px 12px;} QPushButton:hover{background:#3a3d43;}")
            bar.addWidget(b)
        bar.addStretch(1)
        self.lbl = QLabel()
        self.lbl.setStyleSheet("color:#9aa; font-size:12px;")
        bar.addWidget(self.lbl)
        lay.addLayout(bar)

        self.btn_prev.clicked.connect(lambda: self.step(-1))
        self.btn_next.clicked.connect(lambda: self.step(1))
        self.btn_fit.clicked.connect(self.fit)
        self.btn_100.clicked.connect(lambda: self.set_zoom(1.0))
        self.btn_open.clicked.connect(self._open_external)

    # ---------- 数据 ----------
    def set_images(self, items: list[tuple[str, str]], start_path: str = ""):
        self._items = [it for it in items if it[1] and os.path.isfile(it[1])]
        if not self._items:
            self.view.setText("没有可显示的图片")
            return
        self._idx = 0
        for i, (_, p) in enumerate(self._items):
            if os.path.normcase(p) == os.path.normcase(start_path):
                self._idx = i
                break
        self.load_current()

    def load_current(self):
        if not self._items:
            return
        label, path = self._items[self._idx]
        self._pm = QPixmap(path)
        if self._pm.isNull():
            self.view.setText("无法解码这张图片")
            return
        self.setWindowTitle(f"图片查看 — {label}")
        self.btn_prev.setEnabled(self._idx > 0)
        self.btn_next.setEnabled(self._idx < len(self._items) - 1)
        # 小图（微信只缓存了缩略图）默认 1:1，不做放大，避免把 210px 撑到模糊
        self._zoom = 1.0 if self._pm.width() <= 480 else 0.0
        self.render()

    def step(self, delta: int):
        if not self._items:
            return
        self._idx = max(0, min(len(self._items) - 1, self._idx + delta))
        self.load_current()

    # ---------- 缩放 ----------
    def fit(self):
        self._zoom = 0.0
        self.render()

    def set_zoom(self, z: float):
        self._zoom = max(0.05, min(8.0, z))
        self.render()

    def render(self):
        if self._pm is None or self._pm.isNull():
            return
        w, h = self._pm.width(), self._pm.height()
        area_w = max(120, self.view.width() - 8)
        area_h = max(120, self.view.height() - 8)
        if self._zoom == 0.0:
            scale = min(area_w / w, area_h / h)
            if w <= 480:
                scale = 1.0                 # 缩略图不放大，保持 1:1 清晰
        else:
            scale = self._zoom
        tw, th = max(1, int(w * scale)), max(1, int(h * scale))
        smooth = scale != 1.0
        if tw <= 0 or th <= 0:
            return
        pm = self._pm.scaled(tw, th, Qt.KeepAspectRatio, Qt.SmoothTransformation if smooth else Qt.FastTransformation)
        self.view.setPixmap(pm)
        tag = ""
        if w <= 480:
            tag = "　（微信仅缓存缩略图，原图未下载）"
        self.lbl.setText(f"{self._idx + 1}/{len(self._items)}　{w}×{h}　{int(scale * 100)}%{tag}")

    # ---------- 交互 ----------
    def wheelEvent(self, ev):
        if self._pm is None:
            return
        cur = self._zoom if self._zoom else {
            True: 1.0, False: 1.0
        }[True]
        if self._zoom == 0.0:
            area_w = max(120, self.view.width() - 8)
            area_h = max(120, self.view.height() - 8)
            cur = min(area_w / self._pm.width(), area_h / self._pm.height())
        factor = 1.25 if ev.angleDelta().y() > 0 else 0.8
        self.set_zoom(cur * factor)

    def keyPressEvent(self, ev):
        if ev.key() in (Qt.Key_Left, Qt.Key_A):
            self.step(-1)
        elif ev.key() in (Qt.Key_Right, Qt.Key_D):
            self.step(1)
        elif ev.key() in (Qt.Key_Plus, Qt.Key_Equal):
            self.set_zoom((self._zoom or 1.0) * 1.25)
        elif ev.key() in (Qt.Key_Minus, Qt.Key_Underscore):
            self.set_zoom((self._zoom or 1.0) * 0.8)
        elif ev.key() in (Qt.Key_0, Qt.Key_F):
            self.fit()
        else:
            super().keyPressEvent(ev)

    def _open_external(self):
        if not self._items:
            return
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl.fromLocalFile(self._items[self._idx][1]))

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if self._zoom == 0.0:
            self.render()
