/* 仿真微信聊天查看器 — 纯原生 JS，零依赖。 */
"use strict";

const S = {
  account: null,   // 当前账号 owner
  accounts: [],    // 账号列表
  sessions: [],    // 会话列表
  cur: null,       // 当前会话 username
  curName: "",
  curKind: "person",
  msgs: [],        // 已加载消息（旧 → 新）
  hasMore: false,
  loading: false,
  filter: "all",
  tool: "search",
  hit: null,       // {time, id} 高亮目标
};

// ---------- 工具 ----------
function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g,
    c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function qs(obj) {
  return Object.entries(obj)
    .filter(([, v]) => v != null && v !== "")
    .map(([k, v]) => encodeURIComponent(k) + "=" + encodeURIComponent(v)).join("&");
}
async function api(path) {
  try {
    return await (await fetch(path)).json();
  } catch (e) {
    return { error: String(e) };
  }
}
function pad(n) { return n < 10 ? "0" + n : "" + n; }
function fmtTime(ts) {
  const d = new Date(ts * 1000);
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
function fmtFull(ts) {
  const d = new Date(ts * 1000);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ` +
    `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}
function dayKey(ts) {
  const d = new Date(ts * 1000);
  return `${d.getFullYear()}-${d.getMonth() + 1}-${d.getDate()}`;
}
function sameDay(a, b) {
  return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() &&
    a.getDate() === b.getDate();
}
function dateLabel(ts) {
  const d = new Date(ts * 1000), now = new Date();
  const s = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const day = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const diff = Math.round((s - day) / 86400000);
  if (diff === 0) return "今天";
  if (diff === 1) return "昨天";
  if (diff > 1 && diff < 7) return "星期" + "日一二三四五六"[d.getDay()];
  return `${d.getFullYear()}年${d.getMonth() + 1}月${d.getDate()}日`;
}
function sessTime(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000), now = new Date();
  if (sameDay(d, now)) return fmtTime(ts);
  if (sameDay(d, new Date(now - 86400000))) return "昨天";
  return `${d.getMonth() + 1}月${d.getDate()}日`;
}
function colorOf(s) {
  let h = 0;
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) % 360;
  return `hsl(${h},55%,52%)`;
}
function initialOf(s) {
  const t = String(s || "?").trim();
  return t ? t[0].toUpperCase() : "?";
}
function avatar(name, fallback) {
  const key = name || fallback || "?";
  const init = esc(initialOf(name || fallback));
  const un = (fallback || "").trim();
  let img = "";
  if (un && un !== "?" && un !== "对" && S.account) {
    const url = "/api/avatar?" + qs({ account: S.account, username: un });
    img = `<img class="ava-img" src="${url}" alt="" onerror="this.remove()">`;
  }
  return `<div class="ava" style="background:${colorOf(key)}">${init}${img}</div>`;
}
function highlight(text, kw) {
  const t = esc(text);
  const k = kw.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return t.replace(new RegExp(k, "gi"), m => `<mark>${m}</mark>`);
}

// ---------- 类型判断 ----------
function isSystem(t) {
  return t === 40 || t === 10000 || t === 10002 || t === 51;
}
function passFilter(m) {
  const f = S.filter;
  if (f === "all") return true;
  if (f === "image") return m.type === 3;
  if (f === "video") return m.type === 43;
  if (f === "voice") return m.type === 34;
  if (f === "file") return m.type === 49 && m.subtype === 6;
  if (f === "money") return m.type === 49 && [2000, 2001, 2003].includes(m.subtype);
  return true;
}
function parseAmt(c) {
  // 金额锚定「元」（或 ¥/￥），避免抓到 URL 里的数字
  const m = (c || "").match(/(?:¥|￥)?\s*(\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?)\s*元/);
  return m ? m[1].replace(/,/g, "") : "";
}

