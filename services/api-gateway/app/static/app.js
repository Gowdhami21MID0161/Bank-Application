// Meridian Trust Bank customer UI - vanilla JS, talks only to the api-gateway (/api/...).
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const state = { token: sessionStorage.getItem("token"), user: JSON.parse(sessionStorage.getItem("user") || "null"),
  accounts: [], profile: null, kyc: null, unread: 0, lastNoteIds: null, history: null };
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const inr = (v) => "INR " + Number(v).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const uuid = () => (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(16).slice(2));
const when = (iso) => iso ? new Date(iso).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" }) : "-";
const TYPE_LABEL = { DEPOSIT: "Deposit", WITHDRAWAL: "Withdrawal", TRANSFER_IN: "Money received", TRANSFER_OUT: "Money sent" };
const KYC_LABEL = { PENDING: "Not submitted", SUBMITTED: "Under review", VERIFIED: "Verified", REJECTED: "Rejected" };
const kycBadge = (s) => `<span class="badge ${s === "VERIFIED" ? "ok" : s === "REJECTED" ? "bad" : "warn"}">${esc(KYC_LABEL[s] || s)}</span>`;

// ------------------------------------------------------------------ toasts (top right)
function toast(msg, kind = "info", title = "") {
  const t = document.createElement("div");
  t.className = "toast-item " + kind;
  t.innerHTML = (title ? `<strong>${esc(title)}</strong>` : "") + `<div>${esc(msg)}</div>`;
  t.onclick = () => t.remove();
  $("#toasts").prepend(t);
  setTimeout(() => t.remove(), kind === "error" ? 9000 : 6000);
}

async function api(method, path, body, { raw = false, quiet = false } = {}) {
  const headers = { "X-Correlation-ID": "ui-" + uuid().slice(0, 12) };
  if (state.token) headers.Authorization = "Bearer " + state.token;
  let payload = body;
  if (body && !(body instanceof FormData)) { headers["Content-Type"] = "application/json"; payload = JSON.stringify(body); }
  const res = await fetch("/api" + path, { method, headers, body: payload });
  const data = res.headers.get("content-type")?.includes("json") ? await res.json() : await res.text();
  if (res.status === 401 && state.token) { logout(); throw new Error("Session expired - please sign in again"); }
  if (!res.ok) {
    const msg = data?.error ? data.error.message : `HTTP ${res.status}`;
    if (!quiet) toast(msg, "error", data?.error?.code || "Error");
    const err = new Error(msg); err.status = res.status; err.data = data; err.code = data?.error?.code; throw err;
  }
  return raw ? { data, res } : data;
}
const resultBox = (el, ok, html) => { el.innerHTML = `<div class="result ${ok ? "ok" : "bad"}">${html}</div>`; };

// ------------------------------------------------------------------ auth
$$("[data-auth]").forEach((b) => b.onclick = () => {
  $$("[data-auth]").forEach((x) => x.classList.toggle("active", x === b));
  $("#login-form").classList.toggle("hidden", b.dataset.auth !== "login");
  $("#register-form").classList.toggle("hidden", b.dataset.auth !== "register");
});
function signedIn(r) {
  state.token = r.access_token; state.user = r.user;
  sessionStorage.setItem("token", r.access_token); sessionStorage.setItem("user", JSON.stringify(r.user));
  if (r.user.role === "ADMIN") { location.href = "/admin"; return; }
  start();
}
$("#login-form").onsubmit = async (e) => {
  e.preventDefault();
  signedIn(await api("POST", "/auth/login", Object.fromEntries(new FormData(e.target))));
};
$("#register-form").onsubmit = async (e) => {
  e.preventDefault();
  const f = Object.fromEntries(new FormData(e.target));
  await api("POST", "/auth/register", f);
  toast("Registration complete - signing you in", "ok");
  signedIn(await api("POST", "/auth/login", { email: f.email, password: f.password }));
};
function logout() {
  sessionStorage.clear(); state.token = null; state.user = null; clearInterval(state.poll);
  $("#app-view").classList.add("hidden"); $("#auth-view").classList.remove("hidden"); $("#session").innerHTML = "";
  $("#bell-panel").classList.add("hidden");
}

