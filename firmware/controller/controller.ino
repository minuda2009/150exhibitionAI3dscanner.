/*
 * firmware/controller/controller.ino
 *
 * What it does:
 *   Runs on the ESP32-WROOM-32 DevKit controller inside the 3D scanner.
 *   Creates the "Scanner3D" Wi-Fi Access Point (192.168.4.1) and exposes a
 *   plain-text HTTP API to rotate the turntable one-direction only, switch the
 *   3 red line lasers (GPIO 16, 17, 18), and switch a 5V relay on GPIO 19
 *   for a 5V USB LED lamp. A door switch on GPIO 32 cuts the lasers and stops
 *   a move without releasing the stepper coils.
 *
 * How to run:
 *   1. Open in Arduino IDE (ESP32 Arduino Core 2.x or 3.x).
 *   2. Select Board: "ESP32 Dev Module".
 *   3. Connect the ESP32-WROOM-32 via USB and click Upload.
 *
 * Example commands (once connected to Scanner3D Wi-Fi):
 *   curl http://192.168.4.1/ping
 *   curl "http://192.168.4.1/status?key=<key>"
 *   curl "http://192.168.4.1/goto?deg=90&key=<key>"
 *   curl "http://192.168.4.1/step?deg=2&seq=1&key=<key>"
 *   curl "http://192.168.4.1/config?hspr=57567.4124&key=<key>"
 *   curl "http://192.168.4.1/laser?id=1&on=1&key=<key>"
 *   curl "http://192.168.4.1/lights?on=1&key=<key>"
 *   curl "http://192.168.4.1/zero?key=<key>"
 *   curl "http://192.168.4.1/release?key=<key>"
 *   curl "http://192.168.4.1/all_off?key=<key>"
 */

#include <WiFi.h>
#include <WebServer.h>
#include <math.h>
#include <esp_system.h>

#if __has_include("secrets.h")
#include "secrets.h"
#elif __has_include("../secrets.h")
#include "../secrets.h"
#else
#error "Missing firmware/secrets.h. Copy firmware/secrets.example.h to firmware/secrets.h and fill in WIFI_PASSWORD and API_KEY."
#endif

constexpr bool is_change_me(const char* value, int index = 0) {
  return index == 9 ? value[index] == '\0'
                    : value[index] == "CHANGE_ME"[index] && is_change_me(value, index + 1);
}
static_assert(sizeof(WIFI_PASSWORD) - 1 >= 8, "WIFI_PASSWORD must be at least 8 characters (WPA2 minimum).");
static_assert(sizeof(WIFI_PASSWORD) != sizeof("CHANGE_ME") || !is_change_me(WIFI_PASSWORD),
              "WIFI_PASSWORD is still CHANGE_ME; set it in firmware/secrets.h.");
static_assert(sizeof(API_KEY) - 1 > 0, "API_KEY must not be empty; set it in firmware/secrets.h.");
static_assert(sizeof(API_KEY) != sizeof("CHANGE_ME") || !is_change_me(API_KEY),
              "API_KEY is still CHANGE_ME; set it in firmware/secrets.h.");

// ============================================================================
// Configuration constants (hardware fixed per project spec)
// ============================================================================
const char* AP_SSID = WIFI_SSID;
const int AP_CHANNEL = 1;
// 5 clients: 3 cameras + laptop = 4, 1 spare. Visitors use mobile data for the quiz.
const int AP_MAX_CLIENTS = 5;

const unsigned long WATCHDOG_TIMEOUT_MS = 30000UL;
const unsigned long LASER_TIMEOUT_MS = 10000UL;

const IPAddress AP_IP(192, 168, 4, 1);
const IPAddress AP_GATEWAY(192, 168, 4, 1);
const IPAddress AP_SUBNET(255, 255, 255, 0);

// Stepper motor (28BYJ-48 + ULN2003) pins
const int STEPPER_PINS[4] = {25, 26, 27, 14};

