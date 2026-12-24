#include "Filter.h"

float medBuffer[3] = {0, 0, 0}; // Mảng 3 phần tử cho lọc trung vị
uint8_t medIndex   = 0;
static uint8_t sampleCount = 0; // Giới hạn trong file này để tránh trùng tên với MAX30100.
float smoothValue  = 0.0;       // Giá trị sau lọc trung bình trượt
float alpha        = 0.3;       // Trọng số mẫu mới (0.3 = mượt chuẩn)
float median;

// Hàm reset toàn bộ về 0 (gọi khi người dùng rút ngón tay ra)
void filterReset() 
{
    medBuffer[0] = medBuffer[1] = medBuffer[2] = 0;
    medIndex = 0;
    sampleCount = 0;
    smoothValue = 0.0;
}

float medianFilter(float newVal, float buf[3], uint8_t &count) 
{
    // Dịch chuyển mảng và chèn mẫu mới vào vị trí cuối
    buf[0] = buf[1];
    buf[1] = buf[2];
    buf[2] = newVal;

    if (count < 3) {
        count++;
        return newVal; // Chưa đủ 3 mẫu đầu tiên thì trả thẳng giá trị mới
    }

    // Tìm số nằm giữa trong 3 số buf[0], buf[1], buf[2]
    float a = buf[0], b = buf[1], c = buf[2];
    if ((a <= b && b <= c) || (c <= b && b <= a)) return b;
    if ((b <= a && a <= c) || (c <= a && a <= b)) return a;
    return c;
}

// Giá trị mặc định alpha = 0.3 đã khai báo trong Filter.h.
float movingAverageFilter(float newVal, float &prevAvg, float alpha)
{
    if (prevAvg == 0.0) {
        prevAvg = newVal; // Nhịp đầu tiên gán thẳng để không phải bò từ 0 lên
    } else {
        prevAvg = (1.0 - alpha) * prevAvg + alpha * newVal;
    }
    return prevAvg;
}