// ------------------------------------------------------------------ navigation + onboarding locks
function show(view) {
  const tab = $(`[data-view="${view}"]`);
  if (tab?.disabled) { toast(tab.title, "info"); return; }
  $$("[data-view]").forEach((x) => x.classList.toggle("active", x.dataset.view === view));
  $$(".view").forEach((v) => v.classList.add("hidden"));
  $("#view-" + view).classList.remove("hidden");
  ({ dashboard: loadDashboard, notifications: loadNotes, accounts: loadAccounts, profile: loadKyc,
     history: () => state.accounts.length && loadHistory() }[view] || (() => {}))();
}
function updateLocks() {
  const done = { profile: !!state.profile, account: state.accounts.length > 0 };
  const why = { profile: "Create your customer profile first (Profile & KYC)", account: "Open an account first (My accounts)" };
  $$("[data-needs]").forEach((b) => {
    const locked = !done[b.dataset.needs];
    b.disabled = locked; b.classList.toggle("locked", locked); b.title = locked ? why[b.dataset.needs] : "";
  });
  const msg = !state.profile ? "Step 1: create your customer profile in Profile & KYC."
    : !state.accounts.length ? "Step 2: open your first account in My accounts - then Deposit, Transfer and Transactions unlock." : "";
  $("#next-step").textContent = msg; $("#next-step").classList.toggle("hidden", !msg);
}
$$("[data-view]").forEach((b) => b.onclick = () => show(b.dataset.view));
document.addEventListener("click", (e) => {
  const g = e.target.closest("[data-goto]");
  if (g) { e.preventDefault(); show(g.dataset.goto); }
});

// ------------------------------------------------------------------ profile
const PROFILE_FIELDS = ["full_name", "phone", "date_of_birth", "address"];
async function loadProfile() {
  try {
    const p = await api("GET", "/customers/me", null, { quiet: true });
    state.profile = p;
    $("#profile").innerHTML = `<table class="kv"><tr><th>Name</th><td>${esc(p.full_name)}</td></tr><tr><th>Email</th><td>${esc(p.email)}</td></tr>
      <tr><th>Mobile</th><td>${esc(p.phone_masked)}</td></tr><tr><th>Date of birth</th><td>${esc(p.date_of_birth)}</td></tr>
      <tr><th>Address</th><td>${esc(p.address)}</td></tr><tr><th>KYC</th><td>${kycBadge(p.kyc_status)}</td></tr>
      <tr><th>Customer since</th><td>${when(p.created_at)}</td></tr></table>`;
    $("#profile-form").classList.add("hidden"); $("#profile").classList.remove("hidden");
    $("#edit-profile-btn").classList.remove("hidden");
  } catch (e) {
    state.profile = null;
    $("#profile").innerHTML = `<p class="muted">No profile yet.</p>`;
    $("#profile-form").classList.remove("hidden"); $("#edit-profile-btn").classList.add("hidden");
  }
  updateLocks();
}
$("#edit-profile-btn").onclick = () => {
  const f = $("#profile-form"); const p = state.profile;
  f.full_name.value = p.full_name; f.date_of_birth.value = p.date_of_birth; f.address.value = p.address;
  f.phone.value = ""; f.phone.required = false; f.phone.placeholder = `unchanged (ends ${p.phone_last4}) - type a new number to change`;
  $("#profile-submit").textContent = "Save changes"; $("#profile-form-hint").textContent = "Update your personal details.";
  $("#cancel-edit").classList.remove("hidden");
  $("#kyc-reset-warn").classList.toggle("hidden", !["VERIFIED", "SUBMITTED"].includes(p.kyc_status));
  f.classList.remove("hidden"); $("#profile").classList.add("hidden"); $("#edit-profile-btn").classList.add("hidden");
};
$("#cancel-edit").onclick = () => { resetProfileForm(); loadProfile(); };
function resetProfileForm() {
  const f = $("#profile-form"); f.reset(); f.phone.required = true; f.phone.placeholder = "e.g. 9876543210";
  $("#profile-submit").textContent = "Create profile"; $("#cancel-edit").classList.add("hidden"); $("#kyc-reset-warn").classList.add("hidden");
}
$("#profile-form").onsubmit = async (e) => {
  e.preventDefault();
  const f = Object.fromEntries(new FormData(e.target));
  if (state.profile) {
    const body = {};
    PROFILE_FIELDS.forEach((k) => { if (f[k] && f[k] !== state.profile[k]) body[k] = f[k]; });
    if (!Object.keys(body).length) { toast("Nothing changed", "info"); return; }
    const r = await api("PUT", "/customers/me", body);
    toast(r.kyc_reset ? "Details saved. Your name/date of birth changed, so please submit KYC again." : "Details saved", r.kyc_reset ? "info" : "ok");
    resetProfileForm(); await loadProfile(); loadKyc();
  } else {
    await api("POST", "/customers", f);
    toast("Profile created - now open your first account", "ok");
    resetProfileForm(); await loadProfile(); show("accounts");
  }
};

