#include <Arduino.h>
#include "OLED.h"
#include "MAX30100.h"
#include "Filter.h"
#include "ECG.h"
#include "WindowTask.h"
static bool windowReady;
#include "BackendWiFi.h" // Thêm: đóng gói JSON và gửi hai luồng qua MQTT.

// Thêm: điền tên và mật khẩu Wi-Fi. Để trống tên mạng khi chỉ cần xem Serial.
static const char WIFI_SSID[] = "quy123";
static const char WIFI_PASSWORD[] = "12345678";
static const char MQTT_HOST[] = "192.168.137.1"; // IPv4 LAN của máy chạy Mosquitto.
static const uint8_t LO_PLUS = 15;
static const uint8_t LO_MINUS = 16;

// Đặt thành 1 để xem từng mẫu trên Serial Plotter ở 115200 baud.
// Mặc định chỉ in thống kê mỗi 250 mẫu để tránh làm chậm vòng lấy mẫu.
#ifndef ECG_SERIAL_PLOTTER
#define ECG_SERIAL_PLOTTER 0
#endif

static void logEcg(const ECGSample &ecg)
{
#if ECG_SERIAL_PLOTTER
    if (Serial && Serial.availableForWrite() >= 48) {
        Serial.printf("raw:%u\tfiltered:%.2f\tLO+:%d\tLO-:%d\n",
                      (unsigned)ecg.raw, ecg.filtered, ecg.loPlus, ecg.loMinus);
    }
#else
    // Đếm riêng từng chân LO và hai biên ADC trước khi lọc.
    static unsigned samples, plus, minus, off, adcLow, adcHigh;
    ++samples;
    plus += ecg.loPlus;
    minus += ecg.loMinus;
    off += ecg.leadsOff;
    adcLow += ecg.raw == 0;
    adcHigh += ecg.raw == 4095;
    if (samples == ECG_SAMPLE_RATE_HZ) {
        if (Serial && Serial.availableForWrite() >= 64) {
            Serial.printf("[ECG] n=%u LO+=%u LO-=%u off=%u ADC0=%u ADC4095=%u\n",
                          samples, plus, minus, off, adcLow, adcHigh);
        }
        samples = plus = minus = off = adcLow = adcHigh = 0;
    }
#endif
}

// --- Khai báo biến lưu trạng thái cho BPM ---
float bpmMedBuf[3] = {0, 0, 0};
uint8_t bpmMedCount = 0;
float bpmAvgState   = 0.0;

// --- Khai báo biến lưu trạng thái cho SpO2 ---
float spo2MedBuf[3] = {0, 0, 0};
uint8_t spo2MedCount = 0;
float spo2AvgState   = 0.0;

// Thêm: chỉ đọc FIFO khi MAX30100 đã khởi tạo thành công.
static bool max30100Ready = false;
static PulseWatch pulse = {};
static uint32_t lastFifoPoll;

static void clearPulseReading()
{
    heartRate = spo2 = 0.0f;
    bpmMedCount = spo2MedCount = 0;
    bpmAvgState = spo2AvgState = 0.0f;
    lastBeatTime = 0;
    dynamicThreshold = NOISE_FLOOR;
    currentMin = 0;
    isBelowThreshold = false;
    irAC_Sum = redAC_Sum = irDC_Sum = redDC_Sum = 0;
    sampleCount = 0;
}

static void checkPulseTimeout()
{
    PulseState previous = pulse.state;
    PulseState state = pulse_poll(&pulse, millis());
    if (state == previous) return;
    clearPulseReading();
    if (state == PULSE_UNAVAILABLE) {
        isFingerPresent = false;
        fingerPlacedTime = 0;
    }
}

void setup()
{
  Serial.begin(115200);
    /*
     * ESP32-S3
     *
     * SDA = GPIO18
     * SCL = GPIO17
     */
    Wire.begin(18, 17);

    /*
     * Standard I2C speed
     */
    Wire.setClock(OLED_I2C_CLOCK_HZ);

    delay(1000);

    OLED_Begin(); // Thêm: OLED khởi động riêng trước khi kiểm tra MAX30100.

//    Serial.println();
//    Serial.println("==========================");
//    Serial.println("MAX30100 RAW TEST");
//    Serial.println("==========================");
    bpf_init(&ir_filter, 0.5f, 5.0f, 100.0f);
    bpf_init(&red_filter, 0.5f, 5.0f, 100.0f);
    /*
     * Check I2C device
     */
    max30100Ready = MAX30100_CheckDevice();
    if (!max30100Ready)
    {
        Serial.println("MAX30100 NOT FOUND!");

        // Thêm: vẫn chạy OLED và ECG khi thiếu MAX30100.
    }

    //Serial.println("MAX30100 detected.");

    /*
     * Initialize sensor
     */
    if (max30100Ready) {
        MAX30100_Init();
    }

//    Serial.println("MAX30100 initialized.");
//    Serial.println("IR,RED");

    if (!BackendWiFi_Begin(WIFI_SSID, WIFI_PASSWORD, MQTT_HOST)) {
        Serial.println("[WiFi] Kiem tra cau hinh WiFi va MQTT trong main.cpp");
    }
    // Đọc OUT và kiểm tra cả hai chân LO cùng nhịp 250 Hz trong ECG_Read().
    // ECG_Begin(4, LO_PLUS, LO_MINUS);
    windowReady = WindowTask_Begin();
    Serial.printf("[AI] %s mode=%s\n", windowReady ? "ready" : "allocation failed",
                  ECG_REPLAY_MODE ? "REPLAY" : "LIVE");
#if !ECG_REPLAY_MODE
    if (!ECG_Begin(4, LO_PLUS, LO_MINUS) || !WindowTask_StartAcquisition(windowReady)) {
        Serial.println("[ECG] Failed to start 250 Hz acquisition");
    }
#endif
}

