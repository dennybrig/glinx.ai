/* GLINX application frontend (CD5-012).
 * Vanilla JS, same-origin only, strict CSP (no inline handlers, no
 * eval). All backend values are rendered with textContent — the UI
 * never injects markup from engine output. Session token lives only
 * in the HttpOnly cookie the gateway set; JS cannot read it. */
"use strict";

const state = { user: null, memberships: [], enterprise: null,
                 sessionId: null, view: null, scope: null, epoch: 0, asking: false };

/* ---------- helpers ---------- */
function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null) {
    n.textContent = String(text);
  }
  return n;
}

function $(id) { return document.getElementById(id); }

async function api(method, path, body) {
  const requestEpoch = state.epoch;
  const headers = {};
  if (method === "POST") {
    headers["Content-Type"] = "application/json";
    headers["X-GLINX-Requested-With"] = "glinx-app";
  }
  const r = await fetch(path, {
    method,
    headers,
    credentials: "same-origin",
    body: body === undefined ? undefined
                             : JSON.stringify(body),
  });
  let data = null;
  try { data = await r.json(); } catch (_) { /* empty */ }
  if (requestEpoch !== state.epoch) throw new Error("Workspace changed.");
  if (r.status === 401 && state.user) {
    showLogin();
    throw new Error("session expired — sign in again");
  }
  if (!r.ok) {
    const msg = (data && (data.error)) ||
                ("HTTP " + r.status);
    const err = new Error(msg);
    err.status = r.status;
    throw err;
  }
  return data || {};
}

function entQS() {
  return state.enterprise ? ("?enterprise=" +
         encodeURIComponent(state.enterprise)) : "";
}

function banner(msg) {
  const b = $("banner");
  if (msg) { b.textContent = msg; b.hidden = false; }
  else { b.hidden = true; b.textContent = ""; }
}

/* generic, depth-bounded renderer for evolving JSON envelopes:
   never breaks when the backend adds keys; never renders markup */
function renderValue(parent, value, depth) {
  depth = depth || 0;
  if (value === null || value === undefined) {
    parent.appendChild(el("span", "muted", "—"));
  } else if (Array.isArray(value)) {
    if (!value.length) {
      parent.appendChild(el("span", "muted", "none"));
      return;
    }
    const list = el("ul", "tight");
    value.slice(0, 50).forEach((v) => {
      const li = el("li");
      renderValue(li, v, depth + 1);
      list.appendChild(li);
    });
    if (value.length > 50) {
      list.appendChild(el("li", "muted",
                          `+${value.length - 50} more`));
    }
    parent.appendChild(list);
  } else if (typeof value === "object") {
    if (depth >= 3) {
      parent.appendChild(el("span", "muted",
                            JSON.stringify(value)));
      return;
    }
    const dl = el("div");
    Object.entries(value).slice(0, 60).forEach(([k, v]) => {
      const row = el("div");
      row.appendChild(el("b", null, k + ": "));
      renderValue(row, v, depth + 1);
      dl.appendChild(row);
    });
    parent.appendChild(dl);
  } else {
    parent.appendChild(el("span", null, value));
  }
}

function renderTable(container, rows, cols) {
  if (!rows || !rows.length) {
    container.appendChild(el("p", "muted", "No entries."));
    return;
  }
  const table = el("table");
  const trh = el("tr");
  cols.forEach((c) => trh.appendChild(el("th", null, c)));
  table.appendChild(trh);
  rows.slice(0, 200).forEach((r) => {
    const tr = el("tr");
    cols.forEach((c) => {
      const td = el("td");
      const v = r[c];
      td.textContent = (v === null || v === undefined) ? "—"
        : (typeof v === "object" ? JSON.stringify(v) : String(v));
      tr.appendChild(td);
    });
    table.appendChild(tr);
  });
  container.appendChild(table);
}

/* ---------- views ---------- */
function showLogin() {
  state.epoch++;
  state.user = null;
  window.history.replaceState(null, "");
  state.scope = null;
  state.asking = false;
  clearPrivateViews();
  $("workspace-picker").hidden = true;
  $("view-login").hidden = false;
  $("tabs").hidden = true;
  document.querySelectorAll(".view").forEach((v) => {
    if (v.id !== "view-login") v.hidden = true;
  });
  $("whoami").textContent = "";
}