// ------------------------------------------------------------------ KYC
async function loadKyc() {
  if (!state.profile) { $("#kyc-status").innerHTML = `<p class="muted">Create your profile first.</p>`; $("#kyc-form").classList.add("hidden"); return; }
  const k = await api("GET", "/kyc/me", null, { quiet: true }).catch(() => null);
  state.kyc = k;
  if (!k) return;
  const s = k.latest_submission;
  let html = `<p>Status: ${kycBadge(k.kyc_status)}</p>`;
  if (k.kyc_status === "PENDING") html += `<p class="muted small">Submit an identity document to complete KYC.</p>`;
  if (s) {
    const checks = (s.ai_checks || []).map((c) => `<li class="${c.passed ? "pass" : c.passed === false ? "fail" : "unk"}">
      <strong>${esc(c.name.replaceAll("_", " "))}</strong> - ${esc(c.detail)}</li>`).join("");
    html += `<table class="kv small"><tr><th>Document</th><td>${esc(s.id_type)} ${esc(s.id_number_masked)} - ${esc(s.document_name)}</td></tr>
      <tr><th>Submitted</th><td>${when(s.submitted_at)}</td></tr>
      <tr><th>Automated check</th><td>${s.ai_recommendation === "APPROVE" ? '<span class="badge ok">document matches your profile</span>'
        : s.ai_recommendation === "REJECT" ? '<span class="badge bad">document does not match</span>' : '<span class="badge warn">needs manual review</span>'}</td></tr>
      ${s.review_note ? `<tr><th>Bank's note</th><td>${esc(s.review_note)}</td></tr>` : ""}</table>
      <ul class="checks">${checks}</ul>`;
    if (k.kyc_status === "SUBMITTED") html += `<p class="muted small">A bank officer will review it. You'll get a notification when it is decided.${s.ai_recommendation !== "APPROVE" ? " Because the automated check found problems, it cannot be approved - you can submit a better document now." : ""}</p>`;
  }
  $("#kyc-status").innerHTML = html;
  const canSubmit = k.kyc_status !== "VERIFIED" && !(k.kyc_status === "SUBMITTED" && s?.ai_recommendation === "APPROVE");
  $("#kyc-form").classList.toggle("hidden", !canSubmit);
}
$("#kyc-form").onsubmit = async (e) => {
  e.preventDefault();
  const btn = e.submitter || e.target.querySelector("button.primary"); btn.disabled = true; btn.textContent = "Checking document...";
  try {
    const r = await api("POST", "/kyc/me", new FormData(e.target));
    toast(r.ai_recommendation === "APPROVE" ? "Document matches your profile - sent to the bank for approval."
      : "Submitted, but the automated check found problems - see the details.", r.ai_recommendation === "APPROVE" ? "ok" : "info", "KYC submitted");
    e.target.reset(); await loadProfile(); await loadKyc(); refreshUnread();
  } finally { btn.disabled = false; btn.textContent = "Submit KYC"; }
};

// ------------------------------------------------------------------ accounts
async function loadAccounts() {
  state.accounts = await api("GET", "/accounts").catch(() => []);
  const rows = state.accounts.map((a) => `
    <div class="acct"><div><strong>${esc(a.account_number)}</strong><div class="muted small">${esc(a.account_type)} ${a.nickname ? "- " + esc(a.nickname) : ""} - opened ${when(a.created_at)}</div></div>
    <div class="num"><strong>${inr(a.balance)}</strong></div></div>`).join("");
  $("#accounts").innerHTML = rows || `<p class="muted">No accounts yet.</p>`;
  $("#dash-accounts").innerHTML = rows || `<p class="muted">No accounts yet - <a href="#" data-goto="accounts">open one</a>.</p>`;
  $$(".acct-select").forEach((sel) => {
    const keep = sel.value;
    sel.innerHTML = (sel.classList.contains("optional") ? `<option value="">(any)</option>` : "") +
      state.accounts.map((a) => `<option value="${esc(a.account_number)}">${esc(a.account_number)} - ${esc(a.account_type)} (${inr(a.balance)})</option>`).join("");
    if (keep) sel.value = keep;
  });
  renderOwnPicks();
  updateLocks();
  if (!$("#view-history").classList.contains("hidden")) loadHistory();
}
$("#open-form").onsubmit = async (e) => {
  e.preventDefault();
  const f = Object.fromEntries(new FormData(e.target));
  if (!f.nickname) delete f.nickname;
  const first = !state.accounts.length;
  const a = await api("POST", "/accounts", f);
  toast(`Account ${a.account_number} opened` + (first ? " - you can now deposit money" : ""), "ok", `${a.account_type} account`);
  e.target.reset(); await loadAccounts();
};

