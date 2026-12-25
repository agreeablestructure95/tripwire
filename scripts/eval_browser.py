"""Score every test prompt with the page's own engine in headless Chrome.

    python scripts/export_web.py && python scripts/eval_browser.py

Writes app/frontend/model/browser_results.json, the numbers shown on the page.
Needs: pip install playwright pandas, and Chrome.
"""

import argparse
import functools
import json
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
from playwright.sync_api import sync_playwright

from tripwire.metrics import summarize

ROOT = Path(__file__).resolve().parent.parent
FRONT = ROOT / "app/frontend"

RUN = """async ({texts, full}) => {
  const w = window.w ??= new Worker('/engine/worker.js', {type: 'module'});
  const call = (action, text) => new Promise((ok, no) => {
    const id = Math.random();
    const on = ({data}) => {
      if (data.id !== id) return;
      w.removeEventListener('message', on);
      data.error ? no(new Error(data.error)) : ok(data.result);
    };
    w.addEventListener('message', on); w.postMessage({id, action, text});
  });
  if (full && !window.loaded) { await call('load'); window.loaded = true; }
  const out = []; for (const t of texts) out.push(await call('score', t)); return out;
}"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data")
    ap.add_argument("--chrome", default=None)
    ap.add_argument("--chrome-arg", action="append", default=[], help="extra Chrome flag, repeatable")
    args = ap.parse_args()
    rows = json.loads((Path(args.data) / "web_eval.json").read_text())
    th = json.loads((FRONT / "model/model.json").read_text())["threshold"]
    texts = [r["text"] for r in rows]

    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *_):
            pass

    handler = functools.partial(Quiet, directory=str(FRONT))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=args.chrome, args=["--no-sandbox", *args.chrome_arg])
        page = b.new_page()
        page.set_default_timeout(0)
        page.on("console", lambda m: print("console:", m.text[:300]))
        page.goto(f"http://127.0.0.1:{server.server_port}/")
        scores, ms = {}, {}
        for mode in ("quick", "full"):
            out = page.evaluate(RUN, {"texts": texts[:1], "full": mode == "full"})
            t0, out = time.time(), []
            for i in range(0, len(texts), 100):
                out += page.evaluate(RUN, {"texts": texts[i : i + 100], "full": mode == "full"})
            scores[mode] = np.array(out)
            ms[mode] = round((time.time() - t0) * 1000 / len(texts), 1)
            print(mode, ms[mode], "ms per prompt", flush=True)
        b.close()

    y, names = np.array([r["label"] for r in rows]), np.array([r["set"] for r in rows])
    sets = {
        n: {m: summarize(y[names == n], s[names == n], th) for m, s in scores.items()} for n in dict.fromkeys(names)
    }
    result = {"threshold": th, "ms_per_prompt": ms, "sets": sets}
    (FRONT / "model/browser_results.json").write_text(json.dumps(result, indent=2))
    for n, r in sets.items():
        print(
            n,
            {
                m: {k: round(v[k], 3) for k in ("auc", "f1", "recall", "fpr") if v.get(k) is not None}
                for m, v in r.items()
            },
        )


if __name__ == "__main__":
    main()
