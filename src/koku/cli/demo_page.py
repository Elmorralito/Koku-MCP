"""The agent-demo panel shared by the teaching page and the explorer (ADR-069, ADR-071).

One section, one stylesheet, one script. Stored text is set with ``textContent``.
"""

from __future__ import annotations

from koku.contracts.budgets import REMOTE_DAY_TOKENS, REMOTE_RUN_TOKENS

DEMO_HTML = """<section id="demo" class="demo" aria-labelledby="demo-title">
  <h2 id="demo-title">How an agent uses this</h2>
  <p id="demo-note" class="hint">A read-only turn on your graph. Nothing is stored, and no model is called.</p>
  <fieldset class="picks"><legend>What the agent is doing</legend>
    <label><input type="radio" name="demo-scenario" value="edit"> Before an edit</label>
    <label><input type="radio" name="demo-scenario" value="why" checked> Why it is so</label>
    <label><input type="radio" name="demo-scenario" value="recall"> Before asking again</label>
    <label><input type="radio" name="demo-scenario" value="preferences"> Standing pointers</label>
  </fieldset>
  <div class="ask">
    <label for="demo-subject">What it is working on</label>
    <input id="demo-subject" maxlength="500" placeholder="The question, in your words">
    <div class="row"><button type="button" id="demo-play" class="icon-btn" aria-label="Play this turn" aria-describedby="demo-play-tip"><svg viewBox="0 0 24 24" aria-hidden="true"><polygon points="8 5 19 12 8 19"/></svg><span id="demo-play-tip" class="icon-tip" role="tooltip"><b>Play this turn.</b> Runs the task you picked against this graph, using the subject in the box. You see the call the agent makes, the verdict, and the lines that came back. Nothing is stored, and no model is called. If the verdict is INSUFFICIENT, you can open the connector list and mine this search.</span></button></div>
  </div>
  <p id="demo-error" class="error" role="alert"></p>
  <ol id="demo-turns" class="turns"></ol>
</section>
"""

