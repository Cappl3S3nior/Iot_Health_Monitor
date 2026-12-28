#pragma once
#include "ECG.h"

// Default to isolated, prerecorded validation fixtures for the first bench test.
#ifndef ECG_REPLAY_MODE
#define ECG_REPLAY_MODE 1
#endif

#ifdef __cplusplus
extern "C" {
#endif
typedef struct {
    uint32_t boot_id;
    uint32_t buffer_samples, window_samples;
    uint32_t gaps, leads, adc_zero, adc_max, flat, invalid, busy, stream_drop;
    uint32_t rejected, queued, skipped;
    uint32_t clip_rejected;
    uint32_t completed, interrupted;
    bool acquiring, inference_enabled;
} ECGWindowStatus;

bool WindowTask_Begin(void);
bool WindowTask_StartAcquisition(bool enableInference);
bool WindowTask_TakeSample(ECGSample *sample);
void WindowTask_LogStatus(void);
void WindowTask_GetStatus(ECGWindowStatus *status);
void WindowTask_Push(const ECGSample *sample);
void WindowTask_Replay(void);
#ifdef __cplusplus
}
#endif
