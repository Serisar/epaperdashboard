/**
 * EE04 family dashboard - display firmware.
 *
 * Every wake-up: read the battery, join Wi-Fi, fetch the finished 800x480
 * image from https://dash.example.com/display.bin, draw it if it changed, then
 * deep sleep for as long as the server says (X-Sleep header).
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

static const uint32_t DEFAULT_SLEEP_S = 300;
static const uint32_t WIFI_TIMEOUT_MS = 12000;

// ------------------------------------------------------------------ state kept across deep sleep
RTC_DATA_ATTR int rtcView = 0;
RTC_DATA_ATTR char rtcEtag[40] = "";
RTC_DATA_ATTR bool rtcHaveAp = false;
RTC_DATA_ATTR int32_t rtcChannel = 0;
RTC_DATA_ATTR uint8_t rtcBssid[6];
RTC_DATA_ATTR uint32_t rtcFailures = 0;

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

static void drawImage(const uint8_t* img) {
    uint32_t t0 = millis();
    gpio_hold_dis((gpio_num_t)EPD_POWER);
    if (!display.begin()) {
        LOG("display: %s\n", display.lastResult().message);
        return;
    }
    display.drawBitmap(0, 0, img, 800, 480, TFT_BLACK, TFT_WHITE);
    const GfxResult res = display.refresh();
    if (!res) LOG("refresh: %s\n", res.message);
    display.end();   // panel controller to sleep, display power off
    LOG("drawn in %lu ms\n", millis() - t0);
}

// Fetches the image. Returns the sleep time in seconds; fills *img when there is a new image.
static uint32_t fetch(const char* wake, uint32_t mv, uint32_t mvLo, uint32_t mvHi, bool force,
                      uint8_t* img, bool* gotImage) {
    *gotImage = false;
    NetworkClientSecure client;
    client.setCACert(ROOT_CA);
    HTTPClient http;
    char url[224];
    snprintf(url, sizeof(url), "https://%s/display.bin?view=%s&mv=%lu&mvmin=%lu&mvmax=%lu&rssi=%d&wake=%s",
             SERVER_HOST, VIEWS[rtcView], (unsigned long)mv, (unsigned long)mvLo, (unsigned long)mvHi,
             WiFi.RSSI(), wake);
    if (!http.begin(client, url)) return 0;
    const char* keep[] = {"ETag", "X-Sleep"};
    http.collectHeaders(keep, 2);
    http.addHeader("X-Display-Key", DISPLAY_KEY);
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
    LOG("\nwake: %s, view %s\n", wake, VIEWS[rtcView]);

    LOG("reset reason %d\n", (int)esp_reset_reason());
    uint32_t mv, mvLo, mvHi;
    readBatteryMv(&mv, &mvLo, &mvHi);
    LOG("battery %lu mV (min %lu, max %lu)\n", (unsigned long)mv, (unsigned long)mvLo, (unsigned long)mvHi);
    LOG("connecting to wifi (ssid %u chars, password %u chars)...\n",
        (unsigned)strlen(WIFI_SSID), (unsigned)strlen(WIFI_PASS));

    uint32_t sleepS = 0;
    if (connectWifi()) {
        uint8_t* img = (uint8_t*)ps_malloc(IMG_BYTES);
        bool gotImage = false;
        if (img) {
            sleepS = fetch(wake, mv, mvLo, mvHi, force, img, &gotImage);
            WiFi.disconnect(true);    // radio off before the slow e-paper refresh
            WiFi.mode(WIFI_OFF);
            if (gotImage) drawImage(img);
            free(img);
        }
    } else {
        LOG("wifi failed\n");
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
