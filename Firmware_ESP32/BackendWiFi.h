#ifndef BACKEND_WIFI_H
#define BACKEND_WIFI_H

#include "ECG.h"
#include "WindowModel.h"
#include "PulseWatch.h"

#ifdef __cplusplus
extern "C" {
#endif

// Các giá trị hiện có trong main.cpp. Giá trị chưa đo được sẽ gửi dưới dạng null.
typedef struct {
    float heartRate;
    float spo2;
    float systolicBP;
    float diastolicBP;
    float bodyTemp;
    PulseState pulseState;
} Telemetry;

// Khởi động Wi-Fi một lần trong setup(). Dùng IP LAN của máy chạy Mosquitto.
bool BackendWiFi_Begin(const char *ssid, const char *password, const char *broker);

// Gọi mỗi vòng loop() để quản lý kết nối và gửi telemetry theo chu kỳ.
void BackendWiFi_Loop(const Telemetry *values);

// Gọi đúng một lần cho mỗi mẫu ECG mới đọc từ AD8232.
void BackendWiFi_AddECG(const ECGSample *sample);
void BackendWiFi_SendClipping(uint32_t session, uint32_t seq, int64_t endMs,
    // uint32_t dropped, const ECGClipReport *report);
    uint32_t dropped, const ECGClipReport *report, bool rejected);
bool BackendWiFi_SendWindow(uint32_t session, uint32_t seq, int64_t endMs,
    const float *signal, const ECGDecision *result, unsigned durationUs,
    // int fixture, bool matches);
    int fixture, bool matches, const ECGClipReport *clip);

#ifdef __cplusplus
}
#endif

#endif
