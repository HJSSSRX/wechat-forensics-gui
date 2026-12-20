# -*- coding: utf-8 -*-
"""QQ 解密数据 → 归一化 analysis.db（预留）。

QQ 侧（03 提取 QQ 密钥 / 04 解密 QQ 数据库）尚未跑通。
待 QQ 解密产物就绪后，参照 wechat_adapter.normalize() 实现同名接口，
把 QQ 的数据库结构映射到 contacts / sessions / messages 三张表，
统计层 / 报告层 / AI 叙事层即可零改动复用。

接口约定（与 wechat_adapter 对齐）：
    normalize(input_dir, analysis_db, owner=None, redact=False) -> dict
"""
from __future__ import annotations


def normalize(input_dir: str, analysis_db: str, owner: str | None = None,
              redact: bool = False) -> dict:
    raise NotImplementedError(
        "QQ adapter 尚未实现：请先跑通 03-提取QQ密钥 / 04-解密QQ数据库，"
        "再参照 analyze/wechat_adapter.py 补全本函数。"
    )
