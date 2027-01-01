/*
 * firmware/camera/camera.ino
 *
 * What it does:
 *   Shared firmware for all 3 ESP32-CAM AI-Thinker (OV2640) modules.
 *   Connects to the "Scanner3D" Wi-Fi AP with a static IP based on CAM_ID:
 *     CAM_ID 1 -> 192.168.4.11 (Top +55 deg)
 *     CAM_ID 2 -> 192.168.4.12 (Side 0 deg)
 *     CAM_ID 3 -> 192.168.4.13 (Bottom -32 deg)
 *   Serves XGA (1024x768) JPEG frames with 2 PSRAM buffers and fresh-frame
 *   grabbing, plus exposure/gain/white-balance lock and unlock endpoints.
 *
 * How to run:
 *   1. Set CAM_ID below to 1, 2, or 3 before flashing each camera board.
 *   2. Open in Arduino IDE (ESP32 Arduino Core 2.x or 3.x).
 *   3. Select Board: "AI Thinker ESP32-CAM".
 *   4. Flash via ESP32-CAM-MB USB programmer and remove jumper/reboot.
 *
 * Example commands (for CAM_ID = 1):
 *   curl http://192.168.4.11/ping
 *   curl "http://192.168.4.11/unlock?key=<key>"
 *   curl "http://192.168.4.11/lock?key=<key>"
 *   curl "http://192.168.4.11/capture?key=<key>" --output test_cam1.jpg
 */

#include <WiFi.h>
#include <WebServer.h>
#include "esp_camera.h"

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
// CHANGE THIS FOR EACH CAMERA: 1 = Top, 2 = Side, 3 = Bottom
// ============================================================================
#define CAM_ID 1

// ============================================================================
// Network configuration
// ============================================================================

const IPAddress GATEWAY(192, 168, 4, 1);
const IPAddress SUBNET(255, 255, 255, 0);

#if CAM_ID == 1
const IPAddress STATIC_IP(192, 168, 4, 11);
#elif CAM_ID == 2
const IPAddress STATIC_IP(192, 168, 4, 12);
#elif CAM_ID == 3
const IPAddress STATIC_IP(192, 168, 4, 13);
#else
#error "CAM_ID must be 1, 2, or 3"
#endif

// ============================================================================
// AI-Thinker ESP32-CAM pin map (OV2640)
// ============================================================================
#define PWDN_GPIO_NUM     32
#define RESET_GPIO_NUM    -1
#define XCLK_GPIO_NUM      0
#define SIOD_GPIO_NUM     26
#define SIOC_GPIO_NUM     27

#define Y9_GPIO_NUM       35
#define Y8_GPIO_NUM       34
#define Y7_GPIO_NUM       39
#define Y6_GPIO_NUM       36
#define Y5_GPIO_NUM       21
#define Y4_GPIO_NUM       19
#define Y3_GPIO_NUM       18
#define Y2_GPIO_NUM        5
#define VSYNC_GPIO_NUM    25
#define HREF_GPIO_NUM     23
#define PCLK_GPIO_NUM     22

// Onboard bright white flash LED on AI-Thinker (keep OFF so dark frames stay dark)
#define FLASH_LED_PIN      4

WebServer server(80);
unsigned long lastWifiCheckMs = 0;
bool cameraReady = false;

// ============================================================================
// Camera setup & helpers
// ============================================================================
bool initCamera() {
  camera_config_t config;
  config.ledc_channel = LEDC_CHANNEL_0;
  config.ledc_timer = LEDC_TIMER_0;
  config.pin_d0 = Y2_GPIO_NUM;
  config.pin_d1 = Y3_GPIO_NUM;
  config.pin_d2 = Y4_GPIO_NUM;
  config.pin_d3 = Y5_GPIO_NUM;
  config.pin_d4 = Y6_GPIO_NUM;
  config.pin_d5 = Y7_GPIO_NUM;
  config.pin_d6 = Y8_GPIO_NUM;
  config.pin_d7 = Y9_GPIO_NUM;
  config.pin_xclk = XCLK_GPIO_NUM;
  config.pin_pclk = PCLK_GPIO_NUM;
  config.pin_vsync = VSYNC_GPIO_NUM;
  config.pin_href = HREF_GPIO_NUM;
  config.pin_sccb_sda = SIOD_GPIO_NUM;
  config.pin_sccb_scl = SIOC_GPIO_NUM;
  config.pin_pwdn = PWDN_GPIO_NUM;
  config.pin_reset = RESET_GPIO_NUM;
  config.xclk_freq_hz = 20000000;
  config.pixel_format = PIXFORMAT_JPEG;

  // XGA 1024x768 with PSRAM, 2 frame buffers, always grab latest.
  config.frame_size = FRAMESIZE_XGA;
  config.jpeg_quality = 10;
  if (psramFound()) {
    config.fb_count = 2;
    config.fb_location = CAMERA_FB_IN_PSRAM;
    config.grab_mode = CAMERA_GRAB_LATEST;
  } else {
    config.fb_count = 1;
    config.fb_location = CAMERA_FB_IN_DRAM;
    config.grab_mode = CAMERA_GRAB_WHEN_EMPTY;
  }

  esp_err_t err = esp_camera_init(&config);
  if (err != ESP_OK) {
    Serial.printf("[Cam%d] Camera init failed: 0x%x\n", CAM_ID, err);
    return false;
  }

  // Start unlocked so auto-exposure/WB adapt before first /lock call.
  sensor_t* s = esp_camera_sensor_get();
  if (s != nullptr) {
    s->set_exposure_ctrl(s, 1);
    s->set_gain_ctrl(s, 1);
    s->set_whitebal(s, 1);
    s->set_awb_gain(s, 1);
  }
  return true;
}

