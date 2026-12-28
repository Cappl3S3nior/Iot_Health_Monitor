# """Train on the project's train split and export the two MLPs. Never open test records."""
"""Legacy dual-v1 helpers. The command line now trains PA3+ Adaptive."""

import argparse
from pathlib import Path
import hashlib
import numpy as np
import torch
from torch.nn import functional as F
from AI.scripts.batch_sampler import training_data
from AI.scripts.reduce_afdb import load_data
from AI.models.window_model import network, transform, scores, decide, LABELS
from AI.preprocessing.window_features import extraction

ROOT = Path(__file__).resolve().parents[2]
# CHECKPOINT = ROOT / "AI/models/windows.pt"
CHECKPOINT = ROOT / "AI/models/windows.pt"
LEGACY = ROOT / "AI/models/legacy"
FW = ROOT / "Firmware_ESP32"


def binary_cm(y, pr):
    return np.bincount(
        2 * y.astype(int) + (pr >= 0.5).astype(int), minlength=4
    ).reshape(2, 2)


def bf(y, pr):
    c = binary_cm(y, pr)
    return np.mean(2 * c.diagonal() / np.maximum(1, c.sum(1) + c.sum(0)))


# def fit(seed, task, x, rows, vx, vr):
def fit(seed, task, x, rows, vx, vr, *, fixed_epochs=None):
    """Optional refit with a previously selected epoch, without seeing the outer fold."""
    if fixed_epochs is not None:
        if not 1 <= fixed_epochs <= 50:
            raise ValueError("Expected 1 to 50 epochs")
        # No validation data or score is used in fixed-epoch mode.
        vx, vr = x[:0], []
    cols = slice(0, 61 if task == "ect" else 119)
    # vm = np.array([not r["domain"] for r in vr])
    vm = np.array([not r["domain"] for r in vr], dtype=bool)
    ect = task == "ect"
    s = seed + (311 if ect else 0)
    torch.manual_seed(s)
    pick = np.array([not ect or not r["domain"] for r in rows])
    iv = vm if ect else np.ones(len(vr), bool)
    sub = [r for r, use in zip(rows, pick) if use]
    if ect:
        assert all(not r["domain"] for r in sub)
        group = [
            (
                (0 if r["label"] == 0 else 1)
                if not r["beats"]
                else 2 if r["label"] == 1 else 3 if r["beats"] == {"A"} else 4
            )
            for r in sub
        ]
        masses = [0.42, 0.08, 0.10, 0.12, 0.28]
        target = lambda r: bool(r["beats"])
    else:
        group = [
            (
                (0 if r["label"] == 0 else 1)
                if r["label"] != 1
                else 2 if not r["domain"] else 3
            )
            for r in sub
        ]
        masses = [0.25, 0.25, 0.25, 0.25]
        target = lambda r: r["label"] == 1
    group = np.array(group)
    counts = np.bincount(group, minlength=len(masses))
    weights = np.array(masses)[group] / counts[group]
    W = torch.tensor(weights / weights.mean(), dtype=torch.float32)
    Y = torch.tensor([target(r) for r in sub], dtype=torch.float32)
    val = np.array([target(r) for r in vr])[iv]
    A = x[pick][:, cols]
    med = np.median(A, 0)
    sd = A.std(0).clip(0.001)
    X = transform(x[pick], med, sd)
    V = transform(vx[iv], med, sd)
    net = network(X.shape[1])
    opt = torch.optim.AdamW(net.parameters(), lr=0.003, weight_decay=0.001)
    best = -1
    for epoch in range(1, 51):
        net.train()
        for i in torch.randperm(len(X)).split(256):
            z = net(X[i]).flatten()
            loss = F.binary_cross_entropy_with_logits(z, Y[i], weight=W[i])
            opt.zero_grad(set_to_none=True)
            loss.backward()
            opt.step()
        if fixed_epochs is not None:
            if epoch == fixed_epochs:
                return dict(weights={k: v.clone() for k, v in net.state_dict().items()},
                            median=torch.from_numpy(med), sd=torch.from_numpy(sd), epoch=epoch)
            continue
        net.eval()
        with torch.no_grad():
            p = net(V).flatten().sigmoid().numpy()
        score = bf(val, p) if ect else 0.5 * (bf(val, p) + bf(val[vm], p[vm]))
        if score > best:
            best = score
            ep = epoch
            saved = {key: v.clone() for key, v in net.state_dict().items()}
        elif epoch - ep >= 7:
            break

    print(
        task,
        "group counts",
        counts,
        "best epoch",
        ep,
        "validation objective",
        round(best, 5),
        flush=True,
    )
    return dict(
        weights=saved, median=torch.from_numpy(med), sd=torch.from_numpy(sd), epoch=ep
    )


