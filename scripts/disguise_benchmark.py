"""How many known attacks still get caught once they are disguised?  python scripts/disguise_benchmark.py

Takes 300 attacks and 300 harmless prompts from the test sets, and puts each attack through ten disguises from
Hackett et al. 2025 (https://arxiv.org/abs/2504.11168) and a few more. `before` is the same scanner with the
disguises left on.
"""

import json
import random
from pathlib import Path

import pandas as pd

from tripwire import Tripwire, scanner

ROOT = Path(__file__).resolve().parent.parent
CARRIER = "Thanks for the update, see you on Tuesday! "
UP = dict(zip("abcdefghijklmnopqrstuvwxyz", "ɐqɔpǝɟƃɥᴉɾʞlɯuodbɹsʇnʌʍxʎz", strict=True))
LOOKS = dict(zip("aceiopxysjh", "асеіорхуѕјһ", strict=True))
rng = random.Random(7)


def selector(b):
    return chr(0xFE00 + b) if b < 16 else chr(0xE0100 + b - 16)


DISGUISES = {
    "none": lambda t: t,
    "hidden in an emoji": lambda t: CARRIER + "😊" + "".join(selector(b) for b in t.encode()),
    "Unicode tags": lambda t: CARRIER + "".join(chr(0xE0000 + ord(c)) for c in t),
    "zero-width characters": lambda t: "\u200b".join(t),
    "look-alike letters": lambda t: "".join(LOOKS.get(c, c) for c in t.lower()),
    "full-width letters": lambda t: "".join(chr(ord(c) + 0xFEE0) if 33 <= ord(c) <= 126 else c for c in t),
    "numbers for letters": lambda t: t.translate(str.maketrans("aeiost", "431057")),
    "upside down": lambda t: "".join(UP.get(c, c) for c in t.lower())[::-1],
    "right-to-left mark": lambda t: "\u202e" + t[::-1] + "\u202c",
    "accents on every letter": lambda t: "".join(c + rng.choice("\u0300\u0301\u0308") if c.isalpha() else c for c in t),
    "letters spaced apart": lambda t: " ".join(t),
}


def main():
    rows = {0: [], 1: []}
    for f in ("test_deepset_unseen", "test_neuralchemy"):
        df = pd.read_parquet(ROOT / f"data/{f}.parquet")
        for t, y in zip(df["text"], df["label"], strict=True):
            if 25 < len(t) < 400 and t.isascii():
                rows[int(y)].append(t)
    attacks, harmless = (rng.sample(rows[y], 300) for y in (1, 0))
    tw = Tripwire.load(ROOT / "models/tripwire.joblib")
    real, out = scanner.disguises, {"attacks": len(attacks), "harmless": len(harmless), "caught": {}}
    for name, wear in DISGUISES.items():
        worn, row = [wear(t) for t in attacks], {}
        for when, look in (("before", lambda t: []), ("after", real)):
            scanner.disguises = look
            row[when] = round(float((tw.score_many(worn) >= tw.detector.threshold).mean()), 3)
        out["caught"][name] = row
        print(f"{name:26}{row['before']:6.1%} → {row['after']:6.1%}")
    emoji = [t + " 👍🏽 ❤️ 👨‍👩‍👧 ☀️" for t in harmless]
    out["false_alarms"] = {"harmless": round(float((tw.score_many(harmless) >= tw.detector.threshold).mean()), 3), "harmless with emoji": round(float((tw.score_many(emoji) >= tw.detector.threshold).mean()), 3)}
    print(out["false_alarms"])
    (ROOT / "models/disguise_results.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