// ---------- 消息渲染 ----------
function voiceBody(m) {
  const ms = parseInt((m.content.match(/(\d+)ms/) || [])[1]);
  const sec = ms ? Math.round(ms / 1000) : 0;
  const heights = [4, 9, 6, 12, 8, 5, 10, 7, 11, 6, 9, 5, 8, 12, 7, 4, 10, 6];
  const bars = heights.map(h => `<i style="height:${h}px"></i>`).join("");
  return `<div class="voice"><span class="bars">${bars}</span>` +
    `<span class="dur">${sec ? sec + '"' : ""}</span></div>`;
}
function moneyBody(m) {
  const sub = m.subtype;
  const label = sub === 2001 ? "微信红包" : sub === 2003 ? "群收款" : "转账";
  const ico = sub === 2001 ? "🧧" : "💰";
  const cls = sub === 2001 ? "red" : "money";
  const amt = parseAmt(m.content);
  const desc = (m.content || "").split(" ｜ ").pop() || "";
  return `<div class="card ${cls}"><div class="c-ico">${ico}</div>` +
    `<div class="c-title">${label}</div>` +
    (amt ? `<div class="c-amt">¥${amt}</div>`
         : `<div class="c-desc">${esc(desc)}</div>`) + `</div>`;
}
function linkBody(m) {
  const p = (m.content || "").split(" ｜ ");
  const title = p[0] || "链接", url = p[1] || "", des = p[2] || "";
  return `<div class="link-card"><div class="l-title">🔗 ${esc(title)}</div>` +
    (url ? `<div class="l-url">${esc(url)}</div>` : "") +
    (des ? `<div class="c-desc">${esc(des)}</div>` : "") + `</div>`;
}
function bubbleBody(m) {
  const t = m.type, sub = m.subtype, c = m.content || "";
  if (t === 1) return `<div class="bub">${esc(c)}</div>`;
  if (t === 3) {
    const md5 = m.media_md5 || "";
    if (md5) {
      const src = "/api/image?" + qs({ account: S.account, md5 });
      return `<div class="bub img"><img class="msg-img" loading="lazy" data-md5="${md5}" src="${src}" alt="[图片]" title="点击查看大图"></div>`;
    }
    return `<div class="bub" title="${esc(c)}">🖼 [图片]</div>`;
  }
  if (t === 43) {
    const md5 = m.media_md5 || "";
    if (md5) {
      const src = "/api/video?" + qs({ account: S.account, md5 });
      return `<div class="bub video"><video class="msg-video" controls preload="metadata" src="${src}"></video></div>`;
    }
    return `<div class="bub" title="${esc(c)}">🎬 [视频]</div>`;
  }
  if (t === 34) return `<div class="bub" title="${esc(c)}">${voiceBody(m)}</div>`;
  if (t === 42) return `<div class="bub">👤 ${esc(c || "[名片]")}</div>`;
  if (t === 49) {
    if (sub === 6) {
      const name = m.media_name || (c.replace(/^\[文件\]\s*/, "") || "文件").trim();
      if (m.media_name) {
        const href = "/api/file?" + qs({ account: S.account, name: m.media_name });
        return `<div class="card file"><div class="c-ico">📎</div>` +
          `<div class="c-title">${esc(name)}</div>` +
          `<a class="c-dl" href="${href}" download>⬇ 下载</a></div>`;
      }
      return `<div class="card file"><div class="c-ico">📎</div>` +
        `<div class="c-title">${esc(name)}</div></div>`;
    }
    if ([2000, 2001, 2003].includes(sub)) return moneyBody(m);
    if ([5, 8, 33, 36, 51].includes(sub)) return linkBody(m);
    if (sub === 19) return `<div class="bub">📦 [合并转发]</div>`;
    return `<div class="bub">${esc(c || "[应用消息]")}</div>`;
  }
  const labels = { 37: "[好友验证]", 47: "[表情]", 48: "[位置]", 50: "[通话]", 62: "[状态]" };
  if (labels[t]) return `<div class="bub">${esc(labels[t])}</div>`;
  return `<div class="bub">${esc(c || "[消息]")}</div>`;
}
function msgHTML(m) {
  if (isSystem(m.type)) {
    return `<div class="msg sys" data-id="${m.id}"><div class="sys-text">` +
      `${esc(m.content || "[系统消息]")}</div></div>`;
  }
  const isOut = m.out;
  const cls = "msg" + (isOut ? " out" : "") + (isHit(m) ? " hit-target" : "");
  const sender = (!isOut && S.curKind === "group" && m.sender_name)
    ? `<div class="sender">${esc(m.sender_name)}</div>` : "";
  return `<div class="${cls}" data-id="${m.id}" data-time="${m.time}">` +
    `${avatar(m.sender_name || m.sender || (isOut ? S.account : "对"), m.sender)}` +
    `<div class="box">${sender}${bubbleBody(m)}` +
    `<div class="time">${fmtFull(m.time)}</div></div></div>`;
}
function isHit(m) {
  if (!S.hit) return false;
  if (S.hit.id != null) return m.id === S.hit.id;
  return m.time === S.hit.time;
}
function buildMsgsHTML() {
  const filtered = S.msgs.filter(passFilter);
  let html = "", lastDay = "";
  for (const m of filtered) {
    const day = dayKey(m.time);
    if (day !== lastDay) {
      lastDay = day;
      html += `<div class="divider"><span>${dateLabel(m.time)}</span></div>`;
    }
    html += msgHTML(m);
  }
  if (!filtered.length) {
    return `<div class="empty">${S.cur ? "（该筛选下暂无消息，可向上滚动加载更早）" : "请选择左侧会话"}</div>`;
  }
  return html;
}
function isAtBottom(el) {
  return el.scrollHeight - el.scrollTop - el.clientHeight < 40;
}
function render() {
  const body = document.getElementById("chatBody");
  const wasBottom = isAtBottom(body);
  const prevScrollH = body.scrollHeight, prevTop = body.scrollTop;
  body.innerHTML = buildMsgsHTML();
  if (S.hit) {
    const el = body.querySelector(".hit-target");
    if (el) el.scrollIntoView({ block: "center" });
  } else if (wasBottom) {
    body.scrollTop = body.scrollHeight;
  } else if (prevScrollH) {
    body.scrollTop = prevTop + (body.scrollHeight - prevScrollH);
  }
}

