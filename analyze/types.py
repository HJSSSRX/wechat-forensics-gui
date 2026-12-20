# -*- coding: utf-8 -*-
"""微信消息类型码表 + local_type 64 位解码。

local_type 为 64 位整数：
  type    = local_type & 0xFFFFFFFF   （低 32 位，经典消息类型）
  subtype = local_type >> 32           （高 32 位，子类型，主要对 type=49 有意义）
"""
from __future__ import annotations

MASK32 = 0xFFFFFFFF


def decode_local_type(raw: int) -> tuple[int, int]:
    """把原始 local_type 拆成 (type, subtype)。"""
    raw = int(raw) if raw is not None else 0
    return raw & MASK32, raw >> 32


# 经典消息类型（低 32 位）
TYPE_NAMES: dict[int, str] = {
    1: "文本",
    3: "图片",
    34: "语音",
    37: "好友验证",
    40: "系统提示",
    42: "名片",
    43: "视频",
    47: "表情",
    48: "位置",
    49: "应用消息",
    50: "音视频通话",
    51: "状态通知",
    62: "微信状态",
    66: "其他",
    10000: "系统消息",
    10002: "系统提醒",
}

# type=49（应用消息）的 subtype 含义（尽力而为，未确认的走默认分支）
SUBTYPE_49: dict[int, str] = {
    4: "音乐分享",
    5: "链接",
    6: "文件",
    8: "小程序卡片",
    19: "合并转发",
    33: "小程序",
    36: "视频号",
    51: "视频号",
    57: "引用/回复",
    62: "表情雨",
    2000: "转账",
    2001: "红包",
    2003: "群收款",
}

# 文本类消息（content 字段才有可读正文）；系统提示/提醒也把原文保留下来供检索与时间线
TEXT_LIKE = {1, 49, 37, 40, 42, 51, 10000, 10002}


def app_subtype_label(subtype: int, content: str = "") -> str:
    """app(49) 子类型的中文名。

    2001 同时用于普通红包与群收款：群收款正文带“群收款”字样（原始 XML 带
    <newaa>），而普通红包没有。只看 subtype 会把二者混为一谈，因此结合正文判断。
    """
    if subtype == 2001:
        return "群收款" if "群收款" in (content or "") else "红包"
    if subtype == 2003:
        return "群收款"
    return SUBTYPE_49.get(subtype, f"未命名(sub={subtype})")


def describe_type(raw: int) -> str:
    """返回人类可读的类型名。"""
    typ, sub = decode_local_type(raw)
    if typ == 49:
        return SUBTYPE_49.get(sub, f"应用消息(sub={sub})")
    return TYPE_NAMES.get(typ, f"未知({typ})")


def coarse_type(raw: int) -> str:
    """粗粒度分类，用于饼图/统计聚合。"""
    typ, _ = decode_local_type(raw)
    if typ == 1:
        return "文本"
    if typ == 3:
        return "图片"
    if typ == 34:
        return "语音"
    if typ == 43:
        return "视频"
    if typ == 47:
        return "表情"
    if typ == 49:
        return "应用消息"
    if typ in (50,):
        return "通话"
    if typ in (10000, 10002, 40, 51):
        return "系统"
    return "其他"


def display_name(username: str, nickname: str = "", remark: str = "") -> str:
    """可读显示名：备注/昵称 + 微信号。

    有备注或昵称（且不同于微信号）时显示「昵称（微信号）」；群聊/公众号等
    内部 id（含 @chatroom/@openim 后缀）只显示名称。否则仅显示微信号。
    """
    u = username or ""
    label = (remark or nickname or "").strip()
    if not label or label == u:
        return u
    if "@" in u:
        return label
    return f"{label}（{u}）"


def short_name(username: str, nickname: str = "", remark: str = "") -> str:
    """列表/图表短名：备注 > 昵称，不含微信号（仪表盘默认用这个）。"""
    u = username or ""
    label = (remark or nickname or "").strip()
    if not label or label == u:
        return u
    return label
