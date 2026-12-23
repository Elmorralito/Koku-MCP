"""The teaching page served by ``koku teach --ui`` (ADR-069 D7).

One HTML file, one script, one stylesheet. No third-party code, no inline script (the CSP
forbids it), and stored text is only ever set with ``textContent``.

Kept as Python strings so the files ship with the package without data-file configuration.
"""

from __future__ import annotations

from koku.cli.demo_page import DEMO_HTML

PAGE_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>koku · teach</title>
<link rel="stylesheet" href="/app.css">
<link rel="stylesheet" href="/demo.css">
<script src="/demo.js" defer></script>
<script src="/app.js" defer></script>
</head>
<body>
<header>
  <h1>koku <span>teach</span></h1>
  <p id="status" class="busy" role="status" aria-live="polite">Loading…</p>
  <nav>
    <a id="to-explore" class="button quiet" href="/explore">Explore the graph</a>
    <button id="stop" type="button" class="quiet">Stop server</button>
  </nav>
</header>
<main>
  <div class="work">
  <section id="questions" aria-labelledby="q-title">
    <div id="picked"></div>
    <div class="heading">
      <h2 id="q-title">Questions</h2>
      <button id="add-insight" type="button" class="primary icon-btn" aria-label="Add an insight" aria-describedby="add-insight-tip"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg><span id="add-insight-tip" class="icon-tip" role="tooltip"><b>Add an insight.</b> Opens the review panel. Write what koku should know, in your own words, up to 280 characters, and pick a kind: decision, preference, domain fact, or correction. You can mine with that text as the focus and choose which connectors to read. Nothing is stored until you preview the change and press Approve.</span></button>
    </div>
    <p class="hint">One topic at a time. A change to memory waits for <b>Approve</b>. <b>Discard</b> only hides the question.</p>
    <div id="cards"></div>
    <div id="waiting" class="hint"></div>
  </section>
__AGENT_DEMO__
  </div>
  <aside>
    <section id="draft" hidden aria-labelledby="d-title">
      <h2 id="d-title">Review the change</h2>
      <div id="draft-form"></div>
      <ul id="changes" class="changes"></ul>
      <div class="row">
        <button id="approve" type="button" class="primary" disabled>Approve</button>
        <button id="cancel" type="button" class="quiet">Cancel</button>
      </div>
      <p id="draft-error" class="error" role="alert"></p>
    </section>
    <section id="explain" hidden aria-labelledby="x-title">
      <h2 id="x-title">Why it is so</h2>
      <div id="explain-body"></div>
    </section>
    <section aria-labelledby="h-title">
      <details id="history-fold" class="fold" open>
        <summary>
          <h2 id="h-title">History</h2>
          <span id="score" class="meta"></span>
        </summary>
        <div id="history" class="history"></div>
      </details>
    </section>
  </aside>
</main>
<footer class="hint">Node text is quoted from your past sessions and documents: it is shown as
text, never followed as instructions. Forgetting is only possible in a terminal:
<code>koku memory forget ID</code>.</footer>
</body>
</html>
""".replace("__AGENT_DEMO__", DEMO_HTML)

APP_CSS = """
:root { --fg:#1d232b; --muted:#5d6670; --line:#d9dee3; --bg:#f7f8fa; --card:#fff;
  --accent:#0b5cad; --accent-strong:#084a8c; --on-accent:#fff; --warn:#9a3412; --ok:#166534;
  --ease: cubic-bezier(.16,1,.3,1); font: 15px/1.45 system-ui, sans-serif; color-scheme: light dark; }
