"""Experimental 12-bit high-rail correction for the inference copy only."""
import numpy as np
from scipy.signal import sosfilt
from AI.preprocessing.filter_ecg import _BAND_SOS

MAX_RUN = 8
MAX_CLIPPED = 87
# ECG.cpp uses the RBJ notch, with alpha=sin(2*pi*50/250)/(2*30).
_a = np.sin(0.4 * np.pi) / 60
_b = -2 * np.cos(0.4 * np.pi)
LIVE_SOS = np.vstack((_BAND_SOS, np.array([1, _b, 1, 1 + _a, _b, 1 - _a]) / (1 + _a)))


def estimate_adc(raw, *, cross_limit=False):
    """Return (estimated ADC, number changed), or (None, 0) on rejection.

    Caller must also break history at gaps or lead loss. Never join across
    windows to fit a curve. A short plateau without two clean, rising/falling
    shoulders is left alone. An over-range value is an estimate, not an ADC read.
    """
    raw = np.asarray(raw)
    if raw.shape != (2500,) or not np.issubdtype(raw.dtype, np.integer):
        raise ValueError("Expected 2500 integer ADC codes")
    if cross_limit or np.any((raw <= 0) | (raw > 4095)):
        return None, 0
    rail = raw == 4095
    if rail.sum() > MAX_CLIPPED:
        return None, 0
    edges = np.flatnonzero(np.diff(rail.astype(int), prepend=0, append=0))
    result = raw.astype(float)
    changed = 0
    for i, j in edges.reshape(-1, 2):
        if j - i > MAX_RUN:
            return None, 0
        if i < 2 or j + 1 >= len(raw):
            continue
        a, b = float(raw[i - 1]), float(raw[j])
        up, down = a - float(raw[i - 2]), b - float(raw[j + 1])
        if min(up, down) <= 0:
            continue
        # Quadratic through both shoulders. Average the curvature inferred
        # from their slopes. Bound the extrapolation to 1/8 of full scale.
        width = j - i + 1
        t = np.arange(1, width)
        curve = a + (b - a) * t / width + (up + down) * t * (width - t) / (2 * (width + 1))
        result[i:j] = np.clip(curve, 4095, 4095 + 512)
        changed += int(np.sum(result[i:j] > 4095))
    return result, changed


def correct_filtered(raw, filtered, *, cross_limit=False):
    """Apply the filtered ADC difference, leaving the acquisition IIR untouched."""
    estimate, changed = estimate_adc(raw, cross_limit=cross_limit)
    filtered = np.asarray(filtered, dtype=np.float32)
    if estimate is None or filtered.shape != (2500,) or not np.isfinite(filtered).all():
        return None, 0
    return (filtered + sosfilt(LIVE_SOS, estimate - raw)).astype(np.float32), changed
