#pragma once
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
#define ECG_MAX_CLIP_RUN 8U
#define ECG_MAX_CLIPPED 87U
// A run starting at context index 299 may extend seven more samples,
// followed by two clean shoulder samples.
#define ECG_CLIP_LOOKAHEAD (ECG_MAX_CLIP_RUN + 1U)
int ecg_correct_prefix(float *signal, const uint16_t *raw, unsigned length);

// Returns -1 on rejection, otherwise number of estimated samples.
// Only the filtered inference copy is adjusted. Raw ADC is never changed.
int ecg_correct_clipping(float *signal, const uint16_t *raw, int cross_limit);
#ifdef __cplusplus
}
#endif