// ---------- 数据加载 ----------
async function loadSessions() {
  const d = await api("/api/sessions?" + qs({ account: S.account }));
  S.sessions = d.sessions || [];
  renderSessions();
}
function renderSessions() {
  const list = document.getElementById("sessList");
  const kw = (document.getElementById("sessFilter").value || "").trim().toLowerCase();
  const sess = S.sessions.filter(s =>
    !kw || (s.name || "").toLowerCase().includes(kw) ||
    (s.username || "").toLowerCase().includes(kw));
  if (!sess.length) {
    list.innerHTML = `<div class="empty">无会话</div>`;
    return;
  }
  list.innerHTML = sess.map(s => {
    const act = s.username === S.cur ? " active" : "";
    const prev = (s.preview_out ? "我：" : "") + (s.preview || "");
    return `<div class="sess-item${act}" data-u="${esc(s.username)}">` +
      `${avatar(s.name, s.username)}<div class="meta">` +
      `<div class="row1"><span class="name">${esc(s.name)}</span>` +
      `<span class="time">${sessTime(s.last_time)}</span></div>` +
      `<div class="row2"><span class="preview">${esc(prev)}</span></div>` +
      `</div></div>`;
  }).join("");
  list.querySelectorAll(".sess-item").forEach(el =>
    el.addEventListener("click", () => openSession(el.dataset.u)));
}
async function loadMsgs(cursor, prepend) {
  if (S.loading) return;
  S.loading = true;
  try {
    const d = await api("/api/messages?" + qs({
      account: S.account, session: S.cur, limit: 60,
      before_ts: cursor.before_ts, before_rowid: cursor.before_rowid,
    }));
    if (!d.messages) return;
    if (prepend) {
      const ids = new Set(S.msgs.map(m => m.id));
      S.msgs = d.messages.filter(m => !ids.has(m.id)).concat(S.msgs);
    } else {
      S.msgs = d.messages;
    }
    S.hasMore = d.has_more;
    render();
  } finally {
    S.loading = false;
  }
}
async function openSession(username, opts = {}) {
  S.cur = username;
  const s = S.sessions.find(x => x.username === username);
  S.curName = s ? s.name : username;
  S.curKind = s ? s.kind : "person";
  S.msgs = [];
  S.hit = opts.focusTime ? { time: opts.focusTime, id: opts.focusId } : null;
  renderHeader();
  renderSessions();
  if (opts.focusTime) {
    await loadMsgs({ before_ts: opts.focusTime + 1, before_rowid: 99999999999999 }, false);
  } else {
    await loadMsgs({}, false);
  }
}
function renderHeader() {
  const head = document.getElementById("chatHead");
  if (!S.cur) {
    head.innerHTML = `<span class="name">请选择会话</span>`;
    return;
  }
  const s = S.sessions.find(x => x.username === S.cur);
  const cnt = s ? s.msg_count : "";
  head.innerHTML = `<span class="name">${esc(S.curName)}</span>` +
    (cnt ? `<span class="count">${cnt} 条消息</span>` : "");
}

