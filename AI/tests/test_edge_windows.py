"""Paired R-peak and classifier audit. Development data only, no exports.
Run python -B -m AI.tests.test_edge_windows from the project root.
"""
from collections import Counter
from functools import lru_cache
import numpy as np
import torch
from AI.preprocessing.window_features import extraction, CONTEXT
from AI.scripts import build_dataset as bd, reduce_afdb as ra, split_dataset as split
from AI.scripts import train_windows as tw
from AI.models.window_model import scores, decide

# Fixed patient groups and seed-42 epochs from the preceding nested baseline.
GROUPS = ['201 116 101 115 212 108','210 209 119 123 117 105 104',
          '221 228 114 220 122 102','203 233 100 121 205 230','222 200 215 213 234 113']
EPOCHS = [(30,11),(17,19),(2,15),(14,14),(9,5)]


# def with_context(x, rows):
def with_context(x, rows, *, adaptive=False):
    from AI.preprocessing.adaptive_features import features as adaptive_features
    extract = adaptive_features if adaptive else extraction
    marks = [None]*len(x)
    # features = np.empty((len(x),119),np.float32)
    features = np.empty((len(x),129 if adaptive else 119),np.float32)
    keys = {(r['record'],r['start_sec']):i for i,r in enumerate(rows)}
    sides = {}
    for i,r in enumerate(rows):
        prev,nxt = (keys.get((r['record'],r['start_sec']+d)) for d in (-10,10))
        sides.setdefault((prev is not None,nxt is not None),[]).append((i,prev,nxt))
    for (left,right),batch in sides.items():
        ix,prev,nxt = map(list, zip(*batch))
        peaks = []
        # features[ix] = extraction(x[ix],peaks,
        features[ix] = extract(x[ix],peaks,
            left=x[prev,-CONTEXT:,0] if left else None,
            right=x[nxt,:CONTEXT,0] if right else None)
        for i,p in zip(ix,peaks):
            marks[i] = p
            assert np.all((0<=p)&(p<2500))
    return features,marks


def check_peaks(rows,baseline,extended):
    # One-to-one matching within 100 ms, using only in-window beat annotations.
    single = np.zeros(len(rows),bool)
    near = single.copy()
    totals = np.zeros((2,6),int)
    @lru_cache(None)
    def annotations(rid):
        ann = bd.wfdb.read_annotations(str(bd.DATASET_DIR/'mitdb'/rid),annotator='atr')
        return np.array(ann.sample), np.array(ann.symbol)
    for i,r in enumerate(rows):
        sample,tag = annotations(r['record'])
        start = r['start_sec']*360
        a,b = np.searchsorted(sample,[start,start+3600])
        times = (sample[a:b]-start)*250/360
        beats = times[np.isin(tag[a:b],list(bd.SUPPORTED_BEATS))]
        prem = times[np.isin(tag[a:b],list(bd.PREMATURE_BEATS))]
        single[i] = r['label']==2 and len(prem)==1
        near[i] = single[i] and min(prem[0],2500-prem[0])<125
        for k,peaks in enumerate((baseline[i],extended[i])):
            matches = set()
            used = set()
            for d,j,l in sorted((abs(t-p),j,l) for j,t in enumerate(beats)
                                for l,p in enumerate(peaks) if abs(t-p)<=25):
                if j not in matches and l not in used:
                    matches.add(j)
                    used.add(l)
            edge = {j for j,t in enumerate(beats) if min(t,2500-t)<125}
            totals[k] += [len(beats),len(matches),len(peaks)-len(used),len(edge),
                          len(edge-matches),int(near[i] and not np.any(abs(peaks-prem[0])<=25))]
    print('reference/matched/extra/edge/missed edge/missed single premature at edge', totals,flush=True)
    return single,near


def predict(rows, y, marks):
    last = None
    h = []
    out = []
    for r,(a,e),p in zip(rows,y,marks):
        if last != (r['record'],r['start_sec']) or len(p)<4:
            h.clear()
        last = r['record'],r['start_sec']+10
        out.append(decide(float(a),float(e),h) if len(p)>=4 else -1)
    return np.array(out)


def report(rows, pred, single, near):
    truth = np.array([r['label'] for r in rows])
    cm = np.bincount(4*truth+pred%4,minlength=12).reshape(3,4)
    print(cm,'macro F1',np.mean(2*cm[:,:3].diagonal()/(cm.sum(1)+cm.sum(0)[:3]).clip(1)))
    for m in (near,single&~near,truth==2):
        print('correct',sum(pred[m]==truth[m]),'/',sum(m),flush=True)


def run():
    torch.set_num_threads(1)
    # Load only development records. Reuse per-record QRS data solely in the
    # training selector. The held-out features never read QRS annotations.
    dev = {d:split.records_for(d,'train')+split.records_for(d,'validation') for d in ('mitdb','afdb')}
    from unittest.mock import patch
    with patch.object(ra,'records_for',side_effect=lambda d,p:dev[d]):
        x,rm = ra.load_data('mitdb','train')
        baseline = []
        f = extraction(x,baseline)
        g,extended = with_context(x,rm)
        single,near = check_peaks(rm,baseline,extended)
        xa,am = ra.load_data('afdb','train')
        groups = {rid:k for k,s in enumerate(GROUPS) for rid in s.split()}
        for j,(rid,_) in enumerate(Counter(r['record'] for r in am).most_common()):
            groups[rid] = j%5 if j//5%2==0 else 4-j%5
        mfold,afold = [np.array([groups[r['patient'][1]] for r in rows]) for rows in (rm,am)]
        desc = {r['episode']+(r['start_sec'],):ra.describe(z[:,0],r['peaks']) for z,r in zip(xa,am)}
        index = {id(r['peaks']):r['episode']+(r['start_sec'],) for r in am}
        def cached(signal,peaks):
            return desc[index[id(peaks)]]
        pa,pb = np.empty((2,len(rm),2))
        af_features = np.empty((len(am),119),np.float32)
        ready = np.zeros(len(am),bool)
        for k,epochs in enumerate(EPOCHS):
            train,test = np.flatnonzero(mfold!=k),np.flatnonzero(mfold==k)
            idx = np.flatnonzero(afold!=k)
            with patch.object(ra,'describe',cached):
                chosen = idx[ra.AFDBSelector(xa[idx],[am[i] for i in idx]).select(4500)]
            missing = chosen[~ready[chosen]]
            if len(missing):
                af_features[missing] = extraction(xa[missing])
                ready[missing] = True
            rows = [rm[i] for i in train]+[am[i] for i in chosen]
            assert not {r['patient'] for r in rows}&{rm[i]['patient'] for i in test}
            features = np.concatenate((f[train],af_features[chosen]))
            state = {name:tw.fit(42,task,features,rows,None,None,fixed_epochs=ep)
                     for (name,task),ep in zip([('rhythm','rhythm'),('ectopic','ect')],epochs)}
            pa[test],pb[test] = scores(f[test],state),scores(g[test],state)
            print('fold',k,'finished',flush=True)
        for pred,marks in [(pa,baseline),(pb,extended)]:
            report(rm,predict(rm,pred,marks),single,near)


if __name__=='__main__':
    run()
