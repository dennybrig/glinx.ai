/* GLINX application frontend (CD5-012).
 * Vanilla JS, same-origin only, strict CSP (no inline handlers, no
 * eval). All backend values are rendered with textContent — the UI
 * never injects markup from engine output. Session token lives only
 * in the HttpOnly cookie the gateway set; JS cannot read it. */
"use strict";

const state = { user: null, memberships: [], enterprise: null,
                 sessionId: null };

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
  state.user = null;
  $("view-login").hidden = false;
  $("tabs").hidden = true;
  document.querySelectorAll(".view").forEach((v) => {
    if (v.id !== "view-login") v.hidden = true;
  });
  $("whoami").textContent = "";
}

function showApp() {
  $("view-login").hidden = true;
  $("tabs").hidden = false;
  const roles = state.memberships.map(
    (m) => `${m.role}@${m.enterprise_id}`).join(", ");
  $("whoami").textContent = `${state.user} · ${roles}`;
  selectView("overview");
}

function selectView(name) {
  document.querySelectorAll(".view").forEach((v) => {
    v.hidden = v.id !== ("view-" + name);
  });
  document.querySelectorAll(".tab").forEach((t) => {
    t.classList.toggle("active", t.dataset.view === name);
  });
  const loader = { overview: loadOverview, sources: loadSources,
                   quality: loadQuality, audit: loadAudit,
                   review: loadReview };
  if (loader[name]) loader[name]().catch(
    (e) => banner("Load failed: " + e.message));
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
    const box = el("details");
    box.appendChild(el("summary", null,
                       `Facts (${a.facts.length})`));
    renderValue(box, a.facts, 2);
    turn.appendChild(box);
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
    a.evidence_refs.slice(0, 12).forEach((r) => {
      ev.appendChild(el("span", "chip",
                        typeof r === "string"
                          ? r : JSON.stringify(r)));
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
    if (res.answer && res.answer.session_id) {
      // the engine's uuid stays server-side (gateway map); the UI
      // keeps ITS stable client id and just shows a continuity chip
      $("ask-session").textContent =
        "· session " + state.sessionId.slice(0, 8);
    }
    a.textContent = "";
    renderAnswer(a, res.answer || {});
  } catch (e) {
    a.textContent = "";
    a.appendChild(el("span", "error", "Error: " + e.message));
  }
  chat.scrollTop = chat.scrollHeight;
}

/* ---------- boot ---------- */
async function boot() {
  state.sessionId = (crypto.randomUUID
    ? crypto.randomUUID() : String(Date.now()));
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
    const v = ev.target.dataset && ev.target.dataset.view;
    if (v) selectView(v);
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
    askEvA(q);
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
