/*
 * frontend/operator/operator.js
 *
 * What it does:
 *   Powers the Operator control screen:
 *     - Connects to /ws for live progress, angle, laser, and plain-English logs.
 *     - Polls hardware health, CPU/RAM/charger, network diagnostics (Scanner3D
 *       vs internet adapter), startup checklist, and calibration status.
 *     - Drives Scan Start/Pause/Stop, Demo Mode, Calibration Wizard, Processing
 *       (SAM 2, Laser, Keyframes, Auto HF AI / Retry AI, Manual AI import),
 *       and Visitor Screen result selection.
 *     - Handles Ctrl+Shift+Alt+Q + 4-digit PIN exit via window.kioskBridge.
 */

const $ = (id) => document.getElementById(id);

let ws = null;
let laserStates = { 1: false, 2: false, 3: false };
let hsprSuggestion = null;
let hsprDisagree = false;
let hsprConfirmArmed = false;
let hsprDismissedAt = null;
let hsprCheckAt = null;
let hsprConfirmRequested = false;
let quizCloudReady = false;
let quizCachedDraw = null;
let quizDrawBusy = false;
let quizClaimBusy = false;
let quizClaimPendingKey = null;
let quizClaimPendingCode = "";
let quizQueueBusy = false;
let quizQueuedHours = new Set();
let quizHourAutoValue = "";
let quizServerOffsetMs = 0;

async function api(url, options = {}) {
  const resp = await fetch(url, options);
  if (!resp.ok) {
    let msg = `${resp.status} ${resp.statusText}`;
    let data = null;
    try {
      data = await resp.json();
      if (data.detail) msg = data.detail;
    } catch (_) {}
    const err = new Error(msg);
    err.status = resp.status;
    err.data = data;
    throw err;
  }
  return resp.json();
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function colomboHourToMs(hour) {
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2})$/.exec(hour || "");
  if (!match) return null;
  return Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3]), Number(match[4])) - 330 * 60000;
}

function msToColomboHour(ms) {
  const d = new Date(ms + 330 * 60000);
  return d.toISOString().slice(0, 13);
}

function previousColomboHour(hour) {
  const ms = colomboHourToMs(hour);
  return ms === null ? "" : msToColomboHour(ms - 3600000);
}

function formatHourRange(hour) {
  const match = /^\d{4}-\d{2}-\d{2}T(\d{2})$/.exec(hour || "");
  if (!match) return "—";
  const start = Number(match[1]);
  return `${String(start).padStart(2, "0")}:00–${String((start + 1) % 24).padStart(2, "0")}:00`;
}

function formatColomboTime(value) {
  const ms = Date.parse(value || "");
  if (!Number.isFinite(ms)) return "—";
  return new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Colombo",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(new Date(ms));
}

function quizServerNow() {
  return Date.now() + quizServerOffsetMs;
}

