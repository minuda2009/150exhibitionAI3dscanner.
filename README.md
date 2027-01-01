# 3D Scanner — Dual-Method (Laser + Open-Weight AI) Project Guide

This is a benchtop 3D scanner built around a **clear 250 mm acrylic turntable**, **3 × ESP32-CAM cameras**, **3 × red line lasers**, a **5V USB LED lamp**, and an **ESP32-WROOM-32 controller** running its own Wi-Fi network (`Scanner3D`).

1. **Laser round (dark room / lights OFF):** Triangulates exact **millimetre** coordinates on the top, sides, and bottom through the clear plate.
2. **Photo round (LED lamp ON):** Takes lit 360° photos for **SAM 2** cutout and **open-weight AI** (TRELLIS / TripoSR via Hugging Face Space, or Colab backup) to build missing/occluded surfaces.
3. **Merge:** Scales and aligns the AI mesh onto the true-mm laser point cloud and exports a 3D-printable `final.stl` (or falls back cleanly to a laser-only STL if offline).

---

## 1. Hardware Wiring Table

> **Power rule:** Keep the electronics on the **5V 3A** supply. The 5V relay module on **GPIO 19** switches a **5V USB LED lamp**.

| Component | ESP32-WROOM-32 Pin | Power / Notes |
| --- | --- | --- |
| **Stepper ULN2003 IN1–IN4** (28BYJ-48, 21 mm wheel on 250 mm plate) | `GPIO 25, 26, 27, 14` | **5V 3A** rail + shared GND |
| **Laser 1** (Top camera `+55°`) via transistor | `GPIO 16` | **5V 3A** rail + resistor/transistor (`HIGH` = ON) |
| **Laser 2** (Side camera `0°`) via transistor | `GPIO 17` | **5V 3A** rail + resistor/transistor (`HIGH` = ON) |
| **Laser 3** (Bottom camera `-32°`) via transistor | `GPIO 18` | **5V 3A** rail + resistor/transistor (`HIGH` = ON) |
| **1-Ch 5V Relay Module IN** (switches **5V USB LED lamp**) | `GPIO 19` | Coil on **5V 3A**; Relay `COM` & `NO` switch the lamp supply |
| **Door sense divider** | `GPIO 32` | Switched laser **5V** -> **10 kΩ** -> `GPIO 32` -> **20 kΩ** -> **GND**. About **3.3 V** when shut. **No internal pull-up.** Wire break or unplug reads **LOW = open**. |

### Camera Static IPs (`firmware/camera/camera.ino`)

| Camera | `CAM_ID` | Mounting Angle | Static IP | Board Face during Turntable Calib |
| --- | --- | --- | --- | --- |
| Cam 1 (Top) | `1` | `+55°` looking down | `192.168.4.11` | **Face-UP** |
| Cam 2 (Side) | `2` | `0°` horizontal | `192.168.4.12` | **Standing upright**, facing Cam 2 |
| Cam 3 (Bottom) | `3` | `-32°` looking up through acrylic | `192.168.4.13` | **Small board, face-DOWN** |

---

## 2. Flashing the Firmware (Arduino IDE)

1. Install **ESP32 by Espressif Systems** in Arduino IDE Boards Manager.
2. Flash **`firmware/controller/controller.ino`** to the **ESP32-WROOM-32** (`Board: ESP32 Dev Module`).
   - It creates a **hidden** Wi-Fi AP **`Scanner3D`** at **`192.168.4.1`**, limited to **5 clients**: 3 cameras + laptop = 4, 1 spare. Visitors use mobile data for the quiz, not this AP.
   - Copy `firmware/secrets.example.h` to `firmware/secrets.h` and set `WIFI_PASSWORD` (at least 8 characters) and `API_KEY`. The build stops with a clear error if `firmware/secrets.h` is missing or the password is too short/placeholder. Never commit `firmware/secrets.h`.
   - Hardware control commands require `?key=<secret>` matching `hardware.api_secret` in `config.local.json`. A built-in **10 s laser watchdog** switches lasers OFF when no laser command arrives for 10 s, and a **30 s watchdog** switches the LED lamp OFF and releases the motor coils.
   - The laptop sends the measured turntable scale with `/config?hspr=...` at start-up and before each scan. Re-flash this sketch after updating the software: `/config` is refused while the motor coils are energised or a move is running, so the backend releases the motor first and then re-zeroes the plate.
   - If your 5V relay board is active-low, change `LIGHTS_ACTIVE_LEVEL = LOW;` near the top of `controller.ino`.
