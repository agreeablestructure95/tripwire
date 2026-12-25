"""Classification metrics for detectors (label 1 = attack)."""

from __future__ import annotations

import numpy as np
from sklearn.metrics import average_precision_score, roc_auc_score


def summarize(labels, scores, threshold: float = 0.5) -> dict:
    y = np.asarray(labels).astype(int)
    s = np.asarray(scores, dtype=float)
    pred = s >= threshold
    tp = int((pred & (y == 1)).sum())
    fp = int((pred & (y == 0)).sum())
    fn = int((~pred & (y == 1)).sum())
    tn = int((~pred & (y == 0)).sum())
    out = {
        "n": int(y.size),
        "attacks": int(y.sum()),
        "accuracy": (tp + tn) / max(1, y.size),
        "precision": tp / max(1, tp + fp) if (tp + fp) else None,
        "recall": tp / max(1, tp + fn) if (tp + fn) else None,
        "fpr": fp / max(1, fp + tn) if (fp + tn) else None,
    }
    if out["precision"] is not None and out["recall"] is not None:
        p, r = out["precision"], out["recall"]
        out["f1"] = 2 * p * r / (p + r) if (p + r) else 0.0
    if 0 < y.sum() < y.size:
        out["auc"] = float(roc_auc_score(y, s))
        out["ap"] = float(average_precision_score(y, s))
    return out