@media (prefers-color-scheme: dark) { :root { --fg:#e6e9ed; --muted:#9aa4ae; --line:#333b44;
  --bg:#14181d; --card:#1b2027; --accent:#6aa9ec; --accent-strong:#8dbdf1; --on-accent:#0e1620;
  --warn:#f0a07a; --ok:#7bd88f; } }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--fg); caret-color:var(--accent); accent-color:var(--accent); }
::selection { background:color-mix(in srgb, var(--accent) 28%, transparent); color:inherit; }
:focus-visible { outline:2px solid var(--accent); outline-offset:2px; }
header { display:flex; flex-wrap:wrap; gap:.5rem 1rem; align-items:center; padding:.75rem 1.25rem;
  border-bottom:1px solid var(--line); background:var(--card); }
header h1 { font-size:1.1rem; margin:0; } header h1 span { color:var(--muted); font-weight:400; }
header nav { display:flex; gap:.25rem; }
#status { margin:0 0 0 auto; color:var(--muted); font-size:.85rem; display:flex; align-items:center; gap:.45rem; }
#status::before { content:''; flex:none; width:.5rem; height:.5rem; border-radius:50%; background:var(--ok); }
#status.busy::before { background:var(--muted); }
#status.error, #status.off { color:var(--warn); }
#status.error::before, #status.off::before { background:var(--warn); }
body.offline main { opacity:.5; }
body.offline header nav { visibility:hidden; }
main { display:grid; grid-template-columns: minmax(0,3fr) minmax(0,2fr); gap:1.25rem;
  padding:1.5rem 1.25rem 1.25rem; max-width:1300px; margin:0 auto; transition:opacity .2s var(--ease); }
@media (max-width: 900px) { main { grid-template-columns: 1fr; } }
/* The aside holds the task in progress; on wide screens it stays beside the card being decided. */
@media (min-width: 901px) {
  main { align-items:start; }
  aside { position:sticky; top:1rem; max-height:calc(100dvh - 2rem); overflow-y:auto;
    overscroll-behavior:contain; scrollbar-width:thin; scrollbar-color:var(--muted) transparent; }
  aside .history { max-height:none; overflow:visible; scrollbar-gutter:auto; }
  aside .history .day h3 { top:0; }
}
aside > section:last-child, .work > section:last-child { margin-bottom:0; }
@media (max-width: 600px) {
  header { padding:.75rem 1rem; } main { padding:1rem; }
  #status { order:3; flex-basis:100%; margin:0; }
  header nav { margin-left:auto; }
}
h2 { font-size:1rem; margin:0 0 .5rem; }
h3 { font-size:.9rem; margin:1rem 0 .35rem; }
section { margin-bottom:1.75rem; }
.heading { display:flex; align-items:center; justify-content:space-between; gap:1rem;
  margin:0 0 .5rem; }
.heading h2 { margin:0; font-size:1.1rem; font-weight:700; }
#questions > .hint { margin:0 0 1rem; }
.card { background:var(--card); border:1px solid var(--line); border-radius:8px; padding:1rem;
  margin-bottom:.75rem; }
.card .question { font-size:1rem; font-weight:600; margin:0; text-wrap:pretty; }
.card .reason { margin:.2rem 0 .75rem; }
.card .reason b { color:var(--fg); font-weight:600; }
.node { background:var(--bg); border-radius:6px; padding:.65rem .8rem; margin:.5rem 0; }
.node .text { white-space:pre-wrap; max-width:72ch; }
.node .meta { margin-top:.3rem; }
.analysis { margin:.65rem 0 0; padding-top:.55rem; border-top:1px solid var(--line); max-width:72ch; }
.analysis p { margin:.2rem 0; }
.analysis ol { margin:.2rem 0 .4rem 1.1rem; padding:0; }
.analysis li { margin:.15rem 0; white-space:pre-wrap; }
.analysis .lead { color:var(--fg); font-weight:600; }
/* The reading panel: a tint of the one accent, so the explanation reads as its own region. */
.analysis.reading { margin:.75rem 0 0; padding:.6rem .75rem .65rem; border-top:none; max-width:none;
  border-radius:6px; background:color-mix(in srgb, var(--accent) 7%, var(--card)); font-size:.88rem; }
.analysis.reading p { color:var(--fg); }
.analysis.reading .hint { color:var(--muted); font-size:.82rem; }
.analysis.reading .basis { font-weight:600; margin-top:.45rem; }
.analysis.reading .quoted { list-style:decimal; margin:.3rem 0 .4rem; padding:.3rem .5rem .3rem 1.6rem;
  background:var(--card); border:1px solid var(--line); border-radius:6px; color:var(--muted); }
.analysis.reading .quoted li { margin:.2rem 0; color:var(--muted); }
.analysis.reading .trust { display:flex; align-items:center; gap:.45rem; margin:.45rem 0 0; font-weight:600; }
.analysis.reading .trust .dot { flex:none; width:.5rem; height:.5rem; border-radius:50%; background:var(--muted); }
.analysis.reading .trust .dot.ok { background:var(--ok); }
.meta { color:var(--muted); font-size:.8rem; font-variant-numeric:tabular-nums; }
.row { display:flex; flex-wrap:wrap; align-items:center; gap:.5rem; margin-top:.75rem; }
.row .quiet:last-child { margin-left:auto; }
button, a.button { font:inherit; font-size:.92rem; border:1px solid var(--line); background:var(--card);
  color:var(--fg); border-radius:6px; padding:.35rem .75rem; cursor:pointer; text-decoration:none;
  transition: background-color .12s var(--ease), border-color .12s var(--ease), transform .12s var(--ease); }
button:hover, a.button:hover { border-color:var(--accent); background:color-mix(in srgb, var(--accent) 7%, var(--card)); }
button:active, a.button:active { transform:translateY(1px); background:color-mix(in srgb, var(--accent) 15%, var(--card)); }
button.primary { background:var(--accent); border-color:var(--accent); color:var(--on-accent); font-weight:600; }
button.primary:hover { background:var(--accent-strong); border-color:var(--accent-strong); }
button.primary:active { background:var(--accent-strong); }
button:disabled, button.primary:disabled { opacity:.5; cursor:not-allowed; transform:none; }
button.quiet, a.quiet { border-color:transparent; background:transparent; color:var(--muted); }
button.quiet:hover, a.quiet:hover { color:var(--fg); border-color:transparent; }
button.link { border:none; padding:0; color:var(--accent); background:none; font-size:inherit;
  text-decoration:underline; text-underline-offset:.2em; text-decoration-color:color-mix(in srgb, var(--accent) 40%, transparent); }
button.link:hover { background:none; text-decoration-color:var(--accent); }
button.link:active { transform:none; background:none; }
@media (prefers-reduced-motion: reduce) { * { transition:none !important; } button:active, a.button:active { transform:none; } }
textarea, input, select { font:inherit; width:100%; padding:.45rem .55rem; border:1px solid var(--line);
  border-radius:6px; background:var(--bg); color:var(--fg); }
textarea:focus-visible, input:focus-visible, select:focus-visible { outline-offset:0; border-color:var(--accent); }
textarea { resize:vertical; }
label { display:block; margin:.75rem 0 .25rem; font-size:.85rem; color:var(--muted); }
#draft, #explain { background:var(--card); border:1px solid var(--line); border-radius:8px; padding:1rem; }
#draft fieldset { border:1px solid var(--line); border-radius:6px; margin:.75rem 0 0; padding:.45rem .75rem .65rem; }
#draft fieldset legend { padding:0 .3rem; color:var(--fg); font-size:.85rem; }
#draft fieldset label { margin:.3rem 0; }
#draft .kind-wrap { position:relative; }
#draft .kind-tip { display:none; position:absolute; z-index:2; left:0; right:0; top:calc(100% + .35rem);
  background:var(--card); border:1px solid var(--line); border-radius:6px; padding:.45rem .65rem;
  box-shadow:0 2px 8px rgba(0,0,0,.15); pointer-events:none; }
#draft .kind-wrap:hover .kind-tip, #draft .kind-wrap:focus-within .kind-tip { display:block; }
#draft .kind-tip p { margin:.15rem 0; color:var(--muted); font-size:.8rem; }
#draft .kind-tip p.on { color:var(--fg); }
#draft .kind-tip b { font-weight:600; }
#draft .check { display:flex; align-items:center; gap:.45rem; color:var(--fg); }
#draft input[type=checkbox] { width:auto; padding:0; margin:0; border:initial; }
#draft .cost { margin:.75rem 0 0; padding:.6rem .75rem .65rem; border-radius:6px; font-size:.85rem;
  border:1px solid color-mix(in srgb, var(--warn) 50%, var(--line));
  background:color-mix(in srgb, var(--warn) 8%, var(--card)); }
#draft .cost-title { margin:0 0 .3rem; font-weight:600; color:var(--warn); }
#draft .cost-list { margin:0; padding-left:1.1rem; color:var(--fg); }
#draft .cost-list li { margin:.2rem 0; }
#draft .cost-list li.off { color:var(--muted); }
#draft .check.off { color:var(--muted); }
#draft .clis { margin:.75rem 0 0; }
#draft .clis-title { margin:0; font-weight:600; font-size:.85rem; color:var(--fg); }
#draft .clis-list { list-style:none; margin:.4rem 0 0; padding:0; }
#draft .clis-list li { display:flex; align-items:center; gap:.5rem; padding:.3rem 0;
  border-bottom:1px solid var(--line); font-size:.88rem; }
