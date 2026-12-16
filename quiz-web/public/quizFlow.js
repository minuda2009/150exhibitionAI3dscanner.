/*
 * quiz-web/public/quizFlow.js
 *
 * What it does:
 *   Small, DOM-free helpers for the phone quiz: entry-token storage keyed by
 *   Colombo hour, draw timing, polling delays and visitor-facing copy.
 *
 * How to run:
 *   Imported by quiz.js and by tests/frontend-flow.test.ts.
 */

export const ENTRY_PREFIX = "triscan.quiz.entry:";
export const LAST_KEY = "triscan.quiz.last";
export const ENTRY_MAX_AGE_MS = 2 * 60 * 60 * 1000;
export const STATUS_POLL_MS = 20_000;
export const LEADERBOARD_POLL_MS = 30_000;

const RETRY_DELAYS = [20_000, 40_000, 60_000];

function safeGet(storage, key) {
  try {
    return storage.getItem(key);
  } catch (_) {
    return null;
  }
}

function safeSet(storage, key, value) {
  try {
    storage.setItem(key, value);
    return true;
  } catch (_) {
    return false;
  }
}

function safeRemove(storage, key) {
  try {
    storage.removeItem(key);
  } catch (_) {
    // Storage can be unavailable in private mode. The UI still works in memory.
  }
}

function readJson(storage, key) {
  const raw = safeGet(storage, key);
  if (!raw) return null;
  try {
    return JSON.parse(raw);
  } catch (_) {
    return null;
  }
}

export function entryKey(hour) {
  return `${ENTRY_PREFIX}${hour}`;
}

export function writeEntry(storage, entry) {
  if (!entry || !entry.hour || !entry.token) return false;
  return safeSet(storage, entryKey(entry.hour), JSON.stringify(entry));
}

export function readEntry(storage, hour) {
  return readJson(storage, entryKey(hour));
}

export function clearEntry(storage, hour) {
  if (!hour) return;
  safeRemove(storage, entryKey(hour));
}

export function listEntries(storage, nowMs = Date.now()) {
  const entries = [];
  let length = 0;
  try {
    length = storage.length;
  } catch (_) {
    return entries;
  }
  for (let index = 0; index < length; index += 1) {
    let key = null;
    try {
      key = storage.key(index);
    } catch (_) {
      continue;
    }
    if (!key || !key.startsWith(ENTRY_PREFIX)) continue;
    const entry = readJson(storage, key);
    if (!entry || !entry.hour || !entry.token) continue;
    const savedAt = Number(entry.savedAt) || 0;
    if (savedAt && nowMs - savedAt > ENTRY_MAX_AGE_MS) {
      safeRemove(storage, key);
      continue;
    }
    entries.push(entry);
  }
  return entries.sort((left, right) => {
    const leftAt = drawAtMs(left);
    const rightAt = drawAtMs(right);
    return rightAt - leftAt || (Number(right.savedAt) || 0) - (Number(left.savedAt) || 0);
  });
}

export function latestEntry(storage, nowMs = Date.now()) {
  return listEntries(storage, nowMs)[0] || null;
}

export function writeLast(storage, last) {
  if (!last) return false;
  return safeSet(storage, LAST_KEY, JSON.stringify(last));
}

export function claimWindowEnded(status, nowMs = Date.now()) {
  const ends = Date.parse(status?.claim_window_ends_at || status?.claimWindowEndsAt || "");
  return Number.isFinite(ends) && nowMs >= ends;
}

export function wonResultActive(last, nowMs = Date.now()) {
  if (!last || last.state !== "won" || last.redeemed) return false;
  if (claimWindowEnded(last, nowMs)) return false;
  const savedAt = Number(last.savedAt) || 0;
  return Boolean(savedAt) && nowMs - savedAt <= ENTRY_MAX_AGE_MS;
}

export function readLast(storage, nowMs = Date.now()) {
  const last = readJson(storage, LAST_KEY);
  if (!wonResultActive(last, nowMs)) {
    safeRemove(storage, LAST_KEY);
    return null;
  }
  return last;
}

export function clearLast(storage) {
  safeRemove(storage, LAST_KEY);
}

export function drawAtMs(entry) {
  const parsed = Date.parse(entry?.drawAt || "");
  return Number.isFinite(parsed) ? parsed : 0;
}

export function msUntilDraw(entry, nowMs) {
  const at = drawAtMs(entry);
  return at ? Math.max(0, at - nowMs) : 0;
}

export function shouldPoll(entry, nowMs) {
  const at = drawAtMs(entry);
  return at === 0 || nowMs >= at;
}

