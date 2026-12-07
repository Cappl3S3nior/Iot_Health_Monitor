from pathlib import Path
# from collections import Counter
# from math import gcd

import numpy as np
import matplotlib.pyplot as plt
import wfdb
# from scipy.signal import resample_poly


# ============================================================
# PATH
# ============================================================

AI_DIR = Path(__file__).resolve().parent.parent

MITDB_DIR = AI_DIR / "dataset" / "mitdb"
AFDB_DIR = AI_DIR / "dataset" / "afdb"


# ============================================================
# SETTINGS
# ============================================================

# TARGET_FS = 250

# WINDOW_SECONDS = 5
WINDOW_SECONDS = 10
# WINDOW_SAMPLES = TARGET_FS * WINDOW_SECONDS


# ============================================================
# READ MIT-BIH RECORD 100
# ============================================================

mit_record_path = MITDB_DIR / "100"

mit_record = wfdb.read_record(str(mit_record_path))

mit_annotation = wfdb.read_annotations(
    str(mit_record_path),
    annotator="atr"
)

print("MIT-BIH record:", mit_record_path.name)
print("Original sampling rate:", mit_record.fs)
print("Signal shape:", mit_record.p_signal.shape)


# ============================================================
# READ AFDB FIRST RECORD
# ============================================================

# afdb_records = sorted(AFDB_DIR.glob("*.hea"))
afdb_records = sorted(
    path for path in AFDB_DIR.glob("*.hea")
    if path.with_suffix(".dat").is_file() and path.with_suffix(".atr").is_file()
)

if not afdb_records:
    raise FileNotFoundError(
        "Không tìm thấy record nào trong AI/dataset/afdb/"
    )

af_record_path = afdb_records[0].with_suffix("")

af_record = wfdb.read_record(str(af_record_path))

af_annotation = wfdb.read_annotations(
    str(af_record_path),
    annotator="atr"
)

print("\nAFDB record:", af_record_path.name)
print("Original sampling rate:", af_record.fs)
print("Signal shape:", af_record.p_signal.shape)


# ============================================================
# CHECK SAMPLING RATE
# ============================================================

# if mit_record.fs != TARGET_FS:
#     print(
#         f"\nWARNING: MIT-BIH is {mit_record.fs} Hz, "
#         f"not {TARGET_FS} Hz."
#     )
mit_fs = int(mit_record.fs)
# rate_gcd = gcd(TARGET_FS, mit_fs)
# mit_signal = resample_poly(
#     mit_record.p_signal[:, 0],
#     up=TARGET_FS // rate_gcd,
#     down=mit_fs // rate_gcd,
# )
af_fs = int(af_record.fs)
mit_signal = mit_record.p_signal[:, 0]
mit_window_samples = mit_fs * WINDOW_SECONDS
af_window_samples = af_fs * WINDOW_SECONDS
af_signal = af_record.p_signal[:, 0]

# if af_record.fs != TARGET_FS:
    # print(
    #     f"WARNING: AFDB is {af_record.fs} Hz, "
    #     f"not {TARGET_FS} Hz."
    # )
#     raise ValueError(
#         f"AFDB record {af_record_path.name}: expected {TARGET_FS} Hz, got {af_record.fs} Hz"
#     )


# ============================================================
# SHOW AFDB RHYTHM ANNOTATIONS
# ============================================================

print("\n=== AFDB RHYTHM ANNOTATIONS ===")

for i in range(min(30, len(af_annotation.sample))):

    sample = af_annotation.sample[i]
    symbol = af_annotation.symbol[i]
    aux = af_annotation.aux_note[i]

    time_sec = sample / af_record.fs

    print(
        f"{i:3}: "
        f"time={time_sec:8.2f}s | "
        f"symbol={symbol!r} | "
        f"aux={aux!r}"
    )


# ============================================================
# FIND AFIB INTERVALS
# ============================================================

afib_intervals = []

current_afib_start = None

for i in range(len(af_annotation.sample)):

    sample = af_annotation.sample[i]
    # aux = af_annotation.aux_note[i]
    aux = af_annotation.aux_note[i].rstrip("\x00")

    # Rhythm annotations are stored in aux_note.
    if af_annotation.symbol[i] != "+" or not aux.startswith("("):
        continue
    if aux == "(AFIB":

        # current_afib_start = sample
        if current_afib_start is None:
            current_afib_start = sample

    elif current_afib_start is not None:

        # Any new rhythm annotation ends previous AFib interval.
        afib_intervals.append(
            (
                current_afib_start,
                sample
            )
        )

        current_afib_start = None


