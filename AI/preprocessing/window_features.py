"""Reference pipeline for single-lead 10 s ECG, 250 Hz. No annotation input."""

import numpy as np
from scipy.signal import butter, sosfiltfilt, find_peaks
from scipy.ndimage import uniform_filter1d
from AI.preprocessing.normalize_ecg import normalize_ecg

sos = butter(2, (6, 30), fs=250, btype="bandpass", output="sos")


CONTEXT = 300  # 1.2 s each side, same record and uninterrupted sampling only


# def encode(x):
def remove_doubles(peaks, energy):
    """Only remove a repeated weak-before-strong pattern, never an isolated pair."""
    if len(peaks) < 7:
        return peaks
    d = np.diff(peaks)
    candidates = np.flatnonzero(
        (d <= 65) & (energy[peaks[:-1]] < .42 * energy[peaks[1:]])
        & (np.r_[250, d[:-1]] > 110)
    )
    if len(candidates) < 3:
        return peaks
    gaps = d[candidates]
    matching = candidates[abs(gaps - np.median(gaps)) <= 7]
    return np.delete(peaks, matching) if len(matching) >= 3 else peaks


# def encode(x, left=None, right=None):
def encode(x, left=None, right=None, *, deduplicate=False):
    markers = []
    # z = x[:, :, 0]
    center = x[:, :, 0]
    start = CONTEXT if left is not None else 0
    z = np.concatenate([v for v in (left, center, right) if v is not None], axis=1)
    energy = uniform_filter1d(sosfiltfilt(sos, z, axis=1) ** 2, 20, axis=1)
    # heights = np.percentile(energy, 96, axis=1)
    heights = np.percentile(energy[:, start:start+2500], 96, axis=1)
    offset = np.arange(-50, 71)
    out = np.zeros((len(z), 50, 125), np.float32)
    counts = []
    for i, (e, h) in enumerate(zip(energy, heights)):
        # Search again at lower amplitude in unusually long gaps.
        peaks = find_peaks(e, distance=50, height=0.19 * h, prominence=0.10 * h)[0]
        if len(peaks) >= 3:
            m = np.median(np.diff(peaks))
            gaps = np.flatnonzero(np.diff(peaks) > 1.4 * m)
            if gaps.size:
                weak = find_peaks(
                    e, distance=50, height=0.05 * h, prominence=0.025 * h
                )[0]
                add = []
                for g in gaps:
                    d = max(55, 0.4 * m)
                    pos = weak[(weak >= peaks[g] + d) & (weak <= peaks[g + 1] - d)]
                    if len(pos):
                        add.append(pos[e[pos].argmax()])
                if add:
                    peaks = np.sort(np.r_[peaks, add])
        if deduplicate:
            peaks = remove_doubles(peaks, e)
        # if len(peaks) == 0:
        #     peaks = np.array([1250])
        # ii = np.clip(peaks[:, None] + np.arange(-16, 17), 0, 2499)
        ii = np.clip(peaks[:, None] + np.arange(-16, 17), 0, z.shape[1]-1)
        peaks = ii[np.arange(len(ii)), abs(z[i, ii]).argmax(1)]
        # markers.append(peaks)
        lo, hi = np.searchsorted(peaks, [start, start+2500])
        # Refinement can move two external candidates inward. Reject a count
        # above the firmware limit instead of overflowing the feature array.
        if hi-lo > 50:
            hi = lo
        central = peaks[lo:hi]
        markers.append(central - start)
        # Supply the missing RR only for a short-long pair centered on
        # the first/last in-window beat. Never count an external beat.
        if 4 <= len(central) < 49 and (left is not None or right is not None):
            med = np.median(np.diff(central))
            if (lo and central[0]-start < 125 and central[0]-peaks[lo-1] < .90*med
                    and central[1]-central[0] > 1.06*med):
                lo -= 1
            if (hi < len(peaks) and start+2500-central[-1] <= 125
                    and central[-1]-central[-2] < .90*med and peaks[hi]-central[-1] > 1.06*med):
                hi += 1
        peaks = peaks[lo:hi] if len(central) else np.array([start+1250])
        n = len(peaks)
        counts.append(n)
        # out[i, :n, :121] = z[i, np.clip(peaks[:, None] + offset, 0, 2499)]
        out[i, :n, :121] = z[i, np.clip(peaks[:, None] + offset, 0, z.shape[1]-1)]
        rr = np.diff(peaks) / 250.0
        med = np.median(rr) if len(rr) else 0.8
        prev = np.r_[med, rr]
        post = np.r_[rr, med]
        out[i, :n, 121:] = np.column_stack((prev, post, prev / med - 1, post / med - 1))
    return out[:, : max(counts)], counts, markers


