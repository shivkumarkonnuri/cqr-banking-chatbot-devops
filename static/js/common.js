// Shared helpers for the customer/staff CQR portal pages.

function escapeHtml(str) {
  const div = document.createElement("div");
  div.textContent = str == null ? "" : String(str);
  return div.innerHTML;
}

async function fetchJSON(url, options) {
  const res = await fetch(url, options);
  let data = null;
  try {
    data = await res.json();
  } catch (e) {
    data = null;
  }
  if (res.status === 401) {
    window.location.href = "/login/customer";
    throw new Error("Unauthorized");
  }
  if (!res.ok) {
    const msg = (data && data.error) || `Request failed (${res.status})`;
    throw new Error(msg);
  }
  return data;
}

// Display name for the AI case-investigation agent, used by the live
// "activity indicator" while a turn is being processed (see
// case_detail.js / chat_new.js). Keep in sync with AGENT_NAME in
// agent_persona.py — this is a display-only duplicate so the frontend
// doesn't need a round-trip just to know the name.
const AGENT_NAME = "Sherlock";

const STATUS_LABELS = {
  open: "Open",
  needs_customer_input: "Needs your input",
  pending_review: "Pending review",
  escalated: "Escalated",
  closed_no_issue: "Closed — no issue",
  resolved: "Resolved",
};

const STATUS_CLASS = {
  open: "status-open",
  needs_customer_input: "status-waiting",
  pending_review: "status-pending",
  escalated: "status-escalated",
  closed_no_issue: "status-closed",
  resolved: "status-resolved",
};

function statusLabel(status) {
  return STATUS_LABELS[status] || status;
}

function statusClass(status) {
  return STATUS_CLASS[status] || "status-open";
}

function formatTimestamp(ts) {
  if (!ts) return "";
  // SQLite CURRENT_TIMESTAMP is UTC "YYYY-MM-DD HH:MM:SS"
  const iso = ts.includes("T") ? ts : ts.replace(" ", "T") + "Z";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return ts;
  return d.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function truncate(str, n) {
  if (!str) return "";
  return str.length > n ? str.slice(0, n - 1) + "…" : str;
}
