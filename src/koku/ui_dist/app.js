"use strict";
/* Koku Flight Deck (zero-CDN, textContent-only, CSP-safe). */
(function () {
  const state = {
    token: sessionStorage.getItem("koku_hive_token") || "",
    view: "workspaces",
    wsId: "",
    prjId: "",
    environments: [],
    projects: [],
    graphMode: "combined",
    envGraphProj: "overview",
    envGraphKey: "",
    recallQuery: "",
    pointerKind: "",
    authError: false,
  };

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = String(text);
    return node;
  }

  function showBanner(msg, kind) {
    const b = document.getElementById("banner");
    if (!msg) {
      b.className = "banner hidden";
      b.textContent = "";
      return;
    }
    b.className = "banner " + (kind || "");
    b.textContent = msg;
  }

  async function api(method, path, body) {
    const headers = { "X-Hive-Token": state.token };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    const resp = await fetch(path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    let data = {};
    try {
      data = await resp.json();
    } catch (_err) {
      data = { error: "HTTP " + resp.status };
    }
    if (resp.status === 401) {
      state.authError = true;
      showBanner(
        "Session expired or missing launch key. Run `koku deck` in your terminal to open a fresh URL.",
        "error"
      );
      throw new Error(data.error || "CTX-UI-AUTH");
    }
    if (!resp.ok) {
      throw new Error(data.error || "HTTP " + resp.status);
    }
    return data;
  }

  function isEnvId(id) {
    return state.environments.some((e) => e.env_id === id);
  }

  function currentEnv() {
    return state.environments.find((e) => e.env_id === state.prjId) || null;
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
        state.authError = false;
        showBanner("", "");
      } else {
        state.authError = true;
        showBanner(
          "Launch key was already used or expired. Run `koku deck` in your terminal for a new URL.",
          "error"
        );
      }
    }
  }

  async function refreshShell() {
    const [envData, wsData, prjData, tokData] = await Promise.all([
      api("GET", "/api/environments"),
      api("GET", "/api/workspaces"),
      api("GET", "/api/projects"),
      api("GET", "/api/metrics/tokens"),
    ]);

    state.environments = envData.environments || [];
    state.projects = prjData.projects || [];

    const wsSel = document.getElementById("ws-select");
    wsSel.replaceChildren();
    const workspaces = wsData.workspaces || [];
    if (workspaces.length === 0) {
      wsSel.classList.add("hidden");
    } else {
      wsSel.classList.remove("hidden");
      for (const w of workspaces) {
        const opt = el("option", "", w.name);
        opt.value = w.vault_id;
        wsSel.appendChild(opt);
      }
      state.wsId = state.wsId || wsData.active_workspace || workspaces[0].vault_id;
      wsSel.value = state.wsId;
    }

    const prjSel = document.getElementById("prj-select");
    prjSel.replaceChildren();
    for (const e of state.environments) {
      const opt = el("option", "", e.name + " (" + e.statements + " stmts)");
      opt.value = e.env_id;
      prjSel.appendChild(opt);
    }
    for (const p of state.projects) {
      const opt = el("option", "", "[vault] " + p.name);
      opt.value = p.vault_id;
      prjSel.appendChild(opt);
    }
    const allIds = [
      ...state.environments.map((e) => e.env_id),
      ...state.projects.map((p) => p.vault_id),
    ];
    if (!state.prjId || !allIds.includes(state.prjId)) {
      state.prjId = allIds[0] || "";
    }
    prjSel.value = state.prjId;

    const inboxData = await api(
      "GET",
      "/api/inbox?project_id=" + encodeURIComponent(state.prjId)
    );
    const pill = document.getElementById("token-pill");
    pill.textContent =
      (tokData.savings_pct || 0) + "% saved · " + Math.round((tokData.hit_rate || 0) * 100) + "% hit";

    const badge = document.getElementById("inbox-badge");
    badge.textContent = String(
      (inboxData.approvals || []).length + (inboxData.candidates || []).length
    );
  }

  async function renderCockpit(root) {
    const grid = el("div", "grid");

    if (state.environments.length > 0) {
      for (const e of state.environments) {
        const card = el("div", e.env_id === state.prjId ? "card selected" : "card");
        const title = el("h3", "", e.name);
        if (e.pending_teach > 0) {
          title.appendChild(el("span", "tag warn", e.pending_teach + " teach ready"));
        }
        card.appendChild(title);
        card.appendChild(el("div", "mono", e.root));
        const stats = el("div", "stats");
        stats.appendChild(el("span", "tag", e.files + " files"));
        stats.appendChild(el("span", "tag", e.statements + " statements"));
        stats.appendChild(el("span", "tag", e.sessions + " sessions"));
        stats.appendChild(el("span", "tag", e.pointers + " pointers"));
        card.appendChild(stats);
        card.appendChild(
          el("div", "muted", "Sources: " + ((e.enabled_sources || []).join(", ") || "none"))
        );
        const actions = el("div", "row");
        const openMem = el("button", "primary", "Memory & Recall");
        openMem.addEventListener("click", () => {
          state.prjId = e.env_id;
          state.view = "memory";
          render();
        });
        const openInbox = el("button", "", "Teach (" + e.pending_teach + ")");
        openInbox.addEventListener("click", () => {
          state.prjId = e.env_id;
          state.view = "inbox";
          render();
        });
        actions.appendChild(openMem);
        actions.appendChild(openInbox);
        card.appendChild(actions);
        grid.appendChild(card);
      }
    }

    if (state.wsId) {
      const data = await api("GET", "/api/workspaces/" + encodeURIComponent(state.wsId) + "/cockpit");
      for (const p of data.projects || []) {
        const card = el("div", "card");
        card.appendChild(el("h3", "", p.name));
        card.appendChild(
          el("div", "muted", "Ready: " + p.ready_count + " · Blocked: " + p.blocked_count)
        );
        grid.appendChild(card);
      }
      if ((data.cross_deps || []).length > 0) {
        const deps = el("div", "card");
        deps.appendChild(el("h3", "", "Cross-Project Dependencies"));
        for (const d of data.cross_deps) {
          deps.appendChild(
            el("div", "muted", d.src_project + ":" + d.src_step + " -> " + d.dst_project + ":" + d.dst_step)
          );
        }
        grid.appendChild(deps);
      }
    }

    if (grid.childElementCount === 0) {
      root.appendChild(
        el("div", "card", "No environments registered yet. Run `koku up /path/to/repo` in your terminal.")
      );
      return;
    }
    root.appendChild(grid);
  }

  async function renderMemory(root) {
    const env = currentEnv();
    if (!env) {
      root.appendChild(el("div", "card", "Select a registered environment from the top bar to search memory."));
      return;
    }

    const searchCard = el("div", "card");
    searchCard.appendChild(el("h3", "", "Recall Memory — " + env.name));
    const formRow = el("div", "row");
    const qInput = el("input", "");
    qInput.placeholder = "Ask what you decided, fixed, or preferred...";
    qInput.value = state.recallQuery;
    const goBtn = el("button", "primary", "Search");
    const resultsBox = el("div", "");

    async function doSearch() {
      state.recallQuery = qInput.value.trim();
      resultsBox.replaceChildren();
      if (!state.recallQuery) return;
      resultsBox.appendChild(el("div", "muted", "Searching..."));
      try {
        const data = await api(
          "GET",
          "/api/env/" + encodeURIComponent(env.env_id) + "/recall?q=" + encodeURIComponent(state.recallQuery)
        );
        resultsBox.replaceChildren();
        const verdict = (data.sufficiency && data.sufficiency.verdict) || data.verdict || "";
        if (verdict) {
          resultsBox.appendChild(
            el("div", "muted", "Verdict: " + verdict + " · " + (data.nodes || []).length + " results")
          );
        }
        const nodes = data.nodes || [];
        if (nodes.length === 0) {
          resultsBox.appendChild(el("div", "muted", "No matching memory nodes found."));
        }
        for (const n of nodes) {
          const item = el("div", "item");
          const meta = el("div", "row");
          meta.appendChild(el("span", "tag", n.kind || "node"));
          if (n.source) meta.appendChild(el("span", "muted", n.source));
          if (n.id) meta.appendChild(el("span", "mono", n.id));
          item.appendChild(meta);
          item.appendChild(el("div", "text-block", n.text || n.summary || ""));
          resultsBox.appendChild(item);
        }
      } catch (err) {
        resultsBox.replaceChildren();
        if (err.message === "CTX-MEM-101") {
          resultsBox.appendChild(
            el("div", "muted", "No memory sources enabled for this environment yet.")
          );
        } else {
          showBanner("Recall failed: " + err.message, "error");
        }
      }
    }

    goBtn.addEventListener("click", doSearch);
    qInput.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") doSearch();
    });
    formRow.appendChild(qInput);
    formRow.appendChild(goBtn);
    searchCard.appendChild(formRow);
    searchCard.appendChild(resultsBox);
    root.appendChild(searchCard);
    if (state.recallQuery) await doSearch();

    const ptrCard = el("div", "card");
    ptrCard.appendChild(el("h3", "", "Extracted Pointers (" + env.pointers + ")"));
    const filterRow = el("div", "row");
    for (const k of ["", "decision", "preference", "correction", "open_thread", "who_decided"]) {
      const b = el("button", k === state.pointerKind ? "active" : "", k || "all");
      b.addEventListener("click", () => {
        state.pointerKind = k;
        render();
      });
      filterRow.appendChild(b);
    }
    ptrCard.appendChild(filterRow);

    const ptrData = await api(
      "GET",
      "/api/env/" + encodeURIComponent(env.env_id) + "/pointers?kind=" + encodeURIComponent(state.pointerKind)
    );
    const pNodes = ptrData.nodes || [];
    if (pNodes.length === 0) {
      ptrCard.appendChild(el("div", "muted", "No pointers found for this filter."));
    }
    for (const p of pNodes.slice(0, 40)) {
      const item = el("div", "item");
      const meta = el("div", "row");
      meta.appendChild(el("span", "tag", p.kind || "pointer"));
      if (p.id) meta.appendChild(el("span", "mono", p.id));
      item.appendChild(meta);
      item.appendChild(el("div", "text-block", p.text || ""));
      ptrCard.appendChild(item);
    }
    root.appendChild(ptrCard);
  }

  async function renderBoard(root) {
    if (!state.prjId || isEnvId(state.prjId)) {
      root.appendChild(
        el(
          "div",
          "card",
          "Orchestration Board applies to multi-agent project vaults (use Cockpit or Memory for registered repositories)."
        )
      );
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
          showBanner("Copied prompt for " + step.id, "ok");
        }
      });
      row.appendChild(copyBtn);
      readyCard.appendChild(row);
    }
    if ((board.ready_steps || []).length === 0) {
      readyCard.appendChild(el("div", "muted", "No ready steps."));
    }
    grid.appendChild(readyCard);

    const leaseCard = el("div", "card");
    leaseCard.appendChild(el("h3", "", "Active Agent Leases"));
    for (const l of board.active_leases || []) {
      leaseCard.appendChild(el("div", "muted", l.step_id + " held by " + l.agent_id));
    }
    if ((board.active_leases || []).length === 0) {
      leaseCard.appendChild(el("div", "muted", "No active leases."));
    }
    grid.appendChild(leaseCard);
    root.appendChild(grid);
  }

  async function renderGraph(root) {
    let nodes = [];
    let edges = [];
    let totals = null;
    if (isEnvId(state.prjId)) {
      const presets = [
        { label: "Overview", proj: "overview", key: "" },
        { label: "Decisions", proj: "kind", key: "decision" },
        { label: "Preferences", proj: "kind", key: "preference" },
        { label: "Corrections", proj: "kind", key: "correction" },
        { label: "Open Threads", proj: "kind", key: "open_thread" },
        { label: "Statements", proj: "statements", key: "" },
        { label: "Files", proj: "file", key: "" },
        { label: "Sessions", proj: "source", key: "" },
      ];
      const bar = el("div", "row");
      for (const p of presets) {
        const active = state.envGraphProj === p.proj && state.envGraphKey === p.key;
        const b = el("button", active ? "active" : "", p.label);
        b.addEventListener("click", () => {
          state.envGraphProj = p.proj;
          state.envGraphKey = p.key;
          render();
        });
        bar.appendChild(b);
      }
      root.appendChild(bar);

      const url =
        "/api/env/" +
        encodeURIComponent(state.prjId) +
        "/graph?projection=" +
        encodeURIComponent(state.envGraphProj) +
        "&key=" +
        encodeURIComponent(state.envGraphKey) +
        "&limit=150";
      const data = await api("GET", url);
      nodes = data.nodes || [];
      edges = data.edges || [];
      totals = data.totals || null;
      const summary =
        "View: " +
        state.envGraphProj +
        (state.envGraphKey ? " / " + state.envGraphKey : "") +
        " · " +
        nodes.length +
        " nodes · " +
        edges.length +
        " edges" +
        (totals
          ? " (totals: " +
            (totals.statements || 0) +
            " statements, " +
            (totals.pointers_active || 0) +
            " active pointers, " +
            (totals.sessions || 0) +
            " sessions)"
          : "");
      root.appendChild(el("div", "muted", summary));
    } else {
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
      const data = await api(
        "GET",
        "/api/graph/" + state.graphMode + "?project_id=" + encodeURIComponent(state.prjId)
      );
      nodes = data.nodes || [];
      edges = data.edges || [];
    }

    const canvas = document.createElement("canvas");
    canvas.width = 960;
    canvas.height = 460;
    root.appendChild(canvas);
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    if (nodes.length === 0) {
      ctx.fillStyle = "#93a1b5";
      ctx.font = "14px sans-serif";
      ctx.fillText("No graph nodes yet for this view.", 32, 48);
      return;
    }
    const pos = new Map();
    nodes.forEach((n, idx) => {
      const angle = (2 * Math.PI * idx) / Math.max(nodes.length, 1);
      const r = idx % 2 === 0 ? 190 : 120;
      pos.set(n.id, { x: 480 + Math.cos(angle) * r * 1.45, y: 230 + Math.sin(angle) * r });
    });
    ctx.strokeStyle = "#3a485e";
    for (const e of edges) {
      const a = pos.get(e.src || e.source || e.from);
      const b = pos.get(e.dst || e.target || e.to);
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
      ctx.fillStyle =
        n.group === "cluster" ? "#f5b951" : n.kind === "step" ? "#4cc2ff" : "#3ad29f";
      ctx.beginPath();
      ctx.arc(p.x, p.y, n.group === "cluster" ? 9 : 6, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = "#e7ecf3";
      ctx.fillText(String(n.label || n.title || n.id).slice(0, 32), p.x + 11, p.y + 4);
    }

    if (isEnvId(state.prjId)) {
      const listCard = el("div", "card");
      listCard.appendChild(el("h3", "", "Nodes & Clusters (" + nodes.length + ")"));
      for (const n of nodes.slice(0, 80)) {
        const item = el("div", "item");
        const row = el("div", "row");
        row.appendChild(el("span", "tag", n.kind || n.group || "node"));
        if (n.id) row.appendChild(el("span", "mono", n.id));
        if (n.expand && n.expand.projection) {
          const drill = el("button", "primary", "Expand");
          drill.addEventListener("click", () => {
            state.envGraphProj = n.expand.projection;
            state.envGraphKey = n.expand.key || "";
            render();
          });
          row.appendChild(drill);
        }
        item.appendChild(row);
        const bodyText = n.text || n.label || n.title || "";
        if (bodyText) item.appendChild(el("div", "text-block", bodyText));
        listCard.appendChild(item);
      }
      root.appendChild(listCard);
    }
  }

  async function renderInbox(root) {
    const data = await api("GET", "/api/inbox?project_id=" + encodeURIComponent(state.prjId));
    const grid = el("div", "grid");

    const candCard = el("div", "card");
    const cands = data.candidates || [];
    candCard.appendChild(el("h3", "", "Teaching Questions (" + cands.length + ")"));
    if (cands.length === 0) {
      candCard.appendChild(el("div", "muted", "No pending teaching questions for this selection."));
    }
    const REASON_LABELS = {
      repeated_doc_reread: "Frequently re-read file",
      low_trust: "Needs confirmation",
      low_trust_statement: "Agent statement to verify",
      contradiction: "Possible contradiction",
      recurring_correction: "Repeated correction",
      near_duplicate: "Possible duplicate",
      open_thread: "Open thread",
      fading: "Older memory",
      unanswered: "Unanswered question",
      recurring_shorthand: "Recurring shorthand",
      cross_agent_correction: "Cross-agent correction",
    };

    for (const c of cands) {
      const item = el("div", "item");
      const meta = el("div", "row");
      const reasonKey = c.reason || c.kind || "candidate";
      meta.appendChild(
        el("span", "tag", REASON_LABELS[reasonKey] || String(reasonKey).replace(/_/g, " "))
      );
      const nodeId = c.node_id || c.id || "";
      if (nodeId) meta.appendChild(el("span", "mono", nodeId));
      item.appendChild(meta);
      item.appendChild(
        el("div", "text-block", c.rendered_question || c.node_text || c.text || c.summary || "")
      );
      if (isEnvId(state.prjId) && (nodeId || c.query)) {
        const allowed = Array.isArray(c.actions) && c.actions.length ? c.actions : ["confirm", "skip"];

        if (allowed.includes("create_card")) {
          const helperText =
            c.node_text && c.node_text !== nodeId
              ? "Write 1–3 sentences summarizing what agents should know about this file so they don't keep re-reading it."
              : "Write 1–3 sentences summarizing what agents should know about this document so they don't keep re-reading it (or skip if it isn't useful).";
          item.appendChild(el("div", "helper", helperText));
          const sumInput = document.createElement("textarea");
          sumInput.rows = 3;
          sumInput.placeholder =
            "Example: Main architecture doc. Services talk over Unix socket IPC; DuckDB is single-writer.";
          item.appendChild(sumInput);
          const cardActions = el("div", "actions");
          const cardBtn = el("button", "primary", "Save Context Card");
          cardBtn.addEventListener("click", async () => {
            const summary = sumInput.value.trim();
            if (!summary) {
              showBanner("Enter a short summary before saving the Context Card.", "error");
              sumInput.focus();
              return;
            }
            const slug = String(nodeId || "doc")
              .toLowerCase()
              .replace(/[^a-z0-9]+/g, "-")
              .replace(/^-|-$/g, "")
              .slice(0, 40);
            try {
              const res = await api("POST", "/api/cards/distill", {
                vault_id: state.prjId,
                card_id: "card-" + (slug || "doc"),
                card_kind: "doc_digest",
                summary,
                source_urns: nodeId ? [nodeId] : [],
              });
              showBanner("Saved Context Card (" + (res.card_id || "ok") + ")", "ok");
              await render();
            } catch (err) {
              showBanner("Could not save Context Card: " + err.message, "error");
            }
          });
          cardActions.appendChild(cardBtn);
          if (allowed.includes("skip")) {
            const skipBtn = el("button", "ghost", "Skip for now");
            skipBtn.addEventListener("click", async () => {
              const payload = { action: "skip" };
              if (nodeId) payload.node_id = nodeId;
              try {
                await api("POST", "/api/env/" + encodeURIComponent(state.prjId) + "/teach/apply", payload);
                showBanner("Skipped " + (nodeId || "question"), "ok");
                await render();
              } catch (err) {
                showBanner("Skip failed: " + err.message, "error");
              }
            });
            cardActions.appendChild(skipBtn);
          }
          item.appendChild(cardActions);
          candCard.appendChild(item);
          continue;
        }

        const textActions = ["correct", "add", "annotate", "define_shorthand"].filter((a) =>
          allowed.includes(a)
        );
        for (const textAction of textActions) {
          const txtRow = el("div", "row");
          const txtInput = el("input", "");
          const placeholders = {
            correct: "Enter corrected wording (<= 280 chars)",
            add: "Enter the answer to store (<= 280 chars)",
            annotate: "Add a short note (<= 280 chars)",
            define_shorthand: "Define this shorthand (e.g. 'X means ...')",
          };
          const labels = {
            correct: "Save Correction",
            add: "Add Answer",
            annotate: "Add Note",
            define_shorthand: "Define Shorthand",
          };
          txtInput.placeholder = placeholders[textAction] || "Enter text";
          const txtBtn = el("button", "primary", labels[textAction] || textAction);
          txtBtn.addEventListener("click", async () => {
            const text = txtInput.value.trim();
            if (!text) return;
            try {
              if (textAction === "define_shorthand") {
                await api("POST", "/api/learn", {
                  vault_id: state.prjId,
                  summary: (nodeId ? nodeId + ": " : "") + text,
                  kind: "domain_fact",
                });
              } else {
                const payload = { action: textAction, text, human_asserted: true };
                if (nodeId) payload.node_id = nodeId;
                if (c.query) payload.query = c.query;
                if (textAction === "add") payload.kind = "domain_fact";
                await api("POST", "/api/env/" + encodeURIComponent(state.prjId) + "/teach/apply", payload);
              }
              showBanner("Applied " + textAction, "ok");
              await render();
            } catch (err) {
              showBanner("Action " + textAction + " failed: " + err.message, "error");
            }
          });
          txtRow.appendChild(txtInput);
          txtRow.appendChild(txtBtn);
          item.appendChild(txtRow);
        }

        const actions = el("div", "row");
        const quickMap = {
          confirm: "confirm",
          confirm_project: "confirm",
          promote_global: "confirm",
          deactivate: "deactivate",
          keep_both: "keep_both",
          merge: "merge",
          skip: "skip",
        };
        const quickActions = allowed.filter((a) => Object.prototype.hasOwnProperty.call(quickMap, a));
        if (!quickActions.includes("skip")) quickActions.push("skip");
        for (const act of quickActions) {
          const btn = el("button", act === "confirm" || act === "confirm_project" ? "primary" : "", act.replace(/_/g, " "));
          btn.addEventListener("click", async () => {
            const mapped = quickMap[act];
            const payload = { action: mapped };
            if (nodeId) payload.node_id = nodeId;
            if (c.other_id && (mapped === "keep_both" || mapped === "merge")) {
              payload.other_id = c.other_id;
            }
            if (c.query) payload.query = c.query;
            try {
              await api("POST", "/api/env/" + encodeURIComponent(state.prjId) + "/teach/apply", payload);
              showBanner("Applied " + act + (nodeId ? " on " + nodeId : ""), "ok");
              await render();
            } catch (err) {
              showBanner("Action " + act + " failed: " + err.message, "error");
            }
          });
          actions.appendChild(btn);
        }
        item.appendChild(actions);
      }
      candCard.appendChild(item);
    }
    grid.appendChild(candCard);

    const teachCard = el("div", "card");
    teachCard.appendChild(el("h3", "", "Teach Koku a Fact or Preference"));
    const kindSel = el("select", "");
    for (const k of ["preference", "decision", "domain_fact", "correction"]) {
      const opt = el("option", "", k);
      opt.value = k;
      kindSel.appendChild(opt);
    }
    const input = el("input", "");
    input.placeholder = "Standing fact or preference (<= 280 chars)";
    const saveBtn = el("button", "primary", "Learn");
    saveBtn.addEventListener("click", async () => {
      const text = input.value.trim();
      if (!text) return;
      try {
        const res = await api("POST", "/api/learn", {
          vault_id: state.prjId || "brain",
          summary: text,
          kind: kindSel.value,
        });
        input.value = "";
        showBanner("Saved (" + (res.id || res.tx || res.node_id || "ok") + ")", "ok");
        await render();
      } catch (err) {
        showBanner("Could not save: " + err.message, "error");
      }
    });
    const row = el("div", "row");
    row.appendChild(kindSel);
    row.appendChild(input);
    row.appendChild(saveBtn);
    teachCard.appendChild(row);
    grid.appendChild(teachCard);

    if ((data.approvals || []).length > 0) {
      const aprCard = el("div", "card");
      aprCard.appendChild(el("h3", "", "Pending Approvals"));
      for (const a of data.approvals) {
        const aRow = el("div", "row");
        aRow.appendChild(el("span", "", a.approval_id + " (" + a.kind + " by " + a.agent_id + ")"));
        const okBtn = el("button", "primary", "Approve & Share");
        okBtn.addEventListener("click", async () => {
          try {
            await api("POST", "/api/authz/resolve", {
              approval_id: a.approval_id,
              approved: true,
              share_with_hive: true,
            });
            showBanner("Approved " + a.approval_id, "ok");
            await render();
          } catch (err) {
            showBanner("Approval failed: " + err.message, "error");
          }
        });
        aRow.appendChild(okBtn);
        aprCard.appendChild(aRow);
      }
      grid.appendChild(aprCard);
    }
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
    if ((agents.agents || []).length === 0) {
      aCard.appendChild(el("div", "muted", "No agents registered yet."));
    }
    grid.appendChild(aCard);

    const gCard = el("div", "card");
    gCard.appendChild(el("h3", "", "Active Grants"));
    const activeGrants = (grants.grants || []).filter((x) => x.active);
    for (const g of activeGrants) {
      const row = el("div", "row");
      row.appendChild(el("span", "muted", g.subject_id + " -> " + g.scope_id + ":" + g.capability));
      const rev = el("button", "danger", "Revoke");
      rev.addEventListener("click", async () => {
        try {
          await api("DELETE", "/api/authz/grants/" + encodeURIComponent(g.grant_id));
          showBanner("Revoked grant " + g.grant_id, "ok");
          await render();
        } catch (err) {
          showBanner("Revoke failed: " + err.message, "error");
        }
      });
      row.appendChild(rev);
      gCard.appendChild(row);
    }
    if (activeGrants.length === 0) {
      gCard.appendChild(el("div", "muted", "No active grants."));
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
    const root = document.getElementById("app");
    try {
      await refreshShell();
    } catch (_err) {
      root.replaceChildren();
      return;
    }
    root.replaceChildren();
    for (const btn of document.querySelectorAll("#nav button")) {
      btn.classList.toggle("active", btn.dataset.view === state.view);
    }
    try {
      if (state.view === "workspaces") await renderCockpit(root);
      else if (state.view === "memory") await renderMemory(root);
      else if (state.view === "inbox") await renderInbox(root);
      else if (state.view === "graph") await renderGraph(root);
      else if (state.view === "projects") await renderBoard(root);
      else if (state.view === "connections") await renderConnections(root);
    } catch (err) {
      showBanner("View error: " + err.message, "error");
    }
  }

  document.addEventListener("DOMContentLoaded", async () => {
    await bootstrapAuth();
    document.querySelectorAll("#nav button").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.view = btn.dataset.view || "workspaces";
        showBanner("", "");
        render();
      });
    });
    document.getElementById("ws-select").addEventListener("change", async (ev) => {
      state.wsId = ev.target.value;
      try {
        await api("POST", "/api/workspaces/" + encodeURIComponent(state.wsId) + "/activate", {});
      } catch (err) {
        showBanner("Workspace switch failed: " + err.message, "error");
      }
      state.prjId = "";
      await render();
    });
    document.getElementById("prj-select").addEventListener("change", async (ev) => {
      state.prjId = ev.target.value;
      await render();
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.target.tagName === "INPUT" || ev.target.tagName === "TEXTAREA") return;
      const map = {
        "1": "workspaces",
        "2": "memory",
        "3": "inbox",
        "4": "graph",
        "5": "projects",
        "6": "connections",
      };
      if (map[ev.key]) {
        state.view = map[ev.key];
        render();
      }
    });
    await render();
  });
})();
