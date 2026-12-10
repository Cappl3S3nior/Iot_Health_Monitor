"""Tạo cặp (X, y) cho các cửa sổ ECG 10 giây từ annotation tham chiếu.

Chạy từ thư mục gốc: python -m AI.scripts.build_dataset --record 100
"""

import argparse
from collections import Counter
import json
from pathlib import Path

import numpy as np
import wfdb

from AI.preprocessing.filter_ecg import SAMPLE_RATE_HZ, filter_ecg
from AI.preprocessing.resample import resample_ecg


DATASET_DIR = Path(__file__).resolve().parents[1] / "dataset"
WINDOW_SECONDS = 10
WINDOW_SAMPLES = WINDOW_SECONDS * SAMPLE_RATE_HZ
LABEL_NAMES = ("Normal", "AFib", "Premature")
NORMAL, AFIB, PREMATURE = range(len(LABEL_NAMES))

# Quy ước ký hiệu của MIT-BIH. AFDB chỉ dùng annotation nhịp nền.
PREMATURE_BEATS = {"A", "a", "J", "S", "V"}
SUPPORTED_BEATS = {"N"} | PREMATURE_BEATS
PREMATURE_RHYTHMS = {"(N", "(AB", "(B", "(T"}
MIT_METADATA = {"+", "~", '"'}
AFIB_CONFLICTS = {"/", "f", "Q", "|", "[", "!", "]"}


def label_window(dataset, rhythm, symbols):
    """Trả về nhãn và lý do gán hoặc bỏ cửa sổ."""
    if rhythm is None:
        return None, "unknown_or_mixed_rhythm"

    beats = set(symbols) - MIT_METADATA
    if rhythm == "(AFIB":
        if dataset == "mitdb" and (not beats or beats & AFIB_CONFLICTS):
            return None, "afib_with_missing_or_conflicting_beats"
        return AFIB, "fully_inside_annotated_afib"

    # (N trong AFDB là nhóm nhịp còn lại. File .qrs cũng không phân loại nhịp.
    if dataset == "afdb":
        return None, "afdb_without_verified_beat_classes"
    if rhythm == "(N" and beats == {"N"}:
        return NORMAL, "sinus_rhythm_with_only_normal_beats"
    if rhythm in PREMATURE_RHYTHMS and beats <= SUPPORTED_BEATS and beats & PREMATURE_BEATS:
        return PREMATURE, "compatible_rhythm_with_confirmed_premature_beat"
    return None, "other_rhythm_or_unsupported_beats"


def rhythm_changes(annotation):
    changes = []
    for sample, symbol, note in zip(annotation.sample, annotation.symbol, annotation.aux_note):
        if symbol != "+":
            continue
        # Một số mốc MIT-BIH có ký tự NUL cuối chuỗi.
        rhythm = note.rstrip("\x00").strip() or None
        sample = int(sample)
        if changes and sample == changes[-1][0]:
            if rhythm != changes[-1][1]:
                changes[-1] = (sample, None)
        elif not changes or rhythm != changes[-1][1]:
            changes.append((sample, rhythm))
    return changes


