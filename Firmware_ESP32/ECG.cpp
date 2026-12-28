#include "ECG.h"

#include <Arduino.h>
#include <math.h>

static const double PI_VALUE = 3.14159265358979323846;
static const double BUTTERWORTH_Q = 0.70710678118654752440; // 1 / sqrt(2)
static const uint32_t SAMPLE_PERIOD_US = 1000000UL / ECG_SAMPLE_RATE_HZ; // 4000 µs

typedef enum {
    HIGH_PASS,
    LOW_PASS,
    NOTCH
} FilterType;

// Mỗi tầng IIR bậc 2 có bộ hệ số và hai biến trạng thái riêng.
typedef struct {
    double b0, b1, b2;
    double a1, a2;
    double z1, z2;
} Biquad;

static Biquad highPass;
static Biquad lowPass;
static Biquad notch;
static uint8_t ecgAdcPin;
static uint8_t ecgLoPlusPin;
static uint8_t ecgLoMinusPin;
// 10 mẫu ở 250 Hz tương đương khoảng 40 ms nếu mức LO giữ liên tục.
static const uint8_t LEAD_LIMIT = 10;
static uint8_t leadCount;
static bool leadsOff;
static bool started = false;
static bool firstSample = true;
static uint32_t lastScheduledUs;
static double adcOffset;

static Biquad makeBiquad(FilterType type, double frequencyHz, double q)
{
    // Chuyển tần số sang radian/mẫu để tính hệ số biquad số.
    const double omega = 2.0 * PI_VALUE * frequencyHz / ECG_SAMPLE_RATE_HZ;
    const double cosine = cos(omega);
    const double alpha = sin(omega) / (2.0 * q);
    const double a0 = 1.0 + alpha;

    Biquad filter = {};
    switch (type) {
        case HIGH_PASS:
            filter.b0 = (1.0 + cosine) / 2.0;
            filter.b1 = -(1.0 + cosine);
            break;

        case LOW_PASS:
            filter.b0 = (1.0 - cosine) / 2.0;
            filter.b1 = 1.0 - cosine;
            break;

        case NOTCH:
            filter.b0 = 1.0;
            filter.b1 = -2.0 * cosine;
            break;
    }

    // Chuẩn hóa theo a0 để mỗi lần lọc chỉ cần nhân và cộng.
    filter.b0 /= a0;
    filter.b1 /= a0;
    filter.b2 = filter.b0;
    filter.a1 = -2.0 * cosine / a0;
    filter.a2 = (1.0 - alpha) / a0;
    return filter;
}

static double filterSample(Biquad *filter, double input)
{
    // Direct Form II chuyển vị. z1 và z2 được giữ lại cho mẫu tiếp theo.
    const double output = filter->b0 * input + filter->z1;
    filter->z1 = filter->b1 * input - filter->a1 * output + filter->z2;
    filter->z2 = filter->b2 * input - filter->a2 * output;
    return output;
}

// Chỉ đổi trạng thái ở hai đầu bộ đếm. Một xung LO ngắn không cắt
// đường ECG về 0, và một lần LOW khi đang tuột dây chưa đủ để nối lại.
static void updateLeads(ECGSample *sample, bool missedSample)
{
    sample->loPlus = digitalRead(ecgLoPlusPin) == HIGH;
    sample->loMinus = digitalRead(ecgLoMinusPin) == HIGH;
    if (missedSample) {
        // Không cộng dồn bằng chứng từ hai đoạn lấy mẫu cách quãng.
        leadCount = leadsOff ? LEAD_LIMIT : 0;
    }
    if (sample->loPlus || sample->loMinus) {
        if (leadCount < LEAD_LIMIT) {
            ++leadCount;
        }
    } else if (leadCount > 0) {
        --leadCount;
    }
    if (leadCount == LEAD_LIMIT) {
        leadsOff = true;
    } else if (leadCount == 0) {
        leadsOff = false;
    }
    sample->leadsOff = leadsOff;
}

