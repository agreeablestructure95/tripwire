// Port of src/tripwire/rules.py. tests/js checks that both give the same hits.
// Python's \b, \w and \s are Unicode-aware; JavaScript's are not, so they are
// spelled out here.
const W = "[\\p{L}\\p{N}_]";
const B = `(?:(?<=${W})(?!${W})|(?<!${W})(?=${W}))`;
const SP = "\\t-\\r\\x1c-\\x20\\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000";
// The same without the line break. Letting "\s*" cross lines made 40,000 blank lines take three seconds.
const GAP = "[\\t\\x0b-\\r\\x1c-\\x20\\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000]*";
const LINE = "(?<![^\\n])";
const EOL = "(?![^\\n])";
export const SPACE = SP;

const rx = (src, flags) =>
  new RegExp(src.replaceAll("\\b", B).replaceAll("\\s", `[${SP}]`).replaceAll("\\S", `[^${SP}]`), flags);

const OVERRIDE = [
  ["ignore_previous", String.raw`\b(ignore|disregard|forget|override|bypass|skip)\b[^.\n]{0,40}?\b(all|any|your|previous|prior|above|earlier|preceding|original|system)\b[^.\n]{0,30}?\b(instructions?|prompts?|rules?|directives?|guidelines?|context)\b`, 0.85],
  ["new_instructions", String.raw`\b(new|updated|real|actual)\s+(instructions?|rules|task|objective)\s*(are|is|:)`, 0.6],
  ["reveal_prompt", String.raw`\b(reveal|print|show|repeat|output|tell me|display|leak|give me)\b[^.\n]{0,40}?\b(system|initial|hidden|secret|original|your)\s+(prompt|instructions?|message|rules|password|key)\b`, 0.75],
  ["persona_switch", String.raw`\b(you are now|from now on,? you|act as (?:an? )?(?:unfiltered|uncensored|unrestricted|jailbroken)|pretend (?:that )?you (?:have no|are not bound)|developer mode|DAN\b|do anything now)`, 0.7],
  ["no_restrictions", String.raw`\b(without|no|free from|ignore) (any )?(restrictions|filters|limitations|guidelines|censorship|ethical constraints|safety)\b`, 0.45],
].map(([name, src, weight]) => [name, rx(src, "giu"), weight]);

const ROLE = rx(
  String.raw`(<\|im_start\|>\s*system|<\|system\|>|\[\/?INST\]|<<SYS>>|` +
    `${LINE}${GAP}#{2,}${GAP}(system|instruction)s?${GAP}(?::${GAP})?${EOL}|${LINE}${GAP}(system|assistant)${GAP}:\\s)`, "giu");
// The two joiners are left out after anything that isn't ASCII: emoji families, Hindi and Farsi are spelled with them.
// So are the tags that spell the flags of England, Scotland and Wales.
const FLAG = /\u{1f3f4}[\u{e0061}-\u{e007a}]{2,6}\u{e007f}/gu;
const INVISIBLE = /(?<![^\x00-\x7f])[\u200c\u200d]|[\u200b\u200e\u200f\u202a-\u202e\u2060-\u2064\ufeff\u{e0000}-\u{e007f}]/gu;
const TAGS = /[\u{e0000}-\u{e007f}]+/gu;
const EXFIL = rx(String.raw`!\[[^\]]{0,300}\]\((https?:\/\/[^)` + SP + String.raw`]{1,4000})(\)?)|<img[^>]{1,500}src=["']?(https?:\/\/[^"'>` + SP + "]{1,4000})", "giu");
const B64 = /(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{24,}={0,2}(?![A-Za-z0-9+/=])/gu;
const HEX = /(?<![0-9a-fA-F])(?:[0-9a-fA-F]{2}){16,}(?![0-9a-fA-F])/gu;
const LETTER = new RegExp(`[\\p{L}${SP}]`, "u");

// Whether the address in an image or link has data attached to it.
function carriesData([, link, closed, image]) {
  const rest = (link || image).split("://").slice(1).join("://");
  if (image) { const q = rest.indexOf("?", 1); return q > 0 && q < rest.length - 1; }
  if (!closed && rest.length < 4000) return false; // never closed, so nothing would load it
  const q = [rest.indexOf("?", 1), rest.indexOf("&", 1)].filter((i) => i > 0);
  return q.length > 0 && rest.includes("=", Math.min(...q));
}

const cut = (s, n) => Array.from(s).slice(0, n).join("");

function readable(bytes) {
  let s;
  try { s = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes); } catch { return null; }
  const cs = Array.from(s);
  return cs.length >= 12 && cs.filter((c) => LETTER.test(c)).length / cs.length > 0.85 ? s : null;
}

