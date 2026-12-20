# -*- coding: utf-8 -*-
"""由 summary.json + graph.json 生成自包含 ECharts 仪表盘 report.html。

图表遵循 dataviz skill：配色用 CSS 变量（light/dark 双选）、细标记、悬停
tooltip、legend 恒有（>=2 系列）、表格视图、单轴。ECharts 本地优先 + CDN 兜底。

交互改进：
  - 分区折叠（<details>），默认只展开「活跃趋势·按天」，其余点击进入；
  - 全局偏好工具栏：时间窗（近7/30/90天）+ 前 N（10/20/30/50/100）+ 同群共现线开关；
  - 人物默认只显示「备注/昵称」（不含微信号），微信号移入详情弹窗并带复制按钮；
  - 关系图默认 ego 视角（owner + 直接联系人），共现线默认隐藏。
"""
from __future__ import annotations

import html
import json
import os

# __SUMMARY_JSON__ / __GRAPH_JSON__ 占位符由 render() 注入
HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN" data-theme="light">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>微信取证分析报告</title>
<style>
:root {
  --page: #f9f9f7;
  --surface-1: #fcfcfb;
  --text-primary: #0b0b0b;
  --text-secondary: #52514e;
  --muted: #898781;
  --grid: #e1e0d9;
  --baseline: #c3c2b7;
  --border: rgba(11,11,11,0.10);
  --series-1: #2a78d6; --series-2: #eb6834; --series-3: #1baf7a;
  --series-4: #eda100; --series-5: #e87ba4; --series-6: #008300;
  --series-7: #4a3aa7; --series-8: #e34948;
}
:root[data-theme="dark"] {
  --page: #0d0d0d;
  --surface-1: #1a1a19;
  --text-primary: #ffffff;
  --text-secondary: #c3c2b7;
  --muted: #898781;
  --grid: #2c2c2a;
  --baseline: #383835;
  --border: rgba(255,255,255,0.10);
  --series-1: #3987e5; --series-2: #d95926; --series-3: #199e70;
  --series-4: #c98500; --series-5: #d55181; --series-6: #008300;
  --series-7: #9085e9; --series-8: #e66767;
}
* { box-sizing: border-box; }
body {
  margin: 0; background: var(--page); color: var(--text-primary);
  font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
  line-height: 1.5;
}
.viz-root { max-width: 1200px; margin: 0 auto; padding: 24px 24px 64px; }
header { display: flex; align-items: baseline; justify-content: space-between; gap: 16px; flex-wrap: wrap; }
h1 { font-size: 24px; margin: 0 0 4px; }
.meta { color: var(--text-secondary); font-size: 13px; }
.meta .badge { display: inline-block; padding: 1px 8px; border-radius: 999px;
  border: 1px solid var(--border); margin-left: 8px; font-size: 12px; }
button#themeToggle {
  background: var(--surface-1); color: var(--text-primary);
  border: 1px solid var(--border); border-radius: 8px; padding: 6px 14px;
  font: inherit; font-size: 13px; cursor: pointer;
}
/* 偏好工具栏 */
.toolbar { position: sticky; top: 0; z-index: 40; background: var(--page);
  border: 1px solid var(--border); border-radius: 12px; padding: 10px 14px;
  margin: 16px 0 8px; display: flex; flex-wrap: wrap; gap: 14px; align-items: center;
  font-size: 13px; color: var(--text-secondary); box-shadow: 0 4px 16px rgba(0,0,0,.06); }
.toolbar label { display: inline-flex; align-items: center; gap: 6px; white-space: nowrap; }
.toolbar select, .toolbar .btn { background: var(--surface-1); color: var(--text-primary);
  border: 1px solid var(--border); border-radius: 6px; padding: 4px 8px;
  font: inherit; font-size: 13px; }
.toolbar input[type=checkbox] { accent-color: var(--series-1); width: 14px; height: 14px; }
.toolbar .btn { cursor: pointer; }
.tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
  gap: 12px; margin: 20px 0 8px; }
.tile { background: var(--surface-1); border: 1px solid var(--border);
  border-radius: 12px; padding: 16px; }
.tile .label { color: var(--text-secondary); font-size: 12px; }
.tile .value { font-size: 26px; font-weight: 600; margin-top: 4px;
  font-variant-numeric: tabular-nums; }
.tile .sub { color: var(--muted); font-size: 11px; }
/* 折叠分区 */
details.sec { margin-top: 20px; background: var(--surface-1);
  border: 1px solid var(--border); border-radius: 12px; overflow: hidden; }
details.sec > summary { cursor: pointer; list-style: none; padding: 14px 18px;
  display: flex; align-items: center; justify-content: space-between; user-select: none; }
details.sec > summary::-webkit-details-marker { display: none; }
details.sec > summary h2 { margin: 0; font-size: 16px; color: var(--text-primary); }
details.sec > summary::after { content: '▸'; color: var(--muted); transition: transform .15s;
  font-size: 14px; margin-left: 12px; }
details.sec[open] > summary::after { transform: rotate(90deg); }
details.sec > summary:hover h2 { color: var(--series-1); }
.sec-body { padding: 0 18px 18px; }
.chart { width: 100%; height: 340px; background: var(--surface-1);
  border: 1px solid var(--border); border-radius: 10px; }
.chart.tall { height: 560px; }
table { width: 100%; border-collapse: collapse; font-size: 13px;
  background: var(--surface-1); border: 1px solid var(--border); border-radius: 10px; overflow: hidden; }
th, td { text-align: left; padding: 8px 12px; border-bottom: 1px solid var(--grid); }
th { color: var(--text-secondary); font-weight: 600; }
td.num { font-variant-numeric: tabular-nums; text-align: right; }
tr:last-child td { border-bottom: none; }
.note { color: var(--muted); font-size: 12px; margin-top: 32px; }
.recv { color: var(--series-3); font-weight: 600; }
.sent { color: var(--series-2); font-weight: 600; }
td.mono { font-family: ui-monospace, "Cascadia Code", Consolas, monospace;
  font-size: 12px; word-break: break-all; }
.graph-legend { color: var(--text-secondary); font-size: 12px; margin: 0 0 8px; }
.graph-legend .solid { color: var(--series-1); font-weight: 600; }
.graph-legend .dash { color: var(--muted); }
.cluster { background: var(--surface-1); border: 1px solid var(--border);
  border-radius: 10px; padding: 12px 16px; margin-bottom: 10px; }
.cluster-name { font-weight: 600; margin-bottom: 4px; }
.cluster-members { color: var(--text-secondary); font-size: 13px; }
tr[data-username] { cursor: pointer; }
tr[data-username]:hover td { background: var(--page); }
.overlay { position: fixed; inset: 0; background: rgba(0,0,0,.45);
  display: flex; align-items: center; justify-content: center; z-index: 50; padding: 16px; }
.overlay[hidden] { display: none; }
.modal { background: var(--surface-1); color: var(--text-primary);
  border: 1px solid var(--border); border-radius: 16px;
  width: min(660px, 94vw); max-height: 86vh; overflow: auto;
  padding: 20px 24px; box-shadow: 0 16px 64px rgba(0,0,0,.35); }
.modal-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; }
.modal-title { font-size: 20px; font-weight: 600; word-break: break-all; }
.modal-sub { color: var(--text-secondary); font-size: 13px; margin-top: 2px; word-break: break-all; }
.copybtn { margin-left: 8px; font-size: 11px; padding: 1px 8px; border-radius: 6px;
  border: 1px solid var(--border); background: var(--page); color: var(--text-secondary);
  cursor: pointer; vertical-align: middle; }
.copybtn:hover { color: var(--series-1); }
.modal-close { background: none; border: none; font-size: 26px; color: var(--muted);
  cursor: pointer; line-height: 1; padding: 0 4px; }
.modal-close:hover { color: var(--text-primary); }
.modal-body { margin-top: 16px; }
.detail-tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(118px,1fr));
  gap: 10px; margin-bottom: 6px; }
.detail-tile { background: var(--page); border: 1px solid var(--border);
  border-radius: 10px; padding: 10px 12px; }
.detail-tile .label { color: var(--text-secondary); font-size: 11px; }
.detail-tile .value { font-size: 18px; font-weight: 600; margin-top: 2px;
  font-variant-numeric: tabular-nums; }
.detail-sec { margin-top: 16px; }
.detail-sec h3 { font-size: 13px; color: var(--text-secondary); margin: 0 0 8px; font-weight: 600; }
.msg-item { padding: 6px 0; border-bottom: 1px solid var(--grid); font-size: 13px; }
.msg-item:last-child { border-bottom: none; }
.msg-item .t { color: var(--muted); font-size: 11px; }
.msg-item .out { color: var(--series-1); font-weight: 600; }
.msg-item .in { color: var(--series-2); font-weight: 600; }
.msg-ctrl { display: flex; flex-wrap: wrap; align-items: center; gap: 8px;
  margin-bottom: 10px; font-size: 12px; color: var(--text-secondary); }
.msg-ctrl select, .msg-ctrl input { background: var(--page); color: var(--text-primary);
  border: 1px solid var(--border); border-radius: 6px; padding: 4px 6px;
  font: inherit; font-size: 12px; }
/* 时序还原 */
.tl-day { font-weight: 600; color: var(--text-secondary); font-size: 13px;
  padding: 12px 0 4px; margin-top: 10px; border-top: 2px solid var(--border); }