function clearPrivateViews() {
  ["chat", "history-list", "map-body", "discovery-body", "setup-body", "evidence-body",
   "ov-body", "ov-dq", "src-body", "dq-body", "review-body", "audit-body",
   "ask-session", "rev-result", "dq-result"].forEach((id) => { $(id).textContent = ""; });
  ["ask-input", "dq-finding", "dq-note", "rev-id", "rev-reason"].forEach((id) => { $(id).value = ""; });
  $("evidence-dialog").close();
  $("ask-form").querySelector("button").disabled = false;
  $("legacy-tools").hidden = true;
  banner("");
}

function setConversation(id) {
  state.epoch++;
  state.sessionId = id || crypto.randomUUID();
  window.history.replaceState({workspace: state.enterprise, conversation: state.sessionId}, "");
  state.asking = false;
  $("ask-form").querySelector("button").disabled = false;
  $("chat").textContent = "";
  $("history-menu").open = false;
  $("evidence-dialog").close();
}

function showApp() {
  state.epoch++;
  state.scope = null;
  clearPrivateViews();
  $("view-login").hidden = true;
  $("tabs").hidden = false;
  const picker = $("enterprise-select");
  picker.textContent = "";
  const domains = [...new Set(state.memberships.map((m) => m.enterprise_id))];
  domains.forEach((name) => {
    const option = el("option", null, name);
    option.value = name;
    picker.appendChild(option);
  });
  const saved = window.history.state || {};
  const preferred = state.enterprise || saved.workspace;
  state.enterprise = domains.includes(preferred) ? preferred : domains[0];
  picker.value = state.enterprise || "";
  $("workspace-picker").hidden = domains.length < 2;
  $("whoami").textContent = [state.user, state.enterprise].filter(Boolean).join(" · ");
  setConversation(saved.workspace === state.enterprise ? saved.conversation : null);
  selectView("ask");
}

function selectView(name) {
  state.view = name;
  banner("");
  document.querySelectorAll(".view").forEach((v) => { v.hidden = v.id !== ("view-" + name); });
  document.querySelectorAll(".tab").forEach((t) => {
    t.classList.toggle("active", t.dataset.view === name);
    if (t.dataset.view === name) t.setAttribute("aria-current", "page");
    else t.removeAttribute("aria-current");
  });
  const loaders = { ask: loadHistory, map: loadMap, discovery: loadDiscovery, setup: loadSetup,
                    overview: loadOverview, sources: loadSources, quality: loadQuality,
                    audit: loadAudit, review: loadReview };
  if (loaders[name]) loaders[name]().catch((e) => banner(e.message));
}

async function scopedGet(path, params = {}) {
  const epoch = state.epoch;
  const query = new URLSearchParams(params);
  if (state.enterprise) query.set("enterprise", state.enterprise);
  const result = await api("GET", path + "?" + query);
  if (epoch !== state.epoch) return null;
  if (state.scope && result.scope && result.scope !== state.scope) clearPrivateViews();
  if (result.scope) state.scope = result.scope;
  return result.data;
}

function evidenceButton(ref, label) {
  const button = el("button", "citation", label);
  button.type = "button";
  button.addEventListener("click", async () => {
    const dialog = $("evidence-dialog");
    const target = $("evidence-body");
    target.textContent = "Loading evidence…";
    if (!dialog.open) dialog.showModal();
    try {
      const data = await scopedGet("/api/evidence", { ref });
      if (!data || !dialog.open) return;
      target.textContent = "";
      if (data.locator) {
        target.appendChild(el("h3", null, data.source));
        target.appendChild(el("p", null, data.locator));
        renderValue(target, data.record, 0);
        target.appendChild(el("p", "muted", "Source SHA-256 · " + data.file_sha256));
      } else {
        renderValue(target, data, 0);
      }
    } catch (e) { target.textContent = e.message; }
  });
  return button;
}

