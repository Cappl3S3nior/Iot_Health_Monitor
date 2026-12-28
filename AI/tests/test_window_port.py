"""Compile the actual firmware inference code on the host. No MQTT or board required."""

import argparse
import ctypes as ct
import subprocess
import tempfile
import os
from pathlib import Path
import torch
import numpy as np
# from AI.preprocessing.window_features import extraction
# from AI.models.window_model import scores, decide, LABELS
from AI.preprocessing.adaptive_features import features as extraction
from AI.models.adaptive import scores, classify
from AI.models.window_model import LABELS
from AI.scripts.train_windows import CHECKPOINT, FW, validation
from AI.scripts.verify_windows import exported_state


class History(ct.Structure):
    # _fields_ = [("af", ct.c_float * 5), ("ect", ct.c_float * 5), ("count", ct.c_int)]
    _fields_ = [("af", ct.c_float * 12), ("ect", ct.c_float * 12),
                ("count", ct.c_int), ("used", ct.c_int)]


class Result(ct.Structure):
    _fields_ = [
        ("af", ct.c_float),
        ("ect", ct.c_float),
        ("label", ct.c_int),
        ("peaks", ct.c_int),
    ]


def check(lib, full):
    fp = np.ctypeslib.ndpointer(dtype=np.float32, flags="C_CONTIGUOUS")
    lib.ecg_infer.argtypes = [fp, ct.POINTER(History), ct.POINTER(Result)]
    lib.ecg_features.argtypes = [fp, fp]
    lib.ecg_decide.argtypes = [ct.POINTER(History), ct.c_float, ct.c_float]
    # state = torch.load(CHECKPOINT, map_location="cpu", weights_only=True)
    state = exported_state()
    if CHECKPOINT.exists():
        trained = torch.load(CHECKPOINT, map_location="cpu", weights_only=True)
        assert state["version"] == trained["version"], "Weights and checkpoint differ"
        # for name in ("rhythm", "ectopic"):
        for name in ("rhythm", "ectopic", "fusion"):
            for key in ("median", "sd"):
                assert torch.equal(state[name][key], trained[name][key])
            for key, tensor in trained[name]["weights"].items():
                assert torch.equal(state[name]["weights"][key], tensor)
    samples = (
        np.ctypeslib.as_array((ct.c_int16 * 7500).in_dll(lib, "ecg_replay"))
        .astype("f")
        .reshape(3, 2500, 1)
    )
    refs = np.ctypeslib.as_array((ct.c_float * 6).in_dll(lib, "ecg_reference")).reshape(
        3, 2
    )
    h = History()
    res = Result()
    past = []
    for pair in [
        (0.1, 0.8),
        (0.2, 0.9),
        (0.8, 0.99),
        (0.99, 0.9),
        (0.99, 0.9),
        (0.99, 0.9),
        (0.3, 0.7),
        (0.05, 0.05),
    ]:
        # assert lib.ecg_decide(ct.byref(h), *pair) == decide(*pair, past)
        past.append(pair)
    # Two sharp transitions, a full history and deterministic boundary scores.
    past.extend([(0.01, 0.9)] * 8 + [(0.98, 0.6)] * 9 + [(0.01, 0.6)] * 8)
    past.extend(np.random.default_rng(42).random((500, 2)))
    expected = classify(np.zeros((len(past),129),"f"), np.asarray(past,"f"), state,
                        np.zeros(len(past)),np.arange(len(past))*10,np.ones(len(past),bool))
    for j,pair in enumerate(past):
        assert lib.ecg_decide(ct.byref(h), *pair) == expected[j], j
    assert h.count == 12
    assert (
        not lib.ecg_infer(np.zeros(2500, "f"), ct.byref(h), ct.byref(res))
        and h.count == 0
    )
    for i, x in enumerate(samples):
        h = History()
        assert lib.ecg_infer(x, ct.byref(h), ct.byref(res))
        # assert res.label == decide(float(refs[i, 0]), float(refs[i, 1]), [])
        assert res.label == (ct.c_int * 3).in_dll(lib, "ecg_expected")[i]
        ref = classify(extraction(samples), refs, state, np.arange(3),
                       np.zeros(3), np.ones(3,bool))
        assert res.label == ref[i]
        print("Replay", LABELS[i], "=>", LABELS[res.label], res.af, res.ect, res.peaks)
        np.testing.assert_allclose([res.af, res.ect], refs[i], atol=2e-4)
    np.testing.assert_allclose(scores(extraction(samples), state), refs, atol=2e-5)
    from AI.tests.test_adaptive import transitions, roundtrip
    transitions()
    roundtrip(lib, samples, state["version"], History, Result)
    if not full:
        return
    x, rows = validation()
    marks = []
    features = extraction(x, marks)
    probabilities = scores(features, state)
    last = None
    failures = []
    worst = np.zeros(2)
    # f = np.zeros(119, "f")
    f = np.zeros(129, "f")
    decisions = classify(features, probabilities, state,
                         np.array([r["record"] for r in rows]),
                         np.array([r["start_sec"] for r in rows]),
                         np.array([len(p)>=4 for p in marks]))
    skipped = 0
    for j, (r, peaks, (a, e)) in enumerate(zip(rows, marks, probabilities)):
        if last != (r["record"], r["start_sec"]):
            h = History()
            past = []
        last = (r["record"], r["start_sec"] + 10)
        signal = np.ascontiguousarray(x[j], dtype="f")
        ok = lib.ecg_infer(signal, ct.byref(h), ct.byref(res))
        if len(peaks) < 4:
            assert not ok
            past.clear()
            skipped += 1
            continue
        lib.ecg_features(signal, f)
        err = abs(features[j] - f)
        diff = max(abs(a - res.af), abs(e - res.ect))
        # expected = decide(float(a), float(e), past)
        expected = decisions[j]
        worst = np.maximum(worst, [err.max(), diff])
        if (
            not ok
            or res.peaks != len(peaks)
            # or res.label != decide(float(a), float(e), past)
            or res.label != expected
            or not np.isfinite(diff)
            or diff > 2e-4
            or not np.allclose(f, features[j], atol=2e-4, rtol=1e-5)
        ):
            failures.append(
                (
                    j,
                    r["record"],
                    r["start_sec"],
                    len(peaks),
                    res.peaks,
                    err.argmax(),
                    err.max(),
                    diff,
                )
            )
    print(
        "Validated",
        len(x),
        "skipped",
        skipped,
        "max errors (feature, score)",
        worst,
        "mismatches",
        len(failures),
        failures[:8],
    )
    assert not failures


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--full", action="store_true")
    args = parser.parse_args()
    torch.set_num_threads(1)
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / ("model.dll" if os.name == "nt" else "model.so")
        subprocess.run(
            [
                "gcc",
                "-std=c11",
                "-O2",
                "-Wall",
                "-Wextra",
                "-shared",
                "-fPIC",
                str(FW / "WindowModel.c"),
                str(FW / "WindowWeights.c"),
                "-lm",
                "-o",
                str(path),
            ],
            check=True,
        )
        lib = ct.CDLL(str(path))
        try:
            check(lib, args.full)
        finally:
            if os.name == "nt":
                import _ctypes

                _ctypes.FreeLibrary(lib._handle)
    print("PASS")


if __name__ == "__main__":
    main()
