/**
 * EE04 family dashboard - display firmware.
 *
 * Every wake-up: read the battery, join Wi-Fi, fetch the finished 800x480
 * image from https://dash.example.com/display.bin, draw it if it changed, then
 * deep sleep for as long as the server says (X-Sleep header).
 *
 * Over-the-air updates: every request carries the MD5 of the running firmware.
 * When the server has a different build it answers with X-FW-Update; the board
 * downloads /firmware.bin into the other app slot and restarts. The new build
 * counts as good only after it reached the server once; if it crashes or cannot
 * get there, the bootloader goes back to the old one at the next start and that
 * build is not installed again.
 *
 * Buttons (wake the board from deep sleep):
 *   KEY0 (GPIO2)  redraw now
 *   KEY1 (GPIO3)  next view (overview -> station)
 *   KEY2 (GPIO5)  back to the overview
 * Another view returns to the overview at the next timed wake-up.
 *
 * Tools: Board XIAO_ESP32S3_PLUS, PSRAM "OPI PSRAM" (see sketch.yaml).
 * Wi-Fi and the display key live in secrets.h (copy secrets.h.example).
 */

#ifndef BOARD_HAS_PSRAM
#error "PSRAM is disabled: set Tools > PSRAM > OPI PSRAM (the IDE sometimes resets it)"
#endif

#include <WiFi.h>
#include <NetworkClientSecure.h>
#include <HTTPClient.h>
#include <Seeed_GFX.h>
#include <driver/gpio.h>
#include <esp_sleep.h>
#include <esp_ota_ops.h>
#include <Preferences.h>
#include <Update.h>
#include "root_ca.h"
#include "secrets.h"

// ------------------------------------------------------------------ hardware
static const gpio_num_t KEY0 = GPIO_NUM_2, KEY1 = GPIO_NUM_3, KEY2 = GPIO_NUM_5;
static const int BATT_SENSE = 1;     // A0: battery voltage divider
static const int BATT_ENABLE = 6;    // A5: switches the divider on
static const int EPD_POWER = 43;     // display power enable (Seeed_GFX EE04 config)
static const size_t IMG_BYTES = 800 * 480 / 8;

static const char* VIEWS[] = {"main", "bahn"};
static const int VIEW_COUNT = 2;

// Panel orientation: 2 rotates the drawn image 180 degrees.
static const uint8_t PANEL_ROTATION = 2;

static const uint32_t DEFAULT_SLEEP_S = 300;
static const uint32_t WIFI_TIMEOUT_MS = 12000;

// ------------------------------------------------------------------ state kept across deep sleep
RTC_DATA_ATTR int rtcView = 0;
RTC_DATA_ATTR char rtcEtag[40] = "";
RTC_DATA_ATTR bool rtcHaveAp = false;
RTC_DATA_ATTR int32_t rtcChannel = 0;
RTC_DATA_ATTR uint8_t rtcBssid[6];
RTC_DATA_ATTR uint32_t rtcFailures = 0;
// MD5 of the running firmware, cached across deep sleep together with its app slot:
// after a rollback another slot runs and the value is computed again.
RTC_DATA_ATTR char rtcSketchMd5[33] = "";
RTC_DATA_ATTR uint32_t rtcSketchSlot = 0;

Seeed_GFX display(Seeed_Product::Seeed_ePaper_7INCH5);

// Log to serial and keep a copy: after a reset the board stays awake briefly and
// repeats it, because USB serial output of a sleeping board is easily lost.
static String logBuf;
static void logf(const char* fmt, ...) {
    char line[200];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(line, sizeof(line), fmt, ap);
    va_end(ap);
    Serial.print(line);
    if (logBuf.length() < 3000) logBuf += line;
}
#define LOG(...) logf(__VA_ARGS__)