function newIdempotencyKey() {
  if (window.crypto?.randomUUID) return window.crypto.randomUUID();
  return `press-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

function appendLog(message, level = "info", fix = "") {
  const box = $("logBox");
  const div = document.createElement("div");
  div.className = `log-entry ${level}`;
  const time = new Date().toLocaleTimeString([], { hour12: false });
  div.textContent = `[${time}] ${message}${fix ? " — Fix: " + fix : ""}`;
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

function setClaimResult(message, kind = "") {
  const el = $("quizClaimResult");
  el.textContent = message;
  el.className = `note quiz-claim-result ${kind}`;
}

function setClaimSource(message, kind = "") {
  const el = $("quizClaimSource");
  el.textContent = message;
  el.className = `note quiz-claim-source ${kind}`;
}

function setClaimDecision(message, kind = "") {
  const el = $("quizClaimDecision");
  el.textContent = message;
  el.className = `note quiz-claim-decision ${kind}`;
}

function formatCacheAge(seconds) {
  if (!Number.isFinite(Number(seconds))) return "unknown age";
  const value = Math.max(0, Math.round(Number(seconds)));
  return value < 120 ? `${value} s old` : `${Math.round(value / 60)} min old`;
}

function renderQuizQueue(items) {
  const list = $("quizQueueList");
  list.replaceChildren();
  const pending = items.filter((item) => item.status === "pending" || item.status === "sending");
  $("btnQuizQueueFlush").disabled = quizQueueBusy || pending.length === 0;
  if (!items.length) {
    const empty = document.createElement("div");
    empty.className = "quiz-queue-empty";
    empty.textContent = "No queued redeems.";
    list.appendChild(empty);
    return;
  }
  items.forEach((item) => {
    const row = document.createElement("div");
    row.className = "quiz-queue-row";
    const label = document.createElement("strong");
    label.textContent = item.code_masked || "****";
    const status = document.createElement("span");
    const state = item.status === "done" ? "Done" : item.status === "rejected" ? "Rejected" : item.status === "dismissed" ? "Dismissed" : "Queued";
    status.textContent = item.last_error && item.status === "rejected" ? `${state}: ${item.last_error}` : state;
    status.className = item.status === "rejected" ? "bad" : item.status === "done" ? "ok" : "";
    row.append(label, status);
    if (item.status === "done" || item.status === "rejected") {
      const dismiss = document.createElement("button");
      dismiss.className = "btn btn-quiet btn-sm";
      dismiss.textContent = "Dismiss";
      dismiss.onclick = () => dismissQueuedRedeem(item.queue_id);
      row.appendChild(dismiss);
    } else {
      row.appendChild(document.createElement("span"));
    }
    list.appendChild(row);
  });
}

async function refreshQuizQueue() {
  try {
    const data = await api("/api/quiz/claim/queue");
    const items = data.items || [];
    quizQueuedHours = new Set(
      items
        .filter((item) => (item.status === "pending" || item.status === "sending") && item.hour)
        .map((item) => item.hour),
    );
    renderQuizQueue(items);
    renderQuizDraw();
  } catch (err) {
    const list = $("quizQueueList");
    list.replaceChildren();
    const empty = document.createElement("div");
    empty.className = "quiz-queue-empty bad";
    empty.textContent = `Queue unavailable: ${err.message}`;
    list.appendChild(empty);
  }
}

async function flushQuizQueue() {
  quizQueueBusy = true;
  renderQuizQueue([]);
  try {
    const result = await api("/api/quiz/claim/queue/flush", { method: "POST" });
    appendLog(
      result.pending_redeems
        ? `Queued redeems still waiting: ${result.pending_redeems}.`
        : "Queued redeems sent.",
      result.rejected_redeems ? "warn" : "info",
    );
    await refreshQuizQueue();
    await refreshQuizCloud();
  } catch (err) {
    appendLog(`Queued redeem retry failed: ${err.message}`, "error");
  } finally {
    quizQueueBusy = false;
    refreshQuizQueue();
  }
}

async function dismissQueuedRedeem(queueId) {
  try {
    await api(`/api/quiz/claim/queue/${encodeURIComponent(queueId)}/dismiss`, { method: "POST" });
    await refreshQuizQueue();
  } catch (err) {
    appendLog(`Could not dismiss queued redeem: ${err.message}`, "error");
  }
}

async function refreshQuizSync() {
  const el = $("quizSyncStatus");
  try {
    const status = await api("/api/quiz/sync/status");
    if (!status.configured) {
      el.textContent = "Cloud sync: not configured.";
      el.className = "note quiz-sync-status";
      return;
    }
    const parts = [
      status.online ? "Cloud sync: online" : "Cloud sync: offline",
      status.cache_age_seconds === null || status.cache_age_seconds === undefined
        ? "no cached sync yet"
        : `cache ${formatCacheAge(status.cache_age_seconds)}`,
    ];
    if (status.clock_skew_warning) {
      parts.push(`clock offset ${status.clock_offset_seconds}s — check the laptop clock`);
    }
    if (status.last_error) parts.push(status.last_error);
    el.textContent = parts.join(" · ");
    el.className = `note quiz-sync-status ${status.online ? "" : "bad"} ${status.clock_skew_warning ? "warn" : ""}`;
  } catch (err) {
    el.textContent = `Cloud sync status unavailable: ${err.message}`;
    el.className = "note quiz-sync-status bad";
  }
}

function claimWindowEnded(draw) {
  const ends = Date.parse(draw?.claim_window_ends_at || "");
  return Number.isFinite(ends) && ends <= quizServerNow();
}

function renderQuizDraw() {
  const draw = quizCachedDraw;
  const hasDraw = Boolean(draw);
  const noWinner = hasDraw && (draw.status === "none" || !draw.winner_nickname);

  $("btnQuizDraw").disabled = quizDrawBusy || !quizCloudReady;
  $("btnQuizRedraw").disabled =
    quizDrawBusy ||
    !quizCloudReady ||
    !hasDraw ||
    draw.status !== "active" ||
    !claimWindowEnded(draw) ||
    Boolean(draw.claim_redeemed_at) ||
    quizQueuedHours.has(draw.hour);
  $("btnQuizReplay").disabled = quizDrawBusy || !hasDraw;
  $("btnQuizVerify").disabled = quizClaimBusy || !quizCloudReady;
  $("btnQuizRedeem").disabled = quizClaimBusy || !quizCloudReady;

  if (!hasDraw) {
    $("quizDrawStatus").textContent = "No draw cached.";
    $("quizDrawWinner").textContent = "—";
    $("quizDrawMeta").textContent = "";
    $("quizDrawWindow").textContent = "";
    $("quizDrawAudit").innerHTML = '<div class="quiz-audit-empty">Draw an hour to see its entries here.</div>';
    return;
  }

  $("quizDrawStatus").textContent = noWinner ? "No winner" : draw.status === "active" ? "Active draw" : `Draw ${draw.status}`;
  $("quizDrawWinner").textContent = noWinner ? "No winner" : draw.winner_nickname;
  const entries = Number(draw.entries_count ?? draw.entries?.length ?? 0);
  const mode = draw.mode === "full_marks" ? "Full marks" : draw.mode === "top_score" ? "Top score" : "No qualifier";
  $("quizDrawMeta").textContent = [
    formatHourRange(draw.hour),
    `${entries} ${entries === 1 ? "entry" : "entries"}`,
    mode,
    `Drawn ${formatColomboTime(draw.drawn_at)}`,
  ].join(" · ");

  const ends = Date.parse(draw.claim_window_ends_at || "");
  if (draw.claim_redeemed_at) {
    $("quizDrawWindow").textContent = `Claim redeemed at ${formatColomboTime(draw.claim_redeemed_at)} (Asia/Colombo).`;
  } else if (!Number.isFinite(ends)) {
    $("quizDrawWindow").textContent = noWinner ? "No claim window." : "Claim window unavailable.";
  } else if (claimWindowEnded(draw)) {
    $("quizDrawWindow").textContent = `Claim window closed at ${formatColomboTime(draw.claim_window_ends_at)} (Asia/Colombo).`;
  } else {
    $("quizDrawWindow").textContent = `Claim window ends ${formatColomboTime(draw.claim_window_ends_at)} (Asia/Colombo).`;
  }

  const rows = draw.entries || [];
  if (!rows.length) {
    $("quizDrawAudit").innerHTML = '<div class="quiz-audit-empty">No entries recorded for this draw.</div>';
  } else {
    const shown = rows.slice(0, 12);
    $("quizDrawAudit").innerHTML =
      '<div class="quiz-audit-title">Entries</div>' +
      shown
        .map(
          (entry) => `
        <div class="quiz-audit-row">
          <span>${escapeHtml(entry.nickname || "—")}</span>
          <strong>${entry.score ?? "—"}/${entry.total ?? 8}</strong>
        </div>`,
        )
        .join("") +
      (rows.length > shown.length
        ? `<div class="quiz-audit-empty">+${rows.length - shown.length} more</div>`
        : "");
  }
}

function renderQuizHint(previousHour, entriesCount) {
  const hint = $("quizCloudHint");
  hint.classList.remove("ready");
  if (!previousHour) {
    hint.textContent = "Cloud hour unavailable.";
    return;
  }
  if (entriesCount === null) {
    hint.textContent = `Could not check entries for ${formatHourRange(previousHour)}.`;
    return;
  }
  const alreadyDrawn = quizCachedDraw && quizCachedDraw.hour === previousHour;
  if (entriesCount > 0 && !alreadyDrawn) {
    hint.textContent = `Hour ${previousHour.slice(11, 13)}:00 closed, ready to draw.`;
    hint.classList.add("ready");
  } else if (entriesCount > 0) {
    hint.textContent = `Hour ${formatHourRange(previousHour)} is already drawn.`;
  } else {
    hint.textContent = `No entries in ${formatHourRange(previousHour)}.`;
  }
}

async function refreshQuizCloud() {
  const badge = $("quizCloudBadge");
  try {
    const health = await api("/api/quiz/cloud/health");
    quizCloudReady = true;
    const serverMs = Date.parse(health.server_time || "");
    if (Number.isFinite(serverMs)) quizServerOffsetMs = serverMs - Date.now();
    badge.textContent = "Cloud: online";
    badge.className = "badge ok";

    const current = health.colombo_hour || "";
    const previous = previousColomboHour(current);
    $("quizCloudHour").textContent = current
      ? `Current ${formatHourRange(current)} · Asia/Colombo · previous ${formatHourRange(previous)}`
      : "Cloud clock unavailable.";
    if (!quizHourAutoValue || $("quizDrawHour").value === quizHourAutoValue) {
      quizHourAutoValue = previous;
      $("quizDrawHour").value = previous;
    }

    const latest = await api("/api/quiz/cloud/draw/latest");
    quizCachedDraw = latest.draw;

    let entries = null;
    if (previous) {
      try {
        const leaderboard = await api(`/api/quiz/cloud/leaderboard?hour=${encodeURIComponent(previous)}`);
        entries = (leaderboard.rows || []).length;
      } catch (_) {}
    }
    $("quizDrawError").textContent = "";
    renderQuizDraw();
    renderQuizHint(previous, entries);
  } catch (err) {
    quizCloudReady = false;
    badge.textContent = "Cloud: offline";
    badge.className = "badge bad";
    $("quizCloudHour").textContent = "Cloud quiz unavailable. Check quiz.public_url and tokens.";
    $("quizCloudHint").textContent = err.message;
    $("quizCloudHint").classList.remove("ready");
    renderQuizDraw();
  }
}

async function drawQuizHour() {
  const hour = $("quizDrawHour").value.trim();
  if (hour && !/^\d{4}-\d{2}-\d{2}T\d{2}$/.test(hour)) {
    $("quizDrawError").textContent = "Use YYYY-MM-DDTHH for the hour.";
    return;
  }
  if (!window.confirm(hour ? `Draw the ${formatHourRange(hour)} hour now?` : "Draw the last closed hour now?")) {
    return;
  }
  quizDrawBusy = true;
  $("quizDrawError").textContent = "";
  renderQuizDraw();
  try {
    const body = hour ? { hour } : {};
    const result = await api("/api/quiz/cloud/draw", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    quizCachedDraw = result.draw || quizCachedDraw;
    appendLog(
      result.draw?.winner_nickname
        ? `Quiz draw for ${formatHourRange(result.draw.hour)}: ${result.draw.winner_nickname} won.`
        : `Quiz draw for ${formatHourRange(result.draw?.hour)}: no winner.`,
    );
    await refreshQuizCloud();
  } catch (err) {
    $("quizDrawError").textContent = err.message;
    appendLog(`Quiz draw failed: ${err.message}`, "error");
    if (err.status === 409) refreshQuizCloud();
  } finally {
    quizDrawBusy = false;
    renderQuizDraw();
  }
}

async function redrawQuizHour() {
  const draw = quizCachedDraw;
  if (!draw) return;
  if (!claimWindowEnded(draw)) {
    $("quizDrawError").textContent = "Wait until the claim window ends before a redraw.";
    return;
  }
  if (!window.confirm(`Redraw ${formatHourRange(draw.hour)}? The old claim code stops working.`)) return;
  quizDrawBusy = true;
  $("quizDrawError").textContent = "";
  renderQuizDraw();
  try {
    const result = await api("/api/quiz/cloud/draw/redraw", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ hour: draw.hour, reason: "operator redraw" }),
    });
    quizCachedDraw = result.draw || quizCachedDraw;
    appendLog(
      result.draw?.winner_nickname
        ? `Quiz redraw for ${formatHourRange(result.draw.hour)}: ${result.draw.winner_nickname} won.`
        : `Quiz redraw for ${formatHourRange(result.draw?.hour)}: no winner.`,
    );
    await refreshQuizCloud();
  } catch (err) {
    $("quizDrawError").textContent = err.message;
    appendLog(`Quiz redraw failed: ${err.message}`, "error");
  } finally {
    quizDrawBusy = false;
    renderQuizDraw();
  }
}

async function replayQuizDraw() {
  try {
    await api("/api/quiz/cloud/draw/replay", { method: "POST" });
    appendLog("Winner announcement shown again on the visitor screen.");
  } catch (err) {
    $("quizDrawError").textContent = err.message;
    appendLog(`Could not replay the draw: ${err.message}`, "error");
  }
}

async function verifyQuizClaim() {
  const code = $("quizClaimCode").value.trim();
  if (!code) {
    setClaimResult("Enter the code shown on the winner's phone.", "bad");
    return;
  }
  quizClaimBusy = true;
  renderQuizDraw();
  try {
    const result = await api("/api/quiz/cloud/claim/verify", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code }),
    });
    if (result.offline) {
      setClaimSource(`Offline check · ${formatCacheAge(result.cache_age_seconds)}`, "warn");
      const decision = result.decision || "Do not give the print slot yet";
      setClaimDecision(decision, decision.startsWith("OK") ? "ok" : "bad");
    } else {
      setClaimSource("");
      setClaimDecision("");
    }

    if (result.valid) {
      const redeemed = result.redeemed ? ` · already redeemed ${formatColomboTime(result.redeemed_at)}` : "";
      setClaimResult(
        `Valid: ${result.nickname} · ${result.score} points · ${formatHourRange(result.hour)}${redeemed}`,
        "ok",
      );
      appendLog(`Claim code valid for ${result.nickname}.`);
      if (result.redeemed) refreshQuizCloud();
    } else if (result.reason === "not_in_cache_yet") {
      setClaimResult("Not in the offline cache. It may be newer than the last sync. Retry when online.", "bad");
      appendLog("Claim code checked offline: not in the cache yet.", "warn");
    } else {
      const reasons = {
        revoked: "code revoked",
        redrawn: "draw was redrawn",
        expired: "claim window ended",
        not_found: "code not found",
      };
      setClaimResult(`Not valid: ${reasons[result.reason] || "code not valid"}.`, "bad");
      appendLog("Claim code checked: not valid.", "warn");
    }
  } catch (err) {
    setClaimResult(err.message, "bad");
    appendLog(`Claim check failed: ${err.message}`, "error");
  } finally {
    quizClaimBusy = false;
    renderQuizDraw();
  }
}

async function redeemQuizClaim() {
  const code = $("quizClaimCode").value.trim();
  if (!code) {
    setClaimResult("Enter the code shown on the winner's phone.", "bad");
    return;
  }
  if (!quizClaimPendingKey || quizClaimPendingCode !== code) {
    quizClaimPendingKey = newIdempotencyKey();
    quizClaimPendingCode = code;
  }
  quizClaimBusy = true;
  renderQuizDraw();
  try {
    const result = await api("/api/quiz/cloud/claim/redeem", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code, idempotency_key: quizClaimPendingKey }),
    });
    if (result.queued) {
      setClaimResult("Queued: cloud offline. It will be sent when the cloud is back.", "");
      appendLog("Redeem queued until the cloud is back.", "warn");
      await refreshQuizQueue();
      return;
    }
    setClaimResult(
      `Redeemed: ${result.nickname} · ${result.score} points · ${formatHourRange(result.hour)}.`,
      "ok",
    );
    appendLog(`Claim redeemed for ${result.nickname}.`);
    quizClaimPendingKey = null;
    quizClaimPendingCode = "";
    $("quizClaimCode").value = "";
    refreshQuizCloud();
    refreshQuizQueue();
  } catch (err) {
    setClaimResult(err.message, "bad");
    appendLog(`Claim redeem failed: ${err.message}`, "error");
    if (err.status && err.status < 500) {
      quizClaimPendingKey = null;
      quizClaimPendingCode = "";
    }
  } finally {
    quizClaimBusy = false;
    renderQuizDraw();
  }
}

// Plate dial: hand follows the turntable; the active laser's camera beam lights up.
function setDialAngle(deg) {
  const a = ((Number(deg) || 0) % 360 + 360) % 360;
  $("dialHand").setAttribute("transform", `rotate(${a})`);
  $("dialRead").textContent = `${Math.round(a)}°`;
}

function setDialLaser(id) {
  [1, 2, 3].forEach((n) => $(`dialCam${n}`).classList.toggle("lasing", Number(id) === n));
}

function connectWebSocket() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  ws = new WebSocket(`${proto}//${location.host}/ws`);
  const badge = $("wsBadge");

  ws.onopen = () => {
    badge.textContent = "WS: live";
    badge.className = "badge ok";
  };

  ws.onclose = () => {
    badge.textContent = "WS: reconnecting";
    badge.className = "badge bad";
    setTimeout(connectWebSocket, 1500);
  };

  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.type === "state_snapshot") {
      applyState(msg.state);
      (msg.state.logs || []).forEach((l) => appendLog(l.message, l.level, l.fix));
      if (msg.quiz_draw !== undefined) {
        quizCachedDraw = msg.quiz_draw;
        renderQuizDraw();
      }
    } else if (msg.type === "state") {
      applyState(msg);
    } else if (msg.type === "angle") {
      $("angleDisplay").textContent = `Angle: ${Number(msg.angle_deg).toFixed(1)}°`;
      setDialAngle(msg.angle_deg);
    } else if (msg.type === "laser") {
      $("headerLaserDot").classList.toggle("active", Number(msg.active_laser) > 0);
      setDialLaser(msg.active_laser);
    } else if (msg.type === "progress") {
      $("progressFill").style.width = `${msg.percent || 0}%`;
      $("progressText").textContent = msg.message || `${msg.percent}%`;
      $("etaText").textContent = msg.eta_s != null ? `ETA: ${Math.round(msg.eta_s)}s` : "ETA: --";
    } else if (msg.type === "log" || msg.type === "error") {
      appendLog(msg.message, msg.type === "error" ? "error" : msg.level || "info", msg.fix || "");
    } else if (msg.type === "result_ready") {
      refreshResults();
    } else if (msg.type === "quiz_draw") {
      quizCachedDraw = msg.draw || null;
      renderQuizDraw();
      appendLog(
        quizCachedDraw?.winner_nickname
          ? `Hourly draw: ${quizCachedDraw.winner_nickname} won ${formatHourRange(quizCachedDraw.hour)}.`
          : `Hourly draw: no winner for ${formatHourRange(quizCachedDraw?.hour)}.`,
      );
      refreshQuizCloud();
    }
  };
}