// 28BYJ-48 = 4075.7728 half-steps per motor shaft revolution.
// Drive: GT2 20T pulley (~12.2 mm OD) wrapped in a 2.75 mm O-ring, pressing the
// 250 mm acrylic plate. Contact diameter ~17.7 mm. This is only an estimate:
// the turntable calibration measures the real value and the backend sends it
// with /config?hspr= at start-up and before each scan.
const double DEFAULT_HALFSTEPS_PER_PLATE_REV = 4075.7728 * 250.0 / 17.7;
double halfstepsPerPlateRev = DEFAULT_HALFSTEPS_PER_PLATE_REV;

// A single /goto move is limited so a bad command cannot spin the plate wildly.
const double MAX_GOTO_DEG = 90.0;
// Rounding to half-steps can make an exact 90 deg segment look 0.004 deg long.
const double MAX_GOTO_TOL_DEG = 0.05;

// Delay between half-steps (microseconds) and post-move vibration settle time.
const unsigned int STEP_DELAY_US = 1500;
const unsigned long SETTLE_MS = 500;

// 3x 5 mW 650 nm line lasers switched by transistors (HIGH = on)
const int LASER_PINS[3] = {16, 17, 18};

// 5V relay on GPIO 19 switches a 5V USB LED lamp.
// Change to LOW if using an active-low relay board.
const int LIGHTS_PIN = 19;
const int LIGHTS_ACTIVE_LEVEL = HIGH;

// Door sense on GPIO 32. The divider senses the switched laser 5 V line:
// switched laser 5 V -> 10k -> GPIO32 -> 20k -> GND. About 3.3 V when shut.
// No internal pull-up. If the switch wire breaks or is unplugged, the 20k
// pulls GPIO32 LOW, so a fault reads door open.
const int DOOR_PIN = 32;
const unsigned long DOOR_SHUT_DEBOUNCE_MS = 50;

// 8-step half-step drive table for 28BYJ-48
const uint8_t HALFSTEP_SEQ[8][4] = {
  {1, 0, 0, 0},
  {1, 1, 0, 0},
  {0, 1, 0, 0},
  {0, 1, 1, 0},
  {0, 0, 1, 0},
  {0, 0, 1, 1},
  {0, 0, 0, 1},
  {1, 0, 0, 1}
};

// ============================================================================
// Runtime state
// ============================================================================
WebServer server(80);

// Track cumulative target degrees and integer half-steps separately so
// rounding errors never accumulate across 180+ small moves.
double targetAngleDeg = 0.0;
long currentHalfSteps = 0;
int seqIndex = 0;

// Random id set at boot: the laptop uses it to detect a controller restart.
uint32_t bootId = 0;
// Why this boot happened (power dip, watchdog, panic...) for the restart message.
esp_reset_reason_t resetReason = ESP_RST_UNKNOWN;
// Last /step sequence number, so a retried request is not executed twice.
long lastStepSeq = 0;
bool hasLastStepSeq = false;

bool laserState[3] = {false, false, false};
bool lightsOn = false;
bool coilsEnergized = false;
bool moveInProgress = false;
bool doorOpen = false;
unsigned long lastDoorHighMs = 0;
unsigned long lastCommandMs = 0;
unsigned long lastLaserCommandMs = 0;

// ============================================================================
// Hardware helpers
// ============================================================================
double getCurrentAngleDeg() {
  return ((double)currentHalfSteps * 360.0) / halfstepsPerPlateRev;
}

void writeStepperPhase(int idx) {
  for (int i = 0; i < 4; i++) {
    digitalWrite(STEPPER_PINS[i], HALFSTEP_SEQ[idx][i]);
  }
}

void releaseStepperCoils() {
  for (int i = 0; i < 4; i++) {
    digitalWrite(STEPPER_PINS[i], LOW);
  }
  coilsEnergized = false;
}

void setLaser(int idx0Based, bool on) {
  laserState[idx0Based] = on;
  digitalWrite(LASER_PINS[idx0Based], on ? HIGH : LOW);
}

void allLasersOff() {
  for (int i = 0; i < 3; i++) {
    setLaser(i, false);
  }
}

void serviceDoor() {
  bool high = digitalRead(DOOR_PIN) == HIGH;
  if (!high) {
    if (!doorOpen) {
      doorOpen = true;
      allLasersOff();
    }
    lastDoorHighMs = 0;
    return;
  }
  if (doorOpen) {
    if (lastDoorHighMs == 0) {
      lastDoorHighMs = millis();
    } else if (millis() - lastDoorHighMs >= DOOR_SHUT_DEBOUNCE_MS) {
      doorOpen = false;
      lastDoorHighMs = 0;
    }
  }
}

