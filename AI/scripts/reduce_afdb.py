"""So sánh tập đại diện AFDB bằng python -m AI.scripts.reduce_afdb."""

from collections import Counter, defaultdict
from hashlib import sha256
import json

import numpy as np
from scipy.signal import correlate
from scipy.stats import ks_2samp

from AI.preprocessing.augment_ecg import shift_context
from AI.scripts import build_dataset as b
from AI.scripts.split_dataset import group_id, records_for, validate_groups


def estimate_peak_offset(x, positions, peaks):
    """Ước lượng độ lệch lớn của QRS chỉ để chọn mẫu, không sửa nhãn nhịp nền.

    Chỉ dùng khi ba đoạn liên tục 60 s ở ba phần khác nhau của record
    đều cho đỉnh tương quan mạnh và có độ trễ nhất quán trong 40 ms.
    """
    offsets = []
    span = 3000  # Tìm trong khoảng +/-12 giây trên lưới 250 Hz.
    for segment in np.array_split(np.arange(len(x)), 3):
        if len(segment) < 6:
            return 0
        mid = len(segment) // 2
        local = segment[mid-3:mid+3]
        if np.any(np.diff(positions[local]) != b.WINDOW_SAMPLES):
            return 0
        start = positions[local[0]]
        signal = np.abs(x[local].ravel()).astype(float)
        q = peaks[(peaks >= start + span) & (peaks < start + len(signal) - span)] - start
        if len(q) < 18:
            return 0
        marks = np.zeros_like(signal)
        marks[q] = 1
        clipped = np.minimum(signal, np.percentile(signal, 99.5))
        score = correlate(clipped, marks, method="fft")
        center = len(signal) - 1
        line = score[center-span:center+span+1]
        if line.max() <= 1.6 * line[span-18:span+19].max():
            return 0
        offsets.append(int(np.argmax(line)) - span)
    return int(np.median(offsets)) if np.ptp(offsets) <= 10 else 0


def development_records(dataset):
    records = records_for(dataset, "train") + records_for(dataset, "validation")
    if set(records).intersection(records_for(dataset, "test")):
        raise ValueError("Development overlaps test")
    return records


# def load_data(dataset, part):
def load_data(dataset, part, *, development=False):
    """Đọc đúng split từ dữ liệu gốc, giữ nguyên bộ lọc B và luật gán nhãn."""
    folder = b.DATASET_DIR / dataset
    validate_groups(dataset, (folder / "RECORDS").read_text().split())
    chunks, rows = [], []
    if development and part != "train":
        raise ValueError("Development refit requires train mode")
    # for rid in records_for(dataset, part):
    for rid in (development_records(dataset) if development else records_for(dataset, part)):
        path = folder / rid
        x, y, meta, _ = b.build_record(dataset, path)
        ann = b.wfdb.read_annotations(str(path), annotator="atr")
        changes = np.array([t for t, _ in b.rhythm_changes(ann)])
        fs = 360 if dataset == "mitdb" else 250
        peaks = None
        if dataset == "afdb" and part == "train":
            ext = "qrsc" if path.with_suffix(".qrsc").exists() else "qrs"
            peaks = b.wfdb.read_annotations(str(path), annotator=ext).sample.astype(np.int64)
            starts = np.array([row["start_sec"] * fs for row in meta])
            lag = estimate_peak_offset(x, starts, peaks)
            if lag:
                print(f"{rid}: estimated QRS offset {lag} samples for training selection only")
                peaks = peaks + lag
        for label, row in zip(y, meta):
            start = row["start_sec"] * fs
            episode = int(np.searchsorted(changes, start, side="right") - 1)
            tags = json.loads(row["annotations"]) if dataset == "mitdb" else {}
            row.update(part=part, label=int(label), domain=int(dataset == "afdb"),
                       patient=group_id(dataset, rid), episode=(rid, episode),
                       beats=set(tags) & b.PREMATURE_BEATS,
                       premature_count=sum(tags.get(k, 0) for k in b.PREMATURE_BEATS))
            if peaks is not None:
                lo, hi = np.searchsorted(peaks, [start, start + b.WINDOW_SAMPLES])
                row["peaks"] = peaks[lo:hi] - start
        if part == "train":
            shift_context(x, meta, ann, fs)
        chunks.append(x)
        rows.extend(meta)
    return np.concatenate(chunks), rows


def unit(x):
    centered = x - x.mean(axis=-1, keepdims=True)
    return centered / np.maximum(np.linalg.norm(centered, axis=-1, keepdims=True), 1e-9)


