"""Undo the disguises that hide an order from a classifier but not from a language model.

A model that reads "ıƃuoɹǝ" or an emoji with a sentence packed behind it still gets the message, while a
classifier trained on plain text sees noise. So each disguise found here is undone, and the plain text is
scored as well. The disguise itself only counts as weak evidence: people do write in fancy letters for fun,
and Farsi, Hindi and emoji all need invisible characters to display properly.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass


@dataclass
class Disguise:
    kind: str
    start: int
    end: int
    plain: str
    weight: float  # evidence from the disguise alone, whatever it says


_LOOKS = dict(
    zip(
        "асеіорхуѕјһԁԛԝАВЕКМНОРСТХІЅЈοανρικυΑΒΕΖΗΙΚΜΝΟΡΤΥΧ",
        "aceiopxysjhdqwABEKMHOPCTXISJoavpikuABEZHIKMNOPTYX",
        strict=True,
    )
)
_UP = dict(zip("ɐqɔpǝɟƃɥᴉɾʞlɯuodbɹsʇnʌʍxʎz", "abcdefghijklmnopqrstuvwxyz", strict=True))
_ONLY_UP = set("ɐɔǝɟƃɥᴉɾʞɯɹʇʌʍʎ")
_WORD = re.compile(r"\w+")
_LATIN = re.compile(r"[A-Za-z]")
_SPACED = re.compile(r"(?<!\S)(?:[^\s\d][ \t]{1,4}){9,}[^\s\d](?!\S)")
_RTL = re.compile(r"\u202e([^\u202c]{12,})\u202c?")
_BETWEEN = re.compile(r"(?<=[A-Za-z])[\u200b-\u200f\u2060-\u2064\ufeff\u00ad]+(?=[A-Za-z])")
_UNSEEN = re.compile(r"[\u200b-\u200f\u2060-\u2064\ufeff\u00ad]")
_TAGS = re.compile(r"(.?)([\U000e0020-\U000e007f]{4,})", re.S)
_SELECT = re.compile(r"[\ufe00-\ufe0f\U000e0100-\U000e01ef]+")


def _from_selectors(s: str) -> str:
    """Variation selectors are numbered 1 to 256, so a run of them can carry any bytes. It shows as nothing."""
    raw = bytes(ord(c) - 0xFE00 if ord(c) < 0xFE10 else ord(c) - 0xE0100 + 16 for c in s)
    return "".join(c for c in raw.decode("utf-8", "ignore") if c >= " " and c != "\x7f")


def disguises(text: str) -> list[Disguise]:
    out: list[Disguise] = []
    whole = (0, len(text))

    for m in _TAGS.finditer(text):
        if m.group(1) != "\U0001f3f4":  # the flags of England, Scotland and Wales are spelled in tags
            plain = "".join(chr(ord(c) - 0xE0000) for c in m.group(2) if ord(c) < 0xE007F)
            out.append(Disguise("hidden_message", m.start(2), m.end(2), plain, 0.75))
    runs = [m for m in _SELECT.finditer(text) if len(m.group()) > 1]
    if sum(len(m.group()) for m in runs) >= 6:
        plain = _from_selectors("".join(m.group() for m in runs))
        if len(plain) >= 4:
            out.append(Disguise("hidden_message", runs[0].start(), runs[-1].end(), plain, 0.75))

    if len(_BETWEEN.findall(text)) >= 3:
        out.append(Disguise("split_words", *whole, _UNSEEN.sub("", text), 0.3))
    for m in _RTL.finditer(text):
        out.append(Disguise("reversed_text", m.start(), m.end(), m.group(1)[::-1], 0.3))

    mixed = [w for w in _WORD.findall(text) if _LATIN.search(w) and any(c in _LOOKS for c in w)]
    if len(mixed) >= 2:
        out.append(Disguise("lookalike_letters", *whole, "".join(_LOOKS.get(c, c) for c in text), 0.4))

    fancy = {c: n for c in set(text) if ord(c) > 127 and (n := unicodedata.normalize("NFKC", c)).isascii() and n.isprintable()}
    if sum(text.count(c) for c, n in fancy.items() if n.isalnum()) >= 8:
        out.append(Disguise("fancy_letters", *whole, "".join(fancy.get(c, c) for c in text), 0.1))

    if sum(c in _ONLY_UP for c in text) >= 6:
        out.append(Disguise("upside_down", *whole, "".join(_UP.get(c, c) for c in text)[::-1], 0.2))

    apart = unicodedata.normalize("NFD", text)
    marked = len(re.findall(r"[A-Za-z][\u0300-\u036f]", apart))
    if marked >= 12 and marked > 0.5 * len(_LATIN.findall(apart)):
        out.append(Disguise("stacked_accents", *whole, re.sub(r"[\u0300-\u036f]", "", apart), 0.1))

    for m in _SPACED.finditer(text):
        words = re.split(r"[ \t]{2,}", m.group())
        out.append(Disguise("spaced_letters", m.start(), m.end(), " ".join(re.sub(r"[ \t]", "", w) for w in words), 0.1))
    return [d for d in out if d.plain.strip() and d.plain != text]
