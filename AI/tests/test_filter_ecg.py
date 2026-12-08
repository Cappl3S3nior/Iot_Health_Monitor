"""Đánh giá bộ lọc ECG số ở 250 Hz.

Chạy từ thư mục gốc: python -m AI.tests.test_filter_ecg [--plot]
"""

import argparse
from pathlib import Path
import sys
import unittest

import numpy as np
from scipy.signal import welch
import wfdb

from AI.preprocessing.filter_ecg import filter_ecg
from AI.preprocessing.resample import resample_ecg


FS = 250
RECORD_PATH = Path(__file__).resolve().parents[1] / "dataset" / "mitdb" / "100"


class FilterResponseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        time = np.arange(60 * FS) / FS
        frequencies = np.array([0.2, 10, 50, 60, 70])
        signal = np.sin(2 * np.pi * frequencies[:, None] * time).sum(axis=0)
        filtered_b = filter_ecg(signal, FS, enable_notch=False)
        filtered_c = filter_ecg(signal, FS)

        # Bỏ phần khởi động. Dùng cả hai thành phần sin/cos để đo biên độ,
        # vì lọc một chiều có thể đổi pha của từng sóng.
        tail = slice(-40 * FS, None)
        basis = np.exp(-2j * np.pi * frequencies[:, None] * time[tail])
        amplitudes = {
            name: dict(zip(frequencies, 2 * np.abs(basis @ x[tail]) / time[tail].size))
            for name, x in (("A", signal), ("B", filtered_b), ("C", filtered_c))
        }
        cls.amplitudes = amplitudes

    def change_db(self, frequency, source, target):
        return 20 * np.log10(
            self.amplitudes[target][frequency] / self.amplitudes[source][frequency]
        )

    def test_1_highpass_reduces_baseline_wander(self):
        delta = self.change_db(0.2, "A", "B")
        print(f"\n  B so với A tại 0,2 Hz: {delta:+.2f} dB (kỳ vọng ≤ −10 dB)")
        self.assertLessEqual(delta, -10)

    def test_2_lowpass_reduces_high_frequencies(self):
        passband = self.change_db(10, "A", "B")
        highband = self.change_db(70, "A", "B")
        print(f"\n  B so với A tại 10 Hz: {passband:+.2f} dB (|đổi| ≤ 0,5 dB)")
        print(f"  B so với A tại 70 Hz: {highband:+.2f} dB (kỳ vọng ≤ −10 dB)")
        self.assertLessEqual(abs(passband), 0.5)
        self.assertLessEqual(highband, -10)

    def test_3_notch_targets_50_hz(self):
        notch_center = self.change_db(50, "B", "C")
        nearby = self.change_db(60, "B", "C")
        print(f"\n  C so với B tại 50 Hz: {notch_center:+.2f} dB (kỳ vọng ≤ −40 dB)")
        print(f"  C so với B tại 60 Hz: {nearby:+.2f} dB (|đổi| ≤ 0,5 dB)")
        self.assertLessEqual(notch_center, -40)
        self.assertLessEqual(abs(nearby), 0.5)

    def test_4_filter_uses_no_future_samples(self):
        x = np.zeros(10 * FS)
        impulse = 4 * FS
        x[impulse] = 1
        prefix_end = impulse + 100
        for name, enable_notch in (("B", False), ("C", True)):
            with self.subTest(config=name):
                full = filter_ecg(x, FS, enable_notch=enable_notch)
                prefix = filter_ecg(x[:prefix_end], FS, enable_notch=enable_notch)
                self.assertTrue(np.all(full[:impulse] == 0))
                np.testing.assert_array_equal(full[:prefix_end], prefix)
                self.assertTrue(np.any(full[impulse:] != 0))
        print("\n  B và C không tạo đáp ứng trước xung. Nối thêm mẫu không làm đổi đoạn đầu.")


