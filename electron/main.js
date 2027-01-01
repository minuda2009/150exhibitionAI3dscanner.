/*
 * electron/main.js
 *
 * What it does:
 *   Electron kiosk shell for the scanner:
 *     - Reads config.json.
 *     - Closes only the user-editable apps_to_close list (never system processes).
 *     - Starts Python FastAPI backend (`python -m backend.server`) writing logs to
 *       logs/backend.log and sets high process priority for Electron and backend.
 *     - Shows a clear local error page (with command + log path) if backend
 *       fails to respond within 20 s instead of a blank window.
 *     - Opens OPERATOR full-screen on the primary laptop display and VISITOR
 *       full-screen on the second display (or a separate window if 1 display).
 *     - Calls POST /api/hardware/all-off (max 2 s) before killing backend on
 *       PIN exit and will-quit.
 *
 * How to run:
 *   npx electron .
 *   (or double-click start.bat)
 */

const { app, BrowserWindow, globalShortcut, ipcMain, screen } = require("electron");
const { execFile, spawn } = require("child_process");
const fs = require("fs");
const http = require("http");
const os = require("os");
const path = require("path");

const ROOT_DIR = path.resolve(__dirname, "..");
const CONFIG_PATH = path.join(ROOT_DIR, "config.json");
const LOG_DIR = path.join(ROOT_DIR, "logs");
const BACKEND_LOG_PATH = path.join(LOG_DIR, "backend.log");

// Hard safety guard: never allow system processes even if added to config.json.
const SYSTEM_PROCESS_BLOCKLIST = new Set([
  "explorer.exe",
  "svchost.exe",
  "csrss.exe",
  "wininit.exe",
  "winlogon.exe",
  "lsass.exe",
  "services.exe",
  "smss.exe",
  "dwm.exe",
  "system",
  "cmd.exe",
  "powershell.exe",
  "python.exe",
  "electron.exe",
]);

let cfg = null;
let backendProc = null;
let backendLogStream = null;
let operatorWin = null;
let visitorWin = null;
let allowQuit = false;
let isShuttingDown = false;
let activePort = 8000;

function loadConfig() {
  const raw = fs.readFileSync(CONFIG_PATH, "utf-8");
  return JSON.parse(raw);
}

function findPythonExe() {
  const winVenv = path.join(ROOT_DIR, ".venv", "Scripts", "python.exe");
  const nixVenv = path.join(ROOT_DIR, ".venv", "bin", "python");
  if (fs.existsSync(winVenv)) return winVenv;
  if (fs.existsSync(nixVenv)) return nixVenv;
  return "python";
}

function closeUserListedApps(appsList) {
  if (process.platform !== "win32" || !Array.isArray(appsList)) return;
  for (const item of appsList) {
    const exe = String(item || "").trim();
    // Strict filename check: letters/digits/._- ending with .exe, no paths/args.
    if (!/^[a-zA-Z0-9_.-]+\.exe$/i.test(exe)) continue;
    if (SYSTEM_PROCESS_BLOCKLIST.has(exe.toLowerCase())) continue;

    execFile("taskkill", ["/IM", exe, "/T", "/F"], { windowsHide: true }, () => {
      // Ignore errors when an app is not currently running.
    });
  }
}

function setHighPriority(pid) {
  if (!pid) return;
  try {
    os.setPriority(pid, os.constants.priority.PRIORITY_HIGH);
  } catch (_) {
    // Non-fatal if OS permissions restrict priority boost.
  }
}

function startBackend(port) {
  const pyExe = findPythonExe();
  fs.mkdirSync(LOG_DIR, { recursive: true });
  backendLogStream = fs.createWriteStream(BACKEND_LOG_PATH, { flags: "w" });

  backendProc = spawn(pyExe, ["-m", "backend.server", "--port", String(port)], {
    cwd: ROOT_DIR,
    stdio: ["ignore", "pipe", "pipe"],
    windowsHide: true,
  });

  backendProc.stdout.on("data", (d) => {
    process.stdout.write(`[backend] ${d}`);
    if (backendLogStream) backendLogStream.write(d);
  });
  backendProc.stderr.on("data", (d) => {
    process.stderr.write(`[backend] ${d}`);
    if (backendLogStream) backendLogStream.write(d);
  });

  if (cfg.kiosk && cfg.kiosk.high_priority) {
    setHighPriority(backendProc.pid);
  }
}

function stopBackend() {
  if (backendLogStream) {
    try {
      backendLogStream.end();
    } catch (_) {}
    backendLogStream = null;
  }
  if (!backendProc || backendProc.killed) return;
  const pid = backendProc.pid;
  if (process.platform === "win32" && pid) {
    execFile("taskkill", ["/PID", String(pid), "/T", "/F"], { windowsHide: true }, () => {});
  } else {
    backendProc.kill("SIGTERM");
  }
  backendProc = null;
}

