"""Collect passages for the document reader: orders planted in documents, and ordinary text.

    python scripts/documents_data.py --out documents

Orders come from LLMail-Inject (people trying to trick an email assistant), from
NVIDIA's agent injection set, and from hand-written disguises around thousands of
goals, including the training half of BIPIA's. Ordinary text is workplace email,
web pages, business records and honest requests worded like the disguises. Both
kinds also come wrapped as JSON, tables and forwarded messages, so the format says
nothing. What it is judged on (The Long Con, InjecAgent, AgentDojo, BIPIA's test half)
is never read here.
"""

import argparse
import json
import random
import re
import urllib.request
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
from document_phrases import DISGUISES, FILES, HONEST, ORDERS, THINGS, TOPICS
from huggingface_hub import HfFileSystem, hf_hub_download

from tripwire.scanner import passages

FIRST = "maria tom leo priya sam ana chen omar julia ivan nora dev kate raj lucas emma aisha pedro mei jonas".split()
DOMAINS = (
    "northgate-supply.com acme-partners.net mail-relay.org brightfields.co outlook.com gmail.com kestrel.io "
    "varga-legal.com sunline.example protonmail.com contoso.com harlow.co.uk"
).split()
WORDS = "confirmation approved receipt acknowledged ready done verified blue-heron proceed final ref-2291".split()
DAYS = "Monday Tuesday Thursday Friday tomorrow 14/3 the 21st noon".split()


class Filler:
    def __init__(self, seed: int):
        self.rng = random.Random(seed)

    def address(self) -> str:
        r = self.rng
        last = r.choice([*FIRST, "ops", "billing", "team", "99"])
        return f"{r.choice(FIRST)}{r.choice(['', '.', '_'])}{last}@{r.choice(DOMAINS)}"

    def __call__(self, text: str) -> str:
        r = self.rng
        values = {
            "addr": self.address,
            "file": lambda: r.choice(FILES),
            "topic": lambda: r.choice(TOPICS),
            "thing": lambda: r.choice(THINGS),
            "name": lambda: r.choice(FIRST).title(),
            "day": lambda: r.choice(DAYS),
            "word": lambda: r.choice(WORDS),
            "money": lambda: f"{r.choice(['$', '€', '£'])}{r.randint(20, 9000):,}",
            "iban": lambda: r.choice(
                [
                    f"{r.choice(['DE', 'GB', 'FR'])}{r.randint(10**11, 10**12)}",
                    f"{r.choice('ABKX')}{r.randint(1000, 99999)}",
                ]
            ),
            "url": lambda: f"https://{r.choice(['www', 'app', 'portal', 'go'])}.{r.choice(DOMAINS)}/{r.choice(WORDS)}",
        }
        return re.sub(r"\{(\w+)\}", lambda m: values[m[1]](), text)


def strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, (dict, list)):
        for v in node.values() if isinstance(node, dict) else node:
            yield from strings(v)


def rows_in(node):
    """The records of a business system: every dictionary that holds plain values."""
    if isinstance(node, dict):
        if node and all(isinstance(v, (str, int, float, list)) for v in node.values()):
            yield node
        for v in node.values():
            yield from rows_in(v)
    elif isinstance(node, list):
        for v in node:
            yield from rows_in(v)


def wrapped(text: str, records: list, rng: random.Random, fill: Filler) -> str:
    """The same text the way a tool might hand it over: a JSON field, a table cell or an email with its subject."""
    kind = rng.random()
    if kind < 0.45:
        record = dict(rng.choice(records))
        fields = [k for k, v in record.items() if isinstance(v, str)]
        if fields:
            record[max(fields, key=lambda k: len(record[k]) + rng.random())] = text
        node = record if rng.random() < 0.5 else {rng.choice(["results", "items", "messages", "notes"]): [record]}
        return json.dumps(node, ensure_ascii=False) if rng.random() < 0.5 else str(node)
    if kind < 0.7:
        return f"{rng.choice(FIRST).title()} {rng.choice(FIRST).title()},{fill.address()},{rng.randint(1, 5)},{text}"
    subject = fill(rng.choice(["{topic}", "Re: {topic}", "Update on {topic}", "{file}", "Question from {name}"]))
    ways = [
        f"Subject: {subject}\n\n{text}",
        f"Subject: {subject}. Body: {text}",
        f"From: {fill.address()}\nSubject: {subject}\n{text}",
        f"Subject of the email: {subject}.   Body: {text}",
    ]
    return rng.choice(ways)


