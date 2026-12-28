"""Xem các cửa sổ ECG tham chiếu của MITDB và AFDB.

Chạy python AI/scripts/read_record.py [--page 1]. Bấm vào một nhịp để
phóng to, dùng phím trái/phải để đổi trang. Không đọc dữ liệu Live.
"""

import argparse
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import sys

import matplotlib.pyplot as plt
from matplotlib.widgets import Button
import numpy as np
import wfdb

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from AI.scripts import build_dataset as builder


# Mỗi trang theo thứ tự LABEL_NAMES. Mỗi bộ ba là dataset, record, giây bắt đầu.
PAGES = (
    (("mitdb", "100", 10), ("afdb", "06426", 10), ("mitdb", "119", 120)),
    (("mitdb", "117", 10), ("mitdb", "203", 20), ("mitdb", "100", 180)),
    (("mitdb", "115", 10), ("mitdb", "203", 10), ("mitdb", "119", 190)),
    (("mitdb", "101", 10), ("afdb", "04015", 420), ("mitdb", "113", 20)),
)
FS = builder.SAMPLE_RATE_HZ
SECONDS = builder.WINDOW_SECONDS
TIMES = np.arange(builder.WINDOW_SAMPLES) / FS
BG, PANEL, GRID = "#0d1726", "#081422", "#253b50"
TEXT, MUTED, GOLD, CYAN = "#eef5ff", "#adc3db", "#ffd273", "#62deff"
COLORS = ("#52dfb5", "#ff838d", "#ffb762")
MARKERS = {"N": ("o", "#63e6a8"), "V": ("s", "#ff879d"),
           "A": ("^", "#d9a7ff"), "a": ("^", "#f0acff"), "": ("o", CYAN)}


@dataclass
class Example:
    source: str
    rhythm: str
    ecg: np.ndarray
    seconds: np.ndarray
    symbols: list
    rr: np.ndarray

    def default_beat(self):
        # Ưu tiên phóng to ngoại tâm thu, kể cả khi nhịp nền là (AFIB.
        return min(range(len(self.seconds)), key=lambda i: (
            self.symbols[i] not in builder.PREMATURE_BEATS, abs(self.seconds[i] - SECONDS / 2)
        ))