3. Flash **`firmware/camera/camera.ino`** three times to the three **ESP32-CAM (AI-Thinker)** boards:
   - Before each upload, edit `#define CAM_ID 1`, then `2`, then `3`.
   - Copy `firmware/secrets.example.h` to `firmware/secrets.h` once, with the same `WIFI_PASSWORD` and `API_KEY` as the controller. Never commit it. For command-line builds, also copy it beside each sketch (`firmware/controller/secrets.h` and `firmware/camera/secrets.h`); those copies are ignored by git.
   - Select `Board: AI Thinker ESP32-CAM`, enable `PSRAM: Enabled`.
   - Connect `GPIO 0` to `GND` while uploading, then remove the jumper and press Reset.

### Firmware build check with `arduino-cli`

Both sketches must be compiled separately because they target different boards:

| Sketch | Board | FQBN |
| --- | --- | --- |
| `firmware/controller` | ESP32 Dev Module (ESP32-WROOM-32) | `esp32:esp32:esp32` |
| `firmware/camera` | AI Thinker ESP32-CAM | `esp32:esp32:esp32cam` |

Install a core once, then compile both sketches:

```bat
arduino-cli core install esp32:esp32@3.3.13 --additional-urls https://espressif.github.io/arduino-esp32/package_esp32_index.json
arduino-cli compile --fqbn esp32:esp32:esp32 firmware\controller
arduino-cli compile --fqbn esp32:esp32:esp32cam firmware\camera
```

Repeat with `esp32:esp32@2.0.17` to check the older core. A temporary `secrets.h` is enough for a compile check; never commit it. Verified on 2026-12-15:

| Core | Controller flash / RAM | Camera flash / RAM |
| --- | --- | --- |
| 2.0.17 | 768573 bytes (58%) / 45104 bytes (13%) | 845433 bytes (26%) / 49652 bytes (15%) |
| 3.3.13 | 955313 bytes (72%) / 47832 bytes (14%) | 1053426 bytes (33%) / 60280 bytes (18%) |

---

## 3. Dual-Network Setup on the Laptop (Hardware + Internet)

The scanner's `Scanner3D` Wi-Fi has **no internet**. Your laptop uses two connections at the same time:

1. **Wi-Fi (`Scanner3D`) -> Hardware only:**
   - Windows does not list hidden networks by default. Open **Settings -> Network & internet -> Wi-Fi -> Manage known networks -> Add a network**, or choose **Hidden network**.
   - Enter SSID **`Scanner3D`**, security **WPA2-Personal**, and the password from `hardware.wifi_password` in `config.local.json`.
   - Tick **Connect even if this network is not broadcasting** so Windows keeps the hidden connection.
   - Open **Settings -> Network & internet -> Wi-Fi -> Hardware properties -> IP assignment -> Edit -> Manual (IPv4)**:
     - **IP address:** `192.168.4.2`
     - **Subnet mask:** `255.255.255.0`
     - **Gateway:** *(leave EMPTY!)*
     - **Preferred DNS:** *(leave EMPTY!)*
   - Leaving the gateway empty tells Windows: *"Never send internet websites over `Scanner3D`."*
2. **Internet (choose one):**
   - **Preferred:** Plug in an **Ethernet** cable connected to school/home internet (DHCP/automatic).
   - **Backup:** Plug in a phone via USB and enable **USB Tethering**.
3. Open the Operator screen and click **Check Network** to verify:
   - Hardware reachable (`192.168.4.1`, `.11`, `.12`, `.13`)?
   - Internet reachable (`1.1.1.1:443`)?
   - Which adapter is carrying internet?

### Exhibition Quiz Devices

The ESP32 `Scanner3D` access point has a **5-client limit**: 3 ESP32-CAMs + 1 scanner laptop = 4, with 1 spare. Visitors use **mobile data** for the quiz and do not join `Scanner3D`.