async function loadHistory() {
  if (state.asking) return;
  const turns = await scopedGet("/api/history", { session_id: state.sessionId });
  if (!turns || state.asking) return;
  const box = $("chat");
  box.textContent = "";
  if (!turns.length) box.appendChild(el("p", "muted", "Start a conversation with a question about your sources."));
  turns.forEach((t) => {
    box.appendChild(el("div", "turn q", t.question));
    const response = el("div", "turn");
    renderAnswer(response, t.answer);
    box.appendChild(response);
  });
  $("ask-session").textContent = turns.length ? "Follow up in this conversation" : "";
}

async function loadConversationList() {
  const list = $("history-list");
  list.textContent = "";
  const sessions = await scopedGet("/api/history");
  if (!sessions) return;
  if (!sessions.length) list.appendChild(el("p", "muted", "No saved conversations."));
  sessions.forEach((s) => {
    const b = el("button", "quiet", s.question);
    b.addEventListener("click", () => { setConversation(s.conversation); selectView("ask"); });
    list.appendChild(b);
  });
}

async function loadMap() {
  const box = $("map-body");
  box.textContent = "";
  const graph = await scopedGet("/api/map");
  if (!graph) return;
  const nodes = new Map(graph.nodes.map((n) => [n.ref, n]));
  const card = el("div", "card");
  card.appendChild(el("h2", null, "Verified relationships"));
  if (!graph.edges.length) card.appendChild(el("p", "muted", "No verified relationships in your visible sources."));
  const branches = new Map();
  graph.edges.forEach((edge) => {
    const key = JSON.stringify([edge.to, edge.field, edge.value]);
    if (!branches.has(key)) branches.set(key, { edge, inputs: new Set() });
    branches.get(key).inputs.add(edge.from);
  });
  branches.forEach(({ edge, inputs }) => {
    const branch = el("div", "map-edge");
    const sources = el("ul", "map-branch");
    inputs.forEach((ref) => {
      const node = nodes.get(ref);
      const item = el("li");
      item.appendChild(evidenceButton(ref, node.dataset + " · " + node.label));
      sources.appendChild(item);
    });
    branch.appendChild(sources);
    branch.appendChild(el("span", "map-link", edge.field + " · " + edge.value));
    const target = nodes.get(edge.to);
    branch.appendChild(evidenceButton(edge.to, target.dataset + " · " + target.label));
    card.appendChild(branch);
  });
  box.appendChild(card);
  const records = el("details", "card");
  records.appendChild(el("summary", null, "Visible records (" + nodes.size + ")"));
  nodes.forEach((n) => records.appendChild(evidenceButton(n.ref, n.dataset + " · " + n.label)));
  box.appendChild(records);
  graph.limitations.forEach((l) => box.appendChild(el("p", "muted", l)));
}

async function loadDiscovery() {
  const box = $("discovery-body");
  box.textContent = "";
  const data = await scopedGet("/api/catalog");
  if (!data) return;
  if (!data.sources.length) box.appendChild(el("p", "muted", "No sources are available to this account."));
  data.sources.forEach((s) => {
    const card = el("div", "card");
    card.appendChild(el("h2", null, s.label));
    card.appendChild(el("p", "muted", s.state.replaceAll("_", " ") + " · " + s.checked_at));
    renderTable(card, [{ Discovered: s.discovered_files, Readable: s.readable_files,
                         Parsed: s.parsed_records, Mapped: s.mapped_records, Queryable: s.queryable_records }],
                      ["Discovered", "Readable", "Parsed", "Mapped", "Queryable"]);
    card.appendChild(el("p", "muted", "Discovered and readable count files. Parsed, mapped and queryable count records."));
    const details = el("details");
    details.appendChild(el("summary", null, "Source fields and version"));
    renderValue(details, { fields: s.columns, bytes: s.bytes, version: s.version }, 0);
    card.appendChild(details);
    box.appendChild(card);
  });
}

