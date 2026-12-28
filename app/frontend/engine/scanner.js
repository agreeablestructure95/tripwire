// Port of src/tripwire/scanner.py.
import { ruleScore, scanRules, SPACE } from "./rules.js";
import { sigmoid } from "./lexical.js";

const SENTENCE = new RegExp(`(?:[^\\n.!?]|[.!?]+(?=[^${SPACE}]))+(?:[.!?]+|\\n|$)`, "gu");
const BLANK = new RegExp(`^[${SPACE}]*$`, "u");

export function sentences(text) {
  const spans = [...text.matchAll(SENTENCE)].filter((m) => !BLANK.test(m[0])).map((m) => [m.index, m.index + m[0].length]);
  return spans.length ? spans : [[0, text.length]];
}

export function chunks(text, target = 600) {
  const out = [];
  let start = null, end = null;
  for (const [s, e] of sentences(text)) {
    if (start === null) [start, end] = [s, e];
    else if (e - start > target) { out.push([start, end]); [start, end] = [s, e]; }
    else end = e;
  }
  out.push([start, end]);
  return out;
}

// Paragraphs, for the document reader. Long ones are cut between sentences, tiny ones join the next.
export function passages(text, target = 420) {
  const out = [];
  let start = null, end = null;
  const close = () => {
    for (let i = start; i < end; i += 2 * target) {
      const j = Math.min(i + 2 * target, end);
      if (!BLANK.test(text.slice(i, j).replaceAll("\n", ""))) out.push([i, j]);
    }
  };
  for (const [s, e] of sentences(text)) {
    if (start !== null) {
      const breaks = text.slice(end, s).split("\n").length - 1 + (text[end - 1] === "\n");
      if (e - start > target || (end - start >= 60 && breaks > 1)) { close(); start = null; }
    }
    if (start === null) start = s;
    end = e;
  }
  if (start !== null) close();
  return out;
}

export function verdict(score, threshold) {
  if (score >= Math.max(threshold, 0.5) + 0.2 || score >= 0.9) return "block";
  return score >= threshold ? "review" : "allow";
}

export class Scanner {
  // embed: async (texts) => array of 384-number vectors, or null before the
  // embedding model is loaded. Scans then use the word model and rules only.
  // read: async (texts) => one raw score per text from the document reader, or
  // null before it is loaded. Documents then go through the prompt detector.
  constructor(lexical, meta, embed = null, read = null) {
    Object.assign(this, { lexical, meta, embed, read });
  }

  async proba(texts) {
    const lex = texts.map((t) => this.lexical.proba(t));
    if (!this.embed) return lex;
    const { blend, semantic_coef: w, semantic_intercept: b } = this.meta;
    const vecs = await this.embed(texts);
    return lex.map((p, i) => (1 - blend) * p + blend * sigmoid(w.reduce((z, c, j) => z + c * vecs[i][j], b)));
  }

  async scan(text, explain = true) {
    const t0 = performance.now();
    const hits = scanRules(text), rules = ruleScore(hits), threshold = this.meta.threshold;
    const [model] = await this.proba([text]);
    const score = 1 - (1 - model) * (1 - rules);
    const elapsed_ms = performance.now() - t0;
    const r = { score, verdict: verdict(score, threshold), threshold, full: !!this.embed, signals: { model, rules }, hits, sentences: [], elapsed_ms };
    const spans = explain ? sentences(text) : [];
    if (spans.length > 1) {
      const ps = await this.proba(spans.map(([s, e]) => text.slice(s, e)));
      r.sentences = spans.map(([start, end], i) => ({ start, end, score: ps[i] }));
    }
    return r;
  }

  async scanDocument(text) {
    const t0 = performance.now(), threshold = this.meta.threshold;
    const spans = this.read ? passages(text) : chunks(text), parts = spans.map(([s, e]) => text.slice(s, e));
    // shifted so that the reader's own limit sits at the review line
    const shift = Math.log(threshold / (1 - threshold)) - (this.meta.reader_limit ?? 0);
    const ps = this.read ? (await this.read(parts)).map((z) => sigmoid(z + shift)) : await this.proba(parts);
    const out = spans.map(([start, end], i) => {
      const hits = scanRules(parts[i]);
      const score = 1 - (1 - ps[i]) * (1 - ruleScore(hits));
      hits.forEach((h) => { h.start += start; h.end += start; });
      return { start, end, score, verdict: verdict(score, threshold), hits };
    });
    const score = Math.max(0, ...out.map((c) => c.score));
    return { score, verdict: verdict(score, threshold), threshold, full: !!this.embed, reader: !!this.read, chunks: out, flagged: out.filter((c) => c.verdict !== "allow").length, elapsed_ms: performance.now() - t0 };
  }
}