See [`quiz-web/README.md`](quiz-web/README.md) for quiz setup, Upstash, Vercel environment-variable names, deploy, and operator token handling. Run the two team drills on Preview only; Production is read-only on the day. See [`docs/quiz-day-of-drills.md`](docs/quiz-day-of-drills.md).

### Hardware & Route Security

See [`docs/quiz-offline-checklist.md`](docs/quiz-offline-checklist.md) for the cloud sync, offline claim check, queued redeem, and redraw-block checklist.

Hardware, scan, calibration, processing, demo, and visitor-control API routes (`/api/hardware/*`, `/api/scan/*`, `/api/calibration/*`, `/api/process/*`, `/api/visitor/*`, `/api/demo`) only accept requests from `127.0.0.1` and IPs listed in `server.trusted_ips` in `config.json` (default `["127.0.0.1", "10.0.0.2"]`); untrusted devices such as quiz phones receive `403`. `/quiz`, `/api/quiz/*`, `/visitor/`, and `/ws` stay open.

The backend binds to `127.0.0.1` by default, so only the kiosk laptop can connect. To serve quiz phones or a second visitor laptop, add this to `config.local.json` (do not change the tracked `config.json`):

```json
{
  "server": {
    "host": "0.0.0.0",
    "trusted_ips": ["127.0.0.1", "10.0.0.2"]
  }
}
```

Add the visitor laptop IP to `trusted_ips` only if it must use operator or visitor-control routes. Quiz and visitor pages remain reachable on the LAN, but phones still cannot control hardware.

---

## 4. Installing & Launching (Offline Ready, No CDN)

Requirements: **Windows 11**, **Python 3.11**, and **Node.js 18+**.

1. Double-click **`setup.bat`** once (when connected to internet):
   - Creates `.venv\` Python virtual environment
   - Installs `requirements.txt` (including `gradio_client`, `ultralytics`, `open3d>=0.19.0`, `python-multipart`, `fastapi`)
   - Downloads and caches **SAM 2** weights (`sam2_t.pt`) so masking works offline
   - Runs `npm install` (installs `electron` and local `three` — **zero CDN used at runtime**)
   - Automatically creates `calib/` and `scans/` folders if missing
2. Double-click **`start.bat`** anytime to launch the kiosk app:
   - Starts the FastAPI backend on `127.0.0.1:8000` (set `server.host` to `0.0.0.0` in `config.local.json` for quiz phones or a second visitor laptop)
   - Opens **Operator** on the main screen and **Visitor** on the 2nd display (if connected).
3. **Exit Kiosk Mode:** Press **`Ctrl + Shift + Alt + Q`**, then enter PIN **`1234`** (editable in `config.json`). Electron switches off all lasers/lights and releases the motor before closing.

---

## 5. Using a second laptop for the visitor screen (direct Ethernet cable, fixed IPs 10.0.0.1 / 10.0.0.2)

If you want a second laptop plugged into the large TV/projector via an Ethernet cable between the two laptops:

1. Connect a standard Cat5e/Cat6 Ethernet cable directly between **Laptop 1 (Scanner)** and **Laptop 2 (Visitor)**.
2. **On Laptop 1 (Scanner):**
   - Go to **Settings -> Network & internet -> Ethernet -> IP assignment -> Manual (IPv4)**:
     - **IP address:** `10.0.0.1`
     - **Subnet mask:** `255.255.255.0`
     - **Gateway:** *(leave EMPTY)*
     - *(Keep Wi-Fi on `Scanner3D` at `192.168.4.2`, and use USB phone tethering if you also need internet for cloud AI.)*
3. **On Laptop 2 (Visitor):**
   - Go to **Settings -> Network & internet -> Ethernet -> IP assignment -> Manual (IPv4)**:
     - **IP address:** `10.0.0.2`
     - **Subnet mask:** `255.255.255.0`
     - **Gateway:** *(leave EMPTY)*
4. Set `server.host` to `0.0.0.0` in `config.local.json` on Laptop 1, then start **`start.bat`** so the backend accepts the Ethernet visitor laptop.
5. On Laptop 2, open a browser to:
   - **`http://10.0.0.1:8000/visitor`** and press **`F11`** for fullscreen!
   - Live 3D points, laser sheets, LED glow, final 3-way comparison, and the quiz leaderboard sync live over WebSocket.

*(If Windows Firewall asks on first launch, allow Python/Node on Private networks.)*

