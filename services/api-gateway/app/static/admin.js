// Meridian Trust Bank admin console (/admin). Every call goes through the gateway; the services enforce role=ADMIN.
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const state = { token: sessionStorage.getItem("token"), user: JSON.parse(sessionStorage.getItem("user") || "null"), kyc: [] };
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const when = (iso) => iso ? new Date(iso).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" }) : "-";
const uuid = () => (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(16).slice(2));
const badge = (text, kind = "") => `<span class="badge ${kind}">${esc(text)}</span>`;
const recBadge = (r) => badge({ APPROVE: "AI: matches - can approve", REJECT: "AI: does not match", REVIEW: "AI: manual review" }[r] || r,
  r === "APPROVE" ? "ok" : r === "REJECT" ? "bad" : "warn");
const statusBadge = (s) => badge(s, ["APPROVED", "VERIFIED", "UP", "ALLOWED"].includes(s) ? "ok" : ["REJECTED", "DOWN"].includes(s) ? "bad" : "warn");

function toast(msg, kind = "info", title = "") {
  const t = document.createElement("div"); t.className = "toast-item " + kind;
  t.innerHTML = (title ? `<strong>${esc(title)}</strong>` : "") + `<div>${esc(msg)}</div>`;
  t.onclick = () => t.remove(); $("#toasts").prepend(t); setTimeout(() => t.remove(), kind === "error" ? 10000 : 6000);
}
async function api(method, path, body, { quiet = false, blob = false } = {}) {
  const headers = { "X-Correlation-ID": "admin-" + uuid().slice(0, 12), Authorization: "Bearer " + state.token };
  let payload = body;
  if (body && !(body instanceof FormData)) { headers["Content-Type"] = "application/json"; payload = JSON.stringify(body); }
  const res = await fetch("/api" + path, { method, headers, body: payload });
  if (res.status === 401) { logout(); throw new Error("Session expired"); }
  if (blob && res.ok) return res.blob();
  const data = res.headers.get("content-type")?.includes("json") ? await res.json() : await res.text();
  if (!res.ok) {
    const msg = data?.error ? data.error.message : `HTTP ${res.status}`;
    if (!quiet) toast(msg, "error", data?.error?.code || "Error");
    const err = new Error(msg); err.data = data; throw err;
  }
  return data;
}