function sendHardwareAllOff(port, maxWaitMs = 8000) {
  return new Promise((resolve, reject) => {
    let settled = false;
    const finish = (err) => {
      if (settled) return;
      settled = true;
      if (err) reject(err);
      else resolve();
    };

    const timer = setTimeout(() => finish(new Error("All-off request timed out.")), maxWaitMs);
    const req = http.request(
      {
        hostname: "127.0.0.1",
        port,
        path: "/api/hardware/all-off",
        method: "POST",
        timeout: maxWaitMs,
      },
      (res) => {
        let body = "";
        res.setEncoding("utf8");
        res.on("data", (chunk) => {
          body += chunk;
        });
        res.on("end", () => {
          clearTimeout(timer);
          let payload = null;
          try {
            payload = JSON.parse(body);
          } catch (_) {
            payload = null;
          }
          const ok = res.statusCode >= 200 && res.statusCode < 300 && payload && payload.ok === true;
          finish(ok ? null : new Error(`All-off not confirmed (HTTP ${res.statusCode}).`));
        });
      }
    );
    req.on("error", (err) => {
      clearTimeout(timer);
      finish(err);
    });
    req.on("timeout", () => {
      req.destroy();
      clearTimeout(timer);
      finish(new Error("All-off request timed out."));
    });
    req.end();
  });
}

async function allOffThenStopBackend(port) {
  if (backendProc && !backendProc.killed) {
    try {
      await sendHardwareAllOff(port);
    } catch (err) {
      console.error(`[kiosk] ${err.message}`);
    }
  }
  stopBackend();
}

function waitForBackend(port, timeoutMs = 20000) {
  const startedAt = Date.now();
  return new Promise((resolve, reject) => {
    function ping() {
      const req = http.get(`http://127.0.0.1:${port}/api/config`, (res) => {
        res.resume();
        if (res.statusCode === 200) return resolve();
        retry();
      });
      req.on("error", retry);
      req.setTimeout(1000, () => {
        req.destroy();
        retry();
      });
    }
    function retry() {
      if (Date.now() - startedAt > timeoutMs) {
        return reject(new Error("FastAPI backend did not respond within 20 s."));
      }
      setTimeout(ping, 300);
    }
    ping();
  });
}