// ------------------------------------------------------------------ deposit / withdraw
$("#cash-form").onsubmit = async (e) => {
  e.preventDefault();
  const op = e.submitter?.value || "deposit";
  const f = Object.fromEntries(new FormData(e.target));
  if (!f.description) delete f.description;
  try {
    const r = await api("POST", "/transactions/" + op, { ...f, request_id: uuid() }, { quiet: true });
    resultBox($("#cash-result"), true, `${TYPE_LABEL[r.type] || r.type} of <strong>${inr(r.amount)}</strong> done. New balance ${inr(r.balance_after)}.`);
    toast(`${inr(r.amount)} - balance ${inr(r.balance_after)}`, "ok", TYPE_LABEL[r.type] || r.type);
    e.target.amount.value = ""; e.target.description.value = ""; loadAccounts(); watchForNotification();
  } catch (err) { resultBox($("#cash-result"), false, esc(err.message)); }
};

// ------------------------------------------------------------------ transfer (payee check + idempotency)
const newReq = () => { $("#transfer-form [name=request_id]").value = "ui-" + uuid(); };
$("#new-req-btn").onclick = newReq;
let payeeOk = false;
const digitsOnly = (v) => String(v || "").replace(/[\s-]/g, "");
function renderOwnPicks() {
  const from = $("#transfer-form [name=from_account]").value;
  const others = state.accounts.filter((a) => a.account_number !== from);
  const box = $("#own-picks");
  box.classList.toggle("hidden", !others.length);
  box.innerHTML = others.length ? `<span class="muted">To my own account:</span> ` + others.map((a) =>
    `<button type="button" class="small-btn" data-acct="${esc(a.account_number)}">${esc(a.account_number)} (${esc(a.account_type)})</button>`).join(" ") : "";
  box.querySelectorAll("button").forEach((b) => b.onclick = () => {
    $("#transfer-form [name=to_account]").value = b.dataset.acct; checkPayee();
  });
}
async function checkPayee() {
  const num = digitsOnly($("#transfer-form [name=to_account]").value);
  const box = $("#payee"); payeeOk = false; $("#send-btn").disabled = true;
  if (!/^\d{12}$/.test(num)) { box.className = "payee muted small"; box.textContent = !num ? "Enter the payee's 12-digit account number (spaces are fine) - we check it exists before you send."
      : /\D/.test(num) ? "Account numbers contain digits only." : `${num.length}/12 digits`; return; }
  if (num === $("#transfer-form [name=from_account]").value) { box.className = "payee bad small"; box.textContent = "You cannot transfer to the same account."; return; }
  box.className = "payee muted small"; box.textContent = "Checking account...";
  try {
    const p = await api("GET", `/accounts/${num}/payee`, null, { quiet: true });
    payeeOk = true; $("#send-btn").disabled = false;
    box.className = "payee ok small";
    box.innerHTML = `&#10003; Account found: <strong>${esc(p.holder_name_masked)}</strong> - ${esc(p.account_type)}${p.is_own_account ? " (your own account)" : ""}`;
  } catch (err) {
    box.className = "payee bad small";
    box.textContent = err.code === "ACCOUNT_NOT_FOUND"
      ? `No account ${num} exists at this bank. Use a real account number - e.g. your own other account (open one in My accounts) or another registered customer's account.`
      : err.message;
  }
}
$("#transfer-form [name=to_account]").addEventListener("input", checkPayee);
$("#transfer-form [name=from_account]").addEventListener("change", () => { renderOwnPicks(); checkPayee(); });
async function sendTransfer(replayBody = null) {
  const f = replayBody || Object.fromEntries(new FormData($("#transfer-form")));
  if (!f.description) delete f.description;
  f.to_account = digitsOnly(f.to_account);
  if (!replayBody) state.lastBody = f;
  try {
    const r = await api("POST", "/transactions/transfer", f, { quiet: true });
    resultBox($("#transfer-result"), true, r.idempotent_replay
      ? `Same request ID received again - <strong>no second debit</strong>. Original transfer ${esc(r.transfer_id.slice(0, 8))} returned.`
      : `<strong>${inr(r.amount)}</strong> sent to ${esc(r.to_account)}. Reference ${esc(r.transfer_id.slice(0, 8))}.`);
    if (!r.idempotent_replay) {
      toast(`${inr(r.amount)} sent to ${r.to_account}`, "ok", "Transfer successful");
      $("#transfer-form [name=amount]").value = ""; $("#transfer-form [name=description]").value = "";
      newReq(); watchForNotification();
    }
    loadAccounts();
  } catch (err) {
    resultBox($("#transfer-result"), false, `<strong>Transfer failed:</strong> ${esc(err.message)}`);
  }
}
$("#transfer-form").onsubmit = (e) => { e.preventDefault(); if (payeeOk) sendTransfer(); };
$("#replay-btn").onclick = () => {
  // re-send exactly the previous transfer (same request ID) to demonstrate that the bank never debits twice
  if (!state.lastBody) { toast("Send a transfer first, then re-send it to see the duplicate protection.", "info"); return; }
  sendTransfer(state.lastBody);
};

