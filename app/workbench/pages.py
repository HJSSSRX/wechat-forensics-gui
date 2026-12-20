# -*- coding: utf-8 -*-
"""M0 workbench pages: 提取微信数据 / 管理微信数据 / 案件 / 设置."""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt, Signal, QUrl, QTimer
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog,
    QFileDialog, QFrame, QGridLayout, QHBoxLayout, QInputDialog, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
    QScrollArea, QSizePolicy, QStackedWidget, QTableWidget,
    QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget,
)

from .. import icons
from . import paths
from .store import WorkbenchStore, _safe_file_part


# --------------------------------------------------------------------------- ui bits
def _label(text: str, object_name: str = "", wrap: bool = False) -> QLabel:
    lb = QLabel(text)
    if object_name:
        lb.setObjectName(object_name)
    lb.setWordWrap(wrap)
    return lb


def _button(text: str, role: str | None = None, object_name: str | None = None,
            slot=None, tooltip: str = "") -> QPushButton:
    b = QPushButton(text)
    if role:
        b.setProperty("role", role)
    if object_name:
        b.setObjectName(object_name)
    if tooltip:
        b.setToolTip(tooltip)
    if slot is not None:
        b.clicked.connect(slot)
    return b


def _clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            # Hide/detach immediately: deleteLater() alone can leave ghost
            # widgets visible until the next deferred-delete pass, which makes
            # rebuilt pages look overlapped for a frame (and in offscreen QA).
            w.hide()
            w.setParent(None)
            w.deleteLater()
        elif item.layout() is not None:
            _clear_layout(item.layout())


def _icon_label(name: str, color: str = "#2563eb", size: int = 24) -> QLabel:
    lb = QLabel()
    lb.setPixmap(icons.pixmap(name, color, size))
    lb.setAlignment(Qt.AlignCenter)
    return lb


def _empty_state(icon_name: str, title: str, desc: str, buttons: list[QPushButton]) -> QWidget:
    w = QWidget()
    v = QVBoxLayout(w)
    v.setContentsMargins(0, 28, 0, 28)
    v.setSpacing(10)
    ic = _icon_label(icon_name, "#2563eb", 30)
    ic.setObjectName("wbEmptyIcon")
    ic.setFixedSize(48, 48)
    v.addWidget(ic, 0, Qt.AlignHCenter)
    t = _label(title, "wbEmptyTitle")
    t.setAlignment(Qt.AlignCenter)
    v.addWidget(t)
    d = _label(desc, "wbEmptyDesc", True)
    d.setAlignment(Qt.AlignCenter)
    d.setMaximumWidth(430)
    v.addWidget(d, 0, Qt.AlignHCenter)
    row = QHBoxLayout()
    row.addStretch(1)
    for b in buttons:
        row.addWidget(b)
    row.addStretch(1)
    v.addSpacing(6)
    v.addLayout(row)
    return w


def _open_local(path: str | Path) -> None:
    p = Path(path)
    if p.is_file():
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))
    elif p.is_dir():
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))


def _fmt_num(n: int | None) -> str:
    try:
        return f"{int(n):,}"
    except (TypeError, ValueError):
        return "0"


