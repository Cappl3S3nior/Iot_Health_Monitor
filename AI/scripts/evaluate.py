"""Đánh giá trên phân bố tự nhiên. Mặc định dùng validation, test phải chỉ định rõ."""

import argparse
from pathlib import Path

import numpy as np
from scipy.stats import rankdata
import torch

from AI.models.model import ECGClassifier
from AI.preprocessing.normalize_ecg import normalize_ecg
from AI.scripts import build_dataset as b
from AI.scripts.reduce_afdb import load_data


def evaluation_data(part):
    if part not in ("validation", "test"):
        raise ValueError("Choose validation or test")
    xm, rm = load_data("mitdb", part)
    xa, ra = load_data("afdb", part)
    return normalize_ecg(np.concatenate((xm, xa))), rm + ra


@torch.inference_mode()
def predict(model, x, batch_size=128):
    model.eval()
    features, scores = [], []
    device = next(model.parameters()).device
    for start in range(0, len(x), batch_size):
        h = model.features(torch.from_numpy(x[start:start+batch_size]).to(device))
        features.append(h.cpu().numpy())
        scores.append(model.classifier(h).softmax(1).cpu().numpy())
    return np.concatenate(scores), np.concatenate(features)


def metrics(y, pred):
    cm = np.zeros((3, 3), dtype=np.int64)
    np.add.at(cm, (y, pred), 1)
    diagonal = np.diag(cm)
    precision = diagonal / np.maximum(cm.sum(0), 1)
    recall = diagonal / np.maximum(cm.sum(1), 1)
    f1 = 2 * diagonal / np.maximum(cm.sum(0) + cm.sum(1), 1)
    return dict(matrix=cm, precision=precision, recall=recall, f1=f1,
                macro_f1=float(f1.mean()), accuracy=float(diagonal.sum() / cm.sum()))


def source_probe(model, training):
    """Hồi quy ridge tuyến tính độc lập trên feature AFib train đã đóng băng."""
    x, rows = training
    ids = [i for i, r in enumerate(rows) if r["label"] == b.AFIB]
    if any(rows[i]["part"] != "train" for i in ids):
        raise ValueError("Probe may only fit training data")
    d = np.array([rows[i]["domain"] for i in ids])
    _, h = predict(model, normalize_ecg(x[ids]))
    h = h.astype(float)
    mean, std = h.mean(0), h.std(0).clip(1e-6)
    z = (h - mean) / std
    # Mỗi nguồn có tổng trọng số như nhau, tránh AFDB lấn át MITDB.
    weights = len(d) / (2 * np.bincount(d)[d])
    w = np.linalg.solve((z.T * weights) @ z + np.eye(z.shape[1]), z.T @ (weights * (2*d-1)))
    return mean, std, w


def source_auc(features, labels, probe):
    mean, std, w = probe
    score = ((features - mean) / std) @ w
    pos = labels == 1
    n = pos.sum()
    if not 0 < n < len(labels):
        raise ValueError("Need both sources for AUC")
    return (rankdata(score)[pos].sum() - n*(n+1)/2) / (n * (len(labels)-n))


def evaluate(model, data, probe=None):
    x, rows = data
    y = np.array([r["label"] for r in rows])
    domain = np.array([r["domain"] for r in rows])
    scores, features = predict(model, x)
    pred = scores.argmax(1)
    result = metrics(y, pred)
    print("Rows=true, columns=predicted", b.LABEL_NAMES)
    print(result["matrix"])
    print(f"Accuracy={result['accuracy']:.4f} macro-F1={result['macro_f1']:.4f}")
    for key in ("precision", "recall", "f1"):
        print(key, result[key].round(4))
    af = y == b.AFIB
    mit_af = af & (domain == 0)
    prem = y == b.PREMATURE
    v = np.array(["V" in r["beats"] for r in rows])
    mix = np.array([len(r["beats"]) > 1 for r in rows]) & v
    count = np.array([r["premature_count"] for r in rows])
    masks = {
        "AFib MITDB": mit_af, "AFib AFDB": af & (domain == 1),
        "AFib MITDB + V": mit_af & v, "AFib MITDB without V": mit_af & ~v,
        "AFib MITDB without premature": mit_af & (count == 0),
        "Premature V only": prem & v & ~mix, "Premature mixed": prem & mix,
        "Premature without V": prem & ~v, "Premature single": prem & (count == 1),
        "Premature multiple": prem & (count > 1),
    }
    for name, mask in masks.items():
        value = (pred[mask] == y[mask]).mean() if mask.any() else np.nan
        print(f"{name}: n={mask.sum()} recall={value:.4f}")
    if (mit_af & v).any():
        print("AFib+V -> Premature:", round(float((pred[mit_af & v] == b.PREMATURE).mean()), 4))
    if probe is not None:
        print(f"Frozen AFib source probe AUC={source_auc(features[af], domain[af], probe):.4f}")
    # Đo độ nhạy riêng, không dùng tín hiệu đã sửa để tính điểm chính.
    tone = .01 * np.sin(2 * np.pi * 60 * np.arange(b.WINDOW_SAMPLES) / 250)
    changed, _ = predict(model, x + tone.astype(np.float32)[None, :, None])
    print(f"60Hz stress (+0.01 std): label flips={(changed.argmax(1) != pred).mean():.4f}, "
          f"mean |delta P(AFib)|={abs(changed[:, b.AFIB] - scores[:, b.AFIB]).mean():.5f}")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkpoint", type=Path)
    parser.add_argument("--split", choices=("validation", "test"), default="validation")
    args = parser.parse_args()
    torch.set_num_threads(min(4, torch.get_num_threads()))
    saved = torch.load(args.checkpoint, weights_only=True, map_location="cpu")
    model = ECGClassifier()
    model.load_state_dict(saved["model"])
    probe = tuple(v.numpy() for v in saved["probe"])
    print(args.split, saved["mode"], "best epoch", saved["epoch"])
    evaluate(model, evaluation_data(args.split), probe)


if __name__ == "__main__":
    main()