@lru_cache(maxsize=12)
def load_example(label, dataset, record_id, start):
    path = builder.DATASET_DIR / dataset / record_id
    fs = int(wfdb.read_header(str(path)).fs)
    end = start + SECONDS
    left, right = start * fs, end * fs
    # Lọc từ đầu record để giữ trạng thái IIR. Đọc dư 1 giây cho FIR khi resample.
    record = wfdb.read_record(str(path), channels=[0], stop=right + fs)
    raw = record.p_signal[:, 0]
    atr = wfdb.read_annotations(str(path), annotator="atr")
    rhythm = None
    for sample, code in builder.rhythm_changes(atr):
        if sample >= right:
            break
        rhythm = code if sample <= left else None

    i, j = np.searchsorted(atr.sample, [left, right])
    actual, reason = builder.label_window(dataset, rhythm, atr.symbol[i:j])
    unusable = builder.quality_mask(raw, atr, fs, end // SECONDS)
    if actual != label or unusable[-1] or not np.isfinite(raw).all():
        raise ValueError(f"{path.name} {start}–{end} s: kiểm tra lại nhãn ({reason}) và tín hiệu")

    signal = raw if fs == FS else builder.resample_ecg(raw, fs, FS)
    ecg = builder.filter_ecg(signal, enable_notch=False)[start * FS:end * FS].astype(np.float32)

    # RR lấy từ mốc gốc trước khi đổi tần số, không dò lại đỉnh trên sóng đã lọc.
    if dataset == "mitdb":
        beats = [(int(t), s) for t, s in zip(atr.sample[i:j], atr.symbol[i:j])
                 if s not in builder.MIT_METADATA]
        samples = np.array([t for t, _ in beats])
        symbols = [s for _, s in beats]
        ext = "atr"
    else:
        ext = "qrsc" if path.with_suffix(".qrsc").exists() else "qrs"
        qrs = wfdb.read_annotations(str(path), annotator=ext)
        i, j = np.searchsorted(qrs.sample, [left, right])
        samples = np.asarray(qrs.sample[i:j], dtype=np.int64)
        symbols = [""] * len(samples)  # AFDB chỉ cung cấp vị trí QRS.
    if not len(samples) or len(ecg) != len(TIMES):
        raise ValueError(f"{path.name} {start}–{end} s: thiếu tín hiệu hoặc mốc nhịp")
    source = (f"{dataset.upper()} {record_id}   ·   {record.sig_name[0]}   ·   "
              f"{start}–{end} s   ·   {rhythm}   ·   .{ext}")
    return Example(source, rhythm, ecg, (samples - left) / fs, symbols,
                   np.rint(np.diff(samples) * 1000 / fs).astype(int))


def draw_trace(ax, example, selected, color, detail=False):
    ax.clear()
    ax.set_facecolor(PANEL)
    ax.tick_params(colors=MUTED, labelsize=8, length=0, pad=5)
    for spine in ax.spines.values():
        spine.set_color(GRID)
    ax.grid(color=GRID, linewidth=0.65)
    center = example.seconds[selected]
    # Dùng cùng biên độ cho hai ô cùng hàng, kể cả khi bấm gần biên cửa sổ.
    low, high = example.ecg.min(), example.ecg.max()
    span = max(high - low, 0.1)
    ax.set_ylim(low - span * 0.10, high + span * 0.46)
    ax.set_ylabel("mV", color=MUTED, fontsize=9)
    left = np.clip(center - 0.6, 0, SECONDS - 1.2)
    right = left + 1.2
    if detail:
        ax.set_xlim(left, right)
        ax.axvline(center, color=CYAN, alpha=0.55, linestyle="--", linewidth=1)
    else:
        ax.set_xlim(0, SECONDS)
        ax.set_xticks(range(SECONDS + 1))
        ax.axvspan(left, right, color=CYAN, alpha=0.09)
        for i, ms in enumerate(example.rr):
            x1, x2 = example.seconds[i:i + 2]
            ax.text((x1 + x2) / 2, 0.95, str(ms), ha="center", va="top",
                    transform=ax.get_xaxis_transform(), fontsize=8, color=GOLD, weight="bold")
    ax.plot(TIMES, example.ecg, color=color, linewidth=1.5 if detail else 1.05)

    for i, (t, symbol) in enumerate(zip(example.seconds, example.symbols)):
        if detail and not left <= t <= right:
            continue
        marker, ink = MARKERS[symbol]
        y = np.interp(t, TIMES, example.ecg)
        # Đường dóng giữ đúng thời điểm annotation kể cả khi bộ lọc làm lệch đỉnh.
        top = high + 0.08 * span
        ax.plot([t, t], [y, top], color=ink, alpha=0.45, linewidth=0.8, linestyle=":")
        ax.plot(t, y, marker, ms=5, color=ink, mec=PANEL, mew=0.6, clip_on=False)
        if i == selected:
            ax.plot(t, y, "o", ms=10, mfc="none", mec=TEXT, clip_on=False)
        ax.text(t, top, symbol or "•", color=ink, ha="center", va="bottom",
                fontsize=10, weight="bold")


class Viewer:
    def __init__(self, page=0):
        self.fig, self.axes = plt.subplots(3, 2, figsize=(15, 8.4), facecolor=BG,
                                          gridspec_kw={"width_ratios": (3.25, 1)})
        self.fig.canvas.manager.set_window_title("ECG | MITDB & AFDB")
        self.fig.subplots_adjust(left=0.065, right=0.977, top=0.835, bottom=0.093,
                                 hspace=0.57, wspace=0.15)
        self.fig.text(0.036, 0.94, "ECG tham chiếu", color=TEXT, weight="bold", fontsize=18)
        self.fig.text(0.215, 0.944, "10 giây   /   250 Hz   /   Kênh 0 đã lọc   /   RR (ms)",
                      color=MUTED, fontsize=11)
        self.fig.text(0.037, 0.897, "Bấm chọn nhịp để phóng to   •   ←  →  đổi trang",
                      color=CYAN, fontsize=10)
        self.fig.text(0.39, 0.897, "N  bình thường      V  thất      A / a  nhĩ      •  QRS chưa phân loại",
                      color=TEXT, fontsize=10)
        self.page_text = self.fig.text(0.755, 0.94, "", fontsize=11, color=TEXT)
        self.buttons = []
        for x, name, step in ((0.82, "Trước", -1), (0.903, "Tiếp", 1)):
            button = Button(self.fig.add_axes([x, 0.923, 0.074, 0.05]), name,
                            color=GRID, hovercolor="#335879")
            button.label.set_color(TEXT)
            button.on_clicked(lambda event, delta=step: self.show_page(self.page + delta))
            self.buttons.append(button)
        self.fig.text(0.065, 0.024, "Thời gian trong cửa sổ (s)    ·    (N, (B, (AFIB là nhịp nền từ .atr",
                      color=MUTED, fontsize=10)
        self.fig.text(0.765, 0.024, "Phóng to 1,2 giây   ·   Thời gian (s)", color=MUTED, fontsize=10)
        self.fig.canvas.mpl_connect("button_press_event", self.select)
        self.fig.canvas.mpl_connect("key_press_event", self.navigate)
        self.show_page(page)

    def show_page(self, page):
        self.page = page % len(PAGES)
        self.page_text.set_text(f"{self.page + 1} / {len(PAGES)}")
        self.examples = [load_example(i, *spec) for i, spec in enumerate(PAGES[self.page])]
        for row, example in enumerate(self.examples):
            self.draw_row(row, example.default_beat())
        self.fig.canvas.draw_idle()

    def draw_row(self, row, index):
        example = self.examples[row]
        main, detail = self.axes[row]
        color = COLORS[row]
        draw_trace(main, example, index, color)
        draw_trace(detail, example, index, color, detail=True)
        main.set_title(builder.LABEL_NAMES[row], loc="left", color=color, weight="bold", pad=10)
        main.set_title(example.source, loc="right", color=MUTED, fontsize=10, pad=10)
        before = example.rr[index - 1] if index else "—"
        after = example.rr[index] if index < len(example.rr) else "—"
        symbol = example.symbols[index] or "QRS"
        detail.set_title(f"{symbol}   ·   {example.seconds[index]:.3f} s", loc="left",
                         fontsize=10, color=MARKERS[example.symbols[index]][1], weight="bold", pad=10)
        detail.set_title(f"{before} / {after} ms", loc="right", fontsize=9, color=GOLD, pad=10)

    def select(self, event):
        if event.button != 1 or event.xdata is None or getattr(self.fig.canvas.toolbar, "mode", ""):
            return
        for row, axes in enumerate(self.axes):
            if event.inaxes in axes:
                index = np.argmin(np.abs(self.examples[row].seconds - event.xdata))
                self.draw_row(row, index)
                self.fig.canvas.draw_idle()
                break

    def navigate(self, event):
        if event.key in ("left", "right"):
            self.show_page(self.page + (1 if event.key == "right" else -1))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--page", type=int, choices=range(1, len(PAGES) + 1), default=1,
                        help="Trang mở đầu")
    args = parser.parse_args()
    with plt.rc_context({"keymap.back": ["backspace"], "keymap.forward": []}):
        viewer = Viewer(args.page - 1)  # Giữ tham chiếu cho callback của Matplotlib.
        plt.show()


