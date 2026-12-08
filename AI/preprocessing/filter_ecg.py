"""Bộ lọc ECG một chiều để chuẩn bị đầu vào cho model ở 250 Hz."""

import numpy as np
from scipy.signal import butter, iirnotch, sosfilt, tf2sos


SAMPLE_RATE_HZ = 250
HIGHPASS_HZ = 0.5
LOWPASS_HZ = 40.0
NOTCH_HZ = 50.0
NOTCH_Q = 30.0
BUTTERWORTH_ORDER = 2

# Mỗi hàng SOS là một biquad. Thứ tự chạy là thông cao, thông thấp, notch.
_HIGHPASS_SOS = butter(
    BUTTERWORTH_ORDER, HIGHPASS_HZ, btype="highpass", fs=SAMPLE_RATE_HZ, output="sos"
)
_LOWPASS_SOS = butter(
    BUTTERWORTH_ORDER, LOWPASS_HZ, btype="lowpass", fs=SAMPLE_RATE_HZ, output="sos"
)
_NOTCH_SOS = tf2sos(*iirnotch(NOTCH_HZ, NOTCH_Q, fs=SAMPLE_RATE_HZ))

_BAND_SOS = np.vstack((_HIGHPASS_SOS, _LOWPASS_SOS))
_BAND_AND_NOTCH_SOS = np.vstack((_BAND_SOS, _NOTCH_SOS))


def filter_ecg(signal, fs=SAMPLE_RATE_HZ, *, enable_notch=True):
    """Lọc một kênh ECG liên tục. Gọi một lần cho mỗi record trước khi cắt cửa sổ.

    Đầu vào phải ở 250 Hz. Đặt enable_notch=False để chỉ chạy thông cao và
    thông thấp. Trạng thái lọc bắt đầu từ 0 ở đầu mỗi lần gọi.
    """
    if fs != SAMPLE_RATE_HZ:
        raise ValueError(f"ECG phải ở {SAMPLE_RATE_HZ} Hz trước khi lọc, nhận được {fs} Hz")

    samples = np.asarray(signal, dtype=np.float64)
    if samples.ndim != 1:
        raise ValueError("signal phải là mảng ECG một chiều")
    if not np.isfinite(samples).all():
        raise ValueError("signal chứa NaN hoặc giá trị vô hạn")
    if samples.size == 0:
        return samples.copy()

    sections = _BAND_AND_NOTCH_SOS if enable_notch else _BAND_SOS
    # Lọc một chiều và giữ trạng thái xuyên suốt record trong lần gọi này.
    return sosfilt(sections, samples)