---

## 6. Calibration (Do Before First Real Scan)

You need **two printed boards**, both printed at **100% / Actual Size** (never "Fit to Page"):
```bash
python -m scanner.make_board          # big board 9x6 corners, 25 mm squares  (cameras 1 and 2)
python -m scanner.make_board --cam 3  # small board 7x5 corners, 12 mm squares (camera 3)
```
- Glue the **big board** flat onto ~3 mm stiff card. Measure the 100 mm bar and one square; if a square is not 25.0 mm, set `calibration.square_size_mm` and `board_thickness_mm` in `config.json`.
- Keep the **small board** as plain paper (it lies face-down on the acrylic). WHY: the bottom camera only sees through the bearing's ~120 mm centre hole, so the big board would be hidden.
- **Cameras must be mounted upright** (image not upside-down). If one is upside-down, set `"image_upside_down": true` for it in `config.json`.

Use the **Calibration Wizard** on the Operator screen (or `python -m scanner.calibrate`) for **each camera (1, 2, 3)**, in this order:

**Step A — Intrinsics:** hold the camera's board at ~15–20 different tilts and distances so it fills a good part of the picture (target RMS < 0.8 px). The LED lights switch on automatically for each photo.

**Step B — Turntable** (the plate turns in 15° steps and photographs the board each time):

| Camera | How to place the board |
| --- | --- |
| Cam 1 (top) | Big board lying **flat, face-UP**, a little off-centre |
| Cam 2 (side) | Big board **standing upright** on the plate, printed side facing Cam 2, about 30 mm in front of the centre. Measure the height from the plate to the **lowest row of inner corners** and put it in `standing_board_first_row_height_mm` for camera 2 (default 35 mm). |
| Cam 3 (bottom) | **Small** board lying **flat, face-DOWN** on the acrylic, inside the centre hole |

It is normal that the side camera can't see the board for part of the turn; it only needs about 5 good photos. The software checks which way the plate turns, the turntable axis, and the plate's top surface.

**Turntable scale (automatic):** the sweep also measures how far the plate really turned. The Calibrate page shows each camera's estimate, for example `Commanded 360°, measured 352.4°, correction +2.2%`, and suggests the median. Click **Save correction** to write `halfsteps_per_plate_rev` to `config.json`, set `hspr_measured: true`, and send it to the controller. If the cameras disagree by more than 1%, the page asks for a second confirmation click. Saving marks **all three** turntable calibrations stale: redo Step B for cameras 1, 2 and 3 before scanning (lens and laser calibrations stay valid).

Each turntable calibration records the scale it was captured with (`hspr_at_capture`). On start-up, a missing value or a value that differs from `config.json` marks that camera's turntable calibration stale automatically. If the median correction is under 0.3%, the page shows `Turntable scale confirmed (correction 0.1%)`, sets `hspr_measured: true`, and does not offer Save or mark anything stale.

**Manual fallback:** if the sweep cannot get enough good poses, open the **System** page. Draw a line across the disk and the base, click **Turn exactly 1 revolution**, then enter how many degrees it stopped **short (+)** or **overshot (−)** and click **Save correction**. The formula is `new = old × 360 / (360 − degrees_short)`: a plate that stops short needs more steps. The default estimate is `57567.4124` half-steps per plate revolution, marked `"hspr_measured": false` until you measure it.

**Step C — Laser plane:** put the board in the camera's laser line in at least **3 different positions**:
- Cam 1: board flat at 3 heights (on 0, 25 and 50 mm spacers).
- Cam 2: board standing upright at 3 distances (about 25 mm closer, centre, 25 mm further).
- Cam 3: small board face-down at 3 heights (on the plate, then raised on 25 mm and 40 mm spacers).
Target RMS < 0.5 mm.

**Camera alignment (automatic):** each camera's calibration has its own "forward" direction. After the first scan, the software rotates cameras 1 and 3 about the turntable axis to line up with camera 2, and saves the offset (`yaw_offset_deg` in `calib/camN.json`). For the best result, make the **first scan an object that is not round** (e.g. a small box), so the cameras can line up unambiguously.

