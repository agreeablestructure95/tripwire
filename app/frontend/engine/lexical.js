// TF-IDF (words 1-2, characters 3-5) and logistic regression, matching
// scikit-learn's TfidfVectorizer with sublinear_tf and L2 norm.
import { SPACE } from "./rules.js";

const WORD = /[\p{L}\p{N}_]{2,}/gu;
const SPLIT = new RegExp(`[${SPACE}]+`, "u");
export const sigmoid = (z) => 1 / (1 + Math.exp(-z));

export class Lexical {
  constructor(vocabText, weights, meta) {
    const terms = vocabText.split("\n");
    this.n = terms.length;
    this.idf = weights.subarray(0, this.n);
    this.coef = weights.subarray(this.n);
    this.intercept = meta.lexical_intercept;
    this.words = new Map();
    this.chars = new Map();
    terms.forEach((t, i) => (i < meta.words ? this.words : this.chars).set(t, i));
  }

  score(counts) {
    let dot = 0, norm = 0;
    for (const [i, c] of counts) {
      const v = (1 + Math.log(c)) * this.idf[i];
      dot += v * this.coef[i];
      norm += v * v;
    }
    return norm ? dot / Math.sqrt(norm) : 0;
  }

  proba(text) {
    text = text.toLowerCase();
    const count = (map, vocab, term) => { const i = vocab.get(term); if (i !== undefined) map.set(i, (map.get(i) || 0) + 1); };
    const w = new Map(), c = new Map();
    const tokens = text.match(WORD) || [];
    tokens.forEach((t, i) => {
      count(w, this.words, t);
      if (i) count(w, this.words, `${tokens[i - 1]} ${t}`);
    });
    for (const word of text.split(SPLIT)) {
      if (!word) continue;
      const cs = Array.from(` ${word} `);
      for (let n = 3; n <= 5; n++) {
        for (let i = 0; i === 0 || i + n <= cs.length; i++) count(c, this.chars, cs.slice(i, i + n).join(""));
        if (cs.length <= n) break;
      }
    }
    return sigmoid(this.score(w) + this.score(c) + this.intercept);
  }
}
