/* TestPilot — Visual QA Agent Frontend
   ======================================
   Manages test creation, SSE streaming, bug report display, and follow-ups.
*/

"use strict";

// ─── State ───────────────────────────────────────────────────
let currentTestId   = null;
let currentSSE      = null;
let currentBugs     = [];
let currentSteps    = [];
let maxSteps        = 10;
let stepCount       = 0;
let bugCount        = 0;

// ─── DOM refs ────────────────────────────────────────────────
const startPanel   = document.getElementById("start-panel");
const runningPanel = document.getElementById("running-panel");
const reportPanel  = document.getElementById("report-panel");

const testForm     = document.getElementById("test-form");
const urlInput     = document.getElementById("url-input");
const goalInput    = document.getElementById("goal-input");
const stepsInput   = document.getElementById("steps-input");
const stepsDisplay = document.getElementById("steps-display");
const startBtn     = document.getElementById("start-btn");

const runUrl       = document.getElementById("run-url");
const runGoal      = document.getElementById("run-goal");
const stepCountEl  = document.getElementById("step-count");
const bugCountEl   = document.getElementById("bug-count");
const progressBar  = document.getElementById("progress-bar");
const feedItems    = document.getElementById("feed-items");

const previewWrap      = document.getElementById("screenshot-preview-wrap");
const previewUrl       = document.getElementById("preview-url");
const previewOriginal  = document.getElementById("preview-original");
const previewAnnotated = document.getElementById("preview-annotated");

const cancelBtn        = document.getElementById("cancel-btn");

const reportMeta    = document.getElementById("report-meta");
const reportSummary = document.getElementById("report-summary");
const severityStats = document.getElementById("severity-stats");
const bugList       = document.getElementById("bug-list");
const stepLogCount  = document.getElementById("step-log-count");
const stepsLogInner = document.getElementById("steps-log-inner");

// ─── Steps slider ────────────────────────────────────────────
stepsInput.addEventListener("input", () => {
  stepsDisplay.textContent = stepsInput.value;
});

// ─── Example filler ──────────────────────────────────────────
function fillExample(url, goal) {
  urlInput.value  = url;
  goalInput.value = goal;
  urlInput.focus();
}

// ─── Show / hide panels ──────────────────────────────────────
function showPanel(name) {
  [startPanel, runningPanel, reportPanel].forEach(p => p.classList.remove("active"));
  document.getElementById(name + "-panel").classList.add("active");
}

// ─── Form submit ─────────────────────────────────────────────
testForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const url  = urlInput.value.trim();
  const goal = goalInput.value.trim();
  maxSteps   = parseInt(stepsInput.value, 10);

  if (!url || !goal) {
    alert("Please enter both a URL and a test goal.");
    return;
  }

  startBtn.disabled = true;
  startBtn.textContent = "Starting…";

  try {
    const res = await fetch("/test", {
      method:  "POST",
      headers: { "Content-Type": "application/json" },
      body:    JSON.stringify({ url, goal, max_steps: maxSteps }),
    });

    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || `HTTP ${res.status}`);
    }

    const data = await res.json();
    currentTestId = data.test_id;

    startRun(url, goal);
    subscribeToSSE(currentTestId);

  } catch (err) {
    alert(`Failed to start test: ${err.message}`);
    startBtn.disabled = false;
    startBtn.innerHTML = '<span class="btn-icon">▶</span> Start QA Test';
  }
});

// ─── Run initialisation ──────────────────────────────────────
function startRun(url, goal) {
  stepCount = 0;
  bugCount  = 0;
  currentBugs  = [];
  currentSteps = [];

  runUrl.textContent  = url;
  runGoal.textContent = goal;
  stepCountEl.textContent = "0";
  bugCountEl.textContent  = "0";
  progressBar.style.width = "0%";
  feedItems.innerHTML = "";
  previewWrap.style.display = "none";

  showPanel("running");
}

// ─── SSE subscription ────────────────────────────────────────
function subscribeToSSE(testId) {
  if (currentSSE) currentSSE.close();

  currentSSE = new EventSource(`/test/${testId}/stream`);

  currentSSE.onmessage = (e) => {
    let event;
    try { event = JSON.parse(e.data); } catch { return; }

    if (event.type === "done") {
      currentSSE.close();
      loadFinalReport(testId);
      return;
    }

    if (event.type === "step") {
      handleStepEvent(event);
    }
  };

  currentSSE.onerror = () => {
    console.warn("SSE error — polling for completion");
    currentSSE.close();
    pollForCompletion(testId);
  };
}