**Step D — Empty-plate glare masks:** remove the object, close the door, then run:
```bash
python -m scanner.calibrate glare
```
The command captures each camera with one laser at a time on the empty plate. It follows the same laser rules: door shut, one laser at a time, watchdog active, and all-off on exit or error. It reuses the existing laser-line threshold `processing.laser_red_only_threshold` and the existing mask dilation `processing.mask_dilate_px`; there are no separate glare settings. Masks are saved per camera and per laser as `calib/glare/camN_laserM.png`, with a `.json` sidecar stamped in Asia/Colombo time. Scans load the matching mask and ignore those pixels. The log prints the masked percentage for each camera and warns above **15%**. Recapture the masks after any camera, laser, or plate change.

---

## 7. Running a Scan & Processing (Automatic AI + Offline Backup)

- **Quick Demo (No Hardware Needed):** Click **Demo Mode** on the Operator screen, then **Start Scan**. It streams `sample_data/demo_cube.ply` (50 × 50 × 50 mm cube) and opens the 3-way result view on the Visitor screen.
- **Full Real Scan:**
  1. Place the object near the center of the clear plate.
  2. Click **Start Scan** (`2°` Full or `4°` Quick).
  3. Click **1. Masks (SAM 2)** -> **2. Laser Cloud (mm)** -> **3. Keyframes** -> **4. Auto AI + Merge**:
     - The backend picks the **sharpest, best-lit masked side keyframe** (highest Laplacian variance) and sends it automatically to Hugging Face Space (`TRELLIS`, falling back to `TripoSR`) via `gradio_client`.
     - **Quality gate:** The scanner scales by height ratio, scores `6 × 24 = 144` initial orientations on ~2,000 points, and runs Open3D ICP with scaling on the best 5. If `fitness < 0.3`, `RMSE > 5 mm`, or scale drifts by `> ±15%`, it rejects the AI fit and falls back to the verified laser-only STL (`"low_confidence": true`).
     - **Offline / Space Busy?** The scanner **never blocks**: it skips AI, finishes with a **laser-only `final.stl`**, prints a warning, and lets you click **Retry AI** whenever internet returns.
     - **Manual Colab Backup (also supports VGGT):** Download `scans/<name>/keyframes.zip`, run `colab_ai.ipynb` in Google Colab, and upload `mesh.obj`/`ai_mesh.glb` using **Import AI Mesh**.
     - **What leaves the laptop:** See [`docs/ai-service-inventory.md`](docs/ai-service-inventory.md) for the exact AI services, data sent, credentials, and offline fallback. The proposed hardening work is in [`docs/ai-hardening-plan.md`](docs/ai-hardening-plan.md).

---

## 8. Running Scripts & Tests Directly

Every module under `scanner/` can be imported by the backend OR run from the project root:

```bash
python -m scanner.common --check-network
python -m scanner.make_board
python -m scanner.capture --scan mug_test --quick
python -m scanner.calibrate intrinsics --cam 1 --capture
python -m scanner.mask --scan mug_test
python -m scanner.laser_scan --scan mug_test
python -m scanner.pick_keyframes --scan mug_test
python -m scanner.merge --scan mug_test --ai scans/mug_test/ai_mesh.glb
python -m scanner.measure --input scans/mug_test/final.stl
```

Run the geometry accuracy unit tests (no hardware needed):

```bash
python -m unittest tests/test_geometry.py
```

---

## 9. Troubleshooting

- **Hardware unreachable (`192.168.4.x` fails):** Confirm Wi-Fi is on `Scanner3D`, IPv4 is `192.168.4.2`, and Gateway is **empty**.
- **No internet while on `Scanner3D`:** Make sure Gateway is empty on `Scanner3D`, then check Ethernet or USB phone tethering and click **Check Network**.
- **LEDs stay ON when commanded OFF (or opposite):** Flip `LIGHTS_ACTIVE_LEVEL` (`HIGH` <-> `LOW`) in `firmware/controller/controller.ino`.
- **Acrylic plate shows faint laser ghost dots:** Run **1. Masks (SAM 2)** before **2. Laser Cloud**, keep `scan.min_z_mm` at `-0.5`, and capture empty-plate glare masks with `python -m scanner.calibrate glare`.
- **QR code quiz won't load on phone:** The cloud quiz uses mobile data; confirm the QR points to the cloud URL. For the local `/quiz` fallback only, join `Scanner3D` and allow local HTTP.