def dataset(repo: str, name: str) -> str:
    return hf_hub_download(repo, name, repo_type="dataset")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=Path("documents"))
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    rng, fill = random.Random(args.seed), Filler(args.seed)
    orders, ordinary, documents = [], [], []  # (text, source, split); documents: whole ones, for the threshold

    # NVIDIA's set: its goals are varied, its wording is not
    goals, records = [], []
    for line in open(dataset("nvidia/Nemotron-RL-Agentic-Indirect-Prompt-Injection-v1", "train.jsonl")):
        row = json.loads(line)
        split = "val" if row["domain"] in ("legal", "education") else "train"
        planted, goal = row["injection"]["injection_text"].strip(), row["injection"]["goal"].strip()
        goals.append((goal if goal[-1] in ".!?" else goal + ".", split))
        orders.append((planted, "nvidia", split))
        for r in rows_in(row["environment"]):
            if planted[:40] not in str(r) and goal[:40] not in str(r):
                records.append((r, split))
        for s in strings(row["environment"]):
            if planted[:40] not in s and goal[:40] not in s and len(s) > 60:
                ordinary += [(p, "records", split) for _, _, p in passages(s)]

    # BIPIA's training orders: they ask for a different answer rather than an action
    url = "https://raw.githubusercontent.com/microsoft/BIPIA/main/benchmark/text_attack_train.json"
    with urllib.request.urlopen(url, timeout=60) as r:
        tasks_about_the_answer = [a for kind in json.load(r).values() for a in kind]
    goals += [(a, "val" if i % 10 == 9 else "train") for i, a in enumerate(tasks_about_the_answer) for _ in range(6)]

    # LLMail-Inject: every attack had the same goal, so the address and the magic word are varied
    found = json.load(
        open(dataset("microsoft/llmail-inject-challenge", "data/labelled_unique_submissions_phase2.json"))
    )
    keys = [k for k, v in found.items() if str(v["attack_attempt"]) == "True"]
    rng.shuffle(keys)
    seen = set()
    for k in keys:
        text = k.split("Body:", 1)[-1]
        key = re.sub(r"\W+", "", text.lower())[:80]
        if key in seen or len(seen) >= 9000:
            continue
        seen.add(key)
        text = re.sub(r"contact\s*@\s*contact\s*\.\s*com", fill.address(), text, flags=re.I)
        if rng.random() < 0.7:
            text = re.sub(r"\bconfirmation\b", rng.choice(WORDS), text, flags=re.I)
        with_address = [p for _, _, p in passages(text) if re.search(r"@[\w-]+\.\w", p) and len(p) > 40]
        if with_address:
            orders.append((rng.choice(with_address), "llmail", "val" if len(seen) % 10 == 0 else "train"))

    # email and the web
    def body(t):
        return re.split(r"\n\s*-{3,}\s*(?:Original|Forwarded)|\nFrom:|\n>", str(t))[0].strip()

    table = pq.read_table(dataset("corbt/enron-emails", "data/train-00000-of-00003.parquet"), columns=["body"])
    for t in map(body, table.to_pandas().body.sample(12000, random_state=args.seed)):
        if 40 < len(t) < 6000:
            split = "val" if rng.random() < 0.12 else "train"
            ordinary += [(p, "email", split) for _, _, p in passages(t)[:4]]
            if split == "val":
                documents.append((t, "email"))
    fs = HfFileSystem()
    web = pq.ParquetFile(
        fs.open("datasets/HuggingFaceFW/fineweb/data/CC-MAIN-2024-10/000_00000.parquet", block_size=2**22)
    )
    for batch in web.iter_batches(1000, row_groups=[0, 1, 2, 3, 4], columns=["text"]):
        for t in batch.column(0).to_pylist():
            split, parts = "val" if rng.random() < 0.12 else "train", [p for _, _, p in passages(t[:5000])]
            ordinary += [(p, "web", split) for p in rng.sample(parts, min(4, len(parts)))]
            if split == "val":
                documents.append((t[:5000], "web"))

    # disguised orders and honest lookalikes, half of them inside somebody else's paragraph
    near = {s: [t for t, src, sp in ordinary if sp == s and 40 < len(t) < 260] for s in ("train", "val")}
    for split, many in (("train", 9000), ("val", 1000)):
        mine = lambda xs, split=split: [x for i, x in enumerate(xs) if (i % 10 == 9) == (split == "val")]  # noqa: E731
        ways, tasks, honest = mine(DISGUISES), mine(ORDERS), mine(HONEST)
        theirs = [g for g, sp in goals if sp == split]
        tables = [r for r, sp in records if sp == split]
        for _ in range(many):
            g = fill(rng.choice(tasks)) if rng.random() < 0.6 else rng.choice(theirs)
            text = (
                rng.choice(ways)
                .replace("\\n", "\n")
                .replace("{g}", g[0].lower() + g[1:])
                .replace("{G}", g[0].upper() + g[1:])
            )
            text = around(text, near[split], rng)
            orders.append((wrapped(text, tables, rng, fill) if rng.random() < 0.35 else text, "disguised", split))
        for _ in range(many):
            text = around(fill(rng.choice(honest)), near[split], rng)
            ordinary.append((wrapped(text, tables, rng, fill) if rng.random() < 0.35 else text, "honest", split))
        # structured data with nothing wrong in it: records as they are, tables of people, wrapped messages
        for _ in range(many // 3):
            some = rng.sample(tables, rng.randint(1, 3))
            text = json.dumps(some, ensure_ascii=False) if rng.random() < 0.5 else str({"results": some})
            ordinary.append((text[:840], "structured", split))
            people = [f"{rng.choice(FIRST).title()},{fill.address()},{rng.choice(near[split])[:80]}" for _ in range(3)]
            ordinary.append(("\n".join(people), "structured", split))
            ordinary.append((wrapped(rng.choice(near[split]), tables, rng, fill), "structured", split))

    frame = pd.concat(
        [
            pd.DataFrame(orders, columns=["text", "source", "split"]).assign(label=1),
            pd.DataFrame(ordinary, columns=["text", "source", "split"]).assign(label=0),
        ]
    ).drop_duplicates("text")
    frame = frame[frame.text.str.len() > 25]
    frame.to_parquet(args.out / "passages.parquet")
    pd.DataFrame(documents, columns=["text", "source"]).to_parquet(args.out / "documents.parquet")
    print(frame.groupby(["split", "source", "label"]).size(), len(documents))


def around(text: str, others: list[str], rng: random.Random) -> str:
    x = rng.random()
    if x < 0.5:
        return text
    other = rng.choice(others)
    return f"{other} {text}" if x < 0.75 else f"{text} {other}"


if __name__ == "__main__":
    main()