function applyState(st) {
  if (!st) return;
  if (typeof st.demo_mode === "boolean") {
    $("demoToggle").checked = st.demo_mode;
    $("demoDoorRow").hidden = !st.demo_mode;
  }
  if (st.door_open !== undefined || st.paused_reason !== undefined) {
    updateDoorState(st.door_open, st.paused_reason);
  }
  if (st.angle_deg != null) {
    $("angleDisplay").textContent = `Angle: ${Number(st.angle_deg).toFixed(1)}°`;
    setDialAngle(st.angle_deg);
  }
  if (st.active_laser != null) setDialLaser(st.active_laser);
  if (st.progress != null) {
    $("progressFill").style.width = `${st.progress}%`;
  }
  if (st.status_text) {
    $("progressText").textContent = st.status_text;
  }
  if (st.current_scan) {
    const sel = $("procScanSelect");
    if ([...sel.options].some((o) => o.value === st.current_scan)) {
      sel.value = st.current_scan;
    }
  }
}

async function refreshHealth() {
  try {
    const h = await api("/api/health");
    setPill("healthCtrl", "Controller", h.controller);
    setPill("healthCam1", "Cam 1 (Top)", h.cameras["1"]);
    setPill("healthCam2", "Cam 2 (Side)", h.cameras["2"]);
    setPill("healthCam3", "Cam 3 (Bottom)", h.cameras["3"]);
    updateDoorState(h.door_open, h.state && h.state.paused_reason);
    if (h.demo) {
      $("demoDoorRow").hidden = false;
      $("demoDoorToggle").checked = Boolean(h.door_open);
    }
    $("cpuRamMetric").textContent = `CPU: ${Math.round(h.cpu_percent)}% | RAM: ${Math.round(h.ram_percent)}%`;
    if (h.charger_plugged === true) {
      $("chargerMetric").textContent = "Power: Charger Plugged In";
    } else if (h.charger_plugged === false) {
      $("chargerMetric").textContent = "Power: ON BATTERY (Plug in!)";
    } else {
      $("chargerMetric").textContent = "Power: AC";
    }
    await refreshChecklist(h.charger_plugged);
  } catch (err) {
    appendLog(`Health check failed: ${err.message}`, "warn");
  }
}

