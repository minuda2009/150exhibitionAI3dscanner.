# AGENT BRIEF — read this before touching any code

You are taking over a working, partly-tested codebase for a school exhibition **3D Scanner**
(Richmond College, Galle, Sri Lanka; team of 5, lead: Minuda). Your job is to make it
**reliable, bug-free, efficient and pleasant to use**, with the best possible visitor-facing UI
and solid ESP32 firmware. It must run for full exhibition days without anyone touching a terminal.

Work in this order: **read → plan → fix P0 → verify → P1 → verify → P2**.
Make small, reviewable changes. After each change, say what you changed, why, and how you verified it.
Do not trust this brief blindly either — confirm each issue in the code before fixing it.

---

## 1. What the system is

| Part | What | Where |
|---|---|---|
| Controller | ESP32-WROOM DevKit. Runs a hidden Wi-Fi AP **Scanner3D** (max 5 clients) at 192.168.4.1. HTTP API: `/ping /status /step /laser /lights /zero /release /all_off` (all but `/ping` need `?key=`) | `firmware/controller/controller.ino` |
| Cameras | 3× ESP32-CAM AI-Thinker (OV2640) at .11 top +55°, .12 side 0°, .13 bottom −32° (looks up through a 250 mm clear acrylic disk). `/ping /capture /lock /unlock` | `firmware/camera/camera.ino` (set `CAM_ID` per board) |
| Turntable | 28BYJ-48 + ULN2003 on GPIO 25/26/27/14. **Friction drive: GT2 20T pulley wrapped in an O-ring (ID 14–15 mm, 2.5–3 mm thick) pressing the 250 mm acrylic disk** sitting on a 200 mm square lazy-Susan | controller |
| Lasers | 3× 650 nm 5 mW line lasers (Class 3R) on GPIO 16/17/18 via transistors | controller |
| Lights | 5 V USB LED lamp via relay on GPIO 19. Electronics on 5 V 3 A | controller |
| Door sense | GPIO 32 divider: switched laser 5 V -> 10 kΩ -> GPIO 32 -> 20 kΩ -> GND. About 3.3 V shut; LOW open. No internal pull-up | controller |
| Laptop | Windows, Ryzen 7 5700U, 16 GB, **no NVIDIA GPU**, at 192.168.4.2 on Scanner3D. Internet via Ethernet/USB tethering | — |
| Backend | FastAPI + WebSocket, port 8000. Demo mode simulates all hardware | `backend/server.py`, `backend/quiz_data.py` |
| Scan pipeline | Round 1: lights off, one laser at a time, 2° steps (4° quick), optional dark frames. Round 2: lights on, photo every 15°. Laser triangulation (ray–plane) → table coords → crop below plate → yaw-align cams to cam2 | `scanner/capture.py`, `scanner/laser_scan.py`, `scanner/common.py` |
| AI | SAM 2 tiny masks → keyframes → TRELLIS/TripoSR on a Hugging Face Space (Colab backup) → ICP merge with scale. Quality gate: fitness ≥ 0.3, RMSE ≤ 5 mm, scale drift ≤ 15 %, else laser-only | `scanner/mask.py`, `pick_keyframes.py`, `merge.py`, `colab_ai.ipynb` |
| Screens | Electron kiosk with Operator + Visitor windows (PIN exit Ctrl+Shift+Alt+Q). `/operator/`, `/visitor/`, `/quiz/` (phones) | `frontend/*`, `electron/` |
| Calibration | cam1: big board flat face-up. cam2: big board standing, lowest corner-row height measured (35 mm in config). cam3: small 7×5 12 mm board face-down | `scanner/calibrate.py`, `make_board.py` |

Quiz: phones join Wi-Fi, scan the QR, 8 random questions (pool of 20, 4 options, 20 s each).
Full marks or top score this hour **unlocks the right to order a print — prints are always paid**
(the printer is slow, so the quiz decides who gets a slot). Never write "free print" anywhere.
The JSON field is still `free_print_winner` for compatibility; it means "may order a print".

## 2. Rules you must not break

