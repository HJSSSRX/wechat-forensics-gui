# -*- coding: utf-8 -*-
"""一键取证向导。

把「账号选择 / 新账号扫码登录 / 导出选项」放在一个可读的对话框里，
并根据账号是否已有密钥给出不同说明，避免旧版默认附加模式在新账号上必然失败的问题。
"""
from __future__ import annotations

import datetime
import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFrame, QGridLayout,
                               QHBoxLayout, QLabel, QLineEdit, QPushButton,
                               QToolButton, QVBoxLayout, QWidget)

from . import icons

TOOL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ForensicsWizard(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("开始取证")
        self.setModal(True)
        self.resize(720, 700)
        self.setMinimumWidth(680)
        self.args: list[str] = []
        self.result_summary: dict = {}

        self.accts: list[dict] = []
        try:
            import accounts
            self.accts = accounts.list_accounts()
            self.accts.sort(key=lambda a: a.get("created_at") or "", reverse=True)
        except Exception:  # noqa: BLE001
            self.accts = []

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(13)

        head = QHBoxLayout()
        head.setSpacing(12)
        badge = QLabel()
        badge.setObjectName("wizardBadge")
        badge.setAlignment(Qt.AlignCenter)
        badge.setFixedSize(44, 44)
        badge.setPixmap(icons.pixmap("shield", "#2563eb", 23))
        head.addWidget(badge)
        hv = QVBoxLayout()
        hv.setSpacing(2)
        ht = QLabel("开始一次取证")
        ht.setObjectName("dialogTitle")
        hv.addWidget(ht)
        hs = QLabel("选好账号后，程序会自动完成：提密钥 → 只读快照 → 解密 → 分析 → 报告。")
        hs.setObjectName("muted")
        hs.setWordWrap(True)
        hv.addWidget(hs)
        head.addLayout(hv, 1)
        root.addLayout(head)

        # ── 账号 ────────────────────────────────────────────────────────────
        card = QFrame()
        card.setObjectName("wizardCard")
        form = QGridLayout(card)
        form.setContentsMargins(16, 14, 16, 14)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(9)

        form.addWidget(self._field_label("取证账号"), 0, 0)
        self.combo = QComboBox()
        self.combo.setMinimumHeight(34)
        for a in self.accts:
            try:
                shown = accounts.display_name(a)
            except Exception:  # noqa: BLE001
                shown = a.get("wxid", "")
            self.combo.addItem(shown, a.get("wxid"))
        self.combo.addItem("＋ 新账号（重新登录微信）", None)
        # 没有已保存账号时显然应选“新账号”；有账号时默认选最近使用的一个
        if not self.accts:
            self.combo.setCurrentIndex(self.combo.count() - 1)
        self.combo.currentIndexChanged.connect(self._on_changed)
        form.addWidget(self.combo, 0, 1)

        self.lbl_label = self._field_label("账号备注名")
        self.edit_label = QLineEdit()
        self.edit_label.setPlaceholderText("例如：张三 / 我的工作微信")
        self.edit_label.setClearButtonEnabled(True)
        form.addWidget(self.lbl_label, 1, 0)
        form.addWidget(self.edit_label, 1, 1)
        self.lbl_label_hint = QLabel("用于在报告和案件里区分账号；留空会自动命名为「账号-日期时间」。")
        self.lbl_label_hint.setObjectName("muted")
        self.lbl_label_hint.setWordWrap(True)
        form.addWidget(self.lbl_label_hint, 2, 1)

        self.chk_fresh = QCheckBox("重新提取密钥（会重启微信，需重新扫码登录）")
        self.chk_fresh.toggled.connect(self._on_changed)
        form.addWidget(self.chk_fresh, 3, 1)

        self.lbl_state = QLabel("")
        self.lbl_state.setObjectName("wizardState")
        self.lbl_state.setWordWrap(True)
        self.lbl_state.setTextInteractionFlags(Qt.TextSelectableByMouse)
        root.addWidget(self.lbl_state)
        root.addWidget(card)

        # ── 导出选项 ────────────────────────────────────────────────────────
        sec = QLabel("取证与导出选项")
        sec.setObjectName("sectionTitle")
        root.addWidget(sec)

        opts = QFrame()
        opts.setObjectName("wizardCard")
        ol = QVBoxLayout(opts)
        ol.setContentsMargins(16, 12, 16, 12)
        ol.setSpacing(8)

        self.chk_evidence = QCheckBox("制作只读取证快照并记录 SHA-256 哈希")
        self.chk_evidence.setChecked(True)
        self.chk_evidence.setToolTip("先把 db_storage 复制到 evidence/ 并计算哈希，解密只读快照，不改动微信原数据。建议保持勾选。")
        ol.addLayout(self._option_row(self.chk_evidence, "推荐保持勾选；让证据来源可追溯。"))

        self.chk_media = QCheckBox("同时导出聊天多媒体（图片 / 语音 / 视频 / 文件）")
        self.chk_media.setToolTip("等价于原来的「10-导出多媒体」；较耗时，首次使用建议先不勾选。")
        ol.addLayout(self._option_row(self.chk_media, "较耗时；首次使用建议先不勾选，完成后再到工具箱单独导出。"))

        self.chk_redact = QCheckBox("对非本人身份脱敏")
        self.chk_redact.setToolTip("分析报告里把非本人的昵称、账号等替换为不可识别的标识。")
        ol.addLayout(self._option_row(self.chk_redact, "生成报告时隐藏他人的昵称、账号等身份信息。"))

        self.btn_more = QToolButton()
        self.btn_more.setText("更多选项")
        self.btn_more.setCheckable(True)
        self.btn_more.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.btn_more.setArrowType(Qt.RightArrow)
        self.btn_more.clicked.connect(self._toggle_more)
        ol.addWidget(self.btn_more, 0, Qt.AlignLeft)

        self.more_widget = QWidget()
        ml = QGridLayout(self.more_widget)
        ml.setContentsMargins(0, 2, 0, 0)
        ml.setHorizontalSpacing(10)
        ml.setVerticalSpacing(8)
        ml.addWidget(QLabel("操作人"), 0, 0)
        self.edit_operator = QLineEdit()
        self.edit_operator.setPlaceholderText("可选：写入审计日志与证据清单")
        ml.addWidget(self.edit_operator, 0, 1)
        self.chk_moments_media = QCheckBox("朋友圈导出时下载图片（需要联网）")
        self.chk_moments_media.setToolTip("仅影响朋友圈导出；会上网访问图片地址，部分旧图可能已失效。")
        ml.addWidget(self.chk_moments_media, 1, 1)
        self.more_widget.hide()
        ol.addWidget(self.more_widget)
        root.addWidget(opts)

        self.lbl_tip = QLabel("提示：取证过程中请保持微信登录并按提示操作。完成后报告与聊天记录会直接出现在本软件中，无需另外打开网页或命令行。")
        self.lbl_tip.setObjectName("muted")
        self.lbl_tip.setWordWrap(True)
        root.addWidget(self.lbl_tip)
        root.addStretch(1)

        foot = QHBoxLayout()
        foot.addStretch(1)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        foot.addWidget(btn_cancel)
        self.btn_start = QPushButton("开始取证")
        self.btn_start.setObjectName("primaryButton")
        self.btn_start.setProperty("role", "primary")
        self.btn_start.setIcon(icons.icon("play", "#ffffff", "#ffffff", 17))
        self.btn_start.setDefault(True)
        self.btn_start.clicked.connect(self._accept)
        foot.addWidget(self.btn_start)
        root.addLayout(foot)

        self._on_changed()

    # ------------------------------------------------------------------ 辅助
    @staticmethod
    def _field_label(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("fieldLabel")
        return lbl

    @staticmethod
    def _option_row(check: QCheckBox, hint: str) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(12)
        row.addWidget(check, 1)
        h = QLabel(hint)
        h.setObjectName("muted")
        h.setWordWrap(True)
        h.setMaximumWidth(250)
        row.addWidget(h, 0, Qt.AlignTop)
        return row

    def _toggle_more(self):
        show = self.btn_more.isChecked()
        self.more_widget.setVisible(show)
        self.btn_more.setArrowType(Qt.DownArrow if show else Qt.RightArrow)
        self.adjustSize()

    def _current_account(self) -> dict | None:
        wxid = self.combo.currentData()
        if not wxid:
            return None
        for a in self.accts:
            if a.get("wxid") == wxid:
                return a
        return {"wxid": wxid, "label": ""}

    def _on_changed(self, *_):
        acct = self._current_account()
        is_new = acct is None
        if is_new:
            self.chk_fresh.hide()
            self.lbl_label.show()
            self.edit_label.show()
            self.lbl_label_hint.show()
            self.edit_label.clear()
            self.edit_label.setPlaceholderText("例如：张三 / 我的工作微信")
            self._set_state(
                "warn",
                "新账号：程序会关闭并重新打开微信，请用手机扫码登录。"
                "请在 120 秒内完成登录，之后会自动继续；取证不会修改聊天原数据。")
            self.btn_start.setText("开始取证（需扫码登录）")
        else:
            self.chk_fresh.show()
            fresh = self.chk_fresh.isChecked()
            self.lbl_label.setVisible(fresh)
            self.edit_label.setVisible(fresh)
            self.lbl_label_hint.setVisible(fresh)
            if fresh:
                self.edit_label.setPlaceholderText(acct.get("label") or acct.get("wxid", ""))
                self.edit_label.setText(acct.get("label") or "")
                self._set_state(
                    "warn",
                    "将重新提取密钥：程序会重启微信并要求扫码登录；登录后自动继续。"
                    "旧报告和案件不会被删除，新报告会单独生成。")
                self.btn_start.setText("重新提密钥并取证")
            else:
                self._set_state(
                    "ok",
                    "已保存该账号的密钥。本次无需扫码，也不会重启微信；"
                    "程序会直接读取现有数据，制作新快照并生成新报告。")
                self.btn_start.setText("开始取证")
        self.btn_start.setIcon(icons.icon("play", "#ffffff", "#ffffff", 17))

    def _set_state(self, state: str, text: str):
        self.lbl_state.setProperty("state", state)
        self.lbl_state.setText(text)
        self.lbl_state.style().unpolish(self.lbl_state)
        self.lbl_state.style().polish(self.lbl_state)

    # ------------------------------------------------------------------ 提交
    def _accept(self):
        acct = self._current_account()
        is_new = acct is None
        fresh = is_new or self.chk_fresh.isChecked()
        wxid = None if is_new else acct.get("wxid")
        label = self.edit_label.text().strip() if (is_new or fresh) else ""
        if is_new and not label:
            label = "账号-" + datetime.datetime.now().strftime("%Y%m%d-%H%M")
        if not is_new and fresh and not label:
            label = (acct.get("label") or "").strip()

        args = ["-u", "oneclick.py", "--no-open", "--no-update-check"]
        if wxid:
            args += ["--wxid", str(wxid)]
        if label:
            args += ["--label", label]
        if fresh and not is_new:
            args.append("--fresh")
        if not self.chk_evidence.isChecked():
            args.append("--no-evidence")
        if self.chk_redact.isChecked():
            args.append("--redact")
        if self.chk_media.isChecked():
            args.append("--media")
        if self.chk_moments_media.isChecked():
            args.append("--moments-media")
        operator = self.edit_operator.text().strip()
        if operator:
            args += ["--operator", operator]

        self.args = args
        self.result_summary = {
            "new_account": is_new,
            "wxid": wxid or "",
            "label": label,
            "fresh": fresh,
            "media": self.chk_media.isChecked(),
            "redact": self.chk_redact.isChecked(),
            "evidence": self.chk_evidence.isChecked(),
        }
        self.accept()
