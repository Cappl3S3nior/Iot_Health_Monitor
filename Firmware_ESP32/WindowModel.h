#pragma once
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
#define ECG_WINDOW 2500
#define ECG_FEATURES 119
typedef struct {
    float af[5], ect[5];
    int count;
} ECGHistory;
typedef struct {
    float af, ect;
    int label, peaks;
} ECGDecision;

// One inference worker only. Shared scratch space avoids large task stacks.
// Returns number of peaks, or 0 for an invalid / unusable window.
int ecg_features(const float *samples, float *features);
int ecg_decide(ECGHistory *history, float af, float ect);
int ecg_infer(const float *samples, ECGHistory *history, ECGDecision *out);
#ifdef __cplusplus
}
#endif
