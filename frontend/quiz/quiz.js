/*
 * frontend/quiz/quiz.js
 *
 * What it does:
 *   Sends visitors to the cloud quiz. The old local quiz is gone, so this page
 *   never asks local questions and never keeps a local leaderboard.
 *
 * How to run:
 *   Served by backend/server.py at /quiz. Set quiz.public_url in config.json
 *   to the Vercel quiz URL.
 */

const notice = document.getElementById("quizNotice");
const link = document.getElementById("cloudLink");

function showNotice(message) {
  if (notice) notice.textContent = message;
}

function safeCloudUrl(value) {
  try {
    const url = new URL(String(value || "").trim());
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : "";
  } catch (_) {
    return "";
  }
}

(async () => {
  try {
    const response = await fetch("/api/network", { cache: "no-store" });
    const data = await response.json();
    const cloudUrl = safeCloudUrl(data.quiz_cloud_url);
    if (cloudUrl) {
      if (link) {
        link.href = cloudUrl;
        link.classList.remove("hidden");
      }
      window.location.replace(cloudUrl);
      return;
    }
  } catch (_) {
    // Fall through to the notice. There is no local quiz fallback.
  }

  showNotice("The quiz runs online. Ask the team for the quiz link.");
  if (link) link.classList.add("hidden");
})();
