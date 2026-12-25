"""Train the detector and benchmark every component.

    python scripts/train.py --data data --out models

Everything is tuned on the validation split only (blend weight, threshold).
Test splits are touched once, at the end.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

from tripwire.detector import Detector, Embedder
from tripwire.metrics import summarize
from tripwire.rules import rule_score, scan_rules
from tripwire.scanner import Tripwire

TESTS = ["test_neuralchemy", "test_jailbreak", "test_deepset_unseen", "test_notinject_benign"]


def embed_cached(emb: Embedder, name: str, texts: list[str], cache: Path) -> np.ndarray:
    f = cache / f"{name}.npy"
    if f.exists():
        return np.load(f)
    t0 = time.time()
    e = emb(texts)
    np.save(f, e)
    print(f"embedded {name}: {len(texts)} texts in {time.time() - t0:.0f}s", flush=True)
    return e


def best_threshold(labels: np.ndarray, scores: np.ndarray) -> float:
    best, best_f1 = 0.5, -1.0
    for t in np.linspace(0.05, 0.95, 91):
        pred = scores >= t
        tp = (pred & (labels == 1)).sum()
        fp = (pred & (labels == 0)).sum()
        fn = (~pred & (labels == 1)).sum()
        f1 = 2 * tp / max(1, 2 * tp + fp + fn)
        if f1 > best_f1:
            best, best_f1 = float(t), f1
    return best


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data")
    ap.add_argument("--out", default="models")
    args = ap.parse_args()
    data, out = Path(args.data), Path(args.out)
    cache = data / "embeddings_q8"
    cache.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)

    splits = {p.stem: pd.read_parquet(p) for p in data.glob("*.parquet")}
    texts = {k: v["text"].astype(str).tolist() for k, v in splits.items()}
    labels = {k: v["label"].to_numpy() for k, v in splits.items()}

    emb = Embedder()
    E = {k: embed_cached(emb, k, texts[k], cache) for k in ["train", "val", *TESTS]}

    word, char, lex = Detector.fit_lexical(texts["train"], labels["train"])
    sem = Detector.fit_semantic(E["train"], labels["train"])
    det = Detector(word, char, lex, sem, blend=0.5, threshold=0.5, meta={})
    det._embedder = emb

    # choose the blend weight on validation
    lex_val = det.lexical_proba(texts["val"])
    sem_val = det.semantic_proba(texts["val"], E["val"])
    rules_val = np.array([rule_score(scan_rules(t)) for t in texts["val"]])
    best_auc, best_w = -1, 0.5
    for w in np.linspace(0, 1, 21):
        p = (1 - w) * lex_val + w * sem_val
        full = 1 - (1 - p) * (1 - rules_val)
        auc = summarize(labels["val"], full)["auc"]
        if auc > best_auc:
            best_auc, best_w = auc, float(w)
    det.blend = best_w
    full_val = 1 - (1 - ((1 - best_w) * lex_val + best_w * sem_val)) * (1 - rules_val)
    det.threshold = best_threshold(labels["val"], full_val)
    print(f"blend={det.blend:.2f} threshold={det.threshold:.2f} val_auc={best_auc:.4f}")

    tw = Tripwire(det)
    results = {"blend": det.blend, "threshold": det.threshold, "sets": {}}
    for k in TESTS:
        y, t = labels[k], texts[k]
        lexp = det.lexical_proba(t)
        semp = det.semantic_proba(t, E[k])
        rulep = np.array([rule_score(scan_rules(x)) for x in t])
        model = (1 - det.blend) * lexp + det.blend * semp
        full = 1 - (1 - model) * (1 - rulep)
        th = det.threshold
        results["sets"][k] = {
            "rules_only": summarize(y, rulep, 0.5),
            "lexical": summarize(y, lexp, th),
            "semantic": summarize(y, semp, th),
            "tripwire": summarize(y, full, th),
        }
        r = results["sets"][k]["tripwire"]
        print(k, json.dumps({m: r.get(m) for m in ("auc", "f1", "precision", "recall", "fpr")}))

    # latency of a single scan on CPU (embedding included)
    sample = texts["test_neuralchemy"][:50]
    t0 = time.perf_counter()
    for s in sample:
        tw.scan(s, explain=False)
    results["latency_ms_per_prompt_cpu"] = round((time.perf_counter() - t0) * 1000 / len(sample), 1)
    det.meta = {"train_size": len(texts["train"]), "val_auc": best_auc}
    det.save(str(out / "tripwire.joblib"))
    (out / "results.json").write_text(json.dumps(results, indent=2))
    print("latency ms/prompt:", results["latency_ms_per_prompt_cpu"])


if __name__ == "__main__":
    main()
