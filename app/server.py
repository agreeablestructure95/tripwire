"""Web API and playground for Tripwire.

    uvicorn app.server:app --port 7860

Text sent to the API is scanned in memory and never stored or logged.
"""

from __future__ import annotations

import json
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from tripwire import Tripwire

ROOT = Path(__file__).parent
MODEL_DIR = Path(os.environ.get("TRIPWIRE_MODEL_DIR", ROOT.parent / "models"))


class ScanRequest(BaseModel):
    text: str = Field(..., max_length=20000, description="A prompt, as a user would send it.")
    explain: bool = True


class DocumentRequest(BaseModel):
    text: str = Field(..., max_length=200000, description="Untrusted content headed for a model's context.")


class State:
    tripwire: Tripwire | None = None
    lock = threading.Lock()


@asynccontextmanager
async def lifespan(_app):
    path = MODEL_DIR / "tripwire.joblib"
    if path.exists():
        State.tripwire = Tripwire.load(str(path))
        State.tripwire.scan("warm up")  # loads the embedding model before the first request
    yield


app = FastAPI(
    title="Tripwire",
    description="Detect prompt injection and jailbreaks before they reach your LLM.",
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
    lifespan=lifespan,
)


def _get() -> Tripwire:
    if State.tripwire is None:
        raise HTTPException(503, "The model is not loaded. Train it with scripts/train.py or check TRIPWIRE_MODEL_DIR.")
    return State.tripwire


@app.get("/api/health")
def health():
    tw = State.tripwire
    return {"ready": tw is not None, "threshold": tw.detector.threshold if tw else None}


@app.post("/api/scan")
def scan(req: ScanRequest):
    if not req.text.strip():
        raise HTTPException(422, "Send some text to scan.")
    with State.lock:
        return _get().scan(req.text, explain=req.explain)


@app.post("/api/scan-document")
def scan_document(req: DocumentRequest):
    if not req.text.strip():
        raise HTTPException(422, "Send some text to scan.")
    with State.lock:
        return _get().scan_document(req.text)


@app.get("/api/benchmark")
def benchmark():
    out = {}
    for name in ("results", "baselines"):
        p = MODEL_DIR / f"{name}.json"
        out[name] = json.loads(p.read_text()) if p.exists() else None
    return out


FRONTEND = ROOT / "frontend"
app.mount("/assets", StaticFiles(directory=FRONTEND / "assets"), name="assets")


@app.get("/")
def index():
    return FileResponse(FRONTEND / "index.html")