function setPill(id, label, online) {
  const el = $(id);
  el.textContent = `${label}: ${online ? "ONLINE" : "OFFLINE"}`;
  el.className = `status-item ${online ? "online" : "offline"}`;
}

function updateDoorState(doorOpen, pausedReason) {
  const el = $("healthDoor");
  const open = doorOpen === true;
  el.textContent = `Door: ${open ? "OPEN" : "shut"}`;
  el.className = `status-item ${open ? "offline" : "online"}`;
  $("doorBanner").hidden = !(open || pausedReason === "door");
  $("btnPauseScan").textContent = pausedReason === "door" ? "Resume" : "Pause";
}

async function refreshNetwork() {
  try {
    const n = await api("/api/network");
    const inetTxt = n.internet.reachable
      ? `ONLINE via ${n.internet.adapter || "adapter"} (${n.internet.outbound_ip || ""})`
      : "OFFLINE (laser-only works; connect Ethernet/tethering for cloud AI)";
    const hwTxt = n.hardware_reachable
      ? "ONLINE (192.168.4.x reachable)"
      : "OFFLINE (join Wi-Fi Scanner3D with static IP 192.168.4.2)";

    $("networkSummary").innerHTML = `
      <div><strong>Scanner Wi-Fi:</strong> ${hwTxt}</div>
      <div><strong>Internet:</strong> ${inetTxt}</div>
      <div><strong>Quiz URL (QR):</strong> ${n.quiz_url}</div>
      <div><strong>Remote Visitor URL(s):</strong> ${(n.visitor_urls || []).join(" , ") || "--"}</div>
    `;
  } catch (err) {
    appendLog(`Network check failed: ${err.message}`, "warn");
  }
}

