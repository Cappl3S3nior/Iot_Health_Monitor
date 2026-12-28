#pragma once
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
extern const char ecg_model_id[];
// extern const float ecg_weights[7274];
extern const float ecg_weights[7775];
extern const int ecg_expected[3];
extern const int16_t ecg_replay[3][2500];
extern const float ecg_reference[3][2];
#ifdef __cplusplus
}
#endif