def quality_mask(raw, annotation, native_fs, window_count):
    """Đánh dấu cửa sổ giao đoạn phẳng hoặc kênh 0 bị chú thích không đọc được."""
    native_width = WINDOW_SECONDS * native_fs
    unusable_state = np.zeros(window_count, dtype=bool)

    # Tìm đoạn phẳng trên ECG gốc vì lọc có thể che mất dấu hiệu mất tín hiệu.
    edges = np.r_[0, np.flatnonzero(raw[1:] != raw[:-1]) + 1, raw.size]
    for index in np.flatnonzero(np.diff(edges) >= native_fs):
        start, end = edges[index:index + 2]
        unusable_state[start // native_width:(end - 1) // native_width + 1] = True

    changes = [
        (int(sample), bool(int(subtype) & 0x10))
        for sample, symbol, subtype in zip(annotation.sample, annotation.symbol, annotation.subtype)
        if symbol == "~"
    ]
    # Theo quy ước WFDB, bit 4 đánh dấu signal 0 không đọc được.
    for (start, unreadable), (end, _) in zip(changes, changes[1:] + [(raw.size, False)]):
        if unreadable and start < end:
            unusable_state[start // native_width:(end - 1) // native_width + 1] = True
    return unusable_state


def build_record(dataset, record_path):
    """Trả về X, y, metadata và số cửa sổ bị loại của một record."""
    record = wfdb.read_record(str(record_path), channels=[0])
    annotation = wfdb.read_annotations(str(record_path), annotator="atr")
    native_fs = int(record.fs)
    raw = record.p_signal[:, 0]
    if not np.isfinite(raw).all():
        raise ValueError(f"Record {record_path.name} chứa mẫu không hữu hạn ở kênh 0")

    # Cấu hình B. Lọc liên tục trên cả record trước khi tách cửa sổ.
    ecg_250 = resample_ecg(raw, native_fs, SAMPLE_RATE_HZ) if native_fs != SAMPLE_RATE_HZ else raw
    filtered = filter_ecg(ecg_250, enable_notch=False)

    # Xét annotation trên lưới gốc. Hai lưới đều có mốc nguyên giây,
    # nên không cần làm tròn lại vị trí từng nhịp sau resample.
    native_width = WINDOW_SECONDS * native_fs
    window_count = raw.size // native_width
    window_starts = np.arange(window_count) * native_width
    window_ends = window_starts + native_width
    annotation_starts = np.searchsorted(annotation.sample, window_starts)
    annotation_ends = np.searchsorted(annotation.sample, window_ends)
    unusable = quality_mask(raw, annotation, native_fs, window_count)
    changes = rhythm_changes(annotation)
    change_times = np.asarray([sample for sample, _ in changes], dtype=np.int64)
    rhythm_indices = np.searchsorted(change_times, window_starts, side="right") - 1

    waveform_rows, labels, metadata = [], [], []
    skipped = Counter()
    for i, (start, end) in enumerate(zip(window_starts, window_ends)):
        if unusable[i]:
            skipped["signal_loss_or_unreadable"] += 1
            continue

        rhythm_index = rhythm_indices[i]
        next_change = changes[rhythm_index + 1][0] if rhythm_index + 1 < len(changes) else raw.size
        rhythm = changes[rhythm_index][1] if rhythm_index >= 0 and end <= next_change else None
        symbols = Counter(annotation.symbol[annotation_starts[i]:annotation_ends[i]])
        label, reason = label_window(dataset, rhythm, symbols)
        if label is None:
            skipped[reason] += 1
            continue

        offset = i * WINDOW_SAMPLES
        waveform_rows.append(filtered[offset:offset + WINDOW_SAMPLES])
        labels.append(label)
        metadata.append({
            "dataset": dataset,
            "record": record_path.name,
            "start_sec": int(start // native_fs),
            "end_sec": int(end // native_fs),
            "rhythm": rhythm,
            "annotations": json.dumps(symbols, sort_keys=True),
            "reason": reason,
        })

    x = np.asarray(waveform_rows, dtype=np.float32).reshape(len(labels), WINDOW_SAMPLES, 1)
    y = np.asarray(labels, dtype=np.int64)
    return x, y, metadata, skipped


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=("mitdb", "afdb"), default="mitdb")
    parser.add_argument("--record", nargs="+", help="Mã record. Bỏ qua để chạy cả dataset.")
    parser.add_argument("--output", type=Path, help="Lưu X, y và metadata vào file .npz mới.")
    args = parser.parse_args()

    folder = DATASET_DIR / args.dataset
    available = [
        record_id for record_id in (folder / "RECORDS").read_text().split()
        if all((folder / record_id).with_suffix(ext).is_file() for ext in (".hea", ".dat", ".atr"))
    ]
    selected = list(dict.fromkeys(args.record)) if args.record else available
    missing = sorted(set(selected) - set(available))
    if missing or not selected:
        parser.error(f"Không tìm được record có waveform và annotation: {', '.join(missing)}")
    if args.output and (args.output.suffix.lower() != ".npz" or args.output.exists()):
        parser.error("--output phải là đường dẫn đến file .npz mới")

    totals, skipped_totals = Counter(), Counter()
    x_batches, y_batches, rows = [], [], []
    examples = {}
    for record_id in selected:
        x, y, metadata, skipped = build_record(args.dataset, folder / record_id)
        totals.update(y.tolist())
        skipped_totals.update(skipped)
        for label, row in zip(y, metadata):
            examples.setdefault(int(label), row)
        if args.output and y.size:
            x_batches.append(x)
            y_batches.append(y)
            rows.extend(metadata)

    count = totals.total()
    print(f"{args.dataset}: {len(selected)} record | X.shape = {(count, WINDOW_SAMPLES, 1)} | y.shape = {(count,)}")
    for label, name in enumerate(LABEL_NAMES):
        print(f"  {label} — {name}: {totals[label]} cửa sổ")
        if label in examples:
            row = examples[label]
            print(f"    Ví dụ {row['record']}, {row['start_sec']}–{row['end_sec']} s, "
                  f"nhịp nền {row['rhythm']}, annotation {row['annotations']}")
    print(f"Bỏ qua: {dict(skipped_totals)}")

    if args.output:
        if not count:
            parser.error("Không có cửa sổ đủ điều kiện để lưu")
        columns = {key: np.asarray([row[key] for row in rows]) for key in rows[0]}
        with args.output.open("xb") as output:
            np.savez_compressed(output, X=np.concatenate(x_batches), y=np.concatenate(y_batches),
                                label_names=np.asarray(LABEL_NAMES), **columns)
        print(f"Đã lưu: {args.output}")


if __name__ == "__main__":
    main()
