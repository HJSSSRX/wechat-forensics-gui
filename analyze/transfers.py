# -*- coding: utf-8 -*-
"""微信转账流水抽取。

读**原始解密库**（message/message_*.db，而非 analysis.db —— XML 细节在归一化时已被
`_extract_content` 丢弃），解析 type=49 subtype=2000 的 appmsg XML `<wcpayinfo>`，
产出结构化转账流水（时间 / 方向 / 金额 / 对方 / 单号 / 备注）。

关键事实（本机微信 4.1.15.13 实测）：
  - 正文 message_content 是 zstd 压缩（magic 28 B5 2F FD），解压后为 UTF-8 XML。
  - 金额在 `<feedesc>`，形如 `￥1500.00`（方向无关，收/发都带 `￥`）。
  - 方向**不能**看 `<des>`（永远是「收到转账X元」模板），要看：
        receiver_username == owner → 收（收到）
        否则                        → 发（发出）
  - 发：payer_username = owner、receiver_username = 对方（可能是群内成员，session 是群聊）。
    收：payer_username 常为空，对方 = session（1:1 会话）。
  - 单号：transcationid（微信支付单号）/ transferid（转账单号）/ paymsgid，取首个非空。
  - 备注：pay_memo；paysubtype 是转账子类（1/3），**不是**方向。
"""
from __future__ import annotations

import csv
import glob
import html
import os
import re
import sqlite3

from .wechat_adapter import _zstd_decompress

TYPE_TRANSFER = 49
SUBTYPE_TRANSFER = 2000      # 转账
SUBTYPE_PAY = 2001           # 红包 / 群收款（同 subtype，按 XML 区分）


def _grab(xml_text: str, *tags: str) -> str | None:
    """取首个命中 tag 的文本（容忍 CDATA），返回 strip 后的字符串或 None。"""
    for tag in tags:
        m = re.search(rf"<{tag}\b[^>]*>(.*?)</{tag}>", xml_text, re.S | re.I)
        if not m:
            continue
        v = m.group(1).strip()
        v = re.sub(r"^<!\[CDATA\[|\]\]>$", "", v)
        v = html.unescape(v).strip()
        if v:
            return v
    return None


def _amount_of(s: str | None) -> float | None:
    """从 `￥1500.00` / `[收到]1500.00` 等串中取金额。"""
    if not s:
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", s.replace(",", ""))
    if not m:
        return None
    try:
        return float(m.group())
    except ValueError:
        return None


def _parse_wcpayinfo(xml_text: str) -> dict:
    """解析一条转账 XML，返回字段 dict。"""
    out = {
        "amount": _amount_of(_grab(xml_text, "feedesc")),
        "receiver_username": _grab(xml_text, "receiver_username"),
        "payer_username": _grab(xml_text, "payer_username"),
        "txn_id": _grab(xml_text, "transcationid", "transferid", "paymsgid"),
        "transferid": _grab(xml_text, "transferid"),
        "begintransfertime": _grab(xml_text, "begintransfertime"),
        "paysubtype": _grab(xml_text, "paysubtype"),
        "memo": _grab(xml_text, "pay_memo"),
        "des": _grab(xml_text, "des"),
    }
    # 金额兜底：feedesc 缺失时从 des「收到转账1500.00元」抠
    if out["amount"] is None:
        out["amount"] = _amount_of(out["des"])
    return out


def _split_list(raw: str | None) -> list[list[str]]:
    """把 payerlist/receiverlist 拆成 [wxid, 金额分, 状态] 列表。

    形如 wxid_a,500,1|wxid_b,500,1，分隔符是竖线，字段是逗号。
    """
    if not raw:
        return []
    out = []
    for item in raw.split("|"):
        parts = [p.strip() for p in item.split(",")]
        if parts and parts[0]:
            out.append(parts)
    return out


def parse_group_pay(xml_text: str) -> dict | None:
    """解析群收款 appmsg（<wcpayinfo> 内带 <newaa>），非群收款返回 None。"""
    if "<newaa>" not in xml_text:
        return None
    scene = _grab(xml_text, "scenetext") or ""
    title = _grab(xml_text, "receivertitle", "sendertitle") or "群收款"
    billno = _grab(xml_text, "billno")
    if not billno:
        return None
    payers = _split_list(_grab(xml_text, "payerlist"))
    receivers = _split_list(_grab(xml_text, "receiverlist"))
    total_fen = 0
    paid = 0
    payer_map: dict[str, int] = {}
    for p in payers:
        wxid = p[0]
        try:
            fen = int(p[1]) if len(p) > 1 else 0
        except ValueError:
            fen = 0
        payer_map[wxid] = fen
        total_fen += fen
        if len(p) > 2 and p[2] == "1":
            paid += 1
    return {
        "billno": billno,
        "scene": scene,
        "title": title,
        "newaatype": _grab(xml_text, "newaatype"),
        "payer_map": payer_map,
        "pay_amount": round(total_fen / 100, 2),
        "payer_count": len(payer_map),
        "paid_count": paid,
        "receiver_wxids": [r[0] for r in receivers],
        "expire": _grab(xml_text, "invalidtime"),
    }