1. **Offline first.** No CDNs, no web fonts from the internet. Three.js is served from `/vendor/three`; fonts are bundled `.woff2` files. Only the AI step may use the internet, and it must fall back to laser-only when offline.
2. **Windows is the target.** Paths, `setup.bat`, `start.bat`, Electron. Test there.
3. **Don't change the WebSocket/HTTP message shapes or element IDs** without updating every consumer (operator.js, visitor.js, quiz.js, server.py, capture.py). Message types in use: `state_snapshot, state, angle, laser, points (cam_id, live, points, colors), progress, log, result_ready, quiz_leaderboard`.
4. **Demo mode must always work** end to end. It's the fallback if hardware fails on the day.
5. **Laser safety stays.** Never weaken the controller watchdog, the "one laser at a time" rule or all-off on stop/exit. Strengthen them if anything.
6. **No heavy new dependencies.** No torch/CUDA on the laptop. Keep the install small.
7. **Secrets:** copy `config.local.example.json` to `config.local.json` and `firmware/secrets.example.h` to `firmware/secrets.h`, then set real values. Both local files are gitignored. Never commit, print, or log secrets. Real-hardware mode refuses empty or `CHANGE_ME` values.
8. **Keep code readable for students:** each file starts with a "What it does / How to run" header. Comments explain why, not what.
9. Tests must pass: `pytest` (was 4/4) plus the virtual scanner check (~0.2 mm error). Add tests for anything you fix.

## 3. Design system (keep it consistent)

**Visitor screen + phone quiz = bright, colourful, fun** (seen by the public; TV read from ~3 m).
- Font: Bricolage Grotesque (bundled `fonts/bricolage.woff2`). Ink `#1A1B4B`, muted `#565A8C`.
- Background `#EEF2FF` with a dot-grid pattern (dots = point cloud motif).
- Colours: blue `#3B6CFF`, green `#12B886`, orange `#FF8A1F`, pink/laser `#FF3D6E`, yellow `#FFD43B`, purple `#8B5CFF`.
- **Camera colours are fixed everywhere: top = blue, side = green, bottom = orange.** Laser = pink/red.
- Chunky rounded cards with a solid offset shadow (`0 5px 0`), big numbers, short plain sentences.
- The 3D view is the hero: points pop in pink then settle to camera colour; object spins; camera auto-frames.

**Operator screen = dark, calm, dense** (team only). Manrope, bg `#0B1017`, surfaces `#131B26/#1A2431`,
sidebar pages: Scan / Calibrate / Build model / Saved scans / System, activity log always visible.

Copy rules: sentence case, plain verbs, buttons say exactly what happens ("Start scan", "Solve lens"),
errors say what went wrong and what to do. No emojis in the operator UI.

## 4. Known issues — fix in this order

### P0 — will break scans or the day

1. **`/step` can move the plate twice.** `HardwareClient._get_text` (`scanner/common.py`) retries on timeout/connection drop. `/step` is relative, so if the first request moved the plate but the reply was lost, the retry moves it again → silent angle error for the rest of the scan.
   Fix: make moves idempotent. E.g. firmware `/goto?deg=<absolute target>` (or `/step?deg=&seq=<n>` that ignores a repeated `seq`), backend sends absolute targets and never blindly retries a move; re-read `/status` instead.
2. **Turntable angle constant is almost certainly wrong.** Firmware/config use `4096 × 250 / 21 = 48761.9` half-steps per plate rev (21 mm wheel). Real drive: GT2 20T pulley (~12.2 mm OD) + O-ring 2.5–3 mm → ~17–18 mm effective diameter, and the 28BYJ-48 is really **~4075.77** half-steps/rev (63.684:1), not 4096. Error could be 15–20 %, wrecking triangulation.
   Fix: measure it (command 360°, mark the disk, measure the miss; or count steps for 10 full turns), store `halfsteps_per_plate_rev` in `config.json` only, send it to the controller at startup (`/config?hspr=`) so no re-flash is needed, and add an Operator "Turntable check: 1 full turn" button. Note slip in friction drives: consider a once-per-rev mark on the disk seen by cam2 to correct drift.
