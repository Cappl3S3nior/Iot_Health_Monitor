"""python -B -m AI.tests.test_adc_clipping --simulate  (validation only)."""
import argparse
import unittest
import numpy as np
from scipy.signal import sosfilt
from AI.preprocessing.adc_clipping import estimate_adc, correct_filtered, LIVE_SOS


class ClipTests(unittest.TestCase):
    def test_limits(self):
        raw = np.full(2500, 2048, np.uint16)
        self.assertEqual(estimate_adc(raw)[1], 0)
        self.assertIsNone(estimate_adc(raw, cross_limit=True)[0])
        raw[10] = 0
        self.assertIsNone(estimate_adc(raw)[0])
        raw[10:18] = 4095
        self.assertIsNotNone(estimate_adc(raw)[0])
        raw[18] = 4095
        self.assertIsNone(estimate_adc(raw)[0])
        raw[:] = 2048
        raw[:870:10] = 4095
        self.assertIsNotNone(estimate_adc(raw)[0])
        raw[870] = 4095
        self.assertIsNone(estimate_adc(raw)[0])

    def test_shoulders(self):
        raw = np.full(2500, 2048, np.uint16)
        raw[:2] = raw[-2:] = 4095
        raw[100:106] = [3600, 4020, 4095, 4095, 4020, 3600]
        before = raw.copy()
        y, n = estimate_adc(raw)
        self.assertEqual(n, 2)
        self.assertLessEqual(y.max(), 4607)
        np.testing.assert_array_equal(raw, before)
        np.testing.assert_array_equal(y[raw < 4095], raw[raw < 4095])
        self.assertEqual(y[0], 4095)
        self.assertEqual(y[-1], 4095)


def simulate():
    import torch
    from AI.scripts import build_dataset as bd
    from AI.scripts.split_dataset import records_for
    from AI.scripts.verify_windows import exported_state
    # from AI.preprocessing.window_features import extraction
    # from AI.models.window_model import scores, decide
    from AI.preprocessing.adaptive_features import features as extraction
    from AI.models.adaptive import scores, classify

    torch.set_num_threads(1)
    state = exported_state()
    clean, labels = [], []
    for dataset in ('mitdb', 'afdb'):
        for rid in records_for(dataset, 'validation'):
            path = bd.DATASET_DIR / dataset / rid
            _, ys, meta, _ = bd.build_record(dataset, path)
            signal = bd.wfdb.read_record(str(path), channels=[0])
            x = signal.p_signal[:, 0]
            if int(signal.fs) != 250:
                x = bd.resample_ecg(x, int(signal.fs), 250)
            # Use all MITDB validation windows and up to 60 evenly spaced per AFDB record.
            take = np.linspace(0, len(ys)-1, min(len(ys), 60) if dataset == 'afdb' else len(ys), dtype=int)
            for j in take:
                i = meta[j]['start_sec'] * 250
                clean.append(x[i:i+2500])
                labels.append(ys[j])
    print('Validation by label', np.bincount(labels))
    for pc in (99.5, 98.5, 96):
        records, errors, truths = [], [], []
        total = changed = touched = 0
        for x, y in zip(clean, labels):
            # Fix the lower margin and choose gain to induce high-rail saturation
            # BEFORE the live filters. Keep a higher-bit numeric reference.
            span = np.percentile(x, pc) - x.min()
            if span <= 0:
                continue
            ref = np.rint(256 + (4095-256)*(x-x.min())/span)
            raw = np.minimum(ref, 4095).astype(np.uint16)
            observed = sosfilt(LIVE_SOS, raw.astype(float)-raw[0]).astype('f')
            corrected, count = correct_filtered(raw, observed)
            if corrected is None:
                continue
            total += int((raw == 4095).sum())
            changed += count
            touched += int(count > 0)
            target = sosfilt(LIVE_SOS, ref-float(raw[0])).astype('f')
            records.append([target, observed, corrected])
            errors.append([np.sum((trace-target)**2) for trace in (observed, corrected)])
            truths.append(y)
        print('percentile', pc, 'kept', len(records), '/', len(labels), 'changed windows', touched,
              'changed samples', changed, '/', total)
        if records:
            err = np.array(errors)
            print('filtered RMSE ADC units', np.sqrt(err.mean(0)/2500), 'worse windows', sum(err[:,1] > err[:,0]))
            marks = []
            f = extraction(np.asarray(records).reshape(-1,2500,1), marks)
            # Independent decisions, so dropping a window cannot alter another's history.
            # pr = np.array([decide(float(a), float(e), []) if len(p) >= 4 else -1
                           # for (a,e),p in zip(scores(f,state), marks)]).reshape(-1,3)
            pr = classify(f, scores(f,state), state, np.arange(len(f)), np.zeros(len(f)),
                          np.array([len(p)>=4 for p in marks])).reshape(-1,3)
            print('correct clean/clipped/corrected', (pr == np.array(truths)[:,None]).sum(0),
                  'changed vs clean', (pr != pr[:,:1]).sum(0), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--simulate', action='store_true')
    args = parser.parse_args()
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(ClipTests)
    if not unittest.TextTestRunner().run(suite).wasSuccessful():
        raise SystemExit(1)
    if args.simulate:
        simulate()
