"""So sánh ECG trước và sau resample trên MIT-BIH record 100.

Chạy từ thư mục gốc: python -m AI.tests.test_resample_ecg [--plot]
"""

import argparse
from math import gcd
from pathlib import Path
import sys
import unittest

import numpy as np
from scipy.integrate import trapezoid
from scipy.interpolate import CubicSpline
from scipy.signal import resample_poly, welch
import wfdb

from AI.preprocessing.resample import resample_ecg


RECORD_PATH = Path(__file__).resolve().parents[1] / "dataset" / "mitdb" / "100"
FS_BEFORE, FS_AFTER = 360, 250
CLIP_SECONDS = 10
QRS_SEARCH_SECONDS = 0.060
MORPHOLOGY_SECONDS = 0.150
BAND_HZ = (0.5, 40.0)

# Ngưỡng kiểm tra thử cho record 100, có thể hiệu chỉnh trên nhiều record hơn.
QRS_P95_LIMIT_MS = 4.0
MORPHOLOGY_NRMSE_LIMIT = 0.05
PEAK_CHANGE_LIMIT = 0.05
BAND_POWER_LIMIT_DB = 0.5
BAND_PSD_CHANGE_LIMIT = 0.10


def qrs_extremum(signal, fs, annotation_time, polarity=None):
    """Tìm cực trị quanh annotation, có thể giới hạn cùng dấu với đỉnh gốc."""
    start = max(0, int(np.ceil((annotation_time - QRS_SEARCH_SECONDS) * fs)))
    end = min(signal.size, int(np.floor((annotation_time + QRS_SEARCH_SECONDS) * fs)) + 1)
    segment = signal[start:end]
    if polarity is None:
        offset = np.argmax(np.abs(segment))
        polarity = 1 if segment[offset] >= 0 else -1
    else:
        offset = np.argmax(polarity * segment)
    return (start + offset) / fs, polarity


class ResampleEcgTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        record = wfdb.read_record(str(RECORD_PATH))
        if record.fs != FS_BEFORE:
            raise ValueError(f"Record 100 phải ở {FS_BEFORE} Hz, nhận được {record.fs} Hz")
        annotation = wfdb.read_annotations(str(RECORD_PATH), annotator="atr")
        cls.before = record.p_signal[:, 0]
        cls.after = resample_ecg(cls.before, FS_BEFORE, FS_AFTER)
        cls.beats = {
            symbol: annotation.sample[np.asarray(annotation.symbol) == symbol]
            for symbol in ("N", "A", "V")
        }

        # Chọn một nhịp mỗi loại, ở đủ xa biên để lấy cửa sổ 10 giây.
        # Chọn mốc đầu cửa sổ trên lưới chung 0,1 s của 360 Hz và 250 Hz.
        cls.examples = {}
        ticks_per_second = gcd(FS_BEFORE, FS_AFTER)
        for symbol, samples in cls.beats.items():
            # Đặt ví dụ N ở xa ví dụ A đầu bản ghi để quan sát ba đoạn riêng.
            min_time = 20 if symbol == "N" else CLIP_SECONDS / 2 + 1 / ticks_per_second
            eligible = samples[(samples / FS_BEFORE >= min_time) & (
                samples / FS_BEFORE < cls.before.size / FS_BEFORE - CLIP_SECONDS / 2
            )]
            if eligible.size == 0:
                raise ValueError(f"Không tìm được ví dụ {symbol} với cửa sổ đủ 10 giây")
            event_time = eligible[0] / FS_BEFORE
            start_tick = int((event_time - CLIP_SECONDS / 2) * ticks_per_second)
            series = []
            for signal, fs in ((cls.before, FS_BEFORE), (cls.after, FS_AFTER)):
                start = start_tick * (fs // ticks_per_second)
                end = start + CLIP_SECONDS * fs
                series.append((np.arange(start, end) / fs - event_time, signal[start:end], fs))
            cls.examples[symbol] = series

    def test_1_reference(self):
        """So cả bản ghi với một phép resample độc lập ở cùng cấu hình."""
        reference = resample_poly(
            self.before, 25, 36, window=("kaiser", 5.0), padtype="constant"
        )
        expected_size = (self.before.size * 25 + 35) // 36
        self.assertEqual(self.after.size, expected_size)
        self.assertTrue(np.isfinite(self.after).all())
        np.testing.assert_allclose(self.after, reference, rtol=1e-12, atol=1e-12)
        print(f"\n  {self.before.size} -> {self.after.size} mẫu | "
              f"Sai số lớn nhất: {np.max(np.abs(self.after - reference)):.3g} mV")

    def test_2_timing(self):
        """Kiểm tra riêng thời điểm annotation và vị trí đỉnh QRS trên waveform."""
        print()
        for symbol, samples in self.beats.items():
            with self.subTest(symbol=symbol):
                times = samples / FS_BEFORE
                mapped = (samples * 25 + 18) // 36
                annotation_error = 1000 * np.max(np.abs(mapped / FS_AFTER - times))
                shifts_ms = []
                for time in times:
                    before_peak, polarity = qrs_extremum(self.before, FS_BEFORE, time)
                    # Hai cực trị trái dấu có thể gần bằng nhau. Bám cùng dấu
                    # để khỏi nhầm việc đổi đỉnh được chọn với dịch thời gian.
                    after_peak, _ = qrs_extremum(self.after, FS_AFTER, time, polarity)
                    shifts_ms.append(1000 * (after_peak - before_peak))
                shifts = np.asarray(shifts_ms)
                p95 = np.percentile(np.abs(shifts), 95)
                print(f"  {symbol} ({times.size} nhịp) | annotation max {annotation_error:.3f} ms | "
                      f"QRS trung vị có dấu {np.median(shifts):+.3f} ms | "
                      f"P95 tuyệt đối {p95:.3f} ms | max {np.max(np.abs(shifts)):.3f} ms")
                self.assertLessEqual(annotation_error, 2.0 + 1e-8)
                self.assertLessEqual(p95, QRS_P95_LIMIT_MS)

    def test_3_morphology(self):
        """So waveform gốc với waveform sau resample tại cùng các mốc thời gian."""
        print()
        for symbol, ((before_time, before, _), (after_time, after, _)) in self.examples.items():
            with self.subTest(symbol=symbol):
                qrs = np.abs(before_time) <= MORPHOLOGY_SECONDS
                original = before[qrs]
                # Nội suy chỉ để so sánh tại đúng timestamp gốc.
                # Đây vẫn là tín hiệu đã resample, không dịch hoặc chuẩn hóa nó để khớp.
                reconstructed = CubicSpline(after_time, after)(before_time[qrs])
                baseline = np.median(original)
                nrmse = np.linalg.norm(reconstructed - original) / np.linalg.norm(original - baseline)
                original_peak = np.max(np.abs(original - baseline))
                new_peak = np.max(np.abs(reconstructed - baseline))
                peak_difference = abs(new_peak / original_peak - 1)
                print(f"  {symbol} | NRMSE {nrmse:.2%} | đổi biên độ đỉnh {peak_difference:.2%}")
                self.assertLessEqual(nrmse, MORPHOLOGY_NRMSE_LIMIT)
                self.assertLessEqual(peak_difference, PEAK_CHANGE_LIMIT)

    def test_4_spectrum(self):
        """So công suất và hình dạng phổ trong dải đánh giá 0,5–40 Hz."""
        print()
        for symbol, ((_, before, fs_before), (_, after, fs_after)) in self.examples.items():
            with self.subTest(symbol=symbol):
                # Đoạn Welch dài 2 giây ở cả hai bản cho cùng lưới tần số 0,5 Hz.
                f_before, psd_before = welch(before, fs_before, nperseg=2 * fs_before)
                f_after, psd_after = welch(after, fs_after, nperseg=2 * fs_after)
                keep_before = (BAND_HZ[0] <= f_before) & (f_before <= BAND_HZ[1])
                keep_after = (BAND_HZ[0] <= f_after) & (f_after <= BAND_HZ[1])
                band_f = f_before[keep_before]
                np.testing.assert_array_equal(band_f, f_after[keep_after])
                band_before, band_after = psd_before[keep_before], psd_after[keep_after]
                before_power = trapezoid(band_before, band_f)
                after_power = trapezoid(band_after, band_f)
                power_delta = 10 * np.log10(after_power / before_power)
                psd_difference = trapezoid(np.abs(band_after - band_before), band_f) / before_power
                print(f"  {symbol} | đổi công suất {power_delta:+.3f} dB | "
                      f"chênh lệch phổ {psd_difference:.2%}")
                self.assertLessEqual(abs(power_delta), BAND_POWER_LIMIT_DB)
                self.assertLessEqual(psd_difference, BAND_PSD_CHANGE_LIMIT)


def show_comparisons(examples):
    from matplotlib import pyplot as plt

    figure, axes = plt.subplots(3, 2, figsize=(11, 8), layout="constrained")
    figure.suptitle("MIT-BIH 100 · kênh 0 · 360 Hz → 250 Hz")
    for (symbol, signals), (waveform, spectrum) in zip(examples.items(), axes):
        for (time, signal, fs), style in zip(signals, ("-", "--")):
            near_beat = np.abs(time) <= 0.25
            waveform.plot(1000 * time[near_beat], signal[near_beat], style, label=f"{fs} Hz")
            frequency, density = welch(signal, fs, nperseg=2 * fs)
            spectrum.semilogy(frequency, density, style, label=f"{fs} Hz")
        waveform.axvline(0, color="gray", linewidth=0.8)
        waveform.set(title=f"Nhịp {symbol}", xlabel="Thời gian so với annotation (ms)", ylabel="mV")
        spectrum.axvspan(*BAND_HZ, color="gray", alpha=0.15)
        spectrum.set(title=f"Phổ đoạn 10 giây chứa nhịp {symbol}", xlim=(0, 180),
                     xlabel="Hz", ylabel="mV²/Hz")
        waveform.legend()
        spectrum.legend()
    plt.show()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plot", action="store_true", help="Mở đồ thị ECG và phổ trước–sau")
    args = parser.parse_args()
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(ResampleEcgTests)
    result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(suite)
    if args.plot and hasattr(ResampleEcgTests, "examples"):
        show_comparisons(ResampleEcgTests.examples)
    sys.exit(0 if result.wasSuccessful() else 1)
