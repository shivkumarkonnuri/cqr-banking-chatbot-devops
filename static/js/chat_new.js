(function () {
  const root = document.getElementById("chatRoot");
  const role = root.dataset.role; // "customer" | "staff"
  const displayName = root.dataset.displayName || (role === "staff" ? "Staff" : "You");

  const messages = document.getElementById("chatMessages");
  const input = document.getElementById("chatInput");
  const sendBtn = document.getElementById("chatSendBtn");
  const caseLine = document.getElementById("chatCaseLine");
  const suggestedPrompts = document.getElementById("suggestedPrompts");

  const TERMINAL = new Set(["closed_no_issue", "resolved"]);

  let caseId = null;
  let customerId = null; // staff only, set once a customer is picked
  let closed = false;
  let lastEventId = 0;

  // Generic, cycling phrases shown only for the very first message of a
  // brand-new case — there's no case_id yet at that point, so there's
  // nothing real to poll for progress on. Every later message in the
  // same case uses the real, live activity indicator below instead
  // (see startActivityPolling), which reflects the agent's actual tool
  // calls rather than a generic animation.
  const FIRST_MESSAGE_PHRASES = [
    `${AGENT_NAME} is reading your message…`,
    `${AGENT_NAME} is looking into your account…`,
    `${AGENT_NAME} is checking the right department…`,
    `${AGENT_NAME} is putting together a response…`,
  ];

  function scrollToBottom() {
    messages.scrollTop = messages.scrollHeight;
  }

  function appendUserMessage(text) {
    const row = document.createElement("div");
    row.className = "chat-message user-message";
    row.innerHTML = `
      <div>
        <div class="chat-bubble">${escapeHtml(text)}</div>
        <span class="chat-time">Just now</span>
      </div>
      <span class="avatar-gen chat-avatar user-avatar" data-name="${escapeHtml(displayName)}" data-bg="#7C3AED" data-size="36"></span>
    `;
    messages.appendChild(row);
    if (window.initAvatars) window.initAvatars();
    scrollToBottom();
  }

  function appendTyping(initialText) {
    const row = document.createElement("div");
    row.className = "chat-message ai-message";
    row.innerHTML = `
      <div class="chat-avatar ai-avatar ai-avatar-active"><svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 18V5"/><path d="M15 13a4.17 4.17 0 0 1-3-4 4.17 4.17 0 0 1-3 4"/><path d="M17.6 6.5a3 3 0 0 0-5.6-1.5 3 3 0 0 0-5.6 1.5A3.5 3.5 0 0 0 6 13.5 3.5 3.5 0 0 0 9 19h6a3.5 3.5 0 0 0 3-5.5 3.5 3.5 0 0 0-.4-7Z"/></svg></div>
      <div class="typing-indicator ai-orb-indicator">
        <span class="ai-orb"><span class="ai-orb-ring"></span><span class="ai-orb-ring"></span><span class="ai-orb-core"></span></span>
        <span class="activity-text">${escapeHtml(initialText || "")}</span>
      </div>
    `;
    messages.appendChild(row);
    scrollToBottom();
    return row;
  }

  function updateTyping(row, text) {
    if (!row) return;
    const label = row.querySelector(".activity-text");
    if (label) label.textContent = text;
  }

  // For the very first message of a case (no case_id yet to poll
  // against): cycle through a few generic, honest phrases so the
  // customer isn't staring at silent dots for several seconds.
  function startFirstMessageCycle(row) {
    let i = 0;
    updateTyping(row, FIRST_MESSAGE_PHRASES[0]);
    return setInterval(() => {
      i = (i + 1) % FIRST_MESSAGE_PHRASES.length;
      updateTyping(row, FIRST_MESSAGE_PHRASES[i]);
    }, 1400);
  }

  // For every message after the first (case_id already exists): poll
  // the real case events and show the agent's actual current tool call,
  // e.g. "Sherlock is fetching your recent transactions…" — reflects
  // real backend activity (see agent_persona.py), not a generic cycle.
  function startActivityPolling(row, afterId) {
    updateTyping(row, `${AGENT_NAME} is reading your message…`);
    return setInterval(async () => {
      try {
        const data = await fetchJSON(`/api/cases/${caseId}/events`);
        const newEvents = data.events.filter((ev) => ev.id > afterId);
        const lastPolicy = [...newEvents].reverse().find((ev) => ev.event_type === "policy_override");
        const lastToolCall = [...newEvents].reverse().find((ev) => ev.event_type === "tool_call");
        if (lastPolicy) {
          updateTyping(row, `${AGENT_NAME} is double-checking this against a few hard bank rules…`);
        } else if (lastToolCall) {
          const activity = (lastToolCall.content && lastToolCall.content.activity) || "looking into your case";
          updateTyping(row, `${AGENT_NAME} is ${activity}…`);
        }
      } catch (e) {
        // Best-effort — a failed poll just skips this tick.
      }
    }, 900);
  }

  function appendAIMessage(text, meta) {
    const row = document.createElement("div");
    row.className = "chat-message ai-message";
    const badge = meta && meta.status
      ? `<span class="status-badge ${statusClass(meta.status)}" style="margin-top:8px; display:inline-flex;">${statusLabel(meta.status)}${meta.team ? " · " + escapeHtml(meta.team) : ""}</span><br>`
      : "";
    row.innerHTML = `
      <div class="chat-avatar ai-avatar"><svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 18V5"/><path d="M15 13a4.17 4.17 0 0 1-3-4 4.17 4.17 0 0 1-3 4"/><path d="M17.6 6.5a3 3 0 0 0-5.6-1.5 3 3 0 0 0-5.6 1.5A3.5 3.5 0 0 0 6 13.5 3.5 3.5 0 0 0 9 19h6a3.5 3.5 0 0 0 3-5.5 3.5 3.5 0 0 0-.4-7Z"/></svg></div>
      <div>
        <div class="chat-bubble">${escapeHtml(text)}</div>
        ${badge}
        <span class="chat-time">Just now · ${AGENT_NAME}, CQR Assistant ${window.CQRVoice ? window.CQRVoice.speakButtonHtml() : ""}</span>
      </div>
    `;
    messages.appendChild(row);
    scrollToBottom();
    if (window.CQRVoice) {
      window.CQRVoice.wireSpeakButtons(row);
      if (window.CQRVoice.autoSpeakEnabled()) {
        const btn = row.querySelector(".speak-btn");
        if (btn) btn.click();
      }
    }
  }

  function appendErrorMessage(text) {
    const row = document.createElement("div");
    row.className = "chat-message ai-message";
    row.innerHTML = `
      <div class="chat-avatar ai-avatar"><svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m10.3 3.9-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.7-3.1l-8-14a2 2 0 0 0-3.4 0Z"/><path d="M12 9v4m0 4h.01"/></svg></div>
      <div><div class="chat-bubble error-banner" style="margin-top:0;">${escapeHtml(text)}</div></div>
    `;
    messages.appendChild(row);
    scrollToBottom();
  }

  function updateCaseLine(status) {
    if (!caseId) {
      caseLine.innerHTML = "";
      return;
    }
    const base = role === "staff" ? "/staff/cases/" : "/customer/cases/";
    caseLine.innerHTML = `Case #${caseId} · <a href="${base}${caseId}">View full case &amp; audit trail &rarr;</a>`;
  }

  function autosize() {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 160) + "px";
  }

  function lockInput(locked, placeholder) {
    input.disabled = locked;
    sendBtn.disabled = locked;
    if (placeholder) input.placeholder = placeholder;
  }

  async function send() {
    const text = input.value.trim();
    if (!text || closed) return;
    if (role === "staff" && !customerId) return;

    appendUserMessage(text);
    input.value = "";
    autosize();
    if (suggestedPrompts) suggestedPrompts.style.display = "none";

    lockInput(true);
    const wasFirstMessage = !caseId;
    const afterId = lastEventId;
    const typingRow = appendTyping();
    const cycleHandle = wasFirstMessage ? startFirstMessageCycle(typingRow) : startActivityPolling(typingRow, afterId);

    try {
      let data;
      if (!caseId) {
        const body = { query_text: text };
        if (role === "staff") body.customer_id = customerId;
        data = await fetchJSON("/api/cases", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        caseId = data.case_id;
      } else {
        data = await fetchJSON(`/api/cases/${caseId}/reply`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ message: text }),
        });
      }

      clearInterval(cycleHandle);
      typingRow.remove();
      appendAIMessage(data.reply, { status: data.status, team: data.team });
      updateCaseLine(data.status);

      // Refresh the high-water mark from the real event log so the next
      // message's activity indicator only reports genuinely new events.
      try {
        const events = await fetchJSON(`/api/cases/${caseId}/events`);
        if (events.events && events.events.length) {
          lastEventId = Math.max(...events.events.map((ev) => ev.id));
        }
      } catch (e) {
        // Non-critical — worst case the next indicator starts from 0.
      }

      if (TERMINAL.has(data.status)) {
        closed = true;
        lockInput(true, "This case is closed.");
      } else {
        lockInput(false, "Add more details…");
        input.focus();
      }
    } catch (err) {
      clearInterval(cycleHandle);
      typingRow.remove();
      appendErrorMessage(err.message);
      lockInput(closed);
    }
  }

  sendBtn.addEventListener("click", send);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  });
  input.addEventListener("input", autosize);

  // --- Voice: mic (STT into the input) + read-aloud toggle (TTS) -------
  if (window.CQRVoice) {
    const micBtn = document.getElementById("chatMicBtn");
    window.CQRVoice.attachMic(micBtn, input);

    const autoSpeakToggle = document.getElementById("autoSpeakToggle");
    if (autoSpeakToggle) {
      autoSpeakToggle.checked = window.CQRVoice.autoSpeakEnabled();
      autoSpeakToggle.addEventListener("change", () => {
        window.CQRVoice.setAutoSpeak(autoSpeakToggle.checked);
      });
    }
  }

  if (suggestedPrompts) {
    suggestedPrompts.querySelectorAll(".prompt-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        input.value = chip.dataset.prompt || chip.textContent.trim();
        autosize();
        input.focus();
      });
    });
  }

  // --- Staff-only: customer search before the chat unlocks --------------
  if (role === "staff") {
    const searchInput = document.getElementById("customerSearch");
    const searchResults = document.getElementById("searchResults");
    const selectedCustomer = document.getElementById("selectedCustomer");
    let debounceTimer = null;

    searchInput.addEventListener("input", () => {
      clearTimeout(debounceTimer);
      const q = searchInput.value.trim();
      if (!q) {
        searchResults.innerHTML = "";
        return;
      }
      debounceTimer = setTimeout(async () => {
        try {
          const data = await fetchJSON(`/api/customers/search?q=${encodeURIComponent(q)}`);
          renderResults(data.customers || []);
        } catch (e) {
          searchResults.innerHTML = "";
        }
      }, 250);
    });

    function renderResults(customers) {
      if (customers.length === 0) {
        searchResults.innerHTML = `<div class="search-empty">No matches</div>`;
        return;
      }
      searchResults.innerHTML = customers
        .map(
          (c) => `
        <div class="search-row" data-id="${c.id}" data-name="${escapeHtml(c.name)}" data-mobile="${escapeHtml(c.mobile)}" data-segment="${escapeHtml(c.segment || "")}">
          <span class="sr-name">${escapeHtml(c.name)}</span>
          <span class="sr-meta">${escapeHtml(c.mobile)} · ${escapeHtml(c.segment || "N/A")}</span>
        </div>`
        )
        .join("");

      searchResults.querySelectorAll(".search-row").forEach((row) => {
        row.addEventListener("click", () => {
          customerId = parseInt(row.dataset.id, 10);
          selectedCustomer.style.display = "flex";
          selectedCustomer.innerHTML = `
            <div>
              <div class="sc-name">${row.dataset.name}</div>
              <div class="sc-meta">${row.dataset.mobile} · ${row.dataset.segment || "N/A"}</div>
            </div>
            <button type="button" class="sc-clear" id="scClear">Change</button>`;
          document.getElementById("scClear").addEventListener("click", () => {
            if (caseId) return; // don't let the customer change mid-conversation
            customerId = null;
            selectedCustomer.style.display = "none";
            lockInput(true, "Select a customer first…");
          });
          searchResults.innerHTML = "";
          searchInput.value = "";
          document.getElementById("customerSearch").closest(".customer-search-card").querySelector(".form-label").scrollIntoView({ behavior: "smooth", block: "nearest" });
          lockInput(false, "Describe your issue in detail…");
        });
      });
    }
  }
})();