def describe(signal, peaks):
    """Mô tả cửa sổ bằng RR, QRS trung vị, biên độ và tỷ lệ năng lượng theo dải."""
    rr = np.diff(peaks) / 250
    hr = cv = rmssd = np.nan
    group, patterns = None, set()
    if len(rr) >= 3 and rr.mean() > 0:
        hr, cv = 60 / rr.mean(), rr.std() / rr.mean()
        rmssd = np.sqrt(np.mean(np.diff(rr) ** 2))
        group = (int(hr // 10), int(cv * 20))
        steps = (rr * 10).astype(int).tolist()
        patterns = set(zip(steps, steps[1:], steps[2:]))
    peaks = peaks[(peaks >= 45) & (peaks < len(signal) - 58)]
    template = np.zeros(65, dtype=np.float32)
    consistency = np.nan
    if group is not None and len(peaks) >= 2:
        local = signal[peaks[:, None] + np.arange(-18, 19)]
        centers = peaks + np.argmax(abs(local - np.median(local, axis=1, keepdims=True)), axis=1) - 18
        beats = unit(signal[centers[:, None] + np.arange(-25, 40)])
        template = unit(np.median(beats, axis=0))
        consistency = np.mean(beats @ template)
    power = abs(np.fft.rfft(signal * np.hanning(signal.size))) ** 2
    total = power[5:401].sum() + 1e-18
    bands = [(5, 40), (40, 90), (90, 150), (150, 250), (250, 401), (401, 801)]
    spectrum = [10 * np.log10((power[a:z].sum() + 1e-18) / total) for a, z in bands]
    return group, patterns, template, [hr, cv, rmssd, signal.std(), np.ptp(signal),
                                       consistency, *spectrum]


class AFDBSelector:
    """Chỉ tính thống kê từ AFDB train. Chỉ số trả về trỏ vào mảng ban đầu."""

    # def __init__(self, x, rows):
    def __init__(self, x, rows, *, development=False, cache=None):
        permitted = development_records("afdb") if development else records_for("afdb", "train")
        if len(x) != len(rows) or not rows:
            raise ValueError("Invalid training data")
        self.rows = rows
        self.episodes = defaultdict(list)
        self.groups, self.patterns = {}, {}
        self.templates = np.zeros((len(rows), 65), dtype=np.float32)
        features = np.full((len(rows), 12), np.nan)
        seen = set()
        for i, row in enumerate(rows):
            if (row["part"] != "train" or row["dataset"] != "afdb" or row["label"] != b.AFIB
                    # or row["record"] not in records_for("afdb", "train")):
                    or row["record"] not in permitted):
                raise ValueError("Only AFDB training AFib windows are allowed")
            key = sha256(x[i].tobytes()).digest()
            if key in seen:
                continue
            seen.add(key)
            self.episodes[row["episode"]].append(i)
            # result = describe(x[i, :, 0], row["peaks"])
            if cache is not None and key in cache:
                result = cache[key]
            else:
                result = describe(x[i, :, 0], row["peaks"])
                if cache is not None:
                    cache[key] = result
            self.groups[i], self.patterns[i], self.templates[i], features[i] = result

        self.ids = list(self.groups)
        self.features = features
        p25, median, p75 = np.nanpercentile(features, [25, 50, 75], axis=0)
        z = np.nan_to_num(np.clip((features - median) / np.maximum(p75 - p25, .001), -3, 3))
        self.vectors = np.column_stack((4 * self.templates, .45 * z)).astype(np.float32)
        self.strata = np.column_stack((
            features[:, 3] <= np.nanpercentile(features[:, 3], 5),
            features[:, -1] >= np.nanpercentile(features[:, -1], 99),
            np.isnan(features[:, 0]), features[:, 1] <= median[1],
        )).astype(float)
        self.required = {ep: self._required(ids) for ep, ids in self.episodes.items()}

    def _required(self, ids):
        # Bao phủ nhóm HR/CV, kể cả thiếu RR, và từng khoảng 10 phút trong cơn.
        bins = defaultdict(list)
        for i in ids:
            bins[self.groups[i]].append(i)
        def block(i):
            return self.rows[i]["start_sec"] // 600

        keep, visits = set(), Counter()
        for group in sorted(bins.values(), key=len):
            i = min(group, key=lambda j: visits[block(j)])
            keep.add(i)
            visits[block(i)] += 1
        for i in ids:
            if not visits[block(i)]:
                keep.add(i)
                visits[block(i)] += 1
        return keep

    def _allocate(self, size):
        if size not in (4500, 6750):
            raise ValueError("Choose 4500 or 6750 windows")
        epochs = size // 150
        quota = {k: len(v) for k, v in self.required.items()}
        records = Counter()
        for (rid, _), n in quota.items():
            records[rid] += n
        if (sum(quota.values()) > size or max(records.values()) > 32 * epochs
                or max(quota.values()) > 16 * epochs):
            raise ValueError("Mandatory coverage exceeds sampling limits")
        # Phân bổ phần còn lại theo số cửa sổ khả dụng, giữ trần theo cơn và record.
        while sum(quota.values()) < size:
            room = {k: len(v) - quota[k] for k, v in self.episodes.items()
                    if quota[k] < min(len(v), 16 * epochs) and records[k[0]] < 32 * epochs}
            if not room:
                raise ValueError("Insufficient independent windows for this budget")
            remaining = size - sum(quota.values())
            fraction = remaining / sum(room.values())
            for k, n in sorted(room.items(), key=lambda item: -item[1]):
                add = min(n, max(1, round(n * fraction)), 16 * epochs - quota[k],
                          32 * epochs - records[k[0]], remaining)
                quota[k] += add
                records[k[0]] += add
                remaining -= add
        return quota

    def _select_episode(self, ep, count):
        ids = self.episodes[ep]
        if len(ids) == count:
            return ids
        required = self.required[ep]
        other = [i for i in ids if i not in required]
        spaced = (count - len(required)) // 4
        chosen = sorted(required) + [other[(2*j + 1)*len(other)//(2*spaced)] for j in range(spaced)]
        if len(chosen) == count:
            return chosen
        w, selected = self.vectors[ids], self.vectors[chosen]
        dist = ((w*w).sum(1)[:, None] + (selected*selected).sum(1) - 2 * w @ selected.T)
        closest = np.maximum(0, dist.min(axis=1))
        taken = np.isin(ids, chosen)
        strata = self.strata[ids]
        target = strata.mean(axis=0) * count
        unseen = defaultdict(list)
        for j, i in enumerate(ids):
            for pattern in self.patterns[i]:
                unseen[pattern].append(j)
        for i in chosen:
            for pattern in self.patterns[i]:
                unseen.pop(pattern, None)
        gain = np.zeros(len(ids))
        def weight(indices):
            return 1 + (len(indices) >= 5) + (len(indices) >= 10)

        for indices in unseen.values():
            gain[indices] += weight(indices)
        # Ưu tiên chuỗi RR mới, dạng QRS xa nhất và nhóm tín hiệu còn thiếu.
        while len(chosen) < count:
            deficit = np.clip(target - strata[taken].sum(axis=0), 0, 1)
            score = np.minimum(5, np.sqrt(closest)) + .75 * gain
            score += (strata * (deficit * [9, 5, 4, 2])).sum(axis=1)
            score[taken] = -1
            j = int(score.argmax())
            taken[j] = True
            chosen.append(ids[j])
            for pattern in self.patterns[ids[j]]:
                indices = unseen.pop(pattern, None)
                if indices:
                    gain[indices] -= weight(indices)
            delta = w - w[j]
            closest = np.minimum(closest, np.einsum("ij,ij->i", delta, delta))
        return sorted(chosen)

    def select(self, size=4500):
        chosen = []
        for ep, n in self._allocate(size).items():
            chosen.extend(self._select_episode(ep, n))
        if len(set(chosen)) != size:
            raise RuntimeError("Incorrect selection size")
        return np.asarray(chosen)

    def report(self, selected):
        def counts(ids):
            return Counter((self.rows[i]["episode"], p) for i in ids for p in self.patterns[i])

        full, reduced = counts(self.ids), counts(selected)
        frequent = {k for k, v in full.items() if v >= 10}
        groups = {(self.rows[i]["episode"], self.groups[i]) for i in selected if self.groups[i]}
        blocks = {(self.rows[i]["episode"], self.rows[i]["start_sec"] // 600) for i in selected}
        mask = np.zeros(len(self.rows), dtype=bool)
        mask[selected] = True
        missing, eligible = 0, 0
        for rid in records_for("afdb", "train"):
            ids = np.array([i for i in self.ids if self.rows[i]["record"] == rid
                            and self.templates[i].any()], dtype=int)
            omitted = ids[~mask[ids]]
            keep = self.templates[ids[mask[ids]]]
            eligible += len(omitted)
            for pos in range(0, len(omitted), 256):
                part = self.templates[omitted[pos:pos + 256]]
                missing += int(((part @ keep.T).max(1) < .95).sum()) if len(keep) else len(part)
        print(f"n={len(selected)} episodes={len({self.rows[i]['episode'] for i in selected})} "
              f"HR/CV={len(groups)} blocks={len(blocks)} RR={len(reduced)}/{len(full)} "
              f"frequent_RR={len(frequent.intersection(reduced))}/{len(frequent)} "
              f"QRS_below_0.95={missing}/{eligible} "
              f"low_amp/high_freq/missing_RR={self.strata[selected, :3].sum(0).astype(int)}")
        print("KS (HR, CV, RMSSD, amplitude):", [
            round(float(ks_2samp(col[self.ids], col[selected], nan_policy="omit",
                                 method="asymp").statistic), 4) for col in self.features.T[:4]])


if __name__ == "__main__":
    selector = AFDBSelector(*load_data("afdb", "train"))
    print("Exact duplicates removed:", len(selector.rows) - len(selector.ids))
    selector.report(selector.ids)
    for budget in (4500, 6750):
        selector.report(selector.select(budget))
