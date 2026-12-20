# -*- coding: utf-8 -*-
"""通用后台任务窗口：实时日志、进度、人话报错、完成后的下一步按钮。

用于「一键取证」和「仅重新分析」等耗时操作。任务在 QProcess 中运行，
界面不冻结；关闭窗口不会中断任务（可点「后台运行」）。
"""
from __future__ import annotations

import os
import re
import subprocess
import sys

from PySide6.QtCore import QProcess, QProcessEnvironment, Qt, Signal
from PySide6.QtGui import QFont, QTextCursor
from PySide6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QLabel,
                               QMessageBox, QPlainTextEdit, QProgressBar,
                               QPushButton, QSizePolicy, QVBoxLayout)

from . import icons
from .errmsg import friendly
from .audit import log_event

TOOL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PROGRESS_TEXT = {
    1: "正在准备并提取账号密钥…",
    2: "正在制作只读证据快照并计算哈希…",
    3: "正在解密数据库…",
    4: "正在归一化分析并生成报告…",
    5: "正在整理扩展资料…",
    6: "正在导出扩展资料…",
    7: "正在收尾…",
}


def kill_process_tree(proc) -> None:
    """结束 QProcess 及其全部子进程（Windows 用 taskkill /T；失败再退回 proc.kill）。

    oneclick 会再起 python.exe 子进程（提密钥、解密、分析）；只杀直系的 QProcess
    会在后台留下继续运行的子进程。关闭主窗口或停止任务时必须连同子进程一起结束。
    """
    if proc is None:
        return
    pid = 0
    try:
        if proc.state() != QProcess.NotRunning:
            pid = int(proc.processId() or 0)
    except Exception:  # noqa: BLE001
        pid = 0
    if pid and os.name == "nt":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           stdin=subprocess.DEVNULL, timeout=10, creationflags=flags)
        except Exception:  # noqa: BLE001
            pass
    try:
        if proc.state() != QProcess.NotRunning:
            proc.kill()
    except Exception:  # noqa: BLE001
        pass


