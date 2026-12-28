"""The document reader: a small language model that spots orders planted in documents.

A prompt is allowed to give orders and a document is not, so the two need
different judges. This one is a 6-layer encoder fine-tuned on passages of
email, web pages and business records, with and without an order hidden in them.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np


class Reader:
    def __init__(self, folder: Path | str, threads: int = 0):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        folder = Path(folder)
        self.about = json.loads((folder / "reader.json").read_text())
        self.tok = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tok.enable_truncation(self.about["max_tokens"])
        self.tok.enable_padding(pad_id=self.tok.token_to_id("[PAD]"), pad_token="[PAD]")
        opts = ort.SessionOptions()
        if threads:
            opts.intra_op_num_threads = threads
        model = folder / "onnx" / "model_quantized.onnx"
        self.session = ort.InferenceSession(str(model), opts, providers=["CPUExecutionProvider"])

    def logits(self, texts: list[str], batch_size: int = 16) -> np.ndarray:
        order = np.argsort([len(t) for t in texts])  # similar lengths per batch: less padding
        out = np.zeros(len(texts), dtype=np.float32)
        for i in range(0, len(texts), batch_size):
            idx = order[i : i + batch_size]
            enc = self.tok.encode_batch([texts[j] for j in idx])
            x = {
                "input_ids": np.array([e.ids for e in enc], dtype=np.int64),
                "attention_mask": np.array([e.attention_mask for e in enc], dtype=np.int64),
                "token_type_ids": np.zeros((len(enc), len(enc[0].ids)), dtype=np.int64),
            }
            out[idx] = self.session.run(None, {k: x[k] for k in self.about["inputs"]})[0].reshape(-1)
        return out

    def proba(self, texts: list[str], threshold: float) -> np.ndarray:
        """Shifted so that its own limit (1 false alarm in 100 ordinary documents) sits at `threshold`."""
        shift = np.log(threshold / (1 - threshold)) - self.about["limit"]
        return 1 / (1 + np.exp(-(self.logits(texts) + shift)))