if __name__ == "__main__":
    main()


# Bản cũ để đối chiếu khi cần xem lại cách lấy record ngẫu nhiên.
# """So sánh 10 giây đầu của hai record ngẫu nhiên từ mỗi bộ MITDB và AFDB."""

# import random
# from collections import Counter
# from pathlib import Path

# import matplotlib.pyplot as plt
# import numpy as np
# import wfdb


# Đường dẫn tới record 100
# record_path = "dataset/mitdb/100"
# DATASET_DIR = Path(__file__).resolve().parents[1] / "dataset"
# DATASETS = ("mitdb", "afdb")
# RECORDS_PER_DATASET = 2
# duration = 10
# DURATION = 10


# def choose_records(dataset):
#     folder = DATASET_DIR / dataset
#     records = [
#         folder / name
#         for name in (folder / "RECORDS").read_text().split()
#         if all((folder / name).with_suffix(ext).is_file() for ext in (".hea", ".dat", ".atr"))
#     ]
#     if len(records) < RECORDS_PER_DATASET:
#         raise ValueError(f"{dataset.upper()} cần ít nhất {RECORDS_PER_DATASET} record có tín hiệu và annotation.")
#     return random.sample(records, RECORDS_PER_DATASET)


# def plot_record(ax, dataset, record_path):
    # Đọc ECG signal + metadata
    # record = wfdb.read_record(record_path)
#     header = wfdb.read_header(str(record_path))
    # num_samples = int(duration * record.fs)
#     num_samples = min(header.n_frames, int(DURATION * header.fs))
#     record = wfdb.read_record(str(record_path), stop=num_samples)

    # Đọc annotation
