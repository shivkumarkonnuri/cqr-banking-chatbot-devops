// Staff "Token usage" report: fetches /api/reports/tokens once, then
// filters client-side.

let ALL_ROWS = [];

function renderSummary(summary) {
  document.getElementById("statTotalTokens").textContent = summary.total_tokens.toLocaleString();
  document.getElementById("statTotalTokensSub").textContent =
    `${summary.total_prompt_tokens.toLocaleString()} prompt / ${summary.total_completion_tokens.toLocaleString()} completion`;

  document.getElementById("statCaseCount").textContent = summary.case_count;
  document.getElementById("statCaseCountSub").textContent = `Avg ${summary.avg_tokens_per_case.toLocaleString()} tokens / case`;

  document.getElementById("statAccuracy").textContent = summary.accuracy_pct === null ? "—" : `${summary.accuracy_pct}%`;
  document.getElementById("statAccuracySub").textContent =
    summary.decided_count === 0
      ? "No decided cases yet"
      : `${summary.accurate_count} of ${summary.decided_count} decided cases stood without staff correction`;
}

function renderRows(rows) {
  const body = document.getElementById("reportBody");
  const empty = document.getElementById("emptyState");

  if (!rows.length) {
    body.innerHTML = "";
    empty.style.display = "block";
    return;
  }
  empty.style.display = "none";

  body.innerHTML = rows
    .map((r) => {
      let accCell = '<span class="text-muted">Not yet decided</span>';
      if (r.accurate === true) accCell = '<span class="acc-yes"><svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m5 12 4 4L19 6"/></svg> Yes</span>';
      if (r.accurate === false) accCell = '<span class="acc-no"><svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m18 6-12 12M6 6l12 12"/></svg> Overridden by staff</span>';

      return `
        <tr>
          <td><a href="/staff/cases/${r.case_id}">#${r.case_id}</a></td>
          <td>${escapeHtml(r.customer_name)}</td>
          <td>${r.team ? escapeHtml(r.team) : "—"}</td>
          <td><span class="status-badge ${statusClass(r.status)}">${statusLabel(r.status)}</span></td>
          <td>${r.turns}</td>
          <td>${(r.prompt_tokens || 0).toLocaleString()}</td>
          <td>${(r.completion_tokens || 0).toLocaleString()}</td>
          <td class="fw-600">${(r.total_tokens || 0).toLocaleString()}</td>
          <td>${accCell}</td>
        </tr>
      `;
    })
    .join("");
}

function applyFilters() {
  const q = document.getElementById("filterQ").value.trim().toLowerCase();
  const team = document.getElementById("filterTeam").value;

  const filtered = ALL_ROWS.filter((r) => {
    if (team && r.team !== team) return false;
    if (q) {
      const hay = `${r.customer_name} ${r.customer_mobile} ${r.case_id}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
  renderRows(filtered);
}

async function load() {
  try {
    const data = await fetchJSON("/api/reports/tokens");
    ALL_ROWS = data.cases;
    renderSummary(data.summary);
    renderRows(ALL_ROWS);
  } catch (e) {
    document.getElementById("reportBody").innerHTML =
      `<tr><td colspan="9"><div class="error-banner">Couldn't load the report: ${escapeHtml(e.message)}</div></td></tr>`;
  }
}

document.getElementById("filterQ").addEventListener("input", applyFilters);
document.getElementById("filterTeam").addEventListener("change", applyFilters);

load();
