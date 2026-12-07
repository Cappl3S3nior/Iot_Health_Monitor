from math import gcd

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view


def resample_ecg(signal, fs_in=360, fs_out=250):
    """Đổi tần số lấy mẫu của một kênh ECG bằng FIR polyphase."""
    x = np.asarray(signal, dtype=np.float64)
    if x.ndim != 1:
        raise ValueError("signal phải là mảng ECG một chiều")
    if fs_in <= 0 or fs_out <= 0:
        raise ValueError("Tần số lấy mẫu phải là số nguyên dương")

    divisor = gcd(fs_in, fs_out)
    up = fs_out // divisor
    down = fs_in // divisor
    if x.size == 0 or up == down:
        return x.copy()

    # Thiết kế FIR thông thấp. Sinc là đáp ứng xung lý tưởng;
    # cửa sổ Kaiser biến nó thành bộ lọc hữu hạn, đối xứng.
    max_rate = max(up, down)
    half_len = 10 * max_rate
    offsets = np.arange(-half_len, half_len + 1)
    h = np.sinc(offsets / max_rate) * np.kaiser(offsets.size, beta=5.0)
    h *= up / h.sum()

    # Đệm 0 ở biên. Tạo view để lấy các nhóm mẫu liền kề
    # trực tiếp từ tín hiệu gốc, không dựng tín hiệu chèn 0.
    max_taps = (h.size + up - 1) // up
    padded = np.pad(x, max_taps - 1, mode="constant")
    windows = sliding_window_view(padded, max_taps)

    output_size = (x.size * up + down - 1) // down
    y = np.empty(output_size, dtype=np.float64)

    # Hai mẫu đầu ra cách nhau 'up' vị trí dùng cùng một pha FIR.
    for first_output in range(min(up, output_size)):
        # + half_len bù trễ nhóm của FIR đối xứng để hai trục thời gian cùng gốc.
        base, phase = divmod(first_output * down + half_len, up)
        taps = h[phase::up]
        output = y[first_output::up]

        # Cùng pha, vị trí trên tín hiệu gốc tiến 'down' mẫu mỗi lượt.
        # Đảo taps vì tích chập ghép tap đầu với mẫu mới nhất.
        frames = windows[base::down][:output.size, -taps.size:]
        output[:] = np.einsum("ij,j->i", frames, taps[::-1])

    return y