// ------------------------------------------------------------------ helpers
// Battery voltage in mV (average, minimum, maximum of 40 readings over ~0.4 s).
// Without a battery the charger keeps toggling, so min and max lie far apart;
// the server uses that to show "Akku –" instead of a made-up percentage.
static void readBatteryMv(uint32_t* avg, uint32_t* lo, uint32_t* hi) {
    gpio_hold_dis((gpio_num_t)BATT_ENABLE);
    pinMode(BATT_ENABLE, OUTPUT);
    digitalWrite(BATT_ENABLE, HIGH);
    delay(10);
    analogReadResolution(12);
    uint32_t sum = 0, mn = UINT32_MAX, mx = 0;
    const int N = 40;
    for (int i = 0; i < N; i++) {
        uint32_t v = analogRead(BATT_SENSE);
        sum += v;
        mn = min(mn, v);
        mx = max(mx, v);
        delay(10);
    }
    digitalWrite(BATT_ENABLE, LOW);
    // Seeed wiki: voltage = adc / 4096 * 7.16
    auto mv = [](float adc) { return (uint32_t)(adc / 4096.0f * 7160.0f); };
    *avg = mv(sum / (float)N);
    *lo = mv(mn);
    *hi = mv(mx);
}

static volatile int lastDisconnectReason = 0;

static bool connectWifi() {
    WiFi.onEvent([](WiFiEvent_t, WiFiEventInfo_t info) {
        lastDisconnectReason = info.wifi_sta_disconnected.reason;
    }, ARDUINO_EVENT_WIFI_STA_DISCONNECTED);
    WiFi.persistent(false);
    WiFi.mode(WIFI_STA);
    if (rtcHaveAp) {
        WiFi.begin(WIFI_SSID, WIFI_PASS, rtcChannel, rtcBssid, true);   // skip the scan
    } else {
        WiFi.begin(WIFI_SSID, WIFI_PASS);
    }
    uint32_t t0 = millis();
    while (WiFi.status() != WL_CONNECTED && millis() - t0 < WIFI_TIMEOUT_MS) {
        delay(20);
        // the cached access point may have changed channel: fall back to a full scan once
        if (rtcHaveAp && millis() - t0 > 4000) {
            rtcHaveAp = false;
            WiFi.disconnect();
            WiFi.begin(WIFI_SSID, WIFI_PASS);
        }
    }
    if (WiFi.status() != WL_CONNECTED) {
        LOG("wifi status %d after %lu ms, last disconnect reason %d "
            "(201 = network not found, 202/15/204 = password/handshake)\n",
            (int)WiFi.status(), millis() - t0, lastDisconnectReason);
        // diagnosis: is the network visible at all (the ESP32-S3 only does 2.4 GHz)?
        WiFi.disconnect();          // a scan fails while a connection attempt is running
        delay(100);
        int n = WiFi.scanNetworks();
        bool seen = false;
        for (int i = 0; i < n; i++) {
            if (WiFi.SSID(i) == WIFI_SSID) {
                seen = true;
                LOG("  network found: channel %d, rssi %d, auth %d\n",
                    (int)WiFi.channel(i), (int)WiFi.RSSI(i), (int)WiFi.encryptionType(i));
            }
        }
        if (!seen) LOG("  network not visible (%d networks in range, 2.4 GHz only)\n", n);
        for (int i = 0; i < n && i < 8; i++)   // strongest few, to judge reception (names hidden)
            LOG("  seen: channel %d, rssi %d\n", (int)WiFi.channel(i), (int)WiFi.RSSI(i));
        WiFi.scanDelete();
        rtcHaveAp = false;
        return false;
    }
    rtcHaveAp = true;
    rtcChannel = WiFi.channel();
    memcpy(rtcBssid, WiFi.BSSID(), 6);
    LOG("wifi ok in %lu ms, rssi %d\n", millis() - t0, WiFi.RSSI());
    return true;
}

