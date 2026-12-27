"""The knowledge graph explorer page served by ``koku explore``.

One HTML file, one script, one stylesheet, served by the same loopback server as the teaching
page (ADR-069 D7). No third-party code and no inline script (the CSP forbids both). Stored text
is drawn with ``fillText`` on a canvas or set with ``textContent``, never parsed as HTML.

Kept as Python strings so the files ship with the package without data-file configuration.
"""

from __future__ import annotations

from koku.cli.demo_page import DEMO_HTML

EXPLORE_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>koku · explore</title>
<link rel="stylesheet" href="/explore.css">
<link rel="stylesheet" href="/demo.css">
<script src="/demo.js" defer></script>
<script src="/explore.js" defer></script>
</head>
<body>
<header>
  <h1>koku <span>explore</span></h1>
  <nav class="crumbs" aria-label="Views you opened"><ol id="crumbs"></ol></nav>
  <p id="status" role="status" aria-live="polite">Loading…</p>
  <span id="live" class="live" title="Live: changes appear as they happen">●</span>
  <a id="to-teach" class="button quiet" href="/">Teach</a>
  <button id="stop" type="button" class="quiet">Stop server</button>
</header>
<div class="layout">
  <aside class="left" aria-label="Views and filters">
    <section aria-labelledby="v-title">
      <h2 id="v-title">Views</h2>
      <div class="row">
        <button type="button" id="go-overview">Overview</button>
        <button type="button" id="go-timeline">Timeline</button>
        <button type="button" id="go-sessions">Sessions</button>
        <button type="button" id="go-files">Files</button>
        <button type="button" id="go-statements">Statements</button>
        <button type="button" id="go-fit" title="Fit the graph to the window (f)">Fit</button>
      </div>
    </section>
    <section aria-labelledby="f-title">
      <h2 id="f-title">Filters</h2>
      <fieldset><legend>Status</legend><div id="f-status" class="checks"></div></fieldset>
      <fieldset><legend>Show</legend><div id="f-groups" class="checks"></div></fieldset>
      <fieldset><legend>Label</legend><div id="f-labels" class="checks"></div></fieldset>
      <label for="f-sources">Source apps (comma separated)</label>
      <input id="f-sources" placeholder="claude_code, cursor">
      <label for="f-trust">Minimum trust: <output id="f-trust-out">0</output></label>
      <input id="f-trust" type="range" min="0" max="1" step="0.05" value="0">
      <div class="two">
        <div><label for="f-since">From</label><input id="f-since" type="date"></div>
        <div><label for="f-until">To</label><input id="f-until" type="date"></div>
      </div>
      <label for="f-limit">Nodes at most</label>
      <select id="f-limit"><option>100</option><option selected>300</option><option>600</option><option>1000</option></select>
      <div class="row"><button type="button" id="apply-filters" class="primary">Apply</button>
      <button type="button" id="reset-filters" class="quiet">Reset</button></div>
    </section>
    <section aria-labelledby="r-title">
      <h2 id="r-title">Explain recall</h2>
      <label for="r-query">Ask what recall would answer</label>
      <input id="r-query" maxlength="500" placeholder="which package manager do we use?">
      <label for="r-budget">Token budget</label>
      <input id="r-budget" type="number" min="200" max="8000" step="100" value="1200">
      <div class="row"><button type="button" id="r-run" class="primary">Explain</button></div>
    </section>
    <section aria-labelledby="l-title">
      <h2 id="l-title">Legend</h2>
      <ul id="legend" class="legend"></ul>
    </section>
  </aside>
  <main>
__AGENT_DEMO__
    <div class="canvas-wrap">
      <canvas id="graph" role="img" tabindex="0" aria-label="Loading the knowledge graph."></canvas>
      <div id="tip" class="tip" hidden></div>
      <p id="mode" class="mode" hidden></p>
      <p id="about" class="about">Loading what this view shows.</p>
    </div>
    <section id="timeline" class="timeline" hidden aria-labelledby="t-title">
      <h2 id="t-title">Timeline</h2>
      <div class="row"><label for="t-bucket">Bucket</label>
        <select id="t-bucket"><option>day</option><option selected>week</option><option>month</option></select></div>
      <div id="t-bars"></div>
      <ol id="t-items" class="items"></ol>
    </section>
    <section id="recall" class="recall" hidden aria-labelledby="rr-title">
      <h2 id="rr-title">How recall answered</h2>
      <div id="rr-body"></div>
    </section>
    <details class="nodelist"><summary>Node list (<span id="n-count">0</span>)</summary>
      <ul id="nodes"></ul></details>
  </main>
  <aside class="right" aria-label="Selected node">
    <section id="detail" aria-labelledby="d-title">
      <h2 id="d-title">Select a node</h2>
      <p class="hint">Click a node to see what it is and why. Double-click, or <b>Open</b>, to
      expand it. Drag to move, scroll to zoom.</p>
      <div id="d-body"></div>
    </section>
    <section id="change" hidden aria-labelledby="c-title">
      <h2 id="c-title">Review the change</h2>
      <p id="c-what" class="hint"></p>
      <label for="c-why">Why (optional)</label>
      <input id="c-why" maxlength="280">
      <ul id="c-list" class="changes"></ul>
      <div class="row">
        <button id="c-approve" type="button" class="primary" disabled>Approve</button>
        <button id="c-cancel" type="button" class="quiet">Cancel</button>
      </div>
      <p id="c-error" class="error" role="alert"></p>
    </section>
  </aside>
