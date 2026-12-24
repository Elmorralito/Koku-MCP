"use strict";
/* Koku Intelligent Workspace Flight Deck (zero-CDN, textContent-only, <4 KB gzip). */
(function () {
  const state = {
    token: sessionStorage.getItem("koku_hive_token") || "",
    view: "workspaces",
    wsId: "",
    prjId: "",
    graphMode: "combined",
    eventSeq: 0,
  };

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = String(text);
    return node;
  }

  async function api(method, path, body) {
    const headers = { "X-Hive-Token": state.token };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    const resp = await fetch(path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    return resp.json();
  }

  async function bootstrapAuth() {
    const hash = new URLSearchParams(window.location.hash.replace(/^#/, ""));
    const launchKey = hash.get("t");
    if (launchKey) {
      history.replaceState(null, "", window.location.pathname);
      const res = await fetch("/api/session", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ key: launchKey }),
      });
      if (res.ok) {
        const data = await res.json();
        state.token = data.token || "";
        sessionStorage.setItem("koku_hive_token", state.token);
      }
    }
  }

  async function refreshShell() {
    const [wsData, prjData, tokData, inboxData] = await Promise.all([
      api("GET", "/api/workspaces"),
      api("GET", "/api/projects"),
      api("GET", "/api/metrics/tokens"),
      api("GET", "/api/inbox?project_id=" + encodeURIComponent(state.prjId)),
    ]);

    const wsSel = document.getElementById("ws-select");
    wsSel.replaceChildren();
    for (const w of wsData.workspaces || []) {
      const opt = el("option", "", w.name);
      opt.value = w.vault_id;
      wsSel.appendChild(opt);
    }
    state.wsId = state.wsId || wsData.active_workspace || (wsData.workspaces?.[0]?.vault_id || "");
    wsSel.value = state.wsId;

    const prjSel = document.getElementById("prj-select");
    prjSel.replaceChildren();
    for (const p of prjData.projects || []) {
      const opt = el("option", "", p.name);
      opt.value = p.vault_id;
      prjSel.appendChild(opt);
    }
    state.prjId = state.prjId || (prjData.projects?.[0]?.vault_id || "");
    prjSel.value = state.prjId;

    const pill = document.getElementById("token-pill");
    pill.textContent =
      (tokData.savings_pct || 0) + "% saved · " + Math.round((tokData.hit_rate || 0) * 100) + "% hit";

    const badge = document.getElementById("inbox-badge");
    badge.textContent = String((inboxData.approvals || []).length + (inboxData.candidates || []).length);
  }

  async function renderCockpit(root) {
    if (!state.wsId) {
      root.appendChild(el("div", "card", "No workspace vaults registered yet."));
      return;
    }
    const data = await api("GET", "/api/workspaces/" + encodeURIComponent(state.wsId) + "/cockpit");
    const grid = el("div", "grid");
    for (const p of data.projects || []) {
      const card = el("div", "card");
      card.appendChild(el("h3", "", p.name));
      card.appendChild(
        el("div", "muted", "Ready: " + p.ready_count + " · Blocked: " + p.blocked_count)
      );
      grid.appendChild(card);
    }
    const deps = el("div", "card");
    deps.appendChild(el("h3", "", "Cross-Project Dependencies"));
    for (const d of data.cross_deps || []) {
      deps.appendChild(
        el("div", "muted", d.src_project + ":" + d.src_step + " -> " + d.dst_project + ":" + d.dst_step)
      );
    }
    grid.appendChild(deps);
    root.appendChild(grid);
  }

  async function renderBoard(root) {
    if (!state.prjId) {
      root.appendChild(el("div", "card", "Select a project to view its Orchestration Board."));
      return;
    }
    const board = await api("GET", "/api/orch/" + encodeURIComponent(state.prjId) + "/board");
    const grid = el("div", "grid");
    const readyCard = el("div", "card");
    readyCard.appendChild(el("h3", "", "Ready DAG Frontier"));
    for (const step of board.ready_steps || []) {
      const row = el("div", "row");
      row.appendChild(el("span", "", "[" + step.id + "] " + step.title));
      const copyBtn = el("button", "", "Copy Next-Step Prompt");
      copyBtn.addEventListener("click", () => {
        if (navigator.clipboard) {
          navigator.clipboard.writeText("Work on step " + step.id + ": " + step.title);
        }
      });
      row.appendChild(copyBtn);
      readyCard.appendChild(row);
    }
    grid.appendChild(readyCard);

    const leaseCard = el("div", "card");
    leaseCard.appendChild(el("h3", "", "Active Agent Leases"));
    for (const l of board.active_leases || []) {
      leaseCard.appendChild(el("div", "muted", l.step_id + " held by " + l.agent_id));
    }
    grid.appendChild(leaseCard);
    root.appendChild(grid);
  }

  async function renderGraph(root) {
    const bar = el("div", "row");
    for (const mode of ["project_dag", "second_brain", "combined", "overrides"]) {
      const b = el("button", mode === state.graphMode ? "active" : "", mode);
      b.addEventListener("click", () => {
        state.graphMode = mode;
        render();
      });
      bar.appendChild(b);
    }
    root.appendChild(bar);
    const canvas = document.createElement("canvas");
    canvas.width = 960;
    canvas.height = 420;
    root.appendChild(canvas);
    const data = await api(
      "GET",
      "/api/graph/" + state.graphMode + "?project_id=" + encodeURIComponent(state.prjId)
    );
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const nodes = data.nodes || [];
    const pos = new Map();
    nodes.forEach((n, idx) => {
      const angle = (2 * Math.PI * idx) / Math.max(nodes.length, 1);
      pos.set(n.id, { x: 480 + Math.cos(angle) * 240, y: 210 + Math.sin(angle) * 140 });
    });
    ctx.strokeStyle = "#3a485e";
    for (const e of data.edges || []) {
      const a = pos.get(e.src);
      const b = pos.get(e.dst);
      if (a && b) {
        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.lineTo(b.x, b.y);
        ctx.stroke();
      }
    }
    ctx.font = "12px sans-serif";
    for (const n of nodes) {
      const p = pos.get(n.id);
      if (!p) continue;
      ctx.fillStyle = n.kind === "step" ? "#4cc2ff" : "#3ad29f";
      ctx.beginPath();
      ctx.arc(p.x, p.y, 7, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = "#e7ecf3";
      ctx.fillText(String(n.label || n.id).slice(0, 28), p.x + 10, p.y + 4);
    }
  }

  async function renderInbox(root) {
    const data = await api("GET", "/api/inbox?project_id=" + encodeURIComponent(state.prjId));
    const grid = el("div", "grid");

    const aprCard = el("div", "card");
    aprCard.appendChild(el("h3", "", "Pending Approvals"));
    for (const a of data.approvals || []) {
      const row = el("div", "row");
      row.appendChild(el("span", "", a.approval_id + " (" + a.kind + " by " + a.agent_id + ")"));
      const okBtn = el("button", "", "Approve & Share");
      okBtn.addEventListener("click", async () => {
        await api("POST", "/api/authz/resolve", {
          approval_id: a.approval_id,
          approved: true,
          share_with_hive: true,
        });
        await render();
      });
      row.appendChild(okBtn);
      aprCard.appendChild(row);
    }
    grid.appendChild(aprCard);

    const teachCard = el("div", "card");
    teachCard.appendChild(el("h3", "", "Teach Models Something Specific"));
    const input = el("input", "");
    input.placeholder = "Standing fact or preference (<= 280 chars)";
    const saveBtn = el("button", "", "Learn");
    saveBtn.addEventListener("click", async () => {
      if (!input.value.trim()) return;
      await api("POST", "/api/learn", {
        vault_id: state.prjId || "brain",
        summary: input.value.trim(),
      });
      input.value = "";
      await render();
    });
    const row = el("div", "row");
    row.appendChild(input);
    row.appendChild(saveBtn);
    teachCard.appendChild(row);
    grid.appendChild(teachCard);
    root.appendChild(grid);
  }

  async function renderConnections(root) {
    const [agents, grants, metrics] = await Promise.all([
      api("GET", "/api/agents"),
      api("GET", "/api/authz/grants"),
      api("GET", "/api/metrics/tokens"),
    ]);
    const grid = el("div", "grid");
    const aCard = el("div", "card");
    aCard.appendChild(el("h3", "", "Connected Agents"));
    for (const a of agents.agents || []) {
      aCard.appendChild(el("div", "muted", a.display_name + " (" + a.host_kind + ")"));
    }
    grid.appendChild(aCard);

    const gCard = el("div", "card");
    gCard.appendChild(el("h3", "", "Active Grants"));
    for (const g of (grants.grants || []).filter((x) => x.active)) {
      const row = el("div", "row");
      row.appendChild(el("span", "muted", g.subject_id + " -> " + g.scope_id + ":" + g.capability));
      const rev = el("button", "", "Revoke");
      rev.addEventListener("click", async () => {
        await api("DELETE", "/api/authz/grants/" + encodeURIComponent(g.grant_id));
        await render();
      });
      row.appendChild(rev);
      gCard.appendChild(row);
    }
    grid.appendChild(gCard);

    const mCard = el("div", "card");
    mCard.appendChild(el("h3", "", "Token Economy ROI"));
    mCard.appendChild(
      el(
        "div",
        "muted",
        "Queries: " +
          (metrics.queries || 0) +
          " · Avg tok: " +
          (metrics.avg_tokens || 0) +
          " · Savings: " +
          (metrics.savings_pct || 0) +
          "%"
      )
    );
    grid.appendChild(mCard);
    root.appendChild(grid);
  }

  async function render() {
    await refreshShell();
    const root = document.getElementById("app");
    root.replaceChildren();
    for (const btn of document.querySelectorAll("#nav button")) {
      btn.classList.toggle("active", btn.dataset.view === state.view);
    }
    if (state.view === "workspaces") await renderCockpit(root);
    else if (state.view === "projects") await renderBoard(root);
    else if (state.view === "graph") await renderGraph(root);
    else if (state.view === "inbox") await renderInbox(root);
    else if (state.view === "connections") await renderConnections(root);
  }

  document.addEventListener("DOMContentLoaded", async () => {
    await bootstrapAuth();
    document.querySelectorAll("#nav button").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.view = btn.dataset.view || "workspaces";
        render();
      });
    });
    document.getElementById("ws-select").addEventListener("change", async (ev) => {
      state.wsId = ev.target.value;
      await api("POST", "/api/workspaces/" + encodeURIComponent(state.wsId) + "/activate", {});
      state.prjId = "";
      await render();
    });
    document.getElementById("prj-select").addEventListener("change", async (ev) => {
      state.prjId = ev.target.value;
      await render();
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.target.tagName === "INPUT" || ev.target.tagName === "TEXTAREA") return;
      const map = { "1": "workspaces", "2": "projects", "3": "graph", "4": "inbox", "5": "connections" };
      if (map[ev.key]) {
        state.view = map[ev.key];
        render();
      }
    });
    await render();
  });
})();