// ------------------------------------------------------------------ over-the-air updates
// The new firmware confirms itself (markFirmwareGood) instead of the core doing it at start.
extern "C" bool verifyRollbackLater() { return true; }

static Preferences prefs;   // namespace "ota": pending = MD5 being installed, bad = rolled back

static const char* sketchMd5() {
    uint32_t slot = esp_ota_get_running_partition()->address;
    if (rtcSketchSlot != slot || strlen(rtcSketchMd5) != 32) {
        strlcpy(rtcSketchMd5, ESP.getSketchMD5().c_str(), sizeof(rtcSketchMd5));
        rtcSketchSlot = slot;
    }
    return rtcSketchMd5;
}

static bool firmwareUnconfirmed() {
    esp_ota_img_states_t state;
    return esp_ota_get_state_partition(esp_ota_get_running_partition(), &state) == ESP_OK
        && state == ESP_OTA_IMG_PENDING_VERIFY;
}

// After a rollback: remember the failed build so it is not downloaded again.
static void checkRollback() {
    prefs.begin("ota", false);
    String pending = prefs.getString("pending", "");
    if (pending.length() && pending != sketchMd5() && esp_ota_get_last_invalid_partition()) {
        prefs.putString("bad", pending);
        LOG("update %s was rolled back, will not retry it\n", pending.c_str());
    }
    if (pending.length() && pending != sketchMd5()) prefs.remove("pending");
    prefs.end();
}

static void markFirmwareGood() {
    if (firmwareUnconfirmed()) {
        esp_ota_mark_app_valid_cancel_rollback();
        prefs.begin("ota", false);
        prefs.remove("pending");
        prefs.end();
        LOG("new firmware confirmed\n");
    }
}

// Downloads and installs the offered build; restarts on success, returns on failure.
static void installUpdate(const String& md5) {
    prefs.begin("ota", true);
    String bad = prefs.getString("bad", "");
    prefs.end();
    if (md5 == bad) {
        LOG("update %s skipped (rolled back before)\n", md5.c_str());
        return;
    }
    NetworkClientSecure client;
    client.setCACert(ROOT_CA);
    HTTPClient http;
    char url[96];
    snprintf(url, sizeof(url), "https://%s/firmware.bin", SERVER_HOST);
    if (!http.begin(client, url)) return;
    const char* keep[] = {"X-MD5"};
    http.collectHeaders(keep, 1);
    http.addHeader("X-Display-Key", DISPLAY_KEY);
    http.setTimeout(20000);
    uint32_t t0 = millis();
    int code = http.GET();
    int size = http.getSize();
    LOG("firmware download -> %d, %d bytes\n", code, size);
    if (code != 200 || size <= 0 || http.header("X-MD5") != md5 || !Update.begin(size)) {
        LOG("update not started: %s\n", Update.errorString());
        http.end();
        return;
    }
    Update.setMD5(md5.c_str());
    size_t written = Update.writeStream(*http.getStreamPtr());
    http.end();
    if (written != (size_t)size || !Update.end()) {
        LOG("update failed after %u bytes: %s\n", (unsigned)written, Update.errorString());
        Update.abort();
        return;
    }
    prefs.begin("ota", false);
    prefs.putString("pending", md5);
    prefs.end();
    LOG("update installed in %lu ms, restarting\n", millis() - t0);
    Serial.flush();
    ESP.restart();
}

static void drawImage(const uint8_t* img) {
    uint32_t t0 = millis();
    gpio_hold_dis((gpio_num_t)EPD_POWER);
    if (!display.begin()) {
        LOG("display: %s\n", display.lastResult().message);
        return;
    }
    display.setRotation(PANEL_ROTATION);
    display.drawBitmap(0, 0, img, 800, 480, TFT_BLACK, TFT_WHITE);
    const GfxResult res = display.refresh();
    if (!res) LOG("refresh: %s\n", res.message);
    display.end();   // panel controller to sleep, display power off
    LOG("drawn in %lu ms\n", millis() - t0);
}

