"""Compile the actual firmware inference code on the host. No MQTT or board required."""

import argparse
import ctypes as ct
import subprocess
import tempfile
import os
from pathlib import Path
import torch
import numpy as np
from AI.preprocessing.window_features import extraction
from AI.models.window_model import scores, decide, LABELS
from AI.scripts.train_windows import CHECKPOINT, FW, validation
from AI.scripts.verify_windows import exported_state


class History(ct.Structure):
    _fields_ = [("af", ct.c_float * 5), ("ect", ct.c_float * 5), ("count", ct.c_int)]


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
        for name in ("rhythm", "ectopic"):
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
        assert lib.ecg_decide(ct.byref(h), *pair) == decide(*pair, past)
    assert (
        not lib.ecg_infer(np.zeros(2500, "f"), ct.byref(h), ct.byref(res))
        and h.count == 0
    )
    for i, x in enumerate(samples):
        h = History()
        assert lib.ecg_infer(x, ct.byref(h), ct.byref(res))
        assert res.label == decide(float(refs[i, 0]), float(refs[i, 1]), [])
        print("Replay", LABELS[i], "=>", LABELS[res.label], res.af, res.ect, res.peaks)
        np.testing.assert_allclose([res.af, res.ect], refs[i], atol=2e-4)
    np.testing.assert_allclose(scores(extraction(samples), state), refs, atol=2e-5)
    if not full:
        return
    x, rows = validation()
    marks = []
    features = extraction(x, marks)
    probabilities = scores(features, state)
    last = None
    failures = []
    worst = np.zeros(2)
    f = np.zeros(119, "f")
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
        expected = decide(float(a), float(e), past)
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
