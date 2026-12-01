#include "MAX30100.h"

// Bảng tra chuẩn trong thư viện Oxullo (tương ứng R từ 0.40 đến 1.66)
const uint8_t spO2LUT[43] = {
    100, 100, 100, 100, 99, 99, 99, 99, 99, 99, 
    98, 98, 98, 98, 98, 97, 97, 97, 97, 97, 
    96, 96, 96, 96, 95, 95, 95, 94, 94, 93, 
    93, 92, 92, 91, 90, 90, 89, 88, 87, 86, 
    85, 84, 83
};

// Các biến trạng thái lưu giữ qua các vòng lặp
float dynamicThreshold = NOISE_FLOOR; // Ngưỡng ban đầu (vì sóng của bạn đi xuống âm)
float currentMin = 0.0;
bool isBelowThreshold = false;
unsigned long lastBeatTime = 0;

//các biến phát hiện ngón tay đã đặt vào chưa
unsigned long fingerPlacedTime = 0;
bool isFingerPresent = false;

//Tính chu kỳ nhịp tim
float irAC_Sum = 0.0f;
float redAC_Sum = 0.0f;
float irDC_Sum = 0.0f;
float redDC_Sum = 0.0f;
int sampleCount = 0;

//Tính SpO2
float SpO2 = 0;

BandPassFilter ir_filter, red_filter;

void bpf_init(BandPassFilter* bpf, float f_low, float f_high, float sample_rate) {
    float dt = 1.0f / sample_rate;
    float rc_hp = 1.0f / (2.0f * M_PI * f_low);
    float rc_lp = 1.0f / (2.0f * M_PI * f_high);

    bpf->alpha_hp = rc_hp / (rc_hp + dt);
    bpf->alpha_lp = dt / (rc_lp + dt);
    bpf->prev_x = 0.0f;
    bpf->prev_hp = 0.0f;
    bpf->prev_lp = 0.0f;
}

float bpf_update(BandPassFilter* bpf, float x) {
    // 1. Lọc thông cao (loại bỏ tần số < f_low)
    float hp = bpf->alpha_hp * (bpf->prev_hp + x - bpf->prev_x);
    bpf->prev_x = x;
    bpf->prev_hp = hp;

    // 2. Lọc thông thấp (loại bỏ tần số > f_high)
    float lp = bpf->prev_lp + bpf->alpha_lp * (hp - bpf->prev_lp);
    bpf->prev_lp = lp;

    return lp;
}

void UpdateSpO2Accumulator(uint16_t ir_raw, uint16_t red_raw, float ir_filtered, float red_filtered)
{
    irAC_Sum += ir_filtered * ir_filtered;
    redAC_Sum += red_filtered * red_filtered;
    irDC_Sum += ir_raw;
    redDC_Sum += red_raw; 
    sampleCount++;
}

float CaclSpO2()
{
    if(sampleCount == 0 || redDC_Sum == 0 || irDC_Sum == 0) return 0;

    float ir_ac = sqrt(irAC_Sum / sampleCount);
    float red_ac = sqrt(redAC_Sum / sampleCount);
    float ir_dc = irDC_Sum / sampleCount;
    float red_dc = redDC_Sum / sampleCount;

    irAC_Sum = 0;
    redAC_Sum = 0;
    irDC_Sum = 0;
    redDC_Sum = 0;
    sampleCount = 0;

    if(ir_ac == 0) return 0;

    float R = (red_ac / red_dc) / (ir_ac / ir_dc);

    // Quy đổi R (từ 0.40 -> 1.66) sang chỉ số mảng (0 -> 42)
    int index = (int)((R - 0.40) / 0.03);
    if (index < 0) index = 0;
    if (index > 42) index = 42;
    uint8_t result_spo2 = spO2LUT[index];

    // float result_spo2  = -45.060 * R * R + 30.354 * R + 94.845;

    // if (result_spo2 > 100.0) result_spo2 = 100.0;
    // if (result_spo2 < 0.0)   result_spo2 = 0.0;
    
    return result_spo2;
}

// Gọi hàm này mỗi khi có 1 mẫu ir_filtered mới
// Trả về giá trị BPM (trả về 0 nếu chưa có nhịp mới)
float detectHeartRate(float ir_filtered) 
{
    unsigned long now = millis();
    float bpm = 0;

    // 1. BẮT BUỘC CÓ: Tự động kéo ngưỡng tiến dần về -45 nếu chưa thấy nhịp mới
    if (!isBelowThreshold && dynamicThreshold < NOISE_FLOOR) {
        dynamicThreshold *= DECAY_RATE;
        if (dynamicThreshold > NOISE_FLOOR) {
            dynamicThreshold = NOISE_FLOOR;
        }
    }

    // 1. Chỉ xét khi đã qua thời gian nghỉ 300ms (chống đếm đúp Dicrotic Notch)
    if (now - lastBeatTime > 300) 
    {
        
        // 2. Sóng đâm sâu qua ngưỡng động -> Bắt đầu theo dõi đáy
        if (ir_filtered < dynamicThreshold) 
        {
            isBelowThreshold = true;
            if (ir_filtered < currentMin) 
            {
                currentMin = ir_filtered; // Cập nhật điểm thấp nhất (đỉnh nhọn)
            }
        } 
        // 3. Sóng quay đầu vượt ngược lên trên ngưỡng -> Chốt Peak!
        else if (isBelowThreshold && ir_filtered > dynamicThreshold) 
        {
            isBelowThreshold = false;

            // Tính khoảng thời gian delta_t giữa 2 peak
            if (lastBeatTime != 0) 
            {
                unsigned long delta_t = now - lastBeatTime;
                // Chỉ nhận nhịp tim hợp lệ trong khoảng 40 - 200 BPM (300ms - 1500ms)
                if (delta_t >= 300 && delta_t <= 1500) 
                {
                    bpm = 60000.0 / delta_t;
                }
            }

            // Lưu thời điểm peak hiện tại
            lastBeatTime = now;

            // Cập nhật lại ngưỡng động bằng 55% độ sâu của đỉnh vừa tìm được
            // Dùng trung bình trượt để ngưỡng thay đổi mượt mà
            dynamicThreshold = 0.7 * dynamicThreshold + 0.3 * (currentMin * 0.55);
            
            // Reset biến tìm đáy cho chu kỳ tiếp theo
            currentMin = 0.0;
        }
    }

    return bpm;
}

