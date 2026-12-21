"""So sánh 10 giây đầu của hai record ngẫu nhiên từ mỗi bộ MITDB và AFDB."""

import random
from collections import Counter
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import wfdb


# Đường dẫn tới record 100
# record_path = "dataset/mitdb/100"
DATASET_DIR = Path(__file__).resolve().parents[1] / "dataset"
DATASETS = ("mitdb", "afdb")
RECORDS_PER_DATASET = 2
# duration = 10
DURATION = 10


def choose_records(dataset):
    folder = DATASET_DIR / dataset
    records = [
        folder / name
        for name in (folder / "RECORDS").read_text().split()
        if all((folder / name).with_suffix(ext).is_file() for ext in (".hea", ".dat", ".atr"))
    ]
    if len(records) < RECORDS_PER_DATASET:
        raise ValueError(f"{dataset.upper()} cần ít nhất {RECORDS_PER_DATASET} record có tín hiệu và annotation.")
    return random.sample(records, RECORDS_PER_DATASET)


def plot_record(ax, dataset, record_path):
    # Đọc ECG signal + metadata
    # record = wfdb.read_record(record_path)
    header = wfdb.read_header(str(record_path))
    # num_samples = int(duration * record.fs)
    num_samples = min(header.n_frames, int(DURATION * header.fs))
    record = wfdb.read_record(str(record_path), stop=num_samples)

    # Đọc annotation
    annotation = wfdb.read_annotations(str(record_path), annotator="atr")
    print(f"\n{dataset.upper()} - {record_path.name}")
    annotation_counts = Counter(annotation.symbol)
    print("Total annotations:", len(annotation.symbol))
    for symbol, count in annotation_counts.most_common():
        print(f"  {symbol}: {count}")

    print("Sampling rate:", record.fs)
    print("Channels:", record.n_sig)
    # print("Samples:", record.sig_len)
    # print("Signal shape:", record.p_signal.shape)
    print("Samples:", header.n_frames)
    print("Signal shape:", (header.n_frames, header.n_signals))

    # Lấy ECG channel 0
    ecg = record.p_signal[:, 0]
    seconds = np.arange(num_samples) / record.fs
    color = "#14569c" if dataset == "mitdb" else "#087767"
    # plt.plot(
    #     range(num_samples),
    #     ecg[:num_samples],
    #     label="ECG"
    # )
    ax.plot(seconds, ecg, color=color, linewidth=1)

    # Mốc '+' trong .atr đánh dấu nhịp nền. AFDB lưu vị trí QRS riêng.
    rhythms = []
    for sample, symbol, note in zip(annotation.sample, annotation.symbol, annotation.aux_note):
        if sample >= num_samples:
            break
        if symbol == "+" and note:
            rhythms.append(note.rstrip("\x00").strip().lstrip("("))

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
    if dataset == "mitdb":
        for sample, symbol in zip(annotation.sample, annotation.symbol):
            if sample >= num_samples:
                break
            if symbol in {"+", "~", '"'}:
                continue
            ax.plot(seconds[sample], ecg[sample], "o", color="#c43737", markersize=3)
            ax.annotate(symbol, (seconds[sample], ecg[sample]), xytext=(0, 5),
                        textcoords="offset points", ha="center", fontsize=8)
    else:
        annotator = "qrsc" if record_path.with_suffix(".qrsc").is_file() else "qrs"
        if record_path.with_suffix("." + annotator).is_file():
            qrs = wfdb.read_annotations(str(record_path), annotator=annotator, stop=num_samples)
            samples = qrs.sample[qrs.sample < num_samples]
            ax.scatter(seconds[samples], ecg[samples], color="#c43737", s=12, zorder=3)

    # plt.ylabel("Amplitude (mV)")
    # plt.title("MIT-BIH Record 100 - ECG with Annotations")
    # plt.grid()
    title = f"{dataset.upper()}  ·  {record_path.name}  ·  {record.sig_name[0]}  ·  {record.fs:g} Hz"
    if rhythms:
        title += "  |  Nhịp nền: " + " → ".join(rhythms)
    if dataset == "afdb" and record_path.name == "07162":
        title += "  |  Mốc QRS gốc có thể lệch khoảng 10 giây"
    ax.set_title(title, loc="left", color=color, fontsize=11)
    ax.set_ylabel(record.units[0])
    ax.margins(y=0.28)
    ax.grid(alpha=0.25)


def main():
    # plt.figure(figsize=(15, 5))
    fig, axes = plt.subplots(len(DATASETS) * RECORDS_PER_DATASET, 1, figsize=(15, 9),
                             sharex=True, layout="constrained")
    fig.suptitle("ECG 10 giây đầu  ·  Chấm đỏ: annotation nhịp MITDB / vị trí QRS AFDB")
    row = 0
    for dataset in DATASETS:
        for record_path in choose_records(dataset):
            plot_record(axes[row], dataset, record_path)
            row += 1

    # plt.xlabel("Sample")
    axes[-1].set_xlim(0, DURATION)
    axes[-1].set_xticks(range(DURATION + 1))
    axes[-1].set_xlabel("Thời gian (giây)")
    plt.show()


if __name__ == "__main__":
    main()
