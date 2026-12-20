# -*- coding: utf-8 -*-
"""Open / export 微信还原 for one 微信数据包 (M0)."""
from __future__ import annotations

import os
import shutil
import subprocess
import webbrowser
from datetime import datetime, time
from pathlib import Path

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QApplication, QDateEdit, QDialog, QFileDialog, QHBoxLayout, QLabel,
    QMessageBox, QPushButton, QRadioButton, QVBoxLayout,
)

from . import restore_build


def _find_edge() -> str | None:
    candidates = []
    for env in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
        v = os.environ.get(env)
        if v:
            candidates.append(Path(v) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
    for c in candidates:
        if c.is_file():
            return str(c)
    return shutil.which("msedge")


def _secondary_screen_geometry():
    """Return the non-primary screen's available geometry when one exists."""
    try:
        from PySide6.QtGui import QGuiApplication
        for screen in QGuiApplication.screens():
            g = screen.availableGeometry()
            if g.x() > 0:
                return g
    except Exception:  # noqa: BLE001
        pass
    return None


def _open_html_in_browser(index: Path, profile_dir: Path | str | None = None) -> None:
    """Open as a standalone app window when Edge is available, else default browser."""
    try:
        _v = int(index.stat().st_mtime)
    except OSError:
        _v = 0
    uri = f"{index.resolve().as_uri()}?v={_v}"
    edge = _find_edge()
    if edge:
        try:
            args = [
                edge,
                f"--user-data-dir={profile_dir or (index.parent / '_browser_profile')}",
                "--no-first-run", "--no-default-browser-check",
                # On the delivery/QA machine Edge ran elevated with a fresh
                # profile; without disabling GPU/sandbox the renderer crashed
                # on file:// pages (the same page works headless).  These flags
                # only affect this independent read-only viewer window.
                "--disable-gpu", "--no-sandbox", "--disable-infobars",
                # 让本地只读页面可 fetch 快照媒体并用 Blob 另存（Chromium
                # 默认禁止 file:// 页面 fetch 本地文件，<a download> 也无效）
                "--allow-file-access-from-files",
                f"--app={uri}", "--window-size=1218,944",
            ]
            # QA requirement: automated visible windows stay on the secondary
            # monitor when WECHAT_FORENSICS_SECONDARY_UI is set.
            if os.environ.get("WECHAT_FORENSICS_SECONDARY_UI", "").strip():
                geom = _secondary_screen_geometry()
                if geom is not None:
                    args.append(f"--window-position={geom.x() + 300},{geom.y() + 80}")
            subprocess.Popen(
                args,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                close_fds=True,
            )
            return
        except OSError:
            pass
    webbrowser.open(uri)


def open_restore_for_package(store, package: dict) -> Path:
    """Build the local site for this package and open it independently."""
    pkg_id = str(package.get("id") or "pkg")
    site = store.root / "restore_runtime" / pkg_id
    index = restore_build.build_site(store, package, site, cutoff=None)
    _open_html_in_browser(index, store.root / "restore_runtime" / "_browser_profile")
    return index


class ExportRestoreDialog(QDialog):
    """Choose the message-time cutoff for one package → one ZIP."""

    def __init__(self, package: dict, parent=None):
        super().__init__(parent)
        self.package = package
        self.setWindowTitle("导出微信还原包")
        self.setMinimumWidth(560)
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(10)
        title = QLabel("导出微信还原包")
        title.setObjectName("wbH1")
        root.addWidget(title)
        st = package.get("stats") or {}
        info = QLabel(
            f"数据包：{package.get('name') or ''}\n"
            f"消息 {int(st.get('messages') or 0):,} 条 · 联系人 {int(st.get('contacts') or 0):,} 个 · "
            f"会话 {int(st.get('sessions') or 0):,} 个\n"
            f"数据时间：{st.get('first') or '-'} → {st.get('last') or '-'}"
        )
        info.setObjectName("wbMuted")
        info.setWordWrap(True)
        root.addWidget(info)
        root.addWidget(self._hint("一个微信数据包只导出为一个 ZIP；不跨数据包，不做案件级合并。"))
        root.addWidget(self._hint("ZIP 自包含：解压后双击 index.html 即可独立打开；无需安装、无需登录、无需联网。"))

        box = QVBoxLayout()
        self.rb_all = QRadioButton("全部数据（默认）")
        self.rb_all.setChecked(True)
        box.addWidget(self.rb_all)
        row = QHBoxLayout()
        self.rb_cut = QRadioButton("只保留截止日当天结束及以前的内容")
        row.addWidget(self.rb_cut)
        self.date_edit = QDateEdit()
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDisplayFormat("yyyy-MM-dd")
        last_dt = self._parse_date(st.get("last") or "")
        if last_dt:
            self.date_edit.setDate(QDate(last_dt.year, last_dt.month, last_dt.day))
        else:
            self.date_edit.setDate(QDate.currentDate())
        self.date_edit.setEnabled(False)
        row.addWidget(self.date_edit)
        row.addStretch(1)
        box.addLayout(row)
        self.rb_cut.toggled.connect(self.date_edit.setEnabled)
        root.addLayout(box)
        self.lbl_cut = QLabel("")
        self.lbl_cut.setObjectName("wbTiny")
        self.lbl_cut.setWordWrap(True)
        root.addWidget(self.lbl_cut)
        self.rb_cut.toggled.connect(self._update_cut_hint)
        self.date_edit.dateChanged.connect(self._update_cut_hint)
        self._update_cut_hint()
        row2 = QHBoxLayout()
        row2.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        next_btn = QPushButton("下一步：选择保存位置")
        next_btn.setProperty("role", "primary")
        next_btn.clicked.connect(self.accept)
        row2.addWidget(cancel)
        row2.addWidget(next_btn)
        root.addLayout(row2)

    @staticmethod
    def _hint(text: str) -> QLabel:
        lb = QLabel(text)
        lb.setObjectName("wbMuted")
        lb.setWordWrap(True)
        return lb

    @staticmethod
    def _parse_date(s: str):
        try:
            return datetime.strptime(s[:10], "%Y-%m-%d")
        except (ValueError, TypeError):
            return None

    def _update_cut_hint(self) -> None:
        if self.rb_cut.isChecked():
            d = self.date_edit.date()
            self.lbl_cut.setText(
                f"将只保留消息时间 ≤ {d.toString('yyyy-MM-dd')} 23:59:59 的内容；"
                "晚于该时间的内容不会出现在还原包中。")
        else:
            self.lbl_cut.setText("将导出这条微信数据包内的全部消息。")

    def cutoff(self) -> int | None:
        if not self.rb_cut.isChecked():
            return None
        d = self.date_edit.date()
        return int(datetime(d.year(), d.month(), d.day(), 23, 59, 59).timestamp())


def export_restore_package(store, package: dict, parent=None) -> Path | None:
    """Interactive export. Returns the final ZIP path, or None if cancelled."""
    dlg = ExportRestoreDialog(package, parent)
    if dlg.exec() != QDialog.Accepted:
        return None
    cutoff = dlg.cutoff()
    default_name = restore_build.default_export_name(package, cutoff)
    default_dir = store.root / "exports"
    default_dir.mkdir(parents=True, exist_ok=True)
    out, _ = QFileDialog.getSaveFileName(
        parent, "保存微信还原包", str(default_dir / default_name),
        "微信还原包 (*.zip)")
    if not out:
        return None
    out_path = Path(out)
    if out_path.suffix.lower() != ".zip":
        out_path = out_path.with_suffix(".zip")
    QApplication.setOverrideCursor(Qt.WaitCursor)
    try:
        QApplication.processEvents()
        restore_build.export_zip(store, package, out_path, cutoff=cutoff)
        cut_text = datetime.fromtimestamp(cutoff).strftime("%Y-%m-%d 23:59:59") if cutoff else "全部"
        store.mark_exported(str(package.get("id")), str(out_path), cut_text)
    finally:
        QApplication.restoreOverrideCursor()
    size_mb = out_path.stat().st_size / 1024 / 1024
    QMessageBox.information(
        parent, "微信还原包已导出",
        f"已导出一个独立的微信还原包 ZIP：\n\n{out_path}\n\n"
        f"大小：{size_mb:.1f} MB\n导出范围：{'全部数据' if cutoff is None else cut_text}\n\n"
        "接收人解压后双击 index.html 即可打开（建议用 Edge / Chrome）。")
    return out_path
