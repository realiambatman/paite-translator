"""What visitors say about the models being tested (30 Nov 2026).

Two kinds of entry, both in one collection (MODEL_FEEDBACK_COLLECTION, default "model_feedback"):

  vote     the same text translated by two models side by side; the visitor says which translation they
           prefer ("small", "small-ft"), or "same" (no difference), or "neither"
  request  the visitor wants a model that is switched off back (the fine-tuned Paite model, "nllb-paite"),
           with an optional note

They are written by the server with the admin panel's Firestore credentials, so the browser needs no new
Firestore rule. Without those credentials (a developer's machine) they go to a local file instead, so the page
can still be tried. The admin panel reads the summary through /api/admin/model-feedback.

One visitor counts once: the entry's id is made from a random id the browser keeps (never a name, an address or
anything personal) and what was voted on, so voting again replaces the earlier vote.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from admin import firestore_client as fs

COLLECTION = os.environ.get("MODEL_FEEDBACK_COLLECTION", "model_feedback").strip() or "model_feedback"
LOCAL_FILE = Path(os.environ.get("MODEL_FEEDBACK_FILE", Path(__file__).resolve().parent / ".model_feedback.jsonl"))
OTHER_CHOICES = ("same", "neither")
REQUESTABLE = {"nllb-paite": "Paite translator (fine-tuned NLLB)"}
MAX_WRITES, WINDOW = 60, 600          # per address: at most this many entries in this many seconds

_lock = threading.Lock()
_recent: dict[str, list[float]] = defaultdict(list)


def allowed(address: str) -> bool:
    """False when one address is writing far more than a person would."""
    now = time.time()
    with _lock:
        seen = [t for t in _recent[address] if now - t < WINDOW]
        if len(seen) >= MAX_WRITES:
            _recent[address] = seen
            return False
        seen.append(now)
        _recent[address] = seen
        if len(_recent) > 5000:        # do not grow without end
            for k in [k for k, v in _recent.items() if not v or now - v[-1] > WINDOW]:
                _recent.pop(k, None)
        return True


def _id(*parts: str) -> str:
    return hashlib.sha1("\x1f".join(parts).encode("utf-8")).hexdigest()[:32]


def _write(doc_id: str, data: dict) -> None:
    data = {**data, "created_at": datetime.now(timezone.utc)}
    if fs.is_configured():
        fs.get_client().collection(COLLECTION).document(doc_id).set(data)
        return
    with _lock:                         # developer's machine: a local file, newest entry for an id wins
        with open(LOCAL_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps({**data, "id": doc_id, "created_at": data["created_at"].isoformat()},
                               ensure_ascii=False) + "\n")


def _read_all() -> list[dict]:
    if fs.is_configured():
        out = []
        for d in fs.get_client().collection(COLLECTION).stream():
            row = d.to_dict() or {}
            row["id"] = d.id
            at = row.get("created_at")
            row["created_at"] = at.astimezone(timezone.utc).isoformat() if isinstance(at, datetime) else (at and str(at))
            out.append(row)
        return out
    rows: dict[str, dict] = {}
    if LOCAL_FILE.exists():
        for line in LOCAL_FILE.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
                rows[r["id"]] = r
            except Exception:
                continue
    return list(rows.values())


def save_vote(visitor: str, src_lang: str, tgt_lang: str, src_text: str, outputs: list[dict], preferred: str) -> str:
    """outputs: [{"model", "label", "text"}] as shown to the visitor. Returns the entry's id."""
    models = [o["model"] for o in outputs]
    if preferred not in models and preferred not in OTHER_CHOICES:
        raise ValueError("Choose one of the translations shown.")
    if len(outputs) < 2:
        raise ValueError("A preference needs two translations.")
    doc_id = "vote-" + _id(visitor, src_lang, tgt_lang, src_text, *[o["text"] for o in outputs])
    _write(doc_id, {
        "kind": "vote", "visitor": visitor[:64], "src_lang": src_lang, "tgt_lang": tgt_lang,
        "src_text": src_text[:1000],
        "outputs": [{"model": o["model"], "label": o.get("label") or o["model"], "text": o["text"][:1500]}
                    for o in outputs[:4]],
        "preferred": preferred,
        "identical": len({" ".join(o["text"].split()) for o in outputs}) == 1,
    })
    return doc_id


def save_request(visitor: str, model: str, comment: str | None) -> str:
    if model not in REQUESTABLE:
        raise ValueError("Unknown model.")
    doc_id = f"request-{model}-" + _id(visitor)
    _write(doc_id, {"kind": "request", "visitor": visitor[:64], "model": model,
                    "comment": (comment or "").strip()[:500] or None})
    return doc_id


def summary(recent: int = 100) -> dict[str, Any]:
    rows = _read_all()
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    votes = [r for r in rows if r.get("kind") == "vote"]
    requests = [r for r in rows if r.get("kind") == "request"]

    labels: dict[str, str] = {}
    for v in votes:
        for o in v.get("outputs") or []:
            labels.setdefault(o.get("model"), o.get("label") or o.get("model"))
    total = Counter(v.get("preferred") for v in votes)
    by_lang: dict[str, Counter] = defaultdict(Counter)
    for v in votes:
        by_lang[v.get("tgt_lang") or "?"][v.get("preferred")] += 1

    wanted: dict[str, dict] = {}
    for model, label in REQUESTABLE.items():
        mine = [r for r in requests if r.get("model") == model]
        wanted[model] = {
            "label": label, "people": len(mine),
            "notes": [{"comment": r["comment"], "created_at": r.get("created_at")} for r in mine if r.get("comment")][:recent],
            "latest": mine[0].get("created_at") if mine else None,
        }
    return {
        "stored_in": "firestore" if fs.is_configured() else "local file (no Firestore credentials)",
        "votes": {
            "total": len(votes), "labels": labels, "preferred": dict(total),
            "by_language": {lang: dict(c) for lang, c in sorted(by_lang.items(), key=lambda kv: -sum(kv[1].values()))},
            "recent": [{k: v.get(k) for k in ("id", "created_at", "src_lang", "tgt_lang", "src_text", "outputs",
                                              "preferred", "identical")} for v in votes[:recent]],
        },
        "requests": wanted,
    }
