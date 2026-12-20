# -*- coding: utf-8 -*-
"""分步操作向导：仅提取密钥 / 仅解密数据库。

原 Tk 界面和批处理入口提供「仅提密钥 / 仅解密 / 仅分析」的分步能力。GUI 安装版
保留这些步骤，放在「更多」菜单里，供进阶用户或排障时使用。
"""
from __future__ import annotations

import datetime
import glob
import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QFrame, QGridLayout,
                               QHBoxLayout, QLabel, QLineEdit, QPushButton,
                               QVBoxLayout)

from . import icons

TOOL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _saved_accounts() -> list[dict]:
    try:
        import accounts
        rows = accounts.list_accounts()
        rows.sort(key=lambda a: a.get("created_at") or "", reverse=True)
        return rows
    except Exception:  # noqa: BLE001
        return []


def _shown(acct: dict) -> str:
    try:
        import accounts
        return accounts.display_name(acct)
    except Exception:  # noqa: BLE001
        return acct.get("wxid", "")


class ExtractKeyDialog(QDialog):
    """仅提取密钥（走 oneclick 的提密钥链，但不进入解密/分析）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("仅提取密钥")
        self.setModal(True)
        self.resize(620, 480)
        self.args: list[str] = []
        self.accts = _saved_accounts()

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(12)

        t = QLabel("仅提取微信密钥")
        t.setObjectName("dialogTitle")
        root.addWidget(t)
        d = QLabel("只执行提密钥，不制作快照、不解密、不生成报告。"
                   "适合先单独提取密钥，或排查提密钥失败的问题。")
        d.setObjectName("muted")
        d.setWordWrap(True)
        root.addWidget(d)

        card = QFrame()
        card.setObjectName("wizardCard")
        form = QGridLayout(card)
        form.setContentsMargins(16, 14, 16, 14)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(9)
        la = QLabel("账号")
        la.setObjectName("fieldLabel")
        form.addWidget(la, 0, 0)
        self.combo = QComboBox()
        self.combo.setMinimumHeight(34)
        for a in self.accts:
            self.combo.addItem(_shown(a), a.get("wxid"))
        self.combo.addItem("＋ 新账号（重新登录微信）", None)
        if not self.accts:
            self.combo.setCurrentIndex(self.combo.count() - 1)
        self.combo.currentIndexChanged.connect(self._changed)
        form.addWidget(self.combo, 0, 1)
        lb = QLabel("账号备注名")
        lb.setObjectName("fieldLabel")
        form.addWidget(lb, 1, 0)
        self.edit_label = QLineEdit()
        self.edit_label.setPlaceholderText("例如：张三 / 我的工作微信（新账号留空会自动命名）")
        form.addWidget(self.edit_label, 1, 1)
        root.addWidget(card)

        self.lbl_state = QLabel("")
        self.lbl_state.setObjectName("wizardState")
        self.lbl_state.setProperty("state", "warn")
        self.lbl_state.setWordWrap(True)
        root.addWidget(self.lbl_state)

        note = QLabel("提示：提取密钥需要重启微信。新账号请在 120 秒内扫码登录；"
                      "已有密钥的账号也会重新提取并覆盖为该账号的新密钥。微信里未编辑完的内容请先保存。")
        note.setObjectName("muted")
        note.setWordWrap(True)
        root.addWidget(note)
        root.addStretch(1)

        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        row.addWidget(cancel)
        self.btn = QPushButton("提取密钥（需扫码）")
        self.btn.setProperty("role", "primary")
        self.btn.setIcon(icons.icon("play", "#ffffff", "#ffffff", 17))
        self.btn.clicked.connect(self._accept)
        row.addWidget(self.btn)
        root.addLayout(row)

        self._changed()

    def _changed(self, *_):
        a = None
        wxid = self.combo.currentData()
        if wxid:
            for x in self.accts:
                if x.get("wxid") == wxid:
                    a = x
                    break
        if a:
            # 切换账号时必须重置备注名，否则 B 账号会带上 A 的备注名被写入密钥文件
            self.edit_label.setText(a.get("label") or "")
            self.lbl_state.setText("已选择已保存账号：将重新提取该账号的密钥（会重启微信并需要扫码登录），"
                                   "成功后覆盖旧密钥，不会自动解密或分析。")
        else:
            self.edit_label.setText("")
            self.lbl_state.setText("新账号：程序会关闭并重新打开微信，请用手机扫码登录。"
                                   "请在 120 秒内完成，成功后密钥会保存到本机。")

    def _accept(self):
        wxid = self.combo.currentData()
        label = self.edit_label.text().strip()
        if not wxid and not label:
            label = "账号-" + datetime.datetime.now().strftime("%Y%m%d-%H%M")
        args = ["-u", "oneclick.py", "--extract-only", "--no-open", "--no-update-check"]
        if wxid:
            args += ["--wxid", str(wxid), "--fresh"]
        if label:
            args += ["--label", label]
        self.args = args
        self.accept()


class DecryptOnlyDialog(QDialog):
    """仅用已保存密钥解密数据库。优先使用最新的只读证据快照。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("仅解密数据库")
        self.setModal(True)
        self.resize(620, 430)
        self.args: list[str] = []
        self.accts = _saved_accounts()
        self._snapshot = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(12)

        t = QLabel("仅解密数据库")
        t.setObjectName("dialogTitle")
        root.addWidget(t)
        d = QLabel("使用已保存的密钥解密某账号的数据库，不重新提取密钥。"
                   "解密结果目录不是分析报告；随后可用「更多 → 仅分析 / 重新生成最新报告」。")
        d.setObjectName("muted")
        d.setWordWrap(True)
        root.addWidget(d)

        card = QFrame()
        card.setObjectName("wizardCard")
        form = QGridLayout(card)
        form.setContentsMargins(16, 14, 16, 14)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(9)
        la = QLabel("已保存密钥的账号")
        la.setObjectName("fieldLabel")
        form.addWidget(la, 0, 0)
        self.combo = QComboBox()
        self.combo.setMinimumHeight(34)
        for a in self.accts:
            self.combo.addItem(_shown(a), a.get("wxid"))
        if not self.accts:
            self.combo.addItem("（还没有已保存密钥的账号）", None)
        self.combo.currentIndexChanged.connect(self._changed)
        form.addWidget(self.combo, 0, 1)
        root.addWidget(card)

        self.lbl_state = QLabel("")
        self.lbl_state.setObjectName("wizardState")
        self.lbl_state.setWordWrap(True)
        root.addWidget(self.lbl_state)

        note = QLabel("解密只读取输入数据库，不修改原文件；但是直接读取微信正在写入的原始库时，"
                      "结果可能不一致。因此程序会优先使用 evidence 中最新的只读快照。")
        note.setObjectName("muted")
        note.setWordWrap(True)
        root.addWidget(note)
        root.addStretch(1)

        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        row.addWidget(cancel)
        self.btn = QPushButton("开始解密")
        self.btn.setProperty("role", "primary")
        self.btn.setIcon(icons.icon("play", "#ffffff", "#ffffff", 17))
        self.btn.clicked.connect(self._accept)
        row.addWidget(self.btn)
        root.addLayout(row)

        self._changed()

    def _find_latest_snapshot(self, wxid: str) -> str:
        root = os.path.join(TOOL_DIR, "evidence")
        if not wxid or not os.path.isdir(root):
            return ""
        best = ("", 0.0)
        try:
            names = os.listdir(root)
        except OSError:
            return ""
        for name in names:
            if not name.startswith(wxid + "_"):
                continue
            storage = os.path.join(root, name, "storage")
            if not os.path.isdir(storage):
                continue
            # 至少要有一个 .db 文件；同时优先最近生成的快照
            try:
                has_db = any(f.endswith(".db") for r, _d, fs in os.walk(storage) for f in fs)
                mt = os.path.getmtime(storage)
            except OSError:
                continue
            if has_db and mt > best[1]:
                best = (storage, mt)
        return best[0]

    def _changed(self, *_):
        wxid = self.combo.currentData()
        if not wxid:
            self._snapshot = ""
            self._set_state("warn", "还没有已保存密钥的账号。请先关闭本窗口，用「更多 → 仅提取密钥」"
                                    "或「开始取证」完成密钥提取。")
            self.btn.setEnabled(False)
            return
        self.btn.setEnabled(True)
        self._snapshot = self._find_latest_snapshot(wxid)
        if self._snapshot:
            self._set_state("ok", "将使用最新的只读证据快照：\n" + self._snapshot)
        else:
            self._set_state("warn", "没有找到该账号的证据快照。将读取微信原始 db_storage（不会修改原文件）；"
                                    "建议先完整执行一次「开始取证」以生成只读快照。")

    def _set_state(self, state: str, text: str):
        self.lbl_state.setProperty("state", state)
        self.lbl_state.setText(text)
        self.lbl_state.style().unpolish(self.lbl_state)
        self.lbl_state.style().polish(self.lbl_state)

    def _accept(self):
        wxid = self.combo.currentData()
        if not wxid:
            return
        args = ["-u", "wechat/decrypt_wechat_db.py", "--wxid", str(wxid)]
        if self._snapshot:
            args += ["--input", self._snapshot]
        self.args = args
        self.accept()