#draft .clis-list li.group { border-bottom:none; padding:.55rem 0 .1rem; color:var(--muted);
  font-size:.75rem; font-weight:600; }
#draft .clis-list .check { flex:1; min-width:0; margin:0; }
#draft .src { margin:.2rem 0; font-size:.88rem; }
#draft .src.off { color:var(--muted); }
#draft .clis-list code { color:var(--muted); font-size:.82rem; }
#draft .clis-list li > span:first-child { min-width:0; }
#draft .clis-list .state { margin-left:auto; flex:none; white-space:nowrap; color:var(--muted); font-size:.8rem; }
#draft .clis-list .state.in { color:var(--ok); }
#draft .where { color:var(--muted); font-weight:400; }
#draft .tools { max-height:14rem; overflow:auto; margin-top:.35rem; scrollbar-width:thin;
  scrollbar-color:var(--muted) transparent; }
#draft .agent-name { margin:.65rem 0 0; font-weight:600; font-size:.85rem; color:var(--fg); }
#draft .agent-name .count { font-weight:400; color:var(--muted); }
#draft .hint:first-child { margin-top:0; }
.changes { list-style:none; padding:0; margin:.75rem 0; }
.changes li { padding:.35rem .5rem; border-bottom:1px solid var(--line); font-size:.9rem; overflow-wrap:anywhere; }
.changes .before { color:var(--warn); text-decoration:line-through; }
.changes .after { color:var(--ok); }
.fold > summary { display:flex; align-items:center; gap:.55rem; margin:0 0 .5rem; cursor:pointer;
  list-style:none; }
.fold > summary::-webkit-details-marker { display:none; }
.fold > summary::before { content:''; flex:none; width:.4rem; height:.4rem; border-right:1.5px solid var(--muted);
  border-bottom:1.5px solid var(--muted); transform:translateY(-.12rem) rotate(-45deg);
  transition:transform .12s var(--ease); }
.fold[open] > summary::before { transform:translateY(.06rem) rotate(45deg); }
.fold > summary h2 { margin:0; font-size:1.1rem; font-weight:700; }
.fold > summary .meta { margin-left:auto; }
.fold > summary:hover::before { border-color:var(--fg); }
.history { padding:0 .25rem 0 0; margin:0; font-size:.85rem;
  display:flex; flex-direction:column; gap:.85rem;
  max-height:min(36rem, calc(100dvh - 8.5rem)); overflow-y:auto; overscroll-behavior:contain;
  scrollbar-gutter:stable; scrollbar-width:thin; scrollbar-color:var(--muted) transparent; }
.history::-webkit-scrollbar { width:.5rem; }
.history::-webkit-scrollbar-thumb { background:var(--muted); border-radius:.5rem; }
.history::-webkit-scrollbar-thumb:hover { background:var(--fg); }
.history::-webkit-scrollbar-track { background:transparent; }
@media (max-width: 900px) { .history { max-height:24rem; } }
.history .day h3 { position:sticky; top:0; z-index:1; margin:0; padding:.1rem 0 .25rem;
  font-size:.75rem; font-weight:600; color:var(--muted); background:var(--bg); }
.history ol { list-style:none; margin:0; padding:0; }
.history li { padding:.4rem 0 .5rem; border-bottom:1px solid var(--line); }
.history .day li:last-child { border-bottom:none; padding-bottom:0; }
.history .what { display:flex; flex-wrap:wrap; align-items:baseline; gap:.15rem .5rem; }
.history .acts { margin-left:auto; display:flex; align-items:center; gap:.15rem; }
.icon-btn { display:inline-flex; align-items:center; justify-content:center; width:2.2rem;
  height:2.2rem; padding:0; border-radius:6px; flex:none; }
.icon-btn svg { width:1.15rem; height:1.15rem; fill:none; stroke:currentColor; stroke-width:2.2;
  stroke-linecap:round; stroke-linejoin:round; }
#add-insight { position:relative; }
#add-insight .icon-tip { position:absolute; z-index:2; top:calc(100% + .35rem); right:0;
  width:min(18rem, calc(100vw - 2.5rem)); padding:.55rem .7rem; border:1px solid var(--line); border-radius:6px;
  background:var(--card); color:var(--fg); font-size:.8rem; font-weight:400; line-height:1.4; text-align:left;
  white-space:normal; pointer-events:none; box-shadow:0 2px 8px rgba(0,0,0,.15); opacity:0; visibility:hidden;
  transition:opacity .12s var(--ease), visibility .12s var(--ease); }
#add-insight .icon-tip b { display:block; margin-bottom:.2rem; font-weight:600; }
#add-insight:hover, #add-insight:focus-visible { z-index:2; }
#add-insight:hover .icon-tip, #add-insight:focus-visible .icon-tip { opacity:1; visibility:visible; }
.history .icon-btn { display:inline-flex; align-items:center; justify-content:center; width:1.75rem;
  height:1.75rem; padding:0; border:none; border-radius:6px; background:transparent; color:var(--muted); }
.history .icon-btn svg { width:1rem; height:1rem; fill:none; stroke:currentColor; stroke-width:2;
  stroke-linecap:round; stroke-linejoin:round; }
