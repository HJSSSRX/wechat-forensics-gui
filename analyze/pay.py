# -*- coding: utf-8 -*-
"""微信支付元数据抽取（general.db 三张表）。

微信 4.x 在 `general/general.db` 落了三张支付相关表，与消息正文里的转账 XML
（transfers.py）互补：

  - redEnvelopeTable：红包记录。**无金额**（红包金额本地不落库），有发送者 / 会话 /
    类型 / 领取状态；时间用 message_server_id 反查消息表 create_time。
  - transferTable：转账关系明细。含 pay_receiver / pay_payer / begin_transfer_time，
    金额经 transcation_id 回连 transfers.py 的流水（仅本人参与且有金额的 70/72 笔）。
  - groupPayTable：群收款（AA 收款）记录，仅 bill_no / 会话 / 时间。

方向规则（与 transfers.py 一致，owner 按 clean wxid 比较）：
  - redEnvelope：sender_user_name == owner → 发，否则 → 收。
  - transfer：pay_receiver == owner → 收，pay_payer == owner → 发，其余 → 第三方。

合规：本模块仅处理自有/授权账号本地库，密钥不外传、产物用毕即删。
"""
from __future__ import annotations

import glob
import os
import re
import sqlite3

from .transfers import _load_contacts, _display_of

HB_TYPE = {0: "普通红包", 1: "拼手气红包"}
HB_STATUS = {1: "正常", 2: "已领完", 3: "已过期", 4: "已退回"}
RECV_STATUS = {0: "未领取", 1: "已领取", 2: "已领取"}
PAY_SUB = {2: "转账", 3: "转账", 4: "已收款"}


def _clean_owner(owner: str | None) -> str:
    """目录名可能带 _hex4 后缀（wxid_xxx_81f8），消息/支付表里是 clean wxid。"""
    return re.sub(r"_[0-9a-f]{4}$", "", (owner or "").strip())


def _server_id_times(input_dir: str) -> dict[int, int]:
    """message_*.db 全部 Msg_% 表里 server_id → create_time 映射（供红包时间反查）。"""
    out: dict[int, int] = {}
    dbs = sorted(
        f for f in glob.glob(os.path.join(input_dir, "message", "message_*.db"))
        if not os.path.basename(f).startswith(("message_fts", "message_resource"))
    )
    for db in dbs:
        c = sqlite3.connect(db)
        try:
            tables = [t[0] for t in c.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%'"
            )]
        except sqlite3.OperationalError:
            c.close()
            continue
        for t in tables:
            try:
                for sid, ct in c.execute(
                        f'SELECT server_id, create_time FROM "{t}" '
                        f'WHERE server_id IS NOT NULL'):
                    if sid is not None and ct:
                        out[sid] = ct
            except sqlite3.OperationalError:
                continue
        c.close()
    return out


def extract(input_dir: str, owner: str | None = None,
            transfer_records: list[dict] | None = None) -> dict:
    """抽取三张支付表，返回 {red_envelopes, transfer_details, group_pays, summary}。"""
    owner = owner or ""
    owner_clean = _clean_owner(owner)
    names = _load_contacts(input_dir)

    def _is_owner(u: str | None) -> bool:
        return bool(u) and u in (owner, owner_clean)

    gdb = os.path.join(input_dir, "general", "general.db")
    red_envelopes: list[dict] = []
    transfer_details: list[dict] = []
    group_pays: list[dict] = []

    if not os.path.isfile(gdb):
        return {"red_envelopes": [], "transfer_details": [], "group_pays": [],
                "summary": {}}

    # 红包时间：message_server_id → create_time
    sid_time = _server_id_times(input_dir)

    # 转账金额：transcation_id → amount（回连 transfers.py 流水）
    amt_by_txn: dict[str, float] = {}
    for r in (transfer_records or []):
        if r.get("txn_id") and r.get("amount") is not None:
            amt_by_txn[r["txn_id"]] = r["amount"]

    c = sqlite3.connect(gdb)

    # 红包
    try:
        rows = c.execute(
            "SELECT message_server_id, session_name, sender_user_name, send_id, "
            "hb_status, hb_type, receive_status FROM redEnvelopeTable").fetchall()
    except sqlite3.OperationalError:
        rows = []
    for sid, sess, sender, send_id, hb_status, hb_type, recv_status in rows:
        direction = "发" if _is_owner(sender) else "收"
        cp_wxid = sess if direction == "发" else sender
        red_envelopes.append({
            "time": sid_time.get(sid),
            "direction": direction,
            "session": sess,
            "sender": sender,
            "counterparty_wxid": cp_wxid,
            "counterparty": _display_of(names, cp_wxid),
            "hb_type": HB_TYPE.get(hb_type, f"类型{hb_type}"),
            "hb_status": HB_STATUS.get(hb_status, f"状态{hb_status}"),
            "receive_status": RECV_STATUS.get(recv_status, f"领取{recv_status}"),
            "send_id": send_id,
        })

    # 转账关系明细
    try:
        rows = c.execute(
            "SELECT transcation_id, session_name, pay_sub_type, pay_receiver, "
            "pay_payer, begin_transfer_time FROM transferTable").fetchall()
    except sqlite3.OperationalError:
        rows = []
    for txn_id, sess, sub, pay_recv, pay_payer, begin_ts in rows:
        if _is_owner(pay_recv):
            direction = "收"
            cp_wxid = pay_payer
        elif _is_owner(pay_payer):
            direction = "发"
            cp_wxid = pay_recv
        else:
            direction = "第三方"
            cp_wxid = None
        transfer_details.append({
            "time": begin_ts,
            "direction": direction,
            "amount": amt_by_txn.get(txn_id),
            "pay_receiver": pay_recv,
            "pay_payer": pay_payer,
            "counterparty_wxid": cp_wxid,
            "counterparty": _display_of(names, cp_wxid),
            "txn_id": txn_id,
            "pay_sub_type": sub,
            "pay_sub_label": PAY_SUB.get(sub, f"子类{sub}"),
            "session": sess,
        })

    # 群收款
    try:
        rows = c.execute(
            "SELECT bill_no, session_name, message_create_time FROM groupPayTable"
        ).fetchall()
    except sqlite3.OperationalError:
        rows = []
    for bill_no, sess, ct in rows:
        group_pays.append({
            "time": ct,
            "session": sess,
            "counterparty_wxid": sess,
            "counterparty": _display_of(names, sess),
            "bill_no": bill_no,
        })

    c.close()

    # 排序 + 汇总
    red_envelopes.sort(key=lambda r: (r["time"] is None, r["time"] or 0))
    transfer_details.sort(key=lambda r: (r["time"] is None, r["time"] or 0))
    group_pays.sort(key=lambda r: (r["time"] is None, r["time"] or 0))

    own = [t for t in transfer_details if t["direction"] in ("收", "发")]
    summary = {
        "red_env_count": len(red_envelopes),
        "red_env_sent": sum(1 for r in red_envelopes if r["direction"] == "发"),
        "red_env_recv": sum(1 for r in red_envelopes if r["direction"] == "收"),
        "transfer_detail_count": len(transfer_details),
        "transfer_detail_own": len(own),
        "transfer_detail_third": len(transfer_details) - len(own),
        "group_pay_count": len(group_pays),
    }
    return {"red_envelopes": red_envelopes, "transfer_details": transfer_details,
            "group_pays": group_pays, "summary": summary}
