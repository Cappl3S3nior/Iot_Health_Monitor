from pathlib import Path
from collections import Counter

import numpy as np
import wfdb


# ============================================================
# PATH
# ============================================================

AI_DIR = Path(__file__).resolve().parent.parent

MITDB_DIR = AI_DIR / "dataset" / "mitdb"
AFDB_DIR = AI_DIR / "dataset" / "afdb"


# ============================================================
# SETTINGS
# ============================================================

WINDOW_SECONDS_LIST = [5, 10, 20]

# Chỉ lấy tối đa số giây này ở mỗi record để prototype nhanh.
# Sau này khi làm dataset thật sẽ xử lý toàn bộ record.
MAX_SECONDS_PER_RECORD = 600


# ============================================================
# LABEL DEFINITIONS
# ============================================================

PREMATURE_SYMBOLS = {
    "A",   # Atrial premature beat
    "a",   # Aberrated atrial premature beat
    "J",   # Nodal premature beat
    "S",   # Supraventricular premature beat
    "V",   # Premature ventricular contraction
}


# ============================================================
# READ MIT-BIH
# ============================================================

print("=" * 70)
print("READING MIT-BIH")
print("=" * 70)

mit_records = sorted(MITDB_DIR.glob("*.hea"))

if not mit_records:
    raise FileNotFoundError(
        f"Không tìm thấy MIT-BIH record trong {MITDB_DIR}"
    )

mit_record_paths = [
    path.with_suffix("")
    for path in mit_records
]

print(f"Found {len(mit_record_paths)} MIT-BIH records")


# ============================================================
# READ AFDB
# ============================================================

print("\n" + "=" * 70)
print("READING AFDB")
print("=" * 70)

afdb_records = sorted(AFDB_DIR.glob("*.hea"))

if not afdb_records:
    raise FileNotFoundError(
        f"Không tìm thấy AFDB record trong {AFDB_DIR}"
    )

afdb_record_paths = [
    path.with_suffix("")
    for path in afdb_records
]

print(f"Found {len(afdb_record_paths)} AFDB records")


# ============================================================
# HELPER:
# BUILD AFIB INTERVALS
# ============================================================

def get_afib_intervals(record, annotation):
    """
    Tạo các khoảng thời gian AFib từ rhythm annotations.

    Chỉ xử lý các annotation có aux_note bắt đầu bằng '('
    vì đây là rhythm annotation trong AFDB.
    """

    rhythm_annotations = []

    for sample, aux in zip(
        annotation.sample,
        annotation.aux_note
    ):

        if aux is None:
            continue

        aux = aux.strip()

        if aux.startswith("("):
            rhythm_annotations.append(
                (sample, aux)
            )

    intervals = []

    for i, (start, rhythm) in enumerate(rhythm_annotations):

        if rhythm != "(AFIB":
            continue

        # Tìm rhythm annotation tiếp theo
        if i + 1 < len(rhythm_annotations):

            end = rhythm_annotations[i + 1][0]

        else:

            end = record.sig_len

        intervals.append(
            (start, end)
        )

    return intervals


# ============================================================
# HELPER:
# WINDOW OVERLAPS AFIB
# ============================================================

def window_overlaps_afib(
    start,
    end,
    afib_intervals
):
    """
    Trả về:
        True  -> window có AFib
        False -> không có AFib
    """

    for afib_start, afib_end in afib_intervals:

        overlap_start = max(start, afib_start)
        overlap_end = min(end, afib_end)

        if overlap_start < overlap_end:
            return True

    return False


# ============================================================
# HELPER:
# AFIB COVERAGE
# ============================================================

def afib_coverage(
    start,
    end,
    afib_intervals
):
    """
    Tính phần trăm thời gian của window nằm trong AFib.
    """

    window_length = end - start

    if window_length <= 0:
        return 0.0

    overlap = 0

    for afib_start, afib_end in afib_intervals:

        overlap_start = max(start, afib_start)
        overlap_end = min(end, afib_end)

        if overlap_start < overlap_end:

            overlap += (
                overlap_end - overlap_start
            )

    return overlap / window_length