// Fetches the image. Returns the sleep time in seconds; fills *img when there is a new image.
static uint32_t fetch(const char* wake, uint32_t mv, uint32_t mvLo, uint32_t mvHi, bool force,
                      uint8_t* img, bool* gotImage, String* fwUpdate) {
    *gotImage = false;
    NetworkClientSecure client;
    client.setCACert(ROOT_CA);
    HTTPClient http;
    char url[224];
    snprintf(url, sizeof(url), "https://%s/display.bin?view=%s&mv=%lu&mvmin=%lu&mvmax=%lu&rssi=%d&wake=%s",
             SERVER_HOST, VIEWS[rtcView], (unsigned long)mv, (unsigned long)mvLo, (unsigned long)mvHi,
             WiFi.RSSI(), wake);
    if (!http.begin(client, url)) return 0;
    const char* keep[] = {"ETag", "X-Sleep", "X-FW-Update"};
    http.collectHeaders(keep, 3);
    http.addHeader("X-Display-Key", DISPLAY_KEY);
    http.addHeader("X-FW-MD5", sketchMd5());
    if (!force && rtcEtag[0]) http.addHeader("If-None-Match", rtcEtag);
    http.setTimeout(15000);

    uint32_t t0 = millis();
    int code = http.GET();
    LOG("GET %s -> %d (%lu ms)\n", VIEWS[rtcView], code, millis() - t0);
    if (code < 0) {
        char err[100] = "";
        client.lastError(err, sizeof(err));
        LOG("  %s / tls: %s\n", http.errorToString(code).c_str(), err);
    }
    uint32_t sleepS = 0;
    if (code == 200 || code == 304) {
        sleepS = http.header("X-Sleep").toInt();
        *fwUpdate = http.header("X-FW-Update");
        markFirmwareGood();   // Wi-Fi, TLS and the server work with this build
    }
    if (code == 200 && http.getSize() == (int)IMG_BYTES) {
        WiFiClient* s = http.getStreamPtr();
        size_t got = 0;
        uint32_t t1 = millis();
        while (got < IMG_BYTES && millis() - t1 < 15000) {
            int n = s->read(img + got, IMG_BYTES - got);
            if (n > 0) got += n; else delay(2);
        }
        if (got == IMG_BYTES) {
            *gotImage = true;
            strlcpy(rtcEtag, http.header("ETag").c_str(), sizeof(rtcEtag));
        } else {
            LOG("short read: %u\n", (unsigned)got);
            sleepS = 0;
        }
    } else if (code != 304) {
        sleepS = 0;
    }
    http.end();
    return sleepS;
}

static void goToSleep(uint32_t seconds, bool lingerForPc) {
    WiFi.disconnect(true);
    WiFi.mode(WIFI_OFF);
    if (lingerForPc) {
        // after a reset: stay awake 30 s, repeat the log (and allow uploading)
        for (int i = 0; i < 6; i++) {
            Serial.printf("\n===== log (repeat %d/6) =====\n%s", i + 1, logBuf.c_str());
            delay(5000);
        }
    }
    // keep the display power and the battery divider switched off while asleep
    pinMode(EPD_POWER, OUTPUT);
    digitalWrite(EPD_POWER, LOW);
    gpio_hold_en((gpio_num_t)EPD_POWER);
    pinMode(BATT_ENABLE, OUTPUT);
    digitalWrite(BATT_ENABLE, LOW);
    gpio_hold_en((gpio_num_t)BATT_ENABLE);
    gpio_deep_sleep_hold_en();

    esp_sleep_enable_timer_wakeup((uint64_t)seconds * 1000000ULL);
    // the keys are active low with hardware pull-ups
    esp_sleep_enable_ext1_wakeup((1ULL << KEY0) | (1ULL << KEY1) | (1ULL << KEY2),
                                 ESP_EXT1_WAKEUP_ANY_LOW);
    LOG("sleeping %lu s (awake %lu ms)\n", (unsigned long)seconds, millis());
    Serial.flush();
    esp_deep_sleep_start();
}

