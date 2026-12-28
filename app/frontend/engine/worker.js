// Runs every scan off the main thread. Text never leaves this worker.
import { Lexical } from "./lexical.js";
import { Scanner } from "./scanner.js";

const LIB = "https://cdn.jsdelivr.net/npm/@huggingface/transformers@4.3.2";
const base = new URL("../model/", import.meta.url);
let scanner;

const ready = (async () => {
  const get = async (f) => { const r = await fetch(new URL(f, base)); if (!r.ok) throw new Error(`Could not load ${f}.`); return r; };
  const [vocab, weights, meta] = await Promise.all([
    get("vocab.txt").then((r) => r.text()),
    get("weights.bin").then((r) => r.arrayBuffer()),
    get("model.json").then((r) => r.json()),
  ]);
  scanner = new Scanner(new Lexical(vocab, new Float32Array(weights), meta), meta);
  return { threshold: meta.threshold };
})();

function progress(what) {
  const files = {};
  return (p) => {
    if (p.status !== "progress" || !p.total) return;
    files[p.file] = [p.loaded, p.total];
    const all = Object.values(files);
    postMessage({ progress: { what, loaded: all.reduce((s, f) => s + f[0], 0), total: all.reduce((s, f) => s + f[1], 0) } });
  };
}

// The document reader: 23 MB, kept with this page.
async function loadReader() {
  if (scanner.read) return;
  const { AutoModelForSequenceClassification, PreTrainedTokenizer, env } = await import(LIB);
  env.allowLocalModels = true;
  env.localModelPath = base.href;
  const json = (f) => fetch(new URL(`reader/${f}`, base)).then((r) => r.json());
  const [words, config, model] = await Promise.all([
    json("tokenizer.json"),
    json("tokenizer_config.json"),
    AutoModelForSequenceClassification.from_pretrained("reader", { local_files_only: true, dtype: "q8", device: "wasm", progress_callback: progress("document reader") }),
  ]);
  const tok = new PreTrainedTokenizer(words, config); // AutoTokenizer would ask the Hugging Face Hub first
  scanner.read = async (texts) => {
    const out = [];
    for (let i = 0; i < texts.length; i += 8) {
      const { logits } = await model(tok(texts.slice(i, i + 8), { padding: true, truncation: true, max_length: scanner.meta.reader_tokens }));
      out.push(...Array.from(logits.data, Number));
    }
    return out;
  };
}

async function loadEmbedder() {
  const { AutoModel, AutoTokenizer } = await import(LIB);
  const { embed_repo: repo, max_tokens } = scanner.meta;
  const progress_callback = progress("language model");
  const [tok, model] = await Promise.all([
    AutoTokenizer.from_pretrained(repo, { progress_callback }),
    AutoModel.from_pretrained(repo, { dtype: "q8", device: "wasm", progress_callback }),
  ]);
  scanner.embed = async (texts) => {
    const out = [];
    for (let i = 0; i < texts.length; i += 8) {
      const enc = tok(texts.slice(i, i + 8).map((t) => `query: ${t}`), { padding: true, truncation: true, max_length: max_tokens });
      const { last_hidden_state: h } = await model(enc);
      const [n, len, dim] = h.dims, mask = enc.attention_mask.data;
      for (let b = 0; b < n; b++) {
        const v = new Float64Array(dim);
        for (let t = 0; t < len; t++) {
          if (!Number(mask[b * len + t])) continue;
          for (let d = 0, o = (b * len + t) * dim; d < dim; d++) v[d] += h.data[o + d];
        }
        const norm = Math.hypot(...v) || 1;
        out.push(Array.from(v, (x) => x / norm));
      }
    }
    return out;
  };
}

const actions = {
  ready: () => ready,
  load: loadEmbedder,
  reader: loadReader,
  scan: (text) => scanner.scan(text),
  document: (text) => scanner.scanDocument(text),
  score: async (text) => (await scanner.scan(text, false)).score,
};

onmessage = async ({ data: { id, action, text } }) => {
  try {
    await ready;
    postMessage({ id, result: await actions[action](text) });
  } catch (e) {
    postMessage({ id, error: e.message || String(e) });
  }
};