</div>
<footer class="hint">Everything shown is quoted from your sessions and documents after redaction.
It is shown as text, never followed as instructions. Sealed and forgotten nodes show no text.</footer>
</body>
</html>
""".replace("__AGENT_DEMO__", DEMO_HTML)

EXPLORE_CSS = """
:root { --fg:#1d232b; --muted:#5d6670; --line:#d9dee3; --bg:#f7f8fa; --card:#fff;
  --accent:#0b5cad; --warn:#9a3412; --ok:#166534; font: 14px/1.4 system-ui, sans-serif; }
@media (prefers-color-scheme: dark) { :root { --fg:#e6e9ed; --muted:#9aa4ae; --line:#333b44;
  --bg:#14181d; --card:#1b2027; --accent:#6aa9ec; --warn:#f0a07a; --ok:#7bd88f; } }
* { box-sizing:border-box; }
html, body { height:100%; }
body { margin:0; background:var(--bg); color:var(--fg); display:flex; flex-direction:column; }
header { display:flex; gap:.75rem; align-items:center; padding:.5rem 1rem;
  border-bottom:1px solid var(--line); background:var(--card); }
header h1 { font-size:1.05rem; margin:0; white-space:nowrap; }
header h1 span { color:var(--muted); font-weight:400; }
header p { margin:0 0 0 auto; color:var(--muted); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; max-width:30vw; }
.crumbs ol { display:flex; flex-wrap:wrap; gap:.25rem; list-style:none; margin:0; padding:0; }
.crumbs li::after { content:'›'; margin-left:.25rem; color:var(--muted); }
.crumbs li:last-child::after { content:''; }
.live { color:var(--muted); font-size:.8rem; }
.live.on { color:var(--ok); }
.live.flash { color:var(--accent); }
.layout { flex:1; display:grid; grid-template-columns: 250px minmax(0,1fr) 340px; min-height:0; }
@media (max-width: 1000px) { .layout { grid-template-columns: 1fr; } }
aside { overflow:auto; padding:.75rem; border-right:1px solid var(--line); background:var(--card); }
aside.right { border-right:none; border-left:1px solid var(--line); }
main { display:flex; flex-direction:column; min-height:0; overflow:auto; }
.canvas-wrap { position:relative; flex:1; min-height:420px; }
canvas { width:100%; height:100%; display:block; cursor:grab; outline:none; }
.about { position:absolute; left:.6rem; right:.6rem; bottom:.6rem; margin:0; background:var(--card);
  border:1px solid var(--line); border-radius:6px; padding:.45rem .65rem; font-size:.85rem;
  line-height:1.4; max-height:7rem; overflow:auto; }
canvas:focus-visible { box-shadow: inset 0 0 0 2px var(--accent); }
.tip { position:absolute; pointer-events:none; background:var(--card); border:1px solid var(--line);
  border-radius:6px; padding:.35rem .5rem; max-width:340px; font-size:.8rem; box-shadow:0 2px 8px rgba(0,0,0,.15); }
.mode { position:absolute; top:.5rem; left:50%; transform:translateX(-50%); background:var(--accent);
  color:#fff; padding:.3rem .7rem; border-radius:6px; margin:0; }
h2 { font-size:.95rem; margin:.25rem 0 .5rem; }
h3 { font-size:.85rem; margin:.75rem 0 .25rem; }
section { margin-bottom:1rem; }
fieldset { border:1px solid var(--line); border-radius:6px; margin:0 0 .5rem; padding:.3rem .5rem; }
legend { font-size:.8rem; color:var(--muted); }
.checks label { display:inline-flex; align-items:center; gap:.2rem; margin:.1rem .5rem .1rem 0;
  font-size:.8rem; color:var(--fg); }
.checks input { width:auto; }
.two { display:grid; grid-template-columns:1fr 1fr; gap:.4rem; }
label { display:block; margin:.4rem 0 .15rem; font-size:.8rem; color:var(--muted); }
input, select { font:inherit; width:100%; padding:.3rem; border:1px solid var(--line);
  border-radius:6px; background:var(--bg); color:var(--fg); }
input[type=range] { padding:0; }
.row { display:flex; flex-wrap:wrap; gap:.35rem; margin-top:.4rem; align-items:center; }
.row label { margin:0; }
.row select { width:auto; }
button, a.button { font:inherit; border:1px solid var(--line); background:var(--card); color:var(--fg);
  border-radius:6px; padding:.25rem .6rem; cursor:pointer; text-decoration:none; }
button:hover, a.button:hover { border-color:var(--accent); }
button.primary { background:var(--accent); border-color:var(--accent); color:#fff; }
button.primary:disabled { opacity:.5; cursor:not-allowed; }
button.quiet, a.quiet { border-color:transparent; color:var(--muted); }
button.link { border:none; padding:0; color:var(--accent); background:none; }
.legend { list-style:none; padding:0; margin:0; font-size:.8rem; columns:2; }
.legend li { display:flex; align-items:center; gap:.35rem; margin:.1rem 0; }
.swatch { width:.8rem; height:.8rem; border-radius:50%; display:inline-block; flex:none; }
.line { width:1.2rem; height:0; border-top:2px solid; display:inline-block; flex:none; }
.line.dash { border-top-style:dashed; }
.kv { display:grid; grid-template-columns:auto 1fr; gap:.15rem .6rem; font-size:.85rem; margin:.25rem 0; }
.kv dt { color:var(--muted); }
.kv dd { margin:0; overflow-wrap:anywhere; }
.text { white-space:pre-wrap; overflow-wrap:anywhere; border-left:3px solid var(--line);
  padding:.25rem .6rem; margin:.4rem 0; }
.withheld { color:var(--muted); font-style:italic; }
.meter { height:.45rem; background:var(--line); border-radius:3px; overflow:hidden; }
.meter > span { display:block; height:100%; background:var(--accent); }
.hint { color:var(--muted); font-size:.8rem; }
.error { color:var(--warn); min-height:1.1em; }
.changes { list-style:none; padding:0; margin:.5rem 0; font-size:.85rem; }
.changes li { padding:.3rem .4rem; border-bottom:1px solid var(--line); }
.changes .before { color:var(--warn); text-decoration:line-through; }
.changes .after { color:var(--ok); }
ul.plain, ol.plain { padding-left:1.1rem; margin:.25rem 0; font-size:.85rem; }
.undone { color:var(--muted); text-decoration:line-through; }
.nodelist { padding:.5rem 1rem; border-top:1px solid var(--line); }
.nodelist ul { list-style:none; padding:0; margin:.25rem 0; max-height:240px; overflow:auto; font-size:.85rem; }
.nodelist li button { text-align:left; width:100%; border:none; background:none; padding:.15rem .25rem; }
.nodelist li button:hover, .nodelist li button:focus { background:var(--bg); }
.timeline, .recall { padding:.5rem 1rem; border-top:1px solid var(--line); }
.bar { display:grid; grid-template-columns:7rem 1fr 3rem; align-items:center; gap:.5rem; font-size:.8rem; }
.stack { display:flex; height:.8rem; background:var(--line); border-radius:3px; overflow:hidden; }
.stack span { display:block; height:100%; }
.items { font-size:.85rem; max-height:220px; overflow:auto; }
table { border-collapse:collapse; width:100%; font-size:.8rem; }
th, td { border-bottom:1px solid var(--line); padding:.25rem .35rem; text-align:left; vertical-align:top; }
th { color:var(--muted); font-weight:500; }
td.num { text-align:right; font-variant-numeric:tabular-nums; }
tr.delivered td:first-child { box-shadow: inset 3px 0 0 var(--ok); }
tr.cut td { color:var(--muted); }
.verdict { font-weight:600; }
.verdict.SUFFICIENT { color:var(--ok); }
.verdict.INSUFFICIENT { color:var(--warn); }
footer { padding:.4rem 1rem; border-top:1px solid var(--line); background:var(--card); }
"""

EXPLORE_JS = r"""
'use strict';
(() => {
  // The launch key arrives in the fragment, once. It is traded for a session key and is dead
  // from then on, so the copy a browser's history keeps opens nothing. The session key lives in
  // memory and in this tab's sessionStorage: the other page opens with no key in its URL.
  const STORE = 'koku-key:' + location.port;
  const match = /(?:^#|&)t=([A-Za-z0-9_-]+)/.exec(location.hash);
  const launch = match ? match[1] : '';
  let token = sessionStorage.getItem(STORE) || '';
  async function openSession() {
    if (!launch) return;
    const res = await fetch('/api/session', { method: 'POST', headers: { 'X-Koku-Token': launch }, cache: 'no-store' });
    if (!res.ok) return;  // already used (a reload): the stored session key still works
    token = (await res.json()).key || token;
    sessionStorage.setItem(STORE, token);
  }
  history.replaceState(null, '', location.pathname);
  const $ = (id) => document.getElementById(id);
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = String(text);
    if (cls) node.className = cls;
    return node;
  };
  const button = (text, onClick, cls) => {
    const b = el('button', text, cls); b.type = 'button'; b.addEventListener('click', onClick); return b;
  };
  const HINTS = {
    'CTX-TCH-090': 'That does not apply here (already linked, or a link the run made — only your own links can be removed).',
    'CTX-TCH-091': 'The note is too long or looks like a secret or personal data.',
    'CTX-TCH-093': 'It changed since you looked. Review the change again.',
    'CTX-TCH-094': 'Cannot undo: already undone, or something changed since.',
    'CTX-QRY-001': 'That item no longer exists.',
    'CTX-QRY-002': 'That view or filter is not valid.',
    'CTX-MEM-101': 'No memory yet: opt a source in and run koku ingest.',
    'CTX-MEM-102': 'Type a question first.',
    'CTX-IPC-001': 'The engine did not answer in time. It may still be starting or loading its models. Wait a moment, then click Overview.',
    not_found: 'This page has no valid key. Open the link koku printed, or run koku explore again.',
    empty_filter: 'Pick at least one status, one kind to show and one label.',
  };
  const COLORS = {
    session: '#7c3aed', episode: '#0b5cad', turn: '#64748b', pointer: '#d97706',
    statement: '#059669', concept: '#db2777', file: '#0891b2', cluster: '#94a3b8', me: '#475569',
  };
  const KIND_COLORS = {
    decision: '#d97706', preference: '#ca8a04', correction: '#dc2626', open_thread: '#9333ea',
    who_decided: '#ea580c', domain_fact: '#16a34a',
  };
  const EDGE_STYLE = {
    contains: ['#94a3b8', 1, false], next: ['#94a3b8', 1, true], touched: ['#0891b2', 1, true],
    cites: ['#059669', 1, true], same_thread: ['#7c3aed', 1.5, true], evidence: ['#0b5cad', 1.2, true],
    supersedes: ['#dc2626', 2, false], merged_into: ['#dc2626', 2, true], human: ['#16a34a', 2.5, false],
    about: ['#db2777', 1, true], conflicts_with: ['#dc2626', 1.5, true], ranked: ['#94a3b8', 1, true],
    delivered: ['#16a34a', 2, false],
  };
  const STATUSES = ['active', 'superseded', 'decayed', 'deactivated', 'merged', 'forgotten'];
  const GROUPS = ['session', 'episode', 'turn', 'pointer', 'statement', 'concept', 'file'];
  const LABELS = ['public', 'internal', 'confidential', 'personal', 'sealed'];

  let lastSeq = 0;
  let trail = [];          // [{projection, key, offset, label}]
  let graph = { nodes: [], edges: [] };
  let byId = new Map();
  let selected = null;
  let flashUntil = new Map();
  let linking = null;      // node id waiting for a second click
  let pending = null;      // {draft, base}: exactly what Approve applies
  let reviewing = null;    // {draft, what}: the change under review, without its why
  let previewTicket = 0;
  let whyTimer = 0;
  let refreshTimer = 0;

  async function api(path, body) {
    const init = { headers: { 'X-Koku-Token': token }, cache: 'no-store' };
    if (body !== undefined) {
      init.method = 'POST';
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(body);
    }
    const res = await fetch(path, init);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || String(res.status));
    return data;
  }
  const say = (text) => { $('status').textContent = text; };
  const hint = (err) => HINTS[err.message] || ('Error: ' + err.message);

  // -- filters -------------------------------------------------------------------------------

  function checks(box, values, checked) {
    for (const v of values) {
      const id = box.id + '-' + v;
      const input = el('input'); input.type = 'checkbox'; input.id = id; input.value = v;
      input.checked = checked.includes(v);
      const label = el('label'); label.htmlFor = id; label.append(input, ' ' + v.replace(/_/g, ' '));
      box.append(label);
    }
  }
  const picked = (box) => [...$(box).querySelectorAll('input:checked')].map((i) => i.value);
  function filters() {
    // An empty choice means "show nothing", never "no filter": refuse it instead of widening.
    const statuses = picked('f-status'), groups = picked('f-groups'), labels = picked('f-labels');
    if (!statuses.length || !groups.length || !labels.length) throw new Error('empty_filter');
    const out = { statuses };
    if (groups.length < GROUPS.length) out.groups = groups;
    if (labels.length < LABELS.length) out.labels = labels;
    const sources = $('f-sources').value.split(',').map((s) => s.trim()).filter(Boolean);
    if (sources.length) out.sources = sources;
    const trust = Number($('f-trust').value);
    if (trust > 0) out.min_trust = trust;
    // Days are the person's local days, and "To" includes the day it names.
    const day = (value, plus) => {
      const [y, m, d] = value.split('-').map(Number);
      return new Date(y, m - 1, d + plus).toISOString();
    };
    if ($('f-since').value) out.since = day($('f-since').value, 0);
    if ($('f-until').value) out.until = day($('f-until').value, 1);
    return out;
  }
  function resetFilters() {
    for (const box of ['f-status', 'f-groups', 'f-labels']) $(box).replaceChildren();
    checks($('f-status'), STATUSES, ['active']);
    checks($('f-groups'), GROUPS, GROUPS);
    checks($('f-labels'), LABELS, LABELS);
    $('f-sources').value = ''; $('f-trust').value = '0'; $('f-trust-out').textContent = '0';
    $('f-since').value = ''; $('f-until').value = '';
  }

  // -- views ---------------------------------------------------------------------------------

  function viewPath(v) {
    const q = new URLSearchParams({
      projection: v.projection, key: v.key || '', offset: String(v.offset || 0),
      limit: $('f-limit').value, f: JSON.stringify(filters()),
    });
    return '/api/graph/view?' + q.toString();
  }

  let openTicket = 0;
  // ``refresh``: the same view again (a live event, an applied change): keep the person's pan
  // and zoom. Only the latest request draws, so a slow answer never lands under newer crumbs.
  async function open(v, push = true, refresh = false) {
    const ticket = ++openTicket;
    $('recall').hidden = true;  // the recall table belongs to the recall view only
    if (v.projection === 'recall') {
      $('recall').hidden = false; $('timeline').hidden = true;
      crumbs(); show(v.graph.nodes, v.graph.edges, 'R:query');
      return;
    }
    if (v.projection === 'timeline') return openTimeline(push, ticket);
    $('timeline').hidden = true;
    try {
      const body = v.projection === 'neighbors'
        ? await api('/api/graph/neighbors?' + new URLSearchParams({ id: v.key, limit: $('f-limit').value, f: JSON.stringify(filters()) }))
        : await api(viewPath(v));
      if (ticket !== openTicket) return;
      if (push) trail.push({ ...v, label: v.label || labelOf(v) });
      crumbs();
      const extra = [];
      const hidden = Object.values(body.hidden_by_filters || {}).reduce((a, b) => a + b, 0);
      if (hidden) extra.push(hidden + ' are hidden by the filters');
      show(body.nodes || [], body.edges || [], body.key || v.key, refresh, extra.join('. '));
      say(((trail[trail.length - 1] || {}).label || 'View') + ' · ' + (body.nodes || []).length + ' shown');
    } catch (err) { const msg = hint(err); say(msg); $('about').textContent = msg; }
  }
  function labelOf(v) {
    if (v.projection === 'overview') return 'Overview';
    if (v.projection === 'neighbors') return (byId.get(v.key) || {}).label || v.key;
    const node = byId.get(v.key);
    return v.projection + (v.key ? ': ' + (node ? clip(node.label, 24) : v.key) : '') + (v.offset ? ' +' + v.offset : '');
  }
  function crumbs() {
    const ol = $('crumbs');
    ol.replaceChildren();
    trail.forEach((v, i) => {
      const li = el('li');
      li.append(button(clip(v.label, 28), () => { trail = trail.slice(0, i + 1); open(v, false); }, 'link'));
      ol.append(li);
    });
  }
  const current = () => trail[trail.length - 1] || { projection: 'overview', key: '' };

  async function openTimeline(push, ticket = ++openTicket) {
    try {
      const body = await api('/api/graph/timeline?' + new URLSearchParams({ bucket: $('t-bucket').value, f: JSON.stringify(filters()) }));
      if (ticket !== openTicket) return;
      if (push) { trail.push({ projection: 'timeline', key: '', label: 'Timeline' }); }
      crumbs();
      $('timeline').hidden = false;
      const bars = $('t-bars');
      bars.replaceChildren();
      const max = Math.max(1, ...body.buckets.map((b) => (b.session || 0) + (b.episode || 0) + (b.pointer || 0)));
      for (const b of body.buckets) {
        const row = el('div', null, 'bar');
        row.append(el('span', (b.start || '').slice(0, 10)));
        const stack = el('div', null, 'stack');
        for (const g of ['session', 'episode', 'pointer']) {
          if (!b[g]) continue;
          const part = el('span'); part.title = b[g] + ' ' + g + (b[g] > 1 ? 's' : '');
          part.style.width = (100 * b[g] / max) + '%'; part.style.background = COLORS[g];
          stack.append(part);
        }
        row.append(stack, el('span', String((b.session || 0) + (b.episode || 0) + (b.pointer || 0))));
        bars.append(row);
      }
      const list = $('t-items');
      list.replaceChildren();
      for (const n of body.items || []) {
        const li = el('li');
        li.append(button((n.at || '').slice(0, 10) + ' · ' + n.group + (n.kind ? ' (' + n.kind + ')' : '') + ' · ' + (n.withheld ? '[withheld]' : n.label), () => select(n.id, n), 'link'));
        list.append(li);
      }
      if (!(body.items || []).length) list.append(el('li', body.total + ' items: narrow the dates to list them.', 'hint'));
      // On the canvas, time runs left to right with one lane per kind of node.
      const items = body.items || [];
      const times = items.map((n) => Date.parse(n.at || '')).filter((t) => !Number.isNaN(t));
      const t0 = Math.min(...times), t1 = Math.max(...times);
      const lane = { session: 0.18, episode: 0.5, pointer: 0.82 };
      show(items.map((n, i) => ({ ...n, pin: [0.06 + 0.8 * ((Date.parse(n.at || '') - t0) / Math.max(1, t1 - t0) || 0),
        (lane[n.group] || 0.5) + ((i % 5) - 2) * 0.035] })), [], '', false,
        body.total + ' items across ' + body.buckets.length + ' ' + body.bucket + 's. Time runs left to right');
      say('Timeline · ' + body.total + ' items');
    } catch (err) { const msg = hint(err); say(msg); $('about').textContent = msg; }
  }

  // -- the canvas ----------------------------------------------------------------------------

  const canvas = $('graph');
  const ctx = canvas.getContext('2d');
  let view = { x: 0, y: 0, k: 1 };
  let moved = false;       // the person panned or zoomed: stop fitting the view for them

  function fit() {
    // Zoom and pan so every node (and most of its label) is in sight.
    if (!graph.nodes.length) return;
    const w = canvas.clientWidth || 800, h = canvas.clientHeight || 500;
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    ctx.font = '600 11px system-ui';
    for (const n of graph.nodes) {
      const r = radius(n);
      const label = ctx.measureText(clip(n.withheld ? '[withheld]' : n.label, 42)).width;
      x0 = Math.min(x0, n.x - r); y0 = Math.min(y0, n.y - r);
      x1 = Math.max(x1, n.x + r + 4 + label); y1 = Math.max(y1, n.y + r);
    }
    const pad = 30;
    const k = Math.max(0.2, Math.min(1.4, Math.min((w - 2 * pad) / Math.max(1, x1 - x0), (h - 2 * pad) / Math.max(1, y1 - y0))));
    view = { k, x: (w - (x1 - x0) * k) / 2 - x0 * k, y: (h - (y1 - y0) * k) / 2 - y0 * k };
  }
  let drag = null;
  let ticks = 0;
  let hover = null;

  const GROUP_NAME = {
    cluster: ['cluster', 'clusters'], session: ['session', 'sessions'], episode: ['episode', 'episodes'],
    turn: ['turn', 'turns'], pointer: ['pointer', 'pointers'], statement: ['statement', 'statements'],
    concept: ['concept', 'concepts'], file: ['file', 'files'], me: ['sealed Me node', 'sealed Me nodes'],
  };
  const EDGE_NAME = {
    contains: 'one thing contains another', next: 'one turn follows another', touched: 'a turn touched a file',
    cites: 'a statement cites a file', same_thread: 'the same conversation', evidence: 'evidence for a pointer',
    supersedes: 'a newer pointer replaced an older one', merged_into: 'a pointer was merged into another',
    human: 'a person confirmed it', about: 'it is about a concept', conflicts_with: 'two statements conflict',
    ranked: 'recall ranked it', delivered: 'recall delivered it',
  };

  function explainView(note) {
    // The canvas itself has no text the page can read back, so this sentence is the view.
    const here = (trail[trail.length - 1] || {}).label || 'This view';
    const nodes = graph.nodes;
    const edges = graph.edges;
    let sentence;
    if (!nodes.length) {
      sentence = here + ' has nothing to draw. Widen the filters, or ingest this environment.';
    } else if (nodes.length === 1) {
      const n = nodes[0];
      const title = n.withheld ? 'its text is withheld' : '“' + n.label + '”';
      if (n.group === 'cluster') {
        sentence = here + ' is one cluster, ' + title + '. It stands for ' + (n.count || 0)
          + ' items. Double-click it to open them.';
      } else {
        const what = (n.kind ? String(n.kind).replace(/_/g, ' ') + ' ' : '') + n.group;
        const open = n.group === 'me' ? '' : ' Double-click it to open what it is made of.';
        sentence = here + ' is one ' + what + ', ' + title + '. The panel on the right says why it is here.' + open;
      }
    } else {
      const drawn = nodes.filter((n) => n.group !== 'cluster');
      const clusters = nodes.filter((n) => n.group === 'cluster');
      const counts = new Map();
      for (const n of drawn) counts.set(n.group, (counts.get(n.group) || 0) + 1);
      const parts = [...counts].map(([g, c]) => {
        const pair = GROUP_NAME[g] || [g, g + 's'];
        return c + ' ' + (c === 1 ? pair[0] : pair[1]);
      });
      sentence = here + ': showing ' + (parts.join(', ') || 'no items') + '.';
      if (clusters.length) {
        const rest = clusters.reduce((a, n) => a + (n.count || 0), 0);
        sentence += ' ' + rest + ' more ' + (rest === 1 ? 'is' : 'are') + ' in '
          + (clusters.length === 1 ? 'one cluster' : clusters.length + ' clusters')
          + '; double-click a cluster to open ' + (clusters.length === 1 ? 'it' : 'them') + '.';
      }
      const lines = [...new Set(edges.map((e) => EDGE_NAME[e.type] || e.type))];
      if (lines.length) sentence += ' A line means ' + lines.join(', or ') + '.';
    }
    if (note) sentence += ' ' + note + '.';
    $('about').textContent = sentence;
    canvas.setAttribute('aria-label', sentence);
    $('status').title = sentence;
  }

  function show(nodes, edges, focusId, refresh = false, note = '') {
    const old = new Map(graph.nodes.map((n) => [n.id, n]));
    const w = canvas.clientWidth || 800, h = canvas.clientHeight || 500;
    graph.nodes = nodes.map((n, i) => {
      const was = old.get(n.id);
      // A sunflower spiral spreads new nodes evenly, so the layout starts near its end.
      const angle = i * 2.39996;
      const r = 28 * Math.sqrt(i + 1);
      if (n.pin) return { ...n, x: n.pin[0] * w, y: n.pin[1] * h, vx: 0, vy: 0, fixed: true };
      return { ...n, x: was ? was.x : w / 2 + Math.cos(angle) * r, y: was ? was.y : h / 2 + Math.sin(angle) * r,
        vx: 0, vy: 0, fixed: n.id === focusId };
    });
    byId = new Map(graph.nodes.map((n) => [n.id, n]));
    const focus = byId.get(focusId);
    if (focus && !old.has(focusId) && !focus.pin) { focus.x = w / 2; focus.y = h / 2; }
    graph.edges = edges.filter((e) => byId.has(e.src) && byId.has(e.dst));
    ticks = 0;
    const keep = refresh && moved;  // a refresh keeps where the person panned and zoomed to
    if (!keep) moved = false;
    // Settle the layout before the first frame (bounded), so nothing jumps under the pointer.
    const began = performance.now();
    const stop = began + 400;
    while (ticks < 260 && performance.now() < stop) { step(); ticks++; }
    if (!keep) fit();
    // Recorded for the scale check (ADR-071): nodes drawn and the time the layout took.
    canvas.dataset.nodes = String(graph.nodes.length);
    canvas.dataset.layoutMs = String(Math.round(performance.now() - began));
    canvas.dataset.layoutTicks = String(ticks);
    nodeList();
    explainView(note);
    if (selected && !byId.has(selected)) selected = null;
    if (!refresh && graph.nodes.length === 1 && selected !== graph.nodes[0].id) {
      select(graph.nodes[0].id, graph.nodes[0]);
    }
    requestAnimationFrame(frame);
  }

  function quadtree(nodes) {
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (const a of nodes) { x0 = Math.min(x0, a.x); y0 = Math.min(y0, a.y); x1 = Math.max(x1, a.x); y1 = Math.max(y1, a.y); }
    const root = { x: x0, y: y0, size: Math.max(x1 - x0, y1 - y0, 1) + 1, mass: 0, cx: 0, cy: 0, kids: null, body: null };
    for (const a of nodes) insert(root, a, 0);
    return root;
  }
  function insert(cell, a, depth) {
    cell.cx = (cell.cx * cell.mass + a.x) / (cell.mass + 1);
    cell.cy = (cell.cy * cell.mass + a.y) / (cell.mass + 1);
    cell.mass += 1;
    if (!cell.kids && !cell.body) { cell.body = a; return; }
    if (depth > 24) return;  // coincident points: counted in the mass, not split further
    if (!cell.kids) {
      const h = cell.size / 2;
      cell.kids = [0, 1, 2, 3].map((i) => ({ x: cell.x + (i & 1) * h, y: cell.y + (i >> 1) * h, size: h, mass: 0, cx: 0, cy: 0, kids: null, body: null }));
      const old = cell.body; cell.body = null;
      if (old) place(cell, old, depth);
    }
    place(cell, a, depth);
  }
  function place(cell, a, depth) {
    const h = cell.size / 2;
    const i = (a.x >= cell.x + h ? 1 : 0) + (a.y >= cell.y + h ? 2 : 0);
    insert(cell.kids[i], a, depth + 1);
  }
  function repelFrom(cell, a, push) {
    if (!cell.mass) return;
    if (cell.body && !cell.kids) { if (cell.body !== a) push(a, cell.body.x, cell.body.y, 1); return; }
    const dx = cell.cx - a.x, dy = cell.cy - a.y;
    if (cell.size * cell.size < 0.81 * (dx * dx + dy * dy)) { push(a, cell.cx, cell.cy, cell.mass); return; }
    if (cell.kids) for (const k of cell.kids) repelFrom(k, a, push);
  }

  function radius(n) {
    const base = n.group === 'cluster' ? 10 + Math.min(18, Math.sqrt(n.count || 1) * 2)
      : n.group === 'turn' ? 5 : n.group === 'pointer' || n.group === 'statement' ? 6 + 6 * (n.trust || 0.5) : 8;
    return base + (n.focus ? 4 : 0);
  }
  const colorOf = (n) => n.withheld ? '#9ca3af' : (n.group === 'pointer' && KIND_COLORS[n.kind]) || COLORS[n.group] || '#888';

  function step() {
    const nodes = graph.nodes;
    const n = nodes.length;
    const w = canvas.clientWidth || 800, h = canvas.clientHeight || 500;
    const repel = 2600 * Math.max(0.35, 80 / Math.max(80, n));
    const push = (a, x, y, mass) => {
      let ddx = a.x - x, ddy = a.y - y;
      let d2 = ddx * ddx + ddy * ddy;
      if (d2 < 0.01) { ddx = Math.random() - 0.5; ddy = Math.random() - 0.5; d2 = 0.5; }
      const f = Math.min(4, repel * mass / d2 * 0.05);
      a.vx += ddx * f; a.vy += ddy * f;
    };
    if (n <= 80) {
      for (const a of nodes) for (const b of nodes) if (a !== b) push(a, b.x, b.y, 1);
    } else {
      // Barnes–Hut: far groups of nodes push as one mass, so a step is O(n log n).
      const tree = quadtree(nodes);
      for (const a of nodes) repelFrom(tree, a, push);
    }
    for (const e of graph.edges) {
      const a = byId.get(e.src), b = byId.get(e.dst);
      const dx = b.x - a.x, dy = b.y - a.y;
      const d = Math.sqrt(dx * dx + dy * dy) || 1;
      const want = 70 + radius(a) + radius(b);
      const f = (d - want) * 0.02;
      a.vx += dx / d * f; a.vy += dy / d * f; b.vx -= dx / d * f; b.vy -= dy / d * f;
    }
    for (const a of nodes) {
      a.vx += (w / 2 - a.x) * 0.002; a.vy += (h / 2 - a.y) * 0.002;
      if (a.fixed || a === (drag && drag.node)) { a.vx = 0; a.vy = 0; continue; }
      a.vx *= 0.82; a.vy *= 0.82;
      a.x += Math.max(-20, Math.min(20, a.vx)); a.y += Math.max(-20, Math.min(20, a.vy));
    }
  }

  function frame() {
    const ratio = window.devicePixelRatio || 1;
    const w = canvas.clientWidth, h = canvas.clientHeight;
    if (canvas.width !== w * ratio || canvas.height !== h * ratio) { canvas.width = w * ratio; canvas.height = h * ratio; }
    if (ticks < 260) {
      step(); ticks++;
      if (!moved && ticks === 260) fit();
    }
    draw(ratio);
    if (ticks < 260 || drag || [...flashUntil.values()].some((t) => t > performance.now())) requestAnimationFrame(frame);
  }

  function draw(ratio) {
    const styles = getComputedStyle(document.documentElement);
    const fg = styles.getPropertyValue('--fg').trim() || '#222';
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, canvas.clientWidth, canvas.clientHeight);
    ctx.translate(view.x, view.y); ctx.scale(view.k, view.k);
    const near = selected ? new Set(graph.edges.filter((e) => e.src === selected || e.dst === selected).flatMap((e) => [e.src, e.dst])) : null;
    for (const e of graph.edges) {
      const a = byId.get(e.src), b = byId.get(e.dst);
      const [color, width, dash] = EDGE_STYLE[e.type] || ['#94a3b8', 1, false];
      ctx.globalAlpha = near && !(near.has(e.src) && near.has(e.dst) && (e.src === selected || e.dst === selected)) ? 0.15 : 0.75;
      ctx.strokeStyle = color; ctx.lineWidth = width; ctx.setLineDash(dash ? [4, 3] : []);
      ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
      if (['supersedes', 'merged_into', 'evidence', 'contains', 'next', 'touched', 'cites', 'delivered', 'ranked'].includes(e.type)) arrow(a, b, color);
      if (e.count && view.k > 0.6) {
        ctx.globalAlpha = 0.9; ctx.fillStyle = color; ctx.font = '10px system-ui';
        ctx.fillText(String(e.count), (a.x + b.x) / 2 + 3, (a.y + b.y) / 2 - 3);
      }
    }
    ctx.setLineDash([]);
    const now = performance.now();
    for (const n of graph.nodes) {
      const r = radius(n);
      ctx.globalAlpha = near && !near.has(n.id) && n.id !== selected ? 0.25 : (n.context ? 0.55 : 1);
      ctx.fillStyle = colorOf(n);
      ctx.beginPath();
      if (n.group === 'cluster') roundRect(n.x - r, n.y - r * 0.7, r * 2, r * 1.4, 5);
      else if (n.group === 'statement' || n.group === 'file') ctx.rect(n.x - r, n.y - r, r * 2, r * 2);
      else ctx.arc(n.x, n.y, r, 0, Math.PI * 2);
      ctx.fill();
      if (n.withheld) { ctx.setLineDash([3, 2]); ctx.strokeStyle = fg; ctx.lineWidth = 1; ctx.stroke(); ctx.setLineDash([]); }
      if (n.human) { ctx.strokeStyle = '#16a34a'; ctx.lineWidth = 2.5; ctx.stroke(); }
      if (n.id === selected || n.focus) { ctx.strokeStyle = fg; ctx.lineWidth = 2; ctx.beginPath(); ctx.arc(n.x, n.y, r + 4, 0, Math.PI * 2); ctx.stroke(); }
      if ((flashUntil.get(n.id) || 0) > now) { ctx.strokeStyle = '#f59e0b'; ctx.lineWidth = 3; ctx.beginPath(); ctx.arc(n.x, n.y, r + 7, 0, Math.PI * 2); ctx.stroke(); }
      if (n.status && n.status !== 'active' && (n.group === 'pointer' || n.group === 'statement')) {
        ctx.strokeStyle = '#dc2626'; ctx.lineWidth = 1.5; ctx.beginPath(); ctx.moveTo(n.x - r, n.y + r); ctx.lineTo(n.x + r, n.y - r); ctx.stroke();
      }
      const showLabel = n.group === 'cluster' || n.focus || n.id === selected || n.id === hover || view.k > 1.3 || graph.nodes.length <= 40;
      if (showLabel) {
        ctx.globalAlpha = ctx.globalAlpha < 1 ? 0.5 : 1;
        ctx.fillStyle = fg; ctx.font = (n.group === 'cluster' ? '600 ' : '') + '11px system-ui';
        const alone = graph.nodes.length === 1;
        ctx.fillText(clip(n.withheld ? 'Text withheld' : n.label, alone ? 140 : 42), n.x + r + 4, n.y + 4);
        if (alone) {
          const meta = [n.group, n.kind && String(n.kind).replace(/_/g, ' '), n.status,
            n.count ? n.count + ' inside' : '', n.trust !== undefined ? 'trust ' + n.trust : ''].filter(Boolean).join(' · ');
          ctx.font = '11px system-ui';
          ctx.fillStyle = styles.getPropertyValue('--muted').trim() || '#5d6670';
          ctx.fillText(meta, n.x + r + 4, n.y + 18);
        }
      }
    }
    ctx.globalAlpha = 1;
  }
  function roundRect(x, y, w, h, r) {
    ctx.moveTo(x + r, y); ctx.arcTo(x + w, y, x + w, y + h, r); ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r); ctx.arcTo(x, y, x + w, y, r); ctx.closePath();
  }
  function arrow(a, b, color) {
    const r = radius(b) + 2;
    const ang = Math.atan2(b.y - a.y, b.x - a.x);
    const x = b.x - Math.cos(ang) * r, y = b.y - Math.sin(ang) * r;
    ctx.fillStyle = color; ctx.beginPath(); ctx.moveTo(x, y);
    ctx.lineTo(x - 7 * Math.cos(ang - 0.4), y - 7 * Math.sin(ang - 0.4));
    ctx.lineTo(x - 7 * Math.cos(ang + 0.4), y - 7 * Math.sin(ang + 0.4)); ctx.fill();
  }
  const clip = (text, n) => { const s = String(text || ''); return s.length > n ? s.slice(0, n - 1) + '…' : s; };

  function toWorld(ev) {
    const box = canvas.getBoundingClientRect();
    return { x: (ev.clientX - box.left - view.x) / view.k, y: (ev.clientY - box.top - view.y) / view.k };
  }
  function hit(p) {
    let best = null, bestD = Infinity;
    for (const n of graph.nodes) {
      const d = Math.hypot(n.x - p.x, n.y - p.y);
      if (d < radius(n) + 4 && d < bestD) { best = n; bestD = d; }
    }
    return best;
  }
  canvas.addEventListener('mousedown', (ev) => {
    const p = toWorld(ev);
    const node = hit(p);
    drag = { node, start: { x: ev.clientX, y: ev.clientY }, view: { ...view }, moved: false };
    canvas.style.cursor = 'grabbing';
    requestAnimationFrame(frame);
  });
  window.addEventListener('mousemove', (ev) => {
    if (drag) {
      const dx = ev.clientX - drag.start.x, dy = ev.clientY - drag.start.y;
      if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
      if (drag.node) { const p = toWorld(ev); drag.node.x = p.x; drag.node.y = p.y; drag.node.fixed = true; }
      else { view.x = drag.view.x + dx; view.y = drag.view.y + dy; moved = true; }
      return;
    }
    if (ev.target !== canvas) return;
    const node = hit(toWorld(ev));
    const id = node ? node.id : null;
    if (id !== hover) { hover = id; requestAnimationFrame(frame); }
    const tip = $('tip');
    if (!node) { tip.hidden = true; return; }
    tip.replaceChildren(el('b', node.withheld ? '[withheld]' : node.label));
    tip.append(el('div', [node.group, node.kind, node.status, node.trust !== undefined ? 'trust ' + node.trust : '',
      node.count ? node.count + (node.group === 'cluster' ? ' inside' : '') : '', node.source].filter(Boolean).join(' · '), 'hint'));
    const box = canvas.getBoundingClientRect();
    tip.style.left = (ev.clientX - box.left + 14) + 'px'; tip.style.top = (ev.clientY - box.top + 14) + 'px';
    tip.hidden = false;
  });
  window.addEventListener('mouseup', () => {
    if (!drag) return;
    const d = drag; drag = null; canvas.style.cursor = 'grab';
    if (!d.moved) { if (d.node) clicked(d.node); }
  });
  canvas.addEventListener('dblclick', (ev) => { const n = hit(toWorld(ev)); if (n) expand(n); });
  canvas.addEventListener('wheel', (ev) => {
    ev.preventDefault();
    const box = canvas.getBoundingClientRect();
    const mx = ev.clientX - box.left, my = ev.clientY - box.top;
    const k = Math.max(0.2, Math.min(4, view.k * (ev.deltaY < 0 ? 1.12 : 1 / 1.12)));
    view.x = mx - (mx - view.x) * (k / view.k); view.y = my - (my - view.y) * (k / view.k); view.k = k;
    moved = true;
    requestAnimationFrame(frame);
  }, { passive: false });
  canvas.addEventListener('keydown', (ev) => {
    if (ev.key === '+' || ev.key === '=') { view.k = Math.min(4, view.k * 1.2); requestAnimationFrame(frame); }
    if (ev.key === '-') { view.k = Math.max(0.2, view.k / 1.2); requestAnimationFrame(frame); }
    if (ev.key === 'Enter' && selected) expand(byId.get(selected));
    if (ev.key === 'f') { moved = false; fit(); requestAnimationFrame(frame); }
  });

  function nodeList() {
    const ul = $('nodes');
    ul.replaceChildren();
    $('n-count').textContent = String(graph.nodes.length);
    for (const n of graph.nodes) {
      const li = el('li');
      li.append(button(n.group + (n.kind ? ' · ' + n.kind : '') + ' — ' + (n.withheld ? '[withheld]' : n.label), () => clicked(n)));
      ul.append(li);
    }
  }

  // -- selection, detail, expansion ----------------------------------------------------------

  function clicked(node) {
    if (linking && node.id !== linking && node.group !== 'cluster' && node.group !== 'me') {
      const from = linking; stopLinking();
      return draftChange({ action: 'link', node_id: from, other_id: node.id }, 'Link ' + from + ' and ' + node.id + '.');
    }
    select(node.id, node);
  }
  function expand(node) {
    if (!node) return;
    if (node.expand) return open({ projection: node.expand.projection, key: node.expand.key, offset: node.expand.offset || 0, label: node.label });
    if (node.group !== 'me') open({ projection: 'neighbors', key: node.id, label: node.label });
  }

  let selectTicket = 0;
  async function select(id, node) {
    selected = id;
    const ticket = ++selectTicket;  // only the latest selection draws (a double-click selects twice)
    requestAnimationFrame(frame);
    const body = $('d-body');
    body.replaceChildren();
    node = node || byId.get(id) || {};
    $('d-title').textContent = node.group === 'cluster' ? 'Cluster' : (node.group || 'node');
    if (node.group === 'cluster') {
      body.append(el('p', node.label));
      body.append(el('p', (node.count || 0) + ' inside. A cluster stands for many nodes so the view stays readable; open it to see them.', 'hint'));
      body.append(button('Open', () => expand(node), 'primary'));
      return;
    }
    let d;
    try { d = await api('/api/graph/node?id=' + encodeURIComponent(id)); } catch (err) { if (ticket === selectTicket) body.append(el('p', hint(err), 'error')); return; }
    if (ticket !== selectTicket) return;
    body.replaceChildren();
    $('d-title').textContent = d.group + (d.kind ? ' · ' + String(d.kind).replace(/_/g, ' ') : '');
    const text = d.text !== undefined ? d.text : d.label;
    body.append(text ? el('div', text, 'text') : el('div', d.withheld ? 'Withheld: sealed or forgotten. Its text is never shown.' : '(no text)', 'text withheld'));
    if (d.summary) body.append(el('div', d.summary, 'text'));
    if (d.explain) body.append(el('p', d.explain, 'hint'));
    const kv = el('dl', null, 'kv');
    const put = (k, v) => { if (v === undefined || v === null || v === '') return; kv.append(el('dt', k), el('dd', String(v))); };
    put('id', d.id); put('status', d.status); put('trust', d.trust); put('strength', d.strength);
    put('label', d.sensitivity); put('tier', d.tier); put('source', (d.sources || []).join(', ') || d.source);
    put('valid', [(d.valid_from || d.at || '').slice(0, 10), (d.valid_to || d.until || '').slice(0, 10)].filter(Boolean).join(' → '));
    put('turns', d.turns !== undefined ? d.turns : (d.group === 'session' ? d.count : undefined));
    put('episodes', d.episodes); put('role', d.role); put('author', d.author); put('path', d.path);
    body.append(kv);
    if (d.trust_parts) {
      body.append(el('h3', 'Why this trust'));
      const p = d.trust_parts;
      body.append(el('p', [p.human ? 'A person confirmed or wrote it' : 'Inferred by rule ' + p.tier,
        p.sessions ? 'seen in ' + p.sessions + ' session(s)' : (p.human ? '' : 'no session evidence'),
        p.origin === 'quotes_assistant' ? 'quotes the assistant' : 'the user\'s own words'].filter(Boolean).join(' · '), 'hint'));
      if (d.trust !== undefined) { const m = el('div', null, 'meter'); const s = el('span'); s.style.width = (100 * d.trust) + '%'; m.append(s); body.append(m); }
    }
    if (d.decay) {
      body.append(el('h3', 'How it fades'));
      const dd = d.decay;
      body.append(el('p', dd.state + ' · strength ' + dd.strength + ' · half-life ' + dd.half_life_days + ' days' +
        (dd.days_until_floor ? ' · about ' + dd.days_until_floor + ' days until it stops being served unless seen again' : ''), 'hint'));
      const m = el('div', null, 'meter'); const s = el('span'); s.style.width = (100 * dd.strength) + '%'; m.append(s); body.append(m);
    }
    list(body, 'Evidence', d.evidence, (e) => {
      const li = el('li');
      if (e.quote !== undefined) li.append(el('span', (e.path || e.asset) + ': ' + e.quote));
      else { li.append(nodeLink(e.id), el('span', ' ' + (e.role || '') + (e.text ? ': ' + e.text : ''))); }
      return li;
    });
    if ((d.chain || []).length > 1) list(body, 'Over time (supersession chain)', d.chain, (c) => {
      const li = el('li', null, c.id === d.id ? 'current' : '');
      li.append(nodeLink(c.id), el('span', ' ' + (c.valid_from || '').slice(0, 10) + ' · ' + c.status + ' · ' + (c.text || '[withheld]')));
      return li;
    }, 'ol');
    list(body, 'Cited by', d.cited_by || d.pointers, (pid) => { const li = el('li'); li.append(nodeLink(pid)); return li; });
    list(body, 'Files', d.files, (f) => el('li', f));
    list(body, 'Links', d.links, (lk) => {
      const other = lk.src === d.id ? lk.dst : lk.src;
      const li = el('li');
      li.append(el('span', lk.type + ' '), nodeLink(other));
      if (lk.type === 'human') li.append(' ', button('unlink', () => draftChange({ action: 'unlink', node_id: d.id, other_id: other }, 'Remove your link between ' + d.id + ' and ' + other + '.'), 'link'));
      return li;
    });
    list(body, 'Notes', (d.notes || []).map((n) => n.why), (t) => el('li', t));
    list(body, 'History', d.history, (h) => el('li', (h.at || '').slice(0, 16).replace('T', ' ') + ' · ' + h.actor + ' · ' + h.action + (h.why ? ' — ' + h.why : ''), h.undone_by ? 'undone' : ''), 'ol');
    const row = el('div', null, 'row');
    if (d.group !== 'me') row.append(button('Open', () => expand(node.id ? node : { ...d }), 'primary'));
    if (d.group !== 'me' && !d.withheld) row.append(button('Link to…', () => startLinking(d.id)));
    if (['pointer', 'statement'].includes(d.group) && !d.withheld) {
      const a = el('a', 'Teach about it', 'button'); a.href = '/#n=' + encodeURIComponent(d.id);
      row.append(a);
    }
    body.append(row);
  }
  function list(body, title, items, render, tag = 'ul') {
    if (!items || !items.length) return;
    body.append(el('h3', title));
    const box = el(tag, null, 'plain');
    for (const item of items.slice(0, 50)) box.append(render(item));
    body.append(box);
  }
  function nodeLink(id) {
    if (!/^(SE|EP|TU|PT|PF|S|C|A)-|^path:/.test(id)) return el('span', id);  // TX- and the like are not graph nodes
    return button(clip(id, 22), () => { if (byId.has(id)) select(id); else open({ projection: 'neighbors', key: id, label: id }); }, 'link');
  }

  // -- link, unlink: previewed, approved, audited (ADR-069 D5) -------------------------------

  function startLinking(id) {
    linking = id;
    $('mode').textContent = 'Click the node to link to ' + id + ' (Esc to cancel)';
    $('mode').hidden = false;
  }
  function stopLinking() { linking = null; $('mode').hidden = true; }

  async function draftChange(draft, what) {
    const ticket = ++previewTicket;  // only the latest preview may enable Approve
    reviewing = { draft, what };
    pending = null;
    $('change').hidden = false;
    $('c-what').textContent = what;
    $('c-error').textContent = '';
    $('c-list').replaceChildren();
    $('c-approve').disabled = true;
    try {
      const full = { ...draft };
      if ($('c-why').value.trim()) full.why = $('c-why').value.trim();
      const seen = await api('/api/preview', { draft: full });
      if (ticket !== previewTicket) return;
      pending = { draft: full, base: seen.base };
      for (const ch of seen.changes || []) {
        const li = el('li');
        li.append(el('b', ch.field + ': '));
        if (ch.before) li.append(el('span', ch.before, 'before'), ' ');
        if (ch.after) li.append(el('span', ch.after, 'after'));
        $('c-list').append(li);
      }
      if (seen.why) $('c-list').append(el('li', 'why: ' + seen.why));
      $('c-approve').disabled = false;
      $('c-approve').focus();
    } catch (err) { if (ticket === previewTicket) $('c-error').textContent = hint(err); }
  }
  // Any edit of the why previews again (even after a refused preview): Approve applies exactly
  // what was previewed.
  $('c-why').addEventListener('input', () => {
    if (!reviewing) return;
    pending = null;
    $('c-approve').disabled = true;
    clearTimeout(whyTimer);
    whyTimer = setTimeout(() => draftChange(reviewing.draft, reviewing.what), 250);
  });
  function closeReview() {
    pending = null; reviewing = null; previewTicket++;
    clearTimeout(whyTimer);
    $('c-why').value = ''; $('change').hidden = true;
  }
  $('c-approve').addEventListener('click', async () => {
    if (!pending) return;
    $('c-approve').disabled = true;
    try {
      const done = await api('/api/apply', { draft: { ...pending.draft, base: pending.base } });
      say('Applied ' + done.action + ' (' + done.tx + '). Undo it from the Teach page history.');
      closeReview();
      for (const id of done.ids || []) flashUntil.set(id, performance.now() + 3000);
      await open(current(), false, true);
      if (selected) select(selected);
    } catch (err) { $('c-error').textContent = hint(err); }
  });
  $('c-cancel').addEventListener('click', closeReview);

  // -- explain recall ------------------------------------------------------------------------

  async function explainRecall() {
    const query = $('r-query').value.trim();
    if (!query) { say(HINTS['CTX-MEM-102']); return; }
    try {
      const body = await api('/api/recall/explain', { query, budget: Number($('r-budget').value) || 1200 });
      const x = body.explain || {};
      const box = $('rr-body');
      box.replaceChildren();
      const v = body.sufficiency || {};
      const head = el('p');
      head.append(el('span', v.verdict || '?', 'verdict ' + (v.verdict || '')), el('span', ' — ' + (v.reasons || []).join('; ')));
      box.append(head);
      box.append(el('p', 'Encoder ' + x.encoder + ' · terms: ' + (x.query_terms || []).join(', ') + ' · ' +
        (x.history_mode ? 'history mode (superseded and decayed included)' : 'active nodes only') + ' · vector ' +
        x.rankings.vector + ', keyword ' + x.rankings.keyword + ', fused ' + x.rankings.fused + ' · ' +
        (x.agreement.agree === null ? 'no vector ranking' : x.agreement.agree ? 'the two rankings agree on ' + x.agreement.shared.length + ' of their top ' + x.agreement.top : 'the two rankings share none of their top ' + x.agreement.top), 'hint'));
      box.append(el('p', x.formula, 'hint'));
      const table = el('table');
      const hr = el('tr');
      for (const h of ['#', 'node', 'vector', 'keyword', 'RRF', '× trust', '× strength', '× boost', '= score', 'outcome']) hr.append(el('th', h));
      table.append(hr);
      for (const c of x.candidates || []) {
        const tr = el('tr', null, c.outcome.startsWith('delivered') ? 'delivered' : 'cut');
        tr.append(el('td', c.position, 'num'));
        const td = el('td'); td.append(nodeLink(c.id), el('div', c.kind + ' · ' + c.text, 'hint')); tr.append(td);
        tr.append(el('td', c.vector_rank ? '#' + c.vector_rank + ' (' + c.vector_cosine + ')' : '—', 'num'));
        tr.append(el('td', c.keyword_rank ? '#' + c.keyword_rank + ' (' + c.keyword_score + ')' : '—', 'num'));
        for (const k of ['rrf', 'trust_factor', 'strength_factor', 'pointer_boost', 'score']) tr.append(el('td', c[k], 'num'));
        tr.append(el('td', c.outcome.replace(/_/g, ' ')));
        table.append(tr);
      }
      box.append(table);
      $('recall').hidden = false;
      recallGraph(query, x);
      say('Recall explained · ' + (x.candidates || []).length + ' candidates · ' + body.elapsed_ms + ' ms');
    } catch (err) { say(hint(err)); }
  }

  function recallGraph(query, x) {
    // The path recall took: the query, its two rankings, the candidates, and the pack.
    const nodes = [
      { id: 'R:query', group: 'cluster', label: 'query: ' + clip(query, 40), focus: true, pin: [0.05, 0.5] },
      { id: 'R:vector', group: 'cluster', label: 'vector ranking (' + x.rankings.vector + ')', pin: [0.22, 0.2] },
      { id: 'R:keyword', group: 'cluster', label: 'keyword ranking (' + x.rankings.keyword + ')', pin: [0.22, 0.8] },
      { id: 'R:pack', group: 'cluster', label: 'pack: ' + ((x.candidates || []).filter((c) => c.outcome.startsWith('delivered')).length) + ' delivered', pin: [0.82, 0.5] },
    ];
    const edges = [
      { src: 'R:query', dst: 'R:vector', type: 'ranked' }, { src: 'R:query', dst: 'R:keyword', type: 'ranked' },
    ];
    for (const c of (x.candidates || []).slice(0, 40)) {
      const group = c.kind === 'turn' ? 'turn' : c.kind === 'episode' ? 'episode' : 'pointer';
      nodes.push({ id: c.id, group, kind: c.kind, label: c.text, trust: c.trust, status: c.status, context: !c.outcome.startsWith('delivered') });
      if (c.vector_rank) edges.push({ src: 'R:vector', dst: c.id, type: 'ranked' });
      if (c.keyword_rank) edges.push({ src: 'R:keyword', dst: c.id, type: 'ranked' });
      if (c.outcome.startsWith('delivered')) edges.push({ src: c.id, dst: 'R:pack', type: 'delivered' });
    }
    for (const e of x.expansion || []) {
      if (!nodes.find((n) => n.id === e.id)) nodes.push({ id: e.id, group: 'turn', label: 'evidence of ' + e.evidence_of });
      edges.push({ src: e.evidence_of, dst: e.id, type: 'evidence' }, { src: e.id, dst: 'R:pack', type: 'delivered' });
    }
    trail.push({ projection: 'recall', key: '', label: 'Recall: ' + clip(query, 20), graph: { nodes, edges } });
    $('timeline').hidden = true;
    crumbs();
    show(nodes, edges, 'R:query');
  }

  // -- live: the engine's event feed (ids only) ----------------------------------------------

  async function watch() {
    try {
      // Where the feed is now, without waiting: every later event is news, the first included.
      lastSeq = (await api('/api/events?after=0&now=1')).next_seq || 0;
    } catch (err) { /* the loop below reports a stopped server */ }
    for (;;) {
      try {
        const body = await api('/api/events?after=' + lastSeq);
        const events = body.events || [];
        $('live').classList.add('on');
        if (events.length || body.gap) {
          $('live').classList.add('flash');
          setTimeout(() => $('live').classList.remove('flash'), 800);
          for (const ev of events) for (const id of ev.ids || []) flashUntil.set(id, performance.now() + 3000);
          clearTimeout(refreshTimer);
          refreshTimer = setTimeout(() => {
            const v = current();
            if (v.projection !== 'recall') open(v, false, true);
          }, 300);
        }
        lastSeq = body.next_seq || lastSeq;
      } catch (err) {
        $('live').classList.remove('on');
        say('Disconnected — the server stopped. Run koku explore again.');
        return;
      }
    }
  }

  // -- wiring --------------------------------------------------------------------------------

  function legend() {
    const ul = $('legend');
    for (const [g, c] of Object.entries(COLORS)) {
      const li = el('li'); const s = el('span', null, 'swatch'); s.style.background = c; li.append(s, g); ul.append(li);
    }
    for (const [t, [c, , dash]] of Object.entries(EDGE_STYLE)) {
      if (['ranked', 'delivered', 'conflicts_with'].includes(t)) continue;
      const li = el('li'); const s = el('span', null, 'line' + (dash ? ' dash' : '')); s.style.borderTopColor = c;
      li.append(s, t.replace(/_/g, ' ')); ul.append(li);
    }
  }
  $('go-overview').addEventListener('click', () => { trail = []; open({ projection: 'overview', key: '', label: 'Overview' }); });
  $('go-timeline').addEventListener('click', () => open({ projection: 'timeline', key: '' }));
  $('go-sessions').addEventListener('click', () => open({ projection: 'source', key: '', label: 'Sessions' }));
  $('go-files').addEventListener('click', () => open({ projection: 'file', key: '', label: 'Files' }));
  $('go-statements').addEventListener('click', () => open({ projection: 'statements', key: '', label: 'Statements' }));
  $('t-bucket').addEventListener('change', () => openTimeline(false));
  $('apply-filters').addEventListener('click', () => open(current(), false, true));
  $('reset-filters').addEventListener('click', () => { resetFilters(); open(current(), false); });
  $('f-trust').addEventListener('input', () => { $('f-trust-out').textContent = $('f-trust').value; });
  $('r-run').addEventListener('click', explainRecall);
  $('r-query').addEventListener('keydown', (ev) => { if (ev.key === 'Enter') explainRecall(); });
  $('stop').addEventListener('click', async () => {
    try { await api('/api/quit', {}); } catch (err) { /* already stopped */ }
    say('Server stopped. You can close this tab.');
  });
  document.addEventListener('keydown', (ev) => { if (ev.key === 'Escape') { stopLinking(); closeReview(); } });
  window.addEventListener('resize', () => { if (!moved) fit(); requestAnimationFrame(frame); });
  $('go-fit').addEventListener('click', () => { moved = false; fit(); requestAnimationFrame(frame); });
  resetFilters();
  legend();
  openSession().then(() => {
    if (!token) { say('Missing key: open the link koku printed.'); return; }
    open({ projection: 'overview', key: '', label: 'Overview' }).then(watch);
  });
})();
"""