/* =========================
 * I2C low-level functions
 * ========================= */

bool MAX30100_WriteReg(uint8_t reg, uint8_t value)
{
    Wire.beginTransmission(MAX30100_ADDR);

    Wire.write(reg);
    Wire.write(value);

    return Wire.endTransmission() == 0;
}


bool MAX30100_ReadReg(uint8_t reg, uint8_t &value)
{
    Wire.beginTransmission(MAX30100_ADDR);
    Wire.write(reg);

    if (Wire.endTransmission(false) != 0)
        return false;

    if (Wire.requestFrom(MAX30100_ADDR, (uint8_t)1) != 1)
        return false;

    value = Wire.read();

    return true;
}


bool MAX30100_ReadBytes(uint8_t reg, uint8_t *buffer, uint8_t length)
{
    Wire.beginTransmission(MAX30100_ADDR);
    Wire.write(reg);

    if (Wire.endTransmission(false) != 0)
        return false;

    uint8_t received = Wire.requestFrom(
        MAX30100_ADDR,
        length
    );

    if (received != length)
        return false;

    for (uint8_t i = 0; i < length; i++)
    {
        buffer[i] = Wire.read();
    }

    return true;
}


/* =========================
 * MAX30100 functions
 * ========================= */

bool MAX30100_CheckDevice()
{
    uint8_t partID;

    if (!MAX30100_ReadReg(REG_PART_ID, partID))
    {
        return false;
    }

    //Serial.print("MAX30100 PART ID = 0x");
    //Serial.println(partID, HEX);

    return partID == 0x11;
}


void MAX30100_Reset()
{
    /*
     * MODE_CONFIG:
     *
     * bit 6 = RESET
     */
    MAX30100_WriteReg(REG_MODE_CONFIG, 0x40);

    delay(10);
}


void MAX30100_ClearFIFO()
{
    MAX30100_WriteReg(REG_FIFO_WR_PTR,  0x00);
    MAX30100_WriteReg(REG_OVF_COUNTER,  0x00);
    MAX30100_WriteReg(REG_FIFO_RD_PTR,  0x00);
}


void MAX30100_Init()
{
    /*
     * Disable interrupts
     */
    MAX30100_WriteReg(REG_INT_ENABLE, 0x00);

    /*
     * Reset sensor
     */
    MAX30100_Reset();

    /*
     * Clear FIFO
     */
    MAX30100_ClearFIFO();

    /*
     * SPO2_CONFIG
     *
     * ADC range:
     * 0 = 2048 nA
     *
     * Sample rate:
     * 100 Hz
     *
     * Pulse width:
     * 1600 us
     *
     * 0x47:
     *
     * bit 6:4 = 100 Hz
     * bit 1:0 = 1600 us
     */
    MAX30100_WriteReg(
        REG_SPO2_CONFIG,
        0x47
    );

    /*
     * LED configuration
     *
     * IR current  = 11 mA
     * RED current = 11 mA
     *
     * Each LED current occupies 4 bits.
     */
    MAX30100_WriteReg(
        REG_LED_CONFIG,
        (LED_CURR_11MA << 4) | LED_CURR_11MA
    );

    /*
     * SpO2 mode
     */
    MAX30100_WriteReg(
        REG_MODE_CONFIG,
        MODE_SPO2
    );

    /*
     * Clear FIFO again after configuration
     */
    MAX30100_ClearFIFO();

    delay(10);
}


/* =========================
 * FIFO
 * ========================= */

uint8_t MAX30100_GetFIFOCount()
{
    uint8_t writePtr;
    uint8_t readPtr;

    if (!MAX30100_ReadReg(REG_FIFO_WR_PTR, writePtr))
        return 0;

    if (!MAX30100_ReadReg(REG_FIFO_RD_PTR, readPtr))
        return 0;

    return (writePtr - readPtr) & 0x0F;
}


bool MAX30100_ReadFIFO(uint16_t &ir, uint16_t &red)
{
    uint8_t data[4];

    if (!MAX30100_ReadBytes(
            REG_FIFO_DATA,
            data,
            4))
    {
        return false;
    }

    /*
     * FIFO data format:
     *
     * IR:
     * [15:8] [7:0]
     *
     * RED:
     * [15:8] [7:0]
     */

    ir =
        ((uint16_t)data[0] << 8) |
        data[1];

    red =
        ((uint16_t)data[2] << 8) |
        data[3];

    /*
     * MAX30100 ADC uses only 16 bits,
     * but effective value is determined
     * by ADC configuration.
     */
    ir &= 0xFFFF;
    red &= 0xFFFF;

    return true;
}

