#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>

//=====================
// Màn OLED
//=====================
#define SCREEN_WIDTH 128
#define SCREEN_HEIGHT 64
#define OLED_I2C_CLOCK_HZ 100000UL // Tốc độ chung cho OLED và bus I2C.

extern Adafruit_SSD1306 display;

extern unsigned long lastOledUpdateMs;

extern float systolicBP;
extern float diastolicBP;
extern float heartRate;
extern float spo2;
extern float bodyTemp;

void OLED_Begin(); // Dò địa chỉ, khởi tạo và hiển thị khung đầu tiên.

void updateOLED(
    float hr,
    float spo2,
    float temp,
    float sbp,
    float dbp,
    bool incremental = false // Thêm: cho phép chia nhỏ lần truyền khi đang đo ECG.
    );

void flushOLEDChunk(); // Thêm: gọi trong loop() khi dùng chế độ chia nhỏ.