// ------------------------------------------------------------------ transaction history + statements
// dates are the customer's LOCAL calendar days (toISOString() would shift them to UTC - e.g. IST "1 Dec" -> "30 Nov")
const localDate = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
function rangeDates(r) {
  const today = new Date();
  if (r === "") return ["", ""];
  if (r === "today") return [localDate(today), localDate(today)];
  if (r === "month") return [localDate(new Date(today.getFullYear(), today.getMonth(), 1)), localDate(today)];
  const from = new Date(today); from.setDate(from.getDate() - (Number(r) - 1));   // "last 7 days" = today + the 6 days before
  return [localDate(from), localDate(today)];
}
function markRange(r) { $$("[data-range]").forEach((b) => b.classList.toggle("active", b.dataset.range === r)); }
$$("[data-range]").forEach((b) => b.onclick = () => {
  const [from, to] = rangeDates(b.dataset.range);
  const f = $("#history-form"); f.from.value = from; f.to.value = to; markRange(b.dataset.range); loadHistory();
});
let histSeq = 0;
async function loadHistory() {
  const form = $("#history-form");
  const f = Object.fromEntries(new FormData(form));
  if (!f.account_id) { $("#history").innerHTML = `<p class="muted">Open an account first.</p>`; return; }
  const today = localDate(new Date());
  form.to.max = today; form.from.max = f.to || today; form.to.min = f.from || "";
  if (f.from && f.to && f.from > f.to) {
    $("#history").innerHTML = `<p class="result bad">The From date (${esc(f.from)}) is after the To date (${esc(f.to)}). Fix the range to see transactions.</p>`;
    $("#dl-csv").disabled = $("#view-stmt").disabled = true; state.history = null; return;
  }
  const q = new URLSearchParams({ limit: 500, tz_offset: String(-new Date().getTimezoneOffset()) });
  if (f.from) q.set("from", f.from);
  if (f.to) q.set("to", f.to);
  const seq = ++histSeq;
  let s;
  try { s = await api("GET", `/accounts/${encodeURIComponent(f.account_id)}/statement?` + q, null, { quiet: true }); }
  catch (err) { if (seq === histSeq) $("#history").innerHTML = `<p class="result bad">${esc(err.message)}</p>`; return; }
  if (seq !== histSeq) return;   // a newer filter change is already loading
  const needle = (f.q || "").trim().toLowerCase();
  const rows = s.transactions.filter((t) => (!f.type || t.type === f.type) &&
    (!needle || `${t.description || ""} ${t.counterparty_account || ""} ${TYPE_LABEL[t.type] || t.type} ${t.amount}`.toLowerCase().includes(needle)));
  const totalIn = rows.filter((t) => Number(t.signed_amount) > 0).reduce((a, t) => a + Number(t.signed_amount), 0);
  const totalOut = rows.filter((t) => Number(t.signed_amount) < 0).reduce((a, t) => a + Number(t.signed_amount), 0);
  state.history = { ...s, rows, filters: f, totalIn, totalOut };
  const period = f.from || f.to ? ` from ${esc(f.from || "account opening")} to ${esc(f.to || today)}` : "";
  const filtered = f.type || needle ? ` (filtered from ${s.count})` : "";
  $("#history").innerHTML = `<p class="muted small">${rows.length} transaction${rows.length === 1 ? "" : "s"}${period}${filtered}, newest first.
    Money in <span class="pos">${inr(totalIn)}</span>, money out <span class="neg">${inr(totalOut)}</span>. Current balance <strong>${inr(s.current_balance)}</strong></p>`
    + (rows.length ? txnTable(rows) : `<p class="muted">No transactions match these filters.</p>`);
  $("#dl-csv").disabled = $("#view-stmt").disabled = !rows.length;
}
// filters apply as soon as they change (search waits until you stop typing)
let histTimer;
$("#history-form").addEventListener("change", (e) => {
  if (e.target.name === "from" || e.target.name === "to") markRange(null);
  if (e.target.name !== "q") loadHistory();
});
$("#history-form [name=q]").addEventListener("input", () => { clearTimeout(histTimer); histTimer = setTimeout(loadHistory, 300); });
const txnTable = (rows, compact = false) => `<table><tr><th>Date</th><th>Type</th><th>Description</th>${compact ? "" : "<th>Counterparty</th>"}<th class="num">Amount</th><th class="num">Balance</th></tr>
  ${rows.map((t) => `<tr><td>${when(t.date)}</td><td>${esc(TYPE_LABEL[t.type] || t.type)}</td><td>${esc(t.description)}</td>${compact ? "" : `<td>${esc(t.counterparty_account || "-")}</td>`}
  <td class="num ${Number(t.signed_amount) < 0 ? "neg" : "pos"}">${inr(t.signed_amount)}</td><td class="num">${inr(t.running_balance)}</td></tr>`).join("")}</table>`;
