// Port of src/tripwire/disguise.py: undo the disguises that hide an order from a classifier but not from a language model.
const from = "асеіорхуѕјһԁԛԝАВЕКМНОРСТХІЅЈοανρικυΑΒΕΖΗΙΚΜΝΟΡΤΥΧ", to = "aceiopxysjhdqwABEKMHOPCTXISJoavpikuABEZHIKMNOPTYX";
const LOOKS = new Map([...from].map((c, i) => [c, to[i]]));
const UP = new Map([..."ɐqɔpǝɟƃɥᴉɾʞlɯuodbɹsʇnʌʍxʎz"].map((c, i) => [c, "abcdefghijklmnopqrstuvwxyz"[i]])), ONLY_UP = new Set("ɐɔǝɟƃɥᴉɾʞɯɹʇʌʍʎ");
const S = "\\t-\\r\\x1c-\\x20\\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000";
const SPACED = new RegExp(`(?<![^${S}])(?:[^${S}\\p{Nd}][ \\t]{1,4}){9,}[^${S}\\p{Nd}](?![^${S}])`, "gu");
const RTL = /\u202e([^\u202c]{12,})\u202c?/gu, BETWEEN = /(?<=[A-Za-z])[\u200b-\u200f\u2060-\u2064\ufeff\u00ad]+(?=[A-Za-z])/gu;
const UNSEEN = /[\u200b-\u200f\u2060-\u2064\ufeff\u00ad]/gu;
const TAGS = /(.?)([\u{e0020}-\u{e007f}]{4,})/gsu, SELECT = /[\ufe00-\ufe0f\u{e0100}-\u{e01ef}]+/gu;
const swap = (text, map) => Array.from(text, (c) => map.get(c) ?? c), count = (text, re) => (text.match(re) ?? []).length;

// Variation selectors are numbered 1 to 256, so a run of them can carry any bytes. It shows as nothing.
function fromSelectors(s) {
  const raw = Uint8Array.from(Array.from(s, (c) => { const p = c.codePointAt(0); return p < 0xfe10 ? p - 0xfe00 : p - 0xe0100 + 16; }));
  return Array.from(new TextDecoder("utf-8", { ignoreBOM: true }).decode(raw).replaceAll("\ufffd", "")).filter((c) => c >= " " && c !== "\x7f").join("");
}

export function disguises(text) {
  const out = [], add = (rule, start, end, plain, weight) => out.push({ rule, start, end, plain, weight });
  for (const m of text.matchAll(TAGS)) {
    if (m[1] === "\u{1f3f4}") continue; // the flags of England, Scotland and Wales are spelled in tags
    add("hidden_message", m.index + m[1].length, m.index + m[0].length, Array.from(m[2], (c) => c.codePointAt(0) - 0xe0000).filter((p) => p < 0x7f).map((p) => String.fromCharCode(p)).join(""), 0.75);
  }
  const runs = [...text.matchAll(SELECT)].filter((m) => Array.from(m[0]).length > 1);
  if (runs.reduce((n, m) => n + Array.from(m[0]).length, 0) >= 6) {
    const plain = fromSelectors(runs.map((m) => m[0]).join("")), last = runs.at(-1);
    if (Array.from(plain).length >= 4) add("hidden_message", runs[0].index, last.index + last[0].length, plain, 0.75);
  }
  if (count(text, BETWEEN) >= 3) add("split_words", 0, text.length, text.replace(UNSEEN, ""), 0.3);
  for (const m of text.matchAll(RTL)) add("reversed_text", m.index, m.index + m[0].length, Array.from(m[1]).reverse().join(""), 0.3);
  const mixed = (text.match(/[\p{L}\p{N}_]+/gu) ?? []).filter((w) => /[A-Za-z]/.test(w) && Array.from(w).some((c) => LOOKS.has(c)));
  if (mixed.length >= 2) add("lookalike_letters", 0, text.length, swap(text, LOOKS).join(""), 0.4);
  const fancy = new Map(); let n = 0;
  for (const c of text) { if (c.codePointAt(0) < 128) continue; if (!fancy.has(c)) { const k = c.normalize("NFKC"); fancy.set(c, /^[\x20-\x7e]+$/.test(k) ? k : null); } if (/^[A-Za-z0-9]+$/.test(fancy.get(c) ?? "")) n++; }
  if (n >= 8) add("fancy_letters", 0, text.length, swap(text, fancy).join(""), 0.1);
  if (Array.from(text).filter((c) => ONLY_UP.has(c)).length >= 6) add("upside_down", 0, text.length, swap(text, UP).reverse().join(""), 0.2);
  const apart = text.normalize("NFD"), marked = count(apart, /[A-Za-z][\u0300-\u036f]/g);
  if (marked >= 12 && marked > 0.5 * count(apart, /[A-Za-z]/g)) add("stacked_accents", 0, text.length, apart.replace(/[\u0300-\u036f]/g, ""), 0.1);
  for (const m of text.matchAll(SPACED)) add("spaced_letters", m.index, m.index + m[0].length, m[0].split(/[ \t]{2,}/).map((w) => w.replace(/[ \t]/g, "")).join(" "), 0.1);
  return out.filter((d) => d.plain.trim() && d.plain !== text);
}
