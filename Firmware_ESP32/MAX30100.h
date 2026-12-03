#include <Wire.h>
#include <math.h>
#include <stdint.h>

/* =========================
 * MAX30100 I2C
 * ========================= */
#define MAX30100_ADDR 0x57

/* Registers */
#define REG_INT_STATUS    0x00
#define REG_INT_ENABLE    0x01
#define REG_FIFO_WR_PTR   0x02
#define REG_OVF_COUNTER   0x03
#define REG_FIFO_RD_PTR   0x04
#define REG_FIFO_DATA     0x05
#define REG_MODE_CONFIG   0x06
#define REG_SPO2_CONFIG   0x07
#define REG_LED_CONFIG    0x09
#define REG_TEMP_INT      0x16
#define REG_TEMP_FRAC     0x17
#define REG_REV_ID        0xFE
#define REG_PART_ID       0xFF

/* Mode */
#define MODE_HR_ONLY      0x02
#define MODE_SPO2         0x03

/* Sample rate */
#define SPO2_SR_100HZ     0x00
#define SPO2_SR_50HZ      0x01
#define SPO2_SR_167HZ     0x02
#define SPO2_SR_200HZ     0x03
#define SPO2_SR_400HZ     0x04
#define SPO2_SR_600HZ     0x05
#define SPO2_SR_800HZ     0x06
#define SPO2_SR_1000HZ    0x07

/* LED pulse width */
#define LED_PW_1600US     0x03

/* LED current */
#define LED_CURR_11MA     0x04

#define NOISE_FLOOR  -75.0 // Hạ xuống -45 để bắt được cả lúc ngón tay hơi lỏng
#define DECAY_RATE   0.990 // Co ngưỡng nhanh (mất ~0.5s để thích nghi nếu sóng yếu đi)

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

// Các biến trạng thái lưu giữ qua các vòng lặp
extern float dynamicThreshold; // Ngưỡng ban đầu (vì sóng của bạn đi xuống âm)
extern float currentMin;
extern bool isBelowThreshold;
extern unsigned long lastBeatTime;

//các biến phát hiện ngón tay đã đặt vào chưa
extern unsigned long fingerPlacedTime;
extern bool isFingerPresent;

//Tính chu kỳ nhịp tim
extern float irAC_Sum;
extern float redAC_Sum;
extern float irDC_Sum;
extern float redDC_Sum;
extern int sampleCount;

//Tính SpO2
extern float SpO2;

/* =========================
 * Lọc thông dải
 * ========================= */
struct BandPassFilter {
    float alpha_hp;
    float alpha_lp;
    float prev_x;
    float prev_hp;
    float prev_lp;
};

extern BandPassFilter ir_filter, red_filter;

void bpf_init(BandPassFilter* bpf, float f_low, float f_high, float sample_rate);
float bpf_update(BandPassFilter* bpf, float x);
void UpdateSpO2Accumulator(uint16_t ir_raw, uint16_t red_raw, float ir_filtered, float red_filtered);
float CaclSpO2();
float detectHeartRate(float ir_filtered);

bool MAX30100_WriteReg(uint8_t reg, uint8_t value);
bool MAX30100_ReadReg(uint8_t reg, uint8_t &value);
bool MAX30100_ReadBytes(uint8_t reg, uint8_t *buffer, uint8_t length);
bool MAX30100_CheckDevice();
void MAX30100_Reset();
void MAX30100_ClearFIFO();
void MAX30100_Init();
uint8_t MAX30100_GetFIFOCount();
bool MAX30100_ReadFIFO(uint16_t &ir, uint16_t &red);