(() => {
  "use strict";

  const state = {
    token: "",
    route: "projects",
    projects: [],
    inbox: [],
    metrics: { tokens_delivered: 0, dedup_saved: 0, cutoff_saved: 0, est_source_avoided: 0 },
  };

  const escapeHtml = (value) =>
    String(value ?? "").replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    }[ch]));

  async function initSession() {
    const hash = window.location.hash || "";
    const match = /t=([^&]+)/.exec(hash);
    if (!match) return;
    history.replaceState(null, "", window.location.pathname);
    const res = await fetch("/api/session", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ launch_key: decodeURIComponent(match[1]) }),
    });
    if (res.ok) {
      const data = await res.json();
      state.token = data.session_token || "";
    }
  }

  async function api(path, opts = {}) {
    const headers = { ...(opts.headers || {}), "X-Koku-Token": state.token };
    const res = await fetch(path, { ...opts, headers });
    return res.ok ? res.json() : null;
  }

  async function refresh() {
    if (!state.token) return;
    const [prj, inb, met] = await Promise.all([
      api("/api/projects"),
      api("/api/inbox"),
      api("/api/metrics/tokens"),
    ]);
    if (prj) state.projects = prj.projects || [];
    if (inb) state.inbox = inb.items || [];
    if (met) state.metrics = met;
    const saved = (state.metrics.dedup_saved || 0) + (state.metrics.cutoff_saved || 0);
    const pill = document.getElementById("roi-pill");
    if (pill) pill.textContent = `Saved ${saved} tok · Avoided ${state.metrics.est_source_avoided || 0}`;
    render();
  }

  function renderGraph() {
    const app = document.getElementById("app");
    app.innerHTML = `<div class="card"><h2>Unified Knowledge &amp; Project Graph</h2><canvas id="graph-canvas" width="960" height="360"></canvas></div>`;
    const canvas = document.getElementById("graph-canvas");
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    const nodes = [
      { x: 240, y: 180, r: 18, c: "#8b5cf6", label: "Global Brain" },
      { x: 480, y: 180, r: 22, c: "#f59e0b", label: "Project Vault" },
      { x: 720, y: 120, r: 14, c: "#10b981", label: "Ready Step" },
      { x: 720, y: 240, r: 14, c: "#9c8368", label: "External Ref" },
    ];
    ctx.strokeStyle = "#262730";
    ctx.lineWidth = 2;
    [[0, 1], [1, 2], [1, 3]].forEach(([a, b]) => {
      ctx.beginPath();
      ctx.moveTo(nodes[a].x, nodes[a].y);
      ctx.lineTo(nodes[b].x, nodes[b].y);
      ctx.stroke();
    });
    nodes.forEach((n) => {
      ctx.fillStyle = n.c;
      ctx.beginPath();
      ctx.arc(n.x, n.y, n.r, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = "#f5f2eb";
      ctx.font = "12px sans-serif";
      ctx.fillText(n.label, n.x - 32, n.y + n.r + 16);
    });
  }

  function render() {
    const app = document.getElementById("app");
    document.querySelectorAll(".nav-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.route === state.route);
    });
    if (state.route === "graph") {
      renderGraph();
      return;
    }
    if (state.route === "inbox") {
      app.innerHTML = `
        <div class="grid">
          <div class="card">
            <h2>Teach Models Something Specific</h2>
            <input id="learn-summary" maxlength="280" placeholder="Rule or shorthand (<=280 chars)" />
            <textarea id="learn-detail" rows="3" placeholder="Optional detail (<=2000 chars)"></textarea>
            <button type="button" class="btn" id="learn-submit">Save Rule</button>
          </div>
          <div class="card">
            <h2>Pending Inbox (${state.inbox.length})</h2>
            <div class="muted">${state.inbox.length ? state.inbox.map((i) => escapeHtml(i.title || i.id)).join("<br/>") : "All caught up."}</div>
          </div>
        </div>`;
      const btn = document.getElementById("learn-submit");
      if (btn) {
        btn.addEventListener("click", async () => {
          const summary = document.getElementById("learn-summary").value;
          const detail = document.getElementById("learn-detail").value;
          await api("/api/learn", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ summary, detail }),
          });
          await refresh();
        });
      }
      return;
    }
    if (state.route === "connections") {
      app.innerHTML = `
        <div class="grid">
          <div class="card"><h2>Token Economy ROI</h2><p class="muted">Delivered: ${state.metrics.tokens_delivered} · Dedup saved: ${state.metrics.dedup_saved} · Cutoff saved: ${state.metrics.cutoff_saved}</p></div>
          <div class="card"><h2>Local Hive Hosts</h2><p class="muted">Claude Code · Cursor · Gemini CLI · Antigravity · Copilot</p></div>
        </div>`;
      return;
    }
    app.innerHTML = `
      <div class="grid">
        <div class="card"><h2>Projects (${state.projects.length})</h2><p class="muted">${state.projects.length ? state.projects.map((p) => escapeHtml(p.name)).join(", ") : "Open a project vault to view stages and ready steps."}</p></div>
        <div class="card"><h2>Hive Mind Ready</h2><p class="muted">Zero-duplication 3-tier recall active.</p></div>
      </div>`;
  }

  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.route = btn.dataset.route;
      render();
    });
  });

  window.addEventListener("keydown", (e) => {
    const map = { "1": "projects", "2": "graph", "3": "inbox", "4": "connections" };
    if (map[e.key] && document.activeElement?.tagName !== "INPUT" && document.activeElement?.tagName !== "TEXTAREA") {
      state.route = map[e.key];
      render();
    }
  });

  initSession().then(refresh).then(render);
})();