# --------------------------------------------------------------------------- extract
class DataExtractPage(QWidget):
    changed = Signal()
    navigate = Signal(str)

    def __init__(self, store: WorkbenchStore, parent=None):
        super().__init__(parent)
        self.store = store
        self._active_task = None
        self._active_media_task = None
        self._build()
        self.refresh()

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 16, 28, 16)
        root.setSpacing(14)

        hero = QFrame()
        hero.setObjectName("wbHero")
        hl = QHBoxLayout(hero)
        hl.setContentsMargins(30, 22, 26, 22)
        hl.setSpacing(24)

        lv = QVBoxLayout()
        lv.setSpacing(7)
        lv.addWidget(_label("STEP 01  /  提取微信数据", "wbHeroKicker"))
        lv.addWidget(_label("添加一份微信数据", "wbHeroTitle"))
        desc = _label("扫码登录后，程序会自动完成只读快照、解密与基础分析，生成一条可以管理的「微信数据包」。",
                      "wbHeroDesc", True)
        desc.setMaximumWidth(620)
        lv.addWidget(desc)
        lv.addSpacing(4)
        steps = QHBoxLayout()
        steps.setSpacing(16)
        for i, text in enumerate(["1  扫码登录", "2  自动固定证据", "3  生成数据包"]):
            lb = _label(text, "wbHeroStepText")
            steps.addWidget(lb)
        steps.addStretch(1)
        lv.addLayout(steps)
        lv.addSpacing(8)
        br = QHBoxLayout()
        br.setSpacing(10)
        self.btn_add = _button("添加微信（扫码）", object_name="wbBigAction", slot=self._start_extract)
        self.btn_add.setMinimumWidth(190)
        br.addWidget(self.btn_add)
        self.btn_import = _button("从已有报告导入", role="ghost", object_name="wbHeroSecondary",
                                  slot=self._import_existing)
        br.addWidget(self.btn_import)
        br.addStretch(1)
        lv.addLayout(br)
        hint = _label("需要账号使用人在场配合扫码；提取过程会短暂重启微信。", "wbHeroDesc")
        hint.setStyleSheet("color:#bcd3f4;font-size:11px;")
        lv.addWidget(hint)
        hl.addLayout(lv, 1)

        hp = QFrame()
        hp.setObjectName("wbHeroPanel")
        hp.setMinimumWidth(310)
        hp.setMaximumWidth(340)
        hpl = QVBoxLayout(hp)
        hpl.setContentsMargins(18, 15, 18, 15)
        hpl.setSpacing(7)
        hpl.addWidget(_label("提取之后会发生什么", "wbHeroKicker"))
        for text in [
            "①  生成一条「微信数据包」",
            "②  在数据管理里重命名、分组、备注",
            "③  在案件的工作栏打开「微信还原」",
            "④  导出一个独立的微信还原包 ZIP",
        ]:
            hpl.addWidget(_label(text, "wbHeroStepText", True))
        hpl.addStretch(1)
        hl.addWidget(hp)
        root.addWidget(hero)

        # status strip
        strip = QFrame()
        strip.setObjectName("wbCardSoft")
        sl = QHBoxLayout(strip)
        sl.setContentsMargins(16, 11, 16, 11)
        sl.setSpacing(10)
        sl.addWidget(_icon_label("folder", "#2563eb", 20))
        self.lbl_existing = _label("", "wbBody", True)
        sl.addWidget(self.lbl_existing, 1)
        self.btn_manage = _button("去数据管理  →", role="link", slot=lambda: self.navigate.emit("manage"))
        sl.addWidget(self.btn_manage)
        root.addWidget(strip)

        # basic notes / settings-like card
        row = QHBoxLayout()
        row.setSpacing(14)
        for title, lines in [
            ("提取前请确认", ["仅对本人设备、本人或已获授权账号取证。", "扫码需要账号使用人配合；二维码约 120 秒内有效。"]),
            ("默认会留下什么", ["只读快照、SHA-256 清单、审计日志。", "解密与报告写入本机，不上传网络。"]),
        ]:
            card = QFrame()
            card.setObjectName("wbCard")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(16, 12, 16, 12)
            cl.setSpacing(4)
            cl.addWidget(_label(title, "wbH2"))
            for text in lines:
                cl.addWidget(_label(text, "wbMuted", True))
            row.addWidget(card, 1)
        root.addLayout(row)
        root.addStretch(1)

    # ------------------------------------------------------------------ refresh
    def refresh(self) -> None:
        pkgs = self.store.list_packages()
        unmanaged = self.store.unmanaged_report_count()
        if pkgs:
            latest = pkgs[0]
            st = latest.get("stats") or {}
            self.lbl_existing.setText(
                f"已有 {len(pkgs)} 条微信数据包 · 最近：{latest.get('name','')} · "
                f"消息 {_fmt_num(st.get('messages'))} / 联系人 {_fmt_num(st.get('contacts'))}")
        else:
            self.lbl_existing.setText("还没有微信数据包。先提取第一条微信数据，之后可以在案件里用「微信还原」查看。")
        self.btn_import.setVisible(unmanaged > 0)
        if unmanaged > 0:
            self.btn_import.setText(f"从已有报告导入（{unmanaged} 份）")
        self.btn_manage.setVisible(bool(pkgs))

    # ------------------------------------------------------------------ actions
    def _busy(self) -> bool:
        for t in (self._active_task, self._active_media_task):
            if t is not None and getattr(t, "running", False):
                return True
        return False

    def _import_existing(self) -> None:
        try:
            got = self.store.sync_existing_reports()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导入失败", f"{type(exc).__name__}: {exc}")
            return
        if not got:
            QMessageBox.information(self, "没有可导入的报告", "本机 reports 目录中没有尚未导入的微信报告。")
            return
        self.changed.emit()
        self.refresh()
        QMessageBox.information(self, "已导入微信数据",
                                f"已将 {len(got)} 份已有报告转为微信数据包。\n"
                                f"接下来可以在「数据管理」中命名、分组和备注。\n\n"
                                f"媒体说明：报告本身不含媒体快照。若同一账号已有媒体快照会自动复用；"
                                f"没有的数据包第一次打「微信还原」时会自动补建（约 2–5 分钟），完成后再打开，"
                                f"不会再把图片/语音/视频显示成缺失。")
        self.navigate.emit("manage")

    def _start_extract(self) -> None:
        if self._busy():
            QMessageBox.information(self, "提取任务正在运行", "当前已有一次提取任务在运行，请等待它完成。")
            return
        try:
            from ..wizard_dialog import ForensicsWizard
            from ..task_dialog import TaskRunnerDialog
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "提取组件不可用", f"无法加载提取向导：{type(exc).__name__}: {exc}")
            return
        wiz = ForensicsWizard(self)
        if wiz.exec() != QDialog.Accepted or not wiz.args:
            return
        summary = getattr(wiz, "result_summary", {}) or {}
        subtitle = ("扫码登录后，程序会依次提密钥、制作只读快照、解密、分析并生成数据包。"
                    if summary.get("new_account") or summary.get("fresh")
                    else "使用已保存密钥，依次制作只读快照、解密、分析并生成数据包。")
        dlg = TaskRunnerDialog("正在提取微信数据", subtitle, wiz.args, self,
                               success_text="微信数据提取完成，数据包已生成。")
        self._active_task = dlg
        self.btn_add.setEnabled(False)
        dlg.succeeded.connect(lambda: self._on_task_succeeded(dlg))
        dlg.failed.connect(lambda _code: self._on_task_failed(dlg))
        dlg.ended.connect(lambda _ok: self._on_task_ended(dlg))
        dlg.view_requested.connect(lambda: self.navigate.emit("manage"))
        dlg.show()
        dlg.start()

    def _on_task_succeeded(self, dlg) -> None:
        try:
            got = self.store.sync_existing_reports()
        except Exception:
            got = []
        self.changed.emit()
        self.refresh()
        if got:
            p = got[0]
            st = p.get("stats") or {}
            if not dlg.isVisible():
                QMessageBox.information(self, "微信数据提取完成",
                                        f"已生成微信数据包：{p.get('name')}\n"
                                        f"消息 {_fmt_num(st.get('messages'))} · 联系人 {_fmt_num(st.get('contacts'))}")
            self.navigate.emit("manage")
            # The user's requirement is an extraction-time snapshot, not just
            # chat text: after DBs are snapshotted, chain the full media
            # snapshot (images/voice/video/files/emoji/avatars) for this
            # package. The old success dialog is closed so the media dialog is
            # not blocked by its WindowModal state.
            try:
                dlg.close()
            except Exception:
                pass
            QTimer.singleShot(180, lambda pkg=p: self._start_media_snapshot(pkg))
        else:
            if not dlg.isVisible():
                QMessageBox.information(self, "微信数据提取完成", "提取已完成，但还没有找到新的 analysis.db 报告。")

    def _on_task_failed(self, dlg) -> None:
        if not dlg.isVisible():
            QMessageBox.warning(self, "数据提取未完成",
                                "提取任务没有完成。请检查环境自检结果与任务日志后重试。")

    def _on_task_ended(self, dlg) -> None:
        self.btn_add.setEnabled(True)
        self.refresh()
        self.changed.emit()

    # ------------------------------------------------------- media snapshot chain
    def _start_media_snapshot(self, package: dict) -> None:
        """Chain a full media snapshot after successful extraction.

        Only invoked for a freshly extracted package (not for every old
        report imported from disk). Output goes to the package's dedicated
        workbench media_snapshots/<id> directory and restore_build picks it up
        automatically.
        """
        if not package:
            return
        # 注意：提取成功后会先 navigate 到“数据管理”，此时本页已隐藏；
        # 不能再用 self.isVisible() 判断（旧 bug 会让媒体快照链永远不启动）。
        if not self.window() or not self.window().isVisible():
            return
        pkg_id = str(package.get("id") or "")
        if not pkg_id:
            return
        out = self.store.root / "media_snapshots" / pkg_id
        if (out / "media" / "index.json").is_file():
            self.refresh()
            return
        dec_ref = str(package.get("source_decrypted") or "")
        dec = self.store.resolve(dec_ref) if dec_ref else None
        if not dec or not (dec / "message").is_dir():
            return
        rep_ref = str(package.get("source_report") or "")
        rep = self.store.resolve(rep_ref) if rep_ref else None
        try:
            from ..task_dialog import TaskRunnerDialog
        except Exception:
            return
        args = [
            "-u", "-m", "app.workbench.media_snapshot",
            "--decrypted-dir", str(dec),
            "--out-dir", str(out),
        ]
        if rep is not None:
            args += ["--report-dir", str(rep)]
        md = TaskRunnerDialog(
            "正在生成完整媒体快照",
            "为这次提取固定图片、语音、视频、文件、表情、头像、朋友圈/收藏缓存；并生成本地语音转文字。约 4–7 分钟，完成后可导出微信还原包。",
            args, self.window(),
            success_text="完整媒体快照已生成，可以导出微信还原包了。",
            view_label="查看数据包",
        )
        self._active_media_task = md
        self.btn_add.setEnabled(False)

        def _done():
            self.changed.emit()
            self.refresh()
            self.navigate.emit("manage")

        def _ended(_ok):
            self._active_media_task = None
            self.btn_add.setEnabled(True)
            self.refresh()
            self.changed.emit()

        md.succeeded.connect(_done)
        md.ended.connect(_ended)
        md.view_requested.connect(lambda: self.navigate.emit("manage"))
        md.show()
        md.start()