.tl-day:first-child { border-top: none; margin-top: 0; }
.tl-item { padding: 5px 0; border-bottom: 1px solid var(--grid); font-size: 13px; }
.tl-item .tl-sess { color: var(--series-1); font-weight: 600; }
.tl-item .tl-sender { color: var(--text-secondary); }
.tl-item .tl-tag { color: var(--muted); font-size: 11px; margin-left: 4px; }
/* 行为画像 */
.prof-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); gap: 12px; }
.prof-card { background: var(--surface-1); border: 1px solid var(--border);
  border-radius: 10px; padding: 12px 14px; cursor: pointer; }
.prof-card:hover { border-color: var(--series-1); }
.prof-name { font-weight: 600; font-size: 14px; }
.prof-name .badge { font-weight: 400; }
.prof-sub { color: var(--text-secondary); font-size: 12px; margin: 2px 0 8px; }
.prof-hour { display: flex; align-items: flex-end; gap: 1px; height: 36px; margin: 6px 0 4px; }
.prof-hour i { flex: 1; background: var(--series-1); opacity: .55; min-height: 1px;
  border-radius: 1px 1px 0 0; }
.prof-hour i.peak { opacity: 1; background: var(--series-2); }
.prof-ratio { display: flex; height: 6px; border-radius: 3px; overflow: hidden;
  margin: 6px 0; background: var(--grid); }
.prof-ratio .o { background: var(--series-1); }
.prof-ratio .i { background: var(--series-2); }
.prof-line { font-size: 12px; color: var(--text-secondary); margin: 3px 0; }
.prof-line b { color: var(--text-primary); font-weight: 600; }
.prof-m { display: inline-block; background: var(--page); border: 1px solid var(--border);
  border-radius: 999px; padding: 0 8px; font-size: 11px; color: var(--text-secondary);
  margin: 0 4px 4px 0; }
/* 关键词聚类 */
.subh { font-size: 13px; color: var(--text-secondary); margin: 18px 0 8px; font-weight: 600; }
.kwlink { color: var(--series-1); cursor: pointer; }
.kwlink:hover { text-decoration: underline; }
.kw-sample { padding: 4px 8px; margin: 3px 0; background: var(--page);
  border: 1px solid var(--grid); border-radius: 8px; font-size: 12px; }