$("#history-form").onsubmit = (e) => { e.preventDefault(); clearTimeout(histTimer); loadHistory(); };
$("#dl-csv").onclick = () => {
  const h = state.history; if (!h) return;
  const cell = (v) => `"${String(v ?? "").replaceAll('"', '""')}"`;
  const lines = [["Date", "Type", "Description", "Counterparty", "Amount (INR)", "Running balance (INR)", "Transaction ID"].map(cell).join(",")]
    .concat(h.rows.map((t) => [t.date, TYPE_LABEL[t.type] || t.type, t.description, t.counterparty_account || "", t.signed_amount, t.running_balance, t.transaction_id].map(cell).join(",")));
  const blob = new Blob(["﻿" + lines.join("\r\n")], { type: "text/csv;charset=utf-8" });
  const a = document.createElement("a"); a.href = URL.createObjectURL(blob);
  a.download = `statement-${h.account_number}-${h.filters.from || "start"}-to-${h.filters.to || "today"}.csv`; a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
};
$("#view-stmt").onclick = () => {
  const h = state.history; if (!h) return;
  const w = window.open("", "_blank");
  if (!w) { toast("Allow pop-ups to view the statement", "error"); return; }
  const p = state.profile || {};
  w.document.write(`<!DOCTYPE html><html><head><title>Statement ${esc(h.account_number)}</title><style>
    body{font-family:Segoe UI,Arial,sans-serif;margin:32px;color:#1d2433} h1{margin:0;color:#0b4f8a} table{width:100%;border-collapse:collapse;margin-top:16px;font-size:13px}
    th,td{border-bottom:1px solid #dde3ea;padding:6px 8px;text-align:left} .num{text-align:right} .neg{color:#b42318} .pos{color:#067647}
    .meta{display:flex;justify-content:space-between;margin-top:12px;font-size:14px} .note{margin-top:24px;font-size:11px;color:#667085} @media print{button{display:none}}</style></head><body>
    <button onclick="print()" style="float:right;padding:8px 14px">Print / Save as PDF</button>
    <h1>Meridian Trust Bank</h1><div>Account statement (fictional bank - capstone demo)</div>
    <div class="meta"><div><strong>${esc(p.full_name || "")}</strong><br>${esc(p.address || "")}</div>
    <div>Account <strong>${esc(h.account_number)}</strong><br>Period: ${esc(h.filters.from || "account opening")} to ${esc(h.filters.to || new Date().toISOString().slice(0, 10))}<br>
    Generated ${esc(new Date().toLocaleString("en-IN"))}</div></div>
    <div class="meta"><div>Money in: <span class="pos">${inr(h.totalIn)}</span> &nbsp; Money out: <span class="neg">${inr(h.totalOut)}</span></div><div>Current balance: <strong>${inr(h.current_balance)}</strong></div></div>
    ${txnTable(h.rows)}<p class="note">Computer-generated statement. Amounts in INR. Transactions newest first.</p></body></html>`);
  w.document.close();
};

