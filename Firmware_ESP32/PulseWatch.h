#pragma once
#include <stdint.h>
#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    PULSE_UNAVAILABLE, PULSE_NO_CONTACT, PULSE_ACQUIRING, PULSE_VALID, PULSE_LOST
} PulseState;

typedef struct {
    uint32_t sample_ms, beat_ms, contact_ms;
    PulseState state;
} PulseWatch;

// Only a validated BPM refreshes beat_ms. Poll even when the FIFO is empty.
PulseState pulse_poll(PulseWatch *watch, uint32_t now);
void pulse_sample(PulseWatch *watch, uint32_t now, bool contact, bool valid_bpm);
const char *pulse_name(PulseState state);
bool pulse_due(uint32_t now, uint32_t sent, PulseState current, PulseState previous);

#ifdef __cplusplus
}
#endif