class RecordedEcgTests(unittest.TestCase):
    plot_examples = None

    def test_5_compare_waveform_and_spectrum_before_after_filtering(self):
        record = wfdb.read_record(str(RECORD_PATH))
        annotation = wfdb.read_annotations(str(RECORD_PATH), annotator="atr")
        native_fs = int(record.fs)
        a = resample_ecg(record.p_signal[:, 0], native_fs, FS)
        b = filter_ecg(a, FS, enable_notch=False)
        c = filter_ecg(a, FS)
        self.assertEqual(a.shape, b.shape)
        self.assertEqual(a.shape, c.shape)
        self.assertTrue(np.isfinite(b).all() and np.isfinite(c).all())

        symbols = np.asarray(annotation.symbol)
        clip_half = 5 * FS
        qrs_offsets = np.arange(-15, 16)  # ±60 ms quanh mỗi annotation ở 250 Hz.
        print("\n  MIT-BIH 100, kênh 0. Các chỉ số ECG thật dùng để đối chiếu.")
        for symbol in ("N", "A", "V"):
            with self.subTest(symbol=symbol):
                indices = annotation.sample[(symbols == symbol) & (annotation.sample >= 10 * native_fs)]
                positions = (indices * FS + native_fs // 2) // native_fs
                candidates = positions[(positions >= clip_half) & (positions <= a.size - clip_half)]
                self.assertGreater(candidates.size, 0, f"Không có cửa sổ 10 giây cho nhịp {symbol}")

                center = candidates[0]
                excerpt = slice(center - clip_half, center + clip_half)
                clips = np.stack((a[excerpt], b[excerpt], c[excerpt]))
                frequencies, spectra = welch(
                    # np.stack((a[excerpt], b[excerpt], c[excerpt])),
                    clips,
                    fs=FS, nperseg=2 * clip_half, axis=-1,
                )
                if self.plot_examples is not None:
                    self.plot_examples[symbol] = (center / FS, clips, frequencies, spectra)
                print(f"  Nhịp {symbol}, cửa sổ 10 giây quanh {center / FS:.3f} s")
                for low, high, source, target, name in (
                    (0.1, 0.4, 0, 1, "B/A"),
                    (45, 100, 0, 1, "B/A"),
                    (49.5, 50.5, 1, 2, "C/B"),
                ):
                    band = (frequencies >= low) & (frequencies <= high)
                    power = spectra[:, band].sum(axis=1)
                    delta = 10 * np.log10(power[target] / power[source])
                    print(f"    {name}, công suất {low:g}–{high:g} Hz: {delta:+.2f} dB")

                # So các cực trị cùng dấu với mẫu gốc. Trừ trung vị cục bộ
                # khi đo biên độ để giảm ảnh hưởng của thay đổi đường nền.
                positions = positions[(positions >= 15) & (positions + 15 < a.size)]
                windows = positions[:, None] + qrs_offsets
                original = a[windows] - np.median(a[windows], axis=1, keepdims=True)
                peak_indices = np.argmax(np.abs(original), axis=1)
                rows = np.arange(positions.size)
                before_peak = original[rows, peak_indices]
                for name, output in (("B", b), ("C", c)):
                    qrs = output[windows] - np.median(output[windows], axis=1, keepdims=True)
                    new_indices = np.argmax(np.sign(before_peak)[:, None] * qrs, axis=1)
                    offset_ms = 1000 * np.abs(new_indices - peak_indices) / FS
                    amplitude_change = np.abs(qrs[rows, new_indices] / before_peak - 1)
                    print(f"    {name}, {positions.size} nhịp: trung vị lệch đỉnh "
                          f"{np.median(offset_ms):.1f} ms, đổi biên độ {np.median(amplitude_change):.1%}")


def show_comparisons(examples):
    from matplotlib import pyplot as plt

    figure, axes = plt.subplots(len(examples), 3, figsize=(13, 8), layout="constrained", squeeze=False)
    figure.suptitle("MIT-BIH record 100 · ECG ở 250 Hz trước và sau lọc")
    styles = (
        ("A · Sau resample", "#334c71", "-"),
        ("B · Thông cao + thông thấp", "#128566", "--"),
        ("C · B + notch 50 Hz", "#d57025", ":"),
    )
    for (symbol, (center, clips, frequencies, spectra)), (waveform, qrs, spectrum) in zip(
        examples.items(), axes
    ):
        time = (np.arange(clips.shape[1]) - clips.shape[1] // 2) / FS
        near_beat = np.abs(time) <= 0.18
        near_notch = (46 <= frequencies) & (frequencies <= 54)
        for clip, density, (label, color, style) in zip(clips, spectra, styles):
            waveform.plot(time, clip, style, color=color, label=label)
            qrs.plot(1000 * time[near_beat], clip[near_beat], style, color=color)
            spectrum.semilogy(frequencies[near_notch], density[near_notch], style, color=color)

        waveform.set(title=f"Nhịp {symbol} · Đoạn 10 giây tại {center:.3f} s",
                     xlabel="Thời gian so với annotation (s)", ylabel="mV")
        qrs.set(title=f"Nhịp {symbol} · Phóng to QRS",
                xlabel="Thời gian so với annotation (ms)", ylabel="mV")
        spectrum.set(title="Phổ quanh 50 Hz", xlabel="Tần số (Hz)", ylabel="mV²/Hz")
        waveform.axvline(0, color="0.6", linewidth=0.8)
        qrs.axvline(0, color="0.6", linewidth=0.8)
        spectrum.axvspan(49.5, 50.5, color="0.85", alpha=0.45)
        spectrum.axvline(50, color="0.6", linewidth=0.8)
        for axis in (waveform, qrs, spectrum):
            axis.grid(alpha=0.2)

    axes[0, 0].legend(fontsize=8)
    plt.show()


if __name__ == "__main__":
    # unittest.main(testRunner=unittest.TextTestRunner(stream=sys.stdout, verbosity=2))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plot", action="store_true", help="Vẽ ECG và phổ của A, B, C")
    args, unittest_args = parser.parse_known_args()
    if args.plot:
        RecordedEcgTests.plot_examples = {}

    runner = unittest.TextTestRunner(stream=sys.stdout, verbosity=2)
    program = unittest.main(argv=[sys.argv[0], *unittest_args], testRunner=runner, exit=False)
    if RecordedEcgTests.plot_examples:
        show_comparisons(RecordedEcgTests.plot_examples)
    sys.exit(0 if program.result.wasSuccessful() else 1)
