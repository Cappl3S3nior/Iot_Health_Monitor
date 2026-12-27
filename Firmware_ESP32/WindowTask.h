#pragma once
#include "ECG.h"

// Default to isolated, prerecorded validation fixtures for the first bench test.
#ifndef ECG_REPLAY_MODE
#define ECG_REPLAY_MODE 1
#endif

#ifdef __cplusplus
extern "C" {
#endif
bool WindowTask_Begin(void);
bool WindowTask_StartAcquisition(bool enableInference);
bool WindowTask_TakeSample(ECGSample *sample);
void WindowTask_LogStatus(void);
void WindowTask_Push(const ECGSample *sample);
void WindowTask_Replay(void);
#ifdef __cplusplus
}
#endif
