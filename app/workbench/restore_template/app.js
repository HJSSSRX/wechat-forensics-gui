/* 微信还原 · M0 — read-only local replay of a captured PC WeChat 4.2.1.11 snapshot
 * Data comes from data/restore.js (window.WECHAT_RESTORE), no network requests.
 */
(() => {
  "use strict";

  const D = window.WECHAT_RESTORE;
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  if (!D) {
    document.body.innerHTML = "<div style='padding:48px;font:16px Microsoft YaHei;color:#333'>还原数据缺失：请确认 data/restore.js 与 index.html 在同一目录。</div>";
    return;
  }

  const CONTACTS = D.contacts || {};
  const SESSIONS = (D.sessions || []).slice();
  const MESSAGES = D.messages || {};
  const GROUPS = D.groups || {};
  const FAVORITES = D.favorites || [];
  const MOMENTS = D.moments || [];
  const FRIEND_REQUESTS = D.friend_requests || [];
  const MOMENTS_MEDIA = D.moments_media || {};
  const FAVORITES_MEDIA = D.favorites_media || {};
  const META = D.meta || {};
  const SESSION_BY_ID = new Map(SESSIONS.map(s => [s.username, s]));
  const AV_COLORS = ["#7f8fa6", "#8b7fb5", "#6d9fb2", "#8d9f6e", "#b18b76", "#698774", "#9d83a5", "#7b94b4"];
  const SYSTEM_TYPES = new Set([37, 40, 50, 51, 10000, 10002]);
  const state = { view: "chats", sid: null, contact: null, query: "", contactQuery: "", contactCat: "person", infoOpen: false, infoSid: null, infoQuery: "", infoShowAll: false, csMatches: [], csIndex: -1, csQuery: "", favCat: "all", favQuery: "", discoverPage: "moments", unreadOnly: false, pinnedCollapsed: false, foldedOpen: false };
  let tipTimer = 0;
  let searchTimer = 0;

  // ------------------------------------------------------------------ utils
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, c => (
      { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
    ));
  }
  function hashStr(s) {
    let h = 0;
    for (let i = 0; i < (s || "").length; i++) h = ((h << 5) - h + s.charCodeAt(i)) | 0;
    return Math.abs(h);
  }
  function firstChar(name) {
    const a = Array.from(String(name || "?").trim() || "?");
    return a[0].toUpperCase();
  }
  function shortName(u) {
    const c = CONTACTS[u];
    if (!c) return u || "";
    return c.name || c.remark || c.nickname || u || "";
  }
  function isGroup(s) {
    return !!(s && (s.is_group || String(s.username || "").endsWith("@chatroom")));
  }
  function avatarHTML(username, name, cls = "") {
    const c = CONTACTS[username] || {};
    let src = c.avatar || "";
    if (!src && (username === D.owner || username === META.account)) src = META.owner_avatar || "";
    const label = name || c.name || c.remark || username || "?";
    const extra = cls ? " " + cls : "";
    if (src) {
      return `<span class="avatar${extra}"><img src="${esc(src)}" alt="" loading="lazy" draggable="false"></span>`;
    }
    const bg = AV_COLORS[hashStr(username || label) % AV_COLORS.length];
    return `<span class="avatar${extra}" style="background:${bg}">${esc(firstChar(label))}</span>`;
  }
  // All list/date separators are rendered in Asia/Shanghai (UTC+8) so a
  // package opened in another timezone shows the same dates.
  const CN_SECONDS = 8 * 3600;
  function cnDate(ts) { return new Date((Number(ts || 0) + CN_SECONDS) * 1000); }
  function cnDay(ts) {
    const d = cnDate(ts);
    return [d.getUTCFullYear(), d.getUTCMonth() + 1, d.getUTCDate()];
  }
  function dayKey(ts) { return cnDay(ts).join("-"); }
  function sameDay(a, b) { return dayKey(a) === dayKey(b); }
  function isYesterday(ts) {
    const now = cnDate(Math.floor(Date.now() / 1000));
    const y = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() - 1));
    const d = cnDate(ts);
    return d.getUTCFullYear() === y.getUTCFullYear() && d.getUTCMonth() === y.getUTCMonth() && d.getUTCDate() === y.getUTCDate();
  }
  const pad2 = n => String(n).padStart(2, "0");
  function hhmm(ts) {
    const d = cnDate(ts);
    return `${pad2(d.getUTCHours())}:${pad2(d.getUTCMinutes())}`;
  }
  function fmtListTime(ts) {
    if (!ts) return "";
    const d = cnDate(ts);
    const now = cnDate(Math.floor(Date.now() / 1000));
    if (sameDay(ts, Math.floor(Date.now() / 1000))) return hhmm(ts);
    if (isYesterday(ts)) return "昨天";
    if (d.getUTCFullYear() === now.getUTCFullYear()) return `${d.getUTCMonth() + 1}月${d.getUTCDate()}日`;
    return `${d.getUTCFullYear()}/${d.getUTCMonth() + 1}/${d.getUTCDate()}`;
  }
  function fmtSepTime(ts) {
    if (!ts) return "";
    const d = cnDate(ts);
    const now = cnDate(Math.floor(Date.now() / 1000));
    if (sameDay(ts, Math.floor(Date.now() / 1000))) return hhmm(ts);
    if (isYesterday(ts)) return `昨天 ${hhmm(ts)}`;
    if (d.getUTCFullYear() === now.getUTCFullYear()) return `${d.getUTCMonth() + 1}月${d.getUTCDate()}日 ${hhmm(ts)}`;
    return `${d.getUTCFullYear()}年${d.getUTCMonth() + 1}月${d.getUTCDate()}日 ${hhmm(ts)}`;
  }
  function assetUrl(rel) { return esc(encodeURI(String(rel || ""))); }
  function safeHttpUrl(u) {
    try {
      const x = new URL(String(u || "").trim(), location.href);
      if (x.protocol === "http:" || x.protocol === "https:") return x.href;
    } catch (_) {}
    return "";
  }
  function fmtSize(n) {
    n = Number(n || 0);
    if (!n) return "";
    if (n >= 1073741824) return (n / 1073741824).toFixed(2) + " GB";
    if (n >= 1048576) return (n / 1048576).toFixed(1) + " MB";
    if (n >= 1024) return Math.round(n / 1024) + " KB";
    return n + " B";
  }
  function highlightText(text, q) {
    if (!q) return esc(text);
    const lower = text.toLowerCase();
    const needle = q.toLowerCase();
    let i = 0, out = "";
    while (true) {
      const p = lower.indexOf(needle, i);
      if (p < 0) { out += esc(text.slice(i)); break; }
      out += esc(text.slice(i, p)) + "<mark>" + esc(text.slice(p, p + q.length)) + "</mark>";
      i = p + q.length;
    }
    return out;
  }
  function snippet(text, q) {
    const t = String(text || "").replace(/\s+/g, " ").trim();
    if (!q) return esc(t.slice(0, 90));
    const p = t.toLowerCase().indexOf(q.toLowerCase());
    if (p < 0) return esc(t.slice(0, 90));
    const a = Math.max(0, p - 26);
    const b = Math.min(t.length, p + q.length + 44);
    return (a > 0 ? "…" : "") + highlightText(t.slice(a, b), q) + (b < t.length ? "…" : "");
  }
  function linkifyText(text) {
    const s = String(text || "");
    const re = /https?:\/\/[^\s<>"']+/g;
    let out = "", last = 0, m;
    while ((m = re.exec(s))) {
      out += esc(s.slice(last, m.index));
      const raw = m[0].replace(/[，。；、）)》】]+$/, "");
      const u = safeHttpUrl(raw);
      out += u ? `<a class="text-link" href="${esc(u)}" target="_blank" rel="noopener noreferrer">${esc(raw)}</a>` : esc(raw);
      last = m.index + raw.length;
      if (raw.length < m[0].length) re.lastIndex = last;
    }
    return out + esc(s.slice(last));
  }

  // ------------------------------------------------------------------ v2.2.2 detail helpers
  function fmtFullTime(ts) {
    if (ts === null || ts === undefined || ts === "") return "";
    const n = Number(ts);
    if (!Number.isFinite(n) || n <= 0) return "";
    const d = cnDate(n);
    return `${d.getUTCFullYear()}-${pad2(d.getUTCMonth() + 1)}-${pad2(d.getUTCDate())} ${pad2(d.getUTCHours())}:${pad2(d.getUTCMinutes())}:${pad2(d.getUTCSeconds())}`;
  }
  function sexLabel(v) {
    const n = String(v === null || v === undefined ? "" : v);
    return n === "1" ? "男" : n === "2" ? "女" : n === "0" ? "未知 / 未设置" : (n ? "原值 " + n : "");
  }
  function sceneLabel(v) {
    const n = String(v === null || v === undefined ? "" : v).trim();
    if (!n) return "";
    const map = { 1: "二维码", 3: "搜索", 6: "手机联系人", 14: "群聊", 15: "搜索/其他", 17: "名片/陌生人" };
    return n + (map[n] ? "（" + map[n] + "）" : "");
  }
  function isStrangerName(u) {
    const s = String(u || "");
    return /^v3_/i.test(s) || /@stranger$/i.test(s) || /^@/i.test(s);
  }
  function contactPlainName(u) {
    if (!u) return "";
    const c = CONTACTS[u];
    return c ? (c.name || c.remark || c.nickname || u) : (shortName(u) || u);
  }
  function drow(k, v) {
    if (v === null || v === undefined || v === "") return "";
    return `<div class="dt-row"><span class="dt-k">${esc(k)}</span><span class="dt-v">${esc(String(v))}</span></div>`;
  }
  function drowH(k, html) {
    if (!html) return "";
    return `<div class="dt-row"><span class="dt-k">${esc(k)}</span><span class="dt-v">${html}</span></div>`;
  }
  function dsec(title, rows, note = "") {
    if (!rows || !String(rows).trim()) return "";
    return `<div class="dt-section"><div class="dt-sec-title">${esc(title)}</div>${note ? `<div class="dt-note">${note}</div>` : ""}${rows}</div>`;
  }
  function saveLink(href, label, filename) {
    if (!href) return "";
    return `<a class="save-link" href="${esc(href)}" download="${esc(filename || "")}" target="_blank" rel="noopener noreferrer">${esc(label || "另存为")}</a>`;
  }
  function showLightbox(src, filename) {
    const box = $("#lightbox"), img = $("#lightboxImg");
    if (!box || !img) return;
    img.src = src;
    const a = $("#lightboxSave");
    if (a) {
      a.href = src;
      a.download = filename || "图片";
      a.hidden = false;
    }
    box.hidden = false;
  }
  function ensureDetailModal() {
    let box = $("#detailModal");
    if (box) return box;
    box = document.createElement("div");
    box.id = "detailModal";
    box.className = "merge-modal detail-modal";
    box.hidden = true;
    box.innerHTML = `<div class="merge-panel detail-panel" role="dialog" aria-label="详情">
      <div class="merge-head"><div id="detailModalTitle" class="merge-title"></div><button id="detailModalClose" class="merge-close" type="button" aria-label="关闭">×</button></div>
      <div id="detailModalBody" class="merge-list detail-body"></div></div>`;
    document.body.appendChild(box);
    box.addEventListener("click", ev => {
      if (ev.target === box || ev.target.closest("#detailModalClose")) box.hidden = true;
    });
    return box;
  }
  function openDetailModal(title, html) {
    const box = ensureDetailModal();
    const t = $("#detailModalTitle"), b = $("#detailModalBody");
    if (t) t.textContent = title || "详情";
    if (b) { b.innerHTML = html || ""; b.scrollTop = 0; }
    box.hidden = false;
  }
  function closeDetailModal() {
    const box = $("#detailModal");
    if (box) box.hidden = true;
  }
  function findMessageGlobal(mid) {
    for (const arr of Object.values(MESSAGES)) {
      const x = (arr || []).find(y => String(y.id) === String(mid));
      if (x) return x;
    }
    return null;
  }
  async function copyPlainText(text) {
    const s = String(text || "");
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(s);
        showRo("已复制到剪贴板");
        return true;
      }
    } catch (_) {}
    try {
      const ta = document.createElement("textarea");
      ta.value = s; ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select();
      const ok = document.execCommand("copy");
      ta.remove();
      showRo(ok ? "已复制到剪贴板" : "复制失败，请手动选择文字");
      return ok;
    } catch (_) {
      showRo("复制失败，请手动选择文字");
      return false;
    }
  }
  async function saveMediaLink(a) {
    const href = a.getAttribute("href") || a.href || "";
    const name = a.getAttribute("download") || "下载文件";
    if (!href) { showRo("没有可另存的文件"); return; }
    // 首选系统“另存为”对话框（File System Access API）：点击后直接弹出
    // 保存位置选择框，用户选完由页面把快照媒体原样写入目标文件。
    // 这在 Edge 打开的 file:// 本地还原页中可用（workbench 通过
    // --allow-file-access-from-files 启动）。
    if (typeof window.showSaveFilePicker === "function") {
      try {
        const handle = await window.showSaveFilePicker({ suggestedName: name });
        const r = await fetch(href);
        if (!r.ok) throw new Error("HTTP " + r.status);
        const blob = await r.blob();
        if (!blob.size) throw new Error("empty");
        const w = await handle.createWritable();
        await w.write(blob);
        await w.close();
        showRo("已另存为：" + name);
        return;
      } catch (err) {
        if (err && err.name === "AbortError") return; // 用户取消“另存为”
        // 其他错误走下面的 Blob 下载 / 打开原文件兜底
      }
    }
    try {
      // The standalone viewer is launched with --allow-file-access-from-files,
      // so fetch() can read the local media bytes; a Blob download then works
      // even though Chromium blocks <a download> on raw file:// URLs.
      const r = await fetch(href);
      if (!r.ok) throw new Error("HTTP " + r.status);
      const blob = await r.blob();
      if (!blob.size) throw new Error("empty");
      const u = URL.createObjectURL(blob);
      const el = document.createElement("a");
      el.href = u; el.download = name; el.style.display = "none";
      document.body.appendChild(el); el.click(); el.remove();
      setTimeout(() => { try { URL.revokeObjectURL(u); } catch (_) {} }, 90000);
      showRo("已开始下载：" + name);
    } catch (_) {
      showRo("浏览器未开放直接下载，已打开原文件；请在新标签按 Ctrl+S 另存");
      try { window.open(href, "_blank", "noopener"); } catch (_) {}
    }
  }

  // ------------------------------------------------------------------ toast
  function showRo(text, anchor) {
    const tip = $("#roTip");
    if (!tip) return;
    clearTimeout(tipTimer);
    tip.textContent = text || "只读证据";
    tip.hidden = false;
    tip.classList.remove("show");
    tip.style.left = "0px";
    tip.style.top = "0px";
    const w = tip.offsetWidth, h = tip.offsetHeight;
    let left = 24, top = 80;
    if (anchor && anchor.getBoundingClientRect) {
      const r = anchor.getBoundingClientRect();
      left = r.left + r.width / 2 - w / 2;
      top = r.top - h - 8;
      if (top < 8) top = r.bottom + 8;
    }
    left = Math.max(8, Math.min(window.innerWidth - w - 8, left));
    top = Math.max(8, Math.min(window.innerHeight - h - 8, top));
    tip.style.left = left + "px";
    tip.style.top = top + "px";
    requestAnimationFrame(() => tip.classList.add("show"));
    tipTimer = setTimeout(() => {
      tip.classList.remove("show");
      setTimeout(() => { if (!tip.classList.contains("show")) tip.hidden = true; }, 150);
    }, 1900);
  }

  // ------------------------------------------------------------------ sessions
  function unreadTotal() {
    return SESSIONS.reduce((a, s) => a + (Number(s.unread) || 0), 0);
  }
  function unreadSessionCount() {
    return SESSIONS.filter(s => (Number(s.unread) || 0) > 0).length;
  }
  function foldedSessions() {
    return SESSIONS.filter(s => !!s.folded);
  }
  function foldedUnreadTotal() {
    return foldedSessions().reduce((a, s) => a + (Number(s.unread) || 0), 0);
  }
  function paintUnreadBadge() {
    const total = unreadTotal();
    const grand = Number(META.unread_grand_total || total);
    const el = $("#railUnread");
    if (!el) return;
    el.hidden = grand <= 0;
    el.textContent = grand > 99 ? "99+" : String(grand);
    el.title = `提取时未读：${unreadSessionCount()} 个会话 / ${total} 条` + (grand > total ? `；含聚合入口后全量 ${grand} 条` : "");
  }
  function paintUnreadSummary() {
    const el = $("#unreadSummary");
    if (!el) return;
    const total = unreadTotal(), n = unreadSessionCount();
    const grand = Number(META.unread_grand_total || total);
    const agg = Number(META.aggregate_unread_total || 0);
    if (!total && !agg) { el.hidden = true; return; }
    el.hidden = false;
    el.title = `SessionTable.unread_count 原值：普通会话 ${total} 条 / ${n} 个会话；聚合入口 ${agg} 条；全量 ${grand} 条。提取时快照，之后不变。`;
    el.innerHTML = `<span class="us-text">提取时未读 <b>${n}</b> 会话 · <b>${total.toLocaleString("en-US")}</b> 条${agg ? `<span class="us-note"> · 全量 ${grand.toLocaleString("en-US")}（含聚合入口 ${agg.toLocaleString("en-US")}）</span>` : ""}</span>
      <button class="us-filter${state.unreadOnly ? " active" : ""}" type="button" data-unread-only>${state.unreadOnly ? "显示全部" : "只看未读"}</button>`;
  }
  function paintExtractionStamp() {
    const el = $("#extractionStamp");
    if (!el) return;
    const ex = String(META.extracted_at || "").trim();
    const snap = String(META.snapshot_at || META.generated_at || "").trim();
    if (ex) {
      el.innerHTML = `<span class="ts-label">本次提取</span> <b>${esc(ex)}</b>${snap ? ` <span class="ts-sep">·</span> <span class="ts-label">还原快照</span> ${esc(snap)}` : ""}`;
      el.title = `本次提取时间：${ex}${snap ? "；还原快照生成：" + snap : ""}`;
    } else if (snap) {
      el.innerHTML = `<span class="ts-label">还原快照</span> <b>${esc(snap)}</b>`;
      el.title = "该数据包未记录 extracted_at；显示快照生成时间";
    } else {
      el.textContent = "";
    }
  }
  function paintFoldPinned() {
    const n = SESSIONS.filter(s => !s.folded && s.pinned).length;
    const ft = $("#sessionFooter");
    const tx = $("#sessionFooterText");
    if (tx) tx.textContent = n ? `${state.pinnedCollapsed ? "展开置顶聊天" : "折叠置顶聊天"}（${n}）` : "折叠置顶聊天";
    if (ft) ft.hidden = !n;
    const chev = $("#sessionFooter .footer-chev");
    if (chev) chev.style.transform = state.pinnedCollapsed ? "rotate(180deg)" : "";
  }
  function sessionHTML(s, extraClass = "") {
    const active = s.username === state.sid ? " active" : "";
    const unreadN = Number(s.unread) || 0;
    const unread = unreadN > 0 ? `<span class="unread-badge${unreadN > 99 ? " big" : ""}" title="提取时未读 ${unreadN} 条">${unreadN > 99 ? "99+" : unreadN}</span>` : "";
    const muted = s.muted ? `<svg class="ic session-mute" aria-label="消息免打扰"><use href="#i-mute"/></svg>` : "";
    const pin = s.pinned ? " · 置顶" : "";
    return `<button class="session${active}${extraClass ? " " + extraClass : ""}" data-session="${esc(s.username)}" type="button">
      <span class="session-avatar-wrap">${avatarHTML(s.username, s.name)}${unread}</span>
      <span class="session-body">
        <span class="session-row1"><span class="session-name" title="${esc((s.name || s.username) + pin)}">${esc(s.name || s.username)}</span><span class="session-time">${esc(fmtListTime(s.last_time))}</span></span>
        <span class="session-row2"><span class="session-preview">${esc(s.preview || "")}</span>${muted}</span>
      </span>
    </button>`;
  }
  function renderSessionList() {
    const list = $("#sessionList");
    if (!list) return;
    let normal = SESSIONS.filter(s => !s.folded);
    if (state.pinnedCollapsed) normal = normal.filter(s => !s.pinned);
    if (state.unreadOnly) normal = normal.filter(s => (Number(s.unread) || 0) > 0);
    const pinned = normal.filter(s => s.pinned);
    const rest = normal.filter(s => !s.pinned);
    let foldedBlock = "";
    const folded = foldedSessions();
    if (folded.length && (!state.unreadOnly || foldedUnreadTotal() > 0)) {
      const fu = foldedUnreadTotal();
      const ph = META.folded_placeholder || {};
      foldedBlock += `<button class="folded-entry${state.foldedOpen ? " open" : ""}" id="foldedChatsEntry" type="button" title="折叠群成员按 SessionTable.status!=0 且免打扰群候选（未做折叠开关对照）；入口原 unread_count=${esc(ph.unread_count != null ? ph.unread_count : "-")}（原样保留，不用它反推成员）">
        <span class="folded-ico">▤</span><span class="folded-entry-name">折叠的群聊</span>
        <span class="folded-entry-sub">${folded.length} 个群${state.foldedOpen ? " · 点击收起" : ""}</span>
        ${fu > 0 ? `<span class="unread-badge" title="折叠群提取时未读 ${fu} 条">${fu > 99 ? "99+" : fu}</span>` : ""}
      </button>`;
      if (state.foldedOpen) {
        const fs = state.unreadOnly ? folded.filter(s => (Number(s.unread) || 0) > 0) : folded;
        foldedBlock += `<div class="folded-list">${fs.map(s => sessionHTML(s, "in-folded")).join("")}</div>`;
      }
    }
    let aggBlock = "";
    for (const ag of (META.other_aggregate_entries || [])) {
      const au = Number(ag.unread_count || 0);
      if (state.unreadOnly && !au) continue;
      const label = ag.username === "brandsessionholder" ? "订阅号聚合入口" : (ag.username === "brandservicesessionholder" ? "服务号聚合入口" : "聚合入口");
      aggBlock += `<button class="aggregate-entry" type="button" data-ro="${esc(label)}：原始 unread_count=${au}；该入口无 Msg 表，还原包未包含成员明细（原值已记录）">
        <span class="folded-ico">▤</span><span class="aggregate-name">${esc(label)}</span>
        ${au > 0 ? `<span class="unread-badge">${au > 99 ? "99+" : au}</span>` : ""}
      </button>`;
    }
    // 折叠入口放在置顶区下方，方便找到（不用滚到 325 个普通会话末尾）。
    let html = pinned.map(sessionHTML).join("") + foldedBlock + aggBlock + rest.map(sessionHTML).join("");
    if (!html) html = `<div class="search-empty">${state.unreadOnly ? "提取时没有未读会话" : "还没有会话"}</div>`;
    list.innerHTML = html;
    paintUnreadSummary();
    paintFoldPinned();
    paintUnreadBadge();
  }
  function markActiveSession() {
    $$("#sessionList .session").forEach(el => {
      el.classList.toggle("active", el.dataset.session === state.sid);
    });
  }

  // ------------------------------------------------------------------ search
  function hideSearchResults() {
    const sr = $("#searchResults");
    if (sr) sr.hidden = true;
    const sl = $("#sessionList");
    if (sl) sl.hidden = false;
    const ft = $("#sessionFooter");
    if (ft) ft.hidden = false;
    paintUnreadSummary();
    paintFoldPinned();
  }
  function renderSearch(rawQ) {
    const q = String(rawQ || "").trim();
    const sr = $("#searchResults");
    if (!sr) return;
    if (!q) {
      hideSearchResults();
      renderSessionList();
      markActiveSession();
      return;
    }
    $("#sessionList").hidden = true;
    $("#sessionFooter").hidden = true;
    const us = $("#unreadSummary"); if (us) us.hidden = true;
    sr.hidden = false;
    const ql = q.toLowerCase();

    const sessHits = SESSIONS.filter(s =>
      (s.name || "").toLowerCase().includes(ql) || (s.preview || "").toLowerCase().includes(ql)
    ).slice(0, 12);
    const contactHits = Object.values(CONTACTS).filter(c =>
      [c.name, c.remark, c.nickname, c.alias, c.username].some(x => String(x || "").toLowerCase().includes(ql))
    ).slice(0, 12);
    const msgHits = [];
    for (const s of SESSIONS) {
      const ms = MESSAGES[s.username] || [];
      for (let i = ms.length - 1; i >= 0; i--) {
        const m = ms[i];
        if (!m.content) continue;
        if (m.content.toLowerCase().includes(ql)) msgHits.push({ m, s });
        if (msgHits.length >= 320) break;
      }
      if (msgHits.length >= 320) break;
    }
    msgHits.sort((a, b) => b.m.time - a.m.time);

    let html = "";
    if (!sessHits.length && !contactHits.length && !msgHits.length) {
      sr.innerHTML = `<div class="search-empty">没有找到相关聊天记录</div>`;
      return;
    }
    if (sessHits.length) {
      html += `<div class="search-section">会话</div>`;
      html += sessHits.map(s => `<button class="search-row" type="button" data-search-session="${esc(s.username)}">
        ${avatarHTML(s.username, s.name)}<span style="min-width:0"><span class="sr-name">${highlightText(s.name || "", q)}</span><br><span class="sr-sub">${snippet(s.preview || "", q)}</span></span>
      </button>`).join("");
    }
    if (contactHits.length) {
      html += `<div class="search-section">联系人</div>`;
      html += contactHits.map(c => `<button class="search-row" type="button" data-search-contact="${esc(c.username)}">
        ${avatarHTML(c.username, c.name, "small")}<span style="min-width:0"><span class="sr-name">${highlightText(c.name || "", q)}</span><br><span class="sr-sub">${esc(c.alias ? "微信号：" + c.alias : (c.username || ""))}</span></span>
      </button>`).join("");
    }
    if (msgHits.length) {
      html += `<div class="search-section">聊天记录（${msgHits.length}${msgHits.length >= 320 ? "+" : ""}）</div>`;
      html += msgHits.slice(0, 80).map(({ m, s }) => `<div class="search-msg" role="button" tabindex="0" data-search-msg="${esc(s.username)}" data-mid="${esc(m.id)}">
        <div class="sm-top"><span>${esc(s.name || "")}</span><span>${esc(fmtListTime(m.time))}</span></div>
        <div class="sm-text">${snippet(m.content, q)}</div>
      </div>`).join("");
    }
    sr.innerHTML = html;
  }
  function clearSearch() {
    const inp = $("#searchInput");
    if (inp) inp.value = "";
    state.query = "";
    hideSearchResults();
    renderSessionList();
    markActiveSession();
  }

  // ------------------------------------------------------------------ messages
  function parseLink(content) {
    const parts = String(content || "").split(/\s+｜\s+/);
    return { title: parts[0] || "链接", url: parts[1] || "", desc: parts[2] || "" };
  }
  function parseAmount(content) {
    const m = String(content || "").match(/(?:¥|￥)?\s*(\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?)\s*元/);
    return m ? m[1].replace(/,/g, "") : "";
  }
  function fileExtClass(name) {
    const ext = String(name || "").split(".").pop().toLowerCase();
    if (ext === "pdf") return ["pdf", "PDF"];
    if (["doc", "docx"].includes(ext)) return ["doc", "DOC"];
    if (["xls", "xlsx", "csv"].includes(ext)) return ["xls", "XLS"];
    if (["ppt", "pptx"].includes(ext)) return ["ppt", "PPT"];
    if (["zip", "rar", "7z"].includes(ext)) return ["zip", "ZIP"];
    return ["", (ext || "FILE").toUpperCase().slice(0, 4)];
  }
  function fileCard(m) {
    const p = m.payload || {};
    const name = m.media_name || p.name || p.nameClean || String(m.content || "").replace(/^\[文件\]\s*/, "") || "文件";
    const [cls, label] = fileExtClass(name);
    const size = fmtSize(m.media_size || p.size);
    const inner = `<span class="file-ico ${cls}">${esc(label)}</span>
      <span class="file-meta"><span class="file-name">${esc(name)}</span><span class="file-size">${size || "文件"} · 只读</span></span>`;
    if (m.media_path && m.media_state === "avail") {
      return `<a class="file-card file-link" href="${assetUrl(m.media_path)}" target="_blank" rel="noopener" title="打开文件（只读）">${inner}</a>`;
    }
    return `<div class="file-card" data-ro="该数据包未包含此文件" role="button" tabindex="0">${inner}</div>`;
  }
  function linkCard(m) {
    const payload = m.payload || {};
    const parsed = parseLink(m.content);
    const title = payload.title || parsed.title;
    let rawUrl = payload.url || payload.appUrl || payload.webUrl || payload.contentUrl || parsed.url || "";
    if (m.subtype === 51 || payload.kind === "channel" || payload.channelType) rawUrl = payload.mediaUrl || payload.appUrl || payload.thumbUrl || rawUrl;
    const url = safeHttpUrl(rawUrl);
    const desc = payload.desc || parsed.desc;
    let host = "";
    try { host = new URL(url).hostname.replace(/^www\./, ""); } catch (_) {}
    const kind = payload.kind || (m.subtype === 33 || m.subtype === 36 ? "miniprogram" : m.subtype === 51 ? "channel" : m.subtype === 4 ? "music" : "link");
    let origin = "";
    if (kind === "miniprogram") {
      origin = `<div class="link-origin"><span class="lo-ico">▣</span>${esc(payload.sourceName || "小程序")}</div>`;
    } else if (kind === "channel") {
      origin = `<div class="link-origin"><span class="lo-ico">▷</span>${esc(payload.nickname || payload.sourceName || "视频号")}</div>`;
    } else if (kind === "music") {
      origin = `<div class="link-origin"><span class="lo-ico">♫</span>${esc(payload.appName || "音乐")}</div>`;
    } else if (kind === "link") {
      origin = `<div class="link-origin"><span class="lo-ico">${esc((host || "链")[0])}</span>${esc(host || "链接")}</div>`;
    }
    const extraBits = [];
    if (kind === "miniprogram" && payload.pagePath) extraBits.push("路径：" + payload.pagePath);
    if (kind === "channel" && payload.objectId) extraBits.push("objectId：" + payload.objectId);
    if (rawUrl && !url) extraBits.push("原始链接：" + rawUrl);
    const inner = `${origin}
      ${payload.kind === "channel" && safeHttpUrl(payload.coverUrl || payload.thumbUrl || "") ? `<img class="link-cover" loading="lazy" referrerpolicy="no-referrer" src="${esc(safeHttpUrl(payload.coverUrl || payload.thumbUrl || ""))}" alt="视频号封面" onerror="this.style.display='none'">` : ""}
      <div class="link-title">${esc(title)}</div>
      ${desc ? `<div class="link-desc">${esc(desc)}</div>` : ""}
      ${extraBits.length ? `<div class="link-extra">${esc(extraBits.join(" · "))}</div>` : ""}`;
    // 联网内容不拦：保留原始 URL，有网时用户点开即可；无网/链接失效由浏览器自己提示。
    if (url) {
      let hint = kind === "miniprogram" ? "打开小程序分享链接（联网）↗" : kind === "channel" ? "打开视频号视频/链接（联网）↗" : kind === "music" ? "打开音乐/视频链接（联网）↗" : "打开链接（联网）↗";
      return `<a class="link-card link-live" href="${esc(url)}" target="_blank" rel="noopener noreferrer" title="${esc(url)}">${inner}<div class="link-open-hint">${hint}</div></a>`;
    }
    return `<div class="link-card link-nolink">${inner}${rawUrl ? `<div class="link-extra">原始链接：${esc(rawUrl)}</div>` : ""}</div>`;
  }
  function moneyCard(m) {
    const p = m.payload || {};
    const kind = p.kind || (m.subtype === 2003 ? "grouppay" : (m.subtype === 2001 ? "redpacket" : "transfer"));
    let title = "微信转账", amt = "", sub = "", ro = "只读证据，不可支付", icon = "↗";
    let cls = "", chip = "";
    function dn(u) {
      if (!u) return "";
      const c = CONTACTS[u];
      return (c && (c.name || c.remark || c.nickname)) || shortName(u) || u;
    }
    if (kind === "grouppay") {
      title = "群收款"; icon = "¥"; ro = "只读证据，不可支付";
      const total = p.totalAmount != null ? p.totalAmount : parseAmount(m.content);
      amt = total != null && total !== "" ? "¥" + Number(total).toFixed(2) : "";
      sub = [p.title || "", p.payerCount != null ? `${p.paidCount || 0}/${p.payerCount} 人已付` : ""].filter(Boolean).join(" · ");
    } else if (kind === "redpacket") {
      title = "微信红包"; icon = "🧧"; ro = "只读证据，不可领取";
      amt = p.amount != null ? "¥" + Number(p.amount).toFixed(2) : "";
      sub = p.senderTitle || p.receiverDes || "金额未包含在数据包中";
    } else {
      const a = p.amount != null ? p.amount : parseAmount(m.content);
      amt = a !== "" && a != null ? "¥" + Number(a).toFixed(2) : "";
      const tb = p.table || {};
      const owner = D.owner || META.owner || "";
      // 钱的方向看 transferTable.pay_payer/pay_receiver，不看 m.out 或 payload.direction
      const payerId = tb.payer || p.payer || "";
      const receiverId = tb.receiver || p.receiver || "";
      const xmlSub = Number(p.paySubType || 0);
      const event = p.event || (xmlSub === 3 ? "receipt" : xmlSub === 4 ? "refund" : xmlSub === 1 ? "transfer" : "unknown");
      let flow = p.flow || "";
      if (!flow || flow === "unknown") {
        if (payerId && receiverId && owner) flow = payerId === owner ? "out" : (receiverId === owner ? "in" : "third");
        else flow = "unknown";
      }
      let status = p.status || "";
      if (!status || status === "unknown") {
        if (event === "receipt") status = "received";
        else if (event === "refund") status = "refunded";
        else if (event === "transfer" && Number(tb.paySubType) === 3) status = "received";
        else if (event === "transfer" && Number(tb.paySubType) === 2 && !tb.secondMessageServerId) status = "pending";
        else status = "unknown";
      }
      const payer = dn(payerId) || (flow === "out" ? (META.owner_display_name || "我") : (m.sender_name || ""));
      const receiver = dn(receiverId) || (flow === "in" ? (META.owner_display_name || "我") : (m.sender_name || "对方"));
      chip = status === "pending" ? `<span class="money-chip">待收款</span>` : (status === "refunded" ? `<span class="money-chip">已退还</span>` : "");
      if (event === "receipt") {
        cls = "money-receipt";
        icon = flow === "in" ? "↙" : "✓";
        if (flow === "out") { title = "对方已收款"; sub = `${receiver} 已收款`; }
        else if (flow === "in") { title = "我已收款"; sub = `来自 ${payer}`; }
        else { title = `${receiver} 已收款`; sub = `${payer} → ${receiver} · 群内转账`; }
      } else if (event === "refund") {
        cls = "money-refund"; icon = "↩"; title = "已退还";
        sub = flow === "out" ? `退还给 ${receiver}` : flow === "in" ? `${payer} 已退还` : `${payer} → ${receiver}`;
      } else if (event === "transfer") {
        cls = "money-transfer";
        icon = flow === "in" ? "↙" : (flow === "out" ? "↗" : "⇄");
        if (flow === "out") {
          title = `转账给 ${receiver}`;
          sub = status === "pending" ? "待对方收款" : (status === "received" ? "对方已收款" : "已发起转账");
        } else if (flow === "in") {
          title = `${payer} 转账给我`;
          sub = status === "pending" ? "待收款" : (status === "received" ? "已收款" : "收到转账");
        } else if (flow === "third") {
          title = `${payer} → ${receiver}`;
          sub = "群内转账（与你无关）";
        } else {
          title = "微信转账"; sub = "状态未知";
        }
        if (status === "pending") cls += " money-pending";
      } else {
        title = "微信转账"; sub = "状态未知"; icon = "↗";
      }
      if (p.memo) sub += " · 备注：" + p.memo;
      title = `<span class="money-title-text">${esc(title)}</span>`;
    }
    return `<button class="money-card ${cls}" type="button" data-money="${esc(m.id)}" title="${esc(ro)}，点击查看完整详情">
      <div class="money-main"><span class="money-ico">${icon}</span><span><div class="money-title">${title}</div><div class="money-amount">${esc(amt || "点击查看详情")}</div>${sub ? `<div class="money-sub">${chip}${esc(sub)}</div>` : ""}</span></div>
      <div class="money-foot">微信支付 · ${kind === "transfer" ? (cls.indexOf("money-receipt") >= 0 ? "收款记录" : "转账记录") + (p.transferId ? " · 尾号 " + esc(String(p.transferId).slice(-6)) : "") : "仅查看"} · 点击看详情</div>
    </button>`;
  }
  function moneyKindOf(m) {
    const p = m.payload || {};
    return p.kind || (m.subtype === 2003 ? "grouppay" : (m.subtype === 2001 ? "redpacket" : "transfer"));
  }
  function moneyEventLabel(ev) {
    return { transfer: "转账发起", receipt: "收款回执", refund: "退款 / 退还", unknown: "未知事件" }[ev] || ev || "未知事件";
  }
  function moneyFlowLabel(flow) {
    return { out: "我 → 对方（转出）", in: "对方 → 我（转入）", third: "群内他人之间（与你无关）", unknown: "未知" }[flow] || flow || "未知";
  }
  function moneyStatusLabel(s) {
    return { received: "已收款", pending: "待收款", refunded: "已退还", unknown: "未知" }[s] || s || "未知";
  }
  function moneyPartyHtml(u, ownerFirst) {
    if (!u) return "—";
    const nm = contactPlainName(u);
    const c = CONTACTS[u];
    const bits = [`<span class="dt-party-name">${esc(nm)}</span>`];
    const seen = new Set([nm]);
    const ownerNm = META.owner_display_name || "我";
    if (ownerFirst && !seen.has(ownerNm)) { bits.push(`<span class="dt-owner-tag">${esc(ownerNm)}</span>`); seen.add(ownerNm); }
    if (u !== nm && !seen.has(u)) { bits.push(`<span class="dt-id mono">${esc(u)}</span>`); seen.add(u); }
    if (c && c.remark && !seen.has(c.remark)) bits.push(`<span class="dt-id">备注：${esc(c.remark)}</span>`);
    if (c && c.labels && c.labels.length) bits.push(`<span class="dt-id">标签：${esc(c.labels.join("、"))}</span>`);
    return bits.join("<br>");
  }
  function moneyRelated(m, p, kind) {
    const ids = [p.transferId, p.txnId, p.sendId, p.billNo].filter(Boolean);
    if (!ids.length) return [];
    const out = [];
    for (const arr of Object.values(MESSAGES)) {
      for (const x of (arr || [])) {
        if (!x || x.id === m.id || x.type !== 49) continue;
        const q = x.payload || {};
        if (ids.some(id => q.transferId === id || q.txnId === id || q.sendId === id || q.billNo === id)) out.push(x);
      }
    }
    out.sort((a, b) => (a.time || 0) - (b.time || 0));
    return out;
  }
  function moneyDetailHTML(m) {
    const p = m.payload || {};
    const kind = moneyKindOf(m);
    const owner = D.owner || META.owner || "";
    const sess = SESSION_BY_ID.get(m.session);
    const sessName = sess ? (sess.name || m.session) : (m.session || "");
    const sender = m.sender_name || contactPlainName(m.sender);
    const metaBase = [
      drow("消息时间", fmtFullTime(m.time)),
      drow("发送者", sender + (m.sender && m.sender !== sender ? "（" + m.sender + "）" : "")),
      drow("所属会话", sessName),
      drow("消息 ID", m.id),
      drow("本地消息号", m.local_id),
    ].join("");
    let hero = "", sections = "", related = "";
    if (kind === "transfer") {
      const tb = p.table || {};
      const payerId = tb.payer || p.payer || "";
      const receiverId = tb.receiver || p.receiver || "";
      const xmlSub = Number(p.paySubType || 0);
      const event = p.event || (xmlSub === 3 ? "receipt" : xmlSub === 4 ? "refund" : xmlSub === 1 ? "transfer" : "unknown");
      let flow = p.flow || "";
      if (!flow || flow === "unknown") {
        if (payerId && receiverId && owner) flow = payerId === owner ? "out" : (receiverId === owner ? "in" : "third");
        else flow = "unknown";
      }
      let status = p.status || "";
      if (!status || status === "unknown") {
        if (event === "receipt") status = "received";
        else if (event === "refund") status = "refunded";
        else if (event === "transfer" && Number(tb.paySubType) === 3) status = "received";
        else if (event === "transfer" && Number(tb.paySubType) === 2 && !tb.secondMessageServerId) status = "pending";
        else status = "unknown";
      }
      const amount = Number(p.amount != null ? p.amount : parseAmount(m.content) || 0);
      const amountTxt = Number.isFinite(amount) && p.amount != null ? "¥" + amount.toFixed(2) : (parseAmount(m.content) ? "¥" + Number(parseAmount(m.content)).toFixed(2) : "金额未保留");
      const payer = payerId ? contactPlainName(payerId) : (flow === "out" ? (META.owner_display_name || "我") : (sender || "对方"));
      const receiver = receiverId ? contactPlainName(receiverId) : (flow === "in" ? (META.owner_display_name || "我") : (sender || "对方"));
      let title;
      if (event === "receipt") title = flow === "out" ? "对方已收款 · 收款回执" : (flow === "in" ? "我已收款 · 收款回执" : receiver + " 已收款 · 收款回执");
      else if (event === "refund") title = "已退还 · 退款记录";
      else if (event === "transfer") title = flow === "out" ? "转账给 " + receiver : flow === "in" ? payer + " 转账给我" : (flow === "third" ? payer + " → " + receiver + " · 群内转账" : "微信转账");
      else title = "微信转账";
      const heroCls = event === "receipt" ? "is-receipt" : event === "refund" ? "is-refund" : (status === "pending" ? "is-pending" : "is-transfer");
      hero = `<div class="dt-hero ${heroCls}">
        <div class="dt-hero-top"><span class="dt-hero-icon">${event === "receipt" ? "✓" : event === "refund" ? "↩" : flow === "in" ? "↙" : flow === "out" ? "↗" : "⇄"}</span><span class="dt-hero-label">${esc(moneyEventLabel(event))}</span><span class="dt-chip">${esc(moneyStatusLabel(status))}</span><span class="dt-chip ghost">${esc(moneyFlowLabel(flow))}</span></div>
        <div class="dt-hero-amount">${esc(amountTxt)}</div>
        <div class="dt-hero-title">${esc(title)}</div>
        <div class="dt-hero-people">${esc(payer)} <span class="dt-arrow">→</span> ${esc(receiver)}</div>
      </div>`;
      const parties = [
        drowH("付款方", moneyPartyHtml(payerId, payerId === owner)),
        drowH("收款方", moneyPartyHtml(receiverId, receiverId === owner)),
        p.counterparty ? drowH("对方账号（counterparty）", moneyPartyHtml(p.counterparty, p.counterparty === owner)) : "",
        drow("原始 XML 付款方", p.xmlPayer || "（空）"),
        drow("原始 XML 收款方", p.xmlReceiver || "（空）"),
      ].join("");
      const times = [
        drow("消息时间", fmtFullTime(m.time)),
        drow("转账发起时间（beginTransferTime）", fmtFullTime(p.beginTransferTime)),
        drow("收款/完成时间（lastUpdateTime）", fmtFullTime(tb.lastUpdateTime || p.lastUpdateTime)),
        drow("最后修改时间（lastModifiedTime）", fmtFullTime(tb.lastModifiedTime || p.lastModifiedTime)),
        drow("失效时间（invalidTime）", fmtFullTime(p.invalidTime)),
      ].join("");
      const nos = [
        drow("转账单号（transferId）", p.transferId || "（未保留）"),
        drow("交易单号（txnId）", p.txnId || "（未保留）"),
        drow("服务端消息 ID", tb.messageServerId || "（未保留）"),
        drow("回执消息 ID（secondMessageServerId）", tb.secondMessageServerId || "（未保留）"),
        drow("table.paySubType", tb.paySubType),
        drow("XML paySubType", p.paySubType),
        drow("tablePaySubType", p.tablePaySubType),
        drow("延迟确认（delayConfirmFlag）", tb.delayConfirmFlag),
        drow("气泡已点击（bubbleClickedFlag）", tb.bubbleClickedFlag),
        drow("effectiveDate", p.effectiveDate),
      ].join("");
      const notes = [
        drow("feedesc", p.feedesc),
        drow("备注 / 附言（memo）", p.memo || "（无）"),
        drow("attach", p.attach || "（无）"),
        drow("资金方向（flow）", moneyFlowLabel(flow) + " [" + flow + "]"),
        drow("事件（event）", moneyEventLabel(event) + " [" + event + "]"),
        drow("状态（status）", moneyStatusLabel(status) + " [" + status + "]"),
      ].join("");
      const rel = moneyRelated(m, p, kind);
      related = rel.length ? rel.map(x => {
        const q = x.payload || {};
        return `<button class="dt-related-row" type="button" data-money-jump="${esc(x.id)}">
          <span class="dt-related-time">${esc(fmtFullTime(x.time))}</span>
          <span class="dt-related-main">${esc(moneyEventLabel(q.event))} · ${esc(moneyStatusLabel(q.status))} · ${esc(contactPlainName(x.sender))}</span>
          <span class="dt-related-amt">${q.amount != null ? "¥" + Number(q.amount).toFixed(2) : ""}</span>
          <span class="dt-related-go">定位 ›</span>
        </button>`;
      }).join("") : `<div class="dt-note">本数据包中没有找到与同一转账单号/交易单号关联的另一条消息（可能另一条回执不在本包，或该笔只保留了一条消息）。</div>`;
      sections = [
        dsec("交易摘要", [drow("金额", amountTxt), drow("事件", moneyEventLabel(event)), drow("资金方向", moneyFlowLabel(flow)), drow("当前状态", moneyStatusLabel(status))].join("")),
        dsec("付款方 / 收款方", parties, "资金方向按 transferTable.pay_payer / pay_receiver 判定，不依赖消息发送方向或左右气泡。"),
        dsec("时间线", times),
        dsec("单号与表字段", nos),
        dsec("附言与原始语义", notes),
        dsec(`同一笔转账的关联消息（${rel.length}）`, related, "按 transferId / txnId 关联；点击可定位到对应消息。"),
      ].join("");
    } else if (kind === "redpacket") {
      const amountTxt = p.amount != null ? "¥" + Number(p.amount).toFixed(2) : "金额未保留";
      hero = `<div class="dt-hero is-redpacket">
        <div class="dt-hero-top"><span class="dt-hero-icon">🧧</span><span class="dt-hero-label">微信红包</span>${p.receiveStatus != null ? `<span class="dt-chip">receiveStatus ${esc(String(p.receiveStatus))}</span>` : ""}${p.hbStatus != null ? `<span class="dt-chip ghost">hbStatus ${esc(String(p.hbStatus))}</span>` : ""}</div>
        <div class="dt-hero-amount">${esc(amountTxt)}</div>
        <div class="dt-hero-title">${esc(p.senderTitle || p.title || "微信红包")}</div>
        <div class="dt-hero-people">${esc(p.senderUserName ? contactPlainName(p.senderUserName) : sender)}</div>
      </div>`;
      const rows = [
        drow("红包标题 / 祝福语", p.title || "（未保留）"),
        drow("祝福语（senderTitle）", p.senderTitle),
        drow("收款方描述（receiverTitle）", p.receiverTitle),
        drow("senderDes", p.senderDes),
        drow("receiverDes", p.receiverDes),
        drow("金额", p.amount != null ? amountTxt : "（本地未保留，页面不猜测）"),
        drow("hbType", p.hbType),
        drow("hbStatus", p.hbStatus),
        drow("receiveStatus", p.receiveStatus),
        drow("sendId", p.sendId || "（未保留）"),
        drow("payMsgId", p.payMsgId),
        drow("templateId", p.templateId),
        drow("sceneId / sceneText", [p.sceneId, p.sceneText].filter(x => x !== undefined && x !== null && x !== "").join(" / ")),
        drow("senderUserName", p.senderUserName),
        drow("redEnvelopeMatched", p.redEnvelopeMatched === undefined ? "" : String(p.redEnvelopeMatched)),
        drow("失效时间（invalidTime）", fmtFullTime(p.invalidTime)),
      ].join("");
      const redUrl = safeHttpUrl(p.url);
      const urlRows = [
        drow("nativeUrl", p.nativeUrl || "（未保留）"),
        drowH("红包原始 URL", redUrl ? `<a class="text-link" href="${esc(redUrl)}" target="_blank" rel="noopener noreferrer">${esc(redUrl)} ↗</a>` : esc(p.url || "（未保留）")),
      ].join("");
      const rel = moneyRelated(m, p, kind);
      related = rel.length ? rel.map(x => `<button class="dt-related-row" type="button" data-money-jump="${esc(x.id)}"><span class="dt-related-time">${esc(fmtFullTime(x.time))}</span><span class="dt-related-main">${esc(contactPlainName(x.sender))} · ${esc((x.payload || {}).title || "红包消息")}</span><span class="dt-related-go">定位 ›</span></button>`).join("") : `<div class="dt-note">没有找到同一 sendId 的其他红包消息。</div>`;
      sections = [
        dsec("红包字段", rows, "金额为 null 表示本地数据未保留，不猜测；未拆/已领等状态仅按原值列出。"),
        dsec("原始链接（联网）", urlRows, "保留原始 URL，联网时是否可领取/已失效由微信决定；本页只读，不会领取。" ),
        dsec(`同一红包的关联消息（${rel.length}）`, related),
      ].join("");
    } else if (kind === "grouppay") {
      const totalTxt = p.totalAmount != null ? "¥" + Number(p.totalAmount).toFixed(2) : "金额未保留";
      hero = `<div class="dt-hero is-grouppay">
        <div class="dt-hero-top"><span class="dt-hero-icon">¥</span><span class="dt-hero-label">群收款</span>${p.payerCount != null ? `<span class="dt-chip">${esc(String(p.paidCount || 0))}/${esc(String(p.payerCount))} 人已付</span>` : ""}</div>
        <div class="dt-hero-amount">${esc(totalTxt)}</div>
        <div class="dt-hero-title">${esc(p.title || "群收款")}</div>
        <div class="dt-hero-people">${esc(p.memo || "")}</div>
      </div>`;
      const rows = [
        drow("标题", p.title || "（未保留）"),
        drow("场景", p.scene || p.sceneId),
        drow("总金额（totalAmount）", p.totalAmount != null ? totalTxt : ""),
        drow("每人金额（amount）", p.amount != null ? "¥" + Number(p.amount).toFixed(2) : ""),
        drow("付款人数（payerCount）", p.payerCount),
        drow("已付人数（paidCount）", p.paidCount),
        drow("备注（memo）", p.memo),
        drow("账单号（billNo）", p.billNo),
        drow("newaaType", p.newaaType),
        drow("收款人 wxid（receiverWxids）", Array.isArray(p.receiverWxids) ? p.receiverWxids.join("、") : p.receiverWxids),
        drow("失效时间（invalidTime）", fmtFullTime(p.invalidTime)),
      ].join("");
      const rel = moneyRelated(m, p, kind);
      related = rel.length ? rel.map(x => `<button class="dt-related-row" type="button" data-money-jump="${esc(x.id)}"><span class="dt-related-time">${esc(fmtFullTime(x.time))}</span><span class="dt-related-main">${esc(contactPlainName(x.sender))} · ${esc((x.payload || {}).title || "群收款")}</span><span class="dt-related-go">定位 ›</span></button>`).join("") : `<div class="dt-note">没有找到同一 billNo 的其他群收款消息。</div>`;
      sections = [
        dsec("群收款字段", rows),
        dsec(`同一账单的关联消息（${rel.length}）`, related),
      ].join("");
    } else {
      hero = `<div class="dt-hero"><div class="dt-hero-amount">微信支付消息</div></div>`;
      sections = dsec("字段", Object.entries(p).map(([k, v]) => drow(k, typeof v === "object" ? JSON.stringify(v, null, 2) : v)).join(""));
    }
    const raw = `<details class="dt-raw"><summary>原始消息内容与全部结构化字段（只读）</summary><div class="dt-raw-label">消息 content</div><pre>${esc(m.content || "")}</pre><div class="dt-raw-label">payload JSON</div><pre>${esc(JSON.stringify(p, null, 2))}</pre></details>`;
    return `${hero}${sections}${dsec("消息上下文", metaBase)}${raw}`;
  }
  function openMoneyDetail(mid) {
    let found = null;
    for (const arr of Object.values(MESSAGES)) {
      const x = (arr || []).find(y => String(y.id) === String(mid));
      if (x) { found = x; break; }
    }
    if (!found) { showRo("未找到该支付消息"); return; }
    const kind = moneyKindOf(found);
    const title = kind === "redpacket" ? "红包详情" : (kind === "grouppay" ? "群收款详情" : "转账 / 收款详情");
    openDetailModal(title, moneyDetailHTML(found));
  }
  let voiceAudio = null, voiceKey = "";
  function playVoice(btn) {
    const src = btn.dataset.audio;
    const key = btn.dataset.voiceKey || src;
    if (!src) { showRo("该数据包未包含语音文件", btn); return; }
    if (voiceAudio && voiceKey === key) {
      if (!voiceAudio.paused) { voiceAudio.pause(); btn.classList.remove("playing"); return; }
      btn.classList.add("playing");
      voiceAudio.play().catch(() => { btn.classList.remove("playing"); showRo("语音播放失败", btn); });
      return;
    }
    if (voiceAudio) voiceAudio.pause();
    $$(".voice-bubble.playing").forEach(el => el.classList.remove("playing"));
    voiceKey = key;
    voiceAudio = new Audio(src);
    voiceAudio.onended = () => { btn.classList.remove("playing"); };
    voiceAudio.onerror = () => { btn.classList.remove("playing"); showRo("语音播放失败", btn); };
    btn.classList.add("playing");
    voiceAudio.play().catch(() => { btn.classList.remove("playing"); showRo("语音播放失败（浏览器可能限制自动播放）", btn); });
  }
  function voiceCard(m) {
    const p = m.payload || {};
    const ms = Number(m.media_duration_ms || p.durationMs || parseInt((String(m.content || "").match(/(\d+)ms/) || [])[1] || "0", 10)) || 0;
    const sec = ms ? Math.max(1, Math.round(ms / 1000)) : 0;
    const heights = [4, 9, 6, 12, 8, 5, 10, 7, 11];
    const bars = heights.map(h => `<i style="height:${h}px"></i>`).join("");
    const inner = `<svg class="ic vicon"><use href="#i-voice"/></svg><span class="vbars">${bars}</span><span class="vdur">${sec ? sec + '″' : ""}</span>`;
    const hasAudio = !!(m.media_path && m.media_state !== "missing");
    const saveWav = hasAudio
      ? saveLink(assetUrl(m.media_path), "另存为 WAV", `语音_${m.local_id || "msg"}.wav`)
      : "";
    const asr = m.voice_text
      ? `<div class="voice-asr"><div class="voice-asr-actions"><button class="voice-asr-btn" type="button" data-voice-text-toggle="${esc(m.id)}" title="展开/收起本地语音转文字（实验性 SAPI，可能有误）">转文字</button>${saveWav}</div><div class="voice-text-card" hidden><div class="vt-text">${linkifyText(m.voice_text)}</div><div class="vt-meta">系统识别（实验）${m.voice_text_confidence != null ? " · 置信度 " + Math.round(Number(m.voice_text_confidence) * 100) + "%" : ""} · 可能有误，仅供检索参考，不是微信原文</div><div class="vt-actions"><button class="vt-copy" type="button" data-copy-voice="${esc(m.id)}">复制文字</button>${saveWav}</div></div></div>`
      : `<div class="voice-asr"><div class="voice-asr-actions"><span class="voice-asr-na" title="Windows 本地 SAPI 没有返回该条语音的文字（可能无语音/环境噪声）；原始 WAV 仍可播放和另存">未识别（可播放原声）</span>${saveWav}</div></div>`;
    if (hasAudio) {
      return `<div class="voice-row"><button class="bubble voice-bubble" type="button" data-audio="${assetUrl(m.media_path)}" data-voice-key="${esc(m.id)}" title="点击播放语音">${inner}</button>${asr}</div>`;
    }
    return `<div class="voice-row"><div class="bubble voice-bubble" data-ro="该数据包未包含语音文件" role="button" tabindex="0">${inner}</div>${asr}</div>`;
  }
  function videoPlaySrc(m) {
    if (m.media_state === "avail" && m.media_path) return m.media_play_path || m.media_path;
    return "";
  }
  function videoCard(m) {
    const p = m.payload || {};
    const id = esc(m.id);
    const md5 = p.md5 || m.media_md5 || "video";
    if (m.media_state === "avail" && m.media_path) {
      const play = videoPlaySrc(m);
      const derived = !!(m.media_play_path && m.media_play_path !== m.media_path);
      const poster = m.media_thumb ? ` poster="${assetUrl(m.media_thumb)}"` : "";
      const bits = [];
      if (p.durationSec) bits.push(Math.round(Number(p.durationSec)) + " 秒");
      if (p.width && p.height) bits.push(p.width + "×" + p.height);
      if (p.size) bits.push(fmtSize(p.size));
      if (derived) bits.push("播放：H.264 派生副本");
      let line = "";
      if (!derived) line = `<div class="video-note">原始 MP4 可能是 HEVC/H.265；若无法播放，请用下方“另存为原始文件”后以本机播放器打开。</div>`;
      return `<div class="video-block">
        <video class="video-message" controls preload="metadata" playsinline${poster} src="${assetUrl(play)}"></video>
        <div class="video-tools">
          ${saveLink(assetUrl(play), "另存为视频", "视频_" + md5 + ".mp4")}
          ${m.media_path && m.media_path !== play ? saveLink(assetUrl(m.media_path), "另存为原始文件", "原始视频_" + md5 + ".mp4") : ""}
          <button class="video-info-btn" type="button" data-video-detail="${id}">视频信息 / 全部字段</button>
        </div>
        ${bits.length ? `<div class="video-meta">${esc(bits.join(" · "))}</div>` : ""}${line}
      </div>`;
    }
    if (m.media_thumb) {
      return `<div class="video-block">
        <button class="video-partial" type="button" data-video-detail="${id}" title="点击查看视频元数据与未缓存原因">
          <img src="${assetUrl(m.media_thumb)}" alt="[视频缩略图]" loading="lazy"><span class="video-play">▶</span>
          <span class="video-partial-tag">仅缩略图 · 视频未缓存</span>
        </button>
        <div class="video-meta warn">本机只有缩略图，没有原始 MP4；点击查看详情</div>
      </div>`;
    }
    return `<div class="video-block">
      <button class="video-partial no-thumb" type="button" data-video-detail="${id}"><span class="video-partial-tag">视频未缓存 · 无缩略图</span></button>
      <div class="video-meta warn">点击查看视频元数据与缺失原因</div>
    </div>`;
  }
  function videoDetailHTML(m) {
    const p = m.payload || {};
    const playable = m.media_state === "avail" && !!m.media_path;
    const play = videoPlaySrc(m);
    const derived = !!(m.media_play_path && m.media_play_path !== m.media_path);
    const md5 = p.md5 || m.media_md5 || "";
    const vs = (META.video_playback && META.video_playback.counts) || {};
    const vk = ((META.media || {}).by_kind || {}).video || {};
    const total = vs.total || vk.messages || "";
    const statsNote = total ? `本包视频消息 ${vk.messages || total} 条：有原始 MP4 ${vs.ok != null ? vs.ok : (vk.avail || "")} 条（其中 HEVC→H.264 派生 ${vs.transcoded || 0} 条、原生 H.264 ${vs.direct || 0} 条），仅缩略图/未缓存 ${vk.partial || (vk.thumb_only || 0)} 条。` : "";
    const sess = SESSION_BY_ID.get(m.session);
    const sessName = sess ? (sess.name || m.session) : (m.session || "");
    const sender = m.sender_name || contactPlainName(m.sender);
    let top = "";
    if (playable) {
      top = `<div class="video-detail-hero">
        <video class="video-message" controls preload="metadata" playsinline ${m.media_thumb ? `poster="${assetUrl(m.media_thumb)}"` : ""} src="${assetUrl(play)}"></video>
        <div class="video-tools detail-video-tools">
          ${saveLink(assetUrl(play), "另存为视频（H.264）", "视频_" + md5 + ".mp4")}
          ${m.media_path && m.media_path !== play ? saveLink(assetUrl(m.media_path), "另存为原始文件（原始编码）", "原始视频_" + md5 + ".mp4") : ""}
          ${m.media_thumb ? saveLink(assetUrl(m.media_thumb), "另存为缩略图", "视频缩略图_" + md5 + ".jpg") : ""}
        </div>
      </div>
      <div class="dt-note good">${derived ? "页面播放的是由原始 MP4 派生的 H.264/AAC 副本，保证 Edge 可解码；原始视频文件未改动，仍可单独另存。" : "该视频原始文件已是 H.264/AAC，可直接播放和另存。"}</div>`;
    } else if (m.media_thumb) {
      top = `<div class="video-detail-hero">
        <button class="video-partial detail-thumb-btn" type="button" data-video-thumb="${assetUrl(m.media_thumb)}"><img src="${assetUrl(m.media_thumb)}" alt="[视频缩略图]"><span class="video-play">▶</span></button>
        <div class="video-tools detail-video-tools">${saveLink(assetUrl(m.media_thumb), "另存为缩略图", "视频缩略图_" + md5 + ".jpg")}</div>
      </div>
      <div class="dt-note warn"><b>视频原始文件未包含在本机缓存中。</b>本机微信的 msg/video 目录里只存在这张缩略图，没有对应的 MP4；所以无法播放，也无法另存为视频——不是解析失败，也不是页面没加载。请以原始手机/其他备份为准。</div>`;
    } else {
      top = `<div class="dt-note warn"><b>该视频没有本地 MP4，也没有缩略图。</b>本机缓存未保留这条视频的任何可显示内容。</div>`;
    }
    const fields = [
      drow("播放状态", playable ? (derived ? "可播放（H.264 派生副本）" : "可播放（原生 H.264）") : "不可播放：仅缩略图/未缓存"),
      drow("时长（durationSec）", p.durationSec ? p.durationSec + " 秒" : "（未保留）"),
      drow("尺寸（width × height）", p.width && p.height ? p.width + " × " + p.height : "（未保留）"),
      drow("声明大小（size）", p.size ? fmtSize(p.size) + "（" + p.size + " 字节）" : "（未保留）"),
      drow("MD5", md5 || "（无）"),
      drow("rawMd5", p.rawMd5),
      drow("newMd5", p.newMd5),
      drow("thumbSize", p.thumbSize ? fmtSize(p.thumbSize) + "（" + p.thumbSize + " 字节）" : ""),
      drow("原始媒体相对路径", m.media_path || "（未包含）"),
      drow("可播放副本路径", m.media_play_path || "（无）"),
    ].join("");
    const ctx = [
      drow("发送者", sender + (m.sender && m.sender !== sender ? "（" + m.sender + "）" : "")),
      drow("消息时间", fmtFullTime(m.time)),
      drow("所属会话", sessName),
      drow("消息 ID", m.id),
      drow("本地消息号", m.local_id),
      drow("server_id", m.server_id),
    ].join("");
    const raw = `<details class="dt-raw"><summary>原始消息内容与全部结构化字段（只读）</summary><div class="dt-raw-label">消息 content</div><pre>${esc(m.content || "")}</pre><div class="dt-raw-label">payload JSON</div><pre>${esc(JSON.stringify(p, null, 2))}</pre>${m.resource ? `<div class="dt-raw-label">resource JSON</div><pre>${esc(JSON.stringify(m.resource, null, 2))}</pre>` : ""}</details>`;
    return `${top}${dsec("视频元数据", fields, statsNote)}${dsec("消息上下文", ctx)}${raw}`;
  }
  function openVideoDetail(mid) {
    let found = null;
    for (const arr of Object.values(MESSAGES)) {
      const x = (arr || []).find(y => String(y.id) === String(mid));
      if (x) { found = x; break; }
    }
    if (!found) { showRo("未找到该视频消息"); return; }
    openDetailModal("视频详情", videoDetailHTML(found));
  }
  function placeholderCard(kind) {
    const label = kind === "image" ? "图片" : kind === "video" ? "视频" : kind === "emoji" ? "表情" : "内容";
    const icon = kind === "image" ? "#i-image" : kind === "video" ? "#i-video" : kind === "emoji" ? "#i-smile" : "#i-file";
    return `<div class="media-missing ${kind === "video" ? "video" : ""}" data-ro="该数据包未包含此项内容" role="button" tabindex="0">
      <svg class="ic mm-icon"><use href="${icon}"/></svg><span class="mm-label">${label}未包含在还原包中</span>
    </div>`;
  }
  function quoteCard(m) {
    const p = m.payload || {};
    const ref = p.refer || {};
    const who = ref.displayName || shortName(ref.sender) || "";
    let rc = String(ref.content || "");
    if (!rc) rc = { 3: "[图片]", 43: "[视频]", 34: "[语音]", 47: "[表情]" }[ref.type] || "[消息]";
    return `<div class="bubble text quote-bubble"><div class="quote-ref"><span class="quote-who">${esc(who)}</span>：${esc(rc)}</div><div class="quote-reply">${esc(p.title || m.content || "")}</div></div>`;
  }
  function mergeCard(m) {
    const p = m.payload || {};
    const items = Array.isArray(p.items) ? p.items : [];
    const title = p.title || m.content || "聊天记录";
    const desc = p.desc || "";
    const counts = {};
    function countItems(arr) {
      for (const it of arr || []) {
        const k = it.type || "unknown";
        counts[k] = (counts[k] || 0) + 1;
        if (Array.isArray(it.items)) countItems(it.items);
      }
    }
    countItems(items);
    const bits = [];
    if (counts.text) bits.push("文本 " + counts.text);
    if (counts.image) bits.push("图片 " + counts.image);
    if (counts.file) bits.push("文件 " + counts.file);
    if (counts.video) bits.push("视频 " + counts.video);
    if (counts.link || counts.miniprogram || counts.channel || counts.music) bits.push("链接/卡片 " + ((counts.link || 0) + (counts.miniprogram || 0) + (counts.channel || 0) + (counts.music || 0)));
    if (counts.record) bits.push("含嵌套记录 " + counts.record);
    const total = Number(p.totalItemCount || p.count || 0) || items.length;
    const inner = `<div class="merged-title">${esc(title)}</div>${bits.length ? `<div class="merged-lines">${esc(bits.join(" · "))}</div>` : (desc ? `<div class="merged-lines">${esc(desc)}</div>` : "")}<div class="merged-foot">聊天记录${total ? " · 共 " + total + " 条" : ""}${p.nestedItemCount ? "（含嵌套 " + p.nestedItemCount + " 条）" : ""}</div>`;
    if (items.length) return `<button class="merged-card" type="button" data-merge="${esc(m.id)}">${inner}</button>`;
    const why = p.error ? "合并记录解析失败：" + p.error : (!m.payload ? "该数据包由旧版报告生成，不含合并转发明细；请从原始解密数据重建还原包" : "该数据包未包含聊天记录详情");
    return `<div class="merged-card" data-ro="${esc(why)}" role="button" tabindex="0">${inner}</div>`;
  }
  function locationCard(m) {
    const p = m.payload || {};
    const label = p.label || p.poiname || "位置";
    const extra = [p.poiname && p.poiname !== label ? p.poiname : "", p.city || ""].filter(Boolean).join(" · ");
    let mapUrl = "";
    if (p.lat != null && p.lng != null && Number.isFinite(Number(p.lat)) && Number.isFinite(Number(p.lng))) {
      mapUrl = `https://uri.amap.com/marker?position=${encodeURIComponent(p.lng + "," + p.lat)}&name=${encodeURIComponent(label)}`;
    }
    const inner = `<div class="loc-title">${esc(label)}</div>${extra ? `<div class="loc-sub">${esc(extra)}</div>` : ""}${p.lat != null && p.lng != null ? `<div class="loc-coord">${esc(p.lat)}, ${esc(p.lng)} · ${esc(p.category || "")}</div>` : ""}`;
    if (mapUrl) return `<a class="loc-card loc-live" href="${esc(mapUrl)}" target="_blank" rel="noopener noreferrer" title="联网打开地图">${inner}<div class="loc-open">在地图中打开（联网）↗</div></a>`;
    return `<div class="loc-card">${inner}</div>`;
  }
  function contactCard(m) {
    const p = m.payload || {};
    const match = cardMatch(p);
    const nm = p.nickname || p.alias || (match.exact && match.exact.name) || "好友名片";
    const bits = [];
    if (p.alias) bits.push("微信号：" + p.alias);
    else if (match.exact && match.exact.alias) bits.push("微信号：" + match.exact.alias);
    else if (p.username && !isStrangerName(p.username)) bits.push("微信号：" + p.username);
    const region = [p.province, p.city].filter(Boolean).join(" ");
    if (region) bits.push(region);
    if (p.sign) bits.push(p.sign.length > 26 ? p.sign.slice(0, 26) + "…" : p.sign);
    return `<button class="contact-card" type="button" data-card="${esc(m.id)}" title="好友名片 / 朋友推荐 · 点击查看全部资料">
      ${cardAvatarHTML(p, match)}
      <div class="cc-body"><div class="cc-name">${esc(nm)}</div>${bits.length ? `<div class="cc-sub">${esc(bits.join(" · "))}</div>` : ""}<div class="cc-hint">好友名片 · 点击查看全部资料 ›</div></div>
    </button>`;
  }
  function cardMatch(p) {
    const out = { exact: null, alias: [], nick: [] };
    if (p.username && CONTACTS[p.username]) out.exact = CONTACTS[p.username];
    if (!out.exact && p.alias) {
      out.alias = Object.values(CONTACTS).filter(c => c && c.alias && c.alias === p.alias);
      if (out.alias.length === 1) out.exact = out.alias[0];
    }
    const nm = String(p.nickname || "").trim();
    if (!out.exact && nm) {
      out.nick = Object.values(CONTACTS).filter(c => c && c.kind === "person" &&
        (String(c.nickname || "") === nm || String(c.name || "") === nm || String(c.remark || "") === nm));
    }
    return out;
  }
  function cardAvatarHTML(p, match) {
    const c = match.exact || (match.alias && match.alias.length === 1 ? match.alias[0] : null);
    if (c) return avatarHTML(c.username, p.nickname || c.name || c.username, "card-avatar");
    const nm = p.nickname || p.alias || "名片";
    const url = safeHttpUrl(p.smallHeadUrl || p.bigHeadUrl || "");
    if (url) {
      const bg = AV_COLORS[hashStr(p.username || nm) % AV_COLORS.length];
      return `<span class="avatar card-avatar" style="background:${bg}">${esc(firstChar(nm))}<img src="${esc(url)}" referrerpolicy="no-referrer" loading="lazy" alt="" onerror="this.remove()"></span>`;
    }
    return avatarHTML(p.username || nm, nm, "card-avatar");
  }
  function contactCandidateHtml(c) {
    if (!c) return "";
    return `<button class="dt-contact-link" type="button" data-card-contact="${esc(c.username)}">
      ${avatarHTML(c.username, c.name || c.username, "sm")}
      <span><b>${esc(c.name || c.username)}</b>${c.remark && c.remark !== c.name ? ` <span class="dt-id">备注：${esc(c.remark)}</span>` : ""}${c.alias ? ` <span class="dt-id">微信号：${esc(c.alias)}</span>` : ""}</span>
    </button>`;
  }
  function contactCardDetailHTML(m) {
    const p = m.payload || {};
    const match = cardMatch(p);
    const exact = match.exact;
    const nm = p.nickname || p.alias || (exact && exact.name) || "好友名片";
    const region = [p.province, p.city].filter(Boolean).join(" ");
    const sess = SESSION_BY_ID.get(m.session);
    const sender = m.sender_name || contactPlainName(m.sender);
    const u = String(p.username || "");
    const aliasTxt = p.alias || (exact && exact.alias) || "";
    const wxTxt = aliasTxt || (!isStrangerName(u) && u ? u : "");
    let top = `<div class="card-hero">
      ${cardAvatarHTML(p, match)}
      <div class="card-hero-body">
        <div class="card-hero-name">${esc(nm)}</div>
        <div class="card-hero-sub">${exact ? "已匹配到通讯录资料" : "好友名片 / 朋友推荐（消息内名片）"}${region ? " · " + esc(region) : ""}${p.sex ? " · " + esc(sexLabel(p.sex)) : ""}</div>
        <div class="card-hero-tags"><span class="dt-chip">个人名片</span>${aliasTxt ? `<span class="dt-chip ghost">微信号 ${esc(aliasTxt)}</span>` : ""}${p.certInfo ? `<span class="dt-chip green">已认证：${esc(p.certInfo)}</span>` : ""}</div>
      </div>
    </div>`;
    const basic = [
      drow("昵称", p.nickname || "（未提供）"),
      drow("备注（通讯录）", exact && exact.remark || ""),
      drow("微信号（alias）", aliasTxt || "（名片未提供）"),
      drow("可搜索账号 / username", u || "（未提供）"),
      drow("地区", region || "（未提供）"),
      drow("性别", sexLabel(p.sex)),
      drow("个性签名", p.sign || "（未提供）"),
      drow("来源场景（scene）", sceneLabel(p.scene)),
      drow("全拼 / 简拼（fullpy / shortpy）", [p.fullpy, p.shortpy].filter(Boolean).join(" / ")),
    ].join("");
    const cert = [
      drow("认证标识（certFlag）", p.certFlag !== undefined && p.certFlag !== "" ? String(p.certFlag) : ""),
      drow("认证说明（certInfo）", p.certInfo || "（未提供认证信息）"),
      drowH("品牌图标（brandIconUrl）", safeHttpUrl(p.brandIconUrl) ? `<a class="text-link" href="${esc(safeHttpUrl(p.brandIconUrl))}" target="_blank" rel="noopener noreferrer">${esc(p.brandIconUrl)} ↗</a>` : esc(p.brandIconUrl || "（无）")),
    ].join("");
    const avatarRows = [
      drowH("小头像 URL", safeHttpUrl(p.smallHeadUrl) ? `<a class="text-link" href="${esc(safeHttpUrl(p.smallHeadUrl))}" target="_blank" rel="noopener noreferrer">${esc(p.smallHeadUrl)} ↗</a>` : esc(p.smallHeadUrl || "（无）")),
      drowH("大头像 URL", safeHttpUrl(p.bigHeadUrl) ? `<a class="text-link" href="${esc(safeHttpUrl(p.bigHeadUrl))}" target="_blank" rel="noopener noreferrer">${esc(p.bigHeadUrl)} ↗</a>` : esc(p.bigHeadUrl || "（无）")),
    ].join("");
    let matchHtml = "";
    if (exact) {
      const labels = Array.isArray(exact.labels) && exact.labels.length ? exact.labels.map(x => `<span class="contact-tag">${esc(x)}</span>`).join(" ") : "未设置";
      matchHtml = `<div class="dt-note good">已按 username${aliasTxt ? "/alias" : ""} 精确匹配到通讯录联系人。</div>
        ${contactCandidateHtml(exact)}
        <div class="dt-subrows">${drow("通讯录备注", exact.remark || "未设置")}${drow("标签", "")}${drowH("标签", labels)}${drow("星标 / 置顶", `${exact.starred ? "星标" : ""}${(exact.privacy || {}).contact_pinned ? " · 置顶" : ""}` || "否")}</div>
        <div class="dt-actions"><button class="dt-btn primary" type="button" data-card-contact="${esc(exact.username)}">查看完整通讯录资料</button></div>`;
    } else if (match.alias.length) {
      matchHtml = `<div class="dt-note">按微信号 alias 匹配到 ${match.alias.length} 位通讯录联系人：</div>${match.alias.map(contactCandidateHtml).join("")}`;
    } else if (match.nick.length) {
      matchHtml = `<div class="dt-note">未按 username/alias 精确匹配；通讯录中有 <b>${match.nick.length}</b> 位同昵称联系人（可能同名，仅供比对，不一定是同一人）：</div>${match.nick.slice(0, 12).map(contactCandidateHtml).join("")}${match.nick.length > 12 ? `<div class="dt-note">… 另有 ${match.nick.length - 12} 位，可在通讯录搜索昵称查看。</div>` : ""}`;
    } else {
      matchHtml = `<div class="dt-note">通讯录中没有相同 username / alias / 昵称的联系人。这张名片可能是陌生人名片或群聊里转发的推荐朋友。</div>`;
    }
    const ctx = [
      drow("发送者", sender + (m.sender && m.sender !== sender ? "（" + m.sender + "）" : "")),
      drow("消息时间", fmtFullTime(m.time)),
      drow("所属会话", sess ? (sess.name || m.session) : m.session),
      drow("消息 ID", m.id),
      drow("本地消息号", m.local_id),
    ].join("");
    const raw = `<details class="dt-raw"><summary>原始名片文本与全部结构化字段（只读）</summary><div class="dt-raw-label">消息 content</div><pre>${esc(m.content || "")}</pre><div class="dt-raw-label">payload JSON</div><pre>${esc(JSON.stringify(p, null, 2))}</pre></details>`;
    return `${top}${dsec("名片资料", basic, "陌生人/临时名片通常不会提供微信号；下方「可搜索账号」与原始字段保留全部可获取值。")}${dsec("认证与品牌", cert)}${dsec("头像与原始链接（联网）", avatarRows)}${dsec("通讯录匹配", matchHtml, "同昵称不等于同一人；精确匹配以 username / alias 为准。")}${dsec("消息上下文", ctx)}${raw}`;
  }
  function openCardDetail(mid) {
    let found = null;
    for (const arr of Object.values(MESSAGES)) {
      const x = (arr || []).find(y => String(y.id) === String(mid));
      if (x) { found = x; break; }
    }
    if (!found) { showRo("未找到该名片消息"); return; }
    const nm = (found.payload || {}).nickname || "好友名片";
    openDetailModal("好友名片 / 推荐朋友 · " + nm, contactCardDetailHTML(found));
  }
  function friendDisplayName(r, c) {
    if (c) return c.name || c.remark || c.nickname || r.username;
    if (r.remark) return r.remark;
    return "待确认好友";
  }
  function friendRequestDetailHTML(r, idx) {
    const c = CONTACTS[r.username];
    const nm = friendDisplayName(r, c);
    const rows = [
      drow("验证消息 / 申请附言", r.content || "（空）"),
      drow("申请人账号（username）", r.username || "（未保留）"),
      drow("方向", r.is_sender ? "我发起的申请" : "对方申请加我 / 对方发起"),
      drow("来源场景（scene）", sceneLabel(r.scene)),
      drow("申请时间", fmtFullTime(r.time)),
      drow("备注（remark）", r.remark || "（未设置）"),
      drow("类型（type）", r.type != null ? String(r.type) : "（未提供）"),
    ].join("");
    let contactHtml;
    if (c) {
      contactHtml = `<div class="dt-note good">该账号已在通讯录中。</div>${contactCandidateHtml(c)}<div class="dt-actions"><button class="dt-btn primary" type="button" data-card-contact="${esc(c.username)}">查看通讯录资料</button></div>`;
    } else {
      contactHtml = `<div class="dt-note">该账号目前不在通讯录中（可能尚未通过、已删除或未匹配）。本包仍保留申请附言与账号原始 username，可用于比对。</div>`;
    }
    return `<div class="card-hero">
        ${c ? avatarHTML(c.username, nm, "card-avatar") : avatarHTML(r.username, nm, "card-avatar")}
        <div class="card-hero-body"><div class="card-hero-name">${esc(nm)}</div><div class="card-hero-sub">新的朋友 · 好友申请记录</div><div class="card-hero-tags"><span class="dt-chip">${r.is_sender ? "我发起" : "待确认 / 对方申请"}</span><span class="dt-chip ghost">${esc(sceneLabel(r.scene) || "来源未保留")}</span></div></div>
      </div>${dsec("申请详情", rows)}${dsec("通讯录匹配", contactHtml)}<details class="dt-raw"><summary>原始申请记录 JSON（只读）</summary><pre>${esc(JSON.stringify(r, null, 2))}</pre></details>`;
  }
  function openFriendDetail(idx) {
    const r = FRIEND_REQUESTS[Number(idx)];
    if (!r) return;
    openDetailModal("新的朋友 · 好友申请详情", friendRequestDetailHTML(r, Number(idx)));
  }
  function announcementCard(m) {
    const p = m.payload || {};
    return `<div class="bubble text"><div class="app-kicker">群公告</div>${esc(p.text || m.content || "")}</div>`;
  }
  function bubbleContent(m) {
    const t = Number(m.type || 0), sub = Number(m.subtype || 0), c = String(m.content || "");
    const p = m.payload || {}, kind = p.kind || "";
    if (t === 1) return `<div class="bubble text">${linkifyText(c)}</div>`;
    if (t === 3) {
      if (m.media_path) return `<img class="img-message" loading="lazy" src="${assetUrl(m.media_path)}" alt="[图片]" data-full="${assetUrl(m.media_full_path || m.media_path)}">`;
      return placeholderCard("image");
    }
    if (t === 43) {
      return videoCard(m);
    }
    if (t === 34) return voiceCard(m);
    if (t === 47) {
      if (m.media_path) return `<img class="emoji-message" src="${assetUrl(m.media_path)}" alt="[表情]" title="表情">`;
      return placeholderCard("emoji");
    }
    if (t === 48) return locationCard(m);
    if (t === 42) return contactCard(m);
    if (t === 49) {
      if (kind === "file" || sub === 6) return fileCard(m);
      if (kind === "transfer" || kind === "redpacket" || kind === "grouppay" || sub === 2000 || sub === 2001 || sub === 2003) return moneyCard(m);
      if (kind === "link" || kind === "miniprogram" || kind === "channel" || kind === "music" || [5, 33, 36, 51, 4].includes(sub)) return linkCard(m);
      if (kind === "quote" || sub === 57) return quoteCard(m);
      if (kind === "merge" || sub === 19) return mergeCard(m);
      if (kind === "announcement") return announcementCard(m);
      if (kind === "emoji" || sub === 8) {
        if (m.media_path) return `<img class="emoji-message" src="${assetUrl(m.media_path)}" alt="[表情]" title="表情">`;
        return placeholderCard("emoji");
      }
      if (kind === "location_share") return `<div class="bubble text">${esc(p.text || c || "位置共享")}</div>`;
      if (kind === "solitaire") return `<div class="bubble text">${esc(p.text || c)}</div>`;
      if (kind === "unknown") return linkCard(m);
      return `<div class="bubble text">${esc(c || "[应用消息]")}</div>`;
    }
    return `<div class="bubble text">${esc(c || "[消息]")}</div>`;
  }
  function isSystemMessage(m) {
    if (SYSTEM_TYPES.has(Number(m.type || 0))) return true;
    return (m.payload || {}).kind === "pat";
  }
  function renderSystemText(m) {
    const t = Number(m.type || 0);
    let text = String(m.content || "").trim();
    if (!text) {
      text = t === 50 ? "音视频通话" : t === 40 ? "系统消息" : "[系统消息]";
    }
    return text;
  }
  function messageHTML(m, s) {
    if (isSystemMessage(m)) {
      return `<div class="system-line" data-mid="${esc(m.id)}">${esc(renderSystemText(m))}</div>`;
    }
    const out = !!m.out;
    const group = isGroup(s);
    const showName = group && !out;
    const senderName = out ? "" : (m.sender_name || shortName(m.sender));
    const avUser = out ? D.owner : (m.sender || s.username);
    return `<div class="msg-row${out ? " out" : ""}" data-mid="${esc(m.id)}">
      ${avatarHTML(avUser, out ? (META.account_display || D.owner) : senderName)}
      <div class="msg-main">${showName ? `<div class="msg-sender">${esc(senderName)}</div>` : ""}${bubbleContent(m)}</div>
    </div>`;
  }
  function findMessageEl(mid) {
    const needle = String(mid);
    return Array.from(document.querySelectorAll("#messageList [data-mid]"))
      .find(el => el.dataset.mid === needle) || null;
  }
  function renderMessages(sessionId, focusMid) {
    const s = SESSION_BY_ID.get(sessionId);
    const list = $("#messageList");
    if (!s || !list) return;
    const ms = MESSAGES[sessionId] || [];
    let html = "";
    let lastDay = "";
    let lastT = 0;
    for (let i = 0; i < ms.length; i++) {
      const m = ms[i];
      const day = dayKey(m.time);
      if (day !== lastDay || !lastT || (m.time - lastT) >= 1800) {
        if (i > 0 || day !== lastDay) html += `<div class="day-sep">${esc(fmtSepTime(m.time))}</div>`;
        lastDay = day;
      }
      html += messageHTML(m, s);
      lastT = m.time;
    }
    if (!ms.length) html = `<div class="search-empty">该会话在所选数据范围内没有消息</div>`;
    list.innerHTML = html;
    const scroller = $("#messageScroller");
    if (focusMid) {
      const el = findMessageEl(focusMid);
      if (el) {
        requestAnimationFrame(() => {
          el.scrollIntoView({ block: "center" });
          el.classList.add("hit-flash");
          setTimeout(() => el.classList.remove("hit-flash"), 3000);
        });
        return;
      }
    }
    requestAnimationFrame(() => { scroller.scrollTop = scroller.scrollHeight; });
  }
  function renderChatHeader(s) {
    const title = s.name || s.username || "";
    const count = s.member_count ? ` <span class="member-count">(${s.member_count})</span>` : (isGroup(s) ? ` <span class="member-count">(${s.count || 0})</span>` : "");
    $("#chatTitle").innerHTML = esc(title) + count;
  }
  function openSession(sid, opts = {}) {
    if (!SESSION_BY_ID.has(sid)) return;
    closeChatInfo();
    closeChatSearch();
    state.sid = sid;
    state.view = "chats";
    clearSearch();
    setActiveView("chats", true);
    $("#chatEmpty").hidden = true;
    $("#contactPane").hidden = true;
    $("#chatMain").hidden = false;
    markActiveSession();
    renderChatHeader(SESSION_BY_ID.get(sid));
    renderMessages(sid, opts.focusMid || null);
  }

  function mergeItemHTML(it, depth = 0) {
    const who = it.sender || "微信";
    const time = it.sourceTime || (it.timeEpoch ? fmtListTime(it.timeEpoch) : "");
    const dt = Number(it.datatype || 0);
    const title = it.title || "";
    const desc = it.desc || "";
    const url = safeHttpUrl(it.url || "");
    let body = "";
    if (dt === 2) {
      const rel = it.media_rel || (it.image && (it.image.orig || it.image.thumb));
      if (rel) {
        body = `<img class="merge-img" loading="lazy" src="${assetUrl(rel)}" alt="合并转发图片" data-merge-img="${assetUrl(rel)}">`;
      } else {
        const md = it.fullMd5 || it.md5 || it.thumbMd5 || "";
        const dim = (it.width && it.height) ? ` · ${it.width}×${it.height}` : "";
        body = `<div class="merge-missing"><span class="mm-ico">▧</span><span>图片未包含于还原包</span>${md ? `<span class="merge-md5">MD5：${esc(md)}${dim}</span>` : `<span class="merge-md5">没有可用 MD5${dim}</span>`}</div>`;
      }
    } else if (dt === 1) {
      body = `<div class="mi-text">${linkifyText(desc || it.text || title || "")}</div>`;
    } else if (dt === 4) {
      body = `<div class="merge-missing"><span class="mm-ico">▷</span><span>视频未包含于还原包</span><span class="merge-md5">${it.duration ? Math.round(it.duration) + "″ · " : ""}${esc(it.fullMd5 || it.md5 || "")}</span></div>`;
    } else if (dt === 8) {
      const nm = title || it.text || "文件";
      const ext = (it.datafmt || String(nm).split(".").pop() || "FILE").toUpperCase().slice(0, 4);
      body = `<div class="merge-file"><span class="merge-file-badge">${esc(ext)}</span><span class="merge-file-name">${esc(nm)}</span><span class="merge-file-meta">${esc(fmtSize(it.size) || "文件")} · 未包含</span></div>`;
    } else if (dt === 17) {
      const sub = Array.isArray(it.items) ? it.items : [];
      body = `<div class="merge-nested-box"><div class="merge-nested-head">聊天记录${sub.length ? " · " + sub.length + " 条" : ""}</div>${sub.map(x => mergeItemHTML(x, depth + 1)).join("") || `<div class="search-empty">该嵌套聊天记录没有明细</div>`}</div>`;
    } else if (dt === 19) {
      body = `<div class="mi-text">▣ ${esc(title || "小程序")}${desc ? `<div class="mi-desc">${esc(desc)}</div>` : ""}</div>`;
    } else if (dt === 22) {
      body = `<div class="mi-text">▷ ${esc(title || "视频号")}${desc ? `<div class="mi-desc">${esc(desc)}</div>` : ""}</div>`;
    } else if (dt === 5) {
      body = `<div class="mi-text">${url ? `<a class="text-link" href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(title || desc || url)} ↗</a>` : esc(title || desc || "链接")}</div>${desc && title ? `<div class="mi-desc">${linkifyText(desc)}</div>` : ""}${url ? `<div class="mi-url">${esc(it.url)}</div>` : ""}`;
    } else {
      body = `<div class="mi-text">${linkifyText(it.text || title || desc || "[消息]")}</div>`;
    }
    if (url && dt !== 5) body += `<div class="mi-url"><a class="text-link" href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(it.url)} ↗</a></div>`;
    return `<div class="merge-item merge-depth-${Math.min(depth, 3)}"><div class="mi-head"><span>${esc(who)}</span><span>${esc(time)}</span></div>${body}</div>`;
  }
  function openMerge(mid) {
    const ms = MESSAGES[state.sid] || [];
    const m = ms.find(x => String(x.id) === String(mid));
    if (!m) return;
    const p = m.payload || {};
    let box = $("#mergeModal");
    if (!box) {
      box = document.createElement("div");
      box.id = "mergeModal";
      box.className = "merge-modal";
      box.hidden = true;
      box.innerHTML = `<div class="merge-panel" role="dialog" aria-label="聊天记录"><div class="merge-head"><div class="merge-title-wrap"><div id="mergeTitle" class="merge-title"></div><div id="mergeSub" class="merge-sub"></div></div><button id="mergeClose" class="merge-close" type="button" aria-label="关闭">×</button></div><div id="mergeList" class="merge-list"></div></div>`;
      document.body.appendChild(box);
      box.addEventListener("click", ev => {
        if (ev.target === box || ev.target.closest("#mergeClose")) box.hidden = true;
      });
    }
    const items = Array.isArray(p.items) ? p.items : [];
    const total = Number(p.totalItemCount || p.count || 0) || items.length;
    const nested = Math.max(0, total - items.length);
    $("#mergeTitle").textContent = p.title || "聊天记录";
    $("#mergeSub").textContent = total ? `共 ${total} 条（顶层 ${items.length} 条${nested ? " + 嵌套 " + nested + " 条" : ""}）` : "";
    $("#mergeList").innerHTML = items.map(it => mergeItemHTML(it, 0)).join("") || `<div class="search-empty">${p.error ? "合并记录解析失败：" + esc(p.error) : "该合并转发没有可显示的条目"}</div>`;
    box.hidden = false;
  }

  // ------------------------------------------------------------------ contacts
  const ZH_COLLATOR = new Intl.Collator("zh-Hans-CN", { numeric: true });
  function contactKindLabel(c) {
    if (c.kind === "official") return "公众号 / 服务号";
    if (c.kind === "enterprise") return "企业微信联系人";
    return "联系人";
  }
  function contactSearchable() {
    return Object.values(CONTACTS).filter(c => c.kind !== "group" && c.kind !== "system");
  }
  function contactsForCategory(cat) {
    const vals = Object.values(CONTACTS);
    if (cat === "official") return vals.filter(c => c.kind === "official");
    if (cat === "enterprise") return vals.filter(c => c.kind === "enterprise");
    if (cat === "star") return vals.filter(c => c.kind === "person" && c.starred === true);
    return vals.filter(c => c.kind === "person" && Number(c.local_type) === 1);
  }
  function contactsMatch(c, q) {
    return [c.name, c.remark, c.nickname, c.alias, c.username, (c.labels || []).join(" ")].some(x =>
      String(x || "").toLowerCase().includes(q));
  }
  function contactBadgesHTML(c) {
    const labels = Array.isArray(c.labels) ? c.labels : [];
    const p = c.privacy || {};
    const chips = labels.map(l => `<span class="contact-tag">${esc(l)}</span>`);
    if (c.kind === "person") {
      if (p.chats_only) chips.push(`<span class="contact-flag only">仅聊天</span>`);
      if (p.hide_my_moments) chips.push(`<span class="contact-flag private">不让他看朋友圈</span>`);
      if (p.hide_their_moments) chips.push(`<span class="contact-flag private">不看他朋友圈</span>`);
      if (c.starred) chips.push(`<span class="contact-flag star">星标</span>`);
    }
    return chips.length ? `<span class="contact-badges">${chips.join("")}</span>` : "";
  }
  function contactCategoriesHTML() {
    const personN = contactsForCategory("person").length;
    const officialN = contactsForCategory("official").length;
    const enterpriseN = contactsForCategory("enterprise").length;
    const starN = contactsForCategory("star").length;
    const rows = [
      { id: "newfriends", label: "新的朋友", count: FRIEND_REQUESTS.length },
      { id: "official", label: "公众号、服务号", count: officialN },
      { id: "enterprise", label: "企业微信联系人", count: enterpriseN },
      { id: "mycompany", label: "我的企业", ro: "该数据包未包含我的企业数据" },
      { id: "star", label: "星标朋友", count: starN },
      { id: "person", label: "联系人", count: personN },
    ];
    return rows.map(r => {
      const active = state.contactCat === r.id && !r.ro;
      const attr = r.ro ? `data-ro="${esc(r.ro)}"` : `data-contact-cat="${r.id}"`;
      return `<button class="contact-cat${active ? " expanded" : ""}" type="button" ${attr}>
        <svg class="ic cat-chev"><use href="#i-down"/></svg>
        <span class="cat-name">${esc(r.label)}</span>
        ${r.count != null ? `<span class="cat-count">${r.count}</span>` : ""}
      </button>`;
    }).join("");
  }
  function renderContacts() {
    const host = $("#contactsList");
    if (!host) return;
    const q = state.contactQuery.trim().toLowerCase();
    let html = "";
    if (!q) html += contactCategoriesHTML();
    if (!q && state.contactCat === "newfriends") {
      html += FRIEND_REQUESTS.length ? FRIEND_REQUESTS.map((r, i) => {
        const c = CONTACTS[r.username];
        const name = friendDisplayName(r, c);
        return `<button class="contact-row friend-row" type="button" data-friend-index="${i}" title="点击查看好友申请详情">
          ${avatarHTML(r.username, name)}
          <span class="friend-body"><span class="contact-name">${esc(name)}</span><span class="friend-msg">${esc(r.content || "")}</span></span>
          <span class="contact-kind">${r.is_sender ? "我申请" : "待确认"} · ${esc(fmtListTime(r.time))}</span>
        </button>`;
      }).join("") : `<div class="contact-empty">该数据包未包含新的朋友</div>`;
      host.innerHTML = html;
      return;
    }
    let pool;
    if (q) {
      pool = contactSearchable().filter(c => contactsMatch(c, q));
      html += `<div class="contact-section">搜索结果（${pool.length}）</div>`;
    } else {
      pool = contactsForCategory(state.contactCat);
    }
    pool = pool.slice().sort((a, b) => ZH_COLLATOR.compare(a.name || a.username || "", b.name || b.username || ""));
    if (!pool.length) {
      html += `<div class="contact-empty">${q ? "没有找到相关联系人" : "该分类暂无联系人"}</div>`;
    } else {
      html += pool.map(c => `<button class="contact-row${c.username === state.contact ? " active" : ""}" type="button" data-contact="${esc(c.username)}">
        ${avatarHTML(c.username, c.name || c.username)}
        <span class="contact-main"><span class="contact-name">${esc(c.name || c.username)}</span>${contactBadgesHTML(c)}</span>
        ${c.kind !== "person" ? `<span class="contact-kind">${esc(contactKindLabel(c))}</span>` : ""}
      </button>`).join("");
    }
    host.innerHTML = html;
  }
  function contactDetailHTML(c) {
    const display = c.name || c.username || "";
    const kind = contactKindLabel(c);
    const missing = `<span class="cd-val missing">该数据包未包含此项内容</span>`;
    return `<div class="contact-detail">
      <div class="cd-head">
        ${avatarHTML(c.username, display)}
        <div class="cd-head-body">
          <div class="cd-name">${esc(display)}<span class="cd-badge">${esc(kind)}</span></div>
          <div class="cd-meta">微信号：${esc(c.alias || c.username || "")}</div>
          ${c.nickname && c.nickname !== display ? `<div class="cd-meta">昵称：${esc(c.nickname)}</div>` : ""}
        </div>
        <button class="cd-menu" type="button" data-ro="只读证据，不可管理联系人" aria-label="更多"><svg class="ic md"><use href="#i-more"/></svg></button>
      </div>
      <div class="cd-section">
        <div class="cd-section-title">朋友资料</div>
        <div class="cd-row"><span class="cd-key">备注</span><span class="cd-val">${esc(c.remark || "未设置")}</span></div>
        <div class="cd-row"><span class="cd-key">标签</span><span class="cd-val">${(Array.isArray(c.labels) && c.labels.length) ? c.labels.map(x => `<span class="contact-tag">${esc(x)}</span>`).join(" ") : "未设置"}</span></div>
      </div>
      ${c.kind === "person" ? `<div class="cd-section">
        <div class="cd-section-title">朋友权限（提取时）</div>
        <div class="cd-note">按 contact.flag 映射（未做 4.2.1.11 开关对照验证）；仅代表提取时本地状态。</div>
        <div class="cd-row"><span class="cd-key">仅聊天</span><span class="cd-val${(c.privacy || {}).chats_only ? "" : " muted-val"}">${(c.privacy || {}).chats_only ? "已开启（不能看朋友圈/视频号等）" : "未开启"}</span></div>
        <div class="cd-row"><span class="cd-key">不让他/她看我的朋友圈</span><span class="cd-val${(c.privacy || {}).hide_my_moments ? "" : " muted-val"}">${(c.privacy || {}).hide_my_moments ? "已开启" : "未开启"}</span></div>
        <div class="cd-row"><span class="cd-key">不看他/她的朋友圈</span><span class="cd-val${(c.privacy || {}).hide_their_moments ? "" : " muted-val"}">${(c.privacy || {}).hide_their_moments ? "已开启" : "未开启"}</span></div>
        <div class="cd-row"><span class="cd-key">星标朋友</span><span class="cd-val${c.starred ? "" : " muted-val"}">${c.starred ? "是" : "否"}</span></div>
        <div class="cd-row"><span class="cd-key">联系人置顶</span><span class="cd-val${(c.privacy || {}).contact_pinned ? "" : " muted-val"}">${(c.privacy || {}).contact_pinned ? "是" : "否"}</span></div>
      </div>` : ""}
      <div class="cd-section">
        <div class="cd-section-title">更多信息</div>
        <div class="cd-row"><span class="cd-key">个性签名</span>${c.description ? `<span class="cd-val">${esc(c.description)}</span>` : missing}</div>
        <div class="cd-row"><span class="cd-key">地区</span>${missing}</div>
        <div class="cd-row"><span class="cd-key">来源</span>${missing}</div>
        <div class="cd-row"><span class="cd-key">添加时间</span>${missing}</div>
      </div>
      <div class="cd-actions">
        <button class="cd-action" type="button" data-contact-chat="${esc(c.username)}"><svg class="ic"><use href="#i-chat"/></svg>发消息</button>
        <button class="cd-action" type="button" data-ro="只读证据，不可通话"><svg class="ic"><use href="#i-call"/></svg>语音聊天</button>
        <button class="cd-action" type="button" data-ro="只读证据，不可通话"><svg class="ic"><use href="#i-video"/></svg>视频聊天</button>
      </div>
    </div>`;
  }
  function openContact(username) {
    const c = CONTACTS[username];
    if (!c) return;
    closeChatInfo();
    closeChatSearch();
    state.contact = username;
    $("#chatEmpty").hidden = true;
    $("#chatMain").hidden = true;
    const pane = $("#contactPane");
    pane.innerHTML = contactDetailHTML(c);
    pane.hidden = false;
    pane.scrollTop = 0;
    renderContacts();
  }

  // ------------------------------------------------------------------ chat info panel
  function closeChatInfo() {
    const p = $("#chatInfoPanel");
    if (p) { p.hidden = true; p.innerHTML = ""; }
    state.infoOpen = false; state.infoSid = null; state.infoQuery = ""; state.infoShowAll = false;
  }
  function groupMembersHTML(g, q) {
    const all = Array.isArray(g.members) ? g.members.map(u => CONTACTS[u] || { username: u, name: shortName(u) || u }) : [];
    const ql = String(q || "").trim().toLowerCase();
    const list = ql ? all.filter(c => [c.name, c.remark, c.nickname, c.alias, c.username].some(x => String(x || "").toLowerCase().includes(ql))) : all;
    const limit = (state.infoShowAll || ql) ? list.length : 40;
    let html = list.slice(0, limit).map(c => `<button class="ci-member" type="button" data-info-member="${esc(c.username)}">
      ${avatarHTML(c.username, c.name || c.username)}<span class="ci-member-name">${esc(c.name || c.username)}</span>
    </button>`).join("");
    if (!html) html = `<div class="contact-empty" style="grid-column:1/-1">${ql ? "没有找到群成员" : "该数据包未包含群成员信息"}</div>`;
    if (list.length > limit) html += `<button class="ci-more" type="button" data-info-more="1" style="grid-column:1/-1">查看更多（共 ${list.length} 人）</button>`;
    return html;
  }
  function stateLine(v, on, off, unknown) {
    return v === true ? on : v === false ? off : unknown;
  }
  function groupInfoHTML(s) {
    const g = GROUPS[s.username] || { members: [] };
    const ann = g.announcement && g.announcement.text ? g.announcement.text : "";
    const count = s.member_count || (g.members ? g.members.length : 0) || 0;
    return `<div class="ci-top">
      <div class="ci-search"><svg class="ic"><use href="#i-search"/></svg><input id="infoSearchInput" type="search" placeholder="搜索群成员" autocomplete="off" value="${esc(state.infoQuery)}"></div>
      <button class="ci-close" id="infoClose" type="button" aria-label="关闭">×</button>
    </div>
    <div class="ci-members" id="ciMembers">${groupMembersHTML(g, state.infoQuery)}</div>
    <div class="ci-section"><div class="ci-label">群聊名称</div><div class="ci-value">${esc(s.name || s.username)}</div></div>
    <div class="ci-section"><div class="ci-label">群公告</div><div class="ci-value${ann ? "" : " missing"}">${esc(ann || "未设置")}</div></div>
    <div class="ci-section"><div class="ci-label">消息免打扰</div><div class="ci-value">${esc(stateLine(s.muted, "已开启", "未开启", "该数据包未包含此项状态"))}</div></div>
    <div class="ci-section"><div class="ci-label">置顶聊天</div><div class="ci-value">${esc(s.pinned ? "已置顶" : "未置顶")}</div></div>
    <div class="ci-foot">只读证据 · 群成员 ${count} 人 · 不可修改群设置</div>`;
  }
  function singleInfoHTML(s) {
    const c = CONTACTS[s.username] || { username: s.username, name: s.name };
    return `<div class="ci-top"><div class="ci-title">聊天信息</div><button class="ci-close" id="infoClose" type="button" aria-label="关闭">×</button></div>
      <div class="ci-single">
        ${avatarHTML(s.username, s.name)}
        <div class="ci-single-name">${esc(s.name || s.username)}</div>
        <div class="ci-single-meta">微信号：${esc(c.alias || c.username || "")}</div>
        ${c.nickname && c.nickname !== (s.name || "") ? `<div class="ci-single-meta">昵称：${esc(c.nickname)}</div>` : ""}
      </div>
      <div class="ci-section"><div class="ci-label">备注</div><div class="ci-value">${esc(c.remark || "未设置")}</div></div>
      <div class="ci-section"><div class="ci-label">置顶聊天</div><div class="ci-value">${esc(s.pinned ? "已置顶" : "未置顶")}</div></div>
      <div class="ci-section"><div class="ci-label">消息免打扰</div><div class="ci-value missing">该数据包未包含此项状态</div></div>
      <div class="ci-actions"><button class="ci-action" type="button" data-info-contact="${esc(s.username)}"><svg class="ic"><use href="#i-contacts"/></svg>查看联系人资料</button></div>
      <div class="ci-foot">只读证据</div>`;
  }
  function openChatInfo() {
    const s = SESSION_BY_ID.get(state.sid);
    const panel = $("#chatInfoPanel");
    if (!s || !panel) return;
    if (state.infoOpen && state.infoSid === state.sid) { closeChatInfo(); return; }
    closeChatSearch();
    state.infoOpen = true; state.infoSid = state.sid; state.infoQuery = ""; state.infoShowAll = false;
    panel.innerHTML = isGroup(s) ? groupInfoHTML(s) : singleInfoHTML(s);
    panel.hidden = false;
  }

  // ------------------------------------------------------------------ in-chat search
  function updateChatSearchCount() {
    const el = $("#chatSearchCount");
    if (!el) return;
    if (!state.csQuery) { el.textContent = ""; return; }
    if (!state.csMatches.length) { el.textContent = "无结果"; return; }
    el.textContent = `${state.csIndex + 1}/${state.csMatches.length}`;
  }
  function jumpChatSearch(delta) {
    const arr = state.csMatches;
    if (!arr.length) return;
    if (state.csIndex < 0) state.csIndex = arr.length - 1;
    if (delta) state.csIndex = (state.csIndex + delta + arr.length) % arr.length;
    updateChatSearchCount();
    const el = findMessageEl(arr[state.csIndex]);
    if (el) {
      el.scrollIntoView({ block: "center" });
      el.classList.remove("hit-flash");
      void el.offsetWidth;
      el.classList.add("hit-flash");
      setTimeout(() => el.classList.remove("hit-flash"), 2800);
    }
  }
  function runChatSearch() {
    const inp = $("#chatSearchInput");
    const q = inp ? inp.value.trim() : "";
    state.csQuery = q;
    state.csMatches = [];
    state.csIndex = -1;
    if (q) {
      const ql = q.toLowerCase();
      const ms = MESSAGES[state.sid] || [];
      for (const m of ms) {
        if ((m.content || "").toLowerCase().includes(ql)) state.csMatches.push(m.id);
      }
    }
    updateChatSearchCount();
    if (state.csMatches.length) {
      state.csIndex = state.csMatches.length - 1;
      jumpChatSearch(0);
    }
  }
  function closeChatSearch() {
    const bar = $("#chatSearchBar");
    if (bar) bar.hidden = true;
    const inp = $("#chatSearchInput");
    if (inp) inp.value = "";
    state.csMatches = []; state.csIndex = -1; state.csQuery = "";
    updateChatSearchCount();
  }
  function toggleChatSearch() {
    const bar = $("#chatSearchBar");
    if (!bar) return;
    if (!bar.hidden) { closeChatSearch(); return; }
    closeChatInfo();
    bar.hidden = false;
    const inp = $("#chatSearchInput");
    if (inp) { inp.value = ""; inp.focus(); }
    state.csMatches = []; state.csIndex = -1; state.csQuery = "";
    updateChatSearchCount();
  }

  // ------------------------------------------------------------------ favorites
  function favCategories() {
    const all = FAVORITES;
    const countTypes = types => all.filter(f => types.includes(Number(f.type))).length;
    return [
      { id: "all", label: "全部收藏", icon: "▦", count: all.length },
      { id: "recent", label: "最近使用", icon: "◷", count: null, types: [] },
      { id: "link", label: "链接", icon: "↗", count: countTypes([5]), types: [5] },
      { id: "media", label: "图片与视频", icon: "▧", count: countTypes([2, 4]), types: [2, 4] },
      { id: "note", label: "笔记", icon: "▤", count: countTypes([1, 18]), types: [1, 18] },
      { id: "file", label: "文件", icon: "▣", count: countTypes([8]), types: [8] },
      { id: "chat", label: "聊天记录", icon: "▷", count: countTypes([14]), types: [14] },
      { id: "channel", label: "视频号", icon: "◈", count: countTypes([20]), types: [20] },
      { id: "mini", label: "小程序", icon: "⌘", count: countTypes([19]), types: [19] },
    ];
  }
  function favItemsFor(catId) {
    const cat = favCategories().find(c => c.id === catId);
    if (!cat || cat.id === "recent") return [];
    if (!cat.types) return FAVORITES.slice();
    return FAVORITES.filter(f => cat.types.includes(Number(f.type)));
  }
  function favCardHTML(f) {
    const type = Number(f.type);
    const label = f.type_name || "收藏";
    const icon = { 1: "▤", 2: "▧", 4: "▷", 5: "↗", 8: "▣", 14: "▷", 18: "▧", 19: "⌘", 20: "◈" }[type] || "▦";
    let title = f.title || f.filename || "";
    if (!title) title = type === 2 ? "图片收藏" : type === 4 ? "视频收藏" : label + "收藏";
    let desc = f.desc || "";
    if (type === 5) {
      let host = "";
      try { host = new URL(f.url).hostname.replace(/^www\./, ""); } catch (_) {}
      desc = desc || (host ? "链接 · " + host : "链接");
    } else if (type === 8) {
      desc = [f.fmt, fmtSize(Number(f.fullsize || 0))].filter(Boolean).join(" · ") || "文件";
    } else if (type === 2 || type === 4) {
      desc = (f.media_rel ? "本地收藏缓存已还原" : "本地收藏缓存未命中") + (f.fullsize ? " · " + fmtSize(Number(f.fullsize)) : "");
    } else if (type === 14) {
      desc = desc || ((f.items || []).length ? `${f.items.length} 条聊天记录` : "聊天记录");
    } else if (type === 18) {
    } else if (type === 19) {
      desc = desc || "小程序";
    } else if (type === 20) {
      desc = desc || "视频号";
    } else if (type === 1) {
      desc = desc || "笔记";
    }
    const isVisual = type === 2 || type === 4;
    const thumb = isVisual && f.media_rel ? `<img class="fav-card-thumb" loading="lazy" src="${assetUrl(f.media_rel)}" alt="收藏图片">` : "";
    return `<button class="fav-card${isVisual && f.media_rel ? " has-thumb" : ""}" type="button" data-fav="${esc(f.lid)}">
      ${thumb}
      <span class="fav-card-main">
        <span class="fav-card-title">${esc(title)}</span>
        ${desc ? `<span class="fav-card-desc">${esc(desc)}</span>` : ""}
        <span class="fav-meta"><span class="fav-type"><span class="fav-type-ico">${icon}</span>${esc(label)}</span><span>${esc(f.time || "")} · 点击查看</span></span>
      </span>
    </button>`;
  }
  function favDetailHTML(f) {
    const t = Number(f.type || 0), items = Array.isArray(f.items) ? f.items : [];
    let h = "";
    if (f.media_rel) {
      if (t === 4) h += `<video class="fav-detail-video" controls preload="metadata" src="${assetUrl(f.media_rel)}"></video>`;
      else {
        if (f.media_kind === "thumb") h += `<div class="fav-detail-missing">本地只缓存了缩略图，未缓存原图（fullmd5: ${esc(f.fullmd5 || "-")}）；下面显示的是缩略图。</div>`;
        h += `<img class="fav-detail-img" src="${assetUrl(f.media_rel)}" alt="收藏图片" data-fav-full="${assetUrl(f.media_rel)}">`;
      }
    } else if (t === 2 || t === 4) {
      h += `<div class="fav-detail-missing">本机收藏缓存里没有命中${t === 2 ? "这张图片" : "这个视频"}的本地文件（fullmd5: ${esc(f.fullmd5 || "-")}）。</div>`;
    }
    const url = safeHttpUrl(f.url);
    if (f.thumb_url) {
      h += `<img class="fav-detail-thumb" loading="lazy" src="${esc(f.thumb_url)}" alt="" onerror="this.style.display='none'">`;
    }
    if (t === 1) {
      h += `<div class="fav-detail-note">${linkifyText(f.title || f.desc || "")}</div>`;
    } else if (t === 14 && items.length) {
      h += `<div class="fav-detail-sub">共 ${items.length} 条记录</div>`;
      h += items.map(it => {
        const body = it.desc || it.title || "";
        return `<div class="fav-record-item"><div class="mi-head"><span>${esc(it.sender || "微信")}</span><span>${esc(it.time || "")}</span></div><div class="mi-text">${esc(body || "[消息]")}</div></div>`;
      }).join("");
    } else if (t === 8) {
      h += `<div class="fav-detail-fields">
        <div><span class="fav-k">文件名</span><span>${esc(f.filename || f.title || "")}</span></div>
        <div><span class="fav-k">类型</span><span>${esc(f.fmt || "文件")}</span></div>
        <div><span class="fav-k">大小</span><span>${esc(fmtSize(Number(f.fullsize || 0)) || "-")}</span></div>
        <div><span class="fav-k">MD5</span><span class="mono">${esc(f.fullmd5 || "-")}</span></div>
        ${url ? `<div><span class="fav-k">原始链接</span><a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(f.url)}</a></div>` : ""}
      </div>`;
      if (f.media_rel) h += `<div class="fav-detail-open"><a class="fav-open-link" href="${assetUrl(f.media_rel)}" target="_blank" rel="noopener noreferrer">打开本地文件副本（只读）↗</a></div>`;
      else h += `<div class="fav-detail-missing">该收藏的文件本体不在本地缓存中；这份快照保留了文件名、大小与 MD5，并可通过原始链接（若有）联网查看。</div>`;
    } else {
      if (t === 20 && url) h += `<video class="fav-detail-video" controls preload="metadata" src="${esc(url)}"></video>`;
      h += `<div class="fav-detail-fields">
        ${f.title ? `<div><span class="fav-k">标题</span><span class="fav-v">${esc(f.title)}</span></div>` : ""}
        ${f.desc ? `<div><span class="fav-k">描述</span><span class="fav-v">${linkifyText(f.desc)}</span></div>` : ""}
        ${f.filename ? `<div><span class="fav-k">文件名</span><span class="fav-v">${esc(f.filename)}</span></div>` : ""}
        ${url ? `<div><span class="fav-k">原始链接</span><a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(f.url)}</a></div>` : ""}
      </div>`;
      if (url) h += `<div class="fav-detail-open"><a class="fav-open-link" href="${esc(url)}" target="_blank" rel="noopener noreferrer">打开原始链接（联网）↗</a></div>`;
    }
    h += `<div class="fav-detail-fields fav-detail-meta">
      <div><span class="fav-k">时间</span><span>${esc(f.time || "-")}</span></div>
      <div><span class="fav-k">来源</span><span>${esc(f.from || "-")}</span></div>
      <div><span class="fav-k">收藏类型</span><span>${esc(f.type_name || String(t))}</span></div>
      ${f.fullmd5 ? `<div><span class="fav-k">MD5</span><span class="mono">${esc(f.fullmd5)}</span></div>` : ""}
    </div>`;
    if (f.raw_xml) {
      h += `<details class="fav-raw"><summary>原始收藏 XML</summary><pre>${esc(f.raw_xml)}</pre></details>`;
    }
    if (f.html_rel) {
      h += `<div class="fav-detail-open"><a class="fav-open-link" href="${assetUrl(f.html_rel)}" target="_blank" rel="noopener noreferrer">查看已解密的笔记 HTML 原文（只读）↗</a></div>`;
    }
    return h;
  }
  function openFavDetail(lid) {
    const f = FAVORITES.find(x => String(x.lid) === String(lid));
    if (!f) return;
    let box = $("#favModal");
    if (!box) {
      box = document.createElement("div");
      box.id = "favModal";
      box.className = "merge-modal fav-modal";
      box.hidden = true;
      box.innerHTML = `<div class="merge-panel" role="dialog" aria-label="收藏详情">
        <div class="merge-head"><div id="favModalTitle" class="merge-title"></div><button id="favModalClose" class="merge-close" type="button" aria-label="关闭">×</button></div>
        <div id="favModalBody" class="merge-list"></div></div>`;
      document.body.appendChild(box);
      box.addEventListener("click", ev => {
        if (ev.target === box || ev.target.closest("#favModalClose")) box.hidden = true;
      });
    }
    $("#favModalTitle").textContent = `收藏详情 · ${f.type_name || "收藏"}`;
    $("#favModalBody").innerHTML = favDetailHTML(f);
    box.hidden = false;
  }
  function renderFavorites() {
    const host = $("#favoritesList");
    if (!host) return;
    const cats = favCategories();
    host.innerHTML = cats.map(c => `<button class="fav-cat${state.favCat === c.id ? " active" : ""}" type="button" data-fav-cat="${c.id}">
      <span class="fav-cat-ico">${c.icon}</span><span>${esc(c.label)}</span>${c.count != null ? `<span class="fav-cat-count">${c.count}</span>` : ""}
    </button>`).join("");
    const foot = $("#favoriteFoot");
    if (foot) {
      const fm = FAVORITES_MEDIA || {};
      const mcount = Number((fm.counts || {}).mapped || 0);
      const ccount = Number((fm.counts || {}).cache_images || 0);
      foot.textContent = `收藏 ${FAVORITES.length} 条 · 本地缓存图片 ${ccount} 张（已映射 ${mcount} 张）· 点击卡片查看详情`;
    }
    const pane = $("#favoritesPane");
    if (!pane) return;
    const q = state.favQuery.trim().toLowerCase();
    const catsById = Object.fromEntries(cats.map(c => [c.id, c]));
    let title, items, emptyText = "";
    if (q) {
      items = FAVORITES.filter(f => [f.title, f.desc, f.filename, f.from, f.type_name, f.url].some(x => String(x || "").toLowerCase().includes(q)));
      title = `搜索结果（${items.length}）`;
    } else if (state.favCat === "recent") {
      items = [];
      title = "最近使用";
      emptyText = "该数据包未包含最近使用记录";
    } else {
      items = favItemsFor(state.favCat);
      title = (catsById[state.favCat] && catsById[state.favCat].label) || "收藏";
      if (state.favCat !== "all") emptyText = "该分类暂无收藏";
    }
    pane.innerHTML = `<div class="fav-pane-head">${esc(title)}</div><div class="fav-cards">${items.length ? items.map(favCardHTML).join("") : `<div class="fav-empty">${esc(emptyText || "该分类暂无收藏")}</div>`}</div>`;
  }

  // ------------------------------------------------------------------ moments / discover
  function momentMediaHTML(m) {
    let refs = Array.isArray(m.media) ? m.media.slice() : [];
    if (!refs.length && Array.isArray(m.images)) {
      refs = m.images.map(u => ({ kind: "image", url: u, thumb: u }));
    }
    if (!refs.length) return "";
    const shown = refs.slice(0, 9);
    let html = `<div class="moment-media">`;
    shown.forEach((r, i) => {
      const kind = r.kind || "image";
      const url = safeHttpUrl(r.url) || safeHttpUrl(r.thumb);
      if (!url) {
        html += `<div class="moment-img-ph" data-ro="该朋友圈媒体没有可用的联网地址">${kind === "video" ? "视频" : "媒体"}无链接</div>`;
        return;
      }
      if (kind === "video") {
        const du = Number(r.duration || 0);
        html += `<a class="moment-video-ref" href="${esc(url)}" target="_blank" rel="noopener noreferrer" title="联网打开原视频：${esc(r.url || "")}">
          ${r.thumb ? `<img loading="lazy" src="${esc(r.thumb)}" alt="朋友圈视频" onerror="this.closest('.moment-video-ref').classList.add('broken')">` : ""}
          <span class="mv-play">▶</span><span class="mo-fallback">视频${du ? " " + Math.round(du) + "″" : ""} · 联网打开 ↗</span></a>`;
      } else if (kind === "image") {
        html += `<a class="moment-online-img" href="${esc(url)}" target="_blank" rel="noopener noreferrer" title="联网查看原图：${esc(r.url || "")}">
          <img loading="lazy" src="${esc(r.thumb || r.url)}" alt="朋友圈图片 ${i + 1}" onerror="this.closest('.moment-online-img').classList.add('broken')">
          <span class="mo-fallback">在线图片 ${i + 1} ↗</span></a>`;
      } else {
        const lab = kind === "music" ? "音乐" : kind === "link" ? "链接" : "媒体";
        const thumb = r.thumb ? `<img loading="lazy" src="${esc(r.thumb)}" alt="" onerror="this.style.display='none'">` : "";
        html += `<a class="moment-extra-ref" href="${esc(url)}" target="_blank" rel="noopener noreferrer" title="${esc(r.url || "")}">${thumb}<span>${lab} · 联网打开 ↗</span></a>`;
      }
    });
    if (refs.length > 9) html += `<span class="moment-more">+${refs.length - 9}</span>`;
    return html + `</div>`;
  }
  function momentHTML(m) {
    const name = m.nickname || shortName(m.username) || m.username || "微信用户";
    const mediaHtml = momentMediaHTML(m);
    const likes = Array.isArray(m.likes) && m.likes.length ? `<div class="moment-likes">♡ ${esc(m.likes.join("，"))}</div>` : "";
    const comments = Array.isArray(m.comments) && m.comments.length ? `<div class="moment-comments">${m.comments.map(c => `<div class="moment-comment"><span>${esc(c.nickname || "")}</span>：${esc(c.content || "")}</div>`).join("")}</div>` : "";
    return `<article class="moment">
      ${avatarHTML(m.username, name)}
      <div class="moment-body">
        <div class="moment-name">${esc(name)}</div>
        ${m.text ? `<div class="moment-text">${linkifyText(m.text)}</div>` : ""}
        ${mediaHtml}
        ${likes}
        ${comments}
        <div class="moment-time">${esc(m.time_str || fmtListTime(m.time))}</div>
      </div>
    </article>`;
  }
  function renderMoments() {
    const pane = $("#momentsPane");
    if (!pane) return;
    const total = MOMENTS.length;
    const cache = Array.isArray(MOMENTS_MEDIA.cache_images) ? MOMENTS_MEDIA.cache_images : [];
    const videos = Array.isArray(MOMENTS_MEDIA.videos) ? MOMENTS_MEDIA.videos : [];
    const cover = MOMENTS_MEDIA.cover || null;
    let coverHTML = "";
    if (cover && cover.rel) {
      coverHTML = `<div class="moments-cover-wrap"><img class="moments-cover" src="${assetUrl(cover.rel)}" alt="朋友圈封面"><span class="moments-cover-tag">本地缓存封面</span></div>`;
    }
    let cacheHTML = "";
    if (cache.length || videos.length) {
      cacheHTML = `<section class="moments-cache">
        <div class="mc-head"><div class="mc-title">朋友圈本地缓存图片</div><div class="mc-sub">${cache.length} 张已解密 · ${videos.length} 个视频 · 已随包保存</div></div>
        <div class="mc-note">微信缓存文件名是不透明 key，sns.db 没有“动态 → 缓存文件”的索引；本机 Sns 缓存中存在的朋友圈图片已全部保存，但无法可靠归到某一条动态，所以按图库完整还原，不猜测归属。动态里的图片/视频/音乐/链接保留<b>原始联网 URL</b>：有网时点击原图/视频可直接打开，无网自然打不开，不再人为拦截；本机缓存图库如下。</div>
        ${videos.length ? `<div class="mc-videos">${videos.map(v => `<video class="mc-video" controls preload="metadata" src="${assetUrl(v.rel)}"></video>`).join("")}</div>` : ""}
        <div class="mc-grid">${cache.map(x => `<button class="mc-thumb" type="button" data-gallery-img="${assetUrl(x.rel)}" title="${esc(x.key || "")}"><img loading="lazy" src="${assetUrl(x.rel)}" alt="朋友圈缓存图片"></button>`).join("")}</div>
      </section>`;
    }
    const sub = total ? `共 ${total} 条动态 · 本地缓存图片 ${cache.length} 张${videos.length ? " · 视频 " + videos.length + " 个" : ""}（见下方图库）` : "该数据包未包含朋友圈动态";
    pane.innerHTML = `${coverHTML}<div class="moments-head"><div class="moments-title">朋友圈</div><div class="moments-sub">${esc(sub)}</div></div>
      ${cacheHTML}
      <div class="moments-list">${MOMENTS.length ? MOMENTS.map(momentHTML).join("") : `<div class="fav-empty">该数据包未包含朋友圈动态</div>`}</div>`;
    const count = $("#discoverMomentsCount");
    if (count) count.textContent = total ? String(total) : "";
  }

  // ------------------------------------------------------------------ views
  function setActiveView(view, skipChatSwitch = false) {
    state.view = view;
    if (view !== "chats") { closeChatInfo(); closeChatSearch(); }
    $$(".rail-btn[data-view]").forEach(b => b.classList.toggle("active", b.dataset.view === view));
    ["chats", "contacts", "favorites", "discover"].forEach(v => {
      const el = $("#" + v + "View");
      if (el) el.hidden = v !== view;
    });
    if (view === "chats") {
      $("#chatEmpty").hidden = !!state.sid;
      $("#chatMain").hidden = !state.sid;
      $("#contactPane").hidden = true;
      $("#favoritesPane").hidden = true;
      $("#momentsPane").hidden = true;
      return;
    }
    $("#chatMain").hidden = true;
    if (view === "contacts") {
      $("#favoritesPane").hidden = true;
      $("#momentsPane").hidden = true;
      if (state.contact && CONTACTS[state.contact]) {
        $("#chatEmpty").hidden = true;
        const pane = $("#contactPane");
        pane.innerHTML = contactDetailHTML(CONTACTS[state.contact]);
        pane.hidden = false;
      } else {
        $("#chatEmpty").hidden = false;
        $("#contactPane").hidden = true;
        const t = $("#chatEmpty .empty-text");
        if (t) t.textContent = "选择联系人查看资料";
      }
      renderContacts();
      return;
    }
    if (view === "favorites") {
      $("#chatEmpty").hidden = true;
      $("#contactPane").hidden = true;
      $("#favoritesPane").hidden = false;
      $("#momentsPane").hidden = true;
      renderFavorites();
      return;
    }
    if (view === "discover") {
      $("#chatEmpty").hidden = true;
      $("#contactPane").hidden = true;
      $("#favoritesPane").hidden = true;
      $("#momentsPane").hidden = false;
      state.discoverPage = "moments";
      $$("#discoverView .stub-row").forEach(r => r.classList.toggle("active", r.dataset.discover === "moments"));
      renderMoments();
      return;
    }
    $("#chatEmpty").hidden = false;
    $("#contactPane").hidden = true;
    $("#favoritesPane").hidden = true;
    $("#momentsPane").hidden = true;
    const labels = { contacts: "通讯录视图将在下一阶段接入", favorites: "收藏视图将在下一阶段接入", discover: "发现视图将在下一阶段接入" };
    const t = $("#chatEmpty .empty-text");
    if (t) t.textContent = labels[view] || "";
  }

  // ------------------------------------------------------------------ events
  document.addEventListener("click", ev => {
    const ro = ev.target.closest("[data-ro]");
    if (ro) {
      ev.preventDefault();
      ev.stopPropagation();
      showRo(ro.dataset.ro || "只读证据", ro);
      return;
    }
    const saveEl = ev.target.closest("a.save-link");
    if (saveEl) {
      ev.preventDefault();
      ev.stopPropagation();
      saveMediaLink(saveEl);
      return;
    }
    const moneyJump = ev.target.closest("[data-money-jump]");
    if (moneyJump) {
      const mm = findMessageGlobal(moneyJump.dataset.moneyJump);
      closeDetailModal();
      if (mm && SESSION_BY_ID.has(mm.session)) {
        openSession(mm.session, { focusMid: mm.id });
      } else if (mm) {
        state.sid = mm.session;
        setActiveView("chats", true);
        renderChatHeader(SESSION_BY_ID.get(mm.session));
        renderMessages(mm.session, mm.id);
      }
      return;
    }
    const moneyEl = ev.target.closest("[data-money]");
    if (moneyEl) { openMoneyDetail(moneyEl.dataset.money); return; }
    const cardEl = ev.target.closest("[data-card]");
    if (cardEl) { openCardDetail(cardEl.dataset.card); return; }
    const videoDetailEl = ev.target.closest("[data-video-detail]");
    if (videoDetailEl) { openVideoDetail(videoDetailEl.dataset.videoDetail); return; }
    const videoThumbEl = ev.target.closest("[data-video-thumb]");
    if (videoThumbEl) { showLightbox(videoThumbEl.dataset.videoThumb, "视频缩略图.jpg"); return; }
    const friendEl = ev.target.closest("[data-friend-index]");
    if (friendEl) { openFriendDetail(friendEl.dataset.friendIndex); return; }
    const cardContactEl = ev.target.closest("[data-card-contact]");
    if (cardContactEl) {
      const cu = cardContactEl.dataset.cardContact;
      closeDetailModal();
      if (CONTACTS[cu]) {
        state.contactCat = "person"; state.contact = cu; state.contactQuery = "";
        const cqi = $("#contactSearchInput"); if (cqi) cqi.value = "";
        setActiveView("contacts");
        openContact(cu);
      } else {
        showRo("该账号不在通讯录中");
      }
      return;
    }
    const copyVoice = ev.target.closest("[data-copy-voice]");
    if (copyVoice) {
      const vm = findMessageGlobal(copyVoice.dataset.copyVoice);
      if (vm && vm.voice_text) copyPlainText(vm.voice_text);
      return;
    }
    if (ev.target.closest("[data-unread-only]")) {
      state.unreadOnly = !state.unreadOnly;
      renderSessionList();
      markActiveSession();
      return;
    }
    if (ev.target.closest("#foldedChatsEntry")) {
      state.foldedOpen = !state.foldedOpen;
      renderSessionList();
      markActiveSession();
      return;
    }
    if (ev.target.closest("#sessionFooter")) {
      state.pinnedCollapsed = !state.pinnedCollapsed;
      renderSessionList();
      markActiveSession();
      return;
    }
    if (ev.target.closest("#btnChatInfo")) { openChatInfo(); return; }
    if (ev.target.closest("#infoClose")) { closeChatInfo(); return; }
    if (ev.target.closest("#btnChatSearch")) { toggleChatSearch(); return; }
    if (ev.target.closest("#csClose")) { closeChatSearch(); return; }
    if (ev.target.closest("#csPrev")) { jumpChatSearch(-1); return; }
    if (ev.target.closest("#csNext")) { jumpChatSearch(1); return; }
    const favCat = ev.target.closest("[data-fav-cat]");
    if (favCat) {
      state.favCat = favCat.dataset.favCat;
      state.favQuery = "";
      const fi = $("#favoriteSearchInput"); if (fi) fi.value = "";
      renderFavorites();
      const pane = $("#favoritesPane"); if (pane) pane.scrollTop = 0;
      return;
    }
    const favCard = ev.target.closest("[data-fav]");
    if (favCard) { openFavDetail(favCard.dataset.fav); return; }
    const disc = ev.target.closest("[data-discover]");
    if (disc) {
      state.discoverPage = disc.dataset.discover;
      $$("#discoverView .stub-row").forEach(r => r.classList.toggle("active", r.dataset.discover === state.discoverPage));
      renderMoments();
      return;
    }
    const im = ev.target.closest("[data-info-member]");
    if (im) {
      state.contact = im.dataset.infoMember;
      state.contactCat = "person"; state.contactQuery = "";
      const cq = $("#contactSearchInput"); if (cq) cq.value = "";
      setActiveView("contacts");
      return;
    }
    const imore = ev.target.closest("[data-info-more]");
    if (imore) {
      state.infoShowAll = !state.infoShowAll;
      const g = GROUPS[state.sid] || { members: [] };
      const host = $("#ciMembers");
      if (host) host.innerHTML = groupMembersHTML(g, state.infoQuery);
      return;
    }
    const icontact = ev.target.closest("[data-info-contact]");
    if (icontact) {
      state.contactCat = "person"; state.contactQuery = "";
      const cq = $("#contactSearchInput"); if (cq) cq.value = "";
      state.contact = icontact.dataset.infoContact;
      setActiveView("contacts");
      return;
    }
    const vb = ev.target.closest("[data-audio]");
    if (vb) { playVoice(vb); return; }
    const vtt = ev.target.closest("[data-voice-text-toggle]");
    if (vtt) {
      const box = vtt.closest(".voice-asr");
      const card = box && box.querySelector(".voice-text-card");
      if (card) { card.hidden = !card.hidden; vtt.textContent = card.hidden ? "转文字" : "收起文字"; }
      return;
    }
    const mg = ev.target.closest("[data-merge]");
    if (mg) { openMerge(mg.dataset.merge); return; }
    const sv = ev.target.closest("[data-view]");
    if (sv) {
      setActiveView(sv.dataset.view);
      return;
    }
    const cr = ev.target.closest("[data-contact]");
    if (cr) {
      if (CONTACTS[cr.dataset.contact]) openContact(cr.dataset.contact);
      else showRo("该数据包未包含该联系人的详细资料", cr);
      return;
    }
    const ccat = ev.target.closest("[data-contact-cat]");
    if (ccat) {
      state.contactCat = ccat.dataset.contactCat;
      state.contactQuery = "";
      const ci = $("#contactSearchInput");
      if (ci) ci.value = "";
      renderContacts();
      const host = $("#contactsList");
      if (host) host.scrollTop = 0;
      return;
    }
    const cchat = ev.target.closest("[data-contact-chat]");
    if (cchat) {
      const u = cchat.dataset.contactChat;
      const s = SESSIONS.find(x => x.username === u);
      if (s) openSession(u);
      else showRo("该联系人没有可查看的会话", cchat);
      return;
    }
    const ses = ev.target.closest("[data-session]");
    if (ses) {
      const ssObj = SESSION_BY_ID.get(ses.dataset.session);
      if (ssObj && ssObj.folded) state.foldedOpen = true;
      openSession(ses.dataset.session);
      return;
    }
    const ss = ev.target.closest("[data-search-session]");
    if (ss) { openSession(ss.dataset.searchSession); return; }
    const sm = ev.target.closest("[data-search-msg]");
    if (sm) {
      const sid = sm.dataset.searchMsg, mid = sm.dataset.mid;
      state.sid = sid;
      setActiveView("chats", true);
      $("#chatEmpty").hidden = true;
      $("#chatMain").hidden = false;
      clearSearch();
      markActiveSession();
      renderChatHeader(SESSION_BY_ID.get(sid));
      renderMessages(sid, mid);
      return;
    }
    const sc = ev.target.closest("[data-search-contact]");
    if (sc) {
      const u = sc.dataset.searchContact;
      const s = SESSIONS.find(x => x.username === u);
      if (s) openSession(u);
      else showRo("该联系人没有可查看的会话", sc);
      return;
    }
    const gal = ev.target.closest("[data-gallery-img]");
    if (gal) {
      showLightbox(gal.dataset.galleryImg, "朋友圈图片.jpg");
      return;
    }
    const favImg = ev.target.closest(".fav-detail-img");
    if (favImg) {
      showLightbox(favImg.dataset.favFull || favImg.src, "收藏图片.jpg");
      return;
    }
    const mergeImg = ev.target.closest(".merge-img");
    if (mergeImg) {
      showLightbox(mergeImg.dataset.mergeImg || mergeImg.src, "合并转发图片.jpg");
      return;
    }
    const img = ev.target.closest(".img-message");
    if (img) {
      const src = img.dataset.full || img.src;
      showLightbox(src, "聊天图片.jpg");
    }
  });
  $("#lightbox").addEventListener("click", ev => {
    if (ev.target.closest("#lightboxSave")) return;
    $("#lightbox").hidden = true;
  });
  document.addEventListener("keydown", ev => {
    if (ev.key === "Escape") {
      $("#lightbox").hidden = true;
      const mm = $("#mergeModal");
      if (mm) mm.hidden = true;
      const fm = $("#favModal");
      if (fm) fm.hidden = true;
      closeDetailModal();
      closeChatInfo();
      closeChatSearch();
    }
    if (ev.key === "Enter" || ev.key === " ") {
      const t = ev.target.closest && ev.target.closest("[data-ro]");
      if (t) {
        ev.preventDefault();
        showRo(t.dataset.ro || "只读证据", t);
      }
      const sm = ev.target.closest && ev.target.closest("[data-search-msg]");
      if (sm && ev.key === "Enter") sm.click();
    }
  });
  const searchInput = $("#searchInput");
  if (searchInput) {
    searchInput.addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        state.query = searchInput.value.trim();
        renderSearch(state.query);
      }, 70);
    });
    searchInput.addEventListener("keydown", ev => {
      if (ev.key === "Escape") { searchInput.value = ""; state.query = ""; renderSearch(""); }
    });
  }
  $("#messageScroller").addEventListener("scroll", () => { /* reserved for paging */ });
  const ci = $("#contactSearchInput");
  if (ci) ci.addEventListener("input", () => {
    state.contactQuery = ci.value.trim();
    renderContacts();
  });
  document.addEventListener("input", ev => {
    if (ev.target && ev.target.id === "infoSearchInput") {
      state.infoQuery = ev.target.value.trim();
      const g = GROUPS[state.sid] || { members: [] };
      const host = $("#ciMembers");
      if (host) host.innerHTML = groupMembersHTML(g, state.infoQuery);
    }
  });
  const fi = $("#favoriteSearchInput");
  if (fi) fi.addEventListener("input", () => {
    state.favQuery = fi.value.trim();
    renderFavorites();
  });
  const csi = $("#chatSearchInput");
  if (csi) {
    let csTimer = 0;
    csi.addEventListener("input", () => {
      clearTimeout(csTimer);
      csTimer = setTimeout(runChatSearch, 80);
    });
    csi.addEventListener("keydown", ev => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        if (state.csMatches.length) jumpChatSearch(ev.shiftKey ? -1 : 1);
        else runChatSearch();
      } else if (ev.key === "Escape") {
        ev.preventDefault();
        closeChatSearch();
      }
    });
  }

  // ------------------------------------------------------------------ boot
  function paintOwner() {
    const btn = $("#ownerAvatar");
    if (!btn) return;
    const src = META.owner_avatar || "";
    if (src) btn.innerHTML = `<img src="${esc(src)}" alt="" draggable="false">`;
    else btn.innerHTML = `<span class="av-letter">${esc(firstChar(META.account_display || D.owner || "我"))}</span>`;
  }
  function boot() {
    document.title = "微信（只读证据）" + (META.package_name ? " · " + META.package_name : "");
    paintOwner();
    paintUnreadBadge();
    paintExtractionStamp();
    paintUnreadSummary();
    paintFoldPinned();
    const mc = $("#discoverMomentsCount");
    if (mc) mc.textContent = MOMENTS.length ? String(MOMENTS.length) : "";
    renderSessionList();
    const hashParams = new URLSearchParams(location.hash.replace(/^#/, ""));
    const hash = hashParams.get("session");
    const focusMid = hashParams.get("mid") || null;
    const first = (hash && SESSION_BY_ID.has(hash)) ? hash : (SESSIONS[0] && SESSIONS[0].username);
    if (first) openSession(first, { focusMid });
    else setActiveView("chats");
    console.log("[微信还原] ready", JSON.stringify({ messages: META.message_count, sessions: META.session_count, cutoff: META.cutoff_text || null }));
  }
  window.addEventListener("hashchange", () => {
    const params = new URLSearchParams(location.hash.replace(/^#/, ""));
    const sid = params.get("session");
    if (sid && SESSION_BY_ID.has(sid)) {
      openSession(sid, { focusMid: params.get("mid") || null });
    }
  });
  boot();
})();