async function loadSetup() {
  const box = $("setup-body");
  box.textContent = "";
  $("legacy-tools").hidden = true;
  let data;
  try { data = await scopedGet("/api/setup"); }
  catch (e) {
    if (e.status !== 403) throw e;
    box.appendChild(el("p", "muted", "Infrastructure is available to workspace administrators and data stewards."));
    return;
  }
  if (!data) return;
  function section(title, fields) {
    const card = el("div", "card");
    card.appendChild(el("h2", null, title));
    renderValue(card, fields, 0);
    box.appendChild(card);
  }
  const hardware = el("section", "card");
  hardware.appendChild(el("h2", null, "Gateway host"));
  renderValue(hardware, data.host, 0);
  box.appendChild(hardware);
  section("Local inference", { Model: data.inference.model || "Awaiting configuration",
                               Revision: data.inference.revision || "Unspecified" });
  const connections = el("section", "host-connections");
  connections.appendChild(el("h3", null, "Approved connections"));
  if (!data.sources.length) connections.appendChild(el("p", "muted", "No connections available."));
  hardware.appendChild(connections);
  data.sources.forEach((source) => {
    const details = el("details", "connection");
    const heading = el("summary", null, source.label);
    heading.appendChild(el("span", "connection-state", source.state));
    details.appendChild(heading);
    details.appendChild(el("p", "muted", source.kind + " → " + (source.dataset || "Awaiting mapping")));
    renderValue(details, { binding: source.binding_version, steward: source.steward }, 0);
    if (source.files.length) {
      const inventory = el("ul", "tight");
      source.files.forEach((file) => inventory.appendChild(el("li", null, file.name)));
      details.appendChild(inventory);
    }
    const form = el("form", "source-control");
    const label = el("label", null, "Reason for access change");
    const reason = el("input");
    reason.required = true;
    reason.minLength = 3;
    reason.maxLength = 240;
    label.appendChild(reason);
    const suspend = source.state !== "suspended";
    const button = el("button", "quiet", suspend ? "Suspend source" : "Resume source");
    const feedback = el("p", "error");
    feedback.setAttribute("role", "status");
    form.append(label, button, feedback);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      button.disabled = true;
      try {
        await api("POST", "/api/setup/source", { enterprise:state.enterprise,
                  source_id:source.id, suspended:suspend, reason:reason.value.trim() });
        await loadSetup();
      } catch (e) { feedback.textContent = e.message; button.disabled = false; }
    });
    details.appendChild(form);
    connections.appendChild(details);
  });
  $("legacy-tools").hidden = !data.legacy_tools;
}

async function loadOverview() {
  const res = await api("GET", "/api/overview" + entQS());
  const d = res.data || {};
  const body = $("ov-body");
  body.textContent = "";
  const c = d.counts || {};
  const dqTotal = ((d.dq || {}).by_rule || []).reduce(
    (n, r) => n + (r.count || 0), 0);
  const stats = [
    ["Entities", c.entities], ["Relationships", c.relationships],
    ["Documents", c.documents], ["Passages", c.passages],
    ["DQ findings", dqTotal],
  ];
  stats.forEach(([label, val]) => {
    if (val === undefined || val === null) return;
    const s = el("div", "stat");
    s.appendChild(el("b", null, val));
    s.appendChild(el("span", null, label));
    body.appendChild(s);
  });
  const dq = $("ov-dq");
  dq.textContent = "";
  const byRule = ((d.dq || {}).by_rule || []);
  if (byRule.length) {
    const box = el("div");
    box.appendChild(el("h2", null, "Open findings by rule"));
    renderTable(box, byRule, ["rule_id", "severity", "status",
                              "count"]);
    dq.appendChild(box);
  }
  const ops = (d.capabilities || {}).operations || [];
  if (ops.length) {
    const capBox = el("div");
    capBox.appendChild(el("h2", null,
                          "Declared capabilities (" +
                          ops.length + ")"));
    const box2 = el("div");
    ops.slice(0, 60).forEach((op) =>
      box2.appendChild(el("span", "chip", op)));
    capBox.appendChild(box2);
    dq.appendChild(capBox);
  }
  const lim = (d.capabilities || {}).limitations || [];
  if (lim.length) {
    const lb = el("div");
    lb.appendChild(el("h2", null, "Declared limitations"));
    const lu = el("ul", "tight");
    lim.forEach((x) => lu.appendChild(el("li", null, x)));
    lb.appendChild(lu);
    dq.appendChild(lb);
  }
}

async function loadSources() {
  const box = $("src-body");
  box.textContent = "";
  const res = await api("GET", "/api/status" + entQS());
  renderValue(box, res.data || {}, 0);
}

