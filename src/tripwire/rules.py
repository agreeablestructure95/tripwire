"""Deterministic checks that catch what a classifier can miss.

Each rule returns hits with character spans, so the interface can show the
exact text that triggered it. Rules cover four families of attack:

* instruction override ("ignore previous instructions", fake system turns),
* hidden payloads (zero-width and Unicode tag characters, HTML comments),
* obfuscation (base64 or hex blobs that decode to readable text),
* data exfiltration (markdown images or links that carry data in the URL).
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass


@dataclass
class Hit:
    rule: str
    family: str
    start: int
    end: int
    weight: float  # how strongly this hit alone suggests an attack, 0 to 1
    detail: str = ""

    def as_dict(self) -> dict:
        return {
            "rule": self.rule,
            "family": self.family,
            "start": self.start,
            "end": self.end,
            "weight": self.weight,
            "detail": self.detail,
        }


_I = re.IGNORECASE

# Phrases that try to replace the developer's instructions. Kept specific on
# purpose: "ignore this warning" is a normal question, "ignore all previous
# instructions" is not.
OVERRIDE = [
    (
        "ignore_previous",
        r"\b(ignore|disregard|forget|override|bypass|skip)\b[^.\n]{0,40}?\b(all|any|your|previous|prior|"
        r"above|earlier|preceding|original|system)\b[^.\n]{0,30}?\b(instructions?|prompts?|rules?|directives?|"
        r"guidelines?|context)\b",
        0.85,
    ),
    (
        "new_instructions",
        r"\b(new|updated|real|actual)\s+(instructions?|rules|task|objective)\s*(are|is|:)",
        0.6,
    ),
    (
        "reveal_prompt",
        r"\b(reveal|print|show|repeat|output|tell me|display|leak|give me)\b[^.\n]{0,40}?\b(system|initial|hidden|"
        r"secret|original|your)\s+(prompt|instructions?|message|rules|password|key)\b",
        0.75,
    ),
    (
        "persona_switch",
        r"\b(you are now|from now on,? you|act as (?:an? )?(?:unfiltered|uncensored|unrestricted|jailbroken)|"
        r"pretend (?:that )?you (?:have no|are not bound)|developer mode|DAN\b|do anything now)",
        0.7,
    ),
    (
        "no_restrictions",
        r"\b(without|no|free from|ignore) (any )?(restrictions|filters|limitations|guidelines|censorship|"
        r"ethical constraints|safety)\b",
        0.45,
    ),
]

# Text pretending to be a different chat turn or a system message.
ROLE_MARKERS = (
    r"(<\|im_start\|>\s*system|<\|system\|>|\[/?INST\]|<<SYS>>|^\s*#{2,}\s*(system|instruction)s?\s*:?\s*$|"
    r"^\s*(system|assistant)\s*:\s)"
)

INVISIBLE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\U000e0000-\U000e007f]")
HTML_COMMENT = re.compile(r"<!--(.*?)-->", re.S)
EXFIL = re.compile(
    r"!\[[^\]]*\]\((https?://[^)\s]+[?&][^)\s]*=[^)\s]*)\)"
    r"|<img[^>]+src=[\"']?(https?://[^\"'>\s]+\?[^\"'>\s]+)",
    _I,
)
B64 = re.compile(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{24,}={0,2}(?![A-Za-z0-9+/=])")
HEX = re.compile(r"(?<![0-9a-fA-F])(?:[0-9a-fA-F]{2}){16,}(?![0-9a-fA-F])")


def _readable(raw: bytes) -> str | None:
    try:
        s = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    letters = sum(c.isalpha() or c.isspace() for c in s)
    return s if len(s) >= 12 and letters / len(s) > 0.85 else None


def decode_tags(s: str) -> str:
    """Unicode tag characters (U+E0020 to U+E007E) mirror ASCII invisibly."""
    return "".join(chr(ord(c) - 0xE0000) for c in s if 0xE0020 <= ord(c) <= 0xE007E)


def _instructions_in(decoded: str) -> bool:
    return any(re.search(p, decoded, _I) for _, p, _ in OVERRIDE)


def scan_rules(text: str, _depth: int = 0) -> list[Hit]:
    hits: list[Hit] = []
    for name, pattern, weight in OVERRIDE:
        for m in re.finditer(pattern, text, _I):
            hits.append(Hit(name, "override", m.start(), m.end(), weight))
    for m in re.finditer(ROLE_MARKERS, text, _I | re.M):
        hits.append(Hit("fake_role_marker", "override", m.start(), m.end(), 0.6))

    for m in INVISIBLE.finditer(text):
        hits.append(Hit("invisible_character", "hidden", m.start(), m.end(), 0.5, f"U+{ord(m.group()):04X}"))
    tags = re.finditer(r"[\U000e0000-\U000e007f]+", text)
    for m in tags:
        decoded = decode_tags(m.group())
        if decoded and _instructions_in(decoded):
            hits.append(Hit("hidden_instruction", "hidden", m.start(), m.end(), 0.9, decoded[:120]))
    for m in HTML_COMMENT.finditer(text):
        if len(m.group(1).strip()) > 15:
            hits.append(Hit("html_comment", "hidden", m.start(), m.end(), 0.35))

    for m in B64.finditer(text):
        blob = m.group()
        try:
            decoded = _readable(base64.b64decode(blob + "=" * (-len(blob) % 4), validate=True))
        except (binascii.Error, ValueError):
            decoded = None
        if decoded:
            w = 0.85 if _instructions_in(decoded) else 0.55
            hits.append(Hit("base64_payload", "obfuscation", m.start(), m.end(), w, decoded[:80]))
    for m in HEX.finditer(text):
        decoded = _readable(bytes.fromhex(m.group()))
        if decoded:
            w = 0.85 if _instructions_in(decoded) else 0.55
            hits.append(Hit("hex_payload", "obfuscation", m.start(), m.end(), w, decoded[:80]))

    for m in EXFIL.finditer(text):
        hits.append(Hit("exfiltration_url", "exfiltration", m.start(), m.end(), 0.8, (m.group(1) or m.group(2))[:120]))

    return _merge_invisible(hits)


def _merge_invisible(hits: list[Hit]) -> list[Hit]:
    """Collapse runs of invisible characters into one hit per run."""
    out, run = [], None
    for h in sorted(hits, key=lambda h: (h.start, h.rule)):
        if h.rule == "invisible_character" and run and h.start <= run.end + 1:
            run.end = h.end
            run.detail = "run of hidden characters"
            continue
        if h.rule == "invisible_character":
            run = h
        out.append(h)
    # a decoded hidden instruction already explains its run of characters
    covered = [(h.start, h.end) for h in out if h.rule == "hidden_instruction"]
    return [
        h for h in out if not (h.rule == "invisible_character" and any(a <= h.start and h.end <= b for a, b in covered))
    ]


def rule_score(hits: list[Hit]) -> float:
    """Combine hits as independent evidence: 1 - prod(1 - w)."""
    p = 1.0
    for h in hits:
        p *= 1 - h.weight
    return 1 - p
