#ifndef ECG_H
#define ECG_H

#include <stdbool.h>
#include <stdint.h>

#define ECG_SAMPLE_RATE_HZ 250U

typedef struct {
    uint32_t timestampUs; // Thời điểm đọc ADC theo micros().
    bool missedSample;    // Không ghép AI qua lần bộ lọc phải khởi động lại.
    uint16_t raw;         // Mã ADC đọc trực tiếp từ chân OUT của AD8232.
    float filtered;       // Mẫu sau ba tầng lọc, tính theo đơn vị mã ADC.
    bool loPlus;          // Mức tức thời trên LO+ để kiểm tra tiếp xúc điện cực.
    bool loMinus;         // Mức tức thời trên LO-.
    bool leadsOff;        // Trạng thái mất điện cực sau khi loại xung ngắn.
    uint32_t sampleIndex; // Assigned before the network queue.
} ECGSample;

#ifdef __cplusplus
extern "C" {
#endif

// Nối lần lượt OUT, LO+ và LO- của AD8232 vào ba GPIO này.
bool ECG_Begin(uint8_t adcPin, uint8_t loPlusPin, uint8_t loMinusPin);

// Gọi liên tục trong loop(). Đủ 4 ms thì đọc ADC, lọc và trả true.
// Chưa tới giờ lấy mẫu thì trả false ngay để loop() tiếp tục chạy.
bool ECG_Read(ECGSample *sample);
// Timer 250 Hz schedules this call. missedTick reports pending timer notifications.
bool ECG_ReadTimed(ECGSample *sample, bool missedTick);

#ifdef __cplusplus
}
#endif

#endif