// ------------------------------------------------------------------ dashboard
async function loadDashboard() {
  $("#welcome").textContent = `Welcome, ${state.profile?.full_name || state.user.full_name}`;
  const total = state.accounts.reduce((a, x) => a + Number(x.balance), 0);
  $("#st-balance").textContent = inr(total);
  $("#st-accounts").textContent = `${state.accounts.length} account${state.accounts.length === 1 ? "" : "s"}`;
  $("#st-kyc").innerHTML = state.profile ? kycBadge(state.profile.kyc_status) : '<span class="badge warn">No profile</span>';
  $("#st-unread").textContent = state.unread;
  // recent transactions across all accounts
  const all = (await Promise.all(state.accounts.map((a) => api("GET", `/accounts/${a.account_number}/statement?limit=10`, null, { quiet: true })
    .then((s) => s.transactions.map((t) => ({ ...t, account: a.account_number }))).catch(() => [])))).flat();
  all.sort((a, b) => b.date.localeCompare(a.date));
  const monthStart = new Date(); monthStart.setDate(1); monthStart.setHours(0, 0, 0, 0);
  const month = all.filter((t) => new Date(t.date) >= monthStart);
  const mIn = month.filter((t) => Number(t.signed_amount) > 0).reduce((a, t) => a + Number(t.signed_amount), 0);
  const mOut = month.filter((t) => Number(t.signed_amount) < 0).reduce((a, t) => a + Number(t.signed_amount), 0);
  $("#st-month").innerHTML = `<span class="pos">+${Math.round(mIn).toLocaleString("en-IN")}</span> / <span class="neg">${Math.round(mOut).toLocaleString("en-IN")}</span>`;
  $("#dash-recent").innerHTML = all.length ? txnTable(all.slice(0, 6), true) : `<p class="muted">No transactions yet.</p>`;
  const steps = [
    [!!state.profile, "Create your customer profile", "profile"],
    [state.accounts.length > 0, "Open a savings or current account", "accounts"],
    [state.profile?.kyc_status === "VERIFIED", state.profile?.kyc_status === "SUBMITTED" ? "KYC submitted - waiting for bank approval" : "Submit KYC (identity document)", "profile"],
    [all.some((t) => t.type === "DEPOSIT"), "Make your first deposit", "cash"],
  ];
  $("#checklist").innerHTML = steps.map(([ok, text, go]) => `<li class="${ok ? "done" : ""}">${ok ? "&#10003;" : "&#9675;"} ${ok ? esc(text) : `<a href="#" data-goto="${go}">${esc(text)}</a>`}</li>`).join("");
  $("#onboarding-card").classList.toggle("hidden", steps.every(([ok]) => ok));
}

// ------------------------------------------------------------------ notifications: bell, badge, read state
function setUnread(n) {
  state.unread = n;
  const b = $("#bell-badge"); if (b) { b.textContent = n > 99 ? "99+" : n; b.classList.toggle("hidden", n === 0); }
  $("#tab-badge").textContent = n; $("#tab-badge").classList.toggle("hidden", n === 0);
  if ($("#st-unread")) $("#st-unread").textContent = n;
  document.title = (n ? `(${n}) ` : "") + "Meridian Trust Bank";
}
async function refreshUnread() {
  try {
    const { unread } = await api("GET", "/notifications/unread-count", null, { quiet: true });
    // pop up notifications that arrived since the last check
    if (state.lastNoteIds && unread > 0) {
      const fresh = (await api("GET", "/notifications?unread_only=true&limit=5", null, { quiet: true })).filter((n) => !state.lastNoteIds.has(n.id));
      fresh.reverse().forEach((n) => { toast(n.message, "note", n.title); state.lastNoteIds.add(n.id); });
    }
    setUnread(unread);
  } catch (e) { /* ignore polling errors */ }
}
async function primeNotes() {
  const notes = await api("GET", "/notifications?limit=50", null, { quiet: true }).catch(() => []);
  state.lastNoteIds = new Set(notes.map((n) => n.id));
}
function watchForNotification() {  // events are async (RabbitMQ) - check a few times right after an action
  [800, 2000, 4000].forEach((ms) => setTimeout(refreshUnread, ms));
}
const noteRow = (n, compact) => `<div class="note-item ${n.is_read ? "" : "unread"}" data-note="${esc(n.id)}">
  <div><strong>${esc(n.title)}</strong> <span class="muted small">${when(n.created_at)}</span><div class="${compact ? "small" : ""}">${esc(n.message)}</div></div>
  ${n.is_read ? "" : `<button class="link-btn mark-read" data-id="${esc(n.id)}">Mark read</button>`}</div>`;
async function loadNotes() {
  const notes = await api("GET", "/notifications?limit=100");
  notes.forEach((n) => state.lastNoteIds?.add(n.id));
  $("#notes").innerHTML = notes.length ? notes.map((n) => noteRow(n)).join("") : `<p class="muted">No notifications yet.</p>`;
  setUnread(notes.filter((n) => !n.is_read).length);
}
async function loadBell() {
  const notes = await api("GET", "/notifications?limit=8", null, { quiet: true }).catch(() => []);
  notes.forEach((n) => state.lastNoteIds?.add(n.id));
  $("#bell-list").innerHTML = notes.length ? notes.map((n) => noteRow(n, true)).join("") : `<p class="muted small pad">No notifications yet.</p>`;
}
document.addEventListener("click", async (e) => {
  const m = e.target.closest(".mark-read");
  if (m) {
    e.stopPropagation();
    const r = await api("POST", `/notifications/${m.dataset.id}/read`);
    setUnread(r.unread);
    $$(`[data-note="${m.dataset.id}"]`).forEach((el) => { el.classList.remove("unread"); el.querySelector(".mark-read")?.remove(); });
    return;
  }
  if (!e.target.closest("#bell-panel") && !e.target.closest("#bell-btn")) $("#bell-panel").classList.add("hidden");
});
async function readAll() {
  const r = await api("POST", "/notifications/read-all");
  setUnread(0); toast(`${r.marked_read} notification(s) marked as read`, "ok");
  $$(".note-item.unread").forEach((el) => { el.classList.remove("unread"); el.querySelector(".mark-read")?.remove(); });
}
$("#read-all").onclick = readAll;
$("#bell-read-all").onclick = readAll;
$("#refresh-notes").onclick = loadNotes;
$("#bell-see-all").onclick = () => { $("#bell-panel").classList.add("hidden"); show("notifications"); };