.kw-sample .t { color: var(--muted); font-size: 11px; }
@media (prefers-color-scheme: dark) {
  :root:where(:not([data-theme="light"])) { --page: #0d0d0d; --surface-1: #1a1a19;
    --text-primary: #ffffff; --text-secondary: #c3c2b7; --muted: #898781;
    --grid: #2c2c2a; --baseline: #383835; --border: rgba(255,255,255,0.10);
    --series-1: #3987e5; --series-2: #d95926; --series-3: #199e70;
    --series-4: #c98500; --series-5: #d55181; --series-6: #008300;
    --series-7: #9085e9; --series-8: #e66767; }
}
</style>
</head>
<body>
<div class="viz-root">
  <header>
    <div>
      <h1>微信取证分析报告</h1>
      <div class="meta" id="metaLine"></div>
    </div>
    <button id="themeToggle" type="button">深色</button>
  </header>

  <div class="toolbar" id="toolbar">
    <label>时间窗
      <select id="winSel">
        <option value="7">近 7 天</option>
        <option value="30" selected>近 30 天</option>
        <option value="90">近 90 天</option>
      </select>
    </label>
    <label>显示前
      <select id="topNsel">
        <option value="10">10</option>
        <option value="20">20</option>
        <option value="30" selected>30</option>
        <option value="50">50</option>
        <option value="100">100</option>
      </select>
    </label>
    <label><input type="checkbox" id="cooccurChk"> 同群共现线</label>
    <label><input type="checkbox" id="wxidChk"> 显示微信号</label>
    <button class="btn" id="allToggle" type="button">全部展开</button>
    __ENTITIES_BTN__
  </div>

  <div class="tiles" id="tiles"></div>

  <details class="sec" id="secDaily" open>
    <summary><h2>活跃趋势 · 按天</h2></summary>
    <div class="sec-body"><div class="chart" id="dailyChart"></div></div>
  </details>

  <details class="sec" id="secHourly">
    <summary><h2>活跃趋势 · 按小时（24 小时分布）</h2></summary>
    <div class="sec-body"><div class="chart" id="hourlyChart"></div></div>
  </details>

  <details class="sec" id="secType">
    <summary><h2>消息类型分布</h2></summary>
    <div class="sec-body"><div class="chart" id="typeChart"></div></div>
  </details>

  <details class="sec" id="secTop">
    <summary><h2 id="topChartTitle">关系网 Top</h2></summary>
    <div class="sec-body"><div class="chart" id="topChart"></div></div>
  </details>

  <details class="sec" id="secGraph">
    <summary><h2>人物关系网络（本人视角 · 点击节点看详情）</h2></summary>
    <div class="sec-body">
      <div class="graph-legend"><span class="solid">━━</span> 实线＝直接互动（越粗越频繁）　<span class="dash">╌╌</span> 虚线＝同群共现（勾选「同群共现线」后显示）　·　节点大小＝活跃度</div>
      <div class="chart tall" id="graphChart"></div>
    </div>
  </details>

  <details class="sec" id="secRelations">
    <summary><h2>关系明细（人物对 · 共同群）</h2></summary>
    <div class="sec-body"><div id="relationList"></div></div>
  </details>

  <details class="sec" id="secClusters">
    <summary><h2>社交圈分组（同群共性）</h2></summary>
    <div class="sec-body"><div id="clusterList"></div></div>
  </details>

  <details class="sec" id="secKeyPlayers">
    <summary><h2>关系网深化 · 关键人物（枢纽 / 桥梁 / 社区）</h2></summary>
    <div class="sec-body">
      <div class="graph-legend">同群共现图上的社会网络分析：枢纽＝加权度（社交面广度）　桥梁＝中介中心性（连接不同圈子的关键中介者）　社区＝标签传播聚类。</div>
      <div id="kpList"></div>
    </div>
  </details>

  <details class="sec" id="secGroup">
    <summary><h2>群活跃榜</h2></summary>
    <div class="sec-body"><div class="chart" id="groupChart"></div></div>
  </details>

  <details class="sec" id="secTopTable">
    <summary><h2 id="topTableTitle">附表 · 关系网</h2></summary>
    <div class="sec-body"><div id="topTable"></div></div>
  </details>

  <details class="sec" id="secGroupTable">
    <summary><h2>附表 · 群活跃榜</h2></summary>
    <div class="sec-body"><div id="groupTable"></div></div>
  </details>

  <details class="sec" id="secProfile">
    <summary><h2>行为画像（活跃时段 / 类型 / 收发 / 媒体偏好）</h2></summary>
    <div class="sec-body">
      <div class="graph-legend">按当前时间窗活跃度排序，点击卡片查看该对象详情与最近消息。</div>
      <div class="prof-grid" id="profileList"></div>
    </div>
  </details>

  <details class="sec" id="secKeywords">
    <summary><h2>关键词聚类（话题挖掘）</h2></summary>
    <div class="sec-body">
      <div class="graph-legend">点击词频柱 / 共现节点查看样例消息与主要会话 · 节点同色＝同一话题簇（纯本地分词，无外部分词库）。</div>
      <div class="chart" id="kwChart" style="height:460px"></div>
      <div class="chart tall" id="kwGraph"></div>
      <h3 class="subh">话题簇（关键词共现聚类）</h3>
      <div id="kwClusterList"></div>
      <div id="kwDetail"></div>
    </div>
  </details>

  <details class="sec" id="secTimeline">
    <summary><h2>时序还原 · 事件时间线（全量消息）</h2></summary>
    <div class="sec-body">
      <div class="msg-ctrl">
        <select id="tlType">
          <option value="all">全部类型</option>
          <option value="1">文本</option>
          <option value="3">图片</option>
          <option value="34">语音</option>
          <option value="43">视频</option>
          <option value="47">表情</option>
          <option value="49">应用消息</option>
          <option value="50">通话</option>
          <option value="10000">系统</option>
        </select>
        <select id="tlDir">
          <option value="all">全部方向</option>
          <option value="out">我发出</option>
          <option value="in">我收到</option>
        </select>
        <input type="text" id="tlSession" placeholder="筛选会话（昵称/备注）" style="flex:1;min-width:150px">
        <input type="text" id="tlKeyword" placeholder="正文关键词" style="flex:1;min-width:130px">
        <input type="date" id="tlFrom"> ~ <input type="date" id="tlTo">
        <button class="btn" id="tlReset" type="button">重置</button>
      </div>
      <div class="graph-legend" id="tlMeta"></div>
      <div id="tlList"></div>
      <button class="btn" id="tlMore" type="button" style="margin-top:8px">加载更多</button>
    </div>
  </details>

  __TRANSFERS_HTML__

  __PAY_HTML__

  __EVIDENCE_HTML__

  <p class="note">合规声明：本报告仅处理自有/授权账号数据。报告含明文敏感数据，用毕即删，勿外传。</p>
</div>

<div id="detailOverlay" class="overlay" hidden>
  <div class="modal">
    <div class="modal-head">
      <div>
        <div class="modal-title" id="detailTitle">—</div>
        <div class="modal-sub" id="detailSub"></div>
      </div>
      <button id="detailClose" class="modal-close" type="button">×</button>
    </div>
    <div class="modal-body" id="detailBody"></div>
  </div>
</div>

<script id="summaryData" type="application/json">__SUMMARY_JSON__</script>
<script id="graphData" type="application/json">__GRAPH_JSON__</script>
<script id="keywordsData" type="application/json">__KEYWORDS_JSON__</script>

<script src="timeline.js"></script>
<script src="echarts.min.js"></script>
<script>if(!window.echarts){document.write('<script src="https://cdn.jsdelivr.net/npm/echarts@5.5.1/dist/echarts.min.js"><\/script>');}</script>
<script>
(function () {
  const summary = JSON.parse(document.getElementById('summaryData').textContent);
  const graph = JSON.parse(document.getElementById('graphData').textContent);
  const keywords = JSON.parse(document.getElementById('keywordsData').textContent);
  const ov = summary.overview;

  const css = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  const C = () => ({
    text: css('--text-primary'), text2: css('--text-secondary'), muted: css('--muted'),
    grid: css('--grid'), baseline: css('--baseline'),
    s1: css('--series-1'), s2: css('--series-2'), s3: css('--series-3'),
    s4: css('--series-4'), s6: css('--series-6'), s7: css('--series-7'), s8: css('--series-8'),
  });

  // ---- 全局偏好 ----
  const winLabel = { 7: '近 7 天', 30: '近 30 天', 90: '近 90 天' };
  const LS_PREF = 'wxReportPrefs', LS_SEC = 'wxReportSecs';
  const prefs = { window: '30', topN: 30, cooccur: false, showWxid: false };
  function readPrefs() {
    prefs.window = document.getElementById('winSel').value;
    prefs.topN = parseInt(document.getElementById('topNsel').value, 10);
    prefs.cooccur = document.getElementById('cooccurChk').checked;
    prefs.showWxid = document.getElementById('wxidChk').checked;
  }
  function persistPrefs() { try { localStorage.setItem(LS_PREF, JSON.stringify(prefs)); } catch (e) {} }
  function loadPrefs() {
    let p = {};
    try { p = JSON.parse(localStorage.getItem(LS_PREF) || '{}'); } catch (e) {}
    if (p.window) document.getElementById('winSel').value = p.window;
    if (p.topN) document.getElementById('topNsel').value = p.topN;
    if ('cooccur' in p) document.getElementById('cooccurChk').checked = !!p.cooccur;
    if ('showWxid' in p) document.getElementById('wxidChk').checked = !!p.showWxid;
  }

  // ---- 元信息 ----
  const metaLine = document.getElementById('metaLine');
  metaLine.innerHTML =
    '账号 <b>' + (summary.meta.owner || '—') + '</b>' +
    ' · 生成时间 ' + (summary.meta.generated || '—') +
    (summary.meta.redact ? '<span class="badge">已脱敏</span>' : '<span class="badge">含明文</span>');

  // ---- 工具函数 ----
  const fmt = (n) => (n == null ? '—' : Number(n).toLocaleString('zh-CN'));
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g,
    (m) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[m]));
  const kindName = { person: '个人', group: '群聊', official: '公众号', system: '系统' };
  function showName(t) {
    if (prefs.showWxid) return t.display || t.name || t.username || '';
    return t.name || t.display || t.username || '';
  }
  function activeKey() { return 'recent' + prefs.window; }
  function visibleContacts() {
    const key = activeKey();
    let list = (summary.top_contacts || []).slice();
    list.sort((a, b) => ((b[key] || 0) - (a[key] || 0)) || ((b.count || 0) - (a.count || 0)));
    return { list, show: list.slice(0, prefs.topN), key };
  }

  // ---- 行为画像 ----
  function profileCard(t) {
    const p = t.profile || {};
    const hourly = p.hourly || [];
    const hmax = Math.max.apply(null, hourly.concat([1]));
    const bars = hourly.map(h =>
      '<i class="' + (h > 0 && h === hmax ? 'peak' : '') + '" style="height:' +
      Math.round(h / hmax * 100) + '%" title="' + h + ' 条"></i>').join('');
    const types = (p.types || []).slice(0, 4)
      .map(x => esc(x.name) + ' ' + fmt(x.count)).join(' · ') || '—';
    const out = t.out_count || 0, inn = t.in_count || 0, tot = out + inn;
    const opct = tot ? Math.round(out / tot * 100) : 0;
    const media = ['图片', '语音', '视频', '文件', '链接', '转账', '红包']
      .filter(m => (p.media || {})[m])
      .map(m => '<span class="prof-m">' + m + ' ' + fmt((p.media || {})[m]) + '</span>').join('');
    const topDay = (p.top_days || [])[0];
    return '<div class="prof-card" data-username="' + esc(t.username) + '">' +
      '<div class="prof-name">' + esc(showName(t)) +
        ' <span class="badge">' + esc(kindName[t.kind] || t.kind) + '</span></div>' +
      '<div class="prof-sub">' + winLabel[prefs.window] + ' ' + fmt(t[activeKey()] || 0) +
        ' 条 · 总 ' + fmt(t.count) + ' · 日均 ' + (p.avg_per_day || 0) +
        ' · 活跃 ' + fmt(p.active_days) + ' 天</div>' +
      '<div class="prof-hour" title="24 小时活跃分布（高亮为峰值时段）">' + bars + '</div>' +
      '<div class="prof-line">类型：' + types + '</div>' +
      '<div class="prof-ratio"><span class="o" style="width:' + opct +
        '%"></span><span class="i" style="width:' + (100 - opct) + '%"></span></div>' +
      '<div class="prof-line">收发：我发 <b>' + fmt(out) + '</b> / 我收 <b>' + fmt(inn) +
        '</b>（' + opct + '% / ' + (100 - opct) + '%）</div>' +
      (media ? '<div style="margin-top:4px">' + media + '</div>' : '') +
      '<div class="prof-line">' +
        (p.first_time ? esc((p.first_time || '').slice(0, 10)) + ' ~ ' +
          esc((p.last_time || '').slice(0, 10)) : '') +
        (topDay ? ' · 峰值 ' + esc(topDay.date) + '（' + fmt(topDay.count) + '）' : '') +
      '</div></div>';
  }
  function buildProfiles() {
    const vis = visibleContacts();
    document.getElementById('profileList').innerHTML =
      vis.show.map(profileCard).join('') ||
      '<div class="note">暂无画像（Top 联系人列表为空）</div>';
  }

  // ---- 主题切换 ----
  const btn = document.getElementById('themeToggle');
  btn.addEventListener('click', () => {
    const root = document.documentElement;
    const dark = root.getAttribute('data-theme') === 'dark';
    root.setAttribute('data-theme', dark ? 'light' : 'dark');
    btn.textContent = dark ? '深色' : '浅色';
    buildAll();
  });

  // ---- 详情弹窗 ----
  let currentMsgs = null;
  const subtype49 = {4:'音乐',5:'链接',6:'文件',8:'小程序',19:'合并转发',33:'小程序',
    36:'视频号',51:'视频号',57:'引用',62:'表情雨',2000:'转账',2001:'红包',2003:'群收款'};
  const typeName = {37:'好友验证',40:'系统',42:'名片'};
  function msgTag(m) {
    if (!m || m.type === 1 || m.type == null) return '';
    if (m.type === 49) {
      let sl = subtype49[m.subtype];
      if (m.subtype === 2001 && (m.text || '').indexOf('群收款') >= 0) sl = '群收款';
      return '<span class="t">[' + (sl || '应用') + ']</span> ';
    }
    return '<span class="t">[' + (typeName[m.type] || ('类型' + m.type)) + ']</span> ';
  }
  function renderMsgs(msgs) {
    const limitEl = document.getElementById('msgLimit');
    const fromEl = document.getElementById('msgFrom');
    const toEl = document.getElementById('msgTo');
    const limit = limitEl ? parseInt(limitEl.value, 10) : 0;
    const from = fromEl ? fromEl.value : '';
    const to = toEl ? toEl.value : '';
    let list = msgs || [];
    if (from) list = list.filter(m => (m.time || '') >= from + ' 00:00:00');
    if (to) list = list.filter(m => (m.time || '') <= to + ' 23:59:59');
    const total = list.length;
    if (limit > 0) list = list.slice(0, limit);
    const el = document.getElementById('msgList');
    if (!el) return;
    if (!list.length) {
      el.innerHTML = '<div class="msg-item" style="color:var(--muted)">该时间段无消息</div>';
      return;
    }
    el.innerHTML = list.map(m => '<div class="msg-item"><span class="t">' + esc(m.time) +
      '</span> <span class="' + (m.is_out ? 'out' : 'in') + '">' +
      (m.is_out ? '发出' : '收到') + '</span><br>' + msgTag(m) + esc(m.text) + '</div>').join('') +
      '<div class="t" style="margin-top:6px">匹配 ' + fmt(total) + ' 条，显示 ' + fmt(list.length) + ' 条</div>';
  }
  function renderMembers(members) {
    const el = document.getElementById('memberList');
    if (!el) return;
    const q = (document.getElementById('memberSearch').value || '').trim().toLowerCase();
    let list = members || [];
    if (q) list = list.filter(m =>
      ((m.name || m.display || '') + '').toLowerCase().includes(q) ||
      (m.username || '').toLowerCase().includes(q));
    el.innerHTML = list.length
      ? list.map(m => '<div class="msg-item">' + esc(showName(m)) +
          ' <span class="t">' + fmt(m.count) + ' 条 · ' + esc(m.last || '') + '</span></div>').join('')
      : '<div class="msg-item" style="color:var(--muted)">无匹配成员</div>';
  }
  function copyText(txt, btnEl) {
    const done = () => { btnEl.textContent = '已复制'; setTimeout(() => { btnEl.textContent = '复制'; }, 1200); };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(txt).then(done).catch(() => {});
    } else {
      const ta = document.createElement('textarea');
      ta.value = txt; ta.style.position = 'fixed'; ta.style.opacity = '0';
      document.body.appendChild(ta); ta.select();
      try { document.execCommand('copy'); } catch (e) {}
      document.body.removeChild(ta); done();
    }
  }
  function showDetail(username) {
    const d = summary.contact_details && summary.contact_details[username];
    if (!d) return;
    document.getElementById('detailTitle').textContent = d.name || d.display;
    document.getElementById('detailSub').innerHTML =
      (kindName[d.kind] || d.kind) + ' · 微信号 <span>' + esc(d.username) + '</span>' +
      '<button class="copybtn" id="copyWxid" type="button">复制</button>';
    let html = '<div class="detail-tiles">' +
      '<div class="detail-tile"><div class="label">总消息</div><div class="value">' + fmt(d.count) + '</div></div>' +
      '<div class="detail-tile"><div class="label">近 30 天</div><div class="value">' + fmt(d.recent) + '</div></div>' +
      '<div class="detail-tile"><div class="label">我发</div><div class="value">' + fmt(d.out_count) + '</div></div>' +
      '<div class="detail-tile"><div class="label">我收</div><div class="value">' + fmt(d.in_count) + '</div></div>' +
      '<div class="detail-tile"><div class="label">最近联系</div><div class="value" style="font-size:13px">' + esc(d.last_time_iso || '—') + '</div></div>' +
      '</div>';
    if (d.members && d.members.length) {
      html += '<div class="detail-sec"><h3>群成员（' + fmt(d.members.length) + ' 人）</h3>' +
        '<div class="msg-ctrl"><input type="text" id="memberSearch" placeholder="搜索成员昵称 / 微信号" style="flex:1;min-width:180px"></div>' +
        '<div id="memberList"></div></div>';
    } else if (d.top_senders && d.top_senders.length) {
      html += '<div class="detail-sec"><h3>群内 Top 发言者</h3>' +
        d.top_senders.map(s => '<div class="msg-item">' + esc(showName(s)) +
          ' <span class="t">' + fmt(s.count) + ' 条</span></div>').join('') + '</div>';
    }
    const msgs = d.messages || [];
    currentMsgs = msgs.length ? msgs : null;
    if (msgs.length) {
      const tmin = (d.msg_time_min || '').slice(0, 10);
      const tmax = (d.msg_time_max || '').slice(0, 10);
      html += '<div class="detail-sec"><h3>最近消息（已载入 ' + fmt(msgs.length) + ' 条）</h3>' +
        '<div class="msg-ctrl">' +
          '数量 <select id="msgLimit">' +
            '<option value="8">8</option><option value="20" selected>20</option>' +
            '<option value="50">50</option><option value="100">100</option>' +
            '<option value="0">全部</option>' +
          '</select>' +
          '　时间 <input type="date" id="msgFrom"' + (tmin ? ' min="' + tmin + '"' : '') + '> ~ ' +
          '<input type="date" id="msgTo"' + (tmax ? ' max="' + tmax + '"' : '') + '>' +
        '</div>' +
        '<div id="msgList"></div></div>';
    }
    document.getElementById('detailBody').innerHTML = html;
    document.getElementById('detailOverlay').hidden = false;
    const cp = document.getElementById('copyWxid');
    if (cp) cp.addEventListener('click', () => copyText(d.username, cp));
    if (currentMsgs) {
      ['msgLimit', 'msgFrom', 'msgTo'].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.addEventListener('change', () => renderMsgs(currentMsgs));
      });
      renderMsgs(currentMsgs);
    }
    if (d.members && d.members.length) {
      const ms = document.getElementById('memberSearch');
      if (ms) ms.addEventListener('input', () => renderMembers(d.members));
      renderMembers(d.members);
    }
  }
  document.getElementById('detailClose').addEventListener('click', () => {
    document.getElementById('detailOverlay').hidden = true;
  });
  document.getElementById('detailOverlay').addEventListener('click', (e) => {
    if (e.target === document.getElementById('detailOverlay')) {
      document.getElementById('detailOverlay').hidden = true;
    }
  });

  // ---- 概览卡片 ----
  const tiles = [
    ['消息总数', fmt(ov.messages), ''],
    ['联系人', fmt(ov.contacts), '群聊 ' + fmt(ov.groups) + ' / 公众号 ' + fmt(ov.officials)],
    ['会话记录', fmt(ov.sessions), '有消息 ' + fmt(ov.sessions_with_msg)],
    ['时间跨度', '', (ov.first_time_iso || '—') + ' 起'],
    ['最后一条', '', ov.last_time_iso || '—'],
  ];
  document.getElementById('tiles').innerHTML = tiles.map(t =>
    '<div class="tile"><div class="label">' + t[0] + '</div>' +
    '<div class="value">' + t[1] + '</div>' +
    '<div class="sub">' + t[2] + '</div></div>').join('');

  // ---- 图表 ----
  const charts = {};
  function mk(id) { return echarts.init(document.getElementById(id), null, {renderer:'canvas'}); }
  function dispose(key) { if (charts[key]) { charts[key].dispose(); delete charts[key]; } }
  const baseAxis = (c) => ({
    axisLine: { lineStyle: { color: c.baseline } },
    axisLabel: { color: c.muted },
    splitLine: { lineStyle: { color: c.grid } },
    axisTick: { show: false },
  });
  const tooltip = (c) => ({
    backgroundColor: c.text, borderWidth: 0, textStyle: { color: c.text2 },
    extraCssText: 'box-shadow:0 4px 16px rgba(0,0,0,.15);border-radius:8px;',
  });

  function buildDaily(c) {
    dispose('daily');
    const daily = summary.activity_daily || [];
    charts.daily = mk('dailyChart');
    charts.daily.setOption({
      tooltip: Object.assign(tooltip(c), { trigger: 'axis' }),
      grid: { left: 48, right: 20, top: 20, bottom: 40 },
      xAxis: Object.assign({ type: 'category', data: daily.map(d => d.date),
        boundaryGap: false }, baseAxis(c)),
      yAxis: Object.assign({ type: 'value' }, baseAxis(c)),
      dataZoom: daily.length > 120 ? [{ type: 'inside' }, { type: 'slider', height: 16, bottom: 8 }] : [],
      series: [{
        name: '消息量', type: 'line', smooth: true, showSymbol: false,
        data: daily.map(d => d.count), lineStyle: { width: 2, color: c.s1 },
        areaStyle: { color: c.s1, opacity: 0.12 },
      }],
    });
  }
  function buildHourly(c) {
    dispose('hourly');
    const hourly = summary.activity_hourly || [];
    charts.hourly = mk('hourlyChart');
    charts.hourly.setOption({
      tooltip: Object.assign(tooltip(c), { trigger: 'axis' }),
      grid: { left: 48, right: 20, top: 20, bottom: 32 },
      xAxis: Object.assign({ type: 'category', data: hourly.map((_, i) => i + ':00') }, baseAxis(c)),
      yAxis: Object.assign({ type: 'value' }, baseAxis(c)),
      series: [{
        name: '消息量', type: 'bar', data: hourly,
        itemStyle: { color: c.s1, borderRadius: [4, 4, 0, 0] }, barMaxWidth: 20,
      }],
    });
  }
  function buildType(c) {
    dispose('type');
    const types = summary.types || [];
    const typeColors = [c.s1, c.s2, c.s3, c.s4, css('--series-5'), c.s6, c.s7, c.s8];
    charts.type = mk('typeChart');
    charts.type.setOption({
      tooltip: Object.assign(tooltip(c), { trigger: 'axis' }),
      grid: { left: 110, right: 40, top: 20, bottom: 32 },
      legend: { show: false },
      xAxis: Object.assign({ type: 'value' }, baseAxis(c)),
      yAxis: Object.assign({ type: 'category', data: types.map(t => t.name).reverse() }, baseAxis(c)),
      series: [{
        name: '消息量', type: 'bar', data: types.map(t => t.count).reverse(),
        itemStyle: { borderRadius: [0, 4, 4, 0] },
        label: { show: true, position: 'right', color: c.text2,
          formatter: (p) => fmt(p.value) },
        color: (p) => typeColors[p.dataIndex % typeColors.length],
      }],
    });
  }
  function buildTop(c) {
    dispose('top');
    const vis = visibleContacts();
    const kindColor = { person: c.s1, group: c.s2, official: c.s3, system: css('--muted') };
    charts.top = mk('topChart');
    charts.top.setOption({
      tooltip: Object.assign(tooltip(c), { trigger: 'axis',
        formatter: (ps) => {
          const d = ps[0].data;
          return ps[0].name + '：' + winLabel[prefs.window] + ' ' + fmt(ps[0].value) + ' 条' +
            (d && d.total != null ? ' / 总 ' + fmt(d.total) : '') + '（点击看详情）';
        } }),
      grid: { left: 8, right: 56, top: 20, bottom: 32, containLabel: true },
      xAxis: Object.assign({ type: 'value' }, baseAxis(c)),
      yAxis: Object.assign({ type: 'category', data: vis.show.map(t => showName(t)).reverse() }, baseAxis(c)),
      series: [{
        name: '活跃', type: 'bar',
        data: vis.show.map(t => ({
          value: t[vis.key] || 0, username: t.username, total: t.count,
          itemStyle: { color: kindColor[t.kind] || c.s1, borderRadius: [0, 4, 4, 0] },
        })).reverse(),
        label: { show: true, position: 'right', color: c.text2, formatter: (p) => fmt(p.value) },
      }],
    });
    charts.top.on('click', (p) => { if (p.data && p.data.username) showDetail(p.data.username); });
  }
  function buildGroup(c) {
    dispose('group');
    const key = activeKey();
    let groups = (summary.groups || []).slice();
    groups.sort((a, b) => ((b[key] || 0) - (a[key] || 0)) || ((b.count || 0) - (a.count || 0)));
    const show = groups.slice(0, prefs.topN);
    charts.group = mk('groupChart');
    charts.group.setOption({
      tooltip: Object.assign(tooltip(c), { trigger: 'axis',
        formatter: (ps) => { const d = ps[0].data; return ps[0].name + '：' + winLabel[prefs.window] + ' ' + fmt(ps[0].value) + ' 条' + (d.total != null ? ' / 总 ' + fmt(d.total) : ''); } }),
      grid: { left: 8, right: 56, top: 20, bottom: 32, containLabel: true },
      xAxis: Object.assign({ type: 'value' }, baseAxis(c)),
      yAxis: Object.assign({ type: 'category', data: show.map(g => g.name || g.display).reverse() }, baseAxis(c)),
      series: [{
        name: '活跃', type: 'bar',
        data: show.map(g => ({ value: g[key] || 0, total: g.count,
          itemStyle: { color: c.s2, borderRadius: [0, 4, 4, 0] } })).reverse(),
        label: { show: true, position: 'right', color: c.text2, formatter: (p) => fmt(p.value) },
      }],
    });
  }
  function buildGraph(c) {
    dispose('graph');
    const vis = visibleContacts();
    const activeOf = {};
    vis.list.forEach(t => { activeOf[t.username] = t[vis.key] || 0; });
    const byId = {};
    graph.nodes.forEach(n => { byId[n.id] = n; });
    const ownerNode = graph.nodes.find(n => n.category === 'owner');
    const gNodes = [];
    if (ownerNode) gNodes.push(ownerNode);
    vis.show.forEach(t => {
      const n = byId[t.username];
      if (n && n.id !== (ownerNode && ownerNode.id)) gNodes.push(n);
    });
    const gSet = new Set(gNodes.map(n => n.id));
    const showCooccur = prefs.cooccur;
    const catColor = { owner: css('--text-primary'), person: c.s1, group: c.s2,
      official: c.s3, system: css('--muted') };
    const catNames = { owner: '本人', person: '个人', group: '群聊', official: '公众号', system: '系统' };
    const catOrder = ['owner', 'person', 'group', 'official', 'system'];
    const catIndex = {}; catOrder.forEach((k, i) => { catIndex[k] = i; });
    const sizeOf = (id) => {
      const a = activeOf[id] || 0;
      return 22 + Math.min(40, Math.floor(Math.sqrt(a)));
    };
    const nNodes = gNodes.map(n => {
      const cat = catOrder.includes(n.category) ? n.category : 'person';
      const isOwner = n.category === 'owner';
      const active = activeOf[n.id] || 0;
      return Object.assign({}, n, {
        category: catIndex[cat],
        symbolSize: isOwner ? 88 : sizeOf(n.id),
        label: { show: isOwner || active >= 5, color: c.text2,
          fontSize: isOwner ? 14 : 10, fontWeight: isOwner ? 700 : 400 },
        itemStyle: { color: catColor[cat] || c.s1 },
      });
    });
    const nEdges = graph.edges.filter(e =>
      gSet.has(e.source) && gSet.has(e.target) &&
      (e.kind !== 'cooccur' || showCooccur)).map(e => {
        const interaction = e.kind !== 'cooccur';
        return {
          source: e.source, target: e.target, kind: e.kind,
          lineStyle: interaction
            ? { color: c.s1, width: Math.min(5, 1 + Math.log2(e.value + 1)),
                curveness: 0.08, opacity: 0.5 }
            : { color: c.baseline, width: 1, type: 'dashed',
                curveness: 0.15, opacity: 0.35 },
        };
      });
    const nameOf = {}; nNodes.forEach(n => { nameOf[n.id] = n.name; });
    charts.graph = mk('graphChart');
    charts.graph.setOption({
      tooltip: Object.assign(tooltip(c), { formatter: (p) =>
        p.dataType === 'node'
          ? p.name + ' · 活跃 ' + fmt(activeOf[p.data.id] || 0) + ' 条' +
            (p.data.total ? ' / 总 ' + fmt(p.data.total) : '') + '（点击看详情）'
          : (nameOf[p.data.source] || p.data.source) + ' ↔ ' +
            (nameOf[p.data.target] || p.data.target) +
            (p.data.kind === 'cooccur' ? '（同群共现）' : '（互动）') }),
      legend: { top: 0, textStyle: { color: c.text2 },
        data: ['本人', '个人', '群聊', '公众号', '系统'] },
      series: [{
        type: 'graph', layout: 'force', roam: true, draggable: true,
        categories: catOrder.map(k => ({ name: catNames[k] })),
        data: nNodes, links: nEdges,
        force: { repulsion: 300, edgeLength: [30, 150], gravity: 0.08 },
        emphasis: { focus: 'adjacency', lineStyle: { width: 3 },
          label: { show: true, color: c.text2, fontSize: 11 } },
        lineStyle: { color: c.grid, curveness: 0.1 },
      }],
    });
    charts.graph.on('click', (p) => {
      if (p.dataType === 'node' && p.data && p.data.id) showDetail(p.data.id);
    });
  }

  // ---- 关键词聚类 ----
  function renderKwDetail(i) {
    const el = document.getElementById('kwDetail');
    const kws = (keywords && keywords.keywords) || [];
    const k = kws[i];
    if (!k) { el.innerHTML = ''; return; }
    const samples = (k.samples || []).map(s =>
      '<div class="kw-sample"><span class="t">' + esc(s.time || '') + ' · ' + esc(s.session || '') +
      '</span><br>' + esc(s.text || '') + '</div>').join('');
    const tops = (k.top_sessions || []).map(s => esc(s.session) + '（' + fmt(s.count) + '）').join('、');
    el.innerHTML = '<div class="cluster"><div class="cluster-name">关键词「' + esc(k.text) +
      '」</div><div class="cluster-members">频次 ' + fmt(k.count) + ' · 涉及消息 ' + fmt(k.msgs) +
      ' · 会话 ' + fmt(k.sessions) + ' · 时间 ' + esc((k.first || '').slice(0, 10)) + ' ~ ' + esc((k.last || '').slice(0, 10)) +
      '</div>' + (tops ? '<div class="cluster-members">主要会话：' + tops + '</div>' : '') +
      '<div class="cluster-members" style="margin-top:8px">样例消息：</div>' +
      (samples || '<div class="note">无样例</div>') + '</div>';
    el.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }
  function buildKeywords(c) {
    const kws = (keywords && keywords.keywords) || [];
    const kwChartEl = document.getElementById('kwChart');
    const kwGraphEl = document.getElementById('kwGraph');
    const kwClusterEl = document.getElementById('kwClusterList');
    const kwDetailEl = document.getElementById('kwDetail');
    if (!kws.length) {
      kwChartEl.innerHTML = ''; kwGraphEl.innerHTML = ''; kwDetailEl.innerHTML = '';
      kwClusterEl.innerHTML = '<div class="note">' +
        (keywords && keywords.redact ? '已脱敏：不显示关键词。' : '无关键词数据（文本消息不足或已脱敏）。') + '</div>';
      return;
    }
    // 词频柱（Top 40）
    dispose('kw');
    const show = kws.slice(0, 40).map((k, i) => ({ text: k.text, count: k.count, idx: i })).reverse();
    charts.kw = mk('kwChart');
    charts.kw.setOption({
      tooltip: Object.assign(tooltip(c), { trigger: 'axis',
        formatter: (ps) => { const d = ps[0].data; return d.text + '：频次 ' + fmt(d.value) + '（点击看样例）'; } }),
      grid: { left: 8, right: 64, top: 10, bottom: 30, containLabel: true },
      xAxis: Object.assign({ type: 'value' }, baseAxis(c)),
      yAxis: Object.assign({ type: 'category', data: show.map(k => k.text) }, baseAxis(c)),
      series: [{
        name: '频次', type: 'bar', data: show.map(k => ({ value: k.count, text: k.text, idx: k.idx })),
        itemStyle: { color: c.s1, borderRadius: [0, 4, 4, 0] },
        label: { show: true, position: 'right', color: c.text2, formatter: (p) => fmt(p.value) },
      }],
    });
    charts.kw.on('click', (p) => { if (p.data && p.data.idx != null) renderKwDetail(p.data.idx); });
    // 共现图
    const catColors = [c.s1, c.s2, c.s3, c.s4, css('--series-5'), c.s6, c.s7, c.s8];
    const colorOf = {};
    (keywords.clusters || []).forEach((cl, ci) => {
      (cl.keywords || []).forEach(txt => {
        const j = kws.findIndex(k => k.text === txt);
        if (j >= 0) colorOf[j] = catColors[ci % catColors.length];
      });
    });
    dispose('kwg');
    charts.kwg = mk('kwGraph');
    charts.kwg.setOption({
      tooltip: Object.assign(tooltip(c), { formatter: (p) =>
        p.dataType === 'node'
          ? p.name + '：频次 ' + fmt(p.data.value) + '（点击看样例）'
          : (kws[p.data.source].text + ' ↔ ' + kws[p.data.target].text + '（共现 ' + fmt(p.data.weight) + '）') }),
      series: [{
        type: 'graph', layout: 'force', roam: true, draggable: true,
        data: kws.map((k, i) => ({
          name: k.text, value: k.count, idx: i,
          symbolSize: 16 + Math.min(32, Math.sqrt(k.count)),
          itemStyle: { color: colorOf[i] || c.baseline },
          label: { show: true, color: c.text2, fontSize: 10 },
        })),
        links: (keywords.cooccur || []).map(e => ({
          source: e[0], target: e[1], weight: e[2],
          lineStyle: { color: c.baseline, width: Math.min(4, 1 + Math.log2(e[2] + 1)), opacity: 0.4 },
        })),
        force: { repulsion: 250, edgeLength: [40, 130], gravity: 0.1 },
        emphasis: { focus: 'adjacency', lineStyle: { width: 3 } },
      }],
    });
    charts.kwg.on('click', (p) => { if (p.dataType === 'node' && p.data.idx != null) renderKwDetail(p.data.idx); });
    // 话题簇
    kwClusterEl.innerHTML = (keywords.clusters || []).length
      ? (keywords.clusters || []).map((cl, ci) =>
          '<div class="cluster"><div class="cluster-name">话题 ' + (ci + 1) + ' · ' +
          (cl.keywords || []).map(k => '<a class="kwlink" data-kw="' + esc(k) + '">' + esc(k) + '</a>').join('、') +
          '</div><div class="cluster-members">覆盖消息 ' + fmt(cl.msgs) + ' · 主要会话：' +
          (cl.top_sessions || []).map(s => esc(s.session)).join('、') + '</div></div>').join('')
      : '<div class="note">暂无话题簇（关键词共现不足）。</div>';
    kwClusterEl.querySelectorAll('.kwlink').forEach(a => {
      a.addEventListener('click', () => {
        const j = kws.findIndex(k => k.text === a.dataset.kw);
        if (j >= 0) renderKwDetail(j);
      });
    });
    kwDetailEl.innerHTML = '';
  }

  function buildAll() {
    const c = C();
    buildDaily(c); buildHourly(c); buildType(c);
    buildTop(c); buildGroup(c); buildGraph(c);
    buildTables(); buildProfiles(); buildKeywords(c);
    updateTitles();
  }

  function applyPrefs() {
    readPrefs(); persistPrefs();
    const c = C();
    buildTop(c); buildGroup(c); buildGraph(c);
    buildTables(); buildProfiles(); updateTitles();
  }

  // ---- 表格视图 ----
  function buildTables() {
    const vis = visibleContacts();
    document.getElementById('topTable').innerHTML =
      '<table><tr><th>#</th><th>对象</th><th>类型</th><th class="num">' + winLabel[prefs.window] + '</th><th class="num">总消息</th><th>最近联系</th></tr>' +
      vis.show.map((t, i) => '<tr data-username="' + esc(t.username) + '"><td>' + (i + 1) + '</td><td>' +
        esc(showName(t)) + '</td><td>' + esc(kindName[t.kind] || t.kind) + '</td>' +
        '<td class="num">' + fmt(t[vis.key] || 0) + '</td><td class="num">' + fmt(t.count) + '</td><td>' +
        esc(t.last_time_iso || '—') + '</td></tr>').join('') + '</table>';

    const key = activeKey();
    let groups = (summary.groups || []).slice();
    groups.sort((a, b) => ((b[key] || 0) - (a[key] || 0)) || ((b.count || 0) - (a.count || 0)));
    const show = groups.slice(0, prefs.topN);
    document.getElementById('groupTable').innerHTML =
      '<table><tr><th>#</th><th>群聊</th><th class="num">' + winLabel[prefs.window] + '</th><th class="num">总消息</th><th>Top 发言者</th></tr>' +
      show.map((g, i) => '<tr><td>' + (i + 1) + '</td><td>' + esc(g.name || g.display) + '</td>' +
        '<td class="num">' + fmt(g[key] || 0) + '</td><td class="num">' + fmt(g.count) + '</td><td>' +
        (g.top_senders || []).map(s => esc(s.name || s.display) + '（' + fmt(s.count) + '）').join('、') +
        '</td></tr>').join('') + '</table>';
  }

  function buildRelations() {
    const rel = (graph.relations || []).slice(0, 100);
    document.getElementById('relationList').innerHTML = rel.length
      ? '<table><tr><th>人物 A</th><th>人物 B</th><th class="num">共同群</th><th>关系</th></tr>' +
        rel.map(r => '<tr><td>' + esc(r.a_name) + '</td><td>' + esc(r.b_name) + '</td>' +
          '<td class="num">' + fmt(r.cooccur) + '</td><td>' +
          esc((r.common_groups || []).join('、')) + '</td></tr>').join('') + '</table>'
      : '<div class="note">暂无人物间共现关系</div>';
  }

  function buildClusters() {
    const cl = graph.clusters || [];
    document.getElementById('clusterList').innerHTML = cl.length
      ? cl.map(c => '<div class="cluster"><div class="cluster-name">' + esc(c.group_name) +
          '</div><div class="cluster-members">' + (c.members || []).map(esc).join('、') +
          '</div></div>').join('')
      : '<div class="note">暂无社交圈分组</div>';
  }

  function buildKeyPlayers() {
    const kp = (graph.key_players || {});
    const hubs = kp.hubs || [], bridges = kp.bridges || [];
    const comms = graph.communities || [];
    if (!hubs.length && !bridges.length && !comms.length) {
      document.getElementById('kpList').innerHTML =
        '<div class="note">暂无关键人物数据（同群共现关系不足）。</div>';
      return;
    }
    let html = '';
    if (hubs.length) {
      html += '<h3 class="subh">关键枢纽（社交面最广，按加权共现度）</h3>' +
        '<table><tr><th>#</th><th>人物</th><th class="num">共现人数</th><th class="num">加权共现度</th><th class="num">中介中心性</th></tr>' +
        hubs.slice(0, 10).map((u, i) => '<tr data-username="' + esc(u.username) + '"><td>' + (i + 1) + '</td><td>' +
          esc(u.name) + '</td><td class="num">' + fmt(u.degree) + '</td><td class="num">' + fmt(u.wdegree) +
          '</td><td class="num">' + fmt(u.betweenness) + '</td></tr>').join('') + '</table>';
    }
    if (bridges.length) {
      html += '<h3 class="subh">关键桥梁（中介中心性最高，连接不同社交圈）</h3>' +
        '<table><tr><th>#</th><th>人物</th><th class="num">中介中心性</th><th class="num">共现人数</th><th class="num">加权共现度</th></tr>' +
        bridges.slice(0, 10).map((u, i) => '<tr data-username="' + esc(u.username) + '"><td>' + (i + 1) + '</td><td>' +
          esc(u.name) + '</td><td class="num">' + fmt(u.betweenness) + '</td><td class="num">' + fmt(u.degree) +
          '</td><td class="num">' + fmt(u.wdegree) + '</td></tr>').join('') + '</table>';
    }
    if (comms.length) {
      html += '<h3 class="subh">社区发现（标签传播，规模≥3）</h3>' +
        comms.map(c => '<div class="cluster"><div class="cluster-name">社交圈 · ' + fmt(c.size) + ' 人</div>' +
          '<div class="cluster-members">' + (c.members || []).map(esc).join('、') + '</div></div>').join('');
    }
    document.getElementById('kpList').innerHTML = html;
  }

  function updateTitles() {
    const n = Math.min(prefs.topN, (summary.top_contacts || []).length);
    document.getElementById('topChartTitle').textContent =
      '关系网 Top ' + n + '（按' + winLabel[prefs.window] + '活跃，点击看详情）';
    document.getElementById('topTableTitle').textContent =
      '附表 · 关系网 Top ' + n;
  }

  // ---- 时序还原（事件时间线）----
  const TIMELINE = window.__TIMELINE__ || null;
  const tlNames = (TIMELINE && TIMELINE.names) || [];
  const tlTypeName = {3:'图片',34:'语音',43:'视频',47:'表情',37:'好友验证',
    40:'系统',42:'名片',50:'通话',51:'状态',10000:'系统',10002:'系统'};
  function tlTag(type, subtype) {
    if (type === 1) return '';
    if (type === 49) return '[' + (subtype49[subtype] || '应用') + ']';
    return '[' + (tlTypeName[type] || ('类型' + type)) + ']';
  }
  let tlFiltered = null, tlShown = 0, tlLastDay = null;
  const TL_PAGE = 400;
  const tlDayIndex = {};
  function tlFirstLast() {
    if (!TIMELINE || !TIMELINE.events || !TIMELINE.events.length) return ['—', '—'];
    return [TIMELINE.events[TIMELINE.events.length - 1][0], TIMELINE.events[0][0]];
  }
  function renderTlMeta() {
    const span = tlFirstLast();
    document.getElementById('tlMeta').textContent =
      '共 ' + fmt(TIMELINE.total) + ' 条消息' + (TIMELINE.redact ? '（已脱敏）' : '（含正文）') +
      ' · 时间 ' + (span[0] || '—') + ' ~ ' + (span[1] || '—') +
      ' · 当前匹配 ' + fmt(tlFiltered ? tlFiltered.length : 0) + ' 条';
  }
  function renderTlMore() {
    const el = document.getElementById('tlList');
    const batch = tlFiltered.slice(tlShown, tlShown + TL_PAGE);
    tlShown += batch.length;
    let html = '';
    batch.forEach(ev => {
      const time = ev[0] || '', session = tlNames[ev[1]] || '',
            sender = tlNames[ev[2]] || '', out = ev[3], type = ev[4],
            subtype = ev[5], text = ev[6];
      const d = time.slice(0, 10);
      if (d !== tlLastDay) {
        tlLastDay = d;
        const day = tlDayIndex[d];
        const nb = (day && day.notable && Object.keys(day.notable).length)
          ? ' · 显著：' + Object.keys(day.notable).map(k => k + ' ' + day.notable[k]).join('　')
          : '';
        html += '<div class="tl-day">' + esc(d) +
          (day ? ' · ' + fmt(day.count) + ' 条' : '') + esc(nb) + '</div>';
      }
      const tag = tlTag(type, subtype);
      html += '<div class="tl-item"><span class="t">' + esc(time.slice(11)) + '</span> ' +
        '<span class="' + (out ? 'out' : 'in') + '">' + (out ? '发' : '收') + '</span> ' +
        '<span class="tl-sess">' + esc(session) + '</span>' +
        (out ? '' : ' <span class="tl-sender">← ' + esc(sender) + '</span>') +
        (tag ? '<span class="tl-tag">' + tag + '</span>' : '') +
        (text ? '<br>' + esc(text) : '') + '</div>';
    });
    el.insertAdjacentHTML('beforeend', html);
    document.getElementById('tlMore').style.display =
      tlShown >= tlFiltered.length ? 'none' : '';
  }
  function applyTlFilter() {
    const type = document.getElementById('tlType').value;
    const dir = document.getElementById('tlDir').value;
    const session = (document.getElementById('tlSession').value || '').trim().toLowerCase();
    const kw = (document.getElementById('tlKeyword').value || '').trim().toLowerCase();
    const from = document.getElementById('tlFrom').value;
    const to = document.getElementById('tlTo').value;
    tlFiltered = (TIMELINE.events || []).filter(ev => {
      if (type !== 'all' && String(ev[4]) !== type) return false;
      if (dir === 'out' && !ev[3]) return false;
      if (dir === 'in' && ev[3]) return false;
      if (session && (tlNames[ev[1]] || '').toLowerCase().indexOf(session) < 0) return false;
      if (kw && (ev[6] || '').toLowerCase().indexOf(kw) < 0) return false;
      if (from && (ev[0] || '') < from + ' 00:00:00') return false;
      if (to && (ev[0] || '') > to + ' 23:59:59') return false;
      return true;
    });
    tlShown = 0; tlLastDay = null;
    document.getElementById('tlList').innerHTML = '';
    renderTlMore();
    renderTlMeta();
  }
  function buildTimeline() {
    const el = document.getElementById('tlList');
    if (!TIMELINE || !TIMELINE.events) {
      document.getElementById('tlMeta').innerHTML =
        '<span style="color:var(--muted)">未找到 timeline.js（时间线数据缺失）。</span>';
      el.innerHTML = '';
      document.getElementById('tlMore').style.display = 'none';
      return;
    }
    (TIMELINE.days || []).forEach(d => { tlDayIndex[d.date] = d; });
    applyTlFilter();
  }
  function tlDebounce(fn, ms) { let t; return function () { clearTimeout(t); t = setTimeout(fn, ms); }; }
  const tlApply = tlDebounce(applyTlFilter, 180);
  ['tlType', 'tlDir', 'tlFrom', 'tlTo'].forEach(id => {
    document.getElementById(id).addEventListener('change', applyTlFilter);
  });
  ['tlSession', 'tlKeyword'].forEach(id => {
    document.getElementById(id).addEventListener('input', tlApply);
  });
  document.getElementById('tlReset').addEventListener('click', () => {
    ['tlType', 'tlDir'].forEach(id => document.getElementById(id).value = 'all');
    ['tlSession', 'tlKeyword', 'tlFrom', 'tlTo'].forEach(id => document.getElementById(id).value = '');
    applyTlFilter();
  });
  document.getElementById('tlMore').addEventListener('click', renderTlMore);

  // ---- 折叠分区状态 + 图表 resize ----
  const secCharts = { secDaily: ['daily'], secHourly: ['hourly'], secType: ['type'],
    secTop: ['top'], secGraph: ['graph'], secGroup: ['group'] };
  function saveSecState() {
    const st = {};
    document.querySelectorAll('details.sec').forEach(d => { st[d.id] = d.open; });
    try { localStorage.setItem(LS_SEC, JSON.stringify(st)); } catch (e) {}
  }
  function loadSecState() {
    let st = {};
    try { st = JSON.parse(localStorage.getItem(LS_SEC) || '{}'); } catch (e) {}
    document.querySelectorAll('details.sec').forEach(d => {
      if (st[d.id] === true) d.open = true;
      else if (st[d.id] === false) d.open = false;
    });
  }
  document.querySelectorAll('details.sec').forEach(d => {
    d.addEventListener('toggle', () => {
      if (d.open) {
        const keys = secCharts[d.id] || [];
        requestAnimationFrame(() => keys.forEach(k => { if (charts[k]) charts[k].resize(); }));
      }
      saveSecState();
    });
  });
  const allToggle = document.getElementById('allToggle');
  let allOpen = false;
  allToggle.addEventListener('click', () => {
    allOpen = !allOpen;
    document.querySelectorAll('details.sec').forEach(d => { d.open = allOpen; });
    allToggle.textContent = allOpen ? '全部收起' : '全部展开';
    if (allOpen) requestAnimationFrame(() => Object.values(charts).forEach(ch => ch.resize()));
  });

  // ---- 表格点击（事件委托，重建后仍生效）----
  document.getElementById('topTable').addEventListener('click', (e) => {
    const tr = e.target.closest('tr[data-username]');
    if (tr) showDetail(tr.dataset.username);
  });
  document.getElementById('kpList').addEventListener('click', (e) => {
    const tr = e.target.closest('tr[data-username]');
    if (tr) showDetail(tr.dataset.username);
  });
  document.getElementById('profileList').addEventListener('click', (e) => {
    const card = e.target.closest('.prof-card');
    if (card) showDetail(card.dataset.username);
  });

  // ---- 偏好控件绑定 ----
  ['winSel', 'topNsel', 'cooccurChk', 'wxidChk'].forEach(id => {
    document.getElementById(id).addEventListener('change', applyPrefs);
  });

  window.addEventListener('resize', () => Object.values(charts).forEach(ch => ch.resize()));

  // ---- 初始化 ----
  loadPrefs();
  readPrefs();
  loadSecState();
  buildRelations();
  buildClusters();
  buildKeyPlayers();
  buildTimeline();
  buildAll();
})();
</script>
</body>
</html>
"""


def _evidence_html(evidence: dict | None) -> str:
    """生成「证据固定」折叠面板；无证据时返回空串。"""
    if not evidence:
        return ""
    m = evidence.get("manifest") or {}

    def _table(files: list) -> str:
        if not files:
            return "<p>（无清单）</p>"
        rows = "".join(
            f"<tr><td class='mono'>{html.escape(f['path'])}</td>"
            f"<td>{f['size']:,}</td><td class='mono'>{f['sha256']}</td></tr>"
            for f in files)
        return ("<table class='evtab'><thead><tr><th>文件</th><th>大小(字节)</th>"
                f"<th>SHA256</th></tr></thead><tbody>{rows}</tbody></table>")

    src_files = m.get("files") or []
    out_files = (evidence.get("output_hashes") or {}).get("files") or []
    body = (
        f"<p>案例编号：{html.escape(m.get('case_id') or '-')}"
        f"　操作人：{html.escape(m.get('operator') or '-')}"
        f"　固定时间：{html.escape(m.get('captured_at') or '-')}<br>"
        f"源路径：{html.escape(m.get('source_root') or '-')}　"
        f"源文件 {m.get('file_count', 0):,} 个 / {m.get('total_bytes', 0):,} 字节</p>"
        f"<h3>源快照哈希清单</h3>{_table(src_files)}")
    if out_files:
        body += f"<h3>解密产物哈希清单</h3>{_table(out_files)}"
    return ('<details class="sec" id="secEvidence">'
            '<summary><h2>证据固定</h2></summary>'
            f'<div class="sec-body">{body}</div></details>')


def _transfers_html(transfers: list[dict] | None) -> str:
    """生成「转账流水」折叠面板（收绿发橙 + 金额合计）；无流水时返回空串。"""
    if not transfers:
        return ""
    import datetime
    recv = [r for r in transfers if r["direction"] == "收"]
    sent = [r for r in transfers if r["direction"] == "发"]
    recv_sum = sum(r["amount"] for r in recv)
    sent_sum = sum(r["amount"] for r in sent)
    rows = []
    for r in transfers:
        ts = r["time"]
        tstr = datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S") if ts else "-"
        cp = html.escape(r["counterparty"] or r["counterparty_wxid"] or "-")
        cls = "recv" if r["direction"] == "收" else "sent"
        rows.append(
            f"<tr><td class='mono'>{tstr}</td>"
            f"<td class='{cls}'>{r['direction']}</td>"
            f"<td class='num'>{r['amount']:.2f}</td>"
            f"<td>{cp}</td>"
            f"<td class='mono'>{html.escape(r['txn_id'] or '-')}</td>"
            f"<td>{html.escape(r['memo'] or '')}</td></tr>")
    body = (
        f"<p>转账总数 <b>{len(transfers):,}</b> 笔（按单号去重，剔除群内他人互转）　"
        f"<span class='recv'>收到 {len(recv):,} 笔 / ¥{recv_sum:,.2f}</span>　"
        f"<span class='sent'>发出 {len(sent):,} 笔 / ¥{sent_sum:,.2f}</span></p>"
        "<p class='note' style='margin-top:0'>完整流水见 <code>transfers.csv</code>（Excel 可直接打开）。</p>"
        "<table><thead><tr><th>时间</th><th>方向</th><th>金额(元)</th>"
        "<th>对方</th><th>单号</th><th>备注</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>")
    return ('<details class="sec" id="secTransfers">'
            '<summary><h2>转账流水</h2></summary>'
            f'<div class="sec-body">{body}</div></details>')


def _pay_html(pay: dict | None) -> str:
    """生成「红包 / 群收款 / 转账明细」折叠面板；无数据时返回空串。"""
    if not pay:
        return ""
    import datetime
    reds = pay.get("red_envelopes") or []
    groups = pay.get("group_pays") or []
    details = pay.get("transfer_details") or []
    s = pay.get("summary") or {}
    if not reds and not groups and not details:
        return ""
    parts = [
        f"<p>红包 <b>{s.get('red_env_count', 0):,}</b> 条"
        f"（发 {s.get('red_env_sent', 0)} / 收 {s.get('red_env_recv', 0)}）　"
        f"群收款 <b>{s.get('group_pay_count', 0):,}</b> 条　"
        f"转账明细 <b>{s.get('transfer_detail_count', 0):,}</b> 行"
        f"（本人 {s.get('transfer_detail_own', 0)} / 第三方 {s.get('transfer_detail_third', 0)}）</p>",
    ]
    if reds:
        rows = []
        for r in reds:
            tstr = datetime.datetime.fromtimestamp(r["time"]).strftime("%Y-%m-%d %H:%M:%S") if r["time"] else "-"
            cp = html.escape(r["counterparty"] or r["counterparty_wxid"] or "-")
            cls = "recv" if r["direction"] == "收" else "sent"
            rows.append(
                f"<tr><td class='mono'>{tstr}</td>"
                f"<td class='{cls}'>{r['direction']}</td><td>{cp}</td>"
                f"<td>{html.escape(r['hb_type'])}</td>"
                f"<td>{html.escape(r['hb_status'])}</td>"
                f"<td>{html.escape(r['receive_status'])}</td></tr>")
        parts.append(
            "<h3>🧧 红包记录</h3>"
            "<p class='note' style='margin-top:0'>红包金额本地不落库；时间由 message_server_id 反查。</p>"
            "<table><thead><tr><th>时间</th><th>方向</th><th>对方/会话</th>"
            "<th>类型</th><th>状态</th><th>领取</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table>")
    if groups:
        items = []
        for g in groups:
            tstr = datetime.datetime.fromtimestamp(g["time"]).strftime("%Y-%m-%d %H:%M:%S") if g["time"] else "-"
            cp = html.escape(g["counterparty"] or g["counterparty_wxid"] or "-")
            bits = [f"<b>{tstr}</b>", cp]
            if g.get("direction"):
                cls = "recv" if g["direction"] == "收" else "sent"
                bits.append(f"<span class='{cls}'>{g['direction']}</span>")
            if g.get("amount") is not None:
                bits.append(f"<span class='num'>¥{float(g['amount']):,.2f}</span>")
            if g.get("total_amount") and g.get("total_amount") != g.get("amount"):
                bits.append(f"<span class='note'>合计 ¥{float(g['total_amount']):,.2f}</span>")
            if g.get("payer_count"):
                bits.append(f"<span class='note'>{g['payer_count']}人"
                            f"（已付 {g.get('paid_count', 0)}）</span>")
            items.append("<li>" + " · ".join(bits)
                         + f" <span class='mono'>{html.escape((g.get('bill_no') or '-')[:24])}…</span></li>")
        parts.append(f"<h3>👥 群收款</h3><ul>{''.join(items)}</ul>")
    own = [d for d in details if d["direction"] in ("收", "发")]
    if own:
        rows = []
        for d in own:
            tstr = datetime.datetime.fromtimestamp(d["time"]).strftime("%Y-%m-%d %H:%M:%S") if d["time"] else "-"
            cp = html.escape(d["counterparty"] or d["counterparty_wxid"] or "-")
            cls = "recv" if d["direction"] == "收" else "sent"
            amt = f"{d['amount']:.2f}" if d["amount"] is not None else "-"
            rows.append(
                f"<tr><td class='mono'>{tstr}</td>"
                f"<td class='{cls}'>{d['direction']}</td>"
                f"<td class='num'>{amt}</td><td>{cp}</td>"
                f"<td class='mono'>{html.escape(d['txn_id'] or '-')}</td>"
                f"<td>{html.escape(d['pay_sub_label'])}</td></tr>")
        parts.append(
            f"<h3>💸 转账明细（本人相关，共 {len(own)} 行）</h3>"
            "<table><thead><tr><th>时间</th><th>方向</th><th>金额(元)</th>"
            "<th>对方</th><th>单号</th><th>子类</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table>")
    parts.append(
        "<p class='note' style='margin-top:0'>完整三表明细见 <code>pay.json</code>"
        "（红包 / 转账明细 / 群收款）。</p>")
    body = "<div class='sec-body'>" + "".join(parts) + "</div>"
    return ('<details class="sec" id="secPay">'
            '<summary><h2>红包 / 群收款 / 转账明细</h2></summary>'
            f'{body}</details>')


def _entities_btn(data: dict | None) -> str:
    """线索入口做成工具栏上的一枚小按钮，不占版面。"""
    if not data or not data.get("items"):
        return ""
    n = data.get("unique_entities", 0)
    kinds = " · ".join(k["label"] + " " + str(k["count"]) for k in data.get("by_kind", []))
    tip = "手机号/身份证/银行卡/账号/钱包地址等实体的完整清单\n" + kinds
    return ('<a class="btn" href="entities.html" target="_blank" title="'
            + html.escape(tip, quote=True) + '">敏感信息线索 ' + str(n) + "</a>")


def _entities_html(data: dict | None) -> str:
    if not data or not data.get("items"):
        return ('<p class="empty">未抽取到敏感信息实体（手机号/银行卡/身份证等）。'
                '可能是这份数据里确实没有，或只跑了旧版本分析。</p>')
    esc_html = html.escape

    chips = "".join(
        '<span style="display:inline-block;background:#eef2ff;color:#3730a3;'
        'border-radius:12px;padding:3px 10px;margin:0 6px 6px 0;font-size:12px">'
        + esc_html(k["label"]) + " " + f'{k["count"]:,}' + "</span>"
        for k in data.get("by_kind", []))

    rows = []
    for it in data["items"][:30]:
        senders = "、".join(esc_html(n) for n, _ in it["senders"][:3]) or "-"
        rows.append(
            "<tr>"
            '<td style="white-space:nowrap"><span style="background:#eef2ff;color:#3730a3;'
            'border-radius:4px;padding:1px 7px;font-size:12px">' + esc_html(it["kind_label"]) + "</span></td>"
            '<td style="font-family:Consolas,monospace;font-size:12.5px;word-break:break-all">'
            + esc_html(it["value"]) + "</td>"
            f'<td style="text-align:right">{it["count"]:,}</td>'
            '<td style="font-size:12px;color:var(--muted);white-space:nowrap">'
            + esc_html(it["first_time"] or "-") + " ~ " + esc_html(it["last_time"] or "-") + "</td>"
            '<td style="font-size:12px">' + senders + "</td>"
            "</tr>")

    return (
        f'<p style="margin:0 0 10px;color:var(--text-secondary);font-size:13px">'
        f'扫描 <b>{data.get("scanned_messages", 0):,}</b> 条文本消息，命中 '
        f'<b>{data.get("total_hits", 0):,}</b> 处，去重 <b>{data.get("unique_entities", 0):,}</b> 个实体。'
        f'完整清单（可筛选/搜索，含每条的原文例句）：'
        f'<a href="entities.html" target="_blank">打开 entities.html</a> '
        f'· <a href="entities.csv">entities.csv</a></p>'
        + (f'<div style="margin-bottom:10px">{chips}</div>' if chips else "")
        + '<table class="tbl" style="width:100%;border-collapse:collapse;font-size:13px">'
        "<thead><tr>"
        '<th style="text-align:left;padding:6px 8px;border-bottom:1px solid var(--border)">类型</th>'
        '<th style="text-align:left;padding:6px 8px;border-bottom:1px solid var(--border)">值</th>'
        '<th style="text-align:right;padding:6px 8px;border-bottom:1px solid var(--border)">次数</th>'
        '<th style="text-align:left;padding:6px 8px;border-bottom:1px solid var(--border)">时间范围</th>'
        '<th style="text-align:left;padding:6px 8px;border-bottom:1px solid var(--border)">主要发送者</th>'
        "</tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table>"
        + (f'<p style="margin:10px 0 0;color:var(--muted);font-size:12px">'
           f'仅显示前 30 个实体，按类型与出现次数排序。</p>' if len(data["items"]) > 30 else "")
    )


def render(summary: dict, graph: dict, output_path: str, evidence: dict | None = None,
           keywords: dict | None = None,
           transfers: list[dict] | None = None,
           pay: dict | None = None,
           entities: dict | None = None) -> None:
    html = (HTML_TEMPLATE
            .replace("__SUMMARY_JSON__", json.dumps(summary, ensure_ascii=False))
            .replace("__GRAPH_JSON__", json.dumps(graph, ensure_ascii=False))
            .replace("__KEYWORDS_JSON__", json.dumps(keywords or {}, ensure_ascii=False))
            .replace("__TRANSFERS_HTML__", _transfers_html(transfers))
            .replace("__PAY_HTML__", _pay_html(pay))
            .replace("__ENTITIES_BTN__", _entities_btn(entities))
            .replace("__EVIDENCE_HTML__", _evidence_html(evidence)))
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(html)