# def extraction(x, save=None):
# def extraction(x, save=None, *, left=None, right=None):
def extraction(x, save=None, *, left=None, right=None, deduplicate=False):
    if x.ndim != 3 or x.shape[1:] != (2500, 1) or not len(x):
        raise ValueError("Expected (windows,2500,1)")
    # x = normalize_ecg(x)
    if left is not None or right is not None:
        center = x[:, :, 0].astype(float)
        mu, scale = center.mean(1, keepdims=True), center.std(1, keepdims=True).clip(1e-8)

        def side(a):
            if a is None:
                return None
            if a.shape != (len(x), CONTEXT) or not np.isfinite(a).all():
                raise ValueError("Invalid ECG context")
            return ((a - mu) / scale).astype(np.float32)

        left, right = side(left), side(right)
    x = normalize_ecg(x)
    output = []
    for i in range(0, len(x), 256):
        # batch, counts, marks = encode(x[i : i + 256])
        batch, counts, marks = encode(x[i:i+256],
            # None if left is None else left[i:i+256], None if right is None else right[i:i+256])
            None if left is None else left[i:i+256], None if right is None else right[i:i+256],
            deduplicate=deduplicate)
        if save is not None:
            save.extend(marks)
        for sig, n in zip(batch, counts):
            sig = sig[:n].astype(float)
            r = sig[1:, 121] if n >= 4 else np.ones(4)
            m = max(0.18, np.median(r))
            s = np.clip(r / m, 0.2, 3)
            short = np.maximum(0, 1 - s)
            first, second = s[:-1], s[1:]
            jumps = second - first
            p = jumps.argmax()
            residual = np.delete(s, [p, p + 1])

            def top(a):
                b = np.sort(a)
                return [b[-1], b[-2], np.mean(b), np.std(b)]

            def mad(a):
                return np.median(np.abs(a - np.median(a)))

            d = np.abs(s - 1)
            C = np.abs(s[:, None] - s[None, :])
            features = [
                m,
                np.mean(s),
                s.std(),
                mad(s),
                np.sqrt(np.mean(jumps**2)),
                np.mean(abs(jumps)),
                np.std(s[2:] - s[:-2]),
                np.mean(abs(s[2:] - s[:-2])),
                np.mean(abs(jumps) > 0.1),
                np.mean(s < 0.8),
                np.mean(s > 1.2),
                np.mean((C < 0.06)),
                np.mean((C < 0.12)),
                np.median(abs(jumps)),
                np.mean((jumps[:-1] * jumps[1:]) < 0),
                np.mean(abs(s[:-1] + s[1:] - 2)),
                np.max(d) / (np.sum(d) + 0.01),
            ]
            features += top(jumps) + top(-jumps) + top(short) + top(s - 1) + top(d)
            features += [
                first[p],
                second[p],
                first[p] / second[p],
                first[p] + second[p] - 2,
                np.min(first / second),
                np.sum((first < 0.9) & (second > 1.06)) / len(first),
                residual.std(),
                mad(residual),
                np.mean(abs(residual - 1)),
                np.max(abs(residual - 1)),
                np.max(jumps) / (0.03 + np.median(abs(jumps))),
                np.std(residual) / (0.01 + np.std(s)),
            ]
            # Extract morphology and timing without annotation or ground truth
            z = sig[:, 35:66]
            z = z - z.mean(1, keepdims=True)
            z /= np.linalg.norm(z, axis=1, keepdims=True).clip(1e-6)
            tm = np.median(z, axis=0)
            corr = z @ tm / max(np.linalg.norm(tm), 1e-6)
            dist = np.maximum(0, 1 - corr)
            morph = top(np.r_[dist, 0]) + [
                np.mean(dist > 0.25),
                np.median(dist),
                np.mean(dist > 0.1),
                min(1.0, np.linalg.norm(tm)),
            ]
            hit = dist[1:-1] if n >= 4 else np.zeros_like(first)
            ratio = first / second
            morph += [
                hit[p],
                np.max(hit * np.maximum(0, jumps)),
                np.mean((hit > 0.25) & (ratio < 0.86)),
                np.max((1 - np.minimum(1, ratio)) * hit),
            ]
            features += morph

            # Average disjoint short-long pairs, measuring how much irregularity remains.
            def correct(mask):
                active = mask.copy()
                active[1:] &= ~mask[:-1]
                loc = np.flatnonzero(active)
                changed = r.copy()
                mid = (r[loc] + r[loc + 1]) * 0.5
                changed[loc] = mid
                changed[loc + 1] = mid
                rcv = r.std() / r.mean()
                cv = changed.std() / changed.mean()
                delta = np.diff(changed) / m
                removed = np.zeros(len(r), bool)
                removed[loc] = 1
                removed[loc + 1] = 1
                bg = r[~removed]
                clean = np.median(abs(changed - np.median(changed))) / m
                result = [
                    cv,
                    rcv - cv,
                    (rcv - cv) / max(0.02, rcv),
                    np.mean(abs(delta)),
                    np.std(delta),
                    np.max(abs(delta)),
                    clean,
                    np.mean(abs(delta) > 0.1),
                    len(loc) / len(r),
                    len(bg) / len(r),
                ]
                if len(loc):
                    gaps = np.diff(loc)
                    result += [
                        np.std(first[loc]),
                        np.std(second[loc]),
                        np.mean(abs(mid / m - 1)),
                        np.std(mid / m),
                        np.mean(hit[loc]),
                        np.mean(1 - ratio[loc]),
                        np.mean(gaps == 2) if gaps.size else 0,
                        np.std(gaps) if gaps.size else 0,
                    ]
                else:
                    result += [0.0] * 8
                result += [
                    bg.std() / bg.mean() if len(bg) > 1 else 0.0,
                    float(len(bg) >= 3),
                    float(len(loc) >= 2),
                ]
                return result

            features += correct((ratio < 0.86) & (hit > 0.25))
            features += correct((ratio < 0.86) & (first < 0.95) & (second > 1.02))
            # quantify recurring waveforms and short-long sequences in a single ECG window
            if n >= 5:
                adjacent = (z[:-1] * z[1:]).sum(1).clip(-1, 1)
                skip = (z[:-2] * z[2:]).sum(1).clip(-1, 1)
                contrast = (skip - 0.5 * (adjacent[:-1] + adjacent[1:])).clip(0, 2) / 2
                shortlong = ratio < 0.86
                repeated = (contrast > 0.25) & shortlong
                step = np.diff(s)
                alt = np.mean(
                    (step[1:] * step[:-1] < 0)
                    & (abs(step[1:]) > 0.1)
                    & (abs(step[:-1]) > 0.1)
                )
                two = first + second
                # variability of each two-beat pair compared with its component RR
                paircv = two.std() / two.mean()
                cv0 = r.std() / r.mean()
                pairscore = np.mean(contrast * shortlong)
                regular = np.mean((abs(two / 2 - 1) < 0.12) & shortlong)
                mark = shortlong & (contrast > 0.18)
                temporal = correct(mark)
                extra = [
                    paircv,
                    paircv / max(0.02, cv0),
                    alt,
                    np.mean(contrast),
                    np.mean(contrast > 0.25),
                    np.mean(repeated),
                    pairscore,
                    regular,
                    temporal[0],
                    temporal[2],
                    temporal[10],
                    temporal[11],
                    temporal[16],
                    temporal[18],
                    temporal[19],
                    temporal[20],
                ]
            else:
                extra = [0.0] * 16
            features += extra

            output.append(features)
    result = np.asarray(output, np.float32)
    assert result.shape[1] == 119 and np.isfinite(result).all()
    return result
