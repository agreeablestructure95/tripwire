"""The learned detector: two complementary views of a prompt.

* **Lexical**: TF-IDF over words and character n-grams. Catches the
  vocabulary of attacks, including misspellings and leetspeak.
* **Semantic**: multilingual-E5-small sentence embeddings. Catches
  paraphrases that share no words with known attacks, in about 100 languages.

Each view feeds a logistic regression; their probabilities are blended with
a weight chosen on validation data, then combined with the rule layer.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import joblib
import numpy as np
import torch
from scipy.sparse import hstack
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression

EMBED_MODEL = "intfloat/multilingual-e5-small"


class Embedder:
    def __init__(self, name: str = EMBED_MODEL, max_length: int = 256):
        from transformers import AutoModel, AutoTokenizer

        self.name = name
        self.tok = AutoTokenizer.from_pretrained(name)
        self.model = AutoModel.from_pretrained(name).eval()
        self.max_length = max_length

    @torch.no_grad()
    def __call__(self, texts: list[str], batch_size: int = 64) -> np.ndarray:
        out = []
        for i in range(0, len(texts), batch_size):
            enc = self.tok(
                ["query: " + t for t in texts[i : i + batch_size]],  # E5 input convention
                padding=True,
                truncation=True,
                max_length=self.max_length,
                return_tensors="pt",
            )
            hidden = self.model(**enc).last_hidden_state
            mask = enc["attention_mask"].unsqueeze(-1).to(hidden.dtype)
            mean = (hidden * mask).sum(1) / mask.sum(1).clamp_min(1)  # E5 uses mean pooling
            out.append(torch.nn.functional.normalize(mean, dim=-1).numpy())
        return np.concatenate(out) if out else np.zeros((0, self.model.config.hidden_size))


@dataclass
class Detector:
    word: TfidfVectorizer
    char: TfidfVectorizer
    lex_clf: LogisticRegression
    sem_clf: LogisticRegression
    blend: float  # weight on the semantic view
    threshold: float
    embed_model: str = EMBED_MODEL
    meta: dict = field(default_factory=dict)
    _embedder: Embedder | None = field(default=None, repr=False)

    # ----- training ------------------------------------------------------
    @staticmethod
    def fit_lexical(texts: list[str], labels: np.ndarray, c: float = 4.0):
        word = TfidfVectorizer(ngram_range=(1, 2), min_df=2, max_features=60000, sublinear_tf=True)
        char = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), min_df=3, max_features=120000, sublinear_tf=True)
        x = hstack([word.fit_transform(texts), char.fit_transform(texts)]).tocsr()
        clf = LogisticRegression(C=c, max_iter=4000, class_weight="balanced").fit(x, labels)
        return word, char, clf

    @staticmethod
    def fit_semantic(embeddings: np.ndarray, labels: np.ndarray, c: float = 2.0):
        return LogisticRegression(C=c, max_iter=4000, class_weight="balanced").fit(embeddings, labels)

    # ----- inference -----------------------------------------------------
    @property
    def embedder(self) -> Embedder:
        if self._embedder is None:
            self._embedder = Embedder(self.embed_model)
        return self._embedder

    def lexical_proba(self, texts: list[str]) -> np.ndarray:
        x = hstack([self.word.transform(texts), self.char.transform(texts)]).tocsr()
        return self.lex_clf.predict_proba(x)[:, 1]

    def semantic_proba(self, texts: list[str], embeddings: np.ndarray | None = None) -> np.ndarray:
        e = self.embedder(texts) if embeddings is None else embeddings
        return self.sem_clf.predict_proba(e)[:, 1]

    def proba(self, texts: list[str], embeddings: np.ndarray | None = None) -> np.ndarray:
        if not texts:
            return np.zeros(0)
        return (1 - self.blend) * self.lexical_proba(texts) + self.blend * self.semantic_proba(texts, embeddings)

    # ----- persistence ---------------------------------------------------
    def save(self, path: str) -> None:
        state = {k: v for k, v in self.__dict__.items() if k != "_embedder"}
        joblib.dump(state, path, compress=3)

    @classmethod
    def load(cls, path: str) -> Detector:
        return cls(**joblib.load(path))
