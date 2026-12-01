#include <Arduino.h>
#include "OLED.h"
#include "MAX30100.h"
#include "Filter.h"

// --- Khai báo biến lưu trạng thái cho BPM ---
float bpmMedBuf[3] = {0, 0, 0};
uint8_t bpmMedCount = 0;
float bpmAvgState   = 0.0;

// --- Khai báo biến lưu trạng thái cho SpO2 ---
float spo2MedBuf[3] = {0, 0, 0};
uint8_t spo2MedCount = 0;
float spo2AvgState   = 0.0;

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
    Wire.setClock(100000);

    delay(1000);

//    Serial.println();
//    Serial.println("==========================");
//    Serial.println("MAX30100 RAW TEST");
//    Serial.println("==========================");
    bpf_init(&ir_filter, 0.5f, 5.0f, 100.0f);
    bpf_init(&red_filter, 0.5f, 5.0f, 100.0f);
    /*
     * Check I2C device
     */
    if (!MAX30100_CheckDevice())
    {
        Serial.println("MAX30100 NOT FOUND!");

        while (1)
        {
            delay(1000);
        }
    }

    //Serial.println("MAX30100 detected.");

    /*
     * Initialize sensor
     */
    MAX30100_Init();

//    Serial.println("MAX30100 initialized.");
//    Serial.println("IR,RED");

    // OLED 128x64
    if(!display.begin(
        SSD1306_SWITCHCAPVCC,
        0x3C))
    {
        while(1);
    }
}

void loop()
{
  
    /*
     * Check how many samples
     * are waiting in FIFO.
     */
    uint8_t count = MAX30100_GetFIFOCount();
    while (count > 0)
    {
        uint16_t ir;
        uint16_t red;

        if (MAX30100_ReadFIFO(ir, red))
        {
            float ir_filtered  = bpf_update(&ir_filter, ir);
            float red_filtered  = bpf_update(&red_filter, red);

            UpdateSpO2Accumulator(ir, red, ir_filtered, red_filtered);
            if (ir < 15000) 
            {
                // 1. Chưa có ngón tay -> Reset toàn bộ trạng thái về ban đầu
                isFingerPresent = false;
                fingerPlacedTime = 0;
                lastBeatTime = 0;
                dynamicThreshold = NOISE_FLOOR;
                isBelowThreshold = false;
                currentMin = 0.0;
                heartRate = 0.0;
                spo2 = 0.0;
                //filter
                bpmMedCount  = 0;
                bpmAvgState  = 0.0;
                spo2MedCount = 0;
                spo2AvgState = 0.0;
                // (Có thể in ra màn hình: "Vui long dat ngon tay vao...")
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
                    heartRate = detectHeartRate(ir_filtered);
                    if(heartRate > 0)
                    {
                        spo2 = CaclSpO2();

                        // Bước 1: Lọc trung vị để loại bỏ cú nhảy số đột biến
                        float medBPM  = medianFilter(heartRate, bpmMedBuf, bpmMedCount);
                        float medSpO2 = medianFilter(spo2, spo2MedBuf, spo2MedCount);

                        // Bước 2: Lọc trung bình trượt để làm mượt con số cuối cùng
                        float finalBPM  = movingAverageFilter(medBPM, bpmAvgState, 0.3);
                        float finalSpO2 = movingAverageFilter(medSpO2, spo2AvgState, 0.3);

                        heartRate = finalBPM;
                        spo2 = finalSpO2;

                        Serial.println(">bpm:");
                        Serial.println(finalBPM);
                        Serial.println(">SpO2:");
                        Serial.println(finalSpO2);
                    }
                }
            }
        }

        count--;
    }

    delay(5);

    if (millis() - lastOledUpdateMs > 1200) {
        lastOledUpdateMs = millis();
        updateOLED(heartRate, spo2, bodyTemp, systolicBP, diastolicBP);
    }
}