# If AFib continues until the end of the record
if current_afib_start is not None:

    afib_intervals.append(
        (
            current_afib_start,
            af_record.sig_len
        )
    )


print("\n=== AFIB INTERVALS ===")

for start, end in afib_intervals:

    print(
        f"{start / af_record.fs:.2f}s "
        f"-> "
        f"{end / af_record.fs:.2f}s"
    )


# ============================================================
# MIT-BIH PREMATURE BEAT SYMBOLS
# ============================================================

PREMATURE_SYMBOLS = {
    "A",   # Atrial premature beat
    # "a",   # Aberrated atrial premature beat
    # "J",   # Nodal premature beat
    # "S",   # Supraventricular premature beat
    "V",   # Premature ventricular contraction
}
VALID_MIT_BEATS = PREMATURE_SYMBOLS | {"N"}
MIT_METADATA_SYMBOLS = {"+", "~", '"'}

mit_rhythm_markers = []
for sample, symbol, note in zip(
    mit_annotation.sample, mit_annotation.symbol, mit_annotation.aux_note
):
    note = note.rstrip("\x00")
    if symbol == "+" and note.startswith("("):
        if not mit_rhythm_markers or note != mit_rhythm_markers[-1][1]:
            mit_rhythm_markers.append((int(sample), note))

mit_normal_intervals = [
    (start, end)
    for (start, note), (end, _) in zip(
        mit_rhythm_markers, mit_rhythm_markers[1:] + [(mit_record.sig_len, "")]
    )
    if note == "(N"
]


# ============================================================
# CHECK WHETHER A WINDOW FITS INSIDE A RHYTHM INTERVAL
# ============================================================

# def window_overlaps_afib(start, end, intervals):
# def window_is_within_interval(start, end, intervals, interval_scale=1):
def window_is_within_interval(start, end, intervals):

    # for afib_start, afib_end in intervals:
    for interval_start, interval_end in intervals:

        # if start < afib_end and end > afib_start:
        # if interval_start * interval_scale <= start < end <= interval_end * interval_scale:
        if interval_start <= start < end <= interval_end:
            return True

    return False


# ============================================================
# CHECK WHETHER WINDOW CONTAINS PREMATURE BEAT
# ============================================================

def window_contains_premature(
    start,
    end,
    annotation
):

    for sample, symbol in zip(
        annotation.sample,
        annotation.symbol
    ):

        if sample < start:
            continue

        if sample >= end:
            break

        if symbol in PREMATURE_SYMBOLS:
            return True

    return False


# ============================================================
# LABEL MIT-BIH WINDOW
# ============================================================

def label_mit_window(
    start,
    end,
    annotation
):

    # if window_contains_premature(
    #     start,
    #     end,
    #     annotation
    # ):
    # Compare boundaries on the same time axis before selecting original annotations.
    # start_scaled = start * mit_fs
    # end_scaled = end * mit_fs
    # if not window_is_within_interval(
    #     start_scaled, end_scaled, mit_normal_intervals, TARGET_FS
    # ):
    #     return None

    # first_sample = (start_scaled + TARGET_FS - 1) // TARGET_FS
    # stop_sample = (end_scaled + TARGET_FS - 1) // TARGET_FS
    # left, right = np.searchsorted(annotation.sample, [first_sample, stop_sample])
    if not window_is_within_interval(start, end, mit_normal_intervals):
        return None

    left, right = np.searchsorted(annotation.sample, [start, end])
    beats = set(annotation.symbol[left:right]) - MIT_METADATA_SYMBOLS
    if not beats or not beats <= VALID_MIT_BEATS:
        return None

    # if window_contains_premature(first_sample, stop_sample, annotation):
    if window_contains_premature(start, end, annotation):

        return "Premature"

    return "Normal"


# ============================================================
# LABEL AFDB WINDOW
# ============================================================

def label_afdb_window(
    start,
    end,
    afib_intervals
):

    # if window_overlaps_afib(
    if window_is_within_interval(
        start,
        end,
        afib_intervals
    ):

        return "AFib"

    # return "Normal"
    return None


# ============================================================
# CREATE SAMPLE WINDOWS
# ============================================================

sample_windows = []