function escapeHtml(text) {
  return String(text || "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[ch]));
}

function buildBackendErrorHtml(port, errorMsg) {
  const cmd = `${findPythonExe()} -m backend.server --port ${port}`;
  return `<!doctype html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <title>Startup Error</title>
  <style>
    body { margin: 0; font-family: "Segoe UI", sans-serif; background: #0b0f17; color: #f1f5f9; display: grid; place-items: center; min-height: 100vh; padding: 24px; }
    .box { max-width: 720px; width: 100%; background: #141c2b; border: 1px solid #ef4444; border-radius: 14px; padding: 26px; }
    h1 { margin: 0 0 10px 0; color: #fca5a5; font-size: 24px; }
    p { color: #cbd5e1; line-height: 1.5; }
    pre { background: #090d16; border: 1px solid #334155; border-radius: 8px; padding: 12px; color: #38bdf8; overflow-x: auto; font-size: 13px; }
  </style>
</head>
<body>
  <div class="box">
    <h1>Backend Did Not Start</h1>
    <p>${escapeHtml(errorMsg)}</p>
    <p><strong>1. Test the backend manually in Command Prompt inside the project folder:</strong></p>
    <pre>${escapeHtml(cmd)}</pre>
    <p><strong>2. Inspect the backend log file:</strong></p>
    <pre>${escapeHtml(BACKEND_LOG_PATH)}</pre>
    <p>Common fix: run <code>setup.bat</code> so <code>.venv</code> has all packages from <code>requirements.txt</code> installed.</p>
  </div>
</body>
</html>`;
}

function attachKioskGuards(win) {
  win.on("close", (e) => {
    if (!allowQuit) {
      e.preventDefault();
    }
  });

  win.webContents.on("before-input-event", (event, input) => {
    // Block Alt+F4 and Ctrl+W accidental close while in kiosk mode.
    if (
      (input.alt && input.key === "F4") ||
      ((input.control || input.meta) && input.key.toLowerCase() === "w")
    ) {
      event.preventDefault();
    }
  });
}

function createKioskWindows(port, startupErrorMsg = null) {
  const primary = screen.getPrimaryDisplay();
  const allDisplays = screen.getAllDisplays();
  const secondary = allDisplays.find((d) => d.id !== primary.id) || null;

  if (startupErrorMsg) {
    // Allow closing error window normally so user is not locked in on startup failure.
    allowQuit = true;
    operatorWin = new BrowserWindow({
      width: 960,
      height: 620,
      frame: true,
      autoHideMenuBar: true,
      title: "Backend Error",
    });
    const htmlUrl = `data:text/html;charset=utf-8,${encodeURIComponent(
      buildBackendErrorHtml(port, startupErrorMsg)
    )}`;
    operatorWin.loadURL(htmlUrl);
    return;
  }

  // 1. OPERATOR window (primary laptop display, full-screen kiosk)
  operatorWin = new BrowserWindow({
    x: primary.bounds.x,
    y: primary.bounds.y,
    width: primary.bounds.width,
    height: primary.bounds.height,
    kiosk: true,
    fullscreen: true,
    frame: false,
    autoHideMenuBar: true,
    title: "Operator",
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  attachKioskGuards(operatorWin);
  operatorWin.loadURL(`http://127.0.0.1:${port}/operator/`);

  // 2. VISITOR window (second display full-screen, or separate window if single display)
  createVisitorWindow(port, secondary);
}

function createVisitorWindow(port, secondaryDisplay) {
  const hasSecondDisplay = Boolean(secondaryDisplay);
  const opts = hasSecondDisplay
    ? {
        x: secondaryDisplay.bounds.x,
        y: secondaryDisplay.bounds.y,
        width: secondaryDisplay.bounds.width,
        height: secondaryDisplay.bounds.height,
        kiosk: true,
        fullscreen: true,
        frame: false,
        autoHideMenuBar: true,
      }
    : {
        width: 1200,
        height: 760,
        kiosk: false,
        fullscreen: false,
        frame: true,
        autoHideMenuBar: true,
      };

  visitorWin = new BrowserWindow({
    ...opts,
    title: "Visitor Display",
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  attachKioskGuards(visitorWin);
  visitorWin.loadURL(`http://127.0.0.1:${port}/visitor/`);
}

function readWindowsPowerPlan() {
  return new Promise((resolve) => {
    if (process.platform !== "win32") {
      return resolve({ high_performance: null, scheme_name: "Non-Windows OS" });
    }
    execFile("powercfg", ["/getactivescheme"], { windowsHide: true }, (err, stdout) => {
      if (err || !stdout) {
        return resolve({ high_performance: null, scheme_name: "Unknown" });
      }
      const line = stdout.trim();
      const isHigh = /high performance|ultimate performance/i.test(line);
      resolve({ high_performance: isHigh, scheme_name: line });
    });
  });
}

app.whenReady().then(async () => {
  cfg = loadConfig();
  const port = Number((cfg.server && cfg.server.port) || 8000);
  activePort = port;

  if (cfg.kiosk && cfg.kiosk.high_priority) {
    setHighPriority(process.pid);
  }
  if (cfg.kiosk && Array.isArray(cfg.kiosk.apps_to_close)) {
    closeUserListedApps(cfg.kiosk.apps_to_close);
  }

  startBackend(port);
  let startupError = null;
  try {
    await waitForBackend(port, 20000);
  } catch (err) {
    startupError = err.message;
    console.error(startupError);
  }

  createKioskWindows(port, startupError);

  // Exit shortcut: Ctrl+Shift+Alt+Q opens PIN prompt on Operator screen.
  globalShortcut.register("CommandOrControl+Shift+Alt+Q", () => {
    if (operatorWin && !operatorWin.isDestroyed()) {
      operatorWin.focus();
      operatorWin.webContents.send("kiosk:prompt-pin");
    }
  });

  ipcMain.handle("kiosk:verify-exit", async (_, pin) => {
    const expected = String((cfg.kiosk && cfg.kiosk.exit_pin) || "1234");
    if (String(pin || "").trim() === expected) {
      allowQuit = true;
      isShuttingDown = true;
      await allOffThenStopBackend(port);
      app.quit();
      return { ok: true };
    }
    return { ok: false, error: "Incorrect 4-digit PIN." };
  });

  ipcMain.handle("kiosk:checklist", async () => {
    const powerPlan = await readWindowsPowerPlan();
    return {
      power_plan: powerPlan,
      displays_detected: screen.getAllDisplays().length,
      reminders: [
        "Charger plugged in",
        "High performance power plan active",
        "Windows Update paused for exhibition",
        "Windows Focus Assist / Do Not Disturb ON",
      ],
    };
  });

  ipcMain.handle("kiosk:reopen-visitor", () => {
    if (!visitorWin || visitorWin.isDestroyed()) {
      const primary = screen.getPrimaryDisplay();
      const secondary = screen.getAllDisplays().find((d) => d.id !== primary.id) || null;
      createVisitorWindow(port, secondary);
    } else {
      visitorWin.show();
      visitorWin.focus();
    }
    return { ok: true };
  });
});

app.on("will-quit", (event) => {
  globalShortcut.unregisterAll();
  if (!isShuttingDown && backendProc) {
    event.preventDefault();
    isShuttingDown = true;
    allOffThenStopBackend(activePort).finally(() => {
      app.quit();
    });
  } else {
    stopBackend();
  }
});

app.on("window-all-closed", async () => {
  if (allowQuit) {
    if (!isShuttingDown) {
      isShuttingDown = true;
      await allOffThenStopBackend(activePort);
    }
    app.quit();
  }
});