# --------------------------------------------------------------------------- manage
class PackageEditDialog(QDialog):
    def __init__(self, store: WorkbenchStore, package: dict, parent=None):
        super().__init__(parent)
        self.store = store
        self.package = package
        self.setWindowTitle("编辑微信数据包")
        self.setMinimumWidth(600)
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(10)
        root.addWidget(_label("编辑微信数据包", "wbH1"))
        root.addWidget(_label("这些内容只改变数据包在工作台里的显示与整理；不会改动原始证据文件。",
                              "wbMuted", True))
        form = QGridLayout()
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(8)
        form.addWidget(_label("名称"), 0, 0)
        self.ed_name = QLineEdit(str(package.get("name") or ""))
        self.ed_name.setPlaceholderText("给这份微信数据起个好认的名字")
        form.addWidget(self.ed_name, 0, 1, 1, 2)
        form.addWidget(_label("分组"), 1, 0)
        self.cb_group = QComboBox()
        self.cb_group.setEditable(True)
        self.cb_group.addItem("")
        for g in sorted({str(p.get("group") or "") for p in store.list_packages()} - {""}):
            self.cb_group.addItem(g)
        self.cb_group.setCurrentText(str(package.get("group") or ""))
        form.addWidget(self.cb_group, 1, 1, 1, 2)
        form.addWidget(_label("备注"), 2, 0)
        self.ed_note = QLineEdit(str(package.get("note") or ""))
        self.ed_note.setPlaceholderText("例如：某某专案、与某人的关系、来源说明")
        form.addWidget(self.ed_note, 2, 1, 1, 2)
        form.addWidget(_label("来源手机"), 3, 0)
        self.ed_phone = QLineEdit(str(package.get("source_phone") or ""))
        self.ed_phone.setPlaceholderText("可选：来源设备或手机备注")
        form.addWidget(self.ed_phone, 3, 1, 1, 2)
        root.addLayout(form)
        st = package.get("stats") or {}
        info = QFrame()
        info.setObjectName("wbCardSoft")
        il = QVBoxLayout(info)
        il.setContentsMargins(14, 10, 14, 10)
        il.setSpacing(3)
        il.addWidget(_label(f"微信账号  {package.get('account') or '-'}    ·    "
                             f"提取时间  {package.get('extracted_at') or '-'}", "wbMuted", True))
        il.addWidget(_label(f"消息 {_fmt_num(st.get('messages'))}  ·  联系人 {_fmt_num(st.get('contacts'))}  ·  "
                             f"会话 {_fmt_num(st.get('sessions'))}  ·  群聊 {_fmt_num(st.get('groups'))}", "wbMuted"))
        il.addWidget(_label("来源报告：" + str(package.get("source_report") or "-"), "wbTiny", True))
        root.addWidget(info)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(_button("取消", slot=self.reject))
        row.addWidget(_button("保存", role="primary", slot=self._accept))
        root.addLayout(row)

    def _accept(self) -> None:
        name = self.ed_name.text().strip()
        if not name:
            QMessageBox.warning(self, "名称为空", "请给这份微信数据起一个名字。")
            return
        self.store.update_package(
            str(self.package.get("id")),
            name=name,
            group=self.cb_group.currentText().strip(),
            note=self.ed_note.text().strip(),
            source_phone=self.ed_phone.text().strip(),
        )
        self.accept()