async function loadQuality() {
  const box = $("dq-body");
  box.textContent = "";
  const res = await api("GET", "/api/quality" + entQS());
  const d = res.data || {};
  const f = d.findings || {};
  const rows = f.findings || [];
  renderTable(box, rows, ["severity", "rule_id", "record_ref",
                          "status", "detected_at"]);
}

async function loadAudit() {
  const box = $("audit-body");
  box.textContent = "";
  try {
    const res = await api("GET", "/api/audit" + entQS());
    const d = res.data;
    const rows = Array.isArray(d) ? d : (d && d.events) || [];
    renderTable(box, rows, ["ts", "engine", "kind",
                            "enterprise_id", "detail_json"]);
  } catch (e) {
    if (e.status === 403) {
      $("tab-audit").hidden = true;
      banner("Audit access requires the auditor role.");
      return;
    }
    throw e;
  }
}

/* ---------- human review (CD5-014) ---------- */
async function loadReview() {
  const box = $("review-body");
  box.textContent = "";
  const res = await api("GET", "/api/review/queue" + entQS());
  const d = res.data || {};
  const rows = (d.queue || []).map((q) => ({
    id: q.relationship_id, rel_type: q.rel_type,
    src: (q.src || {}).name, dst: (q.dst || {}).name,
    method: q.method, score: q.score, support: q.support,
    _full: q,
  }));
  renderTable(box, rows, ["id", "rel_type", "src", "dst",
                          "method", "score", "support"]);
  (d.queue || []).slice(0, 12).forEach((q) => {
    const det = el("details");
    det.appendChild(el("summary", null,
      "why #" + q.relationship_id + " (" + q.method + ")"));
    renderValue(det, {
      explanation: q.explanation,
      score_meaning: q.score_meaning,
      competing_candidates: q.competing_candidates,
      review_history: q.review_history,
    }, 1);
    box.appendChild(det);
  });
  if (d.decision_policy) {
    const dp = el("div", "muted");
    dp.appendChild(el("b", null, "Decision policy: "));
    renderValue(dp, d.decision_policy, 2);
    box.appendChild(dp);
  }
}

async function qualityResolve(status) {
  const out = $("dq-result");
  try {
    const res = await api("POST", "/api/quality/resolve", {
      finding_id: $("dq-finding").value.trim(),
      status,
      reason: $("dq-note").value.trim(),
      enterprise: state.enterprise || undefined,
    });
    out.textContent = res.ok
      ? "Recorded (status: " + res.status + ")."
      : "Engine refused: " + res.status;
  } catch (e) {
    out.textContent = "Error: " + e.message;
  }
}

/* ---------- Ask EvA ---------- */
function renderAnswer(turn, a) {
  const status = a.answer_status || a.status || "?";
  turn.appendChild(el("span", "badge " + status, status));
  const text = a.direct_answer || a.answer || "";
  if (text) turn.appendChild(el("p", null, text));
  if (Array.isArray(a.facts) && a.facts.length) {
    a.facts.forEach((fact) => {
      if (!Array.isArray(fact.rows)) return;
      const box = el("details");
      box.appendChild(el("summary", null, fact.dataset + " · " + fact.rows.length + " rows"));
      renderTable(box, fact.rows, Object.keys(fact.rows[0] || {}));
      turn.appendChild(box);
    });
  }
  if (Array.isArray(a.calculations) && a.calculations.length) {
    const box = el("details");
    box.appendChild(el("summary", null, "Calculation"));
    renderValue(box, a.calculations, 2);
    turn.appendChild(box);
  }
  if (Array.isArray(a.evidence_refs) && a.evidence_refs.length) {
    const ev = el("div");
    ev.appendChild(el("b", null, "Evidence: "));
    a.evidence_refs.forEach((r) => {
      if (r.ref) ev.appendChild(evidenceButton(r.ref, r.locator));
    });
    turn.appendChild(ev);
  }
  if (Array.isArray(a.limitations) && a.limitations.length) {
    const box = el("div", "muted");
    box.appendChild(el("b", null, "Limitations: "));
    a.limitations.forEach((l) =>
      box.appendChild(el("span", "chip", l)));
    turn.appendChild(box);
  }
}