# ============================================================
# HELPER:
# COUNT PREMATURE BEATS
# ============================================================

def get_premature_samples(
    annotation
):
    """
    Trả về sample index của các premature beats.
    """

    samples = []

    for sample, symbol in zip(
        annotation.sample,
        annotation.symbol
    ):

        if symbol in PREMATURE_SYMBOLS:

            samples.append(sample)

    return samples


# ============================================================
# HELPER:
# COUNT BEATS IN WINDOW
# ============================================================

BEAT_SYMBOLS = {
    "N",
    "L",
    "R",
    "B",
    "A",
    "a",
    "J",
    "S",
    "V",
    "F",
    "[",
    "]",
    "e",
    "j",
    "E",
    "/",
    "f",
    "Q",
}


def count_beats(
    annotation,
    start,
    end
):

    count = 0

    for sample, symbol in zip(
        annotation.sample,
        annotation.symbol
    ):

        if sample < start:
            continue

        if sample >= end:
            break

        if symbol in BEAT_SYMBOLS:

            count += 1

    return count


# ============================================================
# PROCESS ONE MIT-BIH RECORD
# ============================================================

def analyze_mit_record(
    record_path,
    window_seconds
):

    record = wfdb.read_record(
        str(record_path)
    )

    annotation = wfdb.read_annotations(
        str(record_path),
        annotator="atr"
    )

    fs = record.fs

    window_samples = int(
        window_seconds * fs
    )

    max_samples = min(
        record.sig_len,
        int(MAX_SECONDS_PER_RECORD * fs)
    )

    premature_samples = get_premature_samples(
        annotation
    )

    labels = []
    beat_counts = []

    for start in range(
        0,
        max_samples,
        window_samples
    ):

        end = start + window_samples

        if end > max_samples:
            break

        premature_count = sum(
            start <= sample < end
            for sample in premature_samples
        )

        beat_count = count_beats(
            annotation,
            start,
            end
        )

        if premature_count > 0:

            label = "Premature"

        else:

            label = "Normal"

        labels.append(label)
        beat_counts.append(beat_count)

    return {
        "labels": labels,
        "beat_counts": beat_counts,
    }


# ============================================================
# PROCESS ONE AFDB RECORD
# ============================================================

def analyze_afdb_record(
    record_path,
    window_seconds
):

    record = wfdb.read_record(
        str(record_path)
    )

    annotation = wfdb.read_annotations(
        str(record_path),
        annotator="atr"
    )

    fs = record.fs

    window_samples = int(
        window_seconds * fs
    )

    max_samples = min(
        record.sig_len,
        int(MAX_SECONDS_PER_RECORD * fs)
    )

    afib_intervals = get_afib_intervals(
        record,
        annotation
    )

    labels = []
    beat_counts = []
    coverages = []

    for start in range(
        0,
        max_samples,
        window_samples
    ):

        end = start + window_samples

        if end > max_samples:
            break

        coverage = afib_coverage(
            start,
            end,
            afib_intervals
        )

        beat_count = count_beats(
            annotation,
            start,
            end
        )

        # Prototype labeling:
        #
        # Any AFib overlap -> AFib
        #
        # Lưu ý:
        # Đây CHƯA phải label rule cuối cùng.
        if coverage > 0:

            label = "AFib"

        else:

            label = "Normal"

        labels.append(label)
        beat_counts.append(beat_count)
        coverages.append(coverage)

    return {
        "labels": labels,
        "beat_counts": beat_counts,
        "coverages": coverages,
    }


# ============================================================
# MAIN ANALYSIS
# ============================================================

all_results = {}


