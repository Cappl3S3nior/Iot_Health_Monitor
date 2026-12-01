#include "OLED.h"

unsigned long lastOledUpdateMs = 0;

float systolicBP = 0;
float diastolicBP = 0;
float heartRate = 0;
float spo2 = 0;
float bodyTemp = 0;

Adafruit_SSD1306 display(
    SCREEN_WIDTH,
    SCREEN_HEIGHT,
    &Wire,
    -1);

void updateOLED(
    float hr,
    float spo2,
    float temp,
    float sbp,
    float dbp
    )
{
        display.clearDisplay();

        display.setTextSize(1);
        display.setTextColor(SSD1306_WHITE);

        display.setCursor(0,0);
        display.print("HR:");
        display.print(hr,0);

        display.setCursor(64,0);
        display.print("SpO2:");
        display.print(spo2,0);

        display.setCursor(0,20);
        display.print("Temp:");
        display.print(temp,1);
        display.print("C");

        display.setCursor(0, 32);
        display.print("BP:");
        display.print(sbp, 0);
        display.print("/");
        display.print(dbp, 0);

        display.display();

}