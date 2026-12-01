#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>

//=====================
// Màn OLED
//=====================
#define SCREEN_WIDTH 128
#define SCREEN_HEIGHT 64

extern Adafruit_SSD1306 display;

extern unsigned long lastOledUpdateMs;

extern float systolicBP;
extern float diastolicBP;
extern float heartRate;
extern float spo2;
extern float bodyTemp;

void updateOLED(
    float hr,
    float spo2,
    float temp,
    float sbp,
    float dbp
    );