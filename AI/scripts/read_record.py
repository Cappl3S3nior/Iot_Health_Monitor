
from collections import Counter

import wfdb
import matplotlib.pyplot as plt
from pathlib import Path

# Đường dẫn tới record 100
record_path = "dataset/mitdb/100"

# Đọc ECG signal + metadata
record = wfdb.read_record(record_path)

# Đọc annotation
annotation = wfdb.read_annotations(str(record_path), annotator="atr")

annotation_counts = Counter(annotation.symbol)
print("Total annotations:", len(annotation.symbol))
for symbol, count in annotation_counts.most_common():
    print(f"  {symbol}: {count}")

print("Sampling rate:", record.fs)
print("Channels:", record.n_sig)
print("Samples:", record.sig_len)
print("Signal shape:", record.p_signal.shape)

# Lấy ECG channel 0
ecg = record.p_signal[:, 0]

# Hiển thị 10 giây đầu tiên
duration = 10
num_samples = int(duration * record.fs)

plt.figure(figsize=(15, 5))

plt.plot(
    range(num_samples),
    ecg[:num_samples],
    label="ECG"
)

# =========================
# Plot annotations
# =========================

for sample, symbol in zip(
    annotation.sample,
    annotation.symbol
):

    # Chỉ lấy annotation trong 10 giây đầu
    if sample >= num_samples:
        break

    plt.plot(
        sample,
        ecg[sample],
        "ro"
    )

    plt.text(
        sample,
        ecg[sample] + 0.08,
        symbol,
        ha="center"
    )

plt.xlabel("Sample")
plt.ylabel("Amplitude (mV)")
plt.title("MIT-BIH Record 100 - ECG with Annotations")
plt.grid()

plt.show()