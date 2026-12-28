"""Compare clipping, edge peaks, features and decisions with ESP32 C on a host."""
import ctypes as ct
import os
from pathlib import Path
import subprocess
import tempfile
import numpy as np
import torch
from AI.tests.test_window_port import History, Result
from AI.tests.test_edge_windows import with_context, predict
from AI.scripts.train_windows import FW, validation
from AI.scripts.verify_windows import exported_state
from AI.preprocessing.adc_clipping import correct_filtered
from AI.preprocessing.window_features import CONTEXT
# from AI.models.window_model import scores
from AI.models.adaptive import scores, classify


def check(lib):
    torch.set_num_threads(1)
    fp = np.ctypeslib.ndpointer(dtype=np.float32,flags='C_CONTIGUOUS')
    adc = np.ctypeslib.ndpointer(dtype=np.uint16,flags='C_CONTIGUOUS')
    ptr = ct.c_void_p
    lib.ecg_correct_clipping.argtypes = [fp,adc,ct.c_int]
    lib.ecg_correct_prefix.argtypes = [fp,adc,ct.c_uint]
    lib.ecg_features_context.argtypes = [fp,ptr,ptr,fp,ptr]
    lib.ecg_infer_context.argtypes = [fp,ptr,ptr,ct.POINTER(History),ct.POINTER(Result)]
    rng = np.random.default_rng(42)
    for i in range(100):
        raw = rng.integers(100,4094,2500,dtype=np.uint16)
        j = i*23
        raw[j:j+i%10] = 4095
        raw[2498:] = 4095
        if i==20:
            raw[50]=0
        if i in (21,22):
            raw[:(i+66)*10:10]=4095
        original = raw.copy()
        signal = rng.normal(0,100,2500).astype('f')
        ref,n = correct_filtered(raw,signal,cross_limit=i==1)
        got = lib.ecg_correct_clipping(signal,raw,int(i==1))
        assert got == (-1 if ref is None else n)
        np.testing.assert_array_equal(raw,original)
        if ref is not None:
            np.testing.assert_allclose(signal,ref,atol=2e-5)
    print('100 ADC cases passed',flush=True)
    # Reusing a corrected tail and filtering a short prefix must reproduce
    # exactly the samples of the neighbouring inference copies.
    for offset in (0, 1, 2, 15, 110, 290, 298, 299):
        for length in range(1, 9):
            raw = np.full(2500, 1900, np.uint16)
            raw[offset:offset+length] = 4095
            if offset:
                raw[offset-1] = 4020
            raw[offset+length] = 4020
            raw[203:206] = [4000,4095,4000]
            signal = rng.normal(0,100,2500).astype('f')
            prefix = signal[:309].copy()
            n = 309 if (raw[298:300] == 4095).any() else 300
            assert lib.ecg_correct_clipping(signal,raw,0) >= 0
            assert lib.ecg_correct_prefix(prefix,raw,n) >= 0
            np.testing.assert_array_equal(prefix[:300],signal[:300])
    raw[40:49] = 4095
    assert lib.ecg_correct_prefix(prefix,raw,300) < 0
    assert lib.ecg_correct_prefix(prefix,raw,299) < 0
    assert lib.ecg_correct_prefix(prefix,raw,310) < 0
    print('64 corrected prefix comparisons and rejection limits passed',flush=True)
    x,rows=validation()
    # feat,marks=with_context(x,rows)
    # pred=scores(feat,exported_state())
    # labels=predict(rows,pred,marks)
    # f=np.zeros(119,'f')
    feat,marks=with_context(x,rows,adaptive=True)
    state=exported_state()
    pred=scores(feat,state)
    labels=classify(feat,pred,state,np.array([r["record"] for r in rows]),
                    np.array([r["start_sec"] for r in rows]),np.array([len(m)>=4 for m in marks]))
    f=np.zeros(129,'f')
    positions=np.zeros(50,np.int32)
    result=Result()
    worst=0
    bad=[]
    def adjacent(i,j):
        return 0<=i<j<len(x) and rows[i]['record']==rows[j]['record'] and rows[i]['start_sec']+10==rows[j]['start_sec']
    for i,w in enumerate(x):
        left=x[i-1,-CONTEXT:,0].ctypes.data if adjacent(i-1,i) else None
        right=x[i+1,:CONTEXT,0].ctypes.data if adjacent(i,i+1) else None
        if left is None:
            h=History()
        n=lib.ecg_features_context(w,left,right,f,positions.ctypes.data)
        ok=lib.ecg_infer_context(w,left,right,ct.byref(h),ct.byref(result))
        if len(marks[i])<4:
            assert not ok and not n
            continue
        error=max(abs(result.af-pred[i,0]),abs(result.ect-pred[i,1]))
        worst=max(worst,error)
        if (not ok or n!=len(marks[i]) or not np.array_equal(positions[:n],marks[i])
                or not np.allclose(f,feat[i],atol=2e-4,rtol=1e-5)
                or result.peaks!=n or labels[i]!=result.label or not error<=2e-4):
            # bad.append((i,n,marks[i],positions[:n].copy(),error))
            bad.append((i,n,marks[i],positions[:n].copy(),error,np.argmax(abs(feat[i]-f)),max(abs(feat[i]-f))))
    print('Windows',len(x),'mismatches',len(bad),'max score error',worst,bad[:3])
    assert not bad
    y=np.array([r['label'] for r in rows])
    print('Validation by dataset',[(d,int(sum(labels[m]==y[m])),int(sum(m))) for d in ('mitdb','afdb')
                                  for m in [np.array([r['dataset']==d for r in rows])]])


if __name__=='__main__':
    with tempfile.TemporaryDirectory() as tmp:
        path=Path(tmp)/('quality.dll' if os.name=='nt' else 'quality.so')
        subprocess.run(['gcc','-std=c11','-O2','-Wall','-Wextra','-shared','-fPIC',
                        *(str(FW/name) for name in ['WindowModel.c','WindowQuality.c','WindowWeights.c']),
                        '-lm','-o',str(path)],check=True)
        lib=ct.CDLL(str(path))
        try:
            check(lib)
        finally:
            if os.name=='nt':
                import _ctypes
                _ctypes.FreeLibrary(lib._handle)