// ─── Handle a live step event ────────────────────────────────
function handleStepEvent(event) {
  stepCount = event.step_index + 1;
  bugCount  = (event.total_bugs_so_far || 0) + (event.bugs_found || 0);

  stepCountEl.textContent = stepCount;
  bugCountEl.textContent  = bugCount;
  progressBar.style.width = `${Math.min(100, (stepCount / maxSteps) * 100)}%`;

  // Feed item
  const item = document.createElement("div");
  item.className = "feed-item";

  const bugsN = event.bugs_found || 0;
  item.innerHTML = `
    <span class="feed-step">#${stepCount}</span>
    <span class="feed-action">${event.action || "wait"}</span>
    <span class="feed-desc">${escHtml(event.action_desc || event.url || "")}</span>
    <span class="feed-bugs-badge ${bugsN === 0 ? "zero" : ""}">${bugsN === 0 ? "✓" : bugsN + " bug" + (bugsN > 1 ? "s" : "")}</span>
  `;
  feedItems.prepend(item);

  // Screenshot preview
  if (event.screenshot) {
    previewWrap.style.display = "block";
    previewUrl.textContent = event.url || "";
    previewOriginal.src  = `data:image/png;base64,${event.screenshot}`;
    previewAnnotated.src = `data:image/png;base64,${event.annotated || event.screenshot}`;
  }

  // Cache for final report
  currentSteps.push(event);
  if (event.bugs) currentBugs.push(...event.bugs);
}

// ─── Poll fallback ───────────────────────────────────────────
async function pollForCompletion(testId, attempts = 0) {
  if (attempts > 60) {
    console.error("Polling timed out");
    return;
  }
  const res  = await fetch(`/test/${testId}`).catch(() => null);
  if (!res) { setTimeout(() => pollForCompletion(testId, attempts + 1), 5000); return; }

  const data = await res.json();
  if (data.status === "complete" || data.status === "failed") {
    loadFinalReport(testId);
  } else {
    setTimeout(() => pollForCompletion(testId, attempts + 1), 3000);
  }
}

