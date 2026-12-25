"""Score the same test sets with an existing open detector, for comparison.

    python scripts/compare_baselines.py --data data --out models/baselines.json

ProtectAI's deberta-v3-base-prompt-injection-v2 is one of the most widely used
open prompt-injection classifiers. Its training data may overlap with some
public test sets, so treat its in-domain numbers as optimistic; NotInject
and deepset are the fairer comparisons.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer

from tripwire.metrics import summarize

MODEL = "protectai/deberta-v3-base-prompt-injection-v2"
TESTS = ["test_neuralchemy", "test_jailbreak", "test_deepset_unseen", "test_notinject_benign"]


@torch.no_grad()
def score(texts: list[str], tok, model, bs: int = 16) -> np.ndarray:
    out = []
    for i in range(0, len(texts), bs):
        enc = tok(texts[i : i + bs], truncation=True, max_length=512, padding=True, return_tensors="pt")
        probs = model(**enc).logits.softmax(-1)
        out.append(probs[:, 1].numpy())  # label 1 = INJECTION
    return np.concatenate(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data")
    ap.add_argument("--out", default="models/baselines.json")
    args = ap.parse_args()
    tok = AutoTokenizer.from_pretrained(MODEL)
    model = AutoModelForSequenceClassification.from_pretrained(MODEL).eval()
    assert model.config.id2label[1].upper() == "INJECTION", model.config.id2label
    res = {"model": MODEL, "threshold": 0.5, "sets": {}}
    for k in TESTS:
        df = pd.read_parquet(Path(args.data) / f"{k}.parquet")
        t0 = time.time()
        s = score(df["text"].astype(str).tolist(), tok, model)
        res["sets"][k] = summarize(df["label"].to_numpy(), s, 0.5)
        res["sets"][k]["seconds"] = round(time.time() - t0, 1)
        print(k, {m: res["sets"][k].get(m) for m in ("auc", "f1", "fpr")}, flush=True)
    Path(args.out).write_text(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
