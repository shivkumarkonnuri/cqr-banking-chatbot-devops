(function () {
  const role = document.currentScript.dataset.role; // "customer" | "staff"
  const tbody = document.getElementById("casesTableBody");
  const emptyState = document.getElementById("emptyState");

  function detailUrl(caseId) {
    return (role === "staff" ? "/staff/cases/" : "/customer/cases/") + caseId;
  }

  function renderRow(c) {
    const teamCell = c.team ? `<span class="mini-chip">${escapeHtml(c.team)}</span>` : `<span class="text-muted">—</span>`;
    const customerCell =
      role === "staff"
        ? `<td>
             <div class="table-user">
               <span class="avatar-gen table-user-avatar" data-name="${escapeHtml(c.customer_name)}" data-bg="#7C3AED" data-size="32"></span>
               <div class="table-user-info">
                 <span class="table-user-name">${escapeHtml(c.customer_name)}</span>
                 <span class="table-user-email">${escapeHtml(c.customer_mobile)}</span>
               </div>
             </div>
           </td>`
        : "";
    return `
      <tr>
        ${customerCell}
        <td>
          <div class="fw-600">#${c.id}</div>
          <div class="text-xs text-muted" style="max-width:360px; white-space:normal;">${escapeHtml(truncate(c.query_text, 110))}</div>
        </td>
        <td>${teamCell}</td>
        <td><span class="status-badge ${statusClass(c.status)}">${statusLabel(c.status)}</span></td>
        <td class="text-xs text-muted">${formatTimestamp(c.updated_at)}</td>
        <td>
          <a href="${detailUrl(c.id)}" class="btn-admio btn-ghost btn-icon btn-sm fs-16" title="View"><svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/></svg></a>
        </td>
      </tr>`;
  }

  async function load() {
    let url = "/api/cases";
    if (role === "staff") {
      const params = new URLSearchParams();
      const q = document.getElementById("filterQ").value.trim();
      const status = document.getElementById("filterStatus").value;
      const team = document.getElementById("filterTeam").value;
      if (q) params.set("q", q);
      if (status) params.set("status", status);
      if (team) params.set("team", team);
      const qs = params.toString();
      if (qs) url += "?" + qs;
    }

    try {
      const data = await fetchJSON(url);
      const cases = data.cases || [];
      if (cases.length === 0) {
        tbody.innerHTML = "";
        emptyState.style.display = "block";
      } else {
        emptyState.style.display = "none";
        tbody.innerHTML = cases.map(renderRow).join("");
        if (window.initAvatars) window.initAvatars();
      }
    } catch (err) {
      const cols = role === "staff" ? 6 : 5;
      tbody.innerHTML = `<tr><td colspan="${cols}"><div class="error-banner">${escapeHtml(err.message)}</div></td></tr>`;
    }
  }

  if (role === "staff") {
    let debounceTimer = null;
    document.getElementById("filterQ").addEventListener("input", () => {
      clearTimeout(debounceTimer);
      debounceTimer = setTimeout(load, 250);
    });
    ["filterStatus", "filterTeam"].forEach((id) => {
      document.getElementById(id).addEventListener("change", load);
    });
  }

  load();
})();