class DataManagePage(QWidget):
    changed = Signal()
    navigate = Signal(str)

    def __init__(self, store: WorkbenchStore, parent=None):
        super().__init__(parent)
        self.store = store
        self._rows: list[dict] = []
        self._build()
        self.refresh()

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 16, 28, 16)
        root.setSpacing(11)
        intro = QHBoxLayout()
        intro.setSpacing(10)
        self.lbl_count = _label("", "wbH1")
        intro.addWidget(self.lbl_count)
        intro.addStretch(1)
        self.btn_edit = _button("编辑信息", slot=self._edit_selected)
        self.btn_delete = _button("移出工作台", role="danger", slot=self._delete_selected)
        intro.addWidget(self.btn_edit)
        intro.addWidget(self.btn_delete)
        root.addLayout(intro)
        root.addWidget(_label("给每条微信数据包起名、分组、备注，后面在案件里才找得到。双击一行也可以编辑。",
                              "wbMuted", True))
        bar = QHBoxLayout()
        bar.setSpacing(9)
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("搜索数据包名称、微信账号、备注…")
        self.ed_search.textChanged.connect(self.refresh_table)
        bar.addWidget(self.ed_search, 1)
        self.cb_group = QComboBox()
        self.cb_group.setMinimumWidth(150)
        self.cb_group.currentTextChanged.connect(self.refresh_table)
        bar.addWidget(self.cb_group)
        root.addLayout(bar)
        self.stack = QStackedWidget()
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["数据包名称", "分组", "微信账号", "提取时间", "数据规模", "备注"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setMinimumHeight(260)
        self.table.setColumnWidth(0, 220)
        self.table.setColumnWidth(1, 90)
        self.table.setColumnWidth(2, 170)
        self.table.setColumnWidth(3, 142)
        self.table.setColumnWidth(4, 230)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.cellDoubleClicked.connect(lambda *_: self._edit_selected())
        self.table.itemSelectionChanged.connect(self._update_actions)
        self.stack.addWidget(self.table)
        self.empty = _empty_state(
            "download", "还没有微信数据包",
            "先到「数据提取」添加一份微信数据。\n提取完成后，可以在这里重命名、分组和备注。",
            [_button("去提取微信数据", role="primary", slot=lambda: self.navigate.emit("extract"))])
        self.stack.addWidget(self.empty)
        root.addWidget(self.stack, 1)
        self.lbl_hint = _label("删除只会把数据包移出工作台与案件，不会删除本机原始报告与解密数据。", "wbTiny", True)
        root.addWidget(self.lbl_hint)

    def _groups(self) -> list[str]:
        return sorted({str(p.get("group") or "") for p in self.store.list_packages()} - {""})

    def refresh(self) -> None:
        pkgs = self.store.list_packages()
        self.lbl_count.setText(f"微信数据管理  ·  {len(pkgs)} 条数据包")
        old = self.cb_group.currentText() if self.cb_group.count() else "全部分组"
        self.cb_group.blockSignals(True)
        self.cb_group.clear()
        self.cb_group.addItem("全部分组")
        self.cb_group.addItem("未分组")
        for g in self._groups():
            self.cb_group.addItem(g)
        idx = self.cb_group.findText(old)
        self.cb_group.setCurrentIndex(max(0, idx))
        self.cb_group.blockSignals(False)
        self.stack.setCurrentIndex(0 if pkgs else 1)
        self.refresh_table()

    def refresh_table(self) -> None:
        q = self.ed_search.text().strip().lower()
        g = self.cb_group.currentText()
        pkgs = self.store.list_packages()
        rows = []
        for p in pkgs:
            hay = " ".join(str(p.get(k) or "") for k in
                           ("name", "account", "note", "group", "source_phone")).lower()
            if q and q not in hay:
                continue
            if g == "未分组" and str(p.get("group") or ""):
                continue
            if g not in ("全部分组", "未分组") and str(p.get("group") or "") != g:
                continue
            rows.append(p)
        self._rows = rows
        self.table.setRowCount(len(rows))
        for r, p in enumerate(rows):
            st = p.get("stats") or {}
            vals = [
                str(p.get("name") or "未命名数据"),
                str(p.get("group") or "未分组"),
                str(p.get("account_label") or p.get("account") or "-"),
                str(p.get("extracted_at") or "-"),
                f"{_fmt_num(st.get('messages'))} 消息 · {_fmt_num(st.get('contacts'))} 联系人 · {_fmt_num(st.get('sessions'))} 会话",
                str(p.get("note") or ""),
            ]
            for c, val in enumerate(vals):
                it = QTableWidgetItem(val)
                if c == 0:
                    it.setData(Qt.UserRole, p.get("id"))
                    f = it.font()
                    f.setBold(True)
                    it.setFont(f)
                it.setToolTip(val if c != 5 else str(p.get("note") or "（无备注）"))
                self.table.setItem(r, c, it)
            self.table.setRowHeight(r, 42)
        self._update_actions()

    def _selected(self) -> dict | None:
        row = self.table.currentRow()
        if row < 0 or row >= len(self._rows):
            return None
        return self._rows[row]

    def _update_actions(self) -> None:
        has = self._selected() is not None
        self.btn_edit.setEnabled(has)
        self.btn_delete.setEnabled(has)

    def _edit_selected(self) -> None:
        p = self._selected()
        if not p:
            return
        dlg = PackageEditDialog(self.store, p, self)
        if dlg.exec() == QDialog.Accepted:
            self.refresh()
            self.changed.emit()

    def _delete_selected(self) -> None:
        p = self._selected()
        if not p:
            return
        ret = QMessageBox.question(
            self, "移出工作台",
            f"把「{p.get('name')}」从工作台和已加入的案件中移除？\n\n"
            "原始报告、只读快照、解密数据不会被删除，之后仍可从已有报告重新导入。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ret != QMessageBox.Yes:
            return
        try:
            self.store.delete_package(str(p.get("id")))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "移除失败", f"{type(exc).__name__}: {exc}")
            return
        self.refresh()
        self.changed.emit()


# --------------------------------------------------------------------------- cases
class NewCaseDialog(QDialog):
    def __init__(self, store: WorkbenchStore, parent=None):
        super().__init__(parent)
        self.store = store
        self.case = None
        self.setWindowTitle("新建案件")
        self.setMinimumWidth(620)
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(10)
        root.addWidget(_label("新建案件", "wbH1"))
        root.addWidget(_label("一个案件可以加入一条或多条微信数据包。每条数据包都会被单独保存与查看。", "wbMuted", True))
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        grid.addWidget(_label("案件名称"), 0, 0)
        self.ed_name = QLineEdit()
        self.ed_name.setPlaceholderText("例如：某某专案-20261215")
        self.ed_name.setText("新案件 " + paths.app_version())
        grid.addWidget(self.ed_name, 0, 1, 1, 2)
        grid.addWidget(_label("缓存位置"), 1, 0)
        self.case_id = store.propose_case_id()
        self.default_cache = store.default_case_cache_dir(self.case_id)
        self.ed_cache = QLineEdit(str(self.default_cache))
        grid.addWidget(self.ed_cache, 1, 1)
        grid.addWidget(_button("选择…", slot=self._browse), 1, 2)
        root.addLayout(grid)
        root.addWidget(_label("案件的分析内容会缓存在这里。可以保留默认位置，也可以选择其他磁盘或目录。", "wbTiny", True))
        root.addWidget(_label(f"默认位置：{self.default_cache}", "wbTiny", True))
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(_button("取消", slot=self.reject))
        row.addWidget(_button("创建案件", role="primary", slot=self._accept))
        root.addLayout(row)

    def _browse(self) -> None:
        start = self.ed_cache.text().strip() or str(self.default_cache.parent)
        chosen = QFileDialog.getExistingDirectory(self, "选择案件缓存位置", start)
        if chosen:
            self.ed_cache.setText(chosen)

    def _accept(self) -> None:
        name = self.ed_name.text().strip()
        if not name:
            QMessageBox.warning(self, "案件名称为空", "请填写案件名称。")
            return
        cache = self.ed_cache.text().strip() or str(self.default_cache)
        try:
            self.case = self.store.create_case(name, cache_dir=cache, case_id=self.case_id)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "创建失败", f"{type(exc).__name__}: {exc}")
            return
        self.accept()


