"""Independent binary classifiers. Keep the original CNN/DANN available for comparison."""

import numpy as np
import torch
from torch import nn

LABELS = ("Normal", "AFib", "Premature")


def network(width):
    return nn.Sequential(
        nn.Linear(width, 32),
        nn.ReLU(),
        nn.Dropout(0.2),
        nn.Linear(32, 16),
        nn.ReLU(),
        nn.Linear(16, 1),
    )


def transform(x, med, sd):
    return torch.from_numpy(
        np.clip((x[:, : len(med)] - med) / sd, -5, 5).astype(np.float32)
    )


def scores(features, state):
    with torch.no_grad():
        out = []
        for name in ("rhythm", "ectopic"):
            spec = state[name]
            net = network(len(spec["median"]))
            net.load_state_dict(spec["weights"])
            net.eval()
            out.append(
                net(transform(features, spec["median"].numpy(), spec["sd"].numpy()))
                .flatten()
                .sigmoid()
                .numpy()
            )
        return np.stack(out, axis=1)


def decide(af, ect, history):
    """History is chronological and reset on gaps, lead loss or a new record."""
    past = history[-5:]
    n = len(past)
    prior = sum(a for a, _ in past) / max(1, n)
    smooth = af * (1 - 0.75 * n / 5) + prior * 0.75 * n / 5
    context = prior * n / 5 + af * (1 - n / 5)
    votes = sum(a < 0.5 and e >= 0.5 for a, e in past)
    if 0.5 <= af < 0.95 and ect >= 0.75 and context < 0.35 and votes >= 2:
        label = 2
    elif af >= 0.5 or (ect >= 0.5 and af >= 0.02 and smooth >= ect / (1 + ect)):
        label = 1
    else:
        label = 2 if ect >= 0.5 else 0
    history[:] = [*past[-4:], (float(af), float(ect))]
    return label