for window_seconds in WINDOW_SECONDS_LIST:

    print("\n")
    print("=" * 70)
    print(
        f"WINDOW = {window_seconds} SECONDS"
    )
    print("=" * 70)

    result = {
        "MIT-BIH": Counter(),
        "AFDB": Counter(),
        "MIT_beats": [],
        "AFDB_beats": [],
        "AFDB_coverages": [],
    }

    # --------------------------------------------------------
    # MIT-BIH
    # --------------------------------------------------------

    print("\nProcessing MIT-BIH...")

    for record_path in mit_record_paths:

        try:

            data = analyze_mit_record(
                record_path,
                window_seconds
            )

            result["MIT-BIH"].update(
                data["labels"]
            )

            result["MIT_beats"].extend(
                data["beat_counts"]
            )

        except Exception as e:

            print(
                f"ERROR {record_path.name}: {e}"
            )

    # --------------------------------------------------------
    # AFDB
    # --------------------------------------------------------

    print("Processing AFDB...")

    for record_path in afdb_record_paths:

        try:

            data = analyze_afdb_record(
                record_path,
                window_seconds
            )

            result["AFDB"].update(
                data["labels"]
            )

            result["AFDB_beats"].extend(
                data["beat_counts"]
            )

            result["AFDB_coverages"].extend(
                data["coverages"]
            )

        except Exception as e:

            print(
                f"ERROR {record_path.name}: {e}"
            )

    all_results[window_seconds] = result

    # ========================================================
    # PRINT RESULTS
    # ========================================================

    print("\n--- MIT-BIH ---")

    mit_total = sum(
        result["MIT-BIH"].values()
    )

    for label in [
        "Normal",
        "Premature"
    ]:

        count = result["MIT-BIH"][label]

        percentage = (
            count / mit_total * 100
            if mit_total > 0
            else 0
        )

        print(
            f"{label:12}: "
            f"{count:8} "
            f"({percentage:6.2f}%)"
        )

    print(
        f"Total        : {mit_total}"
    )

    print("\n--- AFDB ---")

    af_total = sum(
        result["AFDB"].values()
    )

    for label in [
        "Normal",
        "AFib"
    ]:

        count = result["AFDB"][label]

        percentage = (
            count / af_total * 100
            if af_total > 0
            else 0
        )

        print(
            f"{label:12}: "
            f"{count:8} "
            f"({percentage:6.2f}%)"
        )

    print(
        f"Total        : {af_total}"
    )

    # ========================================================
    # BEATS / WINDOW
    # ========================================================

    all_beats = (
        result["MIT_beats"]
        + result["AFDB_beats"]
    )

    if all_beats:

        print("\n--- HEARTBEATS / WINDOW ---")

        print(
            f"Mean         : "
            f"{np.mean(all_beats):.2f}"
        )

        print(
            f"Median       : "
            f"{np.median(all_beats):.2f}"
        )

        print(
            f"Min          : "
            f"{np.min(all_beats)}"
        )

        print(
            f"Max          : "
            f"{np.max(all_beats)}"
        )

    # ========================================================
    # AFIB COVERAGE
    # ========================================================

    coverages = result["AFDB_coverages"]

    if coverages:

        partial = sum(
            0 < x < 1
            for x in coverages
        )

        full = sum(
            x >= 0.999999
            for x in coverages
        )

        zero = sum(
            x == 0
            for x in coverages
        )

        print("\n--- AFIB COVERAGE ---")

        print(
            f"No AFib       : {zero}"
        )

        print(
            f"Partial AFib  : {partial}"
        )

        print(
            f"Full AFib     : {full}"
        )

        print(
            f"Total         : {len(coverages)}"
        )


# ============================================================
# FINAL COMPARISON
# ============================================================

print("\n\n")
print("=" * 70)
print("FINAL COMPARISON")
print("=" * 70)

print(
    f"{'Window':>8} | "
    f"{'MIT Normal':>10} | "
    f"{'MIT Prem.':>10} | "
    f"{'AFDB Normal':>11} | "
    f"{'AFDB AFib':>10}"
)

print("-" * 70)

for window_seconds in WINDOW_SECONDS_LIST:

    result = all_results[window_seconds]

    print(
        f"{window_seconds:>6}s | "
        f"{result['MIT-BIH']['Normal']:>10} | "
        f"{result['MIT-BIH']['Premature']:>10} | "
        f"{result['AFDB']['Normal']:>11} | "
        f"{result['AFDB']['AFib']:>10}"
    )

print("\nDone.")