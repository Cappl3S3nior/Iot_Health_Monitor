"""Biến đổi online chỉ áp dụng cho batch train."""

import json

import numpy as np

from AI.preprocessing.filter_ecg import filter_ecg
from AI.preprocessing.normalize_ecg import normalize_ecg
from AI.scripts import build_dataset as b


def shift_context(windows, rows, annotation, fs):
    """Lưu 100 ms hai bên cửa sổ nếu dịch vẫn giữ nhãn và số beat từng loại.

    Chỉ lấy từ cửa sổ sát bên đã qua quality_mask, cùng record và cùng cơn.
    Độ dịch 100 ms tương ứng chính xác 36 mẫu gốc MITDB hoặc 25 mẫu AFDB.
    """
    lookup = {r["start_sec"]: i for i, r in enumerate(rows)}
    for row in rows:
        row["context"] = {}
        for direction in (-1, 1):
            j = lookup.get(row["start_sec"] + direction * b.WINDOW_SECONDS)
            if j is None or rows[j]["episode"] != row["episode"]:
                continue
            start = row["start_sec"] * fs + direction * (fs // 10)
            stop = start + fs * b.WINDOW_SECONDS
            lo, hi = np.searchsorted(annotation.sample, [start, stop])
            symbols = list(annotation.symbol[lo:hi])
            label, _ = b.label_window(row["dataset"], row["rhythm"], symbols)
            if label != row["label"]:
                continue
            if row["dataset"] == "mitdb":
                old = json.loads(row["annotations"])
                if any(symbols.count(k) != old.get(k, 0) for k in b.PREMATURE_BEATS):
                    continue
            edge = windows[j, -25:] if direction < 0 else windows[j, :25]
            row["context"][direction] = edge.copy()


def augment_ecg(batch, rows, rng, *, p_shift=0.1, p_gain=0.3, p_noise=0.3):
    """Dịch trước Z-score, sau đó scale và thêm nhiễu đã lọc ở SNR 30–40 dB."""
    x = np.array(batch, copy=True, dtype=np.float32)
    if x.shape != (len(rows), b.WINDOW_SAMPLES, 1):
        raise ValueError("Expected (batch, 2500, 1)")
    if any(not 0 <= p <= 1 for p in (p_shift, p_gain, p_noise)):
        raise ValueError("Invalid probability")
    for i, row in enumerate(rows):
        if row["part"] != "train":
            raise ValueError("Augmentation is restricted to training")
        if rng.random() < p_shift:
            direction = rng.choice([-1, 1])
            edge = row["context"].get(direction)
            if edge is not None:
                if direction < 0:
                    x[i] = np.concatenate((edge, x[i, :-25]))
                else:
                    x[i] = np.concatenate((x[i, 25:], edge))

    x = normalize_ecg(x)
    for signal in x[:, :, 0]:
        if rng.random() < p_gain:
            signal *= rng.uniform(0.95, 1.05)
        if rng.random() < p_noise:
            # Bỏ 3 giây đầu để giảm ảnh hưởng trạng thái khởi tạo bộ lọc.
            noise = filter_ecg(rng.standard_normal(signal.size + 750), enable_notch=False)[750:]
            noise -= noise.mean()
            ratio = 10 ** (-rng.uniform(30, 40) / 20)
            signal += noise * (ratio * signal.std() / max(noise.std(), 1e-8))
    return x