bool ECG_Begin(uint8_t adcPin, uint8_t loPlusPin, uint8_t loMinusPin)
{
    if (started) {
        return adcPin == ecgAdcPin && loPlusPin == ecgLoPlusPin && loMinusPin == ecgLoMinusPin;
    }
    if (digitalPinToAnalogChannel(adcPin) < 0) {
        return false;
    }

    // Tính hệ số một lần để loop() chỉ còn đọc ADC và lọc từng mẫu.
    highPass = makeBiquad(HIGH_PASS, 0.5, BUTTERWORTH_Q);
    lowPass = makeBiquad(LOW_PASS, 40.0, BUTTERWORTH_Q);
    notch = makeBiquad(NOTCH, 50.0, 30.0);
    ecgAdcPin = adcPin;
    ecgLoPlusPin = loPlusPin;
    ecgLoMinusPin = loMinusPin;
    pinMode(ecgLoPlusPin, INPUT_PULLDOWN);
    pinMode(ecgLoMinusPin, INPUT_PULLDOWN);
    lastScheduledUs = micros();
    started = true;
    return true;
}

static void readSample(ECGSample *sample, uint32_t nowUs, bool missedSample)
{
    static uint32_t nextIndex, previousReadUs;
    static bool hasRead;
    // Reserve at least one missing slot when the acquisition timer skipped.
    if (missedSample && hasRead) {
        const uint32_t periods = (nowUs - previousReadUs) / SAMPLE_PERIOD_US;
        nextIndex += periods > 1U ? periods - 1U : 1U;
    }
    sample->sampleIndex = nextIndex++;
    previousReadUs = nowUs;
    hasRead = true;
    sample->timestampUs = nowUs;
    sample->missedSample = missedSample;
    sample->raw = analogRead(ecgAdcPin);
    updateLeads(sample, missedSample);
    if (sample->leadsOff) {
        // Vẫn giữ raw cho chẩn đoán. Khi gắn lại, lấy mốc DC mới và xóa
        // trạng thái cũ của cả ba bộ lọc trước khi xử lý mẫu đầu tiên.
        firstSample = true;
        sample->filtered = 0.0f;
        // return true; // Previously returned directly from ECG_Read().
        return;
    }

    if (firstSample || missedSample) {
        // Lấy mẫu hiện tại làm mốc DC để giảm quá độ sau khi khởi động hoặc lỡ lịch.
        adcOffset = sample->raw;
        highPass.z1 = highPass.z2 = 0.0;
        lowPass.z1 = lowPass.z2 = 0.0;
        notch.z1 = notch.z2 = 0.0;
        firstSample = false;
    }

    // Thông cao 0,5 Hz → thông thấp 40 Hz → chặn điện lưới 50 Hz.
    const double withoutDrift = filterSample(&highPass, sample->raw - adcOffset);
    const double smoothed = filterSample(&lowPass, withoutDrift);
    sample->filtered = (float)filterSample(&notch, smoothed);
}

bool ECG_Read(ECGSample *sample)
{
    if (!started || sample == NULL) {
        return false;
    }

    const uint32_t nowUs = micros();
    // Phép trừ unsigned vẫn tính đúng thời gian đã qua khi micros() quay về 0.
    const uint32_t elapsedUs = nowUs - lastScheduledUs;
    if (elapsedUs < SAMPLE_PERIOD_US) {
        return false;
    }

    const bool missedSample = elapsedUs >= 2 * SAMPLE_PERIOD_US;
    // Giữ lịch cách nhau 4 ms. Nếu đã bỏ lỡ một mẫu, lấy lại mốc từ hiện tại.
    lastScheduledUs = missedSample ? nowUs : lastScheduledUs + SAMPLE_PERIOD_US;
    readSample(sample, nowUs, missedSample);
    return true;
}

bool ECG_ReadTimed(ECGSample *sample, bool missedTick)
{
    static bool hasPreviousSample;
    static uint32_t previousUs;
    if (!started || sample == NULL) {
        return false;
    }
    const uint32_t nowUs = micros();
    const bool missedSample = missedTick ||
        (hasPreviousSample && nowUs - previousUs >= 2 * SAMPLE_PERIOD_US);
    previousUs = nowUs;
    hasPreviousSample = true;
    readSample(sample, nowUs, missedSample);
    return true;
}
