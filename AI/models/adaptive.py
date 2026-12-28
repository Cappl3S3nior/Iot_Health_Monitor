"""PA3+ Adaptive reference implementation. All history belongs to one stream."""

import hashlib
import numpy as np
from scipy.special import expit
from torch import nn

HEADS = (("rhythm", 127), ("ectopic", 61), ("fusion", 9))
SIZE = 7775


def fusion_network():
    return nn.Sequential(
        nn.Linear(9, 16), nn.ReLU(), nn.Dropout(0.18), nn.Linear(16, 3)
    )


def flatten(state):
    values = []
    for name, _ in HEADS:
        spec = state[name]
        values.extend([spec["median"], spec["sd"], *spec["weights"].values()])
    data = np.concatenate([v.numpy().ravel() for v in values]).astype("<f4")
    if data.size != SIZE or not np.isfinite(data).all():
        raise ValueError("Invalid adaptive weights")
    return data


def model_id(data):
    # return "pa3a-" + hashlib.sha256(data.tobytes()).hexdigest()[:12]
    # The existing backend requires dual-v1 for the two-score MQTT payload.
    # The digest covers all three networks, including Fusion.
    return "dual-v1-" + hashlib.sha256(data.tobytes()).hexdigest()[:12]


def forward(x, spec):
    center = spec["median"].numpy()
    z = ((x[:, : len(center)] - center) / spec["sd"].numpy()).clip(-5, 5)
    params = list(spec["weights"].values())
    for i in range(0, len(params), 2):
        z = z @ params[i].numpy().T + params[i + 1].numpy()
        if i + 2 < len(params):
            z = np.maximum(z, 0)
    return z


def scores(f, state, *, adaptive=True):
    a = expit(forward(f, state["rhythm"]).ravel())
    e = expit(forward(f, state["ectopic"]).ravel())
    ix = np.flatnonzero(f[:, 118] > 0.5)
    if adaptive and len(ix):
        neutral = f[ix, :127].copy()
        neutral[:, 119:] = state["rhythm"]["median"].numpy()[119:]
        fallback = expit(forward(neutral, state["rhythm"]).ravel())
        w = e[ix] * (1 - f[ix, 128].clip(0, 1) * f[ix, 127])
        a[ix] = a[ix] * (1 - w) + fallback * w
    return np.column_stack([a, e])


def makeprev(rec, tm, ok, reset=None):
    idx = []
    valid = ok.copy()
    for lag in range(1, 13):
        # j = np.arange(len(rec)) - lag
        # Keep the sentinel in bounds for a short stream or three replay fixtures.
        j = np.maximum(-1, np.arange(len(rec)) - lag)
        valid &= (j >= 0) & (rec == rec[j]) & (tm - tm[j] == lag * 10) & ok[j]
        if reset is not None:
            valid &= ~reset[j + 1]
        idx.append(np.where(valid, j, -1))
    return np.stack(idx, 1)


def hx(a, pv):
    p, e = a.T
    v = pv >= 0
    t = np.where(v[:, :, None], a[pv], 0)
    n5 = v[:, :5].sum(1)
    ps, es = t[:, :5].astype(float).sum(1).T
    c = (ps + (5 - n5) * p) / 5
    s = ps * 0.15 + p * (1 - 0.15 * n5)
    pe = (es + (5 - n5) * e) / 5
    votes = (v[:, :5] & (p[pv[:, :5]] < 0.5) & (e[pv[:, :5]] >= 0.5)).sum(1)
    return np.column_stack(
        (
            p,
            e,
            c,
            pe,
            s,
            votes / 5,
            p * e,
            (t.sum(1) + a) / (1 + v.sum(1, keepdims=True)),
        )
    ).astype("f")


def gate(a, rec, tm, ok, pv):
    p = a[:, 0]
    recent = pv[:, :5]
    cnt = (recent >= 0).sum(1)
    mu = np.where(recent >= 0, p[recent], 0).sum(1) / cnt.clip(1)
    flag = ((p > 0.85) & (np.roll(p, 1) > 0.85) & (mu < 0.45)) | (
        (p < 0.15) & (np.roll(p, 1) < 0.15) & (mu > 0.55)
    )
    flag &= cnt == 5
    return makeprev(rec, tm, ok, flag)


def motif(f, a=0.8, c=0.5, level=0.25):
    return (f[:, 105] >= a) & (f[:, 104] <= c) & (f[:, 106] >= level)


def classify(f, pairs, state, records, seconds, valid):
    """Compute the gate from uninterrupted scores, then limit fusion to post-gate scores."""
    prev = makeprev(records, seconds, valid)
    inputs = hx(pairs, gate(pairs, records, seconds, valid, prev))
    logits = forward(inputs, state["fusion"])
    logits[pairs[:, 0] < 0.05, 1] = -1e4
    labels = logits.argmax(1)
    labels[motif(f)] = 2
    labels[~valid] = -1
    return labels