// ------------------------------------------------------------------ auth
$("#login-form").onsubmit = async (e) => {
  e.preventDefault();
  const res = await fetch("/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(Object.fromEntries(new FormData(e.target))) });
  const r = await res.json();
  if (!res.ok) { toast(r.error?.message || "Sign in failed", "error"); return; }
  state.token = r.access_token; state.user = r.user;
  sessionStorage.setItem("token", r.access_token); sessionStorage.setItem("user", JSON.stringify(r.user));
  start();
};
function logout() {
  sessionStorage.clear(); state.token = null; state.user = null;
  $("#app").classList.add("hidden"); $("#login-view").classList.remove("hidden"); $("#session").innerHTML = "";
}

// ------------------------------------------------------------------ navigation
function go(sec) {
  $$("[data-sec]").forEach((b) => b.classList.toggle("active", b.dataset.sec === sec));
  $$(".section").forEach((s) => s.classList.add("hidden"));
  $("#sec-" + sec).classList.remove("hidden");
  ({ overview: loadOverview, kyc: loadKyc, knowledge: loadKnowledge, customers: loadCustomers, ai: loadAi, health: () => loadHealth("#health") }[sec])();
  history.replaceState(null, "", "#" + sec);
}
$$("[data-sec]").forEach((b) => b.onclick = () => go(b.dataset.sec));
document.addEventListener("click", (e) => { const l = e.target.closest("[data-sec-link]"); if (l) { e.preventDefault(); go(l.dataset.secLink); } });

// ------------------------------------------------------------------ overview
async function loadOverview() {
  const [customers, pending, docs, vec, usage] = await Promise.all([
    api("GET", "/customers", null, { quiet: true }).catch(() => []),
    api("GET", "/kyc/submissions?status=SUBMITTED", null, { quiet: true }).catch(() => []),
    api("GET", "/documents", null, { quiet: true }).catch(() => ({ count: "?" })),
    api("GET", "/ai/admin/vector-stats", null, { quiet: true }).catch(() => ({ points_count: "?" })),
    api("GET", "/ai/admin/usage", null, { quiet: true }).catch(() => null)]);
  $("#ov-customers").textContent = customers.length;
  $("#ov-verified").textContent = `${customers.filter((c) => c.kyc_status === "VERIFIED").length} KYC verified`;
  $("#ov-kyc").textContent = pending.length; setKycCount(pending.length);
  $("#ov-docs").textContent = docs.count; $("#ov-chunks").textContent = `${vec.points_count} chunks in the vector DB`;
  $("#ov-cost").textContent = usage ? "$" + usage.blended_cost_per_1000_questions_usd : "-";
  $("#ov-ai").textContent = usage ? `${usage.by_intent.reduce((a, r) => a + r.requests, 0)} AI requests (30 days)` : "";
  loadHealth("#ov-health");
}
function setKycCount(n) { $("#kyc-count").textContent = n; $("#kyc-count").classList.toggle("hidden", !n); }

// ------------------------------------------------------------------ KYC review
async function loadKyc() {
  const status = $("#kyc-filter").value;
  state.kyc = await api("GET", "/kyc/submissions" + (status ? "?status=" + status : ""));
  if (status === "SUBMITTED") setKycCount(state.kyc.length);
  $("#kyc-list").innerHTML = state.kyc.length ? `<table><tr><th>Submitted</th><th>Customer</th><th>Document</th><th>AI check</th><th>Status</th></tr>
    ${state.kyc.map((s) => `<tr class="clickable" data-kyc="${esc(s.id)}"><td>${when(s.submitted_at)}</td><td>${esc(s.full_name)}<div class="muted small">${esc(s.email)}</div></td>
    <td>${esc(s.id_type)} ${esc(s.id_number_masked)}<div class="muted small">${esc(s.document_name)}</div></td><td>${recBadge(s.ai_recommendation)}</td><td>${statusBadge(s.status)}</td></tr>`).join("")}</table>`
    : `<p class="muted">No submissions${status ? " with this status" : ""}.</p>`;
  $("#kyc-detail-card").classList.add("hidden");
}
$("#kyc-filter").onchange = loadKyc;
$("#kyc-list").addEventListener("click", (e) => { const r = e.target.closest("[data-kyc]"); if (r) showKyc(r.dataset.kyc); });
function showKyc(id) {
  const s = state.kyc.find((x) => x.id === id); if (!s) return;
  $$("[data-kyc]").forEach((r) => r.classList.toggle("selected", r.dataset.kyc === id));
  const checks = s.ai_checks.map((c) => `<li class="${c.passed ? "pass" : c.passed === false ? "fail" : "unk"}"><strong>${esc(c.name.replaceAll("_", " "))}</strong> - ${esc(c.detail)}</li>`).join("");
  const decided = s.status !== "SUBMITTED";
  $("#kyc-detail").innerHTML = `
    <div class="grid">
      <div><table class="kv small"><tr><th>Customer</th><td>${esc(s.full_name)}</td></tr><tr><th>Email</th><td>${esc(s.email)}</td></tr>
        <tr><th>Date of birth (profile)</th><td>${esc(s.date_of_birth)}</td></tr><tr><th>Document</th><td>${esc(s.id_type)} ${esc(s.id_number_masked)}</td></tr>
        <tr><th>File</th><td>${esc(s.document_name)} (${(s.size_bytes / 1024).toFixed(1)} KB) <button class="small-btn" id="view-doc">View document</button></td></tr>
        <tr><th>Submitted</th><td>${when(s.submitted_at)}</td></tr>
        ${decided ? `<tr><th>Decision</th><td>${statusBadge(s.status)} ${when(s.reviewed_at)}${s.review_note ? " - " + esc(s.review_note) : ""}</td></tr>` : ""}</table></div>
      <div class="detail"><p>${recBadge(s.ai_recommendation)} <span class="muted small">${s.ai_model_called ? "explanation written by Azure OpenAI from the rule results" : "rule-based explanation"}</span></p>
        <p>${esc(s.ai_summary)}</p><ul class="checks">${checks}</ul></div>
    </div>
    ${decided ? "" : `<div class="stack" style="margin-top:12px">
      <label>Note to the customer (required when rejecting)<textarea id="kyc-note" maxlength="500" placeholder="e.g. The name on the document does not match your profile - please upload your own Aadhaar."></textarea></label>
      <div class="row"><button class="primary" id="approve-btn" ${s.can_approve ? "" : "disabled"} title="${s.can_approve ? "" : "Blocked: every automated check must pass before KYC can be approved"}">Approve KYC</button>
        <button id="reject-btn">Reject - ask customer to resubmit</button></div>
      ${s.can_approve ? "" : `<p class="warn-text small">Approve is blocked because the document did not pass every automated check (pattern, keyword and profile matching). Reject it with a note so the customer can upload a matching document.</p>`}
    </div>`}`;
  $("#kyc-detail-card").classList.remove("hidden");
  $("#view-doc").onclick = async () => {
    const b = await api("GET", `/kyc/submissions/${id}/document`, null, { blob: true });
    window.open(URL.createObjectURL(b), "_blank");
  };
  if (!decided) {
    $("#approve-btn").onclick = () => decide(id, "APPROVE");
    $("#reject-btn").onclick = () => decide(id, "REJECT");
  }
  $("#kyc-detail-card").scrollIntoView({ behavior: "smooth" });
}
async function decide(id, decision) {
  const note = $("#kyc-note").value.trim();
  if (decision === "REJECT" && note.length < 5) { toast("Write a short reason for the customer first.", "error"); return; }
  if (decision === "APPROVE" && !confirm("Approve this customer's KYC?")) return;
  await api("POST", `/kyc/submissions/${id}/decision`, { decision, note: note || null });
  toast(decision === "APPROVE" ? "KYC approved - the customer was notified." : "KYC rejected - the customer was notified.", "ok");
  loadKyc();
}

// ------------------------------------------------------------------ knowledge base
async function loadKnowledge() {
  const [docs, vec] = await Promise.all([api("GET", "/documents"), api("GET", "/ai/admin/vector-stats").catch(() => ({ documents: [] }))]);
  const ing = Object.fromEntries(vec.documents.map((d) => [d.document_name, d]));
  $("#kb").innerHTML = `<p class="muted small">Container <code>${esc(docs.container)}</code> - ${docs.count} documents - ${vec.points_count ?? 0} chunks in collection <code>${esc(vec.collection || "")}</code></p>
    <table><tr><th>Document</th><th class="num">Size</th><th>Uploaded</th><th>In vector DB</th><th>Actions</th></tr>
    ${docs.documents.map((d) => { const v = ing[d.name]; const fresh = v && (!d.sha256 || v.sha256 === d.sha256);
      return `<tr><td><strong>${esc(d.name)}</strong></td><td class="num">${(d.size_bytes / 1024).toFixed(1)} KB</td>
      <td>${when(d.upload_date || d.last_modified)}</td>
      <td>${v ? `${badge(fresh ? "Ingested" : "Changed - re-ingest", fresh ? "ok" : "warn")} ${v.points_in_qdrant} chunks, ${v.pages} pages<div class="muted small">${when(v.ingested_at)}</div>` : badge("Not ingested", "warn")}</td>
      <td class="row"><a class="small-btn" href="#" data-dl="${esc(d.name)}">Download</a><button class="small-btn" data-chunks="${esc(d.name)}">Chunks</button>
      <button class="small-btn" data-reingest="${esc(d.name)}">Re-ingest</button><button class="small-btn" data-del="${esc(d.name)}">Delete</button></td></tr>`; }).join("")}</table>`;
}
$("#kb").addEventListener("click", async (e) => {
  const t = e.target.closest("[data-dl],[data-chunks],[data-reingest],[data-del]"); if (!t) return;
  e.preventDefault();
  if (t.dataset.dl) { const b = await api("GET", `/documents/${encodeURIComponent(t.dataset.dl)}`, null, { blob: true }); window.open(URL.createObjectURL(b), "_blank"); }
  if (t.dataset.chunks) {
    const c = await api("GET", `/ai/admin/chunks?document=${encodeURIComponent(t.dataset.chunks)}&limit=50`);
    $("#chunks").innerHTML = `<p class="muted small">${c.length} chunks of <strong>${esc(t.dataset.chunks)}</strong></p>` + c.map((x) =>
      `<div class="detail" style="margin-bottom:8px"><div class="muted small">page ${esc(x.page)}${x.page_end && x.page_end !== x.page ? "-" + esc(x.page_end) : ""} - ${esc(x.token_count)} tokens - ${esc(String(x.chunk_id).slice(0, 8))}</div>${esc(x.text_preview)}...</div>`).join("");
    $("#chunks-card").classList.remove("hidden"); $("#chunks-card").scrollIntoView({ behavior: "smooth" });
  }
  if (t.dataset.reingest) {
    toast("Re-ingesting " + t.dataset.reingest + "...");
    const r = await api("POST", "/ai/ingest", { document: t.dataset.reingest, force: true });
    toast(`${r.chunks_upserted} chunks upserted`, "ok", "Re-ingested"); loadKnowledge();
  }
  if (t.dataset.del) {
    if (!confirm(`Delete ${t.dataset.del} from Azure Blob? Its chunks are removed from the vector DB and the assistant can no longer cite it.`)) return;
    await api("DELETE", `/documents/${encodeURIComponent(t.dataset.del)}`);
    toast(t.dataset.del + " deleted", "ok"); setTimeout(loadKnowledge, 1500);
  }
});
$("#chunks-close").onclick = () => $("#chunks-card").classList.add("hidden");
$("#kb-refresh").onclick = loadKnowledge;
$("#sync-btn").onclick = async () => {
  toast("Syncing Blob -> vector DB...");
  const r = await api("POST", "/ai/ingest", {});
  toast(`${r.processed.length} processed, ${r.skipped_unchanged.length} unchanged, ${r.chunks_upserted} chunks upserted`, "ok", "Sync complete");
  loadKnowledge();
};
$("#upload-form").onsubmit = async (e) => {
  e.preventDefault();
  const btn = e.submitter || e.target.querySelector("button.primary"); btn.disabled = true;
  try {
    const r = await api("POST", "/documents", new FormData(e.target));
    toast(`${r.blob_path} - ingestion ${r.ingestion}`, "ok", "Uploaded"); e.target.reset();
    loadKnowledge(); setTimeout(loadKnowledge, 5000);
  } finally { btn.disabled = false; }
};

// ------------------------------------------------------------------ customers
async function loadCustomers() {
  const f = $("#cust-filter").value;
  const rows = await api("GET", "/customers" + (f ? "?kyc_status=" + f : ""));
  $("#customers").innerHTML = rows.length ? `<table><tr><th>Name</th><th>Email</th><th>Mobile</th><th>Date of birth</th><th>KYC</th><th>Since</th></tr>
    ${rows.map((c) => `<tr><td>${esc(c.full_name)}</td><td>${esc(c.email)}</td><td>${esc(c.phone_masked)}</td><td>${esc(c.date_of_birth)}</td><td>${statusBadge(c.kyc_status)}</td><td>${when(c.created_at)}</td></tr>`).join("")}</table>`
    : `<p class="muted">No customers.</p>`;
}
$("#cust-filter").onchange = loadCustomers;

// ------------------------------------------------------------------ AI governance
async function loadAi() {
  const u = await api("GET", "/ai/admin/usage");
  $("#usage").innerHTML = `<p>Blended cost per 1,000 questions: <strong>$${u.blended_cost_per_1000_questions_usd}</strong>
    <span class="muted small">(USD per 1M tokens: in $${u.pricing_usd_per_1m_tokens.chat_input}, out $${u.pricing_usd_per_1m_tokens.chat_output}, embedding $${u.pricing_usd_per_1m_tokens.embedding})</span></p>
    <table><tr><th>Intent</th><th class="num">Requests</th><th class="num">Avg prompt</th><th class="num">Avg completion</th><th class="num">Avg embedding</th><th class="num">$ / 1k</th><th class="num">Avg latency</th></tr>
    ${u.by_intent.map((r) => `<tr><td>${esc(r.intent)}</td><td class="num">${r.requests}</td><td class="num">${r.avg_prompt_tokens}</td><td class="num">${r.avg_completion_tokens}</td><td class="num">${r.avg_embedding_tokens}</td><td class="num">${r.cost_per_1000_questions_usd}</td><td class="num">${r.avg_latency_ms} ms</td></tr>`).join("")}</table>`;
  loadAudit();
  const esc_ = await api("GET", "/ai/admin/escalations?limit=50");
  $("#escalations").innerHTML = esc_.length ? `<table><tr><th>Reference</th><th>When</th><th>Reason</th><th>Status</th><th>Masked question</th></tr>
    ${esc_.map((x) => `<tr><td>${esc(x.reference)}</td><td>${when(x.created_at)}</td><td>${esc(x.reason)}</td><td>${esc(x.status)}</td><td>${esc(x.masked_question)}</td></tr>`).join("")}</table>` : `<p class="muted">No escalations.</p>`;
}
async function loadAudit() {
  const o = $("#audit-filter").value;
  const rows = await api("GET", "/ai/admin/audit?limit=60" + (o ? "&outcome=" + o : ""));
  $("#audit").innerHTML = `<table><tr><th>Time</th><th>User</th><th>Intent</th><th>Outcome</th><th>Template</th><th class="num">Tokens</th><th>Sources</th><th>Masked question</th></tr>
  ${rows.map((r) => `<tr><td>${when(r.timestamp)}</td><td>${esc(r.user_id.slice(0, 8))}</td><td>${esc(r.intent)}</td><td>${statusBadge(r.guardrail_outcome)}</td>
  <td>${esc(r.prompt_template ? r.prompt_template + " " + r.prompt_template_version : "-")}</td><td class="num">${r.total_tokens}+${r.embedding_tokens}e</td>
  <td>${esc((r.retrieved_sources || []).map((s) => s.document + " p." + s.page).join(", "))}</td><td>${esc(r.masked_question)}</td></tr>`).join("")}</table>`;
}
$("#audit-filter").onchange = loadAudit;

// ------------------------------------------------------------------ health
async function loadHealth(target) {
  const h = await (await fetch("/health")).json();
  $(target).innerHTML = `<p>Overall: ${statusBadge(h.status)}</p><table><tr><th>Service</th><th>Status</th><th>Dependency checks</th></tr>
  ${Object.entries(h.services).map(([k, v]) => `<tr><td>${esc(k)}</td><td>${statusBadge(v.status)}</td><td>${Object.entries(v.checks || {}).map(([c, s]) => `${esc(c)}: ${statusBadge(s.toUpperCase() === "UP" ? "UP" : "DOWN")}`).join(" ")}</td></tr>`).join("")}</table>`;
}
$("#health-refresh").onclick = () => loadHealth("#health");

// ------------------------------------------------------------------ boot
function start() {
  if (!state.token || !state.user) { $("#login-view").classList.remove("hidden"); return; }
  if (state.user.role !== "ADMIN") { $("#login-view").classList.remove("hidden"); $("#not-admin").classList.remove("hidden"); return; }
  $("#login-view").classList.add("hidden"); $("#app").classList.remove("hidden");
  $("#session").innerHTML = `<a href="/" style="color:#fff">Customer site</a><span>${esc(state.user.full_name)} ${badge("ADMIN")}</span><button id="logout">Sign out</button>`;
  $("#logout").onclick = logout;
  go((location.hash || "#overview").slice(1));
  setInterval(() => api("GET", "/kyc/submissions?status=SUBMITTED", null, { quiet: true }).then((r) => setKycCount(r.length)).catch(() => {}), 30000);
}
start();