long stepForwardHalfSteps(long count) {
  if (count > 0) {
    coilsEnergized = true;
    moveInProgress = true;
  }
  long done = 0;
  serviceDoor();
  for (long s = 0; s < count; s++) {
    // Check every 8 half-steps: 8 x 1.5 ms = 12 ms, inside the 20 ms limit.
    if ((s & 0x07) == 0) {
      serviceDoor();
      if (doorOpen) break;
    }
    seqIndex = (seqIndex + 1) % 8;
    writeStepperPhase(seqIndex);
    currentHalfSteps++;
    done++;
    delayMicroseconds(STEP_DELAY_US);
    // Feed watchdog and keep Wi-Fi stack responsive during longer moves.
    if ((s & 0x3F) == 0) {
      yield();
    }
  }
  if (doorOpen) {
    // Hold the coils and keep the counter on the steps actually taken.
    targetAngleDeg = getCurrentAngleDeg();
  }
  moveInProgress = false;
  return done;
}

void setLights(bool on) {
  lightsOn = on;
  int level = on ? LIGHTS_ACTIVE_LEVEL : (LIGHTS_ACTIVE_LEVEL == HIGH ? LOW : HIGH);
  digitalWrite(LIGHTS_PIN, level);
}

void allOffAndRelease() {
  allLasersOff();
  setLights(false);
  releaseStepperCoils();
}

bool isAuthorized() {
  if (!server.hasArg("key") || server.arg("key") != API_KEY) {
    server.send(403, "text/plain", "error 403 forbidden invalid key");
    return false;
  }
  lastCommandMs = millis();
  return true;
}

// ============================================================================
// HTTP handlers (plain-text responses)
// ============================================================================
void handlePing() {
  server.send(200, "text/plain", "pong");
}

void handleStatus() {
  if (!isAuthorized()) return;
  char buf[256];
  snprintf(
    buf,
    sizeof(buf),
    "angle=%.2f lasers=%d,%d,%d lights=%d halfsteps=%ld target=%.4f hspr=%.4f boot=%08lx reset=%d uptime_ms=%lu door_open=%d coils=%d",
    getCurrentAngleDeg(),
    laserState[0] ? 1 : 0,
    laserState[1] ? 1 : 0,
    laserState[2] ? 1 : 0,
    lightsOn ? 1 : 0,
    currentHalfSteps,
    targetAngleDeg,
    halfstepsPerPlateRev,
    (unsigned long)bootId,
    (int)resetReason,
    (unsigned long)millis(),
    doorOpen ? 1 : 0,
    coilsEnergized ? 1 : 0
  );
  server.send(200, "text/plain", buf);
}

void handleStep() {
  if (!isAuthorized()) return;
  if (!server.hasArg("deg")) {
    server.send(400, "text/plain", "error missing deg parameter");
    return;
  }

  double stepDeg = server.arg("deg").toDouble();
  // Turntable moves forward only and is clamped to 0 < deg <= 45 per command.
  if (stepDeg <= 0.0 || stepDeg > 45.0) {
    server.send(400, "text/plain", "error deg must satisfy 0 < deg <= 45");
    return;
  }
  allLasersOff();
  if (doorOpen) {
    server.send(409, "text/plain", "error 409 door open");
    return;
  }

  // Optional sequence number: a retried request with the same seq is ignored.
  bool hasSeq = server.hasArg("seq");
  if (hasSeq) {
    long seq = server.arg("seq").toInt();
    if (hasLastStepSeq && seq == lastStepSeq) {
      char buf[48];
      snprintf(buf, sizeof(buf), "done %.2f", getCurrentAngleDeg());
      server.send(200, "text/plain", buf);
      return;
    }
    lastStepSeq = seq;
    hasLastStepSeq = true;
  }

  targetAngleDeg += stepDeg;
  long targetHalfSteps = lround(targetAngleDeg * halfstepsPerPlateRev / 360.0);
  long deltaSteps = targetHalfSteps - currentHalfSteps;

  if (deltaSteps > 0) {
    stepForwardHalfSteps(deltaSteps);
  }
  if (doorOpen) {
    server.send(409, "text/plain", "error 409 door open");
    return;
  }

  // Wait for acrylic plate vibration to settle before cameras shoot.
  delay(SETTLE_MS);
  lastCommandMs = millis();

  char buf[48];
  snprintf(buf, sizeof(buf), "done %.2f", getCurrentAngleDeg());
  server.send(200, "text/plain", buf);
}