class TaskRunnerDialog(QDialog):
    """用 QProcess 运行 `runtime/python.exe -u <args>`。"""

    succeeded = Signal()
    failed = Signal(int)
    view_requested = Signal()
    ended = Signal(bool)

    def __init__(self, title: str, subtitle: str, args: list[str], parent=None,
                 success_text: str = "任务已完成，数据已刷新。",
                 view_label: str = "查看分析结果"):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(False)
        self.setWindowModality(Qt.WindowModal)
        self.resize(800, 560)
        self.setMinimumSize(660, 460)
        self._args = list(args)
        self._success_text = success_text
        self._view_label = view_label
        self._done = False
        self._ok = False
        self._hinted = False
        self._buf = ""
        self._started = False
        self._last_phase = 0
        self._cancelled = False

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 18)
        root.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(12)
        badge = QLabel()
        badge.setObjectName("taskBadge")
        badge.setAlignment(Qt.AlignCenter)
        badge.setFixedSize(46, 46)
        badge.setPixmap(icons.pixmap("play", "#2563eb", 22))
        head.addWidget(badge)
        hv = QVBoxLayout()
        hv.setSpacing(2)
        ht = QLabel(title)
        ht.setObjectName("dialogTitle")
        hv.addWidget(ht)
        hs = QLabel(subtitle)
        hs.setObjectName("muted")
        hs.setWordWrap(True)
        hv.addWidget(hs)
        head.addLayout(hv, 1)
        root.addLayout(head)

        self.lbl_status = QLabel("准备中…")
        self.lbl_status.setObjectName("taskStatus")
        root.addWidget(self.lbl_status)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        root.addWidget(self.progress)

        self.hint_frame = QFrame()
        self.hint_frame.setObjectName("hintFrame")
        hf = QVBoxLayout(self.hint_frame)
        hf.setContentsMargins(13, 10, 13, 10)
        hf.setSpacing(3)
        self.lbl_hint_title = QLabel("")
        self.lbl_hint_title.setObjectName("hintTitle")
        hf.addWidget(self.lbl_hint_title)
        self.lbl_hint_body = QLabel("")
        self.lbl_hint_body.setObjectName("hintBody")
        self.lbl_hint_body.setWordWrap(True)
        hf.addWidget(self.lbl_hint_body)
        self.hint_frame.hide()
        root.addWidget(self.hint_frame)

        log_head = QHBoxLayout()
        lt = QLabel("运行日志")
        lt.setObjectName("sectionTitle")
        log_head.addWidget(lt)
        lh = QLabel("日志会完整保留在本窗口，便于排查")
        lh.setObjectName("muted")
        log_head.addWidget(lh)
        log_head.addStretch(1)
        root.addLayout(log_head)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.log.setFont(QFont("Consolas", 9))
        self.log.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.log.setPlaceholderText("正在启动…")
        root.addWidget(self.log, 1)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        self.lbl_hint = QLabel("取证期间请保持微信登录并按提示操作。")
        self.lbl_hint.setObjectName("muted")
        self.lbl_hint.setWordWrap(True)
        foot.addWidget(self.lbl_hint, 1)
        self.btn_stop = QPushButton("停止任务")
        self.btn_stop.setProperty("role", "danger")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self._stop)
        foot.addWidget(self.btn_stop)
        self.btn_bg = QPushButton("后台运行")
        self.btn_bg.setProperty("role", "ghost")
        self.btn_bg.setToolTip("隐藏本窗口，取证继续在后台执行；完成后会自动刷新数据")
        self.btn_bg.clicked.connect(self._background)
        foot.addWidget(self.btn_bg)
        self.btn_view = QPushButton("查看分析结果")
        self.btn_view.setProperty("role", "primary")
        self.btn_view.clicked.connect(self._view)
        self.btn_view.hide()
        foot.addWidget(self.btn_view)
        self.btn_close = QPushButton("关闭")
        self.btn_close.clicked.connect(self.reject)
        self.btn_close.setEnabled(False)
        foot.addWidget(self.btn_close)
        root.addLayout(foot)

        self.proc = QProcess(self)
        self.proc.setWorkingDirectory(TOOL_DIR)
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8")
        env.insert("PYTHONUTF8", "1")
        self.proc.setProcessEnvironment(env)
        self.proc.readyReadStandardOutput.connect(self._on_output)
        self.proc.finished.connect(self._on_finished)
        self.proc.errorOccurred.connect(self._on_error)

    # ------------------------------------------------------------------ 启动
    def start(self) -> bool:
        if self._started:
            return True
        self._started = True
        py = os.path.join(TOOL_DIR, "runtime", "python.exe")
        if not os.path.isfile(py):
            py = sys.executable
        self.proc.start(py, self._args)
        if not self.proc.waitForStarted(5000):
            self._on_error(QProcess.FailedToStart)
            return False
        self.btn_stop.setEnabled(True)
        return True

    @property
    def running(self) -> bool:
        return self._started and not self._done

    # ------------------------------------------------------------------ 输出
    def _on_output(self):
        raw = bytes(self.proc.readAllStandardOutput())
        text = raw.decode("utf-8", "replace")
        if not text:
            return
        self.log.moveCursor(QTextCursor.End)
        self.log.insertPlainText(text)
        self.log.moveCursor(QTextCursor.End)
        self._buf = (self._buf + text)[-30000:]
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if lines:
            self.lbl_status.setText(lines[-1][:130])
        self._update_progress()
        if not self._hinted:
            info = friendly(self._buf)
            if info:
                self._hinted = True
                self.hint_frame.show()
                self.lbl_hint_title.setText(info.get("title", ""))
                self.lbl_hint_body.setText(
                    f"原因：{info.get('cause', '')}\n怎么办：{info.get('action', '')}")
                try:
                    log_event("task_hint", title=info.get("title", ""))
                except Exception:  # noqa: BLE001
                    pass

    def _update_progress(self):
        # 兼容 oneclick 的 "===== 1/5 ..." / "===== 6/7 ..." 分步标题
        matches = list(re.finditer(r"=====\s*(\d+)\s*/\s*(\d+)[^=\n]*=====", self._buf))
        if not matches:
            if "完成" in self.lbl_status.text() or "DONE" in self.lbl_status.text():
                pass
            return
        m = matches[-1]
        idx, total = int(m.group(1)), max(1, int(m.group(2)))
        phase = min(7, max(1, idx if total >= 5 else int(idx * 7 / total)))
        if phase != self._last_phase:
            self._last_phase = phase
            self.progress.setRange(0, 100)
            self.progress.setValue(min(94, int(8 + (idx / total) * 86)))
            self.lbl_status.setText(PROGRESS_TEXT.get(phase, "正在执行…"))

    def _on_error(self, err):
        if self._done:
            return
        if err in (QProcess.FailedToStart, QProcess.Crashed):
            self._done = True
            self._ok = False
            self.progress.setRange(0, 100)
            self.progress.setValue(0)
            self.lbl_status.setText("无法启动后台任务")
            self._show_hint("无法启动任务", "内置运行环境可能不完整。",
                            "请重新运行安装程序修复，或把本窗口截图发给维护人员。")
            self.btn_bg.setEnabled(False)
            self.btn_bg.hide()
            self.btn_stop.setEnabled(False)
            self.btn_stop.hide()
            self.btn_close.setEnabled(True)
            try:
                log_event("task_start_failed", err=str(err))
            except Exception:  # noqa: BLE001
                pass
            self.ended.emit(False)

    def _show_hint(self, title: str, cause: str, action: str):
        self._hinted = True
        self.hint_frame.show()
        self.lbl_hint_title.setText(title)
        self.lbl_hint_body.setText(f"原因：{cause}\n怎么办：{action}")

    def _on_finished(self, code: int, _status=None):
        if self._done:
            return
        self._on_output()
        self._done = True
        self._ok = (int(code) == 0)
        self.progress.setRange(0, 100)
        self.btn_bg.setEnabled(False)
        self.btn_bg.hide()
        self.btn_stop.setEnabled(False)
        self.btn_stop.hide()
        self.btn_close.setEnabled(True)
        if self._cancelled:
            self._ok = False
            self.progress.setValue(0)
            self.lbl_status.setText("任务已停止")
            self.lbl_hint.setText("已按你的操作停止当前任务；已经写入磁盘的文件不会被自动清理。")
            self.btn_view.hide()
            try:
                self.log.moveCursor(QTextCursor.End)
                self.log.insertPlainText("\n[已停止] 用户取消了当前任务。\n")
                log_event("task_cancelled", args=" ".join(self._args))
            except Exception:  # noqa: BLE001
                pass
            self.ended.emit(False)
            return
        if self._ok:
            self.progress.setValue(100)
            self.lbl_status.setText("✓ " + self._success_text)
            self.lbl_hint.setText("")
            if self._view_label:
                self.btn_view.setText(self._view_label)
                self.btn_view.show()
            try:
                log_event("task_success", args=" ".join(self._args))
            except Exception:  # noqa: BLE001
                pass
            self.succeeded.emit()
            self.ended.emit(True)
        else:
            self.progress.setValue(0)
            self.lbl_status.setText(f"任务未完成（退出码 {code}）")
            self.lbl_hint.setText("请根据上方提示处理后重试；运行日志可用于进一步排查。")
            if not self._hinted:
                info = friendly(self._buf)
                if info:
                    self._show_hint(info.get("title", ""), info.get("cause", ""), info.get("action", ""))
                elif code in (1, 2, 3):
                    self._show_hint(
                        "一键取证没有完成",
                        "通常发生在提密钥、解密或分析其中一步。请查看上方运行日志的最后几行。",
                        "先点主窗口右上角「环境自检」，确认微信已登录、数据目录可读；"
                        "然后再试一次。如果仍然失败，请保留本窗口截图和日志。")
            try:
                log_event("task_failed", exit_code=int(code or 0), args=" ".join(self._args))
            except Exception:  # noqa: BLE001
                pass
            self.failed.emit(int(code))
            self.ended.emit(False)

    # ------------------------------------------------------------------ 按钮
    def _background(self):
        """隐藏窗口但保留进程；完成后 MainWindow 会刷新数据并在状态栏提示。"""
        self.hide()

    def _stop(self):
        if not self.running:
            return
        ret = QMessageBox.question(
            self, "停止当前任务",
            "确定要停止当前任务吗？\n\n"
            "若正在提密钥 / 解密，已经写入的证据快照、解密目录等不会自动清理；"
            "微信也可能需要你手动重新打开。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ret != QMessageBox.Yes:
            return
        self._cancelled = True
        self.btn_stop.setEnabled(False)
        self.btn_bg.setEnabled(False)
        self.lbl_status.setText("正在停止任务…")
        kill_process_tree(self.proc)

    def _view(self):
        self.view_requested.emit()
        self.accept()

    def closeEvent(self, event):
        if self.running:
            QMessageBox.information(
                self, "取证正在进行",
                "任务仍在后台运行。\n\n请等待完成；如果想先去处理别的事，可以点「后台运行」隐藏本窗口，"
                "或点「停止任务」中断。")
            event.ignore()
            return
        event.accept()
