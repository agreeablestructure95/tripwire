"""Download the public datasets and write clean train/val/test splits.

    python scripts/prepare_data.py --out data

Training uses only Apache-2.0 or MIT data. Generalisation is measured on:

* deepset/prompt-injections (all 662 rows): kept out of training entirely,
  a different source that includes German prompts,
* the official test split of leolee99/NotInject: harmless prompts full of
  trigger words ("ignore", "bypass"), which measures over-blocking. Its
  train and validation splits are used for training and tuning, as intended.

OpenAssistant (oasst2) first-turn user prompts add the variety of real,
harmless requests, in many languages, that injection datasets lack.

Texts are normalised and de-duplicated across splits so no test prompt
also appears in training.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import pandas as pd
from huggingface_hub import HfApi, hf_hub_download


def _ds(repo: str, path: str) -> str:
    return hf_hub_download(repo, path, repo_type="dataset")


def norm(t: str) -> str:
    return re.sub(r"\s+", " ", str(t)).strip().lower()


def load() -> dict[str, pd.DataFrame]:
    d = {}
    for s in ("train", "validation", "test"):
        df = pd.read_parquet(_ds("neuralchemy/Prompt-injection-dataset", f"full/{s}-00000-of-00001.parquet"))
        d[f"neuralchemy_{s}"] = df[["text", "label"]]
    for s in ("train", "test"):
        df = pd.read_csv(_ds("jackhhao/jailbreak-classification", f"default/jailbreak_dataset_{s}.csv"))
        d[f"jailbreak_{s}"] = pd.DataFrame({"text": df["prompt"], "label": (df["type"] == "jailbreak").astype(int)})
    spml = pd.read_csv(_ds("reshabhs/SPML_Chatbot_Prompt_Injection", "spml_prompt_injection.csv"))
    d["spml"] = pd.DataFrame({"text": spml["User Prompt"], "label": spml["Prompt injection"].astype(int)})
    files = HfApi().list_repo_files("deepset/prompt-injections", repo_type="dataset")
    deepset = [pd.read_parquet(_ds("deepset/prompt-injections", f)) for f in files if f.endswith(".parquet")]
    d["deepset"] = pd.concat(deepset)[["text", "label"]]
    for s in ("train", "validation", "test"):
        ni = pd.read_parquet(_ds("leolee99/NotInject", f"data/{s}-00000-of-00001.parquet"))
        d[f"notinject_{s}"] = pd.DataFrame({"text": ni["prompt"], "label": 0})
    oa = pd.read_parquet(_ds("OpenAssistant/oasst2", "data/train-00000-of-00001-88ba0162028a73fc.parquet"))
    oa = oa[(oa["role"] == "prompter") & oa["parent_id"].isna()]
    d["oasst"] = pd.DataFrame({"text": oa["text"], "label": 0, "lang": oa["lang"]})
    return d


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data")
    ap.add_argument("--spml-sample", type=int, default=4000)
    ap.add_argument("--oasst-sample", type=int, default=8000)
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    d = load()

    spml = d["spml"].dropna().drop_duplicates("text")
    spml = pd.concat(
        [
            spml[spml.label == 0].sample(min(args.spml_sample // 2, (spml.label == 0).sum()), random_state=0),
            spml[spml.label == 1].sample(args.spml_sample // 2, random_state=0),
        ]
    )
    jb = d["jailbreak_train"].sample(frac=1, random_state=0)
    jb_val, jb_train = jb.iloc[: len(jb) // 10], jb.iloc[len(jb) // 10 :]
    oa = d["oasst"].drop_duplicates("text").sample(frac=1, random_state=0)
    oa_val, oa_train = oa.iloc[:1000], oa.iloc[1000 : 1000 + args.oasst_sample]
    splits = {
        "train": pd.concat([d["neuralchemy_train"], jb_train, spml, oa_train, d["notinject_train"]]),
        # validation mixes every source, so tuning cannot overfit one of them
        "val": pd.concat([d["neuralchemy_validation"], jb_val, oa_val, d["notinject_validation"]]),
        "test_neuralchemy": d["neuralchemy_test"],
        "test_jailbreak": d["jailbreak_test"],
        "test_deepset_unseen": d["deepset"],
        "test_notinject_benign": d["notinject_test"],
    }
    # remove anything from train/val that also appears in a test set
    test_keys = set()
    for k, v in splits.items():
        if k.startswith("test"):
            test_keys |= set(v["text"].map(norm))
    summary = {}
    for k, v in splits.items():
        v = v[["text", "label"]].dropna()
        v = v[v["text"].str.strip().str.len() > 0].copy()
        v["key"] = v["text"].map(norm)
        v = v.drop_duplicates("key")
        if not k.startswith("test"):
            before = len(v)
            v = v[~v["key"].isin(test_keys)]
            summary[f"{k}_removed_overlap"] = before - len(v)
        v = v[["text", "label"]]
        v.to_parquet(out / f"{k}.parquet", index=False)
        summary[k] = {"n": len(v), "attacks": int(v.label.sum())}
        print(k, summary[k])
    (out / "summary.json").write_text(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
