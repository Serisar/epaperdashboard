/**
 * EE04 + 7.5" 800x480 monochrome (UC8179) - debug version of the Seeed HelloWorld.
 * Waits for the Serial Monitor and prints every step, so failures are visible.
 * Tools: Board = XIAO_ESP32S3_PLUS, PSRAM = OPI PSRAM, USB CDC On Boot = Enabled.
 */

#ifndef BOARD_HAS_PSRAM
#error "PSRAM is disabled: set Tools > PSRAM > OPI PSRAM (the IDE sometimes resets it)"
#endif

#include <Seeed_GFX.h>
#include <font/GFXFF/FreeSansBold24pt7b.h>

Seeed_GFX display(Seeed_Product::Seeed_ePaper_7INCH5);

void setup() {
    Serial.begin(115200);
    // Give you up to 10 s to open the Serial Monitor after reset.
    unsigned long t0 = millis();
    while (!Serial && millis() - t0 < 10000) delay(10);
    delay(500);

    Serial.println("\n=== EE04 debug start ===");
    Serial.printf("PSRAM size: %u bytes\n", (unsigned)ESP.getPsramSize());

    Serial.println("display.begin() ...");
    if (!display.begin()) {
        Serial.print("begin FAILED: ");
        Serial.println(display.lastResult().message);
        return;
    }
    Serial.printf("begin OK, %d x %d\n", display.width(), display.height());

    display.fillScreen(TFT_WHITE);
    display.fillRect(0, 0, display.width(), 90, TFT_BLACK);
    display.setTextColor(TFT_BLACK);
    display.setFreeFont(&FreeSansBold24pt7b);
    display.drawCentreString("Hello World", display.width() / 2, 220, 1);

    Serial.println("display.refresh() ... (takes a few seconds, screen should flash)");
    unsigned long r0 = millis();
    const GfxResult res = display.refresh();
    Serial.printf("refresh returned after %lu ms: %s\n", millis() - r0,
                  res ? "OK" : res.message);
    Serial.println("=== done ===");
}

void loop() { delay(1000); }