// ---------- 右栏工具 ----------
function renderTool() {
  const panel = document.getElementById("toolPanel");
  const t = S.tool;
  if (t === "search") {
    panel.innerHTML = `<div class="search-box"><input id="q" placeholder="关键词（跨会话检索）">` +
      `<button class="primary" id="doSearch">搜索</button></div>` +
      `<div class="search-stats" id="searchStats"></div><div id="searchResults"></div>`;
    const q = document.getElementById("q");
    q.addEventListener("keydown", e => { if (e.key === "Enter") doSearch(); });
    document.getElementById("doSearch").addEventListener("click", doSearch);
  } else if (t === "money") {
    panel.innerHTML = `<div class="search-stats" id="transferStats"></div><div id="transferList"></div>` +
      `<h3 class="pay-h">🧧 红包记录</h3><div class="search-stats" id="hbStats"></div><div id="hbList"></div>` +
      `<h3 class="pay-h">👥 群收款</h3><div id="gpList"></div>` +
      `<h3 class="pay-h">💸 转账明细</h3><div class="search-stats" id="tdStats"></div><div id="tdList"></div>`;
    loadTransfers();
    loadPay();
  } else if (t === "image" || t === "file") {
    panel.innerHTML = `<div class="search-stats" id="mediaStats"></div><div id="mediaList"></div>`;
    loadMedia(t);
  } else if (t === "deep") {
    panel.innerHTML = `<div class="deep-box">` +
      `<p>打开完整分析仪表盘<br>（关系网 · 行为画像 · 时间线 · 关键词聚类）</p>` +
      `<button id="btnOpenReport">📊 打开深度分析</button></div>`;
    document.getElementById("btnOpenReport").addEventListener("click", openReport);
  }
}
function mediaIco(kind, it) {
  if (kind === "money") return it.subtype === 2001 ? "🧧" : "💰";
  if (kind === "image") return "🖼";
  if (kind === "file") return "📎";
  return "📄";
}
function mediaLabel(kind, it) {
  if (kind === "file") return (it.content || "").replace(/^\[文件\]\s*/, "") || "文件";
  if (kind === "money") return it.content || "资金";
  if (kind === "image") return it.content || "[图片]";
  return it.content || "";
}
async function loadMedia(kind) {
  const list = document.getElementById("mediaList");
  if (!S.cur) {
    list.innerHTML = `<div class="empty">请先选择左侧会话</div>`;
    return;
  }
  const d = await api("/api/media?" + qs({ account: S.account, session: S.cur, type: kind, limit: 500 }));
  const items = d.items || [];
  document.getElementById("mediaStats").textContent = `共 ${items.length} 条（最多 500）`;
  if (!items.length) {
    list.innerHTML = `<div class="empty">该会话无此类型消息</div>`;
    return;
  }
  list.innerHTML = items.map(it =>
    `<div class="media-item" data-id="${it.id}" data-time="${it.time}">` +
    `<span class="m-ico">${mediaIco(kind, it)}</span>` +
    `<span class="m-txt">${esc(mediaLabel(kind, it))}</span>` +
    `<span class="m-time">${fmtFull(it.time)}</span></div>`).join("");
  list.querySelectorAll(".media-item").forEach(el =>
    el.addEventListener("click", () =>
      openSession(S.cur, { focusTime: +el.dataset.time, focusId: +el.dataset.id })));
}
async function loadTransfers() {
  const d = await api("/api/transfers?" + qs({ account: S.account }));
  const items = d.transfers || [];
  const sum = d.summary || {};
  const stats = document.getElementById("transferStats");
  const list = document.getElementById("transferList");
  if (!items.length) {
    stats.innerHTML = "";
    list.innerHTML = `<div class="empty">暂无转账流水<br>（需先运行分析，生成 transfers.json）</div>`;
    return;
  }
  const recv = sum.recv_amount ?? 0, sent = sum.send_amount ?? 0;
  stats.innerHTML = `共 ${items.length} 笔 · 收 <b class="recv">¥${recv.toFixed(2)}</b> · ` +
    `发 <b class="sent">¥${sent.toFixed(2)}</b>` +
    `<a class="csv-link" href="/api/transfers.csv?${qs({ account: S.account })}" download>⬇ 导出CSV</a>`;
  list.innerHTML = `<div class="transfer-table">` + items.map(r => {
    const cls = r.direction === "收" ? "recv" : "sent";
    const amt = (r.amount ?? 0).toFixed(2);
    const cp = r.counterparty || r.counterparty_wxid || "-";
    return `<div class="transfer-row">` +
      `<span class="tr-dir ${cls}">${esc(r.direction)}</span>` +
      `<span class="tr-amt ${cls}">¥${amt}</span>` +
      `<span class="tr-cp" title="${esc(cp)}">${esc(cp)}</span>` +
      `<span class="tr-time">${r.time ? fmtFull(r.time) : "-"}</span>` +
      (r.memo ? `<span class="tr-memo" title="${esc(r.memo)}">${esc(r.memo)}</span>` : "") +
      `</div>`;
  }).join("") + `</div>`;
}
async function loadPay() {
  const d = await api("/api/pay?" + qs({ account: S.account }));
  const reds = d.red_envelopes || [];
  const groups = d.group_pays || [];
  const details = d.transfer_details || [];
  const sum = d.summary || {};

  // 红包
  const hbStats = document.getElementById("hbStats");
  const hbList = document.getElementById("hbList");
  if (!reds.length) {
    hbStats.innerHTML = "";
    hbList.innerHTML = `<div class="empty">暂无红包记录<br>（需先运行分析，生成 pay.json）</div>`;
  } else {
    hbStats.innerHTML = `红包共 <b>${reds.length}</b> 条 · 发 <b class="sent">${sum.red_env_sent ?? 0}</b> · 收 <b class="recv">${sum.red_env_recv ?? 0}</b>`;
    hbList.innerHTML = `<div class="transfer-table">` + reds.map(r => {
      const cls = r.direction === "收" ? "recv" : "sent";
      const cp = r.counterparty || r.counterparty_wxid || "-";
      return `<div class="transfer-row">` +
        `<span class="tr-dir ${cls}">${esc(r.direction)}</span>` +
        `<span class="tr-amt ${cls}" style="min-width:60px;text-align:left">${esc(r.hb_type)}</span>` +
        `<span class="tr-cp" title="${esc(cp)}">${esc(cp)}</span>` +
        `<span class="tr-time">${r.time ? fmtFull(r.time) : "-"}</span>` +
        `<span class="tr-memo">${esc(r.hb_status)}</span>` +
        `</div>`;
    }).join("") + `</div>`;
  }

  // 群收款
  const gpList = document.getElementById("gpList");
  if (!groups.length) {
    gpList.innerHTML = `<div class="empty">暂无群收款</div>`;
  } else {
    gpList.innerHTML = `<div class="transfer-table">` + groups.map(g => {
      const cp = g.counterparty || g.counterparty_wxid || "-";
      return `<div class="transfer-row">` +
        `<span class="tr-cp" title="${esc(cp)}">${esc(cp)}</span>` +
        `<span class="tr-time">${g.time ? fmtFull(g.time) : "-"}</span>` +
        `</div>`;
    }).join("") + `</div>`;
  }

  // 转账明细（默认显示本人相关，第三方折叠为计数）
  const tdStats = document.getElementById("tdStats");
  const tdList = document.getElementById("tdList");
  if (!details.length) {
    tdStats.innerHTML = "";
    tdList.innerHTML = `<div class="empty">暂无转账明细</div>`;
  } else {
    const ownRows = details.filter(x => x.direction !== "第三方");
    const third = details.length - ownRows.length;
    tdStats.innerHTML = `转账明细共 <b>${details.length}</b> 行 · 本人 <b>${ownRows.length}</b> · 群内第三方 <b>${third}</b>`;
    tdList.innerHTML = `<div class="transfer-table">` + ownRows.map(x => {
      const cls = x.direction === "收" ? "recv" : "sent";
      const cp = x.counterparty || x.counterparty_wxid || "-";
      const amt = x.amount != null ? x.amount.toFixed(2) : "-";
      return `<div class="transfer-row">` +
        `<span class="tr-dir ${cls}">${esc(x.direction)}</span>` +
        `<span class="tr-amt ${cls}">${amt === "-" ? "—" : "¥" + amt}</span>` +
        `<span class="tr-cp" title="${esc(cp)}">${esc(cp)}</span>` +
        `<span class="tr-time">${x.time ? fmtFull(x.time) : "-"}</span>` +
        `<span class="tr-memo">${esc(x.pay_sub_label)}</span>` +
        `</div>`;
    }).join("") + `</div>`;
    if (third > 0) {
      tdList.innerHTML += `<div class="empty" style="margin-top:6px">另有 ${third} 行群内第三方转账（详见报告 pay.json）</div>`;
    }
  }
}
async function doSearch() {
  const kw = document.getElementById("q").value.trim();
  if (!kw) return;
  const d = await api("/api/search?" + qs({ account: S.account, q: kw, limit: 200 }));
  const res = d.results || [];
  document.getElementById("searchStats").textContent = `命中 ${d.count} 条（最多 200）`;
  const box = document.getElementById("searchResults");
  if (!res.length) {
    box.innerHTML = `<div class="empty">无匹配消息</div>`;
    return;
  }
  box.innerHTML = res.map(r =>
    `<div class="search-item" data-s="${esc(r.session)}" data-id="${r.id}" data-time="${r.time}">` +
    `<div class="s-name">${esc(r.session_name)}</div>` +
    `<div class="s-time">${fmtFull(r.time)}</div>` +
    `<div class="s-text">${highlight(r.content, kw)}</div></div>`).join("");
  box.querySelectorAll(".search-item").forEach(el =>
    el.addEventListener("click", () =>
      openSession(el.dataset.s, { focusTime: +el.dataset.time, focusId: +el.dataset.id })));
}
async function openReport() {
  await api("/api/open_report?" + qs({ account: S.account }));
}