DEMO_CSS = """
.demo { background:var(--card); border:1px solid var(--line); border-radius:8px; padding:1rem;
  margin-bottom:1rem; }
.demo h2 { margin-top:0; }
.demo .picks { display:flex; flex-direction:column; align-items:flex-start; gap:.3rem; }
.demo .picks label { display:inline-flex; align-items:center; gap:.35rem; margin:0;
  color:var(--fg); font-size:.85rem; }
.demo input[type=radio] { width:auto; padding:0; margin:0; }
.demo .turns { list-style:none; margin:.85rem 0 0; padding:0; display:flex; flex-direction:column; gap:.85rem; }
.demo .turns:empty { display:none; }
.demo .turns > li { border:1px solid var(--line); border-radius:6px; padding:.7rem .85rem;
  animation:demo-in .35s cubic-bezier(.16,1,.3,1); }
.demo .turns > li.graph { display:flex; flex-direction:column; gap:.85rem; padding:.85rem .9rem 1rem;
  background:color-mix(in srgb, var(--accent) 7%, var(--card)); border-color:transparent; }
.demo .turn-head { display:flex; flex-direction:column; gap:.15rem; }
.demo .turn-head .says { margin:0; }
.demo .who { font-weight:600; font-size:.8rem; }
.demo .says { margin:.2rem 0 0; }
.demo .call { margin:.35rem 0 0; font-size:.8rem; color:var(--muted); overflow-wrap:anywhere; }
.demo .call code { color:var(--fg); }
.demo .lines { list-style:none; margin:0; padding:.7rem 0 0; border-top:1px solid var(--line);
  display:flex; flex-direction:column; gap:.55rem; }
.demo .lines li { border:none; background:transparent; animation:none; margin:0; padding:0; border-radius:0; }
.demo .lines .meta { color:var(--muted); font-size:.78rem; font-variant-numeric:tabular-nums; }
.demo .dot { width:.5rem; height:.5rem; border-radius:50%; background:var(--muted); display:inline-block;
  margin-right:.35rem; }
.demo .dot.ok { background:var(--ok); }
.demo .verdict { font-weight:600; }
.demo .verdict.SUFFICIENT, .demo .verdict.LIKELY_SUFFICIENT, .demo .verdict.on { color:var(--ok); }
.demo .verdict.INSUFFICIENT, .demo .verdict.stopped { color:var(--warn); }
.demo .mine-offer { margin:0; display:flex; flex-direction:column; gap:.55rem; }
.demo .mine-open { display:flex; align-items:center; justify-content:center; gap:.45rem; width:100%;
  font-weight:600; color:var(--fg); background:var(--card); border:1px solid var(--line); border-radius:6px;
  padding:.4rem .75rem; }
.demo .mine-open svg { width:1rem; height:1rem; flex:none; fill:none; stroke:currentColor; stroke-width:2;
  stroke-linecap:round; stroke-linejoin:round; }
.demo .mine-open:hover { border-color:var(--accent); background:color-mix(in srgb, var(--accent) 7%, var(--card)); }
.demo .mine-open:active { transform:translateY(1px); }
.demo .cost { margin:0; padding:.6rem .75rem .65rem; border-radius:6px; font-size:.85rem;
  border:1px solid color-mix(in srgb, var(--warn) 50%, var(--line));
  background:color-mix(in srgb, var(--warn) 8%, var(--card)); }
.demo .cost-title { margin:0 0 .3rem; font-weight:600; color:var(--warn); }
.demo .cost-list { margin:0; padding-left:1.1rem; color:var(--fg); }
.demo .cost-list li { margin:.2rem 0; border:none; border-radius:0; padding:0; background:transparent;
  animation:none; }
.demo .mine { margin-top:0; }
.demo .mine > button { margin-top:.6rem; }
.demo .mine .check { display:flex; align-items:center; gap:.45rem; margin:.3rem 0; color:var(--fg); font-size:.88rem; }
.demo .mine input[type=checkbox] { width:auto; padding:0; margin:0; border:initial; }
.demo .mine .src { margin:.2rem 0; font-size:.88rem; }
.demo .mine .src.off { color:var(--muted); }
.demo .mine .where { color:var(--muted); font-weight:400; }
.demo .mine .clis { margin:.75rem 0 0; }
.demo .mine .clis-title { margin:0; font-weight:600; font-size:.85rem; color:var(--fg); }
.demo .mine .tools { max-height:14rem; overflow:auto; margin-top:.45rem; padding:.2rem .7rem .5rem;
  border:1px solid var(--line); border-radius:6px; background:var(--bg); scrollbar-width:thin;
  scrollbar-color:var(--muted) transparent; }
.demo .mine .agent-name { margin:.65rem 0 0; font-weight:600; font-size:.85rem; color:var(--fg); }
.demo .mine .agent-name .count { font-weight:400; color:var(--muted); }
.demo .mine .clis-list { list-style:none; margin:.4rem 0 0; padding:0; }
.demo .mine .clis-list li { display:flex; align-items:center; gap:.5rem; padding:.3rem 0;
  border-bottom:1px solid var(--line); font-size:.88rem; }
.demo .mine .clis-list li.group { border-bottom:none; padding:.55rem 0 .1rem; color:var(--muted);
  font-size:.75rem; font-weight:600; }
.demo .mine .clis-list .check { flex:1; min-width:0; margin:0; }
.demo .mine .clis-list li > span:first-child { min-width:0; }
.demo .mine .clis-list .state { margin-left:auto; flex:none; white-space:nowrap; color:var(--muted); font-size:.8rem; }
.demo .mine .clis-list li.ready { margin-left:-.35rem; margin-right:-.35rem; padding-left:.35rem; padding-right:.35rem;
  border-radius:4px; background:color-mix(in srgb, var(--ok) 10%, transparent);
  border-bottom-color:color-mix(in srgb, var(--ok) 28%, var(--line)); }
.demo .mine .clis-list .state.in { color:var(--ok); }
.demo .mine code { color:var(--muted); font-size:.82rem; }
.demo .mined { margin-top:.6rem; padding:.6rem .75rem .65rem; border:1px solid var(--line); border-radius:6px;
  background:var(--card); }
.demo .mined:empty { margin:0; padding:0; border:0; }
.demo .mined p { margin:.2rem 0; font-size:.88rem; color:var(--fg); }
.demo .mined .mined-lead { display:flex; align-items:center; gap:.45rem; font-weight:600; margin-top:0; }
.demo .mined .mined-icon { width:1rem; height:1rem; flex:none; fill:none; stroke:var(--accent); stroke-width:2;
  stroke-linecap:round; stroke-linejoin:round; }
.demo .mined .mined-line.off { color:var(--muted); }
.demo .icon-btn { display:inline-flex; align-items:center; justify-content:center; width:2.2rem;
  height:2.2rem; padding:0; border-radius:6px; flex:none; position:relative; }
.demo .icon-btn svg { width:1.1rem; height:1.1rem; fill:currentColor; stroke:currentColor; stroke-width:2;
  stroke-linejoin:round; stroke-linecap:round; }
.demo .icon-tip { position:absolute; z-index:2; top:calc(100% + .35rem); left:0; right:auto;
  width:min(18rem, calc(100vw - 2.5rem)); padding:.55rem .7rem; border:1px solid var(--line); border-radius:6px;
  background:var(--card); color:var(--fg); font-size:.8rem; font-weight:400; line-height:1.4; text-align:left;
  white-space:normal; pointer-events:none; box-shadow:0 2px 8px rgba(0,0,0,.15); opacity:0; visibility:hidden;
  transition:opacity .12s ease, visibility .12s ease; }
.demo .icon-tip b { display:block; margin-bottom:.2rem; font-weight:600; }
.demo .icon-btn:hover, .demo .icon-btn:focus-visible { z-index:2; }
.demo .icon-btn:hover .icon-tip, .demo .icon-btn:focus-visible .icon-tip { opacity:1; visibility:visible; }
.demo { container-type:inline-size; }
.demo .error { margin:.5rem 0 0; }
.demo .error:empty { min-height:0; margin:0; }
@container (max-width: 36rem) {
  .demo .mine-open { min-height:2.75rem; }
  .demo .mine .clis-list li { min-height:2.75rem; }
}
@container (min-width: 34rem) {
  .demo .picks { flex-direction:row; flex-wrap:wrap; gap:.35rem 1.1rem; }
  .demo .ask { display:grid; grid-template-columns:minmax(0,1fr) auto; column-gap:.5rem; align-items:end; }
  .demo .ask label { grid-column:1 / -1; }
  .demo .ask .row { margin-top:0; }
  .demo .icon-tip { left:auto; right:0; }
}
@keyframes demo-in { from { opacity:0; transform:translateY(6px); } to { opacity:1; transform:none; } }
@media (prefers-reduced-motion: reduce) {
  .demo .turns li { animation:none; }
  .demo .icon-tip { transition:none; }
  .demo .mine-open:active { transform:none; }
}
"""