3. **Wi-Fi capacity and visitor access.** The AP allows 8 clients: 3 cameras + laptop leaves **4 phones**, and phone traffic competes with camera JPEG transfers mid-scan. Camera `/lock /unlock /capture` have **no key**, so any phone on Scanner3D can disrupt a scan.
   Fix (recommended): keep Scanner3D for hardware only (hide SSID, change password), and serve the quiz on a separate network (laptop's Ethernet/hotspot or a cheap router); update the QR/URL logic (`/api/network`). Add `?key=` to camera endpoints. Keep `server.trusted_ips` protection on operator routes.
4. **Live dot preview is untested on hardware.** `scanner/capture.py` → `_LivePreview` triangulates each laser frame during capture and emits `points` (`cam_id`, `live: true`). Verify: correct positions, no scan slowdown > 5 % (else run it in a worker thread/queue and drop frames), laser sweep direction on the Visitor screen matches the real turntable (`rotation_sign`). Toggle: `processing.live_preview`, `live_preview_stride`.
5. **Never verified:** firmware compile, Electron on Windows, `setup.bat`/`start.bat`, real cameras, SAM 2, the Hugging Face AI. Do each, fix what fails, write down the exact steps in README.

### P1 — robustness and quality

- **Laser exposure:** after `/lock` in the dark, exposure is whatever auto chose; a blooming laser line ruins sub-pixel accuracy. Add `/exposure?aec=&gain=` (manual AEC value + gain) on the cameras and set low fixed values for the laser round; restore auto for the photo round.
- **Camera `/capture` send:** `client.write` may write fewer bytes than `fb->len`. Loop until everything is sent or the client drops; return the frame buffer in every path.
- **Blocking moves:** a 45° move takes ~9 s and blocks the controller's web server, so `/ping`/`/status` fail meanwhile and health checks may flag it offline. Either make stepping non-blocking (state machine in `loop()`, `/status` reports `moving=1`) or make health checks tolerant during moves.
- **Laser watchdog:** 30 s is long for Class 3R. Use a separate short laser timeout (e.g. 8–10 s since last command) while keeping 30 s for coils/lights.
- **Boot glitches:** set output pins LOW first thing in `setup()`; recommend 10 kΩ pull-downs on laser transistor bases and the relay input (document in README wiring table).
- **ESP32-CAM brownouts:** document 470–1000 µF capacitors at each camera's 5 V, short thick wires; log reset reason (`esp_reset_reason()`) via `/ping` or `/status`.
- **Firmware hygiene:** `/version` endpoint on all boards; one shared constants header; compiles on Arduino-ESP32 core 2.x and 3.x (`arduino-cli compile` for `esp32:esp32:esp32` and `esp32:esp32:esp32cam`).
- **Backend:** scan stop/pause must always end with `all_off`; any exception path in capture must turn lasers off; check that `/api/process/*` jobs can't overlap (`job_lock`).

### P2 — UX polish (after P0/P1 are solid)

- Visitor result screen ("Model showcase") was only tested with small sample files: test with real STL/PLY sizes; prefer binary PLY/STL; show a friendly loading state.
- Visitor: run a 1-hour soak test in demo mode (memory must stay flat; dispose geometries; cap points at 160 k).
- Quiz: have the team check every question in `backend/quiz_data.py`. Consider a Sinhala / Tamil / English language switch for visitors.
- Operator: confirm before Stop, disable buttons while a job runs, show which step of calibration is done per camera, keyboard shortcuts (Space = pause, Esc = stop).
- Accessibility: visible focus, `prefers-reduced-motion`, contrast ≥ 4.5:1 for body text.

## 5. Definition of done

- [ ] `pytest` all green; new tests for every P0/P1 fix.
- [ ] Virtual scanner check still ~0.2 mm.
- [ ] Both firmwares compile with `arduino-cli` (cores 2.x and 3.x) with no warnings that matter.
- [ ] Fresh Windows laptop: `setup.bat` then `start.bat` works with no manual steps; kiosk exits with the PIN only.
- [ ] Demo mode: full scan → live dots → result screen → quiz on a phone, no console errors.
- [ ] Hardware: turntable 360° test within ±0.5°; scan a 50 mm cube → each side within ±1 mm; mug scan looks right on the Visitor screen.
- [ ] Pull the plug test: unplug a camera mid-scan → clear message, lasers off, scan can be resumed or restarted.
- [ ] 1-hour soak test with no crash, no memory growth.
- [ ] README updated: wiring, flashing, first-time calibration, daily start-up checklist, troubleshooting table.