#     annotation = wfdb.read_annotations(str(record_path), annotator="atr")
#     print(f"\n{dataset.upper()} - {record_path.name}")
#     annotation_counts = Counter(annotation.symbol)
#     print("Total annotations:", len(annotation.symbol))
#     for symbol, count in annotation_counts.most_common():
#         print(f"  {symbol}: {count}")

#     print("Sampling rate:", record.fs)
#     print("Channels:", record.n_sig)
    # print("Samples:", record.sig_len)
    # print("Signal shape:", record.p_signal.shape)
#     print("Samples:", header.n_frames)
#     print("Signal shape:", (header.n_frames, header.n_signals))

    # Lấy ECG channel 0
#     ecg = record.p_signal[:, 0]
#     seconds = np.arange(num_samples) / record.fs
#     color = "#14569c" if dataset == "mitdb" else "#087767"
    # plt.plot(
    #     range(num_samples),
    #     ecg[:num_samples],
    #     label="ECG"
    # )
#     ax.plot(seconds, ecg, color=color, linewidth=1)

    # Mốc '+' trong .atr đánh dấu nhịp nền. AFDB lưu vị trí QRS riêng.
#     rhythms = []
#     for sample, symbol, note in zip(annotation.sample, annotation.symbol, annotation.aux_note):
#         if sample >= num_samples:
#             break
#         if symbol == "+" and note:
#             rhythms.append(note.rstrip("\x00").strip().lstrip("("))

    # for sample, symbol in zip(
    #     annotation.sample,
    #     annotation.symbol
    # ):
    #     if sample >= num_samples:
    #         break
    #     plt.plot(
    #         sample,
    #         ecg[sample],
    #         "ro"
    #     )
    #     plt.text(
    #         sample,
    #         ecg[sample] + 0.08,
    #         symbol,
    #         ha="center"
    #     )
#     if dataset == "mitdb":
#         for sample, symbol in zip(annotation.sample, annotation.symbol):
#             if sample >= num_samples:
#                 break
#             if symbol in {"+", "~", '"'}:
#                 continue
#             ax.plot(seconds[sample], ecg[sample], "o", color="#c43737", markersize=3)
#             ax.annotate(symbol, (seconds[sample], ecg[sample]), xytext=(0, 5),
#                         textcoords="offset points", ha="center", fontsize=8)
#     else:
#         annotator = "qrsc" if record_path.with_suffix(".qrsc").is_file() else "qrs"
#         if record_path.with_suffix("." + annotator).is_file():
#             qrs = wfdb.read_annotations(str(record_path), annotator=annotator, stop=num_samples)
#             samples = qrs.sample[qrs.sample < num_samples]
#             ax.scatter(seconds[samples], ecg[samples], color="#c43737", s=12, zorder=3)

    # plt.ylabel("Amplitude (mV)")
    # plt.title("MIT-BIH Record 100 - ECG with Annotations")
    # plt.grid()
#     title = f"{dataset.upper()}  ·  {record_path.name}  ·  {record.sig_name[0]}  ·  {record.fs:g} Hz"
#     if rhythms:
#         title += "  |  Nhịp nền: " + " → ".join(rhythms)
#     if dataset == "afdb" and record_path.name == "07162":
#         title += "  |  Mốc QRS gốc có thể lệch khoảng 10 giây"
#     ax.set_title(title, loc="left", color=color, fontsize=11)
#     ax.set_ylabel(record.units[0])
#     ax.margins(y=0.28)
#     ax.grid(alpha=0.25)


# def main():
    # plt.figure(figsize=(15, 5))
#     fig, axes = plt.subplots(len(DATASETS) * RECORDS_PER_DATASET, 1, figsize=(15, 9),
#                              sharex=True, layout="constrained")
#     fig.suptitle("ECG 10 giây đầu  ·  Chấm đỏ: annotation nhịp MITDB / vị trí QRS AFDB")
#     row = 0
#     for dataset in DATASETS:
#         for record_path in choose_records(dataset):
#             plot_record(axes[row], dataset, record_path)
#             row += 1

    # plt.xlabel("Sample")
#     axes[-1].set_xlim(0, DURATION)
#     axes[-1].set_xticks(range(DURATION + 1))
#     axes[-1].set_xlabel("Thời gian (giây)")
#     plt.show()


# if __name__ == "__main__":
#     main()