.history .icon-btn:hover { color:var(--fg); background:color-mix(in srgb, var(--fg) 8%, transparent); }
.history .icon-btn:disabled { opacity:.5; }
.history b.kept { color:var(--ok); }
.history b.removed { color:var(--warn); }
.history b.quiet { color:var(--muted); }
.history .why { margin-top:.15rem; color:var(--fg); }
.history .meta { margin-top:.1rem; }
.history code { color:var(--muted); overflow-wrap:anywhere; }
.history .undone, .history .undone .why, .history .undone b { color:var(--muted); text-decoration:line-through; }
.error { color:var(--warn); min-height:1.2em; }
.hint { color:var(--muted); font-size:.85rem; }
footer { padding:0 1.25rem 1.25rem; max-width:1300px; margin:0 auto; }
code { font-size:.85em; }
"""

APP_JS = r"""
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
  // A node handed over by the explorer ("Teach about it"); an id, never text.
  const nodeMatch = /(?:^#|&)n=([A-Za-z0-9_:.%-]+)/.exec(location.hash);
  let picked = '';
  try { picked = nodeMatch ? decodeURIComponent(nodeMatch[1]) : ''; } catch (err) { picked = ''; }
  history.replaceState(null, '', location.pathname);
  const $ = (id) => document.getElementById(id);
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = String(text);
    if (cls) node.className = cls;
    return node;
  };
  const labelFor = (id, text) => { const l = el('label', text); l.htmlFor = id; return l; };
  const HINTS = {
    'CTX-TCH-090': 'That action does not apply to this item in its current state.',
    'CTX-TCH-091': 'The text is empty, too long, unchanged, or looks like a secret or personal data.',
    'CTX-TCH-092': 'Cite turns that exist, or mark it as your own words.',
    'CTX-TCH-093': 'It changed since you looked. The list was refreshed; try again.',
    'CTX-TCH-094': 'Cannot undo: already undone, not undoable, or changed since.',
    'CTX-TCH-096': 'A label can only be raised.',
    'CTX-TCH-097': 'A sealed node accepts only undo and unlink.',
    'CTX-QRY-001': 'That item no longer exists.',
    not_found: 'This page has no valid key. Open the link koku printed, or run koku teach --ui again.',
    'CTX-QRY-002': 'That is not a valid request.',
    'CTX-IPC-001': 'The engine did not answer in time. It is reading sessions or the repo and holds its lock while it does. Wait, then reload this page.',
  };
  let pending = null;   // {draft, base}
  let lastSeq = 0;
  let pendingTotal = null;   // questions still waiting
  let answeredTotal = null;  // decisions still in force

  // One graph. Agent CLIs and any client of the koku MCP retrieve it, manage it, and add to it.
  // The list is which connectors those CLIs can use. Names and status only.
  function agentTools(where) {
    const box = el('div', null, 'clis');
    box.append(el('p', 'Agents on this graph', 'clis-title'));
    box.append(el('p', 'Connected connectors are listed first. Tick one to use it for this insight. This pass reads the sessions you leave ticked. A connector it cannot read yet is named in the result and is not mined.', 'hint'));
    const list = el('div', null, 'tools');
    list.append(el('p', 'Checking the agents…', 'hint'));
    box.append(list);
    api('/api/agent-tools').then((body) => {
      for (const source of body.sources || []) {
        const note = where[source.id];
        if (!note) continue;
        note.textContent = ' — ' + source.where;
        note.parentElement.className = source.found ? 'src' : 'src off';
      }
      list.replaceChildren();
      for (const agent of body.agents || []) renderAgent(list, agent);
    }).catch(() => list.replaceChildren(el('p', 'Could not check the agents.', 'hint')));
    return box;
  }

  function renderAgent(list, agent) {
    const title = el('p', null, 'agent-name');
    title.append(el('span', agent.name + ' '), el('code', agent.command));
    if (agent.installed && (agent.mcp || []).length) {
      title.append(el('span', ' · ' + agent.connected + ' of ' + agent.mcp.length + ' connected', 'count'));
    }
    list.append(title);
    if (!agent.installed) {
      list.append(el('p', 'Not installed.', 'hint'));
      return;
    }
    if (agent.error) list.append(el('p', agent.error, 'hint'));
    if (agent.plugins_listed) {
      const plugins = (agent.plugins || []).join(', ');
      list.append(el('p', plugins ? 'Plugins: ' + plugins : 'Plugins: none installed.', 'hint'));
    }
    const rank = { connected: 0, 'needs sign-in': 1, 'needs approval': 2, disabled: 3, unavailable: 4 };
    const items = [...(agent.mcp || [])].sort((a, b) =>
      (rank[a.status] ?? 9) - (rank[b.status] ?? 9) || a.name.localeCompare(b.name));
    const ready = items.filter((item) => item.status === 'connected');
    const waiting = items.filter((item) => item.status !== 'connected');
    const servers = el('ul', null, 'clis-list');
    const group = (text) => servers.append(el('li', text, 'group'));
    if (ready.length && waiting.length) group('Connected');
    for (const item of ready) servers.append(choiceRow(item));
    if (waiting.length && ready.length) group('Not ready');
    for (const item of waiting) servers.append(statusRow(item));
    if (!items.length && !agent.error) servers.append(el('li', 'No MCP servers reported.'));
    list.append(servers);
  }

  // A connected connector is a choice for this insight. Its value is a mining source when this
  // pass can ask for one; otherwise the tick is remembered and reported, not sent as a source.
  function choiceRow(item) {
    const row = el('li');
    const label = el('label', null, 'check');
    const box = el('input');
    box.type = 'checkbox';
    box.value = item.source || '';
    box.dataset.connector = item.name;
    if (!item.source) box.dataset.unread = '1';
    label.append(box, ' ' + item.name);
    row.append(label, el('span', item.status, 'state in'));
    return row;
  }

  function statusRow(item) {
    const row = el('li');
    row.append(el('span', item.name), el('span', item.status, 'state'));
    return row;
  }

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
  // kind: live (connected), busy, error (an action failed) or off (the server is gone).
  const say = (text, kind) => { const s = $('status'); s.textContent = text; s.className = kind || 'live'; };
  const fail = (err) => say(hint(err), 'error');
  const offline = (text) => {
    say(text, 'off');
    document.body.classList.add('offline');
    document.querySelector('main').inert = true;
  };
  const hint = (err) => HINTS[err.message] || ('Error: ' + err.message);
  const plural = (n, one, many) => n + ' ' + (n === 1 ? one : (many || one + 's'));

  // short: the card shows the note right below its question, so the question points at it
  // instead of quoting it again. The review panel quotes it in full.
  function fill(c, short) {
    const nodes = c.nodes || [];
    const a = nodes.find((n) => n.slot === 'A') || {};
    const b = nodes.find((n) => n.slot === 'B') || {};
    const quote = (n) => '“' + (n.text || '') + '”';
    const values = {
      A: short ? (nodes.length > 1 ? 'note A' : 'this note') : quote(a),
      B: short ? 'note B' : quote(b),
      kind: String(a.kind || 'item').replace(/_/g, ' '),
      n: String(a.n !== undefined ? a.n : (a.evidence || []).length),
      query: '“' + (c.query || '') + '”',
    };
    return String(c.question || '').replace(/\{(A|B|kind|n|query)\}/g, (_, k) => values[k]);
  }

  async function loadCandidates() {
    const body = await api('/api/candidates?limit=5');
    const cards = $('cards');
    cards.replaceChildren();
    const list = body.candidates || [];
    if (!list.length) cards.append(el('p', 'Nothing to ask about right now.', 'hint'));
    for (const c of list) cards.append(card(c));
    const waiting = Object.entries(body.waiting || {}).map(([k, v]) => k.replace(/_/g, ' ') + ' ' + v);
    $('waiting').textContent = waiting.length ? 'Waiting overall: ' + waiting.join(', ') : '';
    pendingTotal = Number.isFinite(body.total) ? body.total : list.length;
    showScore();
    say(list.length ? plural(list.length, 'question') + ' on this topic' : 'Up to date');
  }
  // The button text a person reads, by action. The action name itself is what is stored.
  const ACTION_LABEL = {
    confirm: 'yes, keep it', correct: 'correct it', deactivate: 'not true, hide it',
    annotate: 'add context', skip: 'not sure, ask later', merge: 'merge', keep_both: 'keep both',
  };

  // The inference note under a question: where the words came from, which turns koku read
  // them from, how sure it is, and what each answer does. It is built from the same explain
  // view the person can open, so it never says more than the evidence shows.
  function inferenceNote(node, body) {
    const note = el('div', null, 'analysis reading');
    const parts = body.trust_parts || {};
    const who = (node.origin || parts.origin) === 'quotes_assistant'
      ? 'The words come from the assistant, not from you.'
      : 'The words come from your own message.';
    const how = parts.tier === 'T0' ? 'A pattern rule read them; no model was called.'
      : parts.tier === 'human' ? 'A person has already set this.' : '';
    const read = el('p', null, 'explain');
    read.append(el('span', 'What koku read. ', 'lead'), [who, how].filter(Boolean).join(' '));
    note.append(read);
    const turns = body.evidence || [];
    if (turns.length) {
      note.append(el('p', 'Based on ' + (turns.length === 1 ? 'this turn' : 'these ' + turns.length + ' turns') + ':', 'basis'));
      const ol = el('ol', null, 'quoted');
      for (const e of turns) ol.append(el('li', (e.role || 'turn') + ': ' + (e.text || e.id)));
      note.append(ol);
    }
    const seen = parts.sessions !== undefined ? ' It was seen in ' + plural(parts.sessions, 'session') + '.' : '';
    const trust = el('p', null, 'trust');
    const pct = Math.round(node.trust * 100);
    trust.append(el('span', null, 'dot' + (node.trust >= 0.7 ? ' ok' : '')), 'Trust is ' + pct + '% for now.' + seen);
    note.append(trust);
    note.append(el('p', 'Yes makes it yours and raises trust to 95%. Not true hides it. Add context keeps your words beside it. Discard leaves the memory as it is and hides this question for 14 days.', 'hint'));
    return note;
  }

  function card(c) {
    const box = el('article', null, 'card');
    const nodes = c.nodes || [];
    box.append(el('h3', fill(c, true), 'question'));
    const reason = el('p', 'Asked because: ', 'reason meta');
    reason.append(el('b', String(c.reason).replace(/_/g, ' ')));
    box.append(reason);
    for (const n of nodes) {
      const node = el('div', null, 'node');
      node.append(el('div', n.text, 'text'));
      const meta = el('div', null, 'meta');
      const count = (n.evidence || []).length;
      const pct = typeof n.trust === 'number' ? 'trust ' + Math.round(n.trust * 100) + '%' : '';
      meta.textContent = [nodes.length > 1 && n.slot ? 'note ' + n.slot : '',
        n.kind ? n.kind.replace(/_/g, ' ') : '', n.status, pct,
        count ? plural(count, 'turn') + ' quoted' : '',
        n.valid_from ? 'from ' + n.valid_from : '',
        n.origin === 'quotes_assistant' ? 'quotes the assistant, not you' : '']
        .filter(Boolean).join(' · ') + ' · ';
      const why = el('button', 'show the conversation', 'link');
      why.type = 'button';
      why.addEventListener('click', () => explain(n.id));
      meta.append(why);
      node.append(meta);
      const note = el('div', 'Working out what koku read…', 'analysis hint');
      node.append(note);
      api('/api/explain?id=' + encodeURIComponent(n.id))
        .then((body) => note.replaceWith(inferenceNote(n, body)))
        .catch(() => note.remove());
      box.append(node);
    }
    const row = el('div', null, 'row');
    for (const action of c.actions || []) {
      if (action === 'skip') continue;  // shown once, as Discard, after the answers
      const b = el('button', ACTION_LABEL[action] || action.replace(/_/g, ' '));
      b.type = 'button';
      b.addEventListener('click', () => startDraft(c, action));
      row.append(b);
    }
    if ((c.actions || []).includes('skip')) {
      const discard = el('button', 'discard', 'quiet');
      discard.type = 'button';
      discard.addEventListener('click', () => discardQuestion(c));
      row.append(discard);
    }
    box.append(row);
    return box;
  }

  function startDraft(c, action) {
    const nodes = c.nodes || [];
    const draft = { action };
    if (nodes[0]) draft.node_id = nodes[0].id;
    if (c.query) draft.query = c.query;
    if ((action === 'merge' || action === 'keep_both') && nodes[1]) draft.other_id = nodes[1].id;
    const form = $('draft-form');
    form.replaceChildren();
    form.append(el('p', fill(c), 'hint'));
    if (action === 'correct' && nodes.length > 1) {
      form.append(labelFor('f-node', 'Which one is wrong?'));
      const pick = el('select');
      for (const n of nodes) { const o = el('option', n.slot + ': ' + n.text); o.value = n.id; pick.append(o); }
      pick.id = 'f-node';
      form.append(pick);
    }
    if (action === 'correct' || action === 'add') {
      form.append(labelFor('f-text', 'What is true now (your own words, at most 280 characters)'));
      const text = el('textarea');
      text.id = 'f-text'; text.maxLength = 280; text.rows = 3;
      text.value = action === 'correct' && nodes[0] ? nodes[0].text : '';
      form.append(text);
    }
    if (action === 'add') {
      form.append(labelFor('f-kind', 'Kind'));
      const KIND_HELP = [
        ['decision', 'A choice that was made. "Let\'s go with X."'],
        ['preference', 'A standing instruction. "Always ...", "I prefer ...".'],
        ['domain_fact', 'A fact about the business, not about how you work.'],
        ['correction', 'A correction of the assistant. "No ...", "That\'s wrong."'],
      ];
      const wrap = el('div', null, 'kind-wrap');
      const kind = el('select'); kind.id = 'f-kind';
      kind.setAttribute('aria-describedby', 'f-kind-tip');
      const tip = el('div', null, 'kind-tip');
      tip.id = 'f-kind-tip';
      tip.setAttribute('role', 'tooltip');
      for (const [value, help] of KIND_HELP) {
        const name = value.replace(/_/g, ' ');
        const o = el('option', name); o.value = value; kind.append(o);
        const line = el('p');
        line.dataset.kind = value;
        line.append(el('b', name + '. '), help);
        tip.append(line);
      }
      const markKind = () => {
        for (const line of tip.children) line.className = line.dataset.kind === kind.value ? 'on' : '';
      };
      kind.addEventListener('change', markKind);
      markKind();
      wrap.append(kind, tip);
      form.append(wrap);
      const mine = el('label', null, 'check');
      const toggle = el('input');
      toggle.type = 'checkbox';
      toggle.id = 'f-mine';
      mine.append(toggle, ' Mine with this as the focus');
      form.append(mine);
      const picks = el('fieldset');
      picks.id = 'f-sources';
      picks.hidden = true;
      picks.append(el('legend', 'Sources'));
      picks.append(el('p', 'One graph. Any agent CLI, and any agent connected to the koku MCP, can retrieve it, manage it, and add to it.', 'hint'));
      const sessions = el('label', null, 'check');
      const sessionsBox = el('input');
      sessionsBox.type = 'checkbox';
      sessionsBox.value = 'sessions';
      sessionsBox.checked = true;
      sessions.append(sessionsBox, ' Sessions');
      picks.append(sessions);
      const where = {};
      for (const [value, label] of [
        ['jira', 'Jira'], ['databricks', 'Databricks'],
        ['slack', 'Slack threads'], ['repo', 'Repository'],
      ]) {
        const row = el('p', null, 'src off');
        const note = el('span', ' — checking…', 'where');
        where[value] = note;
        row.append(document.createTextNode(label), note);
        picks.append(row);
      }
      picks.append(agentTools(where));
      const cost = el('div', null, 'cost');
      cost.append(el('p', 'Token cost', 'cost-title'));
      const costList = el('ul', null, 'cost-list');
      costList.append(
        el('li', 'The local rules call no model, so this spends no model tokens.'),
        el('li', 'A remote pass on the same focus (koku pointers run --remote) spends tokens: up to 20,000 a run and 200,000 a day, for public or internal text only.'),
        el('li', 'This pass reads sessions already in the graph and calls no model. A connector that is not connected yet is not read.', 'off'));
      cost.append(costList);
      picks.append(cost);
      form.append(picks);
      toggle.addEventListener('change', () => { picks.hidden = !toggle.checked; });
    }
    if (action === 'relabel') {
      form.append(labelFor('f-label', 'New label (can only be raised)'));
      const label = el('select'); label.id = 'f-label';
      for (const k of ['confidential', 'personal']) { const o = el('option', k); o.value = k; label.append(o); }
      form.append(label);
    }
    form.append(labelFor('f-why', action === 'annotate' ? 'Note (required)' : 'Why (optional)'));
    const why = el('input'); why.id = 'f-why'; why.maxLength = 280;
    form.append(why);
    const preview = el('button', 'Preview the change');
    preview.type = 'button';
    preview.addEventListener('click', () => previewDraft(draft));
    const actions = el('div', null, 'row');
    actions.append(preview);
    form.append(actions);
    pending = null;
    $('approve').disabled = true;
    $('changes').replaceChildren();
    $('draft-error').textContent = '';
    $('draft').hidden = false;
    (document.getElementById('f-text') || why).focus();
  }

  // Deliberation happens in the person's own agent (Claude Code or Cursor), not in koku. The
  // prompt carries only the id: the agent reads the text and evidence through koku's tools,
  // so no memory text is copied to the clipboard here.
  function discussPrompt(id) {
    return 'Discuss the koku insight ' + id + ' with me. Read it with ctx_explain and its ' +
      'evidence with ctx_get. Talk it through with me: what it says, whether it still holds, and ' +
      'what would change it. Do not change memory yourself. If a change is needed, propose it ' +
      'with ctx_teach so I can approve the exact change.';
  }

  function discussBlock(id) {
    const wrap = el('div', null, 'analysis');
    const prompt = discussPrompt(id);
    const copy = el('button', 'copy prompt for my agent', 'link');
    copy.type = 'button';
    copy.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(prompt);
        say('Copied. Paste it into Claude Code or Cursor to discuss this insight.');
      } catch (err) { say('Could not copy here. Select the text below and copy it.'); }
    });
    wrap.append(copy, el('p', prompt, 'hint'));
    return wrap;
  }

  async function discardQuestion(c) {
    // The click is the decision. Discard writes a skip and changes no memory, so it does not
    // go through Approve, which is for a change to what koku remembers.
    const nodes = c.nodes || [];
    const draft = { action: 'skip' };
    if (nodes[0]) draft.node_id = nodes[0].id;
    if (c.query) draft.query = c.query;
    closeDraft();
    try {
      const seen = await api('/api/preview', { draft });
      await api('/api/apply', { draft: { ...draft, base: seen.base } });
      say('Discarded. The memory is unchanged, and this question stays away for 14 days.');
      await refresh();
    } catch (err) { fail(err); }
  }

  function startUndo(entry) {
    const form = $('draft-form');
    form.replaceChildren();
    form.append(el('p', 'Undo ' + entry.action + ' of ' + (entry.targets || []).join(', ') + '.', 'hint'));
    form.append(labelFor('f-why', 'Why (optional)'));
    const why = el('input'); why.id = 'f-why'; why.maxLength = 280;
    form.append(why);
    $('draft').hidden = false;
    previewDraft({ action: 'undo', node_id: entry.id });
  }

  function collect(draft) {
    const out = { ...draft };
    const v = (id) => { const n = document.getElementById(id); return n ? n.value.trim() : ''; };
    if (v('f-node')) out.node_id = v('f-node');
    if (document.getElementById('f-text')) { out.text = v('f-text'); out.human_asserted = true; }
    if (v('f-kind')) out.kind = v('f-kind');
    if (v('f-label')) out.sensitivity = v('f-label');
    if (v('f-why')) out.why = v('f-why');
    return out;
  }

  async function previewDraft(draft) {
    const full = collect(draft);
    $('draft-error').textContent = '';
    try {
      const seen = await api('/api/preview', { draft: full });
      pending = { draft: full, base: seen.base };
      const list = $('changes');
      list.replaceChildren();
      if (seen.why) list.append(el('li', 'why / note: ' + seen.why));
      const changes = seen.changes || [];
      if (!changes.length) list.append(el('li', 'No node changes; this is recorded in the history.'));
      for (const ch of changes) {
        const li = el('li');
        li.append(el('b', ch.node + (ch.field === '*' ? '' : ' · ' + ch.field) + ': '));
        if (ch.field === '*') li.append(el('span', ch.after ? 'new' : 'removed', ch.after ? 'after' : 'before'));
        else if (ch.before === null || ch.before === undefined) li.append(el('span', JSON.stringify(ch.after), 'after'));
        else {
          li.append(el('span', JSON.stringify(ch.before), 'before'));
          li.append(el('span', ' → '));
          li.append(el('span', JSON.stringify(ch.after), 'after'));
        }
        list.append(li);
      }
      const focus = mineRequest();
      if (focus) list.append(el('li', 'After approve, mine with this insight as the focus. ' + focus.note));
      $('approve').disabled = false;
      $('approve').focus();
    } catch (err) {
      $('draft-error').textContent = hint(err);
    }
  }

  function mineRequest() {
    const toggle = document.getElementById('f-mine');
    if (!toggle || !toggle.checked) return null;
    const sources = [];
    const asked = [];
    for (const node of document.querySelectorAll('#f-sources input:checked')) {
      if (node.dataset.unread) { if (node.dataset.connector) asked.push(node.dataset.connector); continue; }
      if (node.value && !sources.includes(node.value)) sources.push(node.value);
    }
    if (!sources.length) {
      const held = asked.length ? ' ' + asked.join(', ') + ' is not read by this pass.' : '';
      return { sources: [], asked, note: 'Tick Sessions, or leave mining off.' + held };
    }
    const extra = asked.length ? ' Also ticked, and not read by this pass: ' + asked.join(', ') + '.' : '';
    return {
      sources,
      asked,
      note: 'No model tokens are spent. The ticked sources scope this insight.' + extra,
    };
  }

  async function approve() {
    if (!pending) return;
    const focus = mineRequest();
    if (focus && !focus.sources.length) {
      $('draft-error').textContent = focus.note;
      return;
    }
    const text = pending.draft.text || '';
    $('approve').disabled = true;
    try {
      const done = await api('/api/apply', { draft: { ...pending.draft, base: pending.base } });
      closeDraft();
      let extra = '';
      if (focus) {
        try {
          const report = await api('/api/mine', { text, sources: focus.sources });
          const found = report.questions ? plural(report.questions, 'new question') + ' to check' : 'no new question';
          const skipped = (report.unavailable || []).length ? ' ' + report.unavailable.join(', ') + ' is not read by this pass yet.' : '';
          const held = (focus.asked || []).length ? ' ' + focus.asked.join(', ') + ' stays listed and is not read.' : '';
          extra = ' Mined the focus: ' + found + '.' + skipped + held + ' No model tokens spent.';
        } catch (err) { extra = ' The insight is saved. Mining failed: ' + hint(err); }
      }
      say('Applied ' + done.action + ' (' + done.tx + ').' + extra);
      await refresh();
    } catch (err) {
      $('draft-error').textContent = hint(err);
      if (err.message === 'CTX-TCH-093') await refresh();
    }
  }

  function closeDraft() { pending = null; $('draft').hidden = true; }

  async function explain(id) {
    try {
      const body = await api('/api/explain?id=' + encodeURIComponent(id));
      const box = $('explain-body');
      box.replaceChildren();
      box.append(el('p', body.text, 'node text'));
      const parts = body.trust_parts || {};
      box.append(el('p', ['trust ' + body.trust, parts.tier ? 'tier ' + parts.tier : '',
        parts.sessions !== undefined ? plural(parts.sessions, 'session') : '', body.status,
        body.sensitivity || ''].filter(Boolean).join(' · '), 'meta'));
      if ((body.chain || []).length > 1) {
        box.append(el('h3', 'Over time'));
        const ol = el('ol');
        for (const c of body.chain) ol.append(el('li', (c.valid_from || '').slice(0, 10) + ' · ' + c.status + ' · ' + c.text));
        box.append(ol);
      }
      if ((body.evidence || []).length) {
        box.append(el('h3', 'Evidence'));
        const ul = el('ul');
        for (const e of body.evidence) ul.append(el('li', (e.role || 'turn') + ': ' + (e.text || e.id)));
        box.append(ul);
      }
      for (const n of body.notes || []) box.append(el('p', 'Note: ' + n.why, 'hint'));
      box.append(discussBlock(body.id || id));
      $('explain').hidden = false;
    } catch (err) { fail(err); }
  }

  function showScore() {
    if (pendingTotal === null || answeredTotal === null) return;
    $('score').textContent = pendingTotal + ' pending · ' + answeredTotal + ' answered';
  }

  // The log stores the action name. History shows the same decision the button offered, in the past.
  const OUTCOME = {
    confirm: ['Kept', 'kept'], correct: ['Corrected', ''], deactivate: ['Hidden', 'removed'],
    annotate: ['Noted', ''], skip: ['Discarded', 'quiet'], add: ['Added', ''],
    merge: ['Merged', ''], keep_both: ['Kept both', 'kept'], reactivate: ['Restored', 'kept'],
    relabel: ['Relabeled', ''], forget: ['Forgotten', 'removed'], undo: ['Undone', ''],
    link: ['Linked', ''],
  };

  function dayOf(iso) {
    const when = new Date(iso);
    if (Number.isNaN(when.getTime())) return { key: iso || '', label: (iso || '').slice(0, 10), time: '' };
    const start = new Date();
    start.setHours(0, 0, 0, 0);
    const day = new Date(when);
    day.setHours(0, 0, 0, 0);
    const diff = Math.round((start - day) / 86400000);
    const sameYear = when.getFullYear() === start.getFullYear();
    const label = diff === 0 ? 'Today' : diff === 1 ? 'Yesterday'
      : when.toLocaleDateString(undefined, sameYear
        ? { day: 'numeric', month: 'short' } : { day: 'numeric', month: 'short', year: 'numeric' });
    return {
      key: day.getFullYear() + '-' + day.getMonth() + '-' + day.getDate(),
      label,
      time: when.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' }),
    };
  }

  function iconButton(label, paths) {
    const button = el('button', null, 'icon-btn');
    button.type = 'button';
    button.setAttribute('aria-label', label);
    button.title = label;
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
    for (const d of paths) {
      const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
      path.setAttribute('d', d);
      svg.append(path);
    }
    button.append(svg);
    return button;
  }

  function pointerOf(entry) {
    const ids = [...(entry.targets || [])];
    if (entry.result_id) ids.push(entry.result_id);
    return ids.find((id) => /^P[TF]-/.test(id)) || '';
  }

  // The insight is already on record. This reads stored sessions with its text as the focus.
  async function mineInsight(id, button) {
    button.disabled = true;
    say('Mining this insight…', 'busy');
    try {
      const node = await api('/api/explain?id=' + encodeURIComponent(id));
      const text = String(node.text || '').trim().slice(0, 280);
      if (!text) { say('This insight has no text to mine.'); return; }
      const report = await api('/api/mine', { text, sources: ['sessions'] });
      await refresh();
      const found = report.questions ? plural(report.questions, 'new question') + ' to check' : 'no new question';
      say('Mined this insight: ' + found + '. Sessions already in the graph were read. No model tokens spent.');
    } catch (err) { fail(err); }
    finally { if (button.isConnected) button.disabled = false; }
  }

  async function loadHistory() {
    const body = await api('/api/log?limit=30');
    answeredTotal = Number.isFinite(body.answered) ? body.answered : 0;
    showScore();
    const box = $('history');
    box.replaceChildren();
    const entries = body.entries || [];
    if (!entries.length) { box.append(el('p', 'Nothing answered yet.', 'hint')); return; }
    let key = '';
    let list = null;
    for (const e of entries) {
      const day = dayOf(e.at);
      if (day.key !== key) {
        key = day.key;
        const block = el('section', null, 'day');
        block.append(el('h3', day.label));
        list = el('ol');
        block.append(list);
        box.append(block);
      }
      const [name, tone] = OUTCOME[e.action] || [String(e.action || '').replace(/_/g, ' '), ''];
      const li = el('li', null, e.undone_by ? 'undone' : '');
      const what = el('div', null, 'what');
      what.append(el('b', name, tone));
      const acts = el('span', null, 'acts');
      const focusId = pointerOf(e);
      if (focusId && !e.undone_by && !e.scrubbed) {
        const mine = iconButton('Mine this', [
          'M18 11a7 7 0 1 1-14 0 7 7 0 0 1 14 0',
          'M16.5 16.5 21 21',
        ]);
        mine.addEventListener('click', () => mineInsight(focusId, mine));
        acts.append(mine);
      }
      if (!e.undone_by && !['forget', 'skip'].includes(e.action) && !e.scrubbed) {
        const undo = iconButton('Undo', [
          'M9 14 4 9l5-5',
          'M4 9h10.5a5.5 5.5 0 0 1 5.5 5.5 5.5 5.5 0 0 1-5.5 5.5H11',
        ]);
        undo.addEventListener('click', () => startUndo(e));
        acts.append(undo);
      }
      if (acts.childElementCount) what.append(acts);
      li.append(what);
      if (e.why) li.append(el('div', e.why, 'why'));
      const meta = el('div', null, 'meta');
      const ids = (e.targets || []).join(', ');
      if (ids) meta.append(el('code', ids), ' · ');
      meta.append(day.time + ' · by ' + e.actor);
      li.append(meta);
      list.append(li);
    }
  }

  async function refresh() {
    try { await Promise.all([loadCandidates(), loadHistory(), loadPicked()]); } catch (err) { fail(err); }
  }

  async function loadPicked() {
    // The node the explorer sent: the same card as a question, with the actions that fit it.
    if (!picked) return;
    const box = $('picked');
    box.replaceChildren();
    try {
      const n = await api('/api/explain?id=' + encodeURIComponent(picked));
      const pointer = /^P[TF]-/.test(n.id);
      const status = n.status || '';
      const actions = pointer
        ? (status === 'active' ? ['correct', 'confirm', 'deactivate', 'relabel', 'annotate']
          : status === 'deactivated' ? ['reactivate', 'annotate'] : ['annotate'])
        : (status === 'active' ? ['confirm', 'deactivate', 'annotate'] : ['reactivate', 'annotate']);
      box.append(el('h2', 'From the explorer'));
      box.append(card({
        reason: 'you picked this node', question: 'What should koku know about {A}?',
        nodes: [{ slot: 'A', id: n.id, text: n.text, kind: n.kind || n.type, status, trust: n.trust,
          valid_from: (n.valid_from || '').slice(0, 10) }],
        actions,
      }));
    } catch (err) { box.append(el('p', hint(err), 'error')); }
  }

  async function watch() {
    // Long-poll the engine's event feed (ids only) and refresh when something changed. First,
    // where the feed is now, so the first event after loading counts too.
    try { lastSeq = (await api('/api/events?after=0&now=1')).next_seq || 0; } catch (err) { /* below */ }
    for (;;) {
      try {
        const body = await api('/api/events?after=' + lastSeq);
        const events = body.events || [];
        if (body.gap || events.length) await refresh();
        lastSeq = body.next_seq || lastSeq;
      } catch (err) {
        offline('Disconnected — the server stopped. Run koku teach --ui again.');
        return;
      }
    }
  }

  // Any edit after Preview invalidates it: Approve applies exactly what was previewed.
  $('draft-form').addEventListener('input', () => {
    if (!pending) return;
    pending = null;
    $('approve').disabled = true;
    $('changes').replaceChildren(el('li', 'Changed since the preview: preview again.'));
  });
  $('approve').addEventListener('click', approve);
  $('cancel').addEventListener('click', closeDraft);
  $('add-insight').addEventListener('click', () => startDraft(
    { reason: 'you added this', actions: ['add'], nodes: [],
      question: 'What should koku know? Write it in your own words, up to 280 characters.' },
    'add'));
  const fold = $('history-fold');
  const foldKey = 'koku-history:' + location.port;
  if (sessionStorage.getItem(foldKey) === 'closed') fold.open = false;
  fold.addEventListener('toggle', () => {
    sessionStorage.setItem(foldKey, fold.open ? 'open' : 'closed');
  });
  $('stop').addEventListener('click', async () => {
    try { await api('/api/quit', {}); } catch (err) { /* already stopped */ }
    offline('Server stopped. You can close this tab.');
  });
  document.addEventListener('keydown', (ev) => { if (ev.key === 'Escape') closeDraft(); });
  openSession().then(() => {
    if (!token) { offline('Missing key: open the link koku printed.'); return; }
    refresh().then(watch);
  });
})();
"""
