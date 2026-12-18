/*
 * Visitor draw announcement overlay.
 *
 * Shows the latest hourly winner, a Colombo-time claim countdown and short
 * confetti burst in the four scanner colours. The claim code never appears
 * here; the winner shows it on their phone.
 */

const COLORS = ["#3B6CFF", "#12B886", "#FF8A1F", "#FF3D6E"];
const WINNER_VISIBLE_MS = 20000;
const NO_WINNER_VISIBLE_MS = 8000;
const CONFETTI_MS = 6000;
const COLOMBO = "Asia/Colombo";

const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

function parseTime(value) {
  const ms = Date.parse(value || "");
  return Number.isFinite(ms) ? ms : null;
}

function colomboClock(value) {
  const ms = parseTime(value);
  if (ms === null) return "";
  return new Intl.DateTimeFormat("en-GB", {
    timeZone: COLOMBO,
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(new Date(ms));
}

function colomboHourRange(hour) {
  const match = /^(\d{4}-\d{2}-\d{2})T(\d{2})$/.exec(hour || "");
  if (!match) return "";
  const start = Number(match[2]);
  const end = (start + 1) % 24;
  return `${String(start).padStart(2, "0")}:00–${String(end).padStart(2, "0")}:00`;
}

export function createDrawOverlay() {
  const overlay = document.getElementById("drawOverlay");
  const canvas = document.getElementById("confettiCanvas");
  const title = document.getElementById("drawTitle");
  const winner = document.getElementById("drawWinner");
  const score = document.getElementById("drawScore");
  const windowText = document.getElementById("drawWindow");
  const hint = document.getElementById("drawHint");
  const hourText = document.getElementById("drawHour");
  const card = document.getElementById("drawCard");

  let offsetMs = 0;
  let hideTimer = null;
  let countdownTimer = null;
  let confettiFrame = null;
  let confettiStart = 0;
  let particles = [];

  function serverNow() {
    return Date.now() + offsetMs;
  }

  function syncServerTime(value) {
    const serverMs = parseTime(value);
    if (serverMs !== null) offsetMs = serverMs - Date.now();
  }

  function setText(el, value) {
    if (el) el.textContent = value;
  }

  function render(draw) {
    const noWinner = !draw || draw.status === "none" || !draw.winner_nickname;
    card?.classList.toggle("no-winner", noWinner);
    setText(hourText, draw ? colomboHourRange(draw.hour) : "");

    if (noWinner) {
      setText(title, "No print slot this hour");
      setText(winner, "No winner");
      if (score) score.hidden = true;
      setText(windowText, "The next draw opens after this hour closes.");
      setText(hint, "Scan the quiz QR code to try again next hour.");
      return;
    }

    setText(title, "Print slot unlocked");
    setText(winner, draw.winner_nickname);
    if (score) {
      score.hidden = false;
      const total = draw.entries?.[0]?.total ?? 8;
      setText(score, `${draw.winner_score ?? "—"} / ${total}`);
    }
    updateCountdown(draw);
    setText(hint, "Show your phone code to the operator.");
  }

  function updateCountdown(draw) {
    if (!draw || draw.status === "none" || !draw.winner_nickname) return;
    const ends = parseTime(draw.claim_window_ends_at);
    if (ends === null) {
      setText(windowText, "Claim at the operator desk.");
      return;
    }
    if (ends <= serverNow()) {
      setText(windowText, "Claim window closed.");
      return;
    }
    setText(windowText, `Claim before ${colomboClock(draw.claim_window_ends_at)}`);
  }

  function resizeCanvas() {
    if (!canvas) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(window.innerWidth * dpr);
    canvas.height = Math.round(window.innerHeight * dpr);
    canvas.style.width = "100%";
    canvas.style.height = "100%";
    const ctx = canvas.getContext("2d");
    if (ctx) ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  function stopConfetti() {
    if (confettiFrame !== null) cancelAnimationFrame(confettiFrame);
    confettiFrame = null;
    particles = [];
    const ctx = canvas?.getContext("2d");
    if (ctx) ctx.clearRect(0, 0, window.innerWidth, window.innerHeight);
  }

  function startConfetti() {
    if (reducedMotion || !canvas) return;
    stopConfetti();
    resizeCanvas();
    const w = window.innerWidth;
    const h = window.innerHeight;
    particles = Array.from({ length: 110 }, (_, i) => {
      const angle = -Math.PI / 2 + (Math.random() - 0.5) * 1.9;
      const speed = 260 + Math.random() * 720;
      return {
        x: w * (0.2 + Math.random() * 0.6),
        y: h * (0.32 + Math.random() * 0.16),
        vx: Math.cos(angle) * speed,
        vy: Math.sin(angle) * speed,
        size: 6 + Math.random() * 12,
        color: COLORS[i % COLORS.length],
        rotation: Math.random() * Math.PI * 2,
        spin: (Math.random() - 0.5) * 9,
        shape: i % 3,
      };
    });
    confettiStart = performance.now();
    let previous = confettiStart;

    const frame = (now) => {
      const ctx = canvas.getContext("2d");
      if (!ctx) return;
      const dt = Math.min((now - previous) / 1000, 0.05);
      previous = now;
      ctx.clearRect(0, 0, w, h);
      for (const p of particles) {
        p.vy += 1150 * dt;
        p.vx *= 1 - 0.9 * dt;
        p.vy *= 1 - 0.15 * dt;
        p.x += p.vx * dt;
        p.y += p.vy * dt;
        p.rotation += p.spin * dt;
        ctx.save();
        ctx.translate(p.x, p.y);
        ctx.rotate(p.rotation);
        ctx.fillStyle = p.color;
        if (p.shape === 0) ctx.fillRect(-p.size / 2, -p.size / 4, p.size, p.size / 2);
        else if (p.shape === 1) {
          ctx.beginPath();
          ctx.arc(0, 0, p.size / 2.6, 0, Math.PI * 2);
          ctx.fill();
        } else {
          ctx.beginPath();
          ctx.moveTo(0, -p.size / 2);
          ctx.lineTo(p.size / 2, p.size / 2);
          ctx.lineTo(-p.size / 2, p.size / 2);
          ctx.closePath();
          ctx.fill();
        }
        ctx.restore();
      }
      if (now - confettiStart < CONFETTI_MS) confettiFrame = requestAnimationFrame(frame);
      else stopConfetti();
    };
    confettiFrame = requestAnimationFrame(frame);
  }

  function hide() {
    if (hideTimer !== null) clearTimeout(hideTimer);
    if (countdownTimer !== null) clearInterval(countdownTimer);
    hideTimer = null;
    countdownTimer = null;
    stopConfetti();
    overlay?.classList.add("hidden");
  }

  function show(draw, serverTime) {
    if (!overlay || !draw) return;
    syncServerTime(serverTime);
    render(draw);
    overlay.classList.remove("hidden");
    const noWinner = draw.status === "none" || !draw.winner_nickname;
    if (noWinner) stopConfetti();
    else startConfetti();
    if (hideTimer !== null) clearTimeout(hideTimer);
    if (countdownTimer !== null) clearInterval(countdownTimer);
    hideTimer = setTimeout(hide, noWinner ? NO_WINNER_VISIBLE_MS : WINNER_VISIBLE_MS);
    countdownTimer = noWinner ? null : setInterval(() => updateCountdown(draw), 1000);
  }

  overlay?.addEventListener("click", hide);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") hide();
  });
  window.addEventListener("resize", () => {
    if (overlay && !overlay.classList.contains("hidden")) resizeCanvas();
  });

  return { show, hide, syncServerTime, serverNow };
}
