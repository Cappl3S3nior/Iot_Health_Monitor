"""Chia theo bệnh nhân MITDB và theo record AFDB trước khi chọn mẫu.

Chạy từ thư mục gốc bằng python -m AI.scripts.split_dataset
Lệnh này chỉ đọc dữ liệu và kiểm tra, không tạo file chứa waveform.
Code train có thể dùng records_for("mitdb", "train") để lấy đúng các ID.
"""

from collections import Counter

from AI.scripts import build_dataset as builder


# Cố định danh sách theo số cửa sổ hợp lệ và độ phủ nhãn, trước khi train.
# 201 và 202 thuộc cùng bệnh nhân. AFDB không cung cấp ID liên kết giữa các record.
SPLITS = {
    "mitdb": {
        "train": (
            "101 102 104 105 108 113 114 115 116 119 122 123 200 201 "
            "202 205 209 210 212 213 215 220 221 222 228 230 234"
        ).split(),
        "validation": "100 117 121 203 233".split(),
        "test": "103 106 112 208 219 223".split(),
    },
    "afdb": {
        "train": (
            "04015 04043 04048 04746 04908 05091 05121 05261 "
            "06453 06995 07162 07859 08215 08219 08405 08455"
        ).split(),
        "validation": "06426 07910 08378 08434".split(),
        "test": "04126 04936 07879".split(),
    },
}
NO_WINDOWS = {"mitdb": "107 109 111 118 124 207 214 217 231 232".split(), "afdb": []}
NO_WAVEFORM = {"mitdb": [], "afdb": ["00735", "03665"]}
PARTS = ("train", "validation", "test")


def records_for(dataset, part):
    """Giữ mã record dưới dạng chuỗi để không mất số 0 ở đầu."""
    return tuple(SPLITS[dataset][part])


def group_id(dataset, record):
    if dataset == "mitdb" and record == "202":
        record = "201"
    return dataset, record


def validate_groups(dataset, available):
    """Kiểm tra mỗi record được giải trình đúng một lần, mỗi nhóm chỉ ở một tập."""
    assignments = {**SPLITS[dataset], "empty": NO_WINDOWS[dataset],
                   "missing": NO_WAVEFORM[dataset]}
    counts = Counter(r for records in assignments.values() for r in records)
    if counts != Counter(available) or any(n != 1 for n in counts.values()):
        raise ValueError(f"{dataset}: missing={set(available) - counts.keys()}, "
                         f"unknown={counts.keys() - set(available)}, "
                         f"duplicates={[r for r, n in counts.items() if n != 1]}")
    owners = {}
    for part in PARTS:
        for rid in records_for(dataset, part):
            key = group_id(dataset, rid)
            if owners.setdefault(key, part) != part:
                raise ValueError(f"{key} appears in both {owners[key]} and {part}")


def inspect_dataset(dataset):
    folder = builder.DATASET_DIR / dataset
    available = (folder / "RECORDS").read_text(encoding="utf-8").split()
    validate_groups(dataset, available)
    for rid in NO_WAVEFORM[dataset]:
        if (folder / rid).with_suffix(".dat").exists():
            raise ValueError(f"{dataset}/{rid} now has a waveform. Review the split.")
    for rid in NO_WINDOWS[dataset]:
        if builder.build_record(dataset, folder / rid)[1].size:
            raise ValueError(f"{dataset}/{rid} now has eligible windows. Review the split.")

    totals = {}
    for part in PARTS:
        counts = Counter()
        groups = set()
        af_groups = Counter()
        for rid in records_for(dataset, part):
            # Giữ nguyên pipeline lọc, kiểm tra chất lượng và gán nhãn của project.
            labels = builder.build_record(dataset, folder / rid)[1]
            if not labels.size:
                raise ValueError(f"{dataset}/{rid} has no eligible windows")
            group = group_id(dataset, rid)
            groups.add(group)
            counts.update(labels.tolist())
            n_af = int((labels == builder.AFIB).sum())
            if n_af:
                af_groups[group] += n_af
        expected = {builder.AFIB} if dataset == "afdb" else {
            builder.NORMAL, builder.AFIB, builder.PREMATURE
        }
        if set(counts) != expected:
            raise ValueError(f"{dataset}/{part}: unexpected label coverage {counts}")
        totals[part] = counts
        print(f"{dataset:5} {part:10} groups={len(groups):2} AFib_groups={len(af_groups):2} "
              f"N={counts[builder.NORMAL]:4} AFib={counts[builder.AFIB]:5} "
              f"Premature={counts[builder.PREMATURE]:4}")
        print("  " + " ".join(records_for(dataset, part)))
        if dataset == "mitdb" and part == "train":
            # Cận trên trước khi áp dụng giới hạn theo cơn và nhóm beat.
            limit = sum(min(n, 50) for n in af_groups.values())
            print(f"  MITDB train AFib per patient: {dict((k[1], n) for k, n in af_groups.items())}")
            print(f"  With cap 50/patient and 5/batch: <= {limit} windows, <= {limit // 5} batches")
    return totals


def main():
    totals = {part: Counter() for part in PARTS}
    for dataset in SPLITS:
        for part, counts in inspect_dataset(dataset).items():
            totals[part].update(counts)
        print(f"  No windows: {NO_WINDOWS[dataset]} | No waveform: {NO_WAVEFORM[dataset]}")
    size = sum(c.total() for c in totals.values())
    print("Eligible windows before training-only sampling")
    for part, c in totals.items():
        print(f"{part:10} {c.total():5} ({c.total() / size:.2%}) "
              f"N={c[builder.NORMAL]} AFib={c[builder.AFIB]} Premature={c[builder.PREMATURE]}")
    print("No overlap of known MITDB patients or AFDB record IDs across splits.")
    print("Cross-dataset patient identity cannot be verified from these IDs.")


if __name__ == "__main__":
    main()