# ------------------------------------------------------------
# MIT-BIH: first few 10-second windows from the first normal rhythm marker
# ------------------------------------------------------------

first_normal_sample = mit_normal_intervals[0][0] if mit_normal_intervals else 0
# mit_preview_start = (first_normal_sample * TARGET_FS + mit_fs - 1) // mit_fs
mit_preview_start = first_normal_sample
# mit_preview_end = min(len(mit_signal), mit_preview_start + 30 * TARGET_FS)
mit_preview_end = min(len(mit_signal), mit_preview_start + 30 * mit_fs)
for start in range(
    # 0,
    mit_preview_start,
    # min(mit_record.sig_len, 30 * int(mit_record.fs)),
    # mit_preview_end - WINDOW_SAMPLES + 1,
    # WINDOW_SAMPLES
    mit_preview_end - mit_window_samples + 1,
    mit_window_samples
):

    # end = start + WINDOW_SAMPLES
    end = start + mit_window_samples

    # if end > mit_record.sig_len:
    #     break

    label = label_mit_window(
        start,
        end,
        mit_annotation
    )
    if label is None:
        continue

    sample_windows.append(
        {
            "dataset": "MIT-BIH",
            "record": mit_record_path.name,
            "start": start,
            "end": end,
            # "label": label
            "label": label,
            "fs": mit_fs,
            "ecg": mit_signal[start:end, np.newaxis],
        }
    )


# ------------------------------------------------------------
# AFDB: first few 10-second windows inside an AFib interval
# ------------------------------------------------------------

afib_preview = next(
    # ((start, end) for start, end in afib_intervals if end - start >= WINDOW_SAMPLES),
    ((start, end) for start, end in afib_intervals if end - start >= af_window_samples),
    None,
)
if afib_preview is None:
    raise ValueError(
        f"AFDB record {af_record_path.name} has no complete {WINDOW_SECONDS}s AFib window"
    )

afib_preview_start, afib_preview_end = afib_preview
# afib_preview_end = min(afib_preview_end, afib_preview_start + 30 * TARGET_FS)
afib_preview_end = min(afib_preview_end, afib_preview_start + 30 * af_fs)
for start in range(
    # 0,
    # min(af_record.sig_len, 30 * int(af_record.fs)),
    afib_preview_start,
    # afib_preview_end - WINDOW_SAMPLES + 1,
    # WINDOW_SAMPLES
    afib_preview_end - af_window_samples + 1,
    af_window_samples
):

    # end = start + WINDOW_SAMPLES
    end = start + af_window_samples

    # if end > af_record.sig_len:
    #     break

    label = label_afdb_window(
        start,
        end,
        afib_intervals
    )
    if label is None:
        continue

    sample_windows.append(
        {
            "dataset": "AFDB",
            "record": af_record_path.name,
            "start": start,
            "end": end,
            # "label": label
            "label": label,
            "fs": af_fs,
            "ecg": af_signal[start:end, np.newaxis],
        }
    )


# ============================================================
# PRINT SAMPLE WINDOWS
# ============================================================

print("\n=== SAMPLE WINDOWS ===")

for i, window in enumerate(sample_windows):

    print(
        f"{i:2}: "
        f"{window['dataset']:8} | "
        f"record={window['record']:8} | "
        f"{window['start']:6} -> "
        f"{window['end']:6} | "
        f"{window['fs']} Hz | "
        f"{window['ecg'].shape[0]} samples | "
        f"{window['label']}"
    )


# ============================================================
# PLOT WINDOWS
# ============================================================

for window in sample_windows:

    # if window["dataset"] == "MIT-BIH":

    #     signal = mit_record.p_signal[:, 0]

    #     fs = mit_record.fs

    # else:

    #     signal = af_record.p_signal[:, 0]

    #     fs = af_record.fs

    # start = window["start"]
    # end = window["end"]

    # ecg = signal[start:end]

    # time = np.arange(len(ecg)) / fs
    ecg = window["ecg"][:, 0]
    # time = np.arange(len(ecg)) / TARGET_FS
    time = np.arange(len(ecg)) / window["fs"]

    plt.figure(figsize=(14, 4))

    plt.plot(time, ecg)

    plt.xlabel("Time (seconds)")
    plt.ylabel("Amplitude (mV)")

    plt.title(
        f"{window['dataset']} "
        f"Record {window['record']} "
        f"| Label: {window['label']}"
    )

    plt.grid()

    plt.tight_layout()

    plt.show()
