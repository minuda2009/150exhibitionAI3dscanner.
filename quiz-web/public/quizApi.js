/*
 * quiz-web/public/quizApi.js
 *
 * What it does:
 *   Talks to the cloud quiz API. Same origin by default, so the Vercel
 *   deployment serves both the page and /api/quiz/v2.
 *
 * How to run:
 *   Imported by quiz.js. Change the meta tag quiz-api-base in index.html only
 *   if the API lives on another origin.
 */

const API_BASE =
  document.querySelector('meta[name="quiz-api-base"]')?.getAttribute("content") ||
  "/api/quiz/v2";
const DEVICE_KEY = "triscan.quiz.device_id";

export class QuizApiError extends Error {
  constructor(message, status = 0, body = null) {
    super(message);
    this.name = "QuizApiError";
    this.status = status;
    this.body = body;
  }
}

function deviceId() {
  try {
    const existing = localStorage.getItem(DEVICE_KEY);
    if (existing && /^[A-Za-z0-9_-]{8,128}$/.test(existing)) return existing;
  } catch (_) {
    // Fall through to an in-memory id.
  }
  const bytes = new Uint8Array(24);
  crypto.getRandomValues(bytes);
  const id = btoa(String.fromCharCode(...bytes))
    .replace(/\+/g, "-")
    .replace(/\//g, "_")
    .replace(/=+$/g, "");
  try {
    localStorage.setItem(DEVICE_KEY, id);
  } catch (_) {
    // Private mode: the id lasts for this page load only.
  }
  return id;
}

async function request(path, { method = "GET", body, signal, timeoutMs = 15_000 } = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  const abort = () => controller.abort();
  signal?.addEventListener("abort", abort, { once: true });

  try {
    const response = await fetch(`${API_BASE}${path}`, {
      method,
      headers: body ? { "Content-Type": "application/json" } : undefined,
      body: body ? JSON.stringify(body) : undefined,
      signal: controller.signal,
      cache: "no-store",
    });
    const text = await response.text();
    let data = {};
    if (text) {
      try {
        data = JSON.parse(text);
      } catch (_) {
        data = { error: text };
      }
    }
    if (!response.ok) {
      throw new QuizApiError(data.error || "The quiz service could not answer.", response.status, data);
    }
    return data;
  } catch (error) {
    if (error instanceof QuizApiError) throw error;
    if (error?.name === "AbortError") throw new QuizApiError("The quiz service took too long.", 0);
    throw new QuizApiError("The quiz service is offline. Check your internet and try again.", 0);
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", abort);
  }
}

export function getDeviceId() {
  return deviceId();
}

export function health() {
  return request("/health");
}

export function createRound(id = deviceId()) {
  return request("/round", { method: "POST", body: { device_id: id } });
}

export function submitRound({ token, id, nickname, answers }) {
  return request("/submit", {
    method: "POST",
    body: { token, device_id: id, nickname, answers },
  });
}

export function drawStatus(entryToken, signal) {
  return request("/draw/status", {
    method: "POST",
    body: { entry_token: entryToken },
    signal,
  });
}

export function leaderboard(hour) {
  const query = hour ? `?hour=${encodeURIComponent(hour)}` : "";
  return request(`/leaderboard${query}`);
}
