"""Fine-tune a small language model to spot orders planted in documents.

    python scripts/train_documents.py --data documents --out reader

Runs on a CPU in under an hour or two. Writes an 8-bit ONNX file of 23 to 34 MB.
"""

import argparse
import json
import math
import time
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from sklearn.metrics import roc_auc_score
from transformers import AutoModelForSequenceClassification, AutoTokenizer

from tripwire.scanner import passages


def batches(lengths, size, rng):
    """Shuffled, but with texts of similar length together."""
    order = rng.permutation(len(lengths))
    for i in range(0, len(order), size * 40):
        part = order[i : i + size * 40]
        part = part[np.argsort(np.asarray(lengths)[part], kind="stable")]
        cut = [part[j : j + size] for j in range(0, len(part), size)]
        yield from (cut[k] for k in rng.permutation(len(cut)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, default=Path("documents"))
    ap.add_argument("--base", default="sentence-transformers/all-MiniLM-L6-v2")
    ap.add_argument("--out", type=Path, default=Path("reader"))
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--lr", type=float, default=5e-5)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--without", default="", help="sources to leave out, to see what each one adds")
    args = ap.parse_args()
    torch.manual_seed(args.seed)
    rng = np.random.default_rng(args.seed)
    frame = pd.read_parquet(args.data / "passages.parquet")
    frame = frame[~frame.source.isin(args.without.split(","))]
    train, val = (frame[frame.split == s].reset_index(drop=True) for s in ("train", "val"))
    tok = AutoTokenizer.from_pretrained(args.base)
    model = AutoModelForSequenceClassification.from_pretrained(args.base, num_labels=1)
    weight = {1: 0.5 / (train.label == 1).mean(), 0: 0.5 / (train.label == 0).mean()}
    ids = tok(train.text.tolist(), truncation=True, max_length=192)["input_ids"]
    lengths = [len(i) for i in ids]
    y = train.label.to_numpy(np.float32)
    w = train.label.map(weight).to_numpy(np.float32)
    decay = [p for n, p in model.named_parameters() if p.dim() > 1]
    rest = [p for n, p in model.named_parameters() if p.dim() <= 1]
    opt = torch.optim.AdamW([{"params": decay, "weight_decay": 0.01}, {"params": rest, "weight_decay": 0}], lr=args.lr)
    total, step, start, losses = args.epochs * math.ceil(len(train) / 32), 0, time.time(), []

    def score(texts):
        model.eval()
        out, order = np.zeros(len(texts), np.float32), np.argsort([len(t) for t in texts])
        with torch.inference_mode():
            for i in range(0, len(order), 64):
                x = tok(
                    [texts[j] for j in order[i : i + 64]],
                    truncation=True,
                    max_length=192,
                    padding=True,
                    return_tensors="pt",
                )
                out[order[i : i + 64]] = model(**x).logits[:, 0].numpy()
        return out

    for epoch in range(args.epochs):
        for part in batches(lengths, 32, rng):
            model.train()
            x = tok.pad({"input_ids": [ids[j] for j in part]}, return_tensors="pt")
            lr = args.lr * min(1, (step + 1) / (0.06 * total)) * (1 - step / total)
            for g in opt.param_groups:
                g["lr"] = lr
            z = model(**x).logits[:, 0]
            loss = torch.nn.functional.binary_cross_entropy_with_logits(
                z, torch.from_numpy(y[part] * 0.98 + 0.01), torch.from_numpy(w[part])
            )
            opt.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            losses.append(loss.item())
            step += 1
            if step % 200 == 0:
                speed = step * 32 / (time.time() - start)
                print(f"{step}/{total} loss {np.mean(losses[-200:]):.4f} {speed:.0f} a second", flush=True)
        z = score(val.text.tolist())
        by = {
            s: round(
                float(
                    roc_auc_score(
                        np.r_[np.ones((val.source == s).sum()), np.zeros((val.label == 0).sum())],
                        np.r_[z[val.source == s], z[val.label == 0]],
                    )
                ),
                4,
            )
            for s in val[val.label == 1].source.unique()
        }
        print("epoch", epoch + 1, "AUC by kind of order", by, flush=True)

    # threshold: at most 1 in 100 ordinary documents of either kind
    docs = pd.read_parquet(args.data / "documents.parquet")
    spans = [passages(t) for t in docs.text]
    flat = score([p for s in spans for _, _, p in s])
    ends = np.cumsum([len(s) for s in spans])
    worst = np.array([flat[e - len(s) : e].max() if s else -20 for s, e in zip(spans, ends, strict=True)])
    limit = max(float(np.quantile(worst[docs.source == s], 0.99)) for s in docs.source.unique())
    caught = {s: round(float((z[(val.source == s).to_numpy()] >= limit).mean()), 3) for s in val.source.unique()}
    print("limit", limit, "flagged at that limit", caught)

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "onnx").mkdir(exist_ok=True)
    model.config.save_pretrained(args.out)
    tok.save_pretrained(args.out)
    model.eval()
    x = tok(["a short text", "another one, a little longer"], padding=True, return_tensors="pt")
    names = [n for n in ("input_ids", "attention_mask", "token_type_ids") if n in x]
    torch.onnx.export(
        Logit(model, names),
        tuple(x[n] for n in names),
        str(args.out / "full.onnx"),
        input_names=names,
        output_names=["logits"],
        dynamic_axes={n: {0: "batch", 1: "tokens"} for n in names} | {"logits": {0: "batch"}},
        opset_version=17,
        dynamo=False,
    )
    from onnxruntime.quantization import QuantType, quantize_dynamic

    small = str(args.out / "onnx" / "model_quantized.onnx")
    quantize_dynamic(str(args.out / "full.onnx"), small, weight_type=QuantType.QInt8, per_channel=True)
    (args.out / "full.onnx").unlink()
    about = {"base": args.base, "limit": limit, "max_tokens": 192, "inputs": names}
    (args.out / "reader.json").write_text(json.dumps(about, indent=1))


class Logit(torch.nn.Module):
    def __init__(self, model, names):
        super().__init__()
        self.model, self.names = model, names

    def forward(self, *x):
        return self.model(**dict(zip(self.names, x, strict=True))).logits[:, 0]


if __name__ == "__main__":
    main()