void loop()
{
#if ECG_REPLAY_MODE
    BackendWiFi_Loop(nullptr);
    if (windowReady) WindowTask_Replay();
    delay(2);
    return;
#endif
    
    /*
     * Check how many samples
     * are waiting in FIFO.
     */
    // uint8_t count = max30100Ready ? MAX30100_GetFIFOCount() : 0;
    checkPulseTimeout();
    uint8_t count = 0;
    // Poll at most twice per nominal PPG sample, leaving time for ECG and MQTT.
    if (max30100Ready && millis() - lastFifoPoll >= 5U) {
        lastFifoPoll = millis();
        count = MAX30100_GetFIFOCount();
    }
    while (count > 0)
    {
        uint16_t ir;
        uint16_t red;

        if (MAX30100_ReadFIFO(ir, red))
        {
            float ir_filtered  = bpf_update(&ir_filter, ir);
            float red_filtered  = bpf_update(&red_filter, red);

            // UpdateSpO2Accumulator(ir, red, ir_filtered, red_filtered);
            checkPulseTimeout();
            pulse_sample(&pulse, millis(), ir >= 15000, false);
            if (ir < 15000) 
            {
                // 1. Chưa có ngón tay -> Reset toàn bộ trạng thái về ban đầu
                isFingerPresent = false;
                fingerPlacedTime = 0;
                // lastBeatTime = 0;
                // dynamicThreshold = NOISE_FLOOR;
                // isBelowThreshold = false;
                // currentMin = 0.0;
                // heartRate = 0.0;
                // spo2 = 0.0;
                // //filter
                // bpmMedCount  = 0;
                // bpmAvgState  = 0.0;
                // spo2MedCount = 0;
                // spo2AvgState = 0.0;
                clearPulseReading();
            } 
            else 
            {
                // 2. Phát hiện ngón tay vừa chạm vào
                if (!isFingerPresent) 
                {
                    isFingerPresent = true;
                    fingerPlacedTime = millis(); // Ghi lại mốc thời gian bắt đầu đặt tay
                }

                // 3. Chờ 1000ms (1 giây) cho bộ lọc thông cao ổn định hẳn rồi mới bắt đầu đếm nhịp
                if (millis() - fingerPlacedTime > 1000)
                {
                    // Hàm dò trả 0 giữa hai nhịp. OLED và MQTT dùng heartRate đã lọc gần nhất.
                    UpdateSpO2Accumulator(ir, red, ir_filtered, red_filtered);
                    const float newBpm = detectHeartRate(ir_filtered);
                    if (newBpm > 0)
                    {
                        spo2 = CaclSpO2();

                        // Bước 1: Lọc trung vị để loại bỏ cú nhảy số đột biến
                        float medBPM  = medianFilter(newBpm, bpmMedBuf, bpmMedCount);
                        float medSpO2 = medianFilter(spo2, spo2MedBuf, spo2MedCount);

                        // Bước 2: Lọc trung bình trượt để làm mượt con số cuối cùng
                        float finalBPM  = movingAverageFilter(medBPM, bpmAvgState, 0.3);
                        float finalSpO2 = movingAverageFilter(medSpO2, spo2AvgState, 0.3);

                        pulse_sample(&pulse, millis(), true, true);
                        heartRate = finalBPM;
                        spo2 = finalSpO2;

#if !ECG_SERIAL_PLOTTER
                        Serial.println(">bpm:");
                        Serial.println(finalBPM);
                        Serial.println(">SpO2:");
                        Serial.println(finalSpO2);
#endif
                    }
                }
            }
        }

        count--;
    }

    ECGSample ecg;
    // if (ECG_Read(&ecg))
    for (unsigned i = 0; i < 16 && WindowTask_TakeSample(&ecg); ++i)
    {
        // Không ép mẫu về 0 theo mức LO tức thời sau khi đã lọc.
        BackendWiFi_AddECG(&ecg);
        // if (windowReady) WindowTask_Push(&ecg);
        logEcg(ecg);
    }
    if (windowReady) WindowTask_LogStatus();


    // Thêm: loop() cần quay lại trước 4 ms để kịp lấy mẫu ECG ở 250 Hz.
    // delay(5);

    // // Thêm: module tự kiểm tra kết nối và chỉ gửi các chỉ số này mỗi 3 giây.
    // const Telemetry values = {heartRate, spo2, systolicBP, diastolicBP, bodyTemp};
    checkPulseTimeout();
    const Telemetry values = {heartRate, spo2, systolicBP, diastolicBP, bodyTemp, pulse.state};

    BackendWiFi_Loop(&values);

    if (millis() - lastOledUpdateMs > 1200) {
        lastOledUpdateMs = millis();
        // Thêm: true để chia khung hình OLED thành nhiều lần truyền I2C ngắn.
        updateOLED(heartRate, spo2, bodyTemp, systolicBP, diastolicBP, true);
    }
    flushOLEDChunk(); // Thêm: gửi tiếp một phần màn hình rồi quay lại đọc cảm biến.
}
