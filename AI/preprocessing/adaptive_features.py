"""PA3+ uses 119 RR/QRS features, eight pre-QRS features and two reliability measures."""

import numpy as np
from AI.preprocessing.window_features import extraction


def atr(x, marks):
    """Detrend the 50 samples before each eligible QRS. Last two fields control mixing only."""
    n = len(x)
    j = []
    k = []
    post = []
    prev = []
    med = []
    for i, p in enumerate(marks):
        if len(p) > 1:
            d = np.diff(p)
            good = d >= 105
            ix = p[1:][good]
            j.extend([i] * len(ix))
            k.extend(ix)
            prev.extend(d[good])
            med.extend([np.median(d)] * len(ix))
            post.extend(np.r_[d[1:], 0][good])
    if not k:
        return np.zeros((n, 10), "f")
    j = np.array(j)
    k = np.array(k)
    post = np.array(post)
    t = np.arange(50, dtype="f") - 24.5

    def gather(a, b):
        return x[j[:, None], (k[:, None] + np.arange(a, b)).clip(0, 2499), 0]

    w = gather(-70, -20)
    w = w - w.mean(1, keepdims=True)
    w -= ((w @ t) / (t @ t))[:, None] * t

    def norm(y):
        return np.sqrt((y * y).sum(1)).clip(1e-8)

    mag = norm(w)
    u = w / mag[:, None]
    qrs = gather(-10, 1)
    r = mag / np.sqrt(50) / np.ptp(qrs, axis=1).clip(1e-6)
    peak = t[abs(w).argmax(1)] / 25
    du = norm(np.diff(u, axis=1))

    def describe(j, u, rr, pk, dv):
        num = np.bincount(j, minlength=n).clip(1)
        agg = np.zeros((n, 50), "f")
        np.add.at(agg, j, u)
        template = agg / num[:, None]
        c = (u * template[j]).sum(1)
        dot = (c * num[j] - 1.0) / (num[j] - 1).clip(1)

        def avg(q):
            return np.bincount(j, weights=q, minlength=n) / num

        def sd(q):
            return np.sqrt(np.maximum(0, avg(q * q) - avg(q) ** 2))

        z = np.column_stack(
            [
                avg(dot),
                sd(dot),
                avg(dot > 0.3),
                avg(np.minimum(rr, 1)),
                sd(np.minimum(rr, 1)),
                sd(pk),
                avg(dv),
                sd(dv),
            ]
        )
        z[num < 3] = 0
        return z

    base = describe(j, u, r, peak, du)

    q = gather(-15, 16)
    q -= q.mean(1, keepdims=True)
    q /= norm(q)[:, None]
    center = np.zeros((n, 31), "f")
    np.add.at(center, j, q)
    center /= norm(center)[:, None]
    corr = (q * center[j]).sum(1)
    prev = np.array(prev)
    med = np.array(med)
    early = (prev < 0.9 * med) & (post > 1.06 * med)
    unusual = (corr < 0.75) & ((prev < 0.95 * med) | (prev < 0.86 * post))
    keep = ~(early | unusual)

    num = np.bincount(j, minlength=n).clip(1)
    cnt = np.bincount(j[keep], minlength=n)
    agreement = np.bincount(j, weights=corr, minlength=n) / num
    return np.column_stack([base, cnt / num, agreement]).astype("f")


def features(x, save=None, *, left=None, right=None, live=True):
    x = np.asarray(x, dtype=np.float32)
    marks = []
    base = extraction(x, marks, left=left, right=right, deduplicate=live)
    if save is not None:
        save.extend(marks)
    return np.column_stack([base, atr(x, marks)]).astype("f")