void discardOneFrame() {
  camera_fb_t* stale = esp_camera_fb_get();
  if (stale != nullptr) {
    esp_camera_fb_return(stale);
  }
}

void connectWifi() {
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.setAutoReconnect(true);
  WiFi.config(STATIC_IP, GATEWAY, SUBNET);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

  Serial.printf("[Cam%d] Connecting to %s", CAM_ID, WIFI_SSID);
  unsigned long startMs = millis();
  while (WiFi.status() != WL_CONNECTED && (millis() - startMs) < 15000) {
    delay(300);
    Serial.print(".");
  }
  Serial.println();

  if (WiFi.status() == WL_CONNECTED) {
    Serial.printf("[Cam%d] Connected. IP: %s\n", CAM_ID, WiFi.localIP().toString().c_str());
  } else {
    Serial.printf("[Cam%d] Wi-Fi connect timeout; will retry in loop\n", CAM_ID);
  }
}

// ============================================================================
// HTTP handlers
// ============================================================================
bool isAuthorized() {
  if (!server.hasArg("key") || server.arg("key") != API_KEY) {
    server.send(403, "text/plain", "error 403 forbidden invalid key");
    return false;
  }
  return true;
}

void handlePing() {
  char buf[24];
  snprintf(buf, sizeof(buf), "pong cam%d", CAM_ID);
  server.send(200, "text/plain", buf);
}

void handleCapture() {
  if (!isAuthorized()) return;
  if (!cameraReady) {
    server.send(500, "text/plain", "error camera not initialized");
    return;
  }

  // Discard one buffered frame so the returned JPEG reflects the current
  // laser/light state rather than an older exposure sitting in the buffer.
  discardOneFrame();

  camera_fb_t* fb = esp_camera_fb_get();
  if (fb == nullptr) {
    server.send(503, "text/plain", "error capture failed");
    return;
  }

  server.sendHeader("Cache-Control", "no-store, no-cache, must-revalidate");
  server.setContentLength(fb->len);
  server.send(200, "image/jpeg", "");
  WiFiClient client = server.client();
  client.write(fb->buf, fb->len);

  esp_camera_fb_return(fb);
}

void handleLock() {
  if (!isAuthorized()) return;
  sensor_t* s = esp_camera_sensor_get();
  if (s == nullptr) {
    server.send(500, "text/plain", "error sensor unavailable");
    return;
  }

  // Disable automatic updates so exposure, gain, and AWB freeze at current values.
  // Keep awb_gain enabled (1) so the frozen white-balance multipliers stay applied.
  s->set_exposure_ctrl(s, 0);
  s->set_gain_ctrl(s, 0);
  s->set_whitebal(s, 0);
  s->set_awb_gain(s, 1);

  discardOneFrame();
  server.send(200, "text/plain", "locked");
}

void handleUnlock() {
  if (!isAuthorized()) return;
  sensor_t* s = esp_camera_sensor_get();
  if (s == nullptr) {
    server.send(500, "text/plain", "error sensor unavailable");
    return;
  }

  // Re-enable auto exposure, auto gain, and auto white balance.
  s->set_exposure_ctrl(s, 1);
  s->set_gain_ctrl(s, 1);
  s->set_whitebal(s, 1);
  s->set_awb_gain(s, 1);

  discardOneFrame();
  server.send(200, "text/plain", "unlocked");
}

void handleNotFound() {
  server.send(404, "text/plain", "error unknown endpoint");
}

// ============================================================================
// Setup & loop
// ============================================================================
void setup() {
  Serial.begin(115200);
  delay(200);

  pinMode(FLASH_LED_PIN, OUTPUT);
  digitalWrite(FLASH_LED_PIN, LOW);

  cameraReady = initCamera();
  connectWifi();

  server.on("/ping", HTTP_GET, handlePing);
  server.on("/capture", HTTP_GET, handleCapture);
  server.on("/lock", HTTP_GET, handleLock);
  server.on("/unlock", HTTP_GET, handleUnlock);
  server.onNotFound(handleNotFound);

  server.begin();
  Serial.printf("[Cam%d] HTTP server ready on port 80\n", CAM_ID);
}

void loop() {
  // Keep Wi-Fi alive if the AP reboots or signal drops briefly.
  unsigned long nowMs = millis();
  if (nowMs - lastWifiCheckMs >= 5000) {
    lastWifiCheckMs = nowMs;
    if (WiFi.status() != WL_CONNECTED) {
      Serial.printf("[Cam%d] Wi-Fi lost, reconnecting...\n", CAM_ID);
      WiFi.reconnect();
    }
  }

  server.handleClient();
}