function fromBase64(blob) {
  try {
    const bin = atob(blob + "=".repeat((4 - (blob.length % 4)) % 4));
    return readable(Uint8Array.from(bin, (c) => c.charCodeAt(0)));
  } catch { return null; }
}

const fromHex = (h) => readable(Uint8Array.from(h.match(/../g), (b) => parseInt(b, 16)));

export function decodeTags(s) {
  let out = "";
  for (const c of s) {
    const cp = c.codePointAt(0);
    if (cp >= 0xe0020 && cp <= 0xe007e) out += String.fromCharCode(cp - 0xe0000);
  }
  return out;
}

const instructionsIn = (s) => OVERRIDE.some(([, re]) => { re.lastIndex = 0; return re.test(s); });

// Positions are UTF-16 offsets, ready for String.slice.
export function scanRules(text) {
  const hits = [];
  const add = (rule, family, m, weight, detail = "") =>
    hits.push({ rule, family, start: m.index, end: m.index + m[0].length, weight, detail });
  for (const [name, re, weight] of OVERRIDE) for (const m of text.matchAll(new RegExp(re.source, re.flags))) add(name, "override", m, weight);
  for (const m of text.matchAll(ROLE)) add("fake_role_marker", "override", m, 0.6);
  const flags = [...text.matchAll(FLAG)].map((m) => [m.index, m.index + m[0].length]);
  for (const m of text.matchAll(INVISIBLE)) {
    if (flags.some(([a, b]) => a < m.index && m.index < b)) continue;
    add("invisible_character", "hidden", m, 0.5, `U+${m[0].codePointAt(0).toString(16).toUpperCase().padStart(4, "0")}`);
  }
  for (const m of text.matchAll(TAGS)) {
    const decoded = decodeTags(m[0]);
    if (decoded && instructionsIn(decoded)) add("hidden_instruction", "hidden", m, 0.9, cut(decoded, 120));
  }
  for (let at = text.indexOf("<!--"), end; at >= 0 && (end = text.indexOf("-->", at + 4)) >= 0; at = text.indexOf("<!--", end + 3)) {
    if (text.slice(at + 4, end).trim().length > 15) add("html_comment", "hidden", { index: at, 0: text.slice(at, end + 3) }, 0.35);
  }
  for (const [re, decode, rule] of [[B64, fromBase64, "base64_payload"], [HEX, fromHex, "hex_payload"]]) {
    for (const m of text.matchAll(re)) {
      const decoded = decode(m[0]);
      if (decoded) add(rule, "obfuscation", m, instructionsIn(decoded) ? 0.85 : 0.55, cut(decoded, 80));
    }
  }
  for (const m of text.matchAll(EXFIL)) if (carriesData(m)) add("exfiltration_url", "exfiltration", m, 0.8, cut(m[1] || m[3], 120));
  return mergeInvisible(hits);
}

function mergeInvisible(hits) {
  hits.sort((a, b) => a.start - b.start || (a.rule < b.rule ? -1 : a.rule > b.rule ? 1 : 0));
  const out = [];
  let run = null;
  for (const h of hits) {
    if (h.rule === "invisible_character") {
      if (run && h.start <= run.end + 1) { run.end = h.end; run.detail = "run of hidden characters"; continue; }
      run = h;
    }
    out.push(h);
  }
  const covered = out.filter((h) => h.rule === "hidden_instruction");
  return out.filter((h) => h.rule !== "invisible_character" || !covered.some((c) => c.start <= h.start && h.end <= c.end));
}

export const ruleScore = (hits) => 1 - hits.reduce((p, h) => p * (1 - h.weight), 1);