// ---------- 图片查看器（点击放大） ----------
function openLightbox(src) {
  const lb = document.getElementById("lightbox");
  const img = document.getElementById("lbImg");
  img.src = src;
  lb.classList.add("open");
}
function closeLightbox() {
  const lb = document.getElementById("lightbox");
  lb.classList.remove("open");
  document.getElementById("lbImg").src = "";
}

// ---------- 账号 ----------
function urlAccount() {
  try { return new URLSearchParams(location.search).get("account") || ""; } catch (e) { return ""; }
}
function setUrlAccount(owner) {
  try {
    const u = new URL(location.href);
    if (owner) u.searchParams.set("account", owner); else u.searchParams.delete("account");
    history.replaceState(null, "", u);
  } catch (e) { /* file:// 等场景忽略 */ }
}
function renderAccounts(accounts) {
  S.accounts = accounts;
  const sel = document.getElementById("accountSel");
  sel.innerHTML = accounts.map(a =>
    `<option value="${esc(a.owner)}">${esc(a.owner)}（${a.msg_count}条）</option>`).join("");
  const keep = S.account && accounts.some(a => a.owner === S.account);
  sel.value = keep ? S.account : (accounts[0] ? accounts[0].owner : "");
  S.account = sel.value || null;
}
function accountSignature(list) {
  return list.map(a => a.owner + ":" + a.msg_count).join("|");
}
// reports/ 里跑了新分析后，切回窗口即重新拉账号列表（服务端 1.1 起按请求重扫）
async function refreshAccounts() {
  const d = await api("/api/accounts");
  const accounts = (d && d.accounts) || [];
  if (!accounts.length) return;
  const changed = accountSignature(accounts) !== accountSignature(S.accounts);
  if (!changed) return;
  const cur = S.account;
  renderAccounts(accounts);
  if (cur && !accounts.some(a => a.owner === cur)) {
    S.cur = null; S.msgs = [];
    document.getElementById("chatBody").innerHTML =
      `<div class="empty">账号已切换，请选择左侧会话</div>`;
    renderHeader();
    await loadSessions();
  }
}

