#pragma once
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
#define ECG_WINDOW 2500
// #define ECG_FEATURES 119
#define ECG_FEATURES 129  // 127 rhythm inputs + two mixing coefficients
#define ECG_HISTORY 12
#define ECG_CONTEXT 300  // 1.2 s at 250 Hz, borrowed only from adjacent samples
typedef struct {
    // float af[5], ect[5];
    float af[ECG_HISTORY], ect[ECG_HISTORY];
    int count;
    int used; // Number since the last transition, bounded by count.
} ECGHistory;
typedef struct {
    float af, ect;
    int label, peaks;
} ECGDecision;

// Diagnostic blocks are independent of the validated input to ecg_infer.
// All lengths and distances are in samples, including the edges of the block.
#define ECG_CLIP_RADIUS 10
typedef struct {
    unsigned adc_zero, adc_max, runs, singletons, longest_run, longest_clean;
    unsigned prefix, suffix, r_peaks, r_near_clip, clipped_near_r;
} ECGClipReport;

// One inference worker only. Shared scratch space avoids large task stacks.
void ecg_analyze_clipping(const float *samples, const uint16_t *raw, ECGClipReport *report);
// Returns number of peaks, or 0 for an invalid / unusable window.
int ecg_features(const float *samples, float *features);
// Each optional side has ECG_CONTEXT samples. Only central peaks are reported.
int ecg_features_context(const float *samples, const float *left, const float *right,
                         float *features, int *positions);
int ecg_infer_context(const float *samples, const float *left, const float *right,
                      ECGHistory *history, ECGDecision *out);
void ecg_analyze_context(const float *samples, const float *left, const float *right,
                         const uint16_t *raw, ECGClipReport *report);
int ecg_decide(ECGHistory *history, float af, float ect);
int ecg_infer(const float *samples, ECGHistory *history, ECGDecision *out);
#ifdef __cplusplus
}
#endif