async function askEvA(question) {
  if (state.asking) return;
  await loadHistory();
  if (!state.user || state.asking) return;
  const epoch = state.epoch;
  state.asking = true;
  $("ask-form").querySelector("button").disabled = true;
  const chat = $("chat");
  const q = el("div", "turn q");
  q.appendChild(el("b", null, "You: "));
  q.appendChild(el("span", null, question));
  chat.appendChild(q);
  const a = el("div", "turn");
  a.appendChild(el("i", "muted", "Thinking…"));
  chat.appendChild(a);
  try {
    const res = await api("POST", "/api/ask", {
      question,
      session_id: state.sessionId,
      enterprise: state.enterprise || undefined,
    });
    if (epoch !== state.epoch) return;
    if (res.answer && res.answer.session_id) {
      $("ask-session").textContent = "Follow up in this conversation";
    }
    a.textContent = "";
    renderAnswer(a, res.answer || {});
  } catch (e) {
    if (epoch !== state.epoch) return;
    a.textContent = "";
    a.appendChild(el("span", "error", "Error: " + e.message));
  }
  if (epoch === state.epoch) {
    state.asking = false;
    $("ask-form").querySelector("button").disabled = false;
    chat.scrollTop = chat.scrollHeight;
  }
}

/* ---------- boot ---------- */
async function boot() {
  $("close-evidence").addEventListener("click", () => $("evidence-dialog").close());
  $("enterprise-select").addEventListener("change", (event) => {
    state.enterprise = event.target.value;
    showApp();
  });
  $("new-chat").addEventListener("click", () => { setConversation(); selectView("ask"); });
  $("history-menu").addEventListener("toggle", () => {
    if ($("history-menu").open) loadConversationList().catch((e) => banner(e.message));
  });
  window.setInterval(async () => {
    if (!state.user || !state.scope || document.hidden || state.asking) return;
    const old = state.scope;
    try {
      await scopedGet("/api/scope");
      if (state.user && old !== state.scope) selectView(state.view);
    } catch (_) { /* session expiry is handled by api() */ }
  }, 10000);
  window.addEventListener("focus", () => {
    if (state.user && !state.asking) selectView(state.view);
  });
  $("legacy-tools").addEventListener("click", (e) => {
    if (e.target.dataset.view) selectView(e.target.dataset.view);
  });
  $("login-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    $("login-error").textContent = "";
    $("login-btn").disabled = true;
    try {
      const res = await api("POST", "/api/login", {
        username: $("login-user").value,
        password: $("login-pass").value,
      });
      state.user = res.user;
      state.memberships = res.memberships || [];
      state.enterprise = state.memberships.length === 1
        ? state.memberships[0].enterprise_id : null;
      $("login-pass").value = "";
      $("login-btn").disabled = false;
      showApp();
    } catch (e) {
      $("login-error").textContent = e.message;
      $("login-btn").disabled = false;
    }
  });
  $("logout-btn").addEventListener("click", async () => {
    try { await api("POST", "/api/logout", {}); } catch (_) {}
    showLogin();
  });
  $("tabs").addEventListener("click", (ev) => {
    const tab = ev.target.closest("button[data-view]");
    if (tab) selectView(tab.dataset.view);
  });
  $("review-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const out = $("rev-result");
    try {
      const res = await api("POST", "/api/review/decide", {
        relationship_id: parseInt($("rev-id").value, 10),
        decision: $("rev-decision").value,
        reason: $("rev-reason").value.trim(),
        enterprise: state.enterprise || undefined,
      });
      out.textContent = res.ok
        ? "Decision recorded (status: " + res.status + ")."
        : "Engine refused: " + res.status;
      loadReview().catch(() => {});
    } catch (e) {
      out.textContent = "Error: " + e.message;
    }
  });
  $("dq-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    qualityResolve($("dq-status").value);
  });
  $("ask-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const q = $("ask-input").value.trim();
    if (!q) return;
    $("ask-input").value = "";
    askEvA(q).catch((e) => banner(e.message));
  });

  try {
    const s = await api("GET", "/api/session");
    state.user = s.user;
    state.memberships = s.memberships || [];
    state.enterprise = state.memberships.length === 1
      ? state.memberships[0].enterprise_id : null;
    showApp();
  } catch (_) {
    showLogin();
  }
}

document.addEventListener("DOMContentLoaded", boot);
