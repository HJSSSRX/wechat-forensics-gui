# -*- coding: utf-8 -*-
"""QSS and small visual helpers for the M0 workbench."""
from __future__ import annotations


QSS = """
* { outline: 0; }
QWidget { font-family: "Microsoft YaHei UI", "Segoe UI"; font-size: 13px; color: #1e293b; }
QMainWindow { background: #f3f6fb; }
QToolTip { background: #0f172a; color: #ffffff; border: 1px solid #334155; padding: 6px 8px; }

QFrame#wbSidebar { background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #0a1930, stop:1 #0d2340); border: none; }
QLabel#wbBrandTitle { color: #ffffff; font-size: 17px; font-weight: 700; }
QLabel#wbBrandSub { color: #8097b8; font-size: 10px; }
QLabel#wbSideLabel { color: #617a9e; font-size: 10px; font-weight: 600; letter-spacing: 2px; padding-left: 4px; }
QTreeWidget#wbNav { background: transparent; border: none; outline: 0; color: #c7d5e9; font-size: 14px; }
QTreeWidget#wbNav::item { padding: 12px 9px; border-radius: 10px; margin: 3px 6px; color: #c7d5e9; }
QTreeWidget#wbNav::item:hover { background: #172e50; color: #ffffff; }
QTreeWidget#wbNav::item:selected { background: #2563eb; color: #ffffff; font-weight: 600; }
QFrame#wbSideFoot { background: #0a172c; border: 1px solid #1b3458; border-radius: 10px; }
QLabel#wbSideFootTitle { color: #d5e1f2; font-size: 11px; font-weight: 600; }
QLabel#wbSideFootHint { color: #6f87a9; font-size: 10px; }
QFrame#wbSideGuide { background: #102b4d; border: 1px solid #21466d; border-radius: 10px; }
QLabel#wbSideGuideStep { color: #8ab7ff; font-size: 10px; font-weight: 700; }
QLabel#wbSideGuideTitle { color: #e6effb; font-size: 12px; font-weight: 600; }
QLabel#wbSideGuideDesc { color: #8fa8c7; font-size: 10px; }
QPushButton#wbSideGuideBtn { background: #1e4e8c; border: 1px solid #2d68b7; border-radius: 7px; color: #ffffff; font-size: 11px; padding: 6px 10px; }
QPushButton#wbSideGuideBtn:hover { background: #2b5fa4; border-color: #4f84c9; }

QFrame#wbTopBar { background: #f3f6fb; border: none; border-bottom: 1px solid #e1e8f1; }
QLabel#wbPageTitle { color: #0f172a; font-size: 24px; font-weight: 700; }
QLabel#wbPageSub { color: #6b7c93; font-size: 12px; }
QFrame#wbGuideBar { background: #edf5ff; border: 1px solid #c7dbf2; border-radius: 12px; }
QLabel#wbGuideStep { background: #dcebff; color: #1d5fbf; border-radius: 10px; padding: 5px 11px; font-size: 11px; font-weight: 700; }
QLabel#wbGuideTitle { color: #16477f; font-size: 13px; font-weight: 700; }
QLabel#wbGuideDesc { color: #526b8c; font-size: 11px; }
QPushButton#wbGuideSkip { background: transparent; border: none; color: #6b85a8; padding: 5px 7px; }
QPushButton#wbGuideSkip:hover { color: #1e40af; }
QFrame#wbSlimStatus { background: #edf2f8; border: none; border-top: 1px solid #e1e8f1; }
QLabel#wbStatus { color: #64748b; font-size: 11px; }
QLabel#wbStatusBrand { color: #2563eb; font-size: 11px; font-weight: 600; }
QStackedWidget#wbPages { background: transparent; }

QPushButton { background: #ffffff; border: 1px solid #d6dfeb; border-radius: 8px; padding: 7px 14px; color: #1e293b; font-weight: 500; }
QPushButton:hover { background: #f8fafc; border-color: #b8c7db; }
QPushButton:pressed { background: #eef3f9; }
QPushButton:disabled { color: #9aa8ba; background: #f1f5f9; border-color: #e2e8f0; }
QPushButton[role="primary"] { background: #2563eb; color: #ffffff; border: 1px solid #2563eb; font-weight: 600; padding: 8px 18px; }
QPushButton[role="primary"]:hover { background: #1d4ed8; border-color: #1d4ed8; }
QPushButton[role="primary"]:pressed { background: #1e40af; }
QPushButton[role="primary"]:disabled { background: #9bbcf6; border-color: #9bbcf6; color: #eff6ff; }
QPushButton[role="ghost"] { background: transparent; border-color: transparent; color: #1e40af; padding: 6px 8px; }
QPushButton[role="ghost"]:hover { background: #e7f0fd; }
QPushButton[role="danger"] { background: #ffffff; color: #b91c1c; border-color: #f0c4c4; }
QPushButton[role="danger"]:hover { background: #fff7f7; border-color: #e3a5a5; }
QPushButton[role="link"] { background: transparent; border: none; color: #2563eb; padding: 4px 2px; }
QPushButton[role="link"]:hover { color: #1d4ed8; }
QPushButton#wbBigAction { background: #ffffff; color: #1e40af; border: none; border-radius: 9px; padding: 10px 20px; font-weight: 700; }
QPushButton#wbBigAction:hover { background: #eff6ff; }
QPushButton#wbHeroSecondary { background: rgba(255,255,255,22); color: #ffffff; border: 1px solid rgba(255,255,255,82); border-radius: 9px; padding: 10px 18px; }
QPushButton#wbHeroSecondary:hover { background: rgba(255,255,255,42); }

QLineEdit, QComboBox { background: #ffffff; border: 1px solid #d6dfeb; border-radius: 8px; padding: 7px 10px; selection-background-color: #bfdbfe; selection-color: #0f172a; min-height: 18px; }
QLineEdit:focus, QComboBox:focus { border: 1px solid #3b82f6; }
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView { background: #ffffff; border: 1px solid #cbd5e1; outline: 0; selection-background-color: #dbeafe; selection-color: #0f172a; padding: 4px; }
QTextEdit { background: #ffffff; border: 1px solid #d6dfeb; border-radius: 8px; padding: 7px; }
QCheckBox { spacing: 8px; color: #334155; }
QCheckBox::indicator { width: 16px; height: 16px; }

QFrame#wbCard { background: #ffffff; border: 1px solid #e1e8f1; border-radius: 14px; }
QFrame#wbCardSoft { background: #f8fbff; border: 1px solid #dbe7f4; border-radius: 12px; }
QFrame#wbRow { background: #ffffff; border: 1px solid #dfe8f2; border-radius: 12px; }
QFrame#wbWorkbar { background: #f7faff; border: 1px solid #d6e4f3; border-radius: 10px; }
QFrame#wbToolCard { background: #ffffff; border: 1px solid #dce8f4; border-radius: 10px; }
QLabel#wbKicker { color: #2563eb; font-size: 10px; font-weight: 700; letter-spacing: 1px; }
QLabel#wbH1 { font-size: 20px; font-weight: 700; color: #0f172a; }
QLabel#wbH2 { font-size: 15px; font-weight: 700; color: #0f172a; }
QLabel#wbBody { color: #475569; font-size: 12px; }
QLabel#wbMuted { color: #7b8ba2; font-size: 11px; }
QLabel#wbTiny { color: #8b9bb0; font-size: 10px; }
QLabel#wbBadgeBlue { background: #e6f0ff; color: #1d4ed8; border-radius: 9px; padding: 4px 9px; font-size: 10px; font-weight: 600; }
QLabel#wbBadgeGreen { background: #e7f7ef; color: #17704d; border-radius: 9px; padding: 4px 9px; font-size: 10px; font-weight: 600; }
QLabel#wbBadgeAmber { background: #fff5dd; color: #8a5a0d; border-radius: 9px; padding: 4px 9px; font-size: 10px; font-weight: 600; }
QLabel#wbEmptyIcon { background: #eaf2ff; border-radius: 22px; }
QLabel#wbEmptyTitle { font-size: 17px; font-weight: 700; color: #172b45; }
QLabel#wbEmptyDesc { color: #6b7c93; font-size: 12px; }
QLabel#wbStatValue { font-size: 23px; font-weight: 700; color: #0f172a; }
QLabel#wbStatLabel { color: #7c8ba1; font-size: 10px; }

QFrame#wbHero { border-radius: 18px; background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #0d2b62, stop:0.58 #1750b8, stop:1 #2563eb); border: none; }
QLabel#wbHeroKicker { color: #a9c5ff; font-size: 10px; font-weight: 700; letter-spacing: 2px; }
QLabel#wbHeroTitle { color: #ffffff; font-size: 26px; font-weight: 700; }
QLabel#wbHeroDesc { color: #dce8ff; font-size: 13px; }
QLabel#wbHeroStepNum { color: #8fb8ff; font-size: 11px; font-weight: 700; }
QLabel#wbHeroStepText { color: #f1f6ff; font-size: 12px; }
QFrame#wbHeroPanel { background: rgba(255,255,255,18); border: 1px solid rgba(255,255,255,45); border-radius: 12px; }

QTableWidget, QTableView { background: #ffffff; alternate-background-color: #f9fbfd; border: 1px solid #dfe7f0; border-radius: 10px; gridline-color: #eef2f7; selection-background-color: #e3edff; selection-color: #0f172a; }
QTableWidget::item { padding: 7px 8px; border: none; }
QHeaderView::section { background: #f8fafc; border: none; border-bottom: 1px solid #e2e8f0; padding: 8px 8px; font-weight: 600; color: #64748b; font-size: 11px; }
QTableCornerButton::section { background: #f8fafc; border: none; }
QListWidget { background: #ffffff; border: 1px solid #dfe7f0; border-radius: 10px; outline: 0; padding: 4px; }
QListWidget::item { padding: 10px 10px; border-radius: 8px; color: #1e293b; }
QListWidget::item:hover { background: #f2f7fd; }
QListWidget::item:selected { background: #e3edff; color: #0f172a; }
QScrollArea { background: transparent; border: none; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #c7d3e2; border-radius: 4px; min-height: 28px; }
QScrollBar::handle:vertical:hover { background: #9cafc7; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: #c7d3e2; border-radius: 4px; min-width: 28px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QSplitter::handle { background: transparent; }
QDialog { background: #f8fafc; }
QProgressBar { background: #e2e8f0; border: none; border-radius: 4px; }
QProgressBar::chunk { background: #2563eb; border-radius: 4px; }
QPlainTextEdit { background: #0f172a; color: #d8e2f1; border: 1px solid #1e293b; border-radius: 10px; padding: 10px; }
QMenu { background: #ffffff; border: 1px solid #dbe4ef; border-radius: 8px; padding: 5px; }
QMenu::item { padding: 7px 20px 7px 12px; border-radius: 5px; }
QMenu::item:selected { background: #e8f1ff; color: #1d4ed8; }
"""


def set_role(button, role: str) -> None:
    button.setProperty("role", role)
    button.style().unpolish(button)
    button.style().polish(button)