// ---------- 事件绑定 ----------
function bindEvents() {
  document.getElementById("accountSel").addEventListener("change", async e => {
    S.account = e.target.value || null;
    setUrlAccount(S.account);
    S.cur = null; S.msgs = [];
    document.getElementById("chatBody").innerHTML =
      `<div class="empty">请选择左侧会话</div>`;
    renderHeader();
    await loadSessions();
  });
  document.getElementById("sessFilter").addEventListener("input", renderSessions);
  document.getElementById("btnDeep").addEventListener("click", openReport);
  document.getElementById("chatFilter").addEventListener("click", e => {
    const btn = e.target.closest(".tool");
    if (!btn) return;
    document.querySelectorAll("#chatFilter .tool").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    S.filter = btn.dataset.f;
    render();
  });
  document.getElementById("toolsTabs").addEventListener("click", e => {
    const tab = e.target.closest(".tab");
    if (!tab) return;
    document.querySelectorAll("#toolsTabs .tab").forEach(t => t.classList.remove("active"));
    tab.classList.add("active");
    S.tool = tab.dataset.t;
    renderTool();
  });
  const body = document.getElementById("chatBody");
  body.addEventListener("scroll", () => {
    if (body.scrollTop < 40 && S.hasMore && S.cur && !S.loading) {
      const oldest = S.msgs[0];
      if (oldest) loadMsgs({ before_ts: oldest.time, before_rowid: oldest.id }, true);
    }
  });
  // 点击图片 → 原图查看器
  body.addEventListener("click", e => {
    const im = e.target.closest(".msg-img");
    if (!im) return;
    const md5 = im.dataset.md5;
    openLightbox(md5
      ? "/api/image?" + qs({ account: S.account, md5, full: "1" })
      : (im.currentSrc || im.src));
  });
  // 查看器关闭：点空白 / ✕ / Esc
  const lb = document.getElementById("lightbox");
  lb.addEventListener("click", e => {
    if (e.target.id === "lbImg") return;  // 点图本身不关闭
    closeLightbox();
  });
  document.getElementById("lbClose").addEventListener("click", closeLightbox);
  document.addEventListener("keydown", e => {
    if (e.key === "Escape") closeLightbox();
  });
}

// ---------- 启动 ----------
async function boot() {
  bindEvents();
  // 切回窗口 / 标签页恢复时刷新账号（新分析跑完后不必手动重启查看器）
  window.addEventListener("focus", () => { refreshAccounts(); });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refreshAccounts();
  });

  const d = await api("/api/accounts");
  const accounts = (d && d.accounts) || [];
  if (accounts.length) {
    const want = urlAccount();
    S.account = accounts.some(a => a.owner === want) ? want : accounts[0].owner;
    renderAccounts(accounts);
    setUrlAccount(S.account);   // 刷新页面后仍停在同一个账号
    renderTool();
    await loadSessions();
  } else {
    document.getElementById("chatBody").innerHTML =
      `<div class="empty">未找到分析数据。<br>请先运行「一键全流程」或「仅分析」。</div>`;
  }
}
document.addEventListener("DOMContentLoaded", boot);