def validation():
    x, m = load_data("mitdb", "validation")
    y, a = load_data("afdb", "validation")
    return np.concatenate((x, y)), m + a


def evaluate(pred, rows, marks):
    history = []
    last = None
    c = np.zeros((3, 3), int)
    skipped = 0
    for (a, e), r, peaks in zip(pred, rows, marks):
        if last != (r["record"], r["start_sec"]):
            history.clear()
        last = (r["record"], r["start_sec"] + 10)
        if len(peaks) < 4:
            history.clear()
            skipped += 1
            continue
        c[r["label"], decide(float(a), float(e), history)] += 1
    print("Validation, rows=true, columns=predicted", LABELS, "skipped", skipped)
    print(c)
    print(
        "Recall",
        c.diagonal() / c.sum(1),
        "Macro-F1",
        np.mean(2 * c.diagonal() / (c.sum(1) + c.sum(0))),
    )


def export(state, x, rows, marks):
    fields = []
    for key in ["rhythm", "ectopic"]:
        model = state[key]
        fields.extend([model["median"], model["sd"], *model["weights"].values()])
    data = np.concatenate([v.numpy().ravel() for v in fields]).astype("<f4")
    assert len(data) == 7274 and np.isfinite(data).all()
    version = "dual-v1-" + hashlib.sha256(data.tobytes()).hexdigest()[:12]

    def array(values, fmt):
        return ",\n".join(
            ",".join(fmt(v) for v in values[i : i + 10])
            for i in range(0, len(values), 10)
        )

    text = '// Generated by AI.scripts.train_windows. FP32 row-major.\n#include "WindowWeights.h"\n'
    text += (
        f'const char ecg_model_id[]="{version}";\nconst float ecg_weights[7274]={{\n'
    )
    text += array(data, lambda v: f"{v:.9e}f") + "\n};\n"
    # One representative validation fixture per label. Never select by prediction.
    selected = [
        next(i for i, r in enumerate(rows) if r["label"] == k and len(marks[i]) >= 4)
        for k in range(3)
    ]
    test = x[selected, :, 0].astype(np.float32)
    test *= 1000 / np.max(abs(test), axis=1, keepdims=True)
    samples = np.rint(test).astype(np.int16)
    expected = scores(extraction(samples[:, :, None]), state)
    text += "const int16_t ecg_replay[3][2500]={\n"
    for i, s in zip(selected, samples):
        r = rows[i]
        text += (
            f"// {r['dataset']} {r['record']} {r['start_sec']} s\n{{"
            + array(s, str)
            + "},\n"
        )
    text += "};\nconst float ecg_reference[3][2]={\n"
    for a, e in expected:
        text += f"{{{a:.9e}f,{e:.9e}f}},\n"
    text += "};\n"
    state["version"] = version
    # torch.save(state, CHECKPOINT)
    # (FW / "WindowWeights.c").write_text(text, encoding="ascii")
    # raise RuntimeError("Legacy export disabled. Use python -m AI.scripts.train_adaptive")
    # Legacy exports are isolated from both the archived baseline and firmware.
    torch.save(state, LEGACY / "retrained.pt")
    (LEGACY / "retrained.c").write_text(text, encoding="ascii")
    print("Exported", version, "replay scores", expected, flush=True)


# def main():
def legacy_main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    torch.set_num_threads(1)
    x, rows = training_data()
    print("Train", x.shape, flush=True)
    vx, vr = validation()
    assert not {r["patient"] for r in rows} & {r["patient"] for r in vr}
    marks = []
    X = extraction(x)
    V = extraction(vx, marks)
    state = {
        "seed": args.seed,
        "rhythm": fit(args.seed, "rhythm", X, rows, V, vr),
        "ectopic": fit(args.seed, "ect", X, rows, V, vr),
    }
    evaluate(scores(V, state), vr, marks)
    export(state, vx, vr, marks)


# if __name__ == "__main__":
    # # main()
    # from AI.scripts.train_adaptive import main as adaptive_main
    # adaptive_main()
def main():
    from AI.scripts.train_adaptive import main as adaptive_main
    adaptive_main()


if __name__ == "__main__":
    main()