class AddPackagesDialog(QDialog):
    def __init__(self, packages: list[dict], parent=None):
        super().__init__(parent)
        self.packages = packages
        self.selected: list[str] = []
        self.setWindowTitle("加入微信数据")
        self.setMinimumSize(620, 440)
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(9)
        root.addWidget(_label("选择要加入案件的微信数据", "wbH1"))
        root.addWidget(_label("选择一条或多条。每条数据包会成为案件里单独的一行，并可在自己的工作栏中打开微信还原。", "wbMuted", True))
        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.NoSelection)
        for p in packages:
            st = p.get("stats") or {}
            it = QListWidgetItem(
                f"{p.get('name','')}    ·    {_fmt_num(st.get('messages'))} 消息 / "
                f"{_fmt_num(st.get('contacts'))} 联系人    ·    {p.get('extracted_at','')}"
            )
            it.setData(Qt.UserRole, p.get("id"))
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Unchecked)
            self.list.addItem(it)
        root.addWidget(self.list, 1)
        row = QHBoxLayout()
        btn_all = _button("全选 / 取消全选", role="ghost", slot=self._toggle_all)
        row.addWidget(btn_all)
        row.addStretch(1)
        row.addWidget(_button("取消", slot=self.reject))
        row.addWidget(_button("加入案件", role="primary", slot=self._accept))
        root.addLayout(row)

    def _toggle_all(self) -> None:
        target = Qt.Checked if any(it.checkState() == Qt.Unchecked for it in
                                    [self.list.item(i) for i in range(self.list.count())]) else Qt.Unchecked
        for i in range(self.list.count()):
            self.list.item(i).setCheckState(target)

    def _accept(self) -> None:
        self.selected = [self.list.item(i).data(Qt.UserRole)
                         for i in range(self.list.count())
                         if self.list.item(i).checkState() == Qt.Checked]
        if not self.selected:
            QMessageBox.information(self, "还没有选择", "请至少勾选一条微信数据包。")
            return
        self.accept()


