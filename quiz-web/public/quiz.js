/*
 * quiz-web/public/quiz.js
 *
 * What it does:
 *   Phone quiz for visitors. It asks the cloud API for a round, submits the
 *   answers, then waits for the hourly draw. Pending entries are remembered in
 *   localStorage by Colombo hour, so a visitor can close the tab and reopen it
 *   after the draw without losing the entry.
 *
 * How to run:
 *   Served by Vercel from quiz-web/public. The API is /api/quiz/v2 on the same
 *   origin. There is no local quiz fallback.
 */

import * as api from "./quizApi.js";
import * as flow from "./quizFlow.js";

const $ = (id) => document.getElementById(id);
const LETTERS = ["A", "B", "C", "D"];
const STORAGE = window.localStorage;

let round = null;
let questions = [];
let answers = [];
let secondsPer = 20;
let qIndex = 0;
let deadline = 0;
let timerId = null;
let locked = false;
let submitting = false;
let lastResult = null;

let currentEntry = null;
let pollTimer = null;
let pollErrors = 0;
let pollGeneration = 0;
let statusAbort = null;
let claimTimer = null;
let leaderboardTimer = null;
let clockOffsetMs = 0;

function nowMs() {
  return Date.now() + clockOffsetMs;
}

function escapeHtml(value) {
  return String(value).replace(
    /[&<>"']/g,
    (character) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[character],
  );
}

function show(screen) {
  ["introSection", "playSection", "resultSection"].forEach((id) => {
    $(id).classList.toggle("hidden", id !== screen);
  });
  $("boardSection").classList.toggle("hidden", screen === "playSection");
  window.scrollTo({ top: 0 });
}

function setBoot(message) {
  const element = $("bootNote");
  element.textContent = message || "";
  element.classList.toggle("hidden", !message);
}

function showError(message) {
  const element = $("formError");
  element.textContent = message || "";
  element.classList.toggle("hidden", !message);
}

function updateStart() {
  $("startBtn").disabled = submitting || !($("nicknameInput").value.trim() && questions.length);
}

function hideWinner() {
  $("winnerBanner").classList.add("hidden");
}

function showWinner(view) {
  $("winnerBanner").classList.remove("hidden");
  $("winnerTitle").textContent = view.title;
  $("winnerSubtext").textContent = view.text;
  $("claimCode").textContent = view.claimCode || "";
  $("claimCode").classList.toggle("hidden", !view.claimCode);
  $("claimWindow").textContent = view.claimWindow || "";
  $("drawPanel").classList.add("hidden");
  $("tryNote").classList.add("hidden");
}

function setDrawPanel(view) {
  $("drawPanel").classList.remove("hidden");
  $("drawTitle").textContent = view.title || "";
  $("drawText").textContent = view.text || "";
  $("drawMeta").textContent = view.meta || "";
  $("statusNote").textContent = view.statusNote || "";
}

function hideDrawPanel() {
  $("drawPanel").classList.add("hidden");
}

function resetResultVisuals() {
  hideWinner();
  hideDrawPanel();
  $("tryNote").textContent = "So close. Have another go, or watch the big screen to learn more.";
  $("tryNote").classList.add("hidden");
  $("feedbackList").innerHTML = "";
}

// ---------------------------------------------------------------- start
async function loadRound() {
  setBoot("Loading a fresh round…");
  showError("");
  try {
    round = await api.createRound(api.getDeviceId());
    questions = Array.isArray(round.questions) ? round.questions : [];
    secondsPer = Number(round.seconds_per_question) || 20;
    $("ruleCount").textContent = String(questions.length);
    $("ruleSecs").textContent = `${secondsPer}s`;
    if (!questions.length) throw new Error("The quiz did not send any questions. Try again.");
    setBoot("");
  } catch (error) {
    round = null;
    questions = [];
    setBoot("");
    showError(error?.message || "The quiz is offline. Check your internet and reload.");
  }
  updateStart();
}

async function boot() {
  setBoot("Connecting to the quiz…");
  showError("");
  try {
    const health = await api.health();
    const serverTime = Date.parse(health.server_time || "");
    clockOffsetMs = Number.isFinite(serverTime) ? serverTime - Date.now() : 0;

    const pending = flow.latestEntry(STORAGE, nowMs());
    if (pending) {
      currentEntry = pending;
      show("resultSection");
      renderPendingFromEntry(pending);
      startStatusPolling(pending);
      loadLeaderboard();
      return;
    }

    const last = flow.readLast(STORAGE, nowMs());
    if (last) {
      const refreshed = await refreshLastWinner(last);
      if (refreshed.closed) {
        loadLeaderboard();
        return;
      }
      if (refreshed.last) {
        renderLastWinner(refreshed.last);
        loadLeaderboard();
        return;
      }
    }

    await loadRound();
    loadLeaderboard();
  } catch (error) {
    setBoot("");
    showError(error?.message || "The quiz is offline. Check your internet and reload.");
  }
}

function startQuiz() {
  const nickname = $("nicknameInput").value.trim();
  if (!nickname) {
    showError("Add a nickname first.");
    return;
  }
  if (!round || !questions.length) {
    showError("The quiz is not ready yet. Wait a moment, then try again.");
    return;
  }
  showError("");
  answers = new Array(questions.length).fill(null);
  qIndex = 0;
  show("playSection");
  renderQuestion();
}

// ---------------------------------------------------------------- play
function renderQuestion() {
  const question = questions[qIndex];
  locked = false;
  $("timesUp").classList.add("hidden");
  $("qCount").textContent = `Question ${qIndex + 1} of ${questions.length}`;
  $("qProgress").innerHTML = questions
    .map((_, index) => `<span class="${index < qIndex ? "done" : index === qIndex ? "now" : ""}"></span>`)
    .join("");
  $("questionBox").innerHTML = `
    <div class="q-title">${escapeHtml(question.question)}</div>
    <div class="options-list">
      ${question.options
        .map(
          (option, index) => `
        <button type="button" class="opt-btn" data-o="${index}">
          <span class="opt-letter">${LETTERS[index] || index + 1}</span>
          <span>${escapeHtml(option)}</span>
        </button>`,
        )
        .join("")}
    </div>`;
  $("questionBox").classList.remove("enter");
  void $("questionBox").offsetWidth;
  $("questionBox").classList.add("enter");
  startTimer();
}

function startTimer() {
  clearInterval(timerId);
  deadline = performance.now() + secondsPer * 1000;
  tick();
  timerId = setInterval(tick, 100);
}

function tick() {
  const left = Math.max(0, deadline - performance.now());
  const seconds = Math.ceil(left / 1000);
  $("clockNum").textContent = String(seconds);
  $("clock").classList.toggle("hurry", seconds <= 5);
  $("timeFill").style.width = `${(left / (secondsPer * 1000)) * 100}%`;
  $("timeFill").classList.toggle("hurry", seconds <= 5);
  if (left <= 0 && !locked) {
    locked = true;
    clearInterval(timerId);
    answers[qIndex] = -1;
    $("timesUp").classList.remove("hidden");
    document.querySelectorAll(".opt-btn").forEach((button) => (button.disabled = true));
    setTimeout(nextQuestion, 900);
  }
}

function choose(option) {
  if (locked) return;
  locked = true;
  clearInterval(timerId);
  answers[qIndex] = option;
  document.querySelectorAll(".opt-btn").forEach((button) => {
    button.classList.toggle("selected", Number(button.dataset.o) === option);
    button.disabled = true;
  });
  setTimeout(nextQuestion, 450);
}

function nextQuestion() {
  if (qIndex < questions.length - 1) {
    qIndex += 1;
    renderQuestion();
  } else {
    submitQuiz();
  }
}

// ---------------------------------------------------------------- submit
async function submitQuiz() {
  const nickname = $("nicknameInput").value.trim();
  submitting = true;
  updateStart();
  $("qCount").textContent = "Checking your answers…";
  $("questionBox").innerHTML = "";
  try {
    const data = await api.submitRound({
      token: round.token,
      id: api.getDeviceId(),
      nickname,
      answers: answers.map((answer) => (answer === null ? -1 : answer)),
    });
    data.nickname = nickname;
    lastResult = data;
    renderResult(data);
  } catch (error) {
    show("introSection");
    showError(`${error?.message || "Couldn't check your answers."} Try again.`);
    if (error?.status === 401) {
      round = null;
      questions = [];
      await loadRound();
      showError("This round expired. A new round is ready.");
    }
  } finally {
    submitting = false;
    updateStart();
  }
}

function renderFeedback(items) {
  $("feedbackList").innerHTML = (items || [])
    .map((item, index) => {
      const question = questions[index] || {};
      const title = item.question || question.question || `Question ${index + 1}`;
      const rightText = item.correct_text || (question.options ? question.options[item.correct_index] : "");
      const tag = item.correct ? ["ok", "Right"] : item.timed_out ? ["late", "Out of time"] : ["bad", "Not quite"];
      return `
        <div class="fb-item ${tag[0]}">
          <div class="fb-head"><span>${escapeHtml(title)}</span><span class="fb-tag ${tag[0]}">${tag[1]}</span></div>
          ${!item.correct && rightText ? `<p class="fb-exp"><strong>Answer:</strong> ${escapeHtml(rightText)}</p>` : ""}
          <p class="fb-exp">${escapeHtml(item.explanation || "")}</p>
        </div>`;
    })
    .join("");
}

function renderScore(score, total, nickname) {
  $("scoreValue").textContent = `${score} / ${total}`;
  $("scoreNickname").textContent = nickname ? `Played as ${nickname}` : "";
}

function renderResult(data) {
  show("resultSection");
  resetResultVisuals();
  renderScore(data.score, data.total, data.nickname);
  renderFeedback(data.feedback);
  if (data.leaderboard) renderLeaderboard(data.leaderboard);

  const draw = data.draw || {};
  const view = flow.submitView(draw);
  if (view.canPoll && draw.entry_token && draw.hour) {
    const entry = {
      hour: draw.hour,
      token: draw.entry_token,
      drawAt: draw.draw_at,
      score: data.score,
      total: data.total,
      nickname: data.nickname,
      feedback: data.feedback,
      savedAt: nowMs(),
    };
    currentEntry = entry;
    flow.writeEntry(STORAGE, entry);
    renderPendingFromEntry(entry);
    startStatusPolling(entry);
    return;
  }

  hideWinner();
  setDrawPanel({ ...view, statusNote: "" });
  $("tryNote").classList.toggle("hidden", view.kind === "pending");
}

// ---------------------------------------------------------------- draw status
function renderPendingFromEntry(entry) {
  const label = flow.formatTime(entry.drawAt);
  if (entry.score !== undefined && entry.total !== undefined) {
    renderScore(entry.score, entry.total, entry.nickname);
    if (!$("feedbackList").children.length) renderFeedback(entry.feedback);
  }
  hideWinner();
  setDrawPanel({
    title: label ? `You're in the draw for ${label}` : "You're in the draw",
    text: label
      ? `Draw at ${label} — you can close this page and come back.`
      : "You can close this page and come back.",
    meta: "",
    statusNote: "",
  });
  $("tryNote").classList.add("hidden");
}

function renderPendingStatus(view) {
  hideWinner();
  setDrawPanel({ ...view, statusNote: "" });
  $("tryNote").classList.add("hidden");
}

function finishWon(entry, status, view) {
  stopStatusPolling();
  stopClaimTimer();
  flow.clearEntry(STORAGE, entry.hour);
  if (view.redeemed || flow.claimWindowEnded(status, nowMs())) {
    flow.clearLast(STORAGE);
    currentEntry = null;
    renderClaimClosed(view);
    loadLeaderboard();
    return;
  }
  const source = lastResult || entry;
  const last = {
    state: "won",
    hour: entry.hour,
    claimCode: view.claimCode,
    claimWindowEndsAt: view.claimWindowEndsAt,
    redeemed: view.redeemed,
    redeemedAt: status.redeemed_at || null,
    score: source.score ?? null,
    total: source.total ?? null,
    nickname: source.nickname || "",
    feedback: source.feedback || [],
    entryToken: entry.token,
    drawAt: entry.drawAt,
    savedAt: nowMs(),
  };
  flow.writeLast(STORAGE, last);
  currentEntry = null;
  showWinner(view);
  startClaimTimer(status);
  loadLeaderboard();
}

function finishEnded(entry, view) {
  stopStatusPolling();
  stopClaimTimer();
  flow.clearEntry(STORAGE, entry.hour);
  flow.clearLast(STORAGE);
  currentEntry = null;
  hideWinner();
  setDrawPanel({ ...view, statusNote: "" });
  $("tryNote").textContent =
    view.kind === "no_draw"
      ? "Try again next hour."
      : "So close. Have another go, or watch the big screen to learn more.";
  $("tryNote").classList.remove("hidden");
  loadLeaderboard();
}

function finishExpired(entry) {
  stopStatusPolling();
  stopClaimTimer();
  flow.clearEntry(STORAGE, entry.hour);
  currentEntry = null;
  hideWinner();
  setDrawPanel({
    title: "This entry has expired",
    text: "Start a new quiz to try again.",
    meta: "",
    statusNote: "",
  });
  $("tryNote").classList.add("hidden");
}

function stopStatusPolling() {
  pollGeneration += 1;
  clearTimeout(pollTimer);
  pollTimer = null;
  statusAbort?.abort();
  statusAbort = null;
}

function startStatusPolling(entry) {
  stopStatusPolling();
  currentEntry = entry;
  pollErrors = 0;
  const generation = pollGeneration;

  const tick = async () => {
    if (generation !== pollGeneration) return;
    if (!currentEntry || currentEntry.hour !== entry.hour) return;
    if (document.visibilityState === "hidden") return;

    if (!flow.shouldPoll(entry, nowMs())) {
      renderPendingFromEntry(entry);
      const delay = Math.max(1000, flow.msUntilDraw(entry, nowMs()) + 1000);
      pollTimer = setTimeout(tick, delay);
      return;
    }

    statusAbort?.abort();
    statusAbort = new AbortController();
    try {
      const status = await api.drawStatus(entry.token, statusAbort.signal);
      if (generation !== pollGeneration) return;
      pollErrors = 0;
      const view = flow.statusView(status, nowMs());
      if (view.kind === "won") {
        finishWon(entry, status, view);
        return;
      }
      if (view.kind === "lost" || view.kind === "no_draw") {
        finishEnded(entry, view);
        return;
      }
      renderPendingStatus(view);
      pollTimer = setTimeout(tick, flow.STATUS_POLL_MS);
    } catch (error) {
      if (generation !== pollGeneration) return;
      if (error?.status === 404) {
        finishExpired(entry);
        return;
      }
      pollErrors += 1;
      renderPendingFromEntry(entry);
      $("statusNote").textContent = "Reconnecting…";
      pollTimer = setTimeout(tick, flow.pollDelay(pollErrors));
    }
  };

  tick();
}

function stopClaimTimer() {
  clearInterval(claimTimer);
  claimTimer = null;
}

function startClaimTimer(status) {
  stopClaimTimer();
  let closed = false;
  const update = () => {
    const view = flow.statusView(status, nowMs());
    $("claimWindow").textContent = view.claimWindow || "";
    if (view.redeemed || flow.claimWindowEnded(status, nowMs())) {
      closed = true;
      flow.clearLast(STORAGE);
      renderClaimClosed(view);
      stopClaimTimer();
    }
  };
  update();
  if (!closed) claimTimer = setInterval(update, 15_000);
}

function renderClaimClosed(view) {
  show("resultSection");
  resetResultVisuals();
  setDrawPanel({
    title: view.redeemed ? "This prize code has been claimed" : "The claim window has ended",
    text: view.redeemed
      ? "The operator has recorded this prize."
      : "Ask the operator if you need help with your prize.",
    meta: "",
    statusNote: "",
  });
  $("tryNote").classList.add("hidden");
}

async function refreshLastWinner(last) {
  if (!last.entryToken) return { last };
  try {
    const status = await api.drawStatus(last.entryToken);
    const view = flow.statusView(status, nowMs());
    if (view.kind === "won") {
      if (view.redeemed || flow.claimWindowEnded(status, nowMs())) {
        flow.clearLast(STORAGE);
        renderClaimClosed(view);
        return { closed: true };
      }
      return {
        last: {
          ...last,
          claimCode: view.claimCode || last.claimCode,
          claimWindowEndsAt: view.claimWindowEndsAt || last.claimWindowEndsAt,
          redeemed: view.redeemed,
        },
      };
    }
    if (view.kind === "lost" || view.kind === "no_draw") {
      flow.clearLast(STORAGE);
      return { last: null };
    }
  } catch (_) {
    // Offline: keep the saved code until the claim window ends.
  }
  return { last };
}

function renderLastWinner(last) {
  show("resultSection");
  resetResultVisuals();
  renderScore(last.score ?? 0, last.total ?? 0, last.nickname);
  renderFeedback(last.feedback);
  const status = {
    state: "won",
    claim_code: last.claimCode,
    claim_window_ends_at: last.claimWindowEndsAt,
    redeemed: last.redeemed,
    redeemed_at: last.redeemedAt,
  };
  showWinner(flow.statusView(status, nowMs()));
  startClaimTimer(status);
}

// ---------------------------------------------------------------- leaderboard
function renderLeaderboard(rows) {
  const element = $("leaderboardList");
  if (!rows || !rows.length) {
    element.innerHTML = '<div class="loading">No scores yet. Yours could be first.</div>';
    return;
  }
  element.innerHTML = rows
    .slice(0, 10)
    .map(
      (row, index) => `
      <div class="lb-row ${row.is_winner ? "winner" : ""}">
        <span class="lb-rank">${index + 1}</span>
        <span class="lb-name">${escapeHtml(row.nickname)}${row.is_winner ? '<span class="win-pill">Print slot</span>' : ""}</span>
        <strong>${row.score}/${row.total}</strong>
      </div>`,
    )
    .join("");
}

async function loadLeaderboard() {
  try {
    const data = await api.leaderboard();
    renderLeaderboard(data.rows || []);
    $("boardHour").textContent = data.hour_label ? `Hour ${data.hour_label}` : "";
  } catch (_) {
    // Keep the last leaderboard; the quiz itself still works.
  }
}

function startLeaderboardPolling() {
  clearTimeout(leaderboardTimer);
  leaderboardTimer = setTimeout(async () => {
    if (document.visibilityState !== "visible") return;
    await loadLeaderboard();
    startLeaderboardPolling();
  }, flow.LEADERBOARD_POLL_MS);
}

function startNewPlayer() {
  const last = flow.readLast(STORAGE, nowMs());
  if (last && !window.confirm("You have an unclaimed prize code — clear it?")) return;
  stopStatusPolling();
  stopClaimTimer();
  if (currentEntry) flow.clearEntry(STORAGE, currentEntry.hour);
  flow.clearLast(STORAGE);
  currentEntry = null;
  lastResult = null;
  $("nicknameInput").value = "";
  resetResultVisuals();
  show("introSection");
  loadRound();
}

// ---------------------------------------------------------------- wiring
$("nicknameInput").addEventListener("input", () => {
  showError("");
  updateStart();
});
$("nicknameInput").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !$("startBtn").disabled) startQuiz();
});
$("startBtn").addEventListener("click", startQuiz);
$("questionBox").addEventListener("click", (event) => {
  const button = event.target.closest(".opt-btn");
  if (button) choose(Number(button.dataset.o));
});
$("retryBtn").addEventListener("click", startNewPlayer);

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") {
    loadLeaderboard();
    startLeaderboardPolling();
    if (currentEntry) startStatusPolling(currentEntry);
  } else {
    stopStatusPolling();
    clearTimeout(leaderboardTimer);
  }
});

boot();
startLeaderboardPolling();
