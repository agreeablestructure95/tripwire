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
from scipy.sparse import hstack
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression

# The 8-bit ONNX export of multilingual-E5-small. The web app runs this exact
# file with transformers.js, so scores in Python and in the browser match.
EMBED_REPO = "Xenova/multilingual-e5-small"
EMBED_FILE = "onnx/model_quantized.onnx"
EMBED_MODEL = f"{EMBED_REPO}:q8"
MAX_TOKENS = 256


class Embedder:
    def __init__(self, repo: str = EMBED_REPO, max_length: int = MAX_TOKENS, threads: int = 0):
        import onnxruntime as ort
        from huggingface_hub import hf_hub_download
        from tokenizers import Tokenizer

        self.tok = Tokenizer.from_file(hf_hub_download(repo, "tokenizer.json"))
        self.tok.enable_truncation(max_length)
        self.tok.enable_padding(pad_id=self.tok.token_to_id("<pad>"), pad_token="<pad>")
        opts = ort.SessionOptions()
        if threads:
            opts.intra_op_num_threads = threads
        self.session = ort.InferenceSession(hf_hub_download(repo, EMBED_FILE), opts, providers=["CPUExecutionProvider"])
        self.dim = 384

    def __call__(self, texts: list[str], batch_size: int = 32) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        order = np.argsort([len(t) for t in texts])  # similar lengths per batch: less padding
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for i in range(0, len(texts), batch_size):
            idx = order[i : i + batch_size]
            enc = self.tok.encode_batch(["query: " + texts[j] for j in idx])  # E5 input convention
            ids = np.array([e.ids for e in enc], dtype=np.int64)
            mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
            hidden = self.session.run(
                None, {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
            )[0]
            m = mask[..., None].astype(np.float32)
            mean = (hidden * m).sum(1) / np.clip(m.sum(1), 1, None)  # E5 uses mean pooling
            out[idx] = mean / np.linalg.norm(mean, axis=1, keepdims=True)
        return out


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
            self._embedder = Embedder()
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
