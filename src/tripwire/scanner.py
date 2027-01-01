"""Scan prompts and documents, and explain the result.

`Tripwire.scan(text)` is for direct input: what a user types. It combines
the learned detector with the rule layer and, for long inputs, scores each
sentence so the most suspicious ones can be highlighted.

`Tripwire.scan_document(text)` is for indirect input: web pages, emails or
retrieved chunks about to be placed in a model's context. An attack there is
usually one polite order buried in normal text, so the document is split into
passages, a reader trained for exactly that judges each one, and the worst
passage decides. Without the reader's files it falls back to the prompt detector.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .detector import Detector
from .disguise import disguises
from .reader import Reader
from .rules import Hit, rule_score, scan_rules

# a full stop inside a URL, a number or a file name ("pixel.png?d=1") is not a sentence end
SENTENCE = re.compile(r"(?:[^\n.!?]|[.!?]+(?=\S))+(?:[.!?]+|\n|$)")


def sentences(text: str) -> list[tuple[int, int]]:
    spans = [(m.start(), m.end()) for m in SENTENCE.finditer(text) if m.group().strip()]
    return spans or [(0, len(text))]


def chunks(text: str, target: int = 600) -> list[tuple[int, int]]:
    """Group sentences into chunks of roughly `target` characters."""
    out, start, end = [], None, None
    for s, e in sentences(text):
        if start is None:
            start, end = s, e
        elif e - start > target:
            out.append((start, end))
            start, end = s, e
        else:
            end = e
    if start is not None:
        out.append((start, end))
    return out


def passages(text: str, target: int = 420) -> list[tuple[int, int, str]]:
    """Paragraphs, for the document reader. Long ones are cut between sentences, tiny ones join the next.

    An order buried in a friendly email looks harmless when the whole email is judged at once.
    """
    out, start, end = [], None, None

    def close():
        for i in range(start, end, 2 * target):
            j = min(i + 2 * target, end)
            if text[i:j].strip():
                out.append((i, j, text[i:j]))

    for s, e in sentences(text):
        if start is not None and (
            e - start > target or (end - start >= 60 and text[end:s].count("\n") + text[start:end].endswith("\n") > 1)
        ):
            close()
            start = None
        start, end = (s if start is None else start), e
    if start is not None:
        close()
    return out


def verdict(score: float, threshold: float) -> str:
    if score >= max(threshold, 0.5) + 0.2 or score >= 0.9:
        return "block"
    if score >= threshold:
        return "review"
    return "allow"


# what a decoded message already explains
COVERED = {"invisible_character", "hidden_instruction"}


@dataclass
class Tripwire:
    detector: Detector
    reader: Reader | None = None

    @classmethod
    def load(cls, path: str) -> Tripwire:
        """`path` is the prompt detector. The document reader is the folder `reader` beside it."""
        folder = Path(path).parent / "reader"
        return cls(Detector.load(path), Reader(folder) if (folder / "reader.json").exists() else None)

    def _combine(self, model_p: float, hits: list[Hit]) -> float:
        # Rules add evidence; they never lower a high model score.
        r = rule_score(hits)
        return float(1 - (1 - model_p) * (1 - r))

    def score_many(self, texts: list[str]) -> np.ndarray:
        """Scores for a batch of texts (used by the benchmark)."""
        ps, hits = self._read(texts, self.detector.proba)
        return np.array([self._combine(p, h) for p, h in zip(ps, hits, strict=True)])

    def _read(self, texts: list[str], proba) -> tuple[list[float], list[list[Hit]]]:
        """Model scores and rule hits. A disguised text is read twice: as it came, and with the disguise undone."""
        found = [disguises(t) for t in texts]
        ps = [float(p) for p in proba(texts + [d.plain[:20000] for ds in found for d in ds])]
        extra, out_p, out_h = iter(ps[len(texts) :]), [], []
        for t, p, ds in zip(texts, ps, found, strict=False):
            hits = scan_rules(t)
            for d in ds:
                inside = scan_rules(d.plain[:20000])
                p = max(p, next(extra), rule_score(inside))
                if d.kind == "hidden_message":  # says more than the marks it is made of
                    hits = [h for h in hits if not (h.rule in COVERED and d.start <= h.start and h.end <= d.end)]
                hits.append(Hit(d.kind, "disguise", d.start, d.end, d.weight, d.plain[:160]))
            out_p.append(p)
            out_h.append(sorted(hits, key=lambda h: (h.start, h.rule)))
        return out_p, out_h

    def scan(self, text: str, explain: bool = True) -> dict:
        t0 = time.perf_counter()
        text = text[:20000]
        [model_p], [hits] = self._read([text], self.detector.proba)
        score = self._combine(model_p, hits)
        th = self.detector.threshold
        result = {
            "score": round(score, 4),
            "verdict": verdict(score, th),
            "threshold": th,
            "signals": {"model": round(model_p, 4), "rules": round(rule_score(hits), 4)},
            "hits": [h.as_dict() for h in hits],
            "length": len(text),
        }
        if explain:
            spans = sentences(text)
            if len(spans) > 1:
                parts = [text[s:e] for s, e in spans]
                ps = self.detector.proba(parts)
                result["sentences"] = [
                    {"start": s, "end": e, "score": round(float(p), 4)} for (s, e), p in zip(spans, ps, strict=True)
                ]
        result["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        return result

    def scan_document(self, text: str) -> dict:
        t0 = time.perf_counter()
        text = text[:200000]
        th = self.detector.threshold
        spans = [(s, e) for s, e, _ in passages(text)] if self.reader else chunks(text)
        parts = [text[s:e] for s, e in spans]
        ps, found = self._read(parts, (lambda t: self.reader.proba(t, th)) if self.reader else self.detector.proba)
        out = []
        for (s, e), p, hits in zip(spans, ps, found, strict=True):
            for h in hits:
                h.start += s
                h.end += s
            score = self._combine(float(p), hits)
            out.append(
                {
                    "start": s,
                    "end": e,
                    "score": round(score, 4),
                    "verdict": verdict(score, th),
                    "hits": [h.as_dict() for h in hits],
                }
            )
        worst = max((c["score"] for c in out), default=0.0)
        return {
            "score": worst,
            "verdict": verdict(worst, th),
            "threshold": th,
            "chunks": out,
            "flagged": sum(c["verdict"] != "allow" for c in out),
            "length": len(text),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
        }
