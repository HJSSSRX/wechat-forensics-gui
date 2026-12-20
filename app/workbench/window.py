# -*- coding: utf-8 -*-
"""M0 workbench window: four-area shell + onboarding + pages."""
from __future__ import annotations

import os
import sys
import traceback

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QMainWindow, QMessageBox,
    QPushButton, QStackedWidget, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from .. import icons
from ..audit import log_event
from . import paths, theme
from .pages import CasePage, DataExtractPage, DataManagePage, SettingsPage
from .store import WorkbenchStore


PAGE_META = [
    ("extract", "数据提取", "download", "提取微信数据",
     "添加微信（扫码），生成一条可管理、可入案、可还原的微信数据包。"),
    ("manage", "数据管理", "folder", "微信数据管理",
     "给数据包重命名、分组、备注；删除只移出工作台，不动原始证据。"),
    ("cases", "案件", "case", "案件",
     "一条数据包是案件里的一行；展开工作栏，选择工具。"),
    ("settings", "设置", "settings", "设置",
     "版本与更新、还原基准、数据目录与新手引导。"),
]


class WorkbenchWindow(QMainWindow):
    def __init__(self, store: WorkbenchStore | None = None, page: str = ""):
        super().__init__()
        self.store = store or WorkbenchStore()
        self._version = paths.app_version()
        self.setWindowTitle(f"微信取证分析系统 v{self._version} · 工作台")
        ico = paths.app_icon()
        if ico:
            self.setWindowIcon(QIcon(ico))
        self.resize(1360, 880)
        self.setMinimumSize(1160, 740)
        self._pages: dict[str, QWidget] = {}
        self._meta: dict[str, tuple[str, str]] = {}
        self._guide_visible = False
        self._build()
        start = page or self._initial_page()
        self.navigate(start)
        self.refresh_guide()
        try:
            log_event("workbench_start", version=self._version)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        central = QWidget()
        central.setObjectName("body")
        outer = QHBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # sidebar
        side = QFrame()
        side.setObjectName("wbSidebar")
        side.setFixedWidth(232)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(0, 20, 0, 14)
        sl.setSpacing(0)
        bh = QHBoxLayout()
        bh.setContentsMargins(18, 0, 14, 0)
        bh.setSpacing(10)
        logo = QLabel()
        logo.setFixedSize(42, 42)
        if ico := paths.app_icon():
            logo.setPixmap(QIcon(ico).pixmap(40, 40))
        bh.addWidget(logo)
        bv = QVBoxLayout()
        bv.setSpacing(0)
        bv.addWidget(self._lb("微信取证分析系统", "wbBrandTitle"))
        bv.addWidget(self._lb(f"v{self._version}  ·  工作台", "wbBrandSub"))
        bh.addLayout(bv, 1)
        sl.addLayout(bh)
        sl.addSpacing(27)
        lab = self._lb("工 作 台", "wbSideLabel")
        lab.setContentsMargins(22, 0, 0, 4)
        sl.addWidget(lab)
        sl.addSpacing(2)

        self.nav = QTreeWidget()
        self.nav.setObjectName("wbNav")
        self.nav.setHeaderHidden(True)
        self.nav.setRootIsDecorated(False)
        self.nav.setIndentation(0)
        self.nav.setIconSize(QSize(20, 20))
        self.nav.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.nav.setFocusPolicy(Qt.NoFocus)
        self.nav.setFixedWidth(232)
        for key, label, icon_name, title, sub in PAGE_META:
            it = QTreeWidgetItem([label])
            it.setData(0, Qt.UserRole, key)
            it.setIcon(0, icons.icon(icon_name, "#8fa6c8", "#ffffff", 20))
            self.nav.addTopLevelItem(it)
        self.nav.currentItemChanged.connect(self._on_nav_changed)
        sl.addWidget(self.nav, 1)

        # side data card
        card = QFrame()
        card.setObjectName("wbSideFoot")
        cl = QHBoxLayout(card)
        cl.setContentsMargins(11, 9, 9, 9)
        cl.setSpacing(8)
        ic = QLabel()
        ic.setPixmap(icons.pixmap("shield", "#6ba6ff", 20))
        cl.addWidget(ic)
        cv = QVBoxLayout()
        cv.setSpacing(0)
        cv.addWidget(self._lb("本地离线 · 数据不出电脑", "wbSideFootTitle"))
        cv.addWidget(self._lb("仅限本人 / 已获授权账号", "wbSideFootHint"))
        cl.addLayout(cv, 1)
        wrap = QHBoxLayout()
        wrap.setContentsMargins(12, 10, 12, 0)
        wrap.addWidget(card)
        sl.addLayout(wrap)
        outer.addWidget(side)

        # right
        right = QWidget()
        right.setObjectName("wbContentRoot")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        top = QFrame()
        top.setObjectName("wbTopBar")
        tl = QHBoxLayout(top)
        tl.setContentsMargins(26, 14, 22, 12)
        tl.setSpacing(8)
        tv = QVBoxLayout()
        tv.setSpacing(2)
        self.lbl_page_title = QLabel("")
        self.lbl_page_title.setObjectName("wbPageTitle")
        tv.addWidget(self.lbl_page_title)
        self.lbl_page_sub = QLabel("")
        self.lbl_page_sub.setObjectName("wbPageSub")
        tv.addWidget(self.lbl_page_sub)
        tl.addLayout(tv, 1)
        self.btn_guide = self._btn("显示新手引导", "ghost", self._toggle_guide)
        tl.addWidget(self.btn_guide)
        rl.addWidget(top)

        # guide bar
        self.guide_bar = QFrame()
        self.guide_bar.setObjectName("wbGuideBar")
        self.guide_bar.setVisible(False)
        gl = QHBoxLayout(self.guide_bar)
        gl.setContentsMargins(14, 9, 12, 9)
        gl.setSpacing(10)
        self.guide_step = self._lb("新手引导 1 / 5", "wbGuideStep")
        self.guide_step.setFixedHeight(30)
        gl.addWidget(self.guide_step, 0, Qt.AlignVCenter)
        gv = QVBoxLayout()
        gv.setSpacing(1)
        self.guide_title = self._lb("", "wbGuideTitle")
        self.guide_desc = self._lb("", "wbGuideDesc")
        gv.addWidget(self.guide_title)
        gv.addWidget(self.guide_desc)
        gl.addLayout(gv, 1)
        self.btn_guide_action = self._btn("下一步", "primary", self._guide_action)
        self.btn_guide_action.setMinimumWidth(112)
        gl.addWidget(self.btn_guide_action)
        self.btn_guide_skip = QPushButton("跳过")
        self.btn_guide_skip.setObjectName("wbGuideSkip")
        self.btn_guide_skip.clicked.connect(self._guide_skip)
        gl.addWidget(self.btn_guide_skip)
        wrap_guide = QHBoxLayout()
        wrap_guide.setContentsMargins(26, 10, 26, 0)
        wrap_guide.addWidget(self.guide_bar)
        rl.addLayout(wrap_guide)

        # pages
        self.stack = QStackedWidget()
        self.stack.setObjectName("wbPages")
        self.page_extract = DataExtractPage(self.store)
        self.page_manage = DataManagePage(self.store)
        self.page_cases = CasePage(self.store)
        self.page_settings = SettingsPage(self.store)
        self._pages = {"extract": self.page_extract, "manage": self.page_manage,
                       "cases": self.page_cases, "settings": self.page_settings}
        self._meta = {key: (title, sub) for key, _l, _i, title, sub in PAGE_META}
        for key, _label, _icon, _title, _sub in PAGE_META:
            self.stack.addWidget(self._pages[key])
        rl.addWidget(self.stack, 1)

        self.page_extract.changed.connect(self._on_changed)
        self.page_manage.changed.connect(self._on_changed)
        self.page_cases.changed.connect(self._on_changed)
        self.page_settings.changed.connect(self._on_changed)
        self.page_extract.navigate.connect(self.navigate)
        self.page_manage.navigate.connect(self.navigate)
        self.page_cases.navigate.connect(self.navigate)
        self.page_settings.navigate.connect(self.navigate)
        self.page_cases.open_restore.connect(self.open_restore)
        self.page_cases.export_package.connect(self.export_restore_package)

        # slim status bar
        status = QFrame()
        status.setObjectName("wbSlimStatus")
        stl = QHBoxLayout(status)
        stl.setContentsMargins(26, 6, 22, 6)
        stl.setSpacing(8)
        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("wbStatus")
        stl.addWidget(self.lbl_status, 1)
        sb = QLabel("微信还原基准 4.2.1.11 · 只读")
        sb.setObjectName("wbStatusBrand")
        stl.addWidget(sb)
        rl.addWidget(status)
        outer.addWidget(right, 1)
        self.setCentralWidget(central)
        self._set_status("就绪。第一次使用，可以跟着顶部的新手引导走一遍。")

    @staticmethod
    def _lb(text: str, name: str = "") -> QLabel:
        lb = QLabel(text)
        if name:
            lb.setObjectName(name)
        return lb

    @staticmethod
    def _btn(text: str, role: str = "", slot=None) -> QPushButton:
        b = QPushButton(text)
        if role:
            b.setProperty("role", role)
        if slot is not None:
            b.clicked.connect(slot)
        return b

    # ------------------------------------------------------------------ nav
    def _initial_page(self) -> str:
        if self.store.guide_hidden():
            # With hidden guide, land where there is something to do.
            if not self.store.list_packages():
                return "extract"
            if not self.store.list_cases():
                return "manage"
            return "cases"
        g = self.store.guide_progress()
        return {"extract": "extract", "manage": "manage",
                "cases": "cases", "restore": "cases"}.get(g.get("target", ""), "extract")

    def _set_status(self, text: str) -> None:
        self.lbl_status.setText(str(text)[:300])

    def navigate(self, key: str) -> None:
        aliases = {"extract": "extract", "manage": "manage", "cases": "cases",
                   "settings": "settings", "提取": "extract", "数据提取": "extract",
                   "管理": "manage", "数据管理": "manage", "案件": "cases", "设置": "settings"}
        key = aliases.get(str(key or "").strip(), "extract")
        idx = [k for k, *_ in PAGE_META].index(key)
        self.stack.setCurrentIndex(idx)
        item = self.nav.topLevelItem(idx)
        if item is not None and self.nav.currentItem() is not item:
            self.nav.blockSignals(True)
            self.nav.setCurrentItem(item)
            self.nav.blockSignals(False)
        title, sub = self._meta[key]
        self.lbl_page_title.setText(title)
        self.lbl_page_sub.setText(sub)
        page = self._pages.get(key)
        if page is not None and hasattr(page, "refresh"):
            try:
                page.refresh()
            except Exception as exc:  # noqa: BLE001
                try:
                    log_event("workbench_page_refresh_failed", page=key,
                              error=f"{type(exc).__name__}: {exc}")
                except Exception:
                    pass
                self._set_status(f"{title}页面刷新失败：{type(exc).__name__}: {exc}")
        self.refresh_guide()

    def _on_nav_changed(self, cur, _prev) -> None:
        if cur is None:
            return
        key = str(cur.data(0, Qt.UserRole) or "extract")
        self.navigate(key)

    # ------------------------------------------------------------------ guide
    def _guide_action(self) -> None:
        g = self.store.guide_progress()
        target = g.get("target") or ""
        if target:
            self.navigate(target)
            if g.get("key") == "restore":
                self._set_status("请在案件里展开一条数据的工作栏，然后点击「打开微信还原」。")

    def _guide_skip(self) -> None:
        self.store.set_guide_hidden(True)
        self.refresh_guide()
        self._set_status("已隐藏新手引导；可在「设置」里重新显示。")

    def _toggle_guide(self) -> None:
        hidden = self.store.guide_hidden()
        self.store.set_guide_hidden(not hidden)
        self.refresh_guide()

    def refresh_guide(self) -> None:
        g = self.store.guide_progress()
        self.guide_step.setText(
            "新手引导 已完成" if g.get("key") == "done" else
            f"新手引导 {g.get('step', 1)} / {g.get('total', 5)}")
        self.guide_title.setText(str(g.get("title") or ""))
        self.guide_desc.setText(str(g.get("desc") or ""))
        target = g.get("target") or ""
        if target:
            self.btn_guide_action.setText(str(g.get("action") or "下一步"))
            self.btn_guide_action.setVisible(True)
            self.btn_guide_skip.setText("跳过")
        else:
            self.btn_guide_action.setVisible(False)
            self.btn_guide_skip.setText("收起")
        # Keep the completion bar until the user explicitly collapses it.
        show = not self.store.guide_hidden()
        self.guide_bar.setVisible(show)
        self._guide_visible = show
        self.btn_guide.setText("隐藏新手引导" if show else "显示新手引导")

    # ------------------------------------------------------------------ actions
    def _on_changed(self) -> None:
        self.refresh_guide()
        self._set_status("已更新。数据包与案件的变更已保存。")

    def open_restore(self, package_id: str) -> None:
        self._open_restore_impl(package_id)

    def _open_restore_impl(self, package_id: str) -> None:
        pkg = self.store.get_package(package_id)
        if not pkg:
            QMessageBox.warning(self, "数据包不存在", "这条微信数据包已被移出工作台。")
            return
        # 从已有报告导入的数据包没有媒体快照：先复用同账号现有快照；没有则
        # 自动补建媒体快照后再打开还原。否则用户选择“导入”后永远只能看到
        # 文字与“未包含媒体”的占位（这正是 2.2.0 反馈中的问题）。
        try:
            from . import restore_build
            if restore_build._find_media_snapshot(self.store, pkg) is None:
                reusable = self.store.find_compatible_media_snapshot(pkg)
                if reusable:
                    pkg = self.store.update_package(package_id, media_snapshot=reusable)
                else:
                    dec_ref = str(pkg.get("source_decrypted") or "")
                    dec = self.store.resolve(dec_ref) if dec_ref else None
                    if dec is not None and (dec / "message").is_dir():
                        self._start_restore_media_snapshot(pkg)
                        return
                    self._set_status("该数据包没有可用的解密目录，无法补建媒体快照；已打开文字还原。")
        except Exception:  # noqa: BLE001
            pass
        try:
            from .restore import open_restore_for_package
            path = open_restore_for_package(self.store, pkg)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "微信还原打开失败", f"{type(exc).__name__}: {exc}")
            try:
                log_event("workbench_restore_open_failed",
                          error=f"{type(exc).__name__}: {exc}")
            except Exception:
                pass
            return
        self._set_status(f"已打开微信还原：{pkg.get('name','')}（只读）· {path}")

    def _start_restore_media_snapshot(self, pkg: dict) -> None:
        """Build the missing media snapshot for an imported package, then open restore."""
        running = getattr(self, "_restore_media_task", None)
        if running is not None and getattr(running, "running", False):
            QMessageBox.information(self, "媒体快照正在生成", "当前数据包正在补建媒体快照，请等待完成。")
            return
        try:
            from ..task_dialog import TaskRunnerDialog
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "无法补建媒体快照", f"任务组件不可用：{exc}")
            return
        pid = str(pkg.get("id") or "")
        try:
            dec = self.store.resolve(str(pkg.get("source_decrypted") or ""))
            rep_ref = str(pkg.get("source_report") or "")
            rep = self.store.resolve(rep_ref) if rep_ref else None
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "无法补建媒体快照", f"找不到数据源：{exc}")
            return
        out = self.store.root / "media_snapshots" / pid
        if (out / "media" / "index.json").is_file():
            self._open_restore_impl(pid)
            return
        args = ["-u", "-m", "app.workbench.media_snapshot",
                "--decrypted-dir", str(dec), "--out-dir", str(out)]
        if rep is not None:
            args += ["--report-dir", str(rep)]
        md = TaskRunnerDialog(
            "正在补建完整媒体快照",
            "这个数据包是从已有报告导入的，还没有媒体快照。先为它补建图片、语音、视频、文件、表情、头像、"
            "朋友圈/收藏缓存及合并转发图片（约 2–5 分钟）；完成后会自动打开微信还原。",
            args, self,
            success_text="完整媒体快照已补建，马上打开微信还原。",
            view_label="打开微信还原",
        )
        self._restore_media_task = md

        def _done():
            try:
                md.close()
            except Exception:
                pass
            try:
                self.page_cases.refresh()
            except Exception:
                pass
            self._open_restore_impl(pid)

        def _ended(_ok):
            self._restore_media_task = None

        md.succeeded.connect(_done)
        md.ended.connect(_ended)
        md.show()
        md.start()

    def export_restore_package(self, package_id: str) -> None:
        pkg = self.store.get_package(package_id)
        if not pkg:
            QMessageBox.warning(self, "数据包不存在", "这条微信数据包已被移出工作台。")
            return
        try:
            from .restore import export_restore_package as _export
            out = _export(self.store, pkg, self)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导出微信还原包失败", f"{type(exc).__name__}: {exc}")
            try:
                log_event("workbench_export_failed",
                          error=f"{type(exc).__name__}: {exc}")
            except Exception:
                pass
            return
        if out:
            self._set_status(f"微信还原包已导出：{out}")
            try:
                self.page_cases.refresh()
            except Exception:
                pass
            self.refresh_guide()

    # ------------------------------------------------------------------ close/run
    def closeEvent(self, event) -> None:
        t = getattr(self.page_extract, "_active_task", None)
        if t is not None and getattr(t, "running", False):
            ret = QMessageBox.question(
                self, "任务仍在运行",
                "提取任务仍在运行。现在退出会中断任务，已写入的数据不会被自动清理。\n确定退出吗？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ret != QMessageBox.Yes:
                event.ignore()
                return
        event.accept()


def run(page: str = "") -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("微信取证分析系统 工作台")
    app.setApplicationDisplayName("微信取证分析系统 工作台")
    app.setApplicationVersion(paths.app_version())
    ico = paths.app_icon()
    if ico:
        app.setWindowIcon(QIcon(ico))
    app.setStyle("Fusion")
    app.setFont(QFont("Microsoft YaHei UI", 10))
    app.setStyleSheet(theme.QSS)

    def _excepthook(exc_type, exc_value, exc_tb):
        text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        try:
            log_event("workbench_ui_exception", error=text[-6000:])
        except Exception:
            pass
        try:
            QMessageBox.critical(
                None, "程序遇到问题",
                "工作台遇到一个未处理的错误，当前数据不会被删除。\n\n"
                f"{exc_type.__name__}: {exc_value}\n\n"
                "如果问题反复出现，请记录以上报错。")
        except Exception:
            pass

    sys.excepthook = _excepthook
    w = WorkbenchWindow(page=page)
    w.show()
    return app.exec()
