"""Recompute scores from the exact float32 frame accepted by the local backend."""

import argparse
import base64
import json
import re
from urllib.request import urlopen

import numpy as np
import torch
# from AI.models.window_model import LABELS, decide, scores, network
from AI.models.window_model import LABELS, network
from AI.models import adaptive as pa
from AI.preprocessing.adaptive_features import features as extract_adaptive
# from AI.preprocessing.window_features import extraction
# from AI.preprocessing.window_features import CONTEXT, extraction
from AI.preprocessing.window_features import CONTEXT
from AI.scripts.train_windows import FW


def exported_state():
    """Read row-major exported coefficients so a git clone needs no .pt file."""
    text = (FW / "WindowWeights.c").read_text(encoding="ascii")
    version = re.search(r'ecg_model_id\[\]="([^"]+)"', text).group(1)
    # block = text.split("ecg_weights[7274]={", 1)[1].split("};", 1)[0]
    block = text.split(f"ecg_weights[{pa.SIZE}]={{", 1)[1].split("};", 1)[0]
    a = np.fromstring(block.replace("f", ""), sep=",", dtype=np.float32)
    # if len(a) != 7274:
    if len(a) != pa.SIZE or pa.model_id(a) != version or not np.isfinite(a).all():
        raise ValueError("Unexpected firmware model layout")
    cursor = 0

    def take(n):
        nonlocal cursor
        cursor += n
        return torch.from_numpy(a[cursor - n : cursor])

    state = {"version": version}
    # for name, width in [("rhythm", 119), ("ectopic", 61)]:
    for name, width in pa.HEADS:
        model = pa.fusion_network() if name == "fusion" else network(width)
        state[name] = {
            "median": take(width),
            "sd": take(width),
            "weights": {
                k: take(t.numel()).reshape(t.shape)
                # for k, t in network(width).state_dict().items()
                for k, t in model.state_dict().items()
            },
        }
    assert cursor == len(a)
    return state


def verify(rows, source):
    state = exported_state()
    rows = sorted(
        [w for w in rows if w["source"] == source and w["model"] == state["version"]],
        key=lambda w: w["end_ms"],
    )
    if not rows:
        raise SystemExit(
            f"No {source} windows for {state['version']}. Check MQTT, device and NTP."
        )
    session = rows[-1]["window_id"].split("-")[0]
    rows = [w for w in rows if w["window_id"].startswith(session + "-")]
    x = np.stack(
        [
            np.frombuffer(
                base64.b64decode(w["samples_f32"], validate=True), dtype="<f4"
            )
            for w in rows
        ]
    )
    markers = []
    # output = scores(extraction(x[:, :, None], markers), state)
    # # Live inference uses unmodified neighbouring tails. A clipped neighbour
    # # may have been corrected before publication, so do not guess its samples.
    # Live firmware reuses corrected samples published by the adjacent frames.
    # Require consecutive windows in the same session. A missing frame can
    # be a gap or a rejected window, so never splice across it.
    available = np.ones(len(rows), dtype=bool)
    if source == "live":
        def contiguous(i, j):
            return (0 <= i < j < len(rows) and
                    int(rows[j]["window_id"].split("-")[1]) ==
                    int(rows[i]["window_id"].split("-")[1]) + 1 and
                    abs(rows[j]["end_ms"] - rows[i]["end_ms"] - 10000) <= 100)

        for i in range(len(rows)):
            # available[i] = (contiguous(i-1, i) and contiguous(i, i+1) and
                            # all((rows[j].get("clipping") or {}).get("adc_max") == 0
                                # for j in (i-1, i+1)))
            available[i] = contiguous(i-1, i) and contiguous(i, i+1)
        if not available.any():
            # raise SystemExit("Live verification needs consecutive windows with clean neighbours.")
            raise SystemExit("Live verification needs at least three consecutive windows.")
        ids = np.flatnonzero(available)
        # features = extraction(x[ids, :, None], markers,
        features = np.zeros((len(rows), 129), dtype="f")
        features[ids] = extract_adaptive(x[ids, :, None], markers,
                              left=x[ids-1, -CONTEXT:], right=x[ids+1, :CONTEXT])
        # output = np.zeros((len(rows), 2))
        # output[ids] = scores(features, state)
        output = pa.scores(features, state)
        by_index = dict(zip(ids, markers))
        markers = [by_index.get(i) for i in range(len(rows))]
    else:
        # output = scores(extraction(x[:, :, None], markers), state)
    # history = []
        features = extract_adaptive(x[:, :, None], markers)
        output = pa.scores(features, state)
    indices = np.array([int(w["window_id"].split("-")[1]) for w in rows])
    records = indices if source == "replay" else np.zeros(len(rows), int)
    labels = pa.classify(features, output, state, records, indices * 10, available)
    contiguous_count = checked = 0
    failures = 0
    seen = set()
    prev = None
    # for w, peaks, (a, e) in zip(rows, markers, output):
    for w, peaks, (a, e), pred in zip(rows, markers, output, labels):
        idx = int(w["window_id"].split("-")[1])
        gap = (
            prev is None
            or idx != prev[0] + 1
            or abs(w["end_ms"] - prev[1] - 10000) > 100
        )
        prev = (idx, w["end_ms"])
        if source == "replay" or gap:
            # history.clear()
            contiguous_count = 0
        if peaks is None:
            # Do not use unverified probabilities to certify a later decision.
            # history.clear()
            contiguous_count = 0
            # print(w["window_id"], "SKIP: adjacent samples unavailable or clipped")
            print(w["window_id"], "SKIP: missing consecutive neighbours")
            continue
        # known = source == "replay" or len(history) == 5
        # label = LABELS[decide(float(a), float(e), history)]
        # Conservative warm-up covers 12 preceding scores plus five for the gate.
        known = source == "replay" or contiguous_count >= 17
        checked += int(known)
        contiguous_count += 1
        label = LABELS[pred]
        error = max(abs(float(a) - w["af"]), abs(float(e) - w["ect"]))
        passed = (
            error < 2e-4
            and len(peaks) == w["peaks"]
            and (not known or label == w["label"])
        )
        if source == "replay":
            seen.add(w["reference"])
            # passed = passed and w["verified"] and w["label"] == w["reference"]
            passed = passed and w["verified"]
            if w["label"] != w["reference"]:
                print("Replay classification differs from annotation", w["window_id"])
        failures += not passed
        print(
            w["window_id"],
            w["label"],
            "Python",
            label if known else "history pending",
            "R",
            len(peaks),
            "score error",
            f"{error:.7f}",
            "PASS" if passed else "FAIL",
        )
    if source == "replay" and seen != set(LABELS):
        raise SystemExit("Wait for a complete three-window replay cycle.")
    if failures:
        raise SystemExit(
            f"{failures} mismatches. Check model version and signal continuity."
        )
    print(
        # f"{state['version']} {source} {len(rows)} windows passed. Scores only while history is pending."
        # f"{state['version']} {source} {available.sum()}/{len(rows)} windows passed. Scores only while history is pending."
        f"{state['version']} {source} {available.sum()}/{len(rows)} scores and peaks passed, "
        f"{checked} labels checked. Scores only while history is pending."
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", default="esp32_01")
    parser.add_argument("--source", choices=["replay", "live"], default="replay")
    a = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,50}", a.device):
        parser.error("Invalid device")
    with urlopen(
        f"http://127.0.0.1:8000/predictions/{a.device}/windows", timeout=8
    ) as response:
        verify(json.load(response), a.source)


if __name__ == "__main__":
    main()
