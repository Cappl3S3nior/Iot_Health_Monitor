"""Offline transition checks and a mock MQTT round-trip using actual C predictions."""

import base64
import contextlib
import ctypes as ct
import io
import numpy as np
from AI.preprocessing.window_features import remove_doubles
from AI.models.adaptive import makeprev, gate
from AI.scripts.verify_windows import verify


def transitions():
    p = np.array([80, 140, 330, 390, 580, 641, 900])
    energy = np.ones(1000)
    energy[p[[0, 2]]] = 0.1
    np.testing.assert_array_equal(remove_doubles(p, energy), p)
    energy[p[4]] = 0.1
    np.testing.assert_array_equal(remove_doubles(p, energy), p[[1, 3, 5, 6]])
    a = np.array([0.02] * 5 + [0.96] * 7 + [0.02] * 7, "f")
    rec = np.zeros(len(a))
    seconds = np.arange(len(a)) * 10
    ok = np.ones(len(a), bool)
    pairs = np.column_stack([a, 1 - a])
    prev = makeprev(rec, seconds, ok)
    pv = gate(pairs, rec, seconds, ok, prev)
    assert np.all(pv[6] == -1) and np.all(pv[13] == -1)
    ok[5] = False
    assert np.all(makeprev(rec, seconds, ok)[6] == -1)
    seconds[12:] += 10
    assert np.all(makeprev(rec, seconds, ok)[12] == -1)


def roundtrip(lib, samples, version, history, result):
    # Feed the same waveform bytes that would be published. No broker or device required.
    labels = ["Normal", "AFib", "Premature"]
    fp = np.ctypeslib.ndpointer(dtype=np.float32, flags="C_CONTIGUOUS")
    lib.ecg_infer_context.argtypes = [
        fp,
        ct.c_void_p,
        ct.c_void_p,
        ct.POINTER(history),
        ct.POINTER(result),
    ]
    for source, n in [("replay", 3), ("live", 25)]:
        rows = []
        h = history()
        for j in range(n):
            idx = (j // 7) % 3 if source == "live" else j
            signal = samples[idx, :, 0]
            left = right = None
            if source == "replay":
                h = history()
            else:
                if j:
                    left = samples[((j - 1) // 7) % 3, -300:, 0].ctypes.data
                if j + 1 < n:
                    right = samples[((j + 1) // 7) % 3, :300, 0].ctypes.data
            res = result()
            assert lib.ecg_infer_context(
                signal, left, right, ct.byref(h), ct.byref(res)
            )
            rows.append(
                dict(
                    window_id=f"12345678-{j+1}",
                    source=source,
                    model=version,
                    end_ms=1800000000000 + 10000 * j,
                    peaks=res.peaks,
                    af=res.af,
                    ect=res.ect,
                    label=labels[res.label],
                    reference=labels[idx],
                    verified=source == "replay",
                    samples_f32=base64.b64encode(signal.tobytes()).decode(),
                )
            )
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            verify(rows, source)
        print("Simulated", out.getvalue().splitlines()[-1])
        rows[1]["af"] += 0.01
        try:
            with contextlib.redirect_stdout(out):
                verify(rows, source)
        except SystemExit as exc:
            assert "mismatches" in str(exc)
        else:
            raise AssertionError("Verification accepted altered scores")