// ------------------------------------------------------------------ main
void setup() {
    Serial.begin(115200);
    const char* wake = "boot";
    bool force = true;

    switch (esp_sleep_get_wakeup_cause()) {
    case ESP_SLEEP_WAKEUP_EXT1: {
        uint64_t keys = esp_sleep_get_ext1_wakeup_status();
        if (keys & (1ULL << KEY1)) { rtcView = (rtcView + 1) % VIEW_COUNT; wake = "key1"; }
        else if (keys & (1ULL << KEY2)) { rtcView = 0; wake = "key2"; }
        else { wake = "key0"; }
        break;
    }
    case ESP_SLEEP_WAKEUP_TIMER:
        wake = "timer";
        force = false;
        if (rtcView != 0) { rtcView = 0; force = true; }   // back to the overview
        break;
    default:   // power-on or reset
        rtcView = 0;
        rtcHaveAp = false;
        // give a connected PC up to 3 s to open the serial monitor
        for (uint32_t t = millis(); !Serial && millis() - t < 3000;) delay(10);
        break;
    }
    if (rtcView < 0 || rtcView >= VIEW_COUNT) rtcView = 0;   // e.g. left by another build
    LOG("\nwake: %s, view %s\n", wake, VIEWS[rtcView]);

    LOG("reset reason %d, firmware %s (built " __DATE__ " " __TIME__ ")\n",
        (int)esp_reset_reason(), sketchMd5());
    checkRollback();
    uint32_t mv, mvLo, mvHi;
    readBatteryMv(&mv, &mvLo, &mvHi);
    LOG("battery %lu mV (min %lu, max %lu)\n", (unsigned long)mv, (unsigned long)mvLo, (unsigned long)mvHi);
    LOG("connecting to wifi (ssid %u chars, password %u chars)...\n",
        (unsigned)strlen(WIFI_SSID), (unsigned)strlen(WIFI_PASS));

    // A freshly installed build that cannot reach the server is rolled back at the
    // next start, so it gets a few tries before giving up (Wi-Fi may just be down).
    const int attempts = firmwareUnconfirmed() ? 4 : 1;
    uint32_t sleepS = 0;
    for (int attempt = 1; attempt <= attempts && sleepS == 0; attempt++) {
        if (attempt > 1) {
            LOG("new firmware not confirmed yet, retry %d/%d in 20 s\n", attempt, attempts);
            WiFi.disconnect(true);
            WiFi.mode(WIFI_OFF);
            delay(20000);
        }
        if (!connectWifi()) {
            LOG("wifi failed\n");
            continue;
        }
        uint8_t* img = (uint8_t*)ps_malloc(IMG_BYTES);
        if (!img) break;
        bool gotImage = false;
        String fwUpdate;
        sleepS = fetch(wake, mv, mvLo, mvHi, force, img, &gotImage, &fwUpdate);
        // not on a weak battery: a flash write must not be cut off
        bool battOk = mv >= 3550 || mvHi - mvLo > 150 || mv < 2800;   // the last two: USB only
        if (fwUpdate.length() == 32 && battOk) installUpdate(fwUpdate);   // restarts on success
        WiFi.disconnect(true);    // radio off before the slow e-paper refresh
        WiFi.mode(WIFI_OFF);
        if (gotImage) drawImage(img);
        free(img);
    }

    if (sleepS == 0) {
        rtcFailures++;
        sleepS = DEFAULT_SLEEP_S;     // try again at the normal interval
    } else {
        rtcFailures = 0;
    }
    if (sleepS < 30) sleepS = 30;
    if (sleepS > 12 * 3600) sleepS = 12 * 3600;
    goToSleep(sleepS, strcmp(wake, "boot") == 0);
}

void loop() {}