class CaseDataRow(QFrame):
    opened = Signal(str)
    exported = Signal(str)
    removed = Signal(str)

    def __init__(self, package: dict, parent=None):
        super().__init__(parent)
        self.package = package
        self.setObjectName("wbRow")
        root = QVBoxLayout(self)
        root.setContentsMargins(15, 11, 15, 10)
        root.setSpacing(0)
        top = QHBoxLayout()
        top.setSpacing(11)
        ic = _icon_label("folder", "#2563eb", 22)
        ic.setFixedSize(32, 32)
        top.addWidget(ic)
        tv = QVBoxLayout()
        tv.setSpacing(2)
        name = str(package.get("name") or "未命名数据")
        titles = QHBoxLayout()
        titles.setSpacing(7)
        titles.addWidget(_label(name, "wbH2"))
        if package.get("last_export_zip"):
            titles.addWidget(_label("已导出还原包", "wbBadgeGreen"))
        else:
            titles.addWidget(_label("未导出", "wbBadgeAmber"))
        titles.addStretch(1)
        tv.addLayout(titles)
        st = package.get("stats") or {}
        grp = package.get("group") or "未分组"
        meta = (f"{grp}   ·   微信账号 {package.get('account') or '-'}   ·   提取 {package.get('extracted_at') or '-'}   ·   "
                f"{_fmt_num(st.get('messages'))} 消息 / {_fmt_num(st.get('contacts'))} 联系人 / {_fmt_num(st.get('sessions'))} 会话")
        tv.addWidget(_label(meta, "wbMuted", True))
        top.addLayout(tv, 1)
        self.btn_expand = _button("展开工作栏", slot=self._toggle)
        top.addWidget(self.btn_expand)
        btn_remove = _button("移出案件", role="link", slot=self._remove)
        top.addWidget(btn_remove)
        root.addLayout(top)
        self.workbar = QFrame()
        self.workbar.setObjectName("wbWorkbar")
        self.workbar.setVisible(False)
        wl = QVBoxLayout(self.workbar)
        wl.setContentsMargins(14, 11, 14, 13)
        wl.setSpacing(7)
        wl.addWidget(_label("工作栏  ·  这里的操作只作用于这一条微信数据包", "wbMuted"))
        tool = QFrame()
        tool.setObjectName("wbToolCard")
        tl = QHBoxLayout(tool)
        tl.setContentsMargins(14, 10, 14, 10)
        tl.setSpacing(12)
        ti = _icon_label("chat", "#2563eb", 26)
        ti.setFixedSize(36, 36)
        tl.addWidget(ti)
        ttv = QVBoxLayout()
        ttv.setSpacing(2)
        ttv.addWidget(_label("微信还原", "wbH2"))
        ttv.addWidget(_label("以电脑版微信 4.2.1.11 的熟悉界面，只读查看这份证据。支持搜索、切换会话与查看有数据的页面。",
                             "wbMuted", True))
        tl.addLayout(ttv, 1)
        self.btn_open = _button("打开微信还原", role="primary", slot=lambda: self.opened.emit(str(self.package.get("id"))))
        tl.addWidget(self.btn_open)
        self.btn_export = _button("导出微信还原包", slot=lambda: self.exported.emit(str(self.package.get("id"))))
        tl.addWidget(self.btn_export)
        wl.addWidget(tool)
        wl.addWidget(_label("只读规则：写操作、联网操作、缺失数据的入口在原位保留，点击后只给一句轻提示。", "wbTiny", True))
        root.addSpacing(9)
        root.addWidget(self.workbar)

    def _toggle(self) -> None:
        vis = not self.workbar.isVisible()
        self.workbar.setVisible(vis)
        self.btn_expand.setText("收起工作栏" if vis else "展开工作栏")

    def _remove(self) -> None:
        ret = QMessageBox.question(self, "移出案件",
                                   f"把「{self.package.get('name')}」从当前案件移出？\n数据包本身不会删除。",
                                   QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ret == QMessageBox.Yes:
            self.removed.emit(str(self.package.get("id")))


class CasePage(QWidget):
    changed = Signal()
    navigate = Signal(str)
    open_restore = Signal(str)
    export_package = Signal(str)

    def __init__(self, store: WorkbenchStore, parent=None):
        super().__init__(parent)
        self.store = store
        self._cases: list[dict] = []
        self._selected_case_id = ""
        self._build()
        self.refresh()

    def _build(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(28, 16, 28, 16)
        root.setSpacing(16)
        # left case list
        left = QFrame()
        left.setObjectName("wbCard")
        left.setFixedWidth(278)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(14, 14, 14, 14)
        ll.setSpacing(8)
        ll.addWidget(_label("案件", "wbH1"))
        self.lbl_case_count = _label("", "wbMuted")
        ll.addWidget(self.lbl_case_count)
        self.case_list = QListWidget()
        self.case_list.setObjectName("wbCaseList")
        self.case_list.currentItemChanged.connect(self._on_case_clicked)
        ll.addWidget(self.case_list, 1)
        self.btn_new_case = _button("新建案件", role="primary", slot=self._new_case)
        ll.addWidget(self.btn_new_case)
        root.addWidget(left)
        # right
        self.stack = QStackedWidget()
        self.empty = QFrame()
        self.empty.setObjectName("wbCard")
        el = QVBoxLayout(self.empty)
        el.addStretch(1)
        el.addWidget(_empty_state(
            "case", "还没有案件",
            "新建一个案件，把一条或多条微信数据包放在一起。\n每条数据包都能展开工作栏，打开「微信还原」。",
            [_button("新建案件", role="primary", slot=self._new_case)]))
        el.addStretch(1)
        self.stack.addWidget(self.empty)
        self.detail = QWidget()
        self.detail_layout = QVBoxLayout(self.detail)
        self.detail_layout.setContentsMargins(0, 0, 0, 0)
        self.detail_layout.setSpacing(10)
        self.stack.addWidget(self.detail)
        root.addWidget(self.stack, 1)

    def refresh(self) -> None:
        self._cases = self.store.list_cases()
        self.lbl_case_count.setText(f"共 {len(self._cases)} 个案件")
        self.case_list.blockSignals(True)
        self.case_list.clear()
        selected_row = -1
        for i, c in enumerate(self._cases):
            it = QListWidgetItem(str(c.get("name") or "未命名案件"))
            it.setData(Qt.UserRole, c.get("id"))
            n = len(c.get("packages") or [])
            it.setToolTip(f"{n} 条数据包 · {c.get('created_at','')}")
            self.case_list.addItem(it)
            if c.get("id") == self._selected_case_id:
                selected_row = i
        if selected_row < 0 and self._cases:
            selected_row = 0
        if selected_row >= 0:
            self.case_list.setCurrentRow(selected_row)
            self._selected_case_id = str(self._cases[selected_row].get("id"))
        else:
            self._selected_case_id = ""
        self.case_list.blockSignals(False)
        self._show_case()

    def _on_case_clicked(self, cur, prev=None) -> None:
        if cur is None:
            return
        self._selected_case_id = str(cur.data(Qt.UserRole) or "")
        self._show_case()

    def _show_case(self) -> None:
        cid = self._selected_case_id
        c = self.store.get_case(cid) if cid else None
        if not c:
            self.stack.setCurrentWidget(self.empty)
            return
        self.stack.setCurrentWidget(self.detail)
        _clear_layout(self.detail_layout)
        pkgs = self.store.case_packages(c)
        # header
        head = QHBoxLayout()
        head.setSpacing(10)
        name = str(c.get("name") or "未命名案件")
        hv = QVBoxLayout()
        hv.setSpacing(2)
        hv.addWidget(_label(name, "wbH1"))
        meta = f"创建于 {c.get('created_at','-')}   ·   {len(pkgs)} 条微信数据包   ·   缓存位置 {c.get('cache_dir','-')}"
        hv.addWidget(_label(meta, "wbMuted", True))
        head.addLayout(hv, 1)
        btn_open_cache = _button("打开缓存目录", role="ghost", slot=lambda: self._open_cache(c))
        head.addWidget(btn_open_cache)
        self.btn_add_data = _button("加入微信数据", role="primary", slot=self._add_data)
        head.addWidget(self.btn_add_data)
        self.detail_layout.addLayout(head)
        # hint strip
        if pkgs:
            self.detail_layout.addWidget(_label(
                "每条数据包展开「工作栏」后可选工具。首期唯一工具：微信还原（只读本地 HTML）；无效入口点击给轻提示。",
                "wbMuted", True))
        else:
            self.detail_layout.addWidget(_label("这个案件还没有微信数据包。点击右上角「加入微信数据」，从数据管理里选择。",
                                                "wbMuted", True))
        # rows scroll
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        wrap = QWidget()
        wl = QVBoxLayout(wrap)
        wl.setContentsMargins(0, 2, 4, 4)
        wl.setSpacing(10)
        if not pkgs:
            wl.addWidget(_empty_state(
                "folder", "案件里还没有数据",
                "点击「加入微信数据」，选择一条或多条已提取的微信数据包。",
                [_button("加入微信数据", role="primary", slot=self._add_data)]))
        for p in pkgs:
            row = CaseDataRow(p)
            row.opened.connect(self.open_restore.emit)
            row.exported.connect(self.export_package.emit)
            row.removed.connect(self._remove_from_case)
            wl.addWidget(row)
        wl.addStretch(1)
        scroll.setWidget(wrap)
        self.detail_layout.addWidget(scroll, 1)

    def _open_cache(self, case: dict) -> None:
        cache = str(case.get("cache_dir") or "")
        try:
            Path(cache).mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        if cache:
            _open_local(cache)

    def _new_case(self) -> None:
        dlg = NewCaseDialog(self.store, self)
        if dlg.exec() == QDialog.Accepted and dlg.case:
            self._selected_case_id = str(dlg.case.get("id"))
            self.refresh()
            self.changed.emit()

    def _add_data(self) -> None:
        cid = self._selected_case_id
        c = self.store.get_case(cid) if cid else None
        if not c:
            return
        pkgs = self.store.list_packages()
        have = {str(x.get("package_id")) for x in c.get("packages", [])}
        avail = [p for p in pkgs if str(p.get("id")) not in have]
        if not pkgs:
            ret = QMessageBox.question(self, "还没有微信数据",
                                       "还没有任何微信数据包。先到「数据提取」添加一份微信数据？",
                                       QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
            if ret == QMessageBox.Yes:
                self.navigate.emit("extract")
            return
        if not avail:
            QMessageBox.information(self, "已全部加入", "这个案件已经包含了当前所有微信数据包。")
            return
        dlg = AddPackagesDialog(avail, self)
        if dlg.exec() != QDialog.Accepted:
            return
        for pid in dlg.selected:
            try:
                self.store.add_package_to_case(cid, pid)
            except KeyError:
                continue
        self.refresh()
        self.changed.emit()

    def _remove_from_case(self, package_id: str) -> None:
        cid = self._selected_case_id
        if not cid:
            return
        try:
            self.store.remove_package_from_case(cid, package_id)
        except KeyError:
            return
        self.refresh()
        self.changed.emit()


# --------------------------------------------------------------------------- settings
class SettingsPage(QWidget):
    changed = Signal()
    navigate = Signal(str)

    def __init__(self, store: WorkbenchStore, parent=None):
        super().__init__(parent)
        self.store = store
        self._check_worker = None
        self._build()

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 16, 28, 16)
        root.setSpacing(13)
        # version card
        ver = QFrame()
        ver.setObjectName("wbCard")
        vl = QVBoxLayout(ver)
        vl.setContentsMargins(20, 16, 20, 16)
        vl.setSpacing(7)
        vl.addWidget(_label("版本与更新", "wbH1"))
        row = QHBoxLayout()
        row.setSpacing(12)
        row.addWidget(_label(f"当前版本  v{paths.app_version()}", "wbH2"))
        row.addWidget(_label("·  工作台 M1  ·  电脑版微信还原基准 4.2.1.11", "wbMuted"))
        row.addStretch(1)
        self.btn_update = _button("检查更新", role="primary", slot=self._check_update)
        row.addWidget(self.btn_update)
        vl.addLayout(row)
        self.lbl_update = _label("当前沿用 2.0.0 的更新策略：默认不联网、不自动更新；可手动检查。",
                                 "wbMuted", True)
        vl.addWidget(self.lbl_update)
        root.addWidget(ver)

        # restore standard
        rc = QFrame()
        rc.setObjectName("wbCard")
        rl = QVBoxLayout(rc)
        rl.setContentsMargins(20, 16, 20, 16)
        rl.setSpacing(7)
        rl.addWidget(_label("微信还原基准", "wbH1"))
        rl.addWidget(_label("· 界面参照：本机电脑版微信 4.2.1.11（锁定基准版本）", "wbBody"))
        rl.addWidget(_label("· 只读证据：写操作、联网、缺数据入口在原位保留；点击仅显示一句轻提示，不压暗、不挡视野。", "wbBody", True))
        rl.addWidget(_label("· 一个微信数据包 = 一个可独立打开的微信还原包 ZIP；不跨包、不做案件级合集。", "wbBody", True))
        root.addWidget(rc)

        # paths
        pc = QFrame()
        pc.setObjectName("wbCard")
        pl = QVBoxLayout(pc)
        pl.setContentsMargins(20, 16, 20, 16)
        pl.setSpacing(7)
        pl.addWidget(_label("数据与目录", "wbH1"))
        for name, p in [
            ("本机取证数据", str(self.store.home)),
            ("微信数据包 / 案件", str(self.store.root)),
            ("工作台版本", f"app/workbench  ·  {paths.__file__}"),
        ]:
            row = QHBoxLayout()
            row.setSpacing(8)
            lb = _label(name, "wbMuted")
            lb.setFixedWidth(140)
            row.addWidget(lb)
            row.addWidget(_label(p, "wbBody", True), 1)
            pl.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(_button("打开数据目录", role="ghost", slot=lambda: _open_local(self.store.home)))
        row.addWidget(_button("打开工作台目录", role="ghost", slot=lambda: _open_local(self.store.root)))
        row.addStretch(1)
        pl.addLayout(row)
        root.addWidget(pc)

        # legacy 2.0 full GUI entry (old features remain available)
        lc = QFrame()
        lc.setObjectName("wbCard")
        ll = QHBoxLayout(lc)
        ll.setContentsMargins(20, 14, 20, 14)
        lv = QVBoxLayout()
        lv.setSpacing(2)
        lv.addWidget(_label("旧版完整取证界面（2.0）", "wbH2"))
        lv.addWidget(_label("聊天记录、联系人、时间线、敏感线索、资金、报告、工具箱等旧页面仍然保留，可从这里打开旧版完整界面。新版工作台首期只接入「微信还原」。", "wbMuted", True))
        ll.addLayout(lv, 1)
        ll.addWidget(_button("打开旧版完整界面", slot=self._open_legacy))
        root.addWidget(lc)

        # guide
        gc = QFrame()
        gc.setObjectName("wbCard")
        gl = QHBoxLayout(gc)
        gl.setContentsMargins(20, 14, 20, 14)
        gv = QVBoxLayout()
        gv.setSpacing(2)
        gv.addWidget(_label("新手引导", "wbH2"))
        gv.addWidget(_label("第一次使用可以跟着引导走一遍：添加微信 → 命名 → 建案 → 微信还原 → 导出。",
                            "wbMuted", True))
        gl.addLayout(gv, 1)
        gl.addWidget(_button("重新显示引导", slot=self._show_guide))
        root.addWidget(gc)

        # additional info
        root.addWidget(_label("只读还原、本地处理。原始报告、只读快照、证据清单等仍由现有数据目录管理；工作台只保存数据包与案件的元数据。",
                              "wbTiny", True))
        root.addStretch(1)

    def _show_guide(self) -> None:
        self.store.set_guide_hidden(False)
        self.changed.emit()

    def _open_legacy(self) -> None:
        """Open the preserved 2.0.0 full GUI (old functions stay reachable)."""
        import subprocess
        import sys
        entry = self.store.home / "forensics_app.py"
        if not entry.is_file():
            QMessageBox.information(self, "旧版界面不可用",
                                    f"没有找到旧版入口：\n{entry}\n\n"
                                    "旧版功能文件仍保留在原安装目录；请重新安装或检查安装完整性。")
            return
        pyw = self.store.home / "runtime" / "pythonw.exe"
        py = pyw if pyw.is_file() else (self.store.home / "runtime" / "python.exe")
        if not py.is_file():
            py = Path(sys.executable)
        try:
            subprocess.Popen([str(py), str(entry)], cwd=str(self.store.home),
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "无法打开旧版界面", f"{type(exc).__name__}: {exc}")

    def _check_update(self) -> None:
        w = getattr(self, "_check_worker", None)
        if w is not None and w.isRunning():
            return
        try:
            from .. import updater
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "检查更新失败", f"无法加载更新组件：{type(exc).__name__}: {exc}")
            return
        self.btn_update.setEnabled(False)
        self.lbl_update.setText("正在检查更新…")
        w = updater.CheckWorker(self)
        self._check_worker = w
        w.done.connect(self._on_update_result)
        w.start()

    def _on_update_result(self, res: dict) -> None:
        self.btn_update.setEnabled(True)
        res = res or {}
        if not res.get("enabled"):
            self.lbl_update.setText("在线更新未启用；当前版本 v%s。" % paths.app_version())
            QMessageBox.information(
                self, "检查更新",
                "当前安装版未启用在线上传 / 自助更新通道。\n"
                "如需升级，请使用新版安装程序覆盖安装；已有报告、案件和密钥数据会保留。")
            return
        if res.get("error"):
            self.lbl_update.setText("检查更新失败")
            QMessageBox.warning(self, "检查更新失败", str(res.get("error")))
            return
        local = res.get("local", paths.app_version())
        if not res.get("newer"):
            self.lbl_update.setText("已是最新版本 v%s" % local)
            QMessageBox.information(self, "检查更新", "当前已是最新版本（v%s）。" % local)
            return
        self.lbl_update.setText(f"发现新版本 v{res.get('remote', '')}（当前 v{local}）")
        QMessageBox.information(
            self, "发现新版本",
            f"发现新版本 v{res.get('remote','')}。\n当前工作台以覆盖安装方式升级，已有数据会保留。")
