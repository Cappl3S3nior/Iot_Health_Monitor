"""Train PA3+ Adaptive using out-of-fold fusion scores on development patients only."""

import argparse
import os
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from itertools import combinations
from pathlib import Path

for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ[key] = "1"

import numpy as np
import torch
from torch.nn import functional as F
from AI.scripts import reduce_afdb as ra, build_dataset as b
from AI.models.window_model import network, transform, LABELS
from AI.models import adaptive as pa
from AI.preprocessing.adaptive_features import features
from AI.preprocessing.window_features import extraction

GROUPS = [
    "201 116 101 115 212 108",
    "210 209 119 123 117 105 104",
    "221 228 114 220 122 102",
    "203 233 100 121 205 230",
    "222 200 215 213 234 113",
]
ROOT = Path(__file__).resolve().parents[2]
FOLDS = [(i,) for i in range(5)]


def stream(ds, rid, times, full):
    """Use real adjacent windows at inference, even if training omitted a mixed rhythm."""
    path = str(b.DATASET_DIR / ds / rid)
    ann = b.wfdb.read_annotations(path, annotator="atr")
    rec = b.wfdb.read_record(path, channels=[0])
    fs = int(rec.fs)
    raw = rec.p_signal[:, 0]
    t = len(raw) // (fs * 10)
    ok = ~b.quality_mask(raw, ann, fs, t)
    x = (
        b.filter_ecg(
            b.resample_ecg(raw, fs, 250) if fs != 250 else raw, enable_notch=False
        )[: 2500 * t]
        .astype("f")
        .reshape(-1, 2500, 1)
    )
    changes = b.rhythm_changes(ann)
    ry = np.full(t, "?", dtype="<U8")
    for (q, s), (z, _) in zip(changes, changes[1:] + [(len(raw), None)]):
        ry[(q + 10 * fs - 1) // (10 * fs) : z // (10 * fs)] = s or "?"
    neg = None
    if ds == "afdb":
        stable = (ry == "(N") & ok
        mask = stable.copy()
        for shift in (-2, -1, 1, 2):
            mask &= np.roll(stable, shift)
        mask[:2] = False
        mask[-2:] = False
        ii = np.flatnonzero(mask)
        if len(ii):
            ix = ii[np.linspace(0, len(ii) - 1, min(160, len(ii))).astype(int)]
            neg = features(x[ix], live=False)
    f = np.zeros((t, 129), "f")
    count = np.zeros(t, int)
    include = ok.copy() if full else np.zeros_like(ok)
    include[times] = True
    if np.any(include & ~ok):
        raise ValueError(f"quality mismatch {rid}")
    for left, right in [(1, 1), (0, 1), (1, 0), (0, 0)]:
        ii = np.flatnonzero(
            include & (np.r_[False, ok[:-1]] == left) & (np.r_[ok[1:], False] == right)
        )
        for start in range(0, len(ii), 400):
            ix = ii[start : start + 400]
            marks = []
            f[ix] = features(
                x[ix],
                marks,
                left=x[ix - 1, -300:, 0] if left else None,
                right=x[ix + 1, :300, 0] if right else None,
            )
            count[ix] = list(map(len, marks))
    return f, count >= 4, ry, neg


def accepted(x, tm):
    """OOF calibration keeps the original detector and only consecutive accepted neighbours."""
    f = np.zeros((len(x), 119), "f")
    active = np.zeros(len(x), bool)
    for left, right in [(1, 1), (0, 1), (1, 0), (0, 0)]:
        near = np.diff(tm) == 1
        ii = np.flatnonzero(
            (np.r_[False, near] == left) & (np.r_[near, False] == right)
        )
        for start in range(0, len(ii), 400):
            i = ii[start : start + 400]
            marks = []
            f[i] = extraction(
                x[i],
                marks,
                left=x[i - 1, -300:, 0] if left else None,
                right=x[i + 1, :300, 0] if right else None,
            )
            active[i] = np.array(list(map(len, marks))) >= 4
    return f, active


def raw_features(x):
    return features(x, live=False)


def prepare(pool, cv):
    xm, rm = ra.load_data("mitdb", "train", development=True)
    print("MITDB", xm.shape, flush=True)
    xa, am = ra.load_data("afdb", "train", development=True)
    print("AFDB", xa.shape, flush=True)
    rows = rm + am
    y, d, r, p, e, tm = [
        np.asarray(v)
        for v in zip(
            *[
                (
                    a["label"],
                    a["domain"],
                    a["record"],
                    a["patient"][1],
                    a["premature_count"],
                    a["start_sec"],
                )
                for a in rows
            ]
        )
    ]
    only_a = np.array([a["beats"] == {"A"} for a in rows])
    mp = {v: k for k, g in enumerate(GROUPS) for v in g.split()}
    for j, (v, _) in enumerate(Counter(p[d == 1]).most_common()):
        mp[v] = j % 5 if j // 5 % 2 == 0 else 4 - j % 5
    fold = np.array([mp[v] for v in p])
    jobs = {}
    for ds in ("afdb", "mitdb"):
        for rid in ra.development_records(ds):
            ix = np.flatnonzero(r == rid)
            times = (tm[ix] // 10).astype(int)
            jobs[rid] = (ix, times, pool.submit(stream, ds, rid, times, cv))
    cache = {}
    trains = {}
    for k in [(), *FOLDS] + (list(combinations(range(5), 2)) if cv else []):
        mask = ~np.isin(fold, k)
        idx = np.flatnonzero(mask & (d == 1))
        selector = ra.AFDBSelector(
            xa[idx - len(rm)], [rows[j] for j in idx], development=True, cache=cache
        )
        tr = np.r_[np.flatnonzero((d == 0) & mask), idx[selector.select(4500)]]
        if set(p[tr]) & set(p[~mask]):
            raise ValueError("Patient overlap")
        trains[k] = tr
        print("Selected", len(tr), "excluding folds", k, flush=True)
    del cache, selector
    x = np.concatenate([xm, xa])
    del xm, xa
    raw = np.zeros((len(x), 129), "f")
    use = np.unique(np.concatenate(list(trains.values())))
    batch = [
        (i, pool.submit(raw_features, x[i]))
        for i in np.array_split(use, (len(use) + 399) // 400)
    ]
    old = {
        rid: pool.submit(accepted, x[ix], times) for rid, (ix, times, _) in jobs.items()
    }
    ff = np.zeros_like(raw)
    active = np.zeros(len(x), bool)
    negatives = {}
    streams = {}
    for rid, (ix, times, job) in jobs.items():
        live, ok, ry, neg = job.result()
        if neg is not None:
            negatives[rid] = neg
        if cv:
            streams[rid] = (live, ok, ry, ix, times)
        ff[ix] = live[times]
        print("Stream", rid, len(ix), "accepted", flush=True)
    for i, job in batch:
        raw[i] = job.result()
    for rid, (ix, times, _) in jobs.items():
        ff[ix, :119], active[ix] = old[rid].result()
    if not np.isfinite(ff).all() or not np.isfinite(raw[use]).all():
        raise ValueError("Nonfinite features")
    fixtures = [
        next(
            j
            for j in range(len(rm))
            if y[j] == c and r[j] in ra.records_for("mitdb", "validation") and active[j]
        )
        for c in range(3)
    ]
    return (
        (
            y,
            d,
            r,
            e,
            only_a,
            fold,
            mp,
            trains,
            raw,
            ff,
            active,
            negatives,
            pa.makeprev(r, tm, active),
            streams,
        ),
        x[fixtures, :, 0],
        [(str(r[j]), int(tm[j])) for j in fixtures],
    )


def fit(x, y, w, seed, *, chunks=None, fusion=False):
    center = x.mean(0) if fusion else np.median(x, 0)
    sd = x.std(0).clip(0.01 if fusion else 0.001)
    a = transform(x, center, sd)
    target = torch.tensor(y, dtype=torch.long if fusion else torch.float32)
    weight = torch.tensor(w / w.mean(), dtype=torch.float32)
    torch.manual_seed(seed)
    net = pa.fusion_network() if fusion else network(x.shape[1])
    opt = torch.optim.AdamW(
        net.parameters(),
        lr=0.005 if fusion else 0.003,
        weight_decay=0.002 if fusion else 0.001,
    )
    for epoch in range(20 if fusion else 12):
        order = torch.randperm(len(a))
        for i in (
            order.chunk(chunks) if chunks else order.split(512 if fusion else 256)
        ):
            logits = net(a[i])
            if fusion:
                loss = (
                    F.cross_entropy(logits, target[i], reduction="none") * weight[i]
                ).mean()
            else:
                loss = F.binary_cross_entropy_with_logits(
                    logits.flatten(), target[i], weight=weight[i]
                )
            opt.zero_grad(set_to_none=True)
            loss.backward()
            opt.step()
    return dict(
        median=torch.from_numpy(center),
        sd=torch.from_numpy(sd),
        weights=net.state_dict(),
        count=len(x),
    )


def heads(data, k, seed):
    y, d, r, e, only_a, fold, mp, trains, raw, _, _, negatives, _, _ = data
    i = trains[k]
    j = i[d[i] == 0]
    af = y[j] == 1
    group = np.select(
        [y[j] == 0, af & (e[j] == 0), af, only_a[j]], [0, 1, 2, 3], default=4
    )
    weights = (
        np.array([0.42, 0.08, 0.10, 0.12, 0.28])[group] / np.bincount(group)[group]
    )
    ect = fit(raw[j, :61], e[j] > 0, weights, seed + 311)
    names = [rid for rid in sorted(negatives) if mp[rid] not in k]
    if set(names) & set(r[np.isin(fold, k)]):
        raise ValueError("Negative patient overlap")
    extra = [negatives[rid] for rid in names]
    group = np.where(y[i] == 0, 0, np.where(y[i] == 2, 1, 2 + d[i]))
    weights = (
        np.array([(0.5 - 0.35) / 2, (0.5 - 0.35) / 2, 0.5 - 0.35, 0.35])[group]
        / np.bincount(group)[group]
    )
    w = np.concatenate(
        [weights] + [np.full(len(z), 0.35 / len(extra) / len(z)) for z in extra]
    )
    x = np.vstack([raw[i]] + extra)[:, :127].copy()
    target = np.r_[y[i] == 1, np.zeros(len(x) - len(i), bool)]
    if not np.isclose(w[target].sum(), 0.5) or not np.isclose(w.sum(), 1):
        raise ValueError("Unbalanced rhythm loss")
    rr = fit(x, target, w, seed, chunks=(len(i) + 255) // 256)
    return dict(rhythm=rr, ectopic=ect, seed=seed)


def train(data, seed, cv):
    y, d, r, e, only_a, fold, mp, trains, raw, ff, active, negatives, pv, streams = data
    models = {}
    for k in trains:
        print("Fitting heads", seed, k, flush=True)
        models[k] = heads(data, k, seed)
    for k in ([()] + FOLDS if cv else [()]):
        pairs = np.full((len(y), 2), np.nan, "f")
        for l in FOLDS:
            if l == k:
                continue
            j = np.flatnonzero(fold == l[0])
            pairs[j] = pa.scores(ff[j], models[tuple(sorted(k + l))], adaptive=False)
        i = trains[k]
        i = i[active[i]]
        g = np.select(
            [y[i] == 0, y[i] == 2, (d[i] == 0) & (y[i] == 1)], [0, 1, 2], default=3
        )
        x = pa.hx(pairs, pv)[i]
        if not np.isfinite(x).all():
            raise ValueError("Missing out-of-fold prediction")
        models[k]["fusion"] = fit(
            x, y[i], 0.25 / np.bincount(g)[g], seed + 780, fusion=True
        )
    if cv:
        cm = np.zeros((3, 3), int)
        pos = tp = neg = fp = 0
        for rid, (f, ok, ry, ix, times) in streams.items():
            model = models[(mp["201" if rid == "202" else rid],)]
            pred = pa.classify(
                f,
                pa.scores(f, model),
                model,
                np.repeat(rid, len(f)),
                np.arange(len(f)) * 10,
                ok,
            )
            keep = ok[times]
            if len(rid) == 3:
                np.add.at(cm, (y[ix[keep]], pred[times[keep]]), 1)
            else:
                pos += keep.sum()
                tp += (pred[times[keep]] == 1).sum()
                normal = (ry == "(N") & ok
                neg += normal.sum()
                fp += (pred[normal] == 1).sum()
        print(
            "Patient CV MITDB rows=true",
            cm,
            "AFDB TP/positive, FP/(N",
            tp,
            pos,
            fp,
            neg,
        )
    return models[()]


def export(state, x, meta):
    data = pa.flatten(state)
    version = pa.model_id(data)
    state["version"] = version
    samples = np.rint(x * (1000 / np.max(abs(x), axis=1, keepdims=True))).astype(
        np.int16
    )
    marks = []
    f = features(samples[:, :, None], marks)
    if min(map(len, marks)) < 4:
        raise ValueError("Unusable replay fixture")
    pairs = pa.scores(f, state)
    expected = pa.classify(f, pairs, state, np.arange(3), np.zeros(3), np.ones(3, bool))

    def array(a):
        return ",\n".join(",".join(a[j : j + 10]) for j in range(0, len(a), 10))

    text = '// Generated by AI.scripts.train_adaptive. FP32 row-major.\n#include "WindowWeights.h"\n'
    text += f'const char ecg_model_id[]="{version}";\nconst float ecg_weights[{len(data)}]={{\n'
    text += (
        array([f"{v:.9e}f" for v in data])
        + "\n};\nconst int16_t ecg_replay[3][2500]={\n"
    )
    for (rid, sec), row in zip(meta, samples):
        text += f"// mitdb {rid} {sec} s\n{{" + array(list(map(str, row))) + "},\n"
    text += "};\nconst float ecg_reference[3][2]={\n"
    for a, e in pairs:
        text += f"{{{a:.9e}f,{e:.9e}f}},\n"
    text += "};\nconst int ecg_expected[3]={" + ",".join(map(str, expected)) + "};\n"
    torch.save(state, ROOT / "AI/models/windows.pt")
    (ROOT / "Firmware_ESP32/WindowWeights.c").write_text(text, encoding="ascii")
    print(
        "Exported",
        version,
        [state[name]["count"] for name, _ in pa.HEADS],
        meta,
        pairs,
        [LABELS[i] for i in expected],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument(
        "--cv", action="store_true", help="Nested development CV, no export"
    )
    args = parser.parse_args()
    torch.set_num_threads(1)
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        data, fixtures, meta = prepare(pool, args.cv)
    state = train(data, args.seed, args.cv)
    if not args.cv:
        export(state, fixtures, meta)


if __name__ == "__main__":
    main()
