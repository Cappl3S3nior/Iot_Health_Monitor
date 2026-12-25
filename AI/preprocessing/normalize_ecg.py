"""Chuẩn hóa riêng từng cửa sổ, dùng chung khi train, đánh giá và suy luận."""

import numpy as np


def normalize_ecg(window, epsilon=1e-8):
    """Nhận (time,), (batch, time), (time, 1) hoặc (batch, time, 1)."""
    x = np.asarray(window, dtype=np.float64)
    if x.ndim not in (1, 2, 3) or (x.ndim == 3 and x.shape[-1] != 1):
        raise ValueError("Expected single-channel ECG")
    if not x.size or not np.isfinite(x).all() or not np.isfinite(epsilon) or epsilon <= 0:
        raise ValueError("Invalid ECG or epsilon")
    axis = -2 if x.ndim > 1 and x.shape[-1] == 1 else -1
    centered = x - x.mean(axis=axis, keepdims=True)
    scale = np.maximum(x.std(axis=axis, keepdims=True), epsilon)
    return (centered / scale).astype(np.float32)