async function refreshChecklist(chargerPlugged) {
  let powerInfo = null;
  if (window.kioskBridge) {
    try {
      const data = await window.kioskBridge.getStartupChecklist();
      powerInfo = data.power_plan;
    } catch (_) {}
  }
  const items = [
    {
      label: chargerPlugged === false ? "Plug in laptop charger!" : "Charger plugged in",
      cls: chargerPlugged === false ? "warn" : "done",
    },
    {
      label:
        powerInfo && powerInfo.high_performance === true
          ? "High performance power plan active"
          : "Set High performance power plan",
      cls: powerInfo && powerInfo.high_performance === true ? "done" : "warn",
    },
    { label: "Windows Update paused for exhibition", cls: "" },
    { label: "Windows Focus Assist ON", cls: "" },
  ];
  $("startupChecklist").innerHTML = items
    .map((it) => `<li class="${it.cls}">${it.label}</li>`)
    .join("");
}

function median(values) {
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

async function refreshCalibration() {
  try {
    const data = await api("/api/calibration/status");
    const rows = Object.entries(data.cameras).map(([cid, info]) => {
      const err = info.errors || {};
      const intTxt = info.has_intrinsics ? `OK (${err.intrinsics_rms_px ?? "?"} px)` : "Missing";
      const ttTxt = info.has_turntable
        ? `OK (sign ${err.rotation_sign ?? info.rotation_sign ?? "?"}, ${err.turntable_radial_std_mm ?? "?"} mm)`
        : "Missing";
      const lasTxt = info.has_laser ? `OK (${err.laser_rms_mm ?? "?"} mm)` : "Missing";
      return `
        <div class="calib-row">
          <strong>Cam ${cid} (${info.name}, ${info.board_face})</strong>
          <span>Intrinsics: ${intTxt} | Turntable: ${ttTxt} | Laser: ${lasTxt}</span>
        </div>`;
    });
    $("calibStatusTable").innerHTML = rows.join("");

    let anyStale = false;
    let latestCheckAt = "";
    const estimateRows = [];
    const valid = [];
    Object.entries(data.cameras).forEach(([cid, info]) => {
      if (info.turntable_stale) anyStale = true;
      const check = info.turntable_check;
      if (!check) return;
      if (check.at && check.at > latestCheckAt) latestCheckAt = check.at;
      if (check.error) {
        estimateRows.push(`
          <div class="calib-row">
            <strong>Cam ${cid}</strong>
            <span>${check.error}</span>
          </div>`);
        return;
      }
      const measured = Number(check.measured_deg);
      const correction = Number(check.correction_pct);
      const suggested = Number(check.hspr_suggested);
      estimateRows.push(`
        <div class="calib-row">
          <strong>Cam ${cid}</strong>
          <span>Commanded 360°, measured ${measured.toFixed(1)}°, correction ${correction >= 0 ? "+" : ""}${correction.toFixed(1)}% (${check.pairs} pairs, ${check.rejected_pairs} rejected)</span>
        </div>`);
      if (Number.isFinite(suggested)) {
        valid.push({ hspr: suggested, at: check.at || "" });
      }
    });

    $("staleWarningCalib").hidden = !anyStale;

    if (latestCheckAt && latestCheckAt !== hsprCheckAt) {
      hsprConfirmRequested = false;
      hsprConfirmArmed = false;
    }
    if (latestCheckAt) hsprCheckAt = latestCheckAt;

    const suggestions = valid.map((item) => item.hspr);
    const previousSuggestion = hsprSuggestion;
    hsprSuggestion = suggestions.length ? (suggestions.length === 1 ? suggestions[0] : median(suggestions)) : null;
    if (previousSuggestion !== hsprSuggestion) hsprConfirmArmed = false;
    hsprDisagree = false;
    if (suggestions.length > 1) {
      const spread = (Math.max(...suggestions) - Math.min(...suggestions)) / hsprSuggestion;
      hsprDisagree = spread > 0.01;
    }

    const currentHspr = Number(data.hspr_current);
    const medianCorrection =
      hsprSuggestion != null && Number.isFinite(currentHspr) && currentHspr > 0
        ? 100 * (hsprSuggestion / currentHspr - 1)
        : null;
    const confirmed = medianCorrection != null && Math.abs(medianCorrection) < 0.3;

    let text = "No usable estimate yet. Run the turntable sweep.";
    if (confirmed) {
      text = `Turntable scale confirmed (correction ${Math.abs(medianCorrection).toFixed(1)}%).`;
    } else if (hsprSuggestion != null) {
      const source = suggestions.length === 1 ? "1 camera" : `median of ${suggestions.length} cameras`;
      text = `Suggested ${hsprSuggestion.toFixed(1)} half-steps/rev (${source}).`;
      if (hsprDisagree) {
        text += " Cameras disagree by more than 1%. Check the board and run the sweep again, or click Save twice to use the median.";
      }
    }
    $("hsprCheckText").textContent = text;
    $("hsprEstimates").innerHTML = estimateRows.join("");
    $("btnHsprSave").disabled = hsprSuggestion == null;
    $("btnHsprSave").hidden = confirmed;
    $("btnHsprDiscard").hidden = confirmed;
    if (!hsprConfirmArmed) $("btnHsprSave").textContent = "Save correction";

    if (confirmed) {
      hsprDismissedAt = null;
      if (!data.hspr_measured && !hsprConfirmRequested) {
        hsprConfirmRequested = true;
        api("/api/turntable/confirm", { method: "POST" })
          .then(() => {
            refreshTurntable();
            refreshCalibration();
          })
          .catch((err) => {
            hsprConfirmRequested = false;
            appendLog(err.message, "warn");
          });
      }
    }

    const dismissed = hsprDismissedAt != null && hsprDismissedAt === hsprCheckAt;
    $("hsprCheckCard").hidden = estimateRows.length === 0 || dismissed;
  } catch (err) {
    appendLog(`Calibration status error: ${err.message}`, "warn");
  }
}

async function refreshTurntable() {
  try {
    const data = await api("/api/turntable");
    $("hsprWarning").hidden = data.hspr_measured === true;
    $("staleWarning").hidden = !(data.stale_cameras || []).length;
    if (data.last_turn && data.last_turn.done) {
      $("hsprManualResult").textContent =
        "Turn finished. Enter how many degrees it stopped short or over, then save.";
    }
  } catch (err) {
    // Leave the last known warnings in place while the backend is busy or offline.
  }
}

async function refreshResults() {
  try {
    const data = await api("/api/results");
    const list = $("resultsList");
    const sel = $("procScanSelect");
    const prevVal = sel.value;
    sel.innerHTML = "";

    if (!data.results.length) {
      list.textContent = "No scans saved in scans/ yet.";
      return;
    }

    list.innerHTML = "";
    data.results.forEach((r) => {
      const opt = document.createElement("option");
      opt.value = r.name;
      opt.textContent = r.name;
      sel.appendChild(opt);

      const sz = r.final_size_mm ? r.final_size_mm.join(" x ") + " mm" : "Not merged yet";
      const row = document.createElement("div");
      row.className = "result-item";
      row.innerHTML = `
        <div>
          <strong>${r.name}</strong>
          <div class="muted">Size: ${sz} | ${r.ai_used ? "AI + Laser" : r.has_final ? "Laser-only" : "Raw"} ${
        r.fit_error_mm != null ? `| Fit: ${r.fit_error_mm} mm` : ""
      }</div>
        </div>
        <button class="btn btn-primary btn-sm">Show on Visitor</button>
      `;
      row.querySelector("button").onclick = async () => {
        await api(`/api/visitor/show/${encodeURIComponent(r.name)}`, { method: "POST" });
        appendLog(`Showing '${r.name}' on Visitor screen.`);
      };
      list.appendChild(row);
    });

    if (prevVal && [...sel.options].some((o) => o.value === prevVal)) {
      sel.value = prevVal;
    }
  } catch (err) {
    appendLog(`Failed to load results: ${err.message}`, "warn");
  }
}

function grabThumbnails() {
  const ts = Date.now();
  [1, 2, 3].forEach((cid) => {
    $(`thumb${cid}`).src = `/api/camera/${cid}/snapshot?t=${ts}`;
  });
}

function selectedScan() {
  return $("procScanSelect").value || $("scanNameInput").value.trim();
}

function openPinModal() {
  $("pinInput").value = "";
  $("pinError").textContent = "";
  $("pinModal").classList.remove("hidden");
  $("pinInput").focus();
}

function closePinModal() {
  $("pinModal").classList.add("hidden");
}

function wireEvents() {
  $("demoToggle").onchange = async (e) => {
    await api(`/api/demo?enabled=${e.target.checked}`, { method: "POST" });
    $("demoDoorRow").hidden = !e.target.checked;
    refreshHealth();
    refreshNetwork();
  };

  $("demoDoorToggle").onchange = async (e) => {
    await api(`/api/demo?enabled=${$("demoToggle").checked}&door_open=${e.target.checked}`, { method: "POST" });
    refreshHealth();
  };

  $("btnRefreshAll").onclick = () => {
    refreshHealth();
    refreshNetwork();
    refreshCalibration();
    refreshResults();
  };

  $("btnCheckNetwork").onclick = refreshNetwork;
  $("btnCaptureThumbs").onclick = grabThumbnails;

  $("btnStartScan").onclick = async () => {
    try {
      const res = await api("/api/scan/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: $("scanNameInput").value.trim() || null,
          quick: $("scanModeSelect").value === "quick",
          capture_dark: $("darkFramesCheck").checked,
          demo: $("demoToggle").checked,
        }),
      });
      appendLog(`Started scan '${res.scan_name}' (demo=${res.demo}).`);
    } catch (err) {
      appendLog(err.message, "error");
    }
  };

  $("btnPauseScan").onclick = () => api("/api/scan/pause", { method: "POST" }).catch((e) => appendLog(e.message, "error"));
  $("btnStopScan").onclick = () => api("/api/scan/stop", { method: "POST" }).catch((e) => appendLog(e.message, "error"));

  $("btnLightsOn").onclick = () => api("/api/hardware/lights", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ on: true }) });
  $("btnLightsOff").onclick = () => api("/api/hardware/lights", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ on: false }) });

  [1, 2, 3].forEach((cid) => {
    $(`btnLaser${cid}`).onclick = async () => {
      const turningOn = !laserStates[cid];
      laserStates = turningOn ? { 1: false, 2: false, 3: false, [cid]: true } : { ...laserStates, [cid]: false };
      await api("/api/hardware/laser", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: cid, on: laserStates[cid] }),
      });
    };
  });
  $("btnLasersOff").onclick = () => {
    laserStates = { 1: false, 2: false, 3: false };
    return api("/api/hardware/laser", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: 0, on: false }) });
  };
  $("btnStep2").onclick = () => api("/api/hardware/step", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ deg: 2 }) });
  $("btnStep45").onclick = () => api("/api/hardware/step", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ deg: 45 }) });
  $("btnZero").onclick = () => api("/api/hardware/zero", { method: "POST" });
  $("btnRelease").onclick = () => api("/api/hardware/release", { method: "POST" });

  // Turntable scale
  $("btnHsprSave").onclick = async () => {
    if (hsprSuggestion == null) return;
    if (hsprDisagree && !hsprConfirmArmed) {
      hsprConfirmArmed = true;
      $("btnHsprSave").textContent = "Click again to save anyway";
      appendLog("Cameras disagree by more than 1%. Click Save again to use the median.", "warn");
      return;
    }
    try {
      const r = await api("/api/turntable/apply", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ hspr: hsprSuggestion }),
      });
      appendLog(`Turntable scale saved: ${Number(r.halfsteps_per_plate_rev).toFixed(1)} half-steps/rev.`);
      if (r.warning) appendLog(r.warning, "warn");
      if ((r.stale_cameras || []).length) {
        appendLog("Turntable scale changed. Redo the turntable step for all 3 cameras.", "warn");
      }
      hsprConfirmArmed = false;
      $("btnHsprSave").textContent = "Save correction";
      refreshTurntable();
      refreshCalibration();
    } catch (err) {
      appendLog(err.message, "error");
    }
  };
  $("btnHsprDiscard").onclick = () => {
    hsprDismissedAt = hsprCheckAt;
    $("hsprCheckCard").hidden = true;
    hsprConfirmArmed = false;
    $("btnHsprSave").textContent = "Save correction";
  };
  $("btnTurnRevolution").onclick = async () => {
    try {
      await api("/api/turntable/turn-revolution", { method: "POST" });
      appendLog("Turning exactly one revolution. Wait for it to finish, then read the line.");
      $("hsprManualResult").textContent = "Turning…";
    } catch (err) {
      appendLog(err.message, "error");
    }
  };
  $("btnHsprManualSave").onclick = async () => {
    const degrees = Number.parseFloat($("hsprErrorInput").value);
    if (!Number.isFinite(degrees)) {
      return appendLog("Enter how many degrees it was short (+) or over (−).", "warn");
    }
    try {
      const r = await api("/api/turntable/manual", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ degrees_short: degrees }),
      });
      appendLog(`Turntable scale saved: ${Number(r.halfsteps_per_plate_rev).toFixed(1)} half-steps/rev.`);
      if (r.warning) appendLog(r.warning, "warn");
      if ((r.stale_cameras || []).length) {
        appendLog("Turntable scale changed. Redo the turntable step for all 3 cameras.", "warn");
      }
      $("hsprManualResult").textContent = "Correction saved.";
      refreshTurntable();
      refreshCalibration();
    } catch (err) {
      appendLog(err.message, "error");
    }
  };

  // Calibration Wizard
  $("btnCalibIntCap").onclick = async () => {
    const cid = $("calibCamSelect").value;
    try {
      const r = await api(`/api/calibration/${cid}/intrinsics/capture`, { method: "POST" });
      appendLog(
        r.detected
          ? `Cam ${cid} board detected (${r.count} photos captured).`
          : `Cam ${cid} checkerboard NOT detected—hold flatter and better lit.`,
        r.detected ? "info" : "warn"
      );
    } catch (e) {
      appendLog(e.message, "error");
    }
  };
  $("btnCalibIntSolve").onclick = async () => {
    const cid = $("calibCamSelect").value;
    try {
      await api(`/api/calibration/${cid}/intrinsics/solve`, { method: "POST" });
      refreshCalibration();
    } catch (e) {
      appendLog(e.message, "error");
    }
  };
  $("btnCalibTurntable").onclick = async () => {
    const cid = $("calibCamSelect").value;
    try {
      await api(`/api/calibration/${cid}/turntable`, { method: "POST" });
      appendLog(`Started 15° turntable sweep for Cam ${cid}...`);
      setTimeout(refreshCalibration, 6000);
    } catch (e) {
      appendLog(e.message, "error");
    }
  };
  $("btnCalibLaserCap").onclick = async () => {
    const cid = $("calibCamSelect").value;
    try {
      const r = await api(`/api/calibration/${cid}/laser/capture_pose`, { method: "POST" });
      appendLog(`Cam ${cid} laser pose captured (${r.poses} poses stored).`);
    } catch (e) {
      appendLog(e.message, "error");
    }
  };
  $("btnCalibLaserSolve").onclick = async () => {
    const cid = $("calibCamSelect").value;
    try {
      await api(`/api/calibration/${cid}/laser/solve`, { method: "POST" });
      refreshCalibration();
    } catch (e) {
      appendLog(e.message, "error");
    }
  };

  // Processing pipeline
  const runProc = (step) => async () => {
    const scan = selectedScan();
    if (!scan) return appendLog("Select or enter a scan name first.", "warn");
    try {
      await api(`/api/process/${encodeURIComponent(scan)}/${step}`, { method: "POST" });
    } catch (e) {
      appendLog(e.message, "error");
    }
  };

  $("btnProcMask").onclick = runProc("mask");
  $("btnProcLaser").onclick = runProc("laser");
  $("btnProcKeyframes").onclick = runProc("keyframes");
  $("btnProcAI").onclick = runProc("ai");
  $("btnProcLaserOnly").onclick = runProc("merge?laser_only=true");

  $("btnImportAi").onclick = async () => {
    const scan = selectedScan();
    const file = $("importAiFile").files[0];
    if (!scan || !file) return appendLog("Choose both a scan and an AI mesh file.", "warn");
    const fd = new FormData();
    fd.append("file", file);
    try {
      await api(`/api/process/${encodeURIComponent(scan)}/import-ai`, { method: "POST", body: fd });
      appendLog(`Imported ${file.name} and started merge...`);
    } catch (e) {
      appendLog(e.message, "error");
    }
  };

  $("btnVisitorIdle").onclick = () => api("/api/visitor/idle", { method: "POST" });
  $("btnClearLog").onclick = () => {
    $("logBox").innerHTML = "";
  };

  // Hourly quiz draw
  $("btnQuizDraw").onclick = drawQuizHour;
  $("btnQuizRedraw").onclick = redrawQuizHour;
  $("btnQuizReplay").onclick = replayQuizDraw;
  $("btnQuizVerify").onclick = verifyQuizClaim;
  $("btnQuizRedeem").onclick = redeemQuizClaim;
  $("btnQuizQueueFlush").onclick = flushQuizQueue;
  $("quizClaimCode").addEventListener("keydown", (event) => {
    if (event.key === "Enter") redeemQuizClaim();
  });

  // Kiosk & PIN modal
  $("btnReopenVisitor").onclick = () => {
    if (window.kioskBridge) window.kioskBridge.reopenVisitorWindow();
    else window.open("/visitor/", "_blank");
  };
  $("btnOpenPinModal").onclick = openPinModal;
  $("btnPinCancel").onclick = closePinModal;
  $("btnPinConfirm").onclick = async () => {
    const pin = $("pinInput").value.trim();
    if (!window.kioskBridge) {
      $("pinError").textContent = "Exit PIN only applies inside Electron kiosk mode.";
      return;
    }
    const res = await window.kioskBridge.verifyAndExit(pin);
    if (!res.ok) $("pinError").textContent = res.error || "Wrong PIN";
  };

  if (window.kioskBridge) {
    window.kioskBridge.onPromptExitPin(openPinModal);
  }
}

document.addEventListener("DOMContentLoaded", () => {
  wireEvents();
  connectWebSocket();
  refreshHealth();
  refreshNetwork();
  refreshCalibration();
  refreshTurntable();
  refreshResults();
  refreshQuizCloud();
  refreshQuizSync();
  refreshQuizQueue();
  setInterval(refreshHealth, 5000);
  setInterval(refreshCalibration, 5000);
  setInterval(refreshTurntable, 5000);
  setInterval(refreshQuizCloud, 20000);
  setInterval(refreshQuizSync, 20000);
  setInterval(refreshQuizQueue, 20000);
});