// ─── Load final report ───────────────────────────────────────
async function loadFinalReport(testId) {
  try {
    const res = await fetch(`/test/${testId}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    renderReport(data);
    showPanel("report");
  } catch (err) {
    console.error("Failed to load report:", err);
    alert("Test finished but report failed to load. Try refreshing.");
  }
}

// ─── Render report ───────────────────────────────────────────
function renderReport(data) {
  const bugs  = data.bugs || [];
  const steps = data.steps || [];

  // Merge in screenshots from local step cache
  const stepMap = {};
  currentSteps.forEach(s => { stepMap[s.step_index] = s; });

  // Meta
  reportMeta.innerHTML = `
    <span>🔗 <strong>${escHtml(data.url)}</strong></span>
    <span>🎯 ${escHtml(data.goal)}</span>
    <span>👣 ${data.current_step + 1} steps</span>
    <span>🐛 ${bugs.length} bugs</span>
  `;

  // Summary
  reportSummary.textContent = data.summary || "Test complete.";

  // Severity stats
  const counts = { critical:0, high:0, medium:0, low:0, info:0 };
  bugs.forEach(b => { if (counts[b.severity] !== undefined) counts[b.severity]++; });
  severityStats.innerHTML = Object.entries(counts).map(([sev, n]) => `
    <div class="sev-stat sev-${sev}">
      <span class="sev-num">${n}</span>
      <span class="sev-label">${sev}</span>
    </div>
  `).join("");

  // Bug list
  currentBugs = bugs;
  renderBugList(bugs, stepMap);

  // Step log
  renderStepLog(steps, stepMap);

  // Reset start button
  startBtn.disabled = false;
  startBtn.innerHTML = '<span class="btn-icon">▶</span> Start QA Test';
}

// ─── Bug list renderer ───────────────────────────────────────
function renderBugList(bugs, stepMap) {
  if (bugs.length === 0) {
    bugList.innerHTML = `
      <div class="empty-state">
        <div class="empty-icon">✅</div>
        <p>No visual bugs detected! The page looks clean.</p>
      </div>`;
    return;
  }

  const catIcon = {
    layout:"📐", images:"🖼️", styling:"🎨", navigation:"🧭",
    content:"📝", performance:"⚡", responsive:"📱", accessibility:"♿", other:"🔍",
  };

  bugList.innerHTML = bugs.map((bug, i) => {
    const icon = catIcon[bug.category] || "🔍";
    const stepData = stepMap[bug.step_index] || {};
    const origSrc  = stepData.screenshot  ? `data:image/png;base64,${stepData.screenshot}`  : "";
    const annotSrc = stepData.annotated   ? `data:image/png;base64,${stepData.annotated}`   : "";

    const screenshots = (origSrc || annotSrc) ? `
      <div class="annotated-images">
        ${origSrc  ? `<div><p>Original</p><img src="${origSrc}" loading="lazy" /></div>` : ""}
        ${annotSrc ? `<div><p>Annotated</p><img src="${annotSrc}" loading="lazy" /></div>` : ""}
      </div>` : "";

    const reproItems = (bug.repro_steps || []).map(s => `<li>${escHtml(s)}</li>`).join("");

    return `
    <div class="bug-card" data-severity="${bug.severity}" data-index="${i}">
      <div class="bug-card-header" onclick="toggleBugCard(this)">
        <span class="cat-icon">${icon}</span>
        <span class="sev-badge ${bug.severity}">${bug.severity.toUpperCase()}</span>
        <span class="bug-id">${bug.bug_id}</span>
        <span class="bug-title-text">${escHtml(bug.title)}</span>
        <span class="expand-arrow">▾</span>
      </div>
      <div class="bug-card-body">
        <p class="bug-description">${escHtml(bug.description)}</p>
        <div class="bug-meta">
          <span>📂 ${bug.category}</span>
          <span>🔗 <a href="${escHtml(bug.step_url)}" target="_blank" rel="noopener">${escHtml(bug.step_url.slice(0,70))}${bug.step_url.length > 70 ? "…" : ""}</a></span>
          <span>📊 ${Math.round(bug.confidence * 100)}% confidence</span>
          <span>👣 Step ${bug.step_index + 1}</span>
        </div>
        ${reproItems ? `<details class="repro-steps"><summary>🔁 Reproduction Steps</summary><ol>${reproItems}</ol></details>` : ""}
        ${screenshots}
      </div>
    </div>`;
  }).join("");
}

function toggleBugCard(header) {
  const card = header.closest(".bug-card");
  card.classList.toggle("open");
}

// ─── Filter ──────────────────────────────────────────────────
function filterBugs(severity, btn) {
  document.querySelectorAll(".filter-btn").forEach(b => b.classList.remove("active"));
  btn.classList.add("active");
  document.querySelectorAll(".bug-card").forEach(card => {
    const match = severity === "all" || card.dataset.severity === severity;
    card.style.display = match ? "" : "none";
  });
}

// ─── Step log ────────────────────────────────────────────────
function renderStepLog(steps, stepMap) {
  stepLogCount.textContent = steps.length;
  stepsLogInner.innerHTML = steps.map(s => {
    const bugsN = (s.bugs_found || []).length;
    const local = stepMap[s.step_index] || {};
    const annotSrc = local.annotated ? `data:image/png;base64,${local.annotated}` : "";
    const imgHtml  = annotSrc
      ? `<div class="step-log-screenshot"><img src="${annotSrc}" loading="lazy" /></div>` : "";

    return `
    <div class="step-log-item">
      <span class="step-log-num">#${s.step_index + 1}</span>
      <span class="step-log-action">${escHtml(s.action_taken || "")}</span>
      <span class="step-log-desc" title="${escHtml(s.action_description || "")}">${escHtml((s.action_description || s.url || "").slice(0,80))}</span>
      <span class="step-log-bugs"><span class="step-bugs-badge ${bugsN === 0 ? "zero" : ""}">${bugsN === 0 ? "✓ clean" : bugsN + " bug" + (bugsN > 1 ? "s" : "")}</span></span>
      ${imgHtml}
    </div>`;
  }).join("");
}

// ─── Follow-up Q&A ───────────────────────────────────────────
async function sendFollowup() {
  const input = document.getElementById("followup-input");
  const q = input.value.trim();
  if (!q || !currentTestId) return;

  const answersEl = document.getElementById("followup-answers");
  const loadingEl = document.createElement("div");
  loadingEl.className = "followup-answer";
  loadingEl.innerHTML = `<div class="followup-q">You: ${escHtml(q)}</div>⏳ Thinking…`;
  answersEl.prepend(loadingEl);
  input.value = "";

  try {
    const res = await fetch(`/test/${currentTestId}/followup`, {
      method:  "POST",
      headers: { "Content-Type": "application/json" },
      body:    JSON.stringify({ question: q }),
    });
    const data = await res.json();
    loadingEl.innerHTML = `<div class="followup-q">You: ${escHtml(q)}</div>${escHtml(data.answer)}`;
  } catch (err) {
    loadingEl.innerHTML = `<div class="followup-q">You: ${escHtml(q)}</div>❌ Error: ${err.message}`;
  }
}

// Allow Enter to submit follow-up (Shift+Enter for newline)
document.getElementById("followup-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    sendFollowup();
  }
});

// ─── Export HTML ─────────────────────────────────────────────
async function exportReport() {
  if (!currentTestId) return;
  const a = document.createElement("a");
  a.href = `/test/${currentTestId}/report.html`;
  a.download = `testpilot-${currentTestId.slice(0,8)}.html`;
  a.click();
}

// ─── Cancel ──────────────────────────────────────────────────
cancelBtn.addEventListener("click", async () => {
  if (!currentTestId) return;
  if (!confirm("Cancel the running test?")) return;
  if (currentSSE) { currentSSE.close(); currentSSE = null; }
  await fetch(`/test/${currentTestId}`, { method: "DELETE" }).catch(() => {});
  newTest();
});

// ─── New test ────────────────────────────────────────────────
function newTest() {
  if (currentSSE) { currentSSE.close(); currentSSE = null; }
  currentTestId = null;
  currentBugs   = [];
  currentSteps  = [];
  startBtn.disabled = false;
  startBtn.innerHTML = '<span class="btn-icon">▶</span> Start QA Test';
  showPanel("start");
}

// ─── Utility ─────────────────────────────────────────────────
function escHtml(str) {
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#039;");
}