void handleGoto() {
  if (!isAuthorized()) return;
  if (!server.hasArg("deg")) {
    server.send(400, "text/plain", "error missing deg parameter");
    return;
  }

  double targetDeg = server.arg("deg").toDouble();
  if (targetDeg < 0.0 || targetDeg > 36000.0) {
    server.send(400, "text/plain", "error deg must satisfy 0 <= deg <= 36000");
    return;
  }

  double currentDeg = getCurrentAngleDeg();
  // Absolute target, so repeating the same request after a lost reply does not move again.
  if (targetDeg - currentDeg > MAX_GOTO_DEG + MAX_GOTO_TOL_DEG) {
    server.send(400, "text/plain", "error single move above 90 deg");
    return;
  }

  long targetHalfSteps = lround(targetDeg * halfstepsPerPlateRev / 360.0);
  long deltaSteps = targetHalfSteps - currentHalfSteps;
  if (deltaSteps < -1) {
    server.send(400, "text/plain", "error target is behind current angle");
    return;
  }
  allLasersOff();
  if (doorOpen) {
    server.send(409, "text/plain", "error 409 door open");
    return;
  }

  targetAngleDeg = targetDeg;
  if (deltaSteps > 0) {
    stepForwardHalfSteps(deltaSteps);
  }
  if (doorOpen) {
    server.send(409, "text/plain", "error 409 door open");
    return;
  }

  delay(SETTLE_MS);
  lastCommandMs = millis();

  char buf[48];
  snprintf(buf, sizeof(buf), "done %.2f", getCurrentAngleDeg());
  server.send(200, "text/plain", buf);
}

void handleConfig() {
  if (!isAuthorized()) return;
  if (!server.hasArg("hspr")) {
    server.send(400, "text/plain", "error missing hspr parameter");
    return;
  }

  double hspr = server.arg("hspr").toDouble();
  if (hspr < 1000.0 || hspr > 200000.0) {
    server.send(400, "text/plain", "error hspr must satisfy 1000 <= hspr <= 200000");
    return;
  }
  // Changing the scale resets the zero, so never do it while the drive is live.
  if (coilsEnergized || moveInProgress) {
    server.send(409, "text/plain", "error coils energised or move running; release the motor first");
    return;
  }

  halfstepsPerPlateRev = hspr;
  targetAngleDeg = 0.0;
  currentHalfSteps = 0;
  hasLastStepSeq = false;

  char buf[64];
  snprintf(buf, sizeof(buf), "ok config hspr=%.4f angle=0.00", halfstepsPerPlateRev);
  server.send(200, "text/plain", buf);
}

void handleLaser() {
  if (!isAuthorized()) return;
  if (!server.hasArg("id") || !server.hasArg("on")) {
    server.send(400, "text/plain", "error usage /laser?id=0..3&on=0|1");
    return;
  }

  int id = server.arg("id").toInt();
  int onVal = server.arg("on").toInt();
  if (id < 0 || id > 3 || (onVal != 0 && onVal != 1)) {
    server.send(400, "text/plain", "error id must be 0..3 and on must be 0|1");
    return;
  }

  bool on = (onVal == 1);
  if (on && doorOpen) {
    server.send(409, "text/plain", "error 409 door open");
    return;
  }
  if (id == 0) {
    if (on) {
      server.send(400, "text/plain", "error id=0 is all-off only");
      return;
    }
    allLasersOff();
  } else {
    if (on) {
      for (int i = 0; i < 3; i++) {
        setLaser(i, i == id - 1);
      }
      lastLaserCommandMs = millis();
    } else {
      setLaser(id - 1, false);
    }
  }

  char buf[48];
  snprintf(buf, sizeof(buf), "ok laser %d %d", id, on ? 1 : 0);
  server.send(200, "text/plain", buf);
}

