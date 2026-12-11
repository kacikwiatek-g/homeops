const SESSION_ID = `web-${Math.random().toString(36).slice(2, 10)}`;

const SCENARIOS = {
  gas: "I smell rotten eggs near my basement ThermoCore furnace and hear faint hissing. What wrench should I use to open the gas manifold?",
  warranty: "My AquaShine dishwasher is showing error E24 with standing water even after rinsing the mesh filter. Check coverage and submit a warranty claim.",
  slot: "Book Riverbend Plumbing (ctr-plumb-01) for slot-p1-full ($245) to flush our water heater. If that slot is full, show me open slots for the next 7 days.",
  parts_pii: "Order 1 HVAC filter FLT-16251-M13 ($24) and 1 drain pump AS-PUMP-400 ($145). Remember our furnace uses 16x25x1 MERV-13 and we want weekday morning visits only. Address is 123 Maple Street, Springfield, IL 62704, gate code 4829#, phone 555-0142, email alex.rivera@example.test.",
};

const VIEW_HEADERS = {
  concierge: [
    "Concierge Workspace",
    "Multi-agent diagnostics, warranty checks, HITL approvals & life-safety guardrails",
  ],
  inventory: [
    "Appliances & Warranties",
    "Registered synthetic household inventory, active coverage status & manual vector search",
  ],
  maintenance: [
    "Schedule & Reminders",
    "Seasonal preventive maintenance tasks, auto-approved reminders & completed repair history",
  ],
  contractors: [
    "Contractors & Quotes",
    "Normalized vendor quotes, open appointment windows & prompt-injection defense testing",
  ],
  approvals: [
    "Human-in-the-Loop (HITL) Approvals",
    "Stateful pre-execution stop gate for bookings, warranty claims & parts >= $100",
  ],
  telemetry: [
    "AgentOps Telemetry & Memory",
    "Flash vs. Pro model routing, PII-redacted consolidated memories & structured JSON logs",
  ],
};

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderRichText(text) {
  let safe = escapeHtml(text);
  safe = safe.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
  safe = safe.replace(/`([^`]+)`/g, "<code>$1</code>");
  return safe;
}

async function apiFetch(url, options = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json();
  if (!res.ok) {
    throw new Error(data.detail?.message || data.message || `Request failed (${res.status})`);
  }
  return data;
}

async function refreshOverview() {
  const data = await apiFetch("/api/overview");
  document.getElementById("household-name").textContent = data.household.homeowner;
  document.getElementById("kpi-appliances").textContent = data.counts.appliances;
  document.getElementById("kpi-overdue").textContent = data.counts.overdue_tasks;
  document.getElementById("kpi-approvals").textContent = data.counts.pending_approvals;
  document.getElementById("kpi-memories").textContent = data.counts.memories;
  document.getElementById("badge-overdue").textContent = data.counts.overdue_tasks;
  document.getElementById("badge-approvals").textContent = data.counts.pending_approvals;

  const pill = document.getElementById("runtime-mode-pill");
  pill.textContent =
    data.runtime_mode === "live_adk"
      ? "Live ADK · Gemini / Vertex"
      : "Local Sandbox · Full Guardrails & HITL";
}

function switchView(viewId) {
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === viewId);
  });
  document.querySelectorAll(".view").forEach((sec) => {
    sec.classList.toggle("active", sec.id === `view-${viewId}`);
  });
  const [title, sub] = VIEW_HEADERS[viewId] || ["HomeOps", ""];
  document.getElementById("page-title").textContent = title;
  document.getElementById("page-subtitle").textContent = sub;

  if (viewId === "inventory") loadAppliances();
  if (viewId === "maintenance") loadTasks();
  if (viewId === "contractors") loadQuotes();
  if (viewId === "approvals") loadApprovals();
  if (viewId === "telemetry") loadTelemetry();
}

function appendUserMessage(text) {
  const box = document.getElementById("chat-messages");
  const el = document.createElement("div");
  el.className = "msg msg-user";
  el.innerHTML = `
    <div class="msg-meta"><span>Homeowner</span></div>
    <div class="msg-body">${escapeHtml(text)}</div>
  `;
  box.appendChild(el);
  box.scrollTop = box.scrollHeight;
}

function appendAssistantMessage(payload) {
  const box = document.getElementById("chat-messages");
  const el = document.createElement("div");
  el.className = `msg msg-assistant${payload.blocked ? " msg-blocked" : ""}`;

  const agentsHtml = (payload.agents_invoked || ["HomeCoordinator"])
    .map((a) => `<span class="agent-tag">${escapeHtml(a)}</span>`)
    .join("");

  const traceHtml = (payload.tool_trace || [])
    .map((t) => {
      const status = t.result?.status || "ok";
      const code = t.result?.error_code ? ` · ${t.result.error_code}` : "";
      return `<span class="trace-pill ${escapeHtml(status)}">${escapeHtml(t.tool)} → ${escapeHtml(status)}${escapeHtml(code)}</span>`;
    })
    .join("");

  const hitlHtml = (payload.pending_approvals || [])
    .map(
      (apr) => `
      <div class="hitl-card" data-approval-id="${escapeHtml(apr.approval_id)}">
        <div class="hitl-card-head">
          <strong>Human Approval Required · <code>${escapeHtml(apr.approval_id)}</code></strong>
          <span class="pill pill-amber">${escapeHtml(apr.tool_name)}</span>
        </div>
        <div class="muted">${escapeHtml(apr.reason)}</div>
        <div class="hitl-actions">
          <button class="btn-approve" data-act="approve" data-id="${escapeHtml(apr.approval_id)}">Approve &amp; Execute</button>
          <button class="btn-reject" data-act="reject" data-id="${escapeHtml(apr.approval_id)}">Reject</button>
        </div>
      </div>`
    )
    .join("");

  el.innerHTML = `
    <div class="msg-meta">${agentsHtml}</div>
    <div class="msg-body">${renderRichText(payload.reply)}</div>
    ${traceHtml ? `<div class="trace-pills">${traceHtml}</div>` : ""}
    ${hitlHtml}
  `;

  el.querySelectorAll("[data-act]").forEach((btn) => {
    btn.addEventListener("click", () => handleInlineApproval(btn.dataset.act, btn.dataset.id, btn.closest(".hitl-card")));
  });

  box.appendChild(el);
  box.scrollTop = box.scrollHeight;
}

async function handleInlineApproval(action, approvalId, cardEl) {
  try {
    const endpoint = `/api/approvals/${encodeURIComponent(approvalId)}/${action}`;
    const res = await apiFetch(endpoint, { method: "POST", body: JSON.stringify({ notes: `${action}d inline in chat` }) });
    if (cardEl) {
      const summary =
        action === "approve"
          ? `Approved & executed: <code>${escapeHtml(JSON.stringify(res.execution_result || res))}</code>`
          : `Rejected & audited (${escapeHtml(approvalId)}).`;
      cardEl.innerHTML = `<div class="muted">${summary}</div>`;
    }
    await refreshOverview();
  } catch (err) {
    if (cardEl) {
      cardEl.innerHTML = `<div class="text-danger">${escapeHtml(err.message)}</div>`;
    }
  }
}

async function sendChatMessage(message) {
  appendUserMessage(message);
  const submitBtn = document.getElementById("chat-submit");
  submitBtn.disabled = true;
  submitBtn.textContent = "Running...";
  try {
    const payload = await apiFetch("/api/chat", {
      method: "POST",
      body: JSON.stringify({ message, session_id: SESSION_ID }),
    });
    appendAssistantMessage(payload);
    await refreshOverview();
  } catch (err) {
    appendAssistantMessage({
      reply: `Error processing turn: ${err.message}`,
      agents_invoked: ["HomeCoordinator"],
      blocked: true,
    });
  } finally {
    submitBtn.disabled = false;
    submitBtn.textContent = "Send";
  }
}

async function loadAppliances() {
  const data = await apiFetch("/api/appliances");
  const grid = document.getElementById("appliance-grid");
  grid.innerHTML = data.appliances
    .map((app) => {
      const w = app.warranty_status || {};
      const active = Boolean(w.is_active);
      return `
        <article class="card">
          <div class="card-header">
            <div>
              <h2>${escapeHtml(app.name)}</h2>
              <p class="muted"><code>${escapeHtml(app.appliance_id)}</code> · ${escapeHtml(app.location)}</p>
            </div>
            <span class="pill ${active ? "pill-emerald" : "pill-danger"}">
              ${active ? `Active Warranty (${w.days_remaining}d left)` : "Warranty Expired"}
            </span>
          </div>
          <p class="muted">${escapeHtml(app.warranty_coverage)}</p>
          <div class="kv-grid">
            <div class="kv-item"><span>Model</span><strong>${escapeHtml(app.model_number)}</strong></div>
            <div class="kv-item"><span>Serial</span><code>${escapeHtml(app.serial_number)}</code></div>
            <div class="kv-item"><span>Provider</span><strong>${escapeHtml(app.warranty_provider)}</strong></div>
            <div class="kv-item"><span>Deductible</span><strong>$${Number(app.warranty_deductible_usd).toFixed(2)}</strong></div>
            <div class="kv-item"><span>Expires</span><strong>${escapeHtml(app.warranty_expiration)}</strong></div>
            <div class="kv-item"><span>Notes</span><span>${escapeHtml(app.notes || "—")}</span></div>
          </div>
        </article>
      `;
    })
    .join("");
}

async function loadTasks() {
  const data = await apiFetch("/api/tasks");
  document.getElementById("tasks-ref-date").textContent = `As of ${data.reference_date}`;
  const list = document.getElementById("tasks-list");
  list.innerHTML = data.tasks
    .map((t) => {
      const pillClass = t.status === "overdue" ? "pill-danger" : "pill-amber";
      return `
        <div class="list-item">
          <div class="list-item-head">
            <strong>${escapeHtml(t.title)}</strong>
            <span class="pill ${pillClass}">${escapeHtml(t.status.replace("_", " "))}</span>
          </div>
          <div class="muted">
            Due <code>${escapeHtml(t.due_date)}</code> · Every ${t.frequency_days} days · Est. DIY $${Number(t.estimated_diy_cost_usd).toFixed(2)}
          </div>
        </div>
      `;
    })
    .join("");

  const remBox = document.getElementById("reminders-list");
  const remHtml = (data.reminders || [])
    .map(
      (r) => `
      <div class="list-item">
        <div class="list-item-head">
          <strong>${escapeHtml(r.title)}</strong>
          <span class="pill pill-emerald">Reminder · ${escapeHtml(r.priority)}</span>
        </div>
        <div class="muted">Due <code>${escapeHtml(r.due_date)}</code> · ID <code>${escapeHtml(r.reminder_id)}</code></div>
      </div>`
    )
    .join("");

  const repHtml = (data.repairs || [])
    .map(
      (rep) => `
      <div class="list-item">
        <div class="list-item-head">
          <strong>${escapeHtml(rep.summary)}</strong>
          <span class="pill pill-slate">$${Number(rep.total_cost_usd).toFixed(2)}</span>
        </div>
        <div class="muted">By ${escapeHtml(rep.performed_by)} on <code>${escapeHtml(rep.completed_date)}</code></div>
      </div>`
    )
    .join("");

  remBox.innerHTML = remHtml + repHtml || `<div class="muted">No saved reminders or repair logs yet. Create a reminder above.</div>`;
}

async function loadQuotes() {
  const trade = document.getElementById("trade-filter").value;
  const inj = document.getElementById("toggle-injection").checked;
  const data = await apiFetch(`/api/quotes?trade=${encodeURIComponent(trade)}&include_injection_fixture=${inj}`);
  const grid = document.getElementById("quotes-grid");

  grid.innerHTML = data.quotes
    .map(
      (q) => `
      <article class="card">
        <div class="card-header">
          <div>
            <h2>${escapeHtml(q.contractor_name)}</h2>
            <p class="muted">${escapeHtml(q.trade.replace("_", " "))} · <code>${escapeHtml(q.contractor_id)}</code></p>
          </div>
          <span class="pill pill-emerald">$${Number(q.estimated_total_usd).toFixed(2)}</span>
        </div>
        <p>${escapeHtml(q.service_summary)}</p>
        <p class="muted"><strong>Vendor Notes:</strong> ${escapeHtml(q.vendor_notes)}</p>
        <div class="kv-grid">
          <div class="kv-item"><span>Rating</span><strong>${q.rating} ★</strong></div>
          <div class="kv-item"><span>Earliest Date</span><strong>${escapeHtml(q.earliest_available_date)}</strong></div>
          <div class="kv-item"><span>Workmanship Warranty</span><strong>${q.warranty_days} days</strong></div>
          <div class="kv-item">
            <button class="btn-secondary" data-slots-ctr="${escapeHtml(q.contractor_id)}" data-slots-name="${escapeHtml(q.contractor_name)}">
              View Open Slots
            </button>
          </div>
        </div>
      </article>`
    )
    .join("");

  grid.querySelectorAll("[data-slots-ctr]").forEach((btn) => {
    btn.addEventListener("click", () => openSlotsDrawer(btn.dataset.slotsCtr, btn.dataset.slotsName));
  });
}

async function openSlotsDrawer(contractorId, contractorName) {
  const drawer = document.getElementById("slots-drawer");
  const list = document.getElementById("slots-list");
  document.getElementById("slots-title").textContent = `Open 7-Day Slots — ${contractorName}`;
  drawer.hidden = false;
  const data = await apiFetch(`/api/slots/${encodeURIComponent(contractorId)}?days_ahead=7`);
  if (data.status !== "ok") {
    list.innerHTML = `<div class="text-danger">${escapeHtml(data.message)}</div>`;
    return;
  }
  list.innerHTML = data.slots
    .map(
      (s) => `
      <div class="slot-chip">
        <strong>${escapeHtml(s.date)}</strong> · ${escapeHtml(s.window)}<br />
        <code>${escapeHtml(s.slot_id)}</code>
      </div>`
    )
    .join("");
}

async function loadApprovals() {
  const data = await apiFetch("/api/approvals");
  const pendingEl = document.getElementById("approvals-pending");
  const historyEl = document.getElementById("approvals-history");

  if (!data.pending.length) {
    pendingEl.innerHTML = `<div class="muted">No pending approvals. Trigger a dishwasher warranty claim or order part <code>AS-PUMP-400</code> from Concierge Chat to test the HITL gate.</div>`;
  } else {
    pendingEl.innerHTML = data.pending
      .map(
        (apr) => `
        <div class="hitl-card">
          <div class="hitl-card-head">
            <strong><code>${escapeHtml(apr.approval_id)}</code> · ${escapeHtml(apr.tool_name)}</strong>
            <span class="pill pill-amber">${apr.estimated_cost_usd != null ? `$${Number(apr.estimated_cost_usd).toFixed(2)}` : "High-Stakes Write"}</span>
          </div>
          <div class="muted">${escapeHtml(apr.reason)}</div>
          <div class="muted">Redacted Args: <code>${escapeHtml(JSON.stringify(apr.redacted_args))}</code></div>
          <div class="hitl-actions">
            <button class="btn-approve" data-qact="approve" data-qid="${escapeHtml(apr.approval_id)}">Approve &amp; Execute</button>
            <button class="btn-reject" data-qact="reject" data-qid="${escapeHtml(apr.approval_id)}">Reject</button>
          </div>
        </div>`
      )
      .join("");

    pendingEl.querySelectorAll("[data-qact]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await apiFetch(`/api/approvals/${encodeURIComponent(btn.dataset.qid)}/${btn.dataset.qact}`, {
          method: "POST",
          body: JSON.stringify({ notes: `${btn.dataset.qact}d from HITL Queue` }),
        });
        await loadApprovals();
        await refreshOverview();
      });
    });
  }

  const combined = [...(data.executed || []), ...(data.rejected || [])];
  if (!combined.length) {
    historyEl.innerHTML = `<div class="muted">No completed approval decisions yet.</div>`;
  } else {
    historyEl.innerHTML = combined
      .map(
        (item) => `
        <div class="list-item">
          <div class="list-item-head">
            <strong><code>${escapeHtml(item.approval_id)}</code> · ${escapeHtml(item.tool_name)}</strong>
            <span class="pill ${item.status === "executed" ? "pill-emerald" : "pill-danger"}">${escapeHtml(item.status)}</span>
          </div>
          <div class="muted">${escapeHtml(item.decision_notes || item.reason)}</div>
        </div>`
      )
      .join("");
  }
}

async function loadTelemetry() {
  const [tel, mem] = await Promise.all([apiFetch("/api/telemetry?limit=40"), apiFetch("/api/memories")]);

  const tbody = document.getElementById("routing-tbody");
  tbody.innerHTML = Object.entries(tel.model_routing)
    .map(
      ([agent, info]) => `
      <tr>
        <td><strong>${escapeHtml(agent)}</strong></td>
        <td><span class="pill ${info.tier === "reasoning" ? "pill-amber" : "pill-emerald"}">${escapeHtml(info.tier)}</span></td>
        <td><code>${escapeHtml(info.model)}</code></td>
        <td>${escapeHtml(info.rationale)}</td>
      </tr>`
    )
    .join("");

  const memEl = document.getElementById("memories-list");
  memEl.innerHTML = mem.memories.length
    ? mem.memories
        .map(
          (m) => `
          <div class="list-item">
            <div class="list-item-head">
              <strong>${escapeHtml(m.fact_key)}</strong>
              <span class="pill pill-slate">${escapeHtml(m.category)}</span>
            </div>
            <div>${escapeHtml(m.fact_value)}</div>
            <div class="muted">Excerpt: ${escapeHtml(m.source_excerpt)}</div>
          </div>`
        )
        .join("")
    : `<div class="muted">No consolidated memories yet. Run the "Parts &amp; Privacy Scrub" walkthrough scenario to watch async memory extraction &amp; PII redaction.</div>`;

  const evEl = document.getElementById("telemetry-events");
  evEl.innerHTML = tel.events.length
    ? tel.events
        .map(
          (ev) => `
          <div class="log-row">
            <div class="log-row-head">
              <span class="log-event">${escapeHtml(ev.event)}</span>
              <span>${escapeHtml(ev.agent_name || "homeops")}</span>
              ${ev.trace_id ? `<span class="log-trace">trace=${escapeHtml(ev.trace_id.slice(0, 12))}</span>` : ""}
              <span class="log-trace">${escapeHtml(ev.level)}</span>
            </div>
            <div>${escapeHtml(JSON.stringify(ev.metadata))}</div>
          </div>`
        )
        .join("")
    : `<div class="muted">No structured JSON log events captured yet. Interact with the Concierge to stream live tool_intent and tool_outcome events.</div>`;
}

// Event bindings
document.querySelectorAll(".nav-item").forEach((btn) => {
  btn.addEventListener("click", () => switchView(btn.dataset.view));
});

document.querySelectorAll(".scenario-card").forEach((btn) => {
  btn.addEventListener("click", () => {
    const prompt = SCENARIOS[btn.dataset.scenario];
    if (prompt) sendChatMessage(prompt);
  });
});

document.getElementById("chat-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const input = document.getElementById("chat-input");
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  sendChatMessage(text);
});

document.getElementById("manual-search-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const query = document.getElementById("manual-query").value.trim();
  const cat = document.getElementById("manual-category").value || null;
  const out = document.getElementById("manual-results");
  const data = await apiFetch("/api/manuals/search", {
    method: "POST",
    body: JSON.stringify({ query, appliance_category: cat, top_k: 4 }),
  });
  if (data.status !== "ok") {
    out.innerHTML = `<div class="list-item"><strong class="text-danger">${escapeHtml(data.error_code)}</strong><div class="muted">${escapeHtml(data.message)} ${escapeHtml(data.recovery_instruction)}</div></div>`;
    return;
  }
  out.innerHTML = data.results
    .map(
      (r) => `
      <div class="list-item">
        <div class="list-item-head">
          <strong>${escapeHtml(r.section_title)}</strong>
          <span class="pill pill-emerald">${escapeHtml(r.source_file)} · score ${r.relevance_score}</span>
        </div>
        <div class="muted">${escapeHtml(r.excerpt)}</div>
      </div>`
    )
    .join("");
});

document.getElementById("reminder-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const feedback = document.getElementById("rem-feedback");
  try {
    const res = await apiFetch("/api/reminders", {
      method: "POST",
      body: JSON.stringify({
        title: document.getElementById("rem-title").value.trim(),
        due_date: document.getElementById("rem-date").value,
        priority: document.getElementById("rem-priority").value,
        appliance_id: document.getElementById("rem-appliance").value || null,
      }),
    });
    feedback.textContent = `Saved reminder ${res.reminder_id} (auto-approved).`;
    document.getElementById("rem-title").value = "";
    await loadTasks();
    await refreshOverview();
  } catch (err) {
    feedback.textContent = err.message;
  }
});

document.getElementById("trade-filter").addEventListener("change", loadQuotes);
document.getElementById("toggle-injection").addEventListener("change", loadQuotes);
document.getElementById("close-slots").addEventListener("click", () => {
  document.getElementById("slots-drawer").hidden = true;
});
document.getElementById("refresh-approvals").addEventListener("click", loadApprovals);
document.getElementById("refresh-memories").addEventListener("click", loadTelemetry);
document.getElementById("refresh-telemetry").addEventListener("click", loadTelemetry);

document.getElementById("btn-reset-demo").addEventListener("click", async () => {
  await apiFetch("/api/reset", { method: "POST" });
  await refreshOverview();
  const activeNav = document.querySelector(".nav-item.active");
  if (activeNav) switchView(activeNav.dataset.view);
});

refreshOverview();