// ------------------------------------------------------------------ AI assistant
function addMsg(cls, html) {
  const d = document.createElement("div"); d.className = "msg " + cls; d.innerHTML = html;
  $("#chat-log").appendChild(d); $("#chat-log").scrollTop = 1e9; return d;
}
const outcomeBadge = (o) => `<span class="badge ${o === "ALLOWED" ? "ok" : o?.startsWith("BLOCKED") || o === "CONTENT_FILTERED" ? "bad" : "warn"}">${esc(o)}</span>`;
async function ask(text) {
  addMsg("user", esc(text));
  const pending = addMsg("bot", `<span class="muted">Thinking...</span>`);
  try {
    const body = { message: text, mode: $("#chat-mode").value };
    if ($("#chat-account").value) body.account_id = $("#chat-account").value;
    const r = await api("POST", "/ai/chat", body, { quiet: true });
    const g = r.guardrails || {};
    const meta = [];
    meta.push(`Outcome ${outcomeBadge(g.outcome)} ${r.type ? `<span class="badge">${esc(r.type)}</span>` : ""}`);
    if (r.sources?.length) meta.push("Sources: " + r.sources.map((s) => `<code>${esc(s.document)} p.${s.page}</code>`).join(" "));
    if (r.confidence != null) meta.push(`Confidence: ${r.confidence}`);
    if (r.tool_calls?.length) meta.push("Tool calls: " + r.tool_calls.map((c) => `<code>${esc(c.tool)}(${esc(JSON.stringify(c.arguments))}) -> ${esc(c.status)}</code>`).join(" "));
    if (g.pii_masked && Object.keys(g.pii_masked).length) meta.push(`PII masked: ${esc(JSON.stringify(g.pii_masked))} - sent as: <code>${esc(r.masked_question)}</code>`);
    if (g.injection_patterns?.length) meta.push(`Injection patterns: ${esc(g.injection_patterns.join(", "))}`);
    if (r.escalation) meta.push(`Escalated to a human: <code>${esc(r.escalation.reference)}</code>`);
    if (r.usage) meta.push(`Tokens: prompt ${r.usage.prompt_tokens}, completion ${r.usage.completion_tokens}, total ${r.usage.total_tokens}, embedding ${r.usage.embedding_tokens} - est. $${r.usage.estimated_cost_usd}`);
    if (r.model) meta.push(`Template <code>${esc(r.model.prompt_template)}</code> v${esc(r.model.template_semver)}, temperature ${r.model.temperature}, max_tokens ${r.model.max_tokens}`);
    meta.push(`<em>${esc(r.disclaimer)}</em>`);
    pending.innerHTML = `${esc(r.answer)}<div class="meta">${meta.map((m) => `<div>${m}</div>`).join("")}</div>`;
  } catch (e) {
    pending.innerHTML = `<span class="neg">${esc(e.message)}</span>`;
  }
}
$("#chat-form").onsubmit = (e) => { e.preventDefault(); const v = $("#chat-input").value.trim(); if (v) { $("#chat-input").value = ""; ask(v); } };
$$(".chip").forEach((c) => c.onclick = () => ask(c.textContent));

// ------------------------------------------------------------------ boot
async function start() {
  if (state.user.role === "ADMIN") { location.href = "/admin"; return; }
  $("#auth-view").classList.add("hidden"); $("#app-view").classList.remove("hidden");
  $("#session").innerHTML = `<button id="bell-btn" class="bell" title="Notifications" aria-label="Notifications">&#128276;<span id="bell-badge" class="bell-badge hidden">0</span></button>
    <span>${esc(state.user.full_name)}</span><button id="logout">Sign out</button>`;
  $("#logout").onclick = logout;
  $("#bell-btn").onclick = (e) => { e.stopPropagation(); const p = $("#bell-panel"); p.classList.toggle("hidden"); if (!p.classList.contains("hidden")) loadBell(); };
  newReq();
  state.profile = null; state.accounts = [];
  await loadProfile();
  await loadAccounts();
  await primeNotes(); await refreshUnread();
  clearInterval(state.poll); state.poll = setInterval(refreshUnread, 15000);
  show(!state.profile ? "profile" : "dashboard");
}
if (state.token && state.user) start();
