"""Train CNN và DANN trên cùng split. Ví dụ từ thư mục gốc:
python -m AI.scripts.train --mode both --output-dir AI/models/run01
"""

import argparse
from copy import deepcopy
from pathlib import Path

import numpy as np
import torch
from torch.nn.functional import cross_entropy

from AI.models.model import ECGClassifier, DomainClassifier
from AI.preprocessing.augment_ecg import augment_ecg
from AI.scripts import build_dataset as b
from AI.scripts.batch_sampler import BatchSampler, training_data
from AI.scripts.evaluate import evaluate, evaluation_data, metrics, predict, source_probe


def fit(mode, training, validation, *, seed=42, epochs=30, patience=5, strength=.1,
        lr=.001, device="cpu"):
    """Chọn checkpoint duy nhất bằng macro-F1 trên validation tự nhiên."""
    torch.manual_seed(seed)
    x, rows = training
    val_x, val_rows = validation
    if mode not in ("cnn", "dann") or any(r["part"] != "validation" for r in val_rows):
        raise ValueError("Invalid training mode or validation split")
    val_y = np.array([r["label"] for r in val_rows])
    labels = torch.tensor([r["label"] for r in rows], device=device)
    domains = torch.tensor([r["domain"] for r in rows], device=device)
    sampler = BatchSampler(rows, seed)
    rng = np.random.default_rng(seed + 1)
    model = ECGClassifier().to(device)
    head = DomainClassifier().to(device) if mode == "dann" else None
    params = list(model.parameters())
    if head is not None:
        params.extend(head.parameters())
    optimizer = torch.optim.AdamW(params, lr=lr, weight_decay=1e-4)
    # Đồng bộ chuỗi dropout giữa hai lần chạy dù DANN khởi tạo thêm một head.
    torch.manual_seed(seed + 2)
    best_score, best_epoch, best = -1., 0, None
    for epoch in range(1, epochs + 1):
        model.train()
        losses = []
        correct = total = 0
        # Tăng dần áp lực đối kháng trong năm epoch đầu.
        coefficient = strength * min(1., epoch / 5)
        for ids in sampler.next_epoch():
            batch = augment_ecg(x[ids], [rows[i] for i in ids], rng)
            features = model.features(torch.from_numpy(batch).to(device))
            y = labels[ids]
            loss = cross_entropy(model.classifier(features), y)
            losses.append(loss.item())
            if head is not None:
                mask = y == b.AFIB
                d = domains[ids][mask]
                if d.numel() != 10 or int(d.sum()) != 5:
                    raise RuntimeError("Bad domain balance")
                logits = head(features[mask], coefficient)
                # GRL đã đảo dấu và nhân lambda trên gradient về encoder.
                loss = loss + cross_entropy(logits, d)
                correct += int((logits.argmax(1) == d).sum())
                total += d.numel()
            if not torch.isfinite(loss):
                raise FloatingPointError("Non-finite training loss")
            optimizer.zero_grad(set_to_none=True)
            loss.backward()
            optimizer.step()

        probs, _ = predict(model, val_x)
        score = metrics(val_y, probs.argmax(1))["macro_f1"]
        extra = f" train_domain_acc={correct/total:.4f}" if total else ""
        print(f"{mode} epoch {epoch} class_loss={np.mean(losses):.4f} "
              f"val_macro_F1={score:.4f}{extra}", flush=True)
        if score > best_score:
            best_score, best_epoch = score, epoch
            best = deepcopy(model.state_dict())
        elif epoch - best_epoch >= patience:
            break

    model.load_state_dict(best)
    model.eval()
    probe = source_probe(model, training)
    print(f"{mode} best epoch={best_epoch} val_macro_F1={best_score:.4f}")
    # Lưu CNN suy luận và đầu dò phục vụ đánh giá. Không cần domain head khi triển khai.
    checkpoint = dict(model={k: v.cpu() for k, v in best.items()}, mode=mode,
                      probe=[torch.from_numpy(a) for a in probe], epoch=best_epoch,
                      seed=seed, validation_macro_f1=best_score, labels=list(b.LABEL_NAMES),
                      lambda_max=strength if head is not None else 0., lr=lr,
                      afdb_size=sum(r["domain"] for r in rows))
    return model, probe, checkpoint


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("cnn", "dann", "both"), default="both")
    parser.add_argument("--afdb-size", type=int, choices=(4500, 6750), default=4500)
    parser.add_argument("--epochs", type=int, default=30)
    parser.add_argument("--patience", type=int, default=5)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--strength", type=float, default=.1)
    parser.add_argument("--lr", type=float, default=.001)
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--output-dir", type=Path, help="Omit to run in memory")
    args = parser.parse_args()
    if args.epochs < 1 or args.patience < 1 or args.strength < 0 or args.lr <= 0:
        parser.error("Check epochs, patience, strength and lr")
    modes = ("cnn", "dann") if args.mode == "both" else (args.mode,)
    if args.output_dir:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        if any((args.output_dir / f"{m}.pt").exists() for m in modes):
            parser.error("Checkpoint already exists. Choose a new --output-dir")
    torch.set_num_threads(min(4, torch.get_num_threads()))
    print("Preparing training and validation windows...", flush=True)
    training = training_data(args.afdb_size)
    validation = evaluation_data("validation")
    for mode in modes:
        model, probe, checkpoint = fit(mode, training, validation, seed=args.seed,
                                       epochs=args.epochs, patience=args.patience, lr=args.lr,
                                       strength=args.strength, device=args.device)
        if args.output_dir:
            path = args.output_dir / f"{mode}.pt"
            with path.open("xb") as f:
                torch.save(checkpoint, f)
            print("Saved", path)
        evaluate(model, validation, probe)


if __name__ == "__main__":
    main()