DEMO_JS = r"""
'use strict';
(() => {
  const root = document.getElementById('demo');
  if (!root) return;
  const $ = (id) => document.getElementById(id);
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = String(text);
    if (cls) node.className = cls;
    return node;
  };
  const NOTES = {
    edit: 'An agent calls ctx_context_for with the path before it edits.',
    why: 'An agent calls ctx_search with intent why, and reads the verdict first.',
    recall: 'An agent calls ctx_recall first. This demo uses that ranking and does not add a teaching question when nothing matches.',
    preferences: 'An agent calls ctx_pointers at the start of a task. A pointer is a lead, not a rule.',
  };
  const PLACES = {
    edit: 'A path the agent is about to edit, such as src/app.py',
    why: 'The question, in your words',
    recall: 'What the agent is about to ask you',
    preferences: 'A topic, or leave this empty for every current pointer',
  };
  const HINTS = {
    'CTX-QRY-002': 'Name what the agent is working on. Standing pointers can stay empty.',
    'CTX-IPC-001': 'The engine did not answer in time. Wait, then play the turn again.',
    not_found: 'This page has no valid key. Open the link koku printed.',
  };
  const scenario = () => (root.querySelector('input[name=demo-scenario]:checked') || {}).value || 'why';
  const showNote = () => {
    $('demo-note').textContent = NOTES[scenario()];
    $('demo-subject').placeholder = PLACES[scenario()];
  };
  root.querySelectorAll('input[name=demo-scenario]').forEach((input) => {
    input.addEventListener('change', showNote);
  });
  showNote();

  function render(turn) {
    const item = el('li', null, turn.who);
    const who = el('div', turn.who === 'graph' ? 'Graph' : 'Agent', 'who');
    if (turn.who === 'graph') {
      const head = el('div', null, 'turn-head');
      const verdict = el('p', null, 'says');
      const mark = el('span', turn.says, 'verdict ' + (turn.says === 'on record' ? 'on' : turn.says));
      verdict.append(mark);
      head.append(who, verdict);
      item.append(head);
      if (turn.says === 'INSUFFICIENT') item.append(mineOffer());
    } else {
      item.append(who, el('p', turn.says, 'says'));
    }
    if (turn.tool) {
      const call = el('p', null, 'call');
      call.append(el('code', turn.tool + ' '), JSON.stringify(turn.args || {}));
      item.append(call);
    }
    const lines = turn.lines || [];
    if (lines.length) {
      const list = el('ul', null, 'lines');
      for (const line of lines) {
        const row = el('li');
        const meta = el('div', null, 'meta');
        const dot = el('span', null, 'dot' + (line.trust >= 0.7 ? ' ok' : ''));
        meta.append(dot);
        const bits = [line.id, line.kind, line.status].filter(Boolean);
        if (typeof line.trust === 'number') bits.push('trust ' + Math.round(line.trust * 100) + '%');
        meta.append(bits.join(' · ') || 'evidence');
        row.append(meta, el('div', line.text, 'says'));
        list.append(row);
      }
      item.append(list);
    }
    return item;
  }

  let toolsPromise = null;
  function agentTools() {
    if (!toolsPromise) {
      const token = sessionStorage.getItem('koku-key:' + location.port) || '';
      toolsPromise = fetch('/api/agent-tools', {
        headers: { 'X-Koku-Token': token }, cache: 'no-store',
      }).then((res) => res.ok ? res.json() : { agents: [] }).catch(() => ({ agents: [] }));
    }
    return toolsPromise;
  }

  const GLASS = ['M18 11a7 7 0 1 1-14 0 7 7 0 0 1 14 0', 'M16.5 16.5 21 21'];
  const CLOSE = ['M6 6 18 18', 'M18 6 6 18'];
  function drawn(paths) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
    for (const d of paths) {
      const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
      path.setAttribute('d', d);
      svg.append(path);
    }
    return svg;
  }

  const SOURCE_NAMES = { sessions: 'Sessions', jira: 'Jira', databricks: 'Databricks', slack: 'Slack threads', repo: 'Repository' };
  const sourceName = (key) => SOURCE_NAMES[key] || key;
  // Up to three names, then a count, so a long list of named connectors stays one line.
  const listNames = (names) => names.length <= 3
    ? names.join(', ')
    : names.slice(0, 3).join(', ') + ' and ' + (names.length - 3) + ' more';

  let mineNotes = 0;
  // Closed until the person asks to mine. The list loads on the first open.
  function mineOffer() {
    const wrap = el('div', null, 'mine-offer');
    const open = el('button', null, 'mine-open');
    open.type = 'button';
    open.setAttribute('aria-expanded', 'false');
    const noteId = 'mine-cost-' + (++mineNotes);
    open.setAttribute('aria-describedby', noteId);
    let glyph = drawn(GLASS);
    const label = el('span', 'Choose what to mine');
    open.append(glyph, label);
    const cost = el('div', null, 'cost');
    cost.id = noteId;
    cost.setAttribute('role', 'note');
    cost.append(el('p', 'Token cost', 'cost-title'));
    const lines = el('ul', null, 'cost-list');
    lines.append(
      el('li', 'This pass spends no model tokens. It reads the sessions you leave ticked and can add questions to check.'),
      el('li', 'A remote pass on the same focus (koku pointers run --remote) is what spends tokens: up to __REMOTE_RUN__ a run and __REMOTE_DAY__ a day, for public or internal text only.'),
    );
    cost.append(lines);
    const panel = el('div', null, 'mine');
    panel.hidden = true;
    let built = false;
    open.addEventListener('click', () => {
      if (!built) { built = true; fillMine(panel); }
      panel.hidden = !panel.hidden;
      const openNow = !panel.hidden;
      open.setAttribute('aria-expanded', String(openNow));
      label.textContent = openNow ? 'Close' : 'Choose what to mine';
      const next = drawn(openNow ? CLOSE : GLASS);
      glyph.replaceWith(next);
      glyph = next;
    });
    wrap.append(open, cost, panel);
    return wrap;
  }

  function fillMine(box) {
    const sessions = el('label', null, 'check');
    const sessionsBox = el('input');
    sessionsBox.type = 'checkbox';
    sessionsBox.value = 'sessions';
    sessionsBox.checked = true;
    sessions.append(sessionsBox, ' Sessions');
    box.append(sessions);
    const where = {};
    for (const [value, label] of [
      ['jira', 'Jira'], ['databricks', 'Databricks'],
      ['slack', 'Slack threads'], ['repo', 'Repository'],
    ]) {
      const row = el('p', null, 'src off');
      const note = el('span', ' — checking…', 'where');
      where[value] = note;
      row.append(document.createTextNode(label), note);
      box.append(row);
    }
    box.append(connectorList(where));
    const button = el('button', 'Mine this search');
    button.type = 'button';
    button.addEventListener('click', () => mineSearch(button, box));
    box.append(button);
    // Present before the first result, so a screen reader announces each new one.
    const result = el('div', null, 'mined');
    result.setAttribute('role', 'status');
    box.append(result);
  }

  // The same list as adding an insight: connected connectors first, each one a tick.
  function connectorList(where) {
    const box = el('div', null, 'clis');
    box.append(el('p', 'Agents on this graph', 'clis-title'));
    box.append(el('p', 'Connected connectors are listed first. Tick one to use it for this search. This pass reads the sessions you leave ticked. A connector it cannot read yet is named in the result and is not mined.', 'hint'));
    const list = el('div', null, 'tools');
    list.append(el('p', 'Checking the agents…', 'hint'));
    box.append(list);
    agentTools().then((body) => {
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

  function choiceRow(item) {
    const row = el('li', null, 'ready');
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

  // The play is read-only. This pass reads the ticked sources with the search as the focus.
  async function mineSearch(button, box) {
    const error = $('demo-error');
    error.textContent = '';
    const text = $('demo-subject').value.trim().slice(0, 280);
    if (!text) {
      error.textContent = 'Name what to mine. The search box is empty.';
      $('demo-subject').focus();
      return;
    }
    const sources = [];
    const asked = [];
    for (const node of box.querySelectorAll('input:checked')) {
      if (node.dataset.unread) { if (node.dataset.connector) asked.push(node.dataset.connector); continue; }
      if (node.value && !sources.includes(node.value)) sources.push(node.value);
    }
    if (!sources.length) {
      const held = asked.length ? ' ' + asked.join(', ') + ' is not read by this pass.' : '';
      error.textContent = 'Tick Sessions, or a connector this pass can read.' + held;
      return;
    }
    button.disabled = true;
    const label = button.textContent;
    button.textContent = 'Mining…';
    try {
      const token = sessionStorage.getItem('koku-key:' + location.port) || '';
      const res = await fetch('/api/mine', {
        method: 'POST',
        headers: { 'X-Koku-Token': token, 'Content-Type': 'application/json' },
        cache: 'no-store',
        body: JSON.stringify({ text, sources }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || String(res.status));
      const n = Number(data.questions) || 0;
      const episodes = Number(data.episodes) || 0;
      const unavailable = (data.unavailable || []).map(sourceName);
      const readNow = sources.filter((key) => !(data.unavailable || []).includes(key)).map(sourceName);
      const lead = n
        ? n + (n === 1 ? ' new question is' : ' new questions are') + ' ready to check on the teaching page.'
        : episodes
          ? 'Read ' + episodes + (episodes === 1 ? ' matching part' : ' matching parts') + ' of your sessions. None made a new question.'
          : 'No session matched this search, so there was nothing to read.';
      const note = box.querySelector('.mined') || el('div', null, 'mined');
      if (!note.isConnected) box.append(note);
      const head = el('p', null, 'mined-lead');
      const icon = drawn(GLASS);
      icon.setAttribute('class', 'mined-icon');
      head.append(icon, el('span', lead));
      const lines = [head];
      if (readNow.length) {
        const verb = episodes ? 'Read: ' : 'Searched, no match: ';
        lines.push(el('p', verb + readNow.join(', ') + '.', 'mined-line'));
      }
      if (data.thin) lines.push(el('p', 'The search has very few words, so it matches little. Add a few more words to find more.', 'mined-line off'));
      if (unavailable.length) lines.push(el('p', 'Not read by this pass: ' + listNames(unavailable) + '.', 'mined-line off'));
      if (asked.length) lines.push(el('p', 'Ticked, not read by this pass: ' + listNames(asked) + '.', 'mined-line off'));
      lines.push(el('p', 'No model tokens spent.', 'mined-line off'));
      note.replaceChildren(...lines);
    } catch (err) {
      error.textContent = HINTS[err.message] || err.message;
    } finally {
      button.disabled = false;
      button.textContent = label;
    }
  }

  async function play() {
    const error = $('demo-error');
    const list = $('demo-turns');
    const button = $('demo-play');
    error.textContent = '';
    list.replaceChildren();
    button.disabled = true;
    try {
      const token = sessionStorage.getItem('koku-key:' + location.port) || '';
      const res = await fetch('/api/demo', {
        method: 'POST',
        headers: { 'X-Koku-Token': token, 'Content-Type': 'application/json' },
        cache: 'no-store',
        body: JSON.stringify({ scenario: scenario(), subject: $('demo-subject').value }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || String(res.status));
      const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
      for (const turn of data.turns || []) {
        list.append(render(turn));
        list.lastElementChild.scrollIntoView({ block: 'nearest' });
        if (!reduce) await new Promise((done) => setTimeout(done, 420));
      }
    } catch (err) {
      error.textContent = HINTS[err.message] || err.message;
    } finally {
      button.disabled = false;
    }
  }
  $('demo-play').addEventListener('click', play);
  $('demo-subject').addEventListener('keydown', (ev) => { if (ev.key === 'Enter') play(); });
})();
"""
DEMO_JS = DEMO_JS.replace("__REMOTE_RUN__", f"{REMOTE_RUN_TOKENS:,}").replace(
    "__REMOTE_DAY__", f"{REMOTE_DAY_TOKENS:,}"
)