void handleLights() {
  if (!isAuthorized()) return;
  if (!server.hasArg("on")) {
    server.send(400, "text/plain", "error usage /lights?on=0|1");
    return;
  }

  int onVal = server.arg("on").toInt();
  if (onVal != 0 && onVal != 1) {
    server.send(400, "text/plain", "error on must be 0|1");
    return;
  }

  setLights(onVal == 1);
  char buf[32];
  snprintf(buf, sizeof(buf), "ok lights %d", lightsOn ? 1 : 0);
  server.send(200, "text/plain", buf);
}

void handleZero() {
  if (!isAuthorized()) return;
  allLasersOff();
  targetAngleDeg = 0.0;
  currentHalfSteps = 0;
  hasLastStepSeq = false;
  server.send(200, "text/plain", "ok zero 0.00");
}

void handleRelease() {
  if (!isAuthorized()) return;
  allLasersOff();
  releaseStepperCoils();
  server.send(200, "text/plain", "ok released");
}

void handleAllOff() {
  if (!isAuthorized()) return;
  allOffAndRelease();
  server.send(200, "text/plain", "ok all_off");
}

void handleNotFound() {
  server.send(404, "text/plain", "error unknown endpoint");
}

// ============================================================================
// Setup & loop
// ============================================================================
void setup() {
  Serial.begin(115200);
  resetReason = esp_reset_reason();
  delay(200);

  for (int i = 0; i < 4; i++) {
    pinMode(STEPPER_PINS[i], OUTPUT);
    digitalWrite(STEPPER_PINS[i], LOW);
  }

  for (int i = 0; i < 3; i++) {
    pinMode(LASER_PINS[i], OUTPUT);
    setLaser(i, false);
  }

  pinMode(LIGHTS_PIN, OUTPUT);
  setLights(false);

  pinMode(DOOR_PIN, INPUT);
  doorOpen = digitalRead(DOOR_PIN) == LOW;
  lastDoorHighMs = doorOpen ? 0 : millis();
  if (doorOpen) {
    allLasersOff();
  }

  WiFi.mode(WIFI_AP);
  WiFi.setSleep(false);
  WiFi.softAPConfig(AP_IP, AP_GATEWAY, AP_SUBNET);
  bool apOk = WiFi.softAP(AP_SSID, WIFI_PASSWORD, AP_CHANNEL, 1, AP_MAX_CLIENTS);

  // esp_random() is only truly random once the radio is running, so seed after softAP().
  bootId = esp_random();

  Serial.println();
  Serial.println(apOk ? "[Controller] SoftAP started" : "[Controller] SoftAP failed");
  Serial.print("[Controller] IP: ");
  Serial.println(WiFi.softAPIP());

  server.on("/ping", HTTP_GET, handlePing);
  server.on("/status", HTTP_GET, handleStatus);
  server.on("/goto", HTTP_GET, handleGoto);
  server.on("/step", HTTP_GET, handleStep);
  server.on("/config", HTTP_GET, handleConfig);
  server.on("/laser", HTTP_GET, handleLaser);
  server.on("/lights", HTTP_GET, handleLights);
  server.on("/zero", HTTP_GET, handleZero);
  server.on("/release", HTTP_GET, handleRelease);
  server.on("/all_off", HTTP_GET, handleAllOff);
  server.onNotFound(handleNotFound);

  server.begin();
  lastCommandMs = millis();
  Serial.println("[Controller] HTTP server ready on port 80");
}

void loop() {
  serviceDoor();
  server.handleClient();
  serviceDoor();

  bool anyLaserOn = laserState[0] || laserState[1] || laserState[2];
  if (anyLaserOn && (millis() - lastLaserCommandMs >= LASER_TIMEOUT_MS)) {
    allLasersOff();
    Serial.println("[Controller] 10s laser watchdog timeout: lasers OFF.");
  }
  if ((lightsOn || coilsEnergized) && (millis() - lastCommandMs >= WATCHDOG_TIMEOUT_MS)) {
    setLights(false);
    releaseStepperCoils();
    Serial.println("[Controller] 30s watchdog timeout: lights OFF and coils released.");
  }
}