export function pollDelay(errorCount) {
  const index = Math.min(Math.max(0, Number(errorCount) || 0), RETRY_DELAYS.length - 1);
  return RETRY_DELAYS[index];
}

export function isTerminal(state) {
  return state === "won" || state === "lost" || state === "no_draw";
}

export function formatTime(value) {
  const date = new Date(value || "");
  if (Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Colombo",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).format(date);
}

function entriesText(count) {
  const value = Number(count);
  if (!Number.isFinite(value) || value <= 0) return "";
  return `${value} ${value === 1 ? "entry" : "entries"} so far`;
}

function claimWindowText(status, nowMs) {
  if (status.redeemed) {
    return status.redeemed_at
      ? `Claimed at ${formatTime(status.redeemed_at)}.`
      : "This code has been claimed.";
  }
  const ends = Date.parse(status.claim_window_ends_at || "");
  if (!Number.isFinite(ends)) return "";
  if (nowMs >= ends) return "The claim window has ended. Ask the operator.";
  const minutes = Math.max(1, Math.ceil((ends - nowMs) / 60_000));
  return `Claim before ${formatTime(status.claim_window_ends_at)} (${minutes} min left).`;
}

export function submitView(draw) {
  const label = draw?.draw_at_label || formatTime(draw?.draw_at);
  switch (draw?.state) {
    case "pending":
      return {
        kind: "pending",
        title: label ? `You're in the draw for ${label}` : "You're in the draw",
        text: "You can close this page and come back after the draw.",
        canPoll: true,
      };
    case "pending_fallback":
      return {
        kind: "pending",
        title: label ? `You're in the draw for ${label}` : "You're in the draw",
        text: "Only if nobody gets 8/8 this hour. You can close this page and come back after the draw.",
        canPoll: true,
      };
    case "replay_not_entered":
      return {
        kind: "info",
        title: "Only your first attempt counts",
        text: "This score is on the leaderboard, but it cannot enter the draw.",
        canPoll: false,
      };
    case "not_qualified":
      return {
        kind: "info",
        title: "Not in the draw this time",
        text: "You need at least 6/8 to enter the draw.",
        canPoll: false,
      };
    default:
      return {
        kind: "info",
        title: "Your score is saved",
        text: "Keep an eye on the leaderboard.",
        canPoll: false,
      };
  }
}

export function statusView(status, nowMs = Date.now()) {
  if (!status || typeof status !== "object") {
    return {
      kind: "pending",
      title: "Checking the draw…",
      text: "Keep this page open.",
      meta: "",
      claimCode: "",
      claimWindow: "",
      claimWindowEndsAt: "",
      redeemed: false,
    };
  }

  if (status.state === "pending") {
    const drawAt = Date.parse(status.draw_at || "");
    const before = Number.isFinite(drawAt) && nowMs < drawAt;
    const label = status.draw_at_label || formatTime(status.draw_at);
    return {
      kind: "pending",
      title: before && label ? `You're in the draw for ${label}` : "The draw is running",
      text: before
        ? "Draw at " + label + " — you can close this page and come back."
        : "Keep this page open. We will check again in a few seconds.",
      meta: entriesText(status.entries_count),
      claimCode: "",
      claimWindow: "",
      claimWindowEndsAt: "",
      redeemed: false,
    };
  }

  if (status.state === "won") {
    return {
      kind: "won",
      title: "You've unlocked a print slot",
      text: "Show this code to the operator. Prints are paid for, winners included.",
      meta: entriesText(status.entries_count),
      claimCode: String(status.claim_code || ""),
      claimWindow: claimWindowText(status, nowMs),
      claimWindowEndsAt: String(status.claim_window_ends_at || ""),
      redeemed: Boolean(status.redeemed),
    };
  }

  if (status.state === "lost") {
    const noShow = status.reason === "no_show";
    return {
      kind: "lost",
      title: "Someone else won this hour",
      text: noShow
        ? "The winner did not claim in time. The draw was redone."
        : "Your score is on the leaderboard. Try again next hour.",
      meta: entriesText(status.entries_count),
      claimCode: "",
      claimWindow: "",
      claimWindowEndsAt: "",
      redeemed: false,
    };
  }

  if (status.state === "no_draw") {
    return {
      kind: "no_draw",
      title: "No draw this hour",
      text: "No one reached 6/8. Try again next hour.",
      meta: entriesText(status.entries_count),
      claimCode: "",
      claimWindow: "",
      claimWindowEndsAt: "",
      redeemed: false,
    };
  }

  return {
    kind: "pending",
    title: "Checking the draw…",
    text: "Keep this page open.",
    meta: entriesText(status.entries_count),
    claimCode: "",
    claimWindow: "",
    claimWindowEndsAt: "",
    redeemed: false,
  };
}
