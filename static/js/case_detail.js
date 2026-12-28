(function () {
  const role = document.currentScript.dataset.role; // "customer" | "staff"
  const root = document.getElementById("caseRoot");
  const caseId = root.dataset.caseId;
  const displayName = root.dataset.displayName || (role === "staff" ? "Staff" : "You");

  const caseTitle = document.getElementById("caseTitle");
  const statusBadge = document.getElementById("statusBadge");
  const teamLine = document.getElementById("teamLine");
  const timeline = document.getElementById("timeline");
  const replyBox = document.getElementById("replyBox");
  const replyForm = document.getElementById("replyForm");
  const replyText = document.getElementById("replyText");
  const closedNote = document.getElementById("closedNote");

  const TERMINAL = new Set(["closed_no_issue", "resolved"]);

  // --- Live activity indicator -------------------------------------
  // While a turn is processing (potentially several seconds across
  // multiple LLM/tool calls), poll the same events endpoint the
  // timeline already uses to find out — in near-real time — which real
  // tool the agent is currently calling, and show it as
  // "Sherlock is fetching your recent transactions…" etc. This reflects
  // actual backend activity (see agent_persona.py), not a fake/generic
  // spinner. Falls back to a generic message if polling hasn't found a
  // tool_call yet.
  let lastEventId = 0;

  function activityBubbleHtml(text) {
    return `
      <div class="chat-message ai-message" id="activityRow">
        <div class="chat-avatar ai-avatar ai-avatar-active"><svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 18V5"/><path d="M15 13a4.17 4.17 0 0 1-3-4 4.17 4.17 0 0 1-3 4"/><path d="M17.6 6.5a3 3 0 0 0-5.6-1.5 3 3 0 0 0-5.6 1.5A3.5 3.5 0 0 0 6 13.5 3.5 3.5 0 0 0 9 19h6a3.5 3.5 0 0 0 3-5.5 3.5 3.5 0 0 0-.4-7Z"/></svg></div>
        <div>
          <div class="typing-indicator ai-orb-indicator">
            <span class="ai-orb"><span class="ai-orb-ring"></span><span class="ai-orb-ring"></span><span class="ai-orb-core"></span></span>
            <span class="activity-text">${escapeHtml(text)}</span>
          </div>
        </div>
      </div>`;
  }

  function showActivity(text) {
    let row = document.getElementById("activityRow");
    if (!row) {
      timeline.insertAdjacentHTML("beforeend", activityBubbleHtml(text));
      timeline.scrollTop = timeline.scrollHeight;
    } else {
      const label = row.querySelector(".activity-text");
      if (label) label.textContent = text;
    }
  }

  function removeActivity() {
    const row = document.getElementById("activityRow");
    if (row) row.remove();
  }

  function startActivityPolling(afterId) {
    showActivity(`${AGENT_NAME} is reading your message…`);
    return setInterval(async () => {
      try {
        const data = await fetchJSON(`/api/cases/${caseId}/events`);
        const newEvents = data.events.filter((e) => e.id > afterId);
        const lastToolCall = [...newEvents].reverse().find((e) => e.event_type === "tool_call");
        const lastPolicy = [...newEvents].reverse().find((e) => e.event_type === "policy_override");
        if (lastPolicy) {
          showActivity(`${AGENT_NAME} is double-checking this against a few hard bank rules…`);
        } else if (lastToolCall) {
          const activity = (lastToolCall.content && lastToolCall.content.activity) || "looking into your case";
          showActivity(`${AGENT_NAME} is ${activity}…`);
        }
      } catch (e) {
        // Polling is best-effort — a failed poll just means the
        // indicator doesn't update this tick; the main request will
        // still resolve normally.
      }
    }, 900);
  }

  function toolArgsSummary(tool, args) {
    if (!args) return "";
    if (tool === "get_transactions" || tool === "get_fraud_checks" || tool === "get_card_requests" || tool === "get_loan_events" || tool === "get_disputes") {
      return args.limit ? `limit=${args.limit}` : "";
    }
    if (tool === "escalate_case") return args.team ? `team=${args.team}` : "";
    return "";
  }

  function toolResultSummary(tool, result) {
    if (result && typeof result === "object" && !Array.isArray(result) && result.error) return `error — ${result.error}`;
    switch (tool) {
      case "get_transactions":
        return Array.isArray(result) ? `${result.length} transaction(s) retrieved` : "retrieved";
      case "get_bank_policies":
        return Array.isArray(result) ? `${result.length} active polic${result.length === 1 ? "y" : "ies"} retrieved` : "retrieved";
      case "get_fraud_checks":
        return Array.isArray(result) ? `${result.length} fraud check(s) retrieved` : "retrieved";
      case "get_card_requests":
        return Array.isArray(result) ? `${result.length} card request(s) retrieved` : "retrieved";
      case "get_loan_events":
        return Array.isArray(result) ? `${result.length} loan event(s) retrieved` : "retrieved";
      case "get_disputes":
        return Array.isArray(result) ? `${result.length} dispute(s) retrieved` : "retrieved";
      case "ask_customer":
        return "clarifying question queued";
      case "escalate_case":
        return result.team ? `routed to ${result.team}` : "routed";
      case "close_case":
        return "closed as no issue";
      default:
        return "done";
    }
  }

  function userBubble(text) {
    return `
      <div class="chat-message user-message">
        <div><div class="chat-bubble">${escapeHtml(text)}</div></div>
        <span class="avatar-gen chat-avatar user-avatar" data-name="${escapeHtml(displayName)}" data-bg="#7C3AED" data-size="36"></span>
      </div>`;
  }

  function aiBubble(text) {
    return `
      <div class="chat-message ai-message">
        <div class="chat-avatar ai-avatar" title="${AGENT_NAME}"><svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 18V5"/><path d="M15 13a4.17 4.17 0 0 1-3-4 4.17 4.17 0 0 1-3 4"/><path d="M17.6 6.5a3 3 0 0 0-5.6-1.5 3 3 0 0 0-5.6 1.5A3.5 3.5 0 0 0 6 13.5 3.5 3.5 0 0 0 9 19h6a3.5 3.5 0 0 0 3-5.5 3.5 3.5 0 0 0-.4-7Z"/></svg></div>
        <div>
          <div class="chat-bubble">${escapeHtml(text)}</div>
          <span class="chat-time">${AGENT_NAME} · CQR Assistant ${window.CQRVoice ? window.CQRVoice.speakButtonHtml() : ""}</span>
        </div>
      </div>`;
  }

  function renderEvent(ev) {
    const c = ev.content || {};
    if (ev.event_type === "customer_message") return userBubble(c.text);
    if (ev.event_type === "agent_message") return aiBubble(c.text);

    if (ev.event_type === "staff_override") {
      if (role === "staff") {
        return `<div class="override-note">
          <strong>${escapeHtml(c.staff)}</strong> updated this case
          ${c.old_status !== c.new_status ? ` · status ${escapeHtml(statusLabel(c.old_status))} &rarr; ${escapeHtml(statusLabel(c.new_status))}` : ""}
          ${c.old_team !== c.new_team ? ` · team ${escapeHtml(c.old_team || "—")} &rarr; ${escapeHtml(c.new_team || "—")}` : ""}
          ${c.note ? `<div class="override-note-text">"${escapeHtml(c.note)}"</div>` : ""}
          <div class="override-note-time">${formatTimestamp(ev.created_at)}</div>
        </div>`;
      }
      const isResolved = c.new_status === "resolved";
      return `<div class="override-note${isResolved ? " override-resolved" : ""}">
        ${isResolved ? `<svg class="resolved-illustration" viewBox="0 0 44 44" fill="none" aria-hidden="true"><circle cx="22" cy="22" r="19" stroke="currentColor" stroke-width="2"/><path d="m12 22 7 7 14-15" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/></svg>` : ""}
        <div>This case was reviewed and updated by our support team.
        ${c.customer_note ? `<div class="override-note-text">${escapeHtml(c.customer_note)}</div>` : ""}
        <div class="override-note-time">${formatTimestamp(ev.created_at)}</div></div>
      </div>`;
    }

    if (ev.event_type === "pending_decision") {
      if (role !== "staff") return "";
      const teamText = c.proposed_team ? ` &rarr; ${escapeHtml(c.proposed_team)}` : "";
      return `<div class="override-note pending-review-note">
        <strong>Agent proposal (awaiting your review):</strong> ${escapeHtml(statusLabel(c.proposed_status))}${teamText}
        ${c.reason ? `<div class="override-note-text">"${escapeHtml(c.reason)}"</div>` : ""}
        ${c.category ? `<div class="text-xs text-muted mt-1">Category: ${escapeHtml(c.category)}</div>` : ""}
        <div class="override-note-time">${formatTimestamp(ev.created_at)}</div>
      </div>`;
    }

    if (ev.event_type === "policy_override" && role === "staff") {
      return `<div class="ledger-row">
        <span class="ledger-dot policy"></span>
        <span class="ledger-text">&rarr; policy rule <span class="tool-name">${escapeHtml(c.rule)}</span> forced escalation to ${escapeHtml(c.forced_team)} (agent had called <span class="tool-name">${escapeHtml(c.original_decision)}</span>)</span>
      </div>`;
    }

    if (ev.event_type === "case_approved") {
      if (role === "staff") {
        return `<div class="override-note">
          <strong>${escapeHtml(c.staff)}</strong> approved this case
          &middot; ${escapeHtml(statusLabel(c.approved_status))}${c.approved_team ? " &rarr; " + escapeHtml(c.approved_team) : ""}
          ${c.note ? `<div class="override-note-text">"${escapeHtml(c.note)}"</div>` : ""}
          <div class="override-note-time">${formatTimestamp(ev.created_at)}</div>
        </div>`;
      }
      return `<div class="override-note">This case was reviewed and confirmed by our support team.
        <div class="override-note-time">${formatTimestamp(ev.created_at)}</div></div>`;
    }

    if (ev.event_type === "injection_flagged" && role === "staff") {
      return `<div class="ledger-row">
        <span class="ledger-dot audit"></span>
        <span class="ledger-text">&rarr; this message was flagged for possible prompt-injection phrasing (still sent to the LLM, wrapped as data only)</span>
      </div>`;
    }

    if (ev.event_type === "llm_audit" && role === "staff") {
      return `<div class="ledger-row">
        <span class="ledger-dot audit"></span>
        <span class="ledger-text">&rarr; sent to LLM (redacted): <em>${escapeHtml(c.sent_to_llm || "")}</em></span>
      </div>`;
    }
    if (ev.event_type === "tool_call" && role === "staff") {
      const args = toolArgsSummary(c.tool, c.args);
      return `<div class="ledger-row">
        <span class="ledger-dot tool_call"></span>
        <span class="ledger-text"><span class="tool-name">${escapeHtml(c.tool)}</span>${args ? " · " + escapeHtml(args) : ""}</span>
      </div>`;
    }
    if (ev.event_type === "tool_result" && role === "staff") {
      const wasRedacted = JSON.stringify(c.result) !== JSON.stringify(c.sent_to_llm);
      return `<div class="ledger-row">
        <span class="ledger-dot tool_result"></span>
        <span class="ledger-text">&rarr; ${escapeHtml(toolResultSummary(c.tool, c.result))}${wasRedacted ? ' <span class="redacted-badge" title="Some values were masked before this result was sent to the LLM">PII redacted before send</span>' : ""}</span>
      </div>`;
    }
    return "";
  }

  function renderCustomerCard(customer) {
    const el = document.getElementById("customerCardBody");
    if (!el || !customer) return;
    el.innerHTML = `
      <div class="customer-mini">
        <span class="avatar-gen" data-name="${escapeHtml(customer.name)}" data-bg="#7C3AED" data-size="40"></span>
        <div>
          <div class="cm-name">${escapeHtml(customer.name)}</div>
          <div class="cm-segment">${escapeHtml(customer.segment || "N/A")}</div>
        </div>
      </div>
      <div class="info-kv"><span class="k">Mobile</span><span class="v">${escapeHtml(customer.mobile)}</span></div>
      <div class="info-kv"><span class="k">Account</span><span class="v">${escapeHtml(customer.account_no)}</span></div>
      <div class="info-kv"><span class="k">Email</span><span class="v">${escapeHtml(customer.email || "—")}</span></div>`;
    if (window.initAvatars) window.initAvatars();
  }

  function updateHeader(caseObj) {
    statusBadge.className = `status-badge ${statusClass(caseObj.status)}`;
    statusBadge.textContent = statusLabel(caseObj.status);
    if (caseObj.team) {
      teamLine.style.display = "block";
      teamLine.textContent = `Routed to: ${caseObj.team} team`;
    } else {
      teamLine.style.display = "none";
    }

    const isTerminal = TERMINAL.has(caseObj.status);
    if (isTerminal) {
      replyBox.style.display = "none";
      if (closedNote) {
        closedNote.style.display = "block";
        closedNote.innerHTML = `
          <div class="empty-icon"><svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="m8 12 3 3 5-6"/></svg></div>
          <div class="empty-title">${caseObj.status === "resolved" ? "This case has been resolved." : "This case is closed — no issue was found."}</div>`;
      }
    } else {
      replyBox.style.display = "block";
      if (closedNote) closedNote.style.display = "none";
      replyText.placeholder =
        caseObj.status === "needs_customer_input"
          ? "Reply with the details requested above…"
          : caseObj.status === "pending_review"
          ? "This case is under review — you can still add details if needed…"
          : role === "staff"
          ? "Reply on the customer's behalf / add more context…"
          : "Add more details…";
    }

    if (role === "staff") {
      const approvalCard = document.getElementById("approvalCard");
      if (approvalCard) {
        approvalCard.style.display = caseObj.status === "pending_review" ? "block" : "none";
      }
    }
  }

  async function load() {
    const data = await fetchJSON(`/api/cases/${caseId}/events`);
    updateHeader(data.case);
    timeline.innerHTML = data.events.map(renderEvent).join("");
    timeline.scrollTop = timeline.scrollHeight;
    if (window.CQRVoice) window.CQRVoice.wireSpeakButtons(timeline);
    if (data.events.length) {
      lastEventId = Math.max(...data.events.map((e) => e.id));
    }
    if (window.initAvatars) window.initAvatars();
    if (role === "staff") {
      renderCustomerCard(data.customer);
      const os = document.getElementById("overrideStatus");
      const ot = document.getElementById("overrideTeam");
      if (os) os.value = "";
      if (ot) ot.value = "";
    }
    return data;
  }

  function autosize(el) {
    el.style.height = "auto";
    el.style.height = Math.min(el.scrollHeight, 160) + "px";
  }
  replyText.addEventListener("input", () => autosize(replyText));
  replyText.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      replyForm.requestSubmit();
    }
  });

  if (window.CQRVoice) {
    window.CQRVoice.attachMic(document.getElementById("replyMicBtn"), replyText);
  }

  replyForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = replyText.value.trim();
    if (!text) return;
    const btn = replyForm.querySelector("button");
    btn.disabled = true;
    const afterId = lastEventId;
    const pollHandle = startActivityPolling(afterId);
    try {
      await fetchJSON(`/api/cases/${caseId}/reply`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: text }),
      });
      replyText.value = "";
      autosize(replyText);
    } catch (err) {
      alert(err.message);
    } finally {
      clearInterval(pollHandle);
      removeActivity();
      await load();
      btn.disabled = false;
    }
  });

  if (role === "staff") {
    const approveBtn = document.getElementById("approveBtn");
    const approveMsg = document.getElementById("approveMsg");
    if (approveBtn) {
      approveBtn.addEventListener("click", async () => {
        approveBtn.disabled = true;
        try {
          await fetchJSON(`/api/cases/${caseId}/approve`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({}),
          });
          if (approveMsg) {
            approveMsg.textContent = "Approved — the customer can now see the outcome.";
            approveMsg.className = "text-xs mt-2 text-success";
          }
          await load();
        } catch (err) {
          if (approveMsg) {
            approveMsg.textContent = err.message;
            approveMsg.className = "text-xs mt-2 text-danger";
          }
        } finally {
          approveBtn.disabled = false;
        }
      });
    }

    const overrideForm = document.getElementById("overrideForm");
    const overrideMsg = document.getElementById("overrideMsg");
    overrideForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const status = document.getElementById("overrideStatus").value;
      const team = document.getElementById("overrideTeam").value;
      const note = document.getElementById("overrideNote").value.trim();
      if (!status && !team) {
        overrideMsg.textContent = "Choose a status and/or team to change.";
        overrideMsg.className = "text-xs mt-2 text-danger";
        return;
      }
      const body = {};
      if (status) body.status = status;
      if (team) body.team = team;
      if (note) body.note = note;
      try {
        await fetchJSON(`/api/cases/${caseId}/override`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        overrideMsg.textContent = "Override applied.";
        overrideMsg.className = "text-xs mt-2 text-success";
        document.getElementById("overrideNote").value = "";
        await load();
      } catch (err) {
        overrideMsg.textContent = err.message;
        overrideMsg.className = "text-xs mt-2 text-danger";
      }
    });
  }

  load().catch((err) => {
    timeline.innerHTML = `<div class="error-banner">${escapeHtml(err.message)}</div>`;
  });
})();
