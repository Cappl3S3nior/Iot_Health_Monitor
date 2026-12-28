#include "PulseWatch.h"

PulseState pulse_poll(PulseWatch *w, uint32_t now)
{
    if (now - w->sample_ms >= 500U)
        w->state = PULSE_UNAVAILABLE;
    else if ((w->state == PULSE_VALID && now - w->beat_ms >= 2500U) ||
             (w->state == PULSE_ACQUIRING && now - w->contact_ms >= 5000U))
        w->state = PULSE_LOST;
    return w->state;
}

void pulse_sample(PulseWatch *w, uint32_t now, bool contact, bool valid_bpm)
{
    pulse_poll(w, now);
    w->sample_ms = now;
    if (!contact) {
        w->state = PULSE_NO_CONTACT;
    } else if (valid_bpm) {
        w->beat_ms = now;
        w->state = PULSE_VALID;
    } else if (w->state == PULSE_NO_CONTACT || w->state == PULSE_UNAVAILABLE) {
        w->contact_ms = now;
        w->state = PULSE_ACQUIRING;
    }
}

const char *pulse_name(PulseState state)
{
    switch (state) {
        case PULSE_NO_CONTACT: return "no_contact";
        case PULSE_ACQUIRING: return "acquiring";
        case PULSE_VALID: return "valid";
        case PULSE_LOST: return "lost";
        default: return "unavailable";
    }
}

bool pulse_due(uint32_t now, uint32_t sent, PulseState current, PulseState previous)
{
    // Send transitions promptly without flooding MQTT on intermittent contact.
    return now - sent >= (current == previous ? 1000U : 150U);
}