def _load_contacts(input_dir: str) -> dict[str, str]:
    """username → 显示名（备注 > 昵称 > 空）。"""
    names: dict[str, str] = {}
    db = os.path.join(input_dir, "contact", "contact.db")
    if not os.path.exists(db):
        return names
    c = sqlite3.connect(db)
    for table in ("contact", "stranger"):
        try:
            for u, remark, nick in c.execute(
                    f"SELECT username, remark, nick_name FROM {table}"):
                if not u:
                    continue
                names[u] = (remark or "").strip() or (nick or "").strip() or u
        except sqlite3.OperationalError:
            continue
    c.close()
    return names


def _display_of(names: dict[str, str], username: str | None) -> str | None:
    if not username:
        return None
    return names.get(username)


def extract(input_dir: str, owner: str | None = None) -> list[dict]:
    """遍历原始解密库，抽取全部转账流水（按时间升序，去重后一笔一条）。

    去重与方向规则（本机微信 4.1.15.13 实测，909 笔唯一单号验证）：
      - 一笔转账在库里落 1~2 条消息：paysubtype=1（转账动作，canonical）+
        paysubtype=3/4（已收款/退回确认）。按 transcationid 去重，只取 sub=1 那条
        （无 sub=1 才回退 sub=3/4）。
      - 方向看 canonical 条的 receiver_username/payer_username/发送者：
            receiver == owner                → 收
            payer == owner 或 sender == owner → 发
            其余（群内他人互转，owner 非当事方）→ 跳过
      - 对方：收=payer（空则 sender），发=receiver。
    """
    msg_dbs = sorted(
        f for f in glob.glob(os.path.join(input_dir, "message", "message_*.db"))
        if not os.path.basename(f).startswith(("message_fts", "message_resource"))
    )
    if not msg_dbs:
        return []

    # 全局 owner：优先入参，否则用首个有 Name2Id 的库 rowid=1（message_0.db 为准）
    if not owner:
        for db in msg_dbs:
            c = sqlite3.connect(db)
            try:
                r = c.execute("SELECT user_name FROM Name2Id WHERE rowid=1").fetchone()
            except sqlite3.OperationalError:
                r = None
            c.close()
            if r and r[0]:
                owner = r[0]
                break
    # owner 目录名可能带 _hex4 后缀（如 wxid_xxx_81f8），而消息里是 clean wxid
    owner = (owner or "").strip()
    owner_clean = re.sub(r"_[0-9a-f]{4}$", "", owner)

    def _is_owner(u: str | None) -> bool:
        return bool(u) and u in (owner, owner_clean)

    names = _load_contacts(input_dir)
    lts = [TYPE_TRANSFER | (SUBTYPE_TRANSFER << 32),
           TYPE_TRANSFER | (SUBTYPE_PAY << 32)]
    group_pays: list[dict] = []

    # 第一遍：按 txn_id 归集全部转账消息（含发送者，供 canonical 方向判断）
    import hashlib
    by_txn: dict[str, list[dict]] = {}
    for db in msg_dbs:
        c = sqlite3.connect(db)
        id_map: dict[int, str] = {}
        hash_to_u: dict[str, str] = {}
        try:
            for rid, u in c.execute("SELECT rowid, user_name FROM Name2Id"):
                if u:
                    id_map[rid] = u
                    hash_to_u[hashlib.md5(u.encode("utf-8")).hexdigest()] = u
        except sqlite3.OperationalError:
            pass
        tables = [t[0] for t in c.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%'"
        )]
        for t in tables:
            h = t[4:]
            session_u = hash_to_u.get(h, h)
            for lt in lts:
                for sender_id, mc, cc, ctime in c.execute(
                        f'SELECT real_sender_id, message_content, compress_content, '
                        f'create_time FROM "{t}" WHERE local_type=?', (lt,)):
                    data = mc if isinstance(mc, (bytes, bytearray)) else cc
                    data = _zstd_decompress(data) or data
                    if not isinstance(data, (bytes, bytearray)):
                        continue
                    try:
                        xml_text = data.decode("utf-8", errors="replace")
                    except Exception:
                        continue
                    if "<wcpayinfo>" not in xml_text:
                        continue
                    # 群收款：subtype 2001 里带 <newaa>
                    gp = parse_group_pay(xml_text)
                    if gp is not None:
                        gp["_sender"] = id_map.get(sender_id)
                        gp["_session"] = session_u
                        gp["_time"] = ctime
                        group_pays.append(gp)
                        continue
                    if lt != lts[0]:
                        continue          # 红包等其它 2001 消息不在此处理
                    p = _parse_wcpayinfo(xml_text)
                    if p["amount"] is None or not p["txn_id"]:
                        continue
                    p["_sender"] = id_map.get(sender_id)
                    p["_session"] = session_u
                    p["_sub"] = (p["paysubtype"] or "").strip()
                    by_txn.setdefault(p["txn_id"], []).append(p)
        c.close()

    # 第二遍：每笔取 canonical 条，判方向、去第三方
    records: list[dict] = []
    for txn_id, msgs in by_txn.items():
        # canonical 优先 paysubtype=1
        canonical = next((m for m in msgs if m["_sub"] == "1"), msgs[0])
        recv = canonical["receiver_username"]
        payer = canonical["payer_username"]
        sender = canonical["_sender"]
        if _is_owner(recv):
            direction = "收"
            cp_wxid = payer or sender
        elif _is_owner(payer) or _is_owner(sender):
            direction = "发"
            cp_wxid = recv
        else:
            # 群内他人互转（owner 非当事方），不计入本人流水
            continue
        if not cp_wxid:
            cp_wxid = canonical["_session"]
        t0 = canonical["begintransfertime"]
        ts = int(t0) if t0 and t0.isdigit() else None
        records.append({
            "time": ts,
            "direction": direction,
            "amount": canonical["amount"],
            "counterparty_wxid": cp_wxid,
            "counterparty": _display_of(names, cp_wxid),
            "txn_id": txn_id,
            "memo": canonical["memo"],
            "session": canonical["_session"],
            "paysubtype": canonical["_sub"],
        })

    # 群收款：本人是收款方（发起）或付款方时才计入本人流水
    for gp in group_pays:
        receiver = next((u for u in gp["receiver_wxids"] if _is_owner(u)), None)
        payer_own = next((u for u in gp["payer_map"] if _is_owner(u)), None)
        if receiver:
            direction = "收"
            amount = gp["pay_amount"]
            cp_wxid = gp["_session"]
        elif payer_own:
            direction = "发"
            amount = round(gp["payer_map"][payer_own] / 100, 2)
            cp_wxid = receiver or gp["_session"]
        else:
            continue
        memo_bits = [gp["title"]]
        if gp["payer_count"]:
            memo_bits.append(f'{gp["payer_count"]}人')
        if gp["paid_count"]:
            memo_bits.append(f'已付{gp["paid_count"]}')
        records.append({
            "time": gp["_time"],
            "direction": direction,
            "amount": amount,
            "counterparty_wxid": cp_wxid,
            "counterparty": _display_of(names, cp_wxid),
            "txn_id": gp["billno"],
            "memo": " · ".join(memo_bits),
            "session": gp["_session"],
            "paysubtype": "newaa",
            "kind": "群收款",
            "payer_count": gp["payer_count"],
            "paid_count": gp["paid_count"],
            "total_amount": gp["pay_amount"],
        })

    for r in records:
        r.setdefault("kind", "转账")

    records.sort(key=lambda r: (r["time"] is None, r["time"] or 0))
    return records


def to_csv(records: list[dict], path: str) -> None:
    """写 UTF-8 BOM CSV（Excel 直接打开不乱码）。"""
    import datetime
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["时间", "类型", "方向", "金额(元)", "对方", "对方账号", "单号", "备注", "会话"])
        for r in records:
            ts = r["time"]
            tstr = datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S") if ts else ""
            w.writerow([tstr, r.get("kind") or "转账", r["direction"],
                        f'{r["amount"]:.2f}',
                        r["counterparty"] or "", r["counterparty_wxid"] or "",
                        r["txn_id"] or "", r["memo"] or "", r["session"] or ""])


def summarize(records: list[dict]) -> dict:
    """聚合：总笔数 / 收、发笔数与合计金额。"""
    recv = [r for r in records if r["direction"] == "收"]
    sent = [r for r in records if r["direction"] == "发"]
    group = [r for r in records if (r.get("kind") or "") == "群收款"]
    return {
        "count": len(records),
        "group_pay_count": len(group),
        "recv_count": len(recv),
        "recv_amount": round(sum(r["amount"] for r in recv), 2),
        "send_count": len(sent),
        "send_amount": round(sum(r["amount"] for r in sent), 2),
    }
