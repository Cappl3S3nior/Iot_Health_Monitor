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
    -1,
    OLED_I2C_CLOCK_HZ,
    OLED_I2C_CLOCK_HZ);

// Thêm: mỗi lần chỉ gửi 16 byte để nhường thời gian cho ECG giữa các lần truyền.
static const size_t FRAME_BYTES = SCREEN_WIDTH * SCREEN_HEIGHT / 8;
static const size_t CHUNK_BYTES = 16;
static uint8_t oledAddress = 0;
static size_t nextByte = FRAME_BYTES;
static bool needsWindow = false;

void OLED_Begin()
{
    // Hỏi trực tiếp thiết bị vì display.begin() không kiểm tra ACK trên I2C.
    const uint8_t addresses[] = {0x3C, 0x3D};
    for (uint8_t address : addresses) {
        Wire.beginTransmission(address);
        const uint8_t error = Wire.endTransmission();
        if (error != 0) {
            Serial.printf("[OLED] I2C 0x%02X: loi %u\n", (unsigned)address, (unsigned)error);
            continue;
        }

        // Wire đã được mở với SDA và SCL của project trong setup().
        if (!display.begin(SSD1306_SWITCHCAPVCC, address, true, false)) {
            Serial.println("[OLED] Khoi tao SSD1306 that bai");
            return;
        }
        oledAddress = address;
        Serial.printf("[OLED] Tim thay thiet bi I2C tai 0x%02X\n", (unsigned)address);
        // Vẽ ngay để kiểm tra màn trước khi vào vòng đọc cảm biến.
        updateOLED(heartRate, spo2, bodyTemp, systolicBP, diastolicBP);
        return;
    }
    Serial.println("[OLED] Khong tim thay man hinh tren I2C");
}

void flushOLEDChunk()
{
    if (nextByte >= FRAME_BYTES) {
        return;
    }
    Wire.beginTransmission(oledAddress);
    if (needsWindow) {
        // Đặt chế độ ngang và vùng ghi trước khi gửi các phần của khung hình.
        const uint8_t commands[] = {0x00, SSD1306_MEMORYMODE, 0x00,
                                    SSD1306_COLUMNADDR, 0, SCREEN_WIDTH - 1,
                                    SSD1306_PAGEADDR, 0, SCREEN_HEIGHT / 8 - 1};
        Wire.write(commands, sizeof(commands));
        needsWindow = false;
    } else {
        Wire.write(0x40); // Các byte tiếp theo là dữ liệu điểm ảnh.
        Wire.write(display.getBuffer() + nextByte, CHUNK_BYTES);
        nextByte += CHUNK_BYTES;
    }
    // Dừng khung hiện tại khi I2C lỗi. Lần cập nhật sau sẽ đặt lại vùng ghi.
    const uint8_t error = Wire.endTransmission();
    if (error != 0) {
        nextByte = FRAME_BYTES;
        Serial.printf("[OLED] Loi gui khung hinh I2C: %u\n", (unsigned)error);
    }
}

void updateOLED(
    float hr,
    float spo2,
    float temp,
    float sbp,
    float dbp,
    bool incremental
    )
{
        if (oledAddress == 0) {
            return; // Chưa phát hiện OLED, bỏ qua cập nhật màn hình.
        }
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

        // Thêm: chỉ hoãn truyền nếu main yêu cầu cập nhật theo từng phần.
        if (incremental) {
            needsWindow = true;
            nextByte = 0;
        } else {
            nextByte = FRAME_BYTES;
            display.display();
        }

}
