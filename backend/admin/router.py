"""Admin panel endpoints (all under /api/admin)."""

from __future__ import annotations

import csv
import io
import os
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from object_storage import (
    delete_object,
    is_configured as storage_configured,
    key_from_url,
    presigned_url,
)

import glossary as glossary_module

from . import firestore_client as fs
from .auth import admin_password, is_configured as auth_configured, require_admin

CORRECTIONS_COLLECTION = (
    os.environ.get("VITE_FIREBASE_CORRECTIONS_COLLECTION", "corrections").strip()
    or "corrections"
)
CORRECTION_STATUSES = ("pending", "accepted", "rejected")

router = APIRouter(prefix="/api/admin", tags=["admin"])

IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".heic")
PRESIGN_TTL_SECONDS = 3600
MAX_PAGE = 200
MAX_EXPORT = 5000

_presign_cache: dict[str, tuple[float, str]] = {}
_presign_lock = threading.Lock()


def _cached_presign(key: str) -> str | None:
    now = time.time()
    with _presign_lock:
        hit = _presign_cache.get(key)
        if hit and hit[0] > now + 60:
            return hit[1]
    url = presigned_url(key, PRESIGN_TTL_SECONDS)
    if url:
        with _presign_lock:
            _presign_cache[key] = (now + PRESIGN_TTL_SECONDS, url)
    return url


def _is_image(filename: str | None, url: str | None) -> bool:
    for candidate in (filename, url):
        if not candidate:
            continue
        lowered = candidate.split("?", 1)[0].lower()
        if lowered.endswith(IMAGE_EXTENSIONS):
            return True
    return False


def _to_iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    return str(value)


def _serialize(doc) -> dict:
    data = doc.to_dict() or {}
    storage_url = data.get("storage_url") or None
    filename = data.get("filename") or None
    source = data.get("source") or "text"

    view_url = storage_url
    storage_key = None
    if storage_url:
        storage_key = key_from_url(storage_url)
        if storage_key:
            view_url = _cached_presign(storage_key) or storage_url

    src_text = data.get("src_text") or ""
    tgt_text = data.get("tgt_text") or ""

    return {
        "id": doc.id,
        "created_at": _to_iso(data.get("created_at")),
        "src_lang": data.get("src_lang"),
        "tgt_lang": data.get("tgt_lang"),
        "src_text": src_text,
        "tgt_text": tgt_text,
        "src_chars": len(src_text),
        "tgt_chars": len(tgt_text),
        "route": data.get("route"),
        "pivot_english": data.get("pivot_english"),
        "source": source,
        "filename": filename,
        "storage_url": storage_url,
        "storage_key": storage_key,
        "file_url": view_url,
        "is_image": bool(storage_url) and _is_image(filename, storage_url),
        "alternatives": [a for a in (data.get("alternatives") or []) if isinstance(a, str)][:5],
        "llm_review": _llm_review(data.get("llm_review")),
        "llm_reviews": _llm_reviews(data),
    }


def _llm_reviews(data: dict) -> list[dict]:
    reviews = [r for r in (_llm_review(v) for v in (data.get("llm_reviews") or {}).values()) if r]
    legacy = _llm_review(data.get("llm_review"))
    if legacy and not any(r["reviewer"] == legacy["reviewer"] for r in reviews):
        reviews.append(legacy)
    reviews.sort(key=lambda r: r.get("at") or "", reverse=True)
    return reviews


def _llm_review(value) -> dict | None:
    if not isinstance(value, dict):
        return None
    return {
        "verdict": value.get("verdict"),
        "confidence": value.get("confidence"),
        "note": value.get("note"),
        "provider": value.get("provider"),
        "model": value.get("model"),
        "reviewer": value.get("reviewer") or f"{value.get('provider')}/{value.get('model')}",
        "version": int(value.get("version") or 1),
        "at": _to_iso(value.get("at")),
    }


def _export_response(rows_iter, columns: list[str], basename: str, fmt: str) -> StreamingResponse:
    """Stream rows as CSV, a JSON array, or JSON Lines."""
    import json as _json

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M")

    if fmt == "json":
        def gen():
            yield "[\n"
            first = True
            for row in rows_iter:
                yield ("" if first else ",\n") + _json.dumps(
                    {k: row.get(k) for k in columns}, ensure_ascii=False
                )
                first = False
            yield "\n]\n"

        media, ext = "application/json; charset=utf-8", "json"
    elif fmt == "jsonl":
        def gen():
            for row in rows_iter:
                yield _json.dumps({k: row.get(k) for k in columns}, ensure_ascii=False) + "\n"

        media, ext = "application/x-ndjson; charset=utf-8", "jsonl"
    else:
        def gen():
            buffer = io.StringIO()
            writer = csv.DictWriter(buffer, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate(0)
            for row in rows_iter:
                writer.writerow(row)
                yield buffer.getvalue()
                buffer.seek(0)
                buffer.truncate(0)

        media, ext = "text/csv; charset=utf-8", "csv"

    return StreamingResponse(
        gen(),
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{basename}-{stamp}.{ext}"'},
    )


def _firestore_or_503():
    try:
        return fs.translations_ref()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def _count(query) -> int | None:
    try:
        result = query.count().get()
        return int(result[0][0].value)
    except Exception as exc:  # aggregation unsupported or permission issue
        print(f"Admin count failed: {exc}", flush=True)
        return None


@router.get("/status")
def admin_status():
    """Unauthenticated: lets the admin page explain what is missing."""
    return {
        "auth_configured": auth_configured(),
        "firestore_configured": fs.is_configured(),
        "firestore_error": fs.last_error(),
        "storage_configured": storage_configured(),
        "collection": fs.TRANSLATIONS_COLLECTION,
        "build": os.environ.get("BUILD_ID", "dev"),
    }


@router.get("/me", dependencies=[Depends(require_admin)])
def admin_me():
    return {"ok": True}


@router.get("/model-feedback", dependencies=[Depends(require_admin)])
def admin_model_feedback():
    """Which of the two Zo models visitors prefer, and who asked for the fine-tuned Paite model back."""
    import model_feedback

    try:
        return model_feedback.summary()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Could not read the model feedback: {exc}") from exc


@router.get("/stats", dependencies=[Depends(require_admin)])
def admin_stats():
    ref = _firestore_or_503()
    from google.cloud.firestore_v1 import FieldFilter

    now = datetime.now(timezone.utc)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = day_start - timedelta(days=6)
    month_start = day_start - timedelta(days=29)

    def since(ts: datetime) -> int | None:
        return _count(ref.where(filter=FieldFilter("created_at", ">=", ts)))

    def by_source(value: str) -> int | None:
        return _count(ref.where(filter=FieldFilter("source", "==", value)))

    corrections = fs.get_client().collection(CORRECTIONS_COLLECTION)

    def corrections_where(field: str, value) -> int | None:
        return _count(corrections.where(filter=FieldFilter(field, "==", value)))

    return {
        "total": _count(ref),
        "today": since(day_start),
        "last_7_days": since(week_start),
        "last_30_days": since(month_start),
        "by_source": {
            "upload": by_source("upload"),
            "camera": by_source("camera"),
        },
        "corrections": {
            "pending": _count(
                corrections.where(filter=FieldFilter("kind", "==", "correction")).where(
                    filter=FieldFilter("status", "==", "pending")
                )
            ),
            "accepted": _count(
                corrections.where(filter=FieldFilter("kind", "==", "correction")).where(
                    filter=FieldFilter("status", "==", "accepted")
                )
            ),
            "thumbs_up": corrections_where("rating", "up"),
            "thumbs_down": corrections_where("rating", "down"),
        },
        "generated_at": now.isoformat(),
    }


OWN_MODEL_ROUTE = "own-125m"          # translations from our own Zo-languages model (the Zo tab)


def _is_own(route) -> bool:
    """Our own Zo models: "own-125m" (small) and, since 30 Nov 2026, "own-125m-ft1" (small v2: the fine-tune on reviewed lines)."""
    return isinstance(route, str) and route.startswith("own-")
ALL_DOCS_TTL_SECONDS = 120            # filtering reads every entry; keep them briefly so typing does not re-read
_all_docs: dict[str, Any] = {"t": 0.0, "docs": []}
_all_docs_lock = threading.Lock()


def _all_translation_docs(fresh: bool = False) -> list:
    """Every translation entry, newest first, kept for a short while (search and filters cover all of them)."""
    with _all_docs_lock:
        if not fresh and _all_docs["docs"] and time.time() - _all_docs["t"] < ALL_DOCS_TTL_SECONDS:
            return _all_docs["docs"]
        ref = _firestore_or_503()
        from google.cloud import firestore

        try:
            docs = list(ref.order_by("created_at", direction=firestore.Query.DESCENDING).stream())
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Firestore read failed: {exc}") from exc
        _all_docs.update(t=time.time(), docs=docs)
        return docs


def _matches(data: dict, q: str, model: str, source: str, pair: str, images: bool) -> bool:
    route = data.get("route")
    if model == "own" and not _is_own(route):
        return False
    if model == "paite" and _is_own(route):
        return False
    if source != "all" and (data.get("source") or "text") != source:
        return False
    if pair and pair != "all" and f"{data.get('src_lang') or '?'}→{data.get('tgt_lang') or '?'}" != pair:
        return False
    if images:
        url = data.get("storage_url") or None
        if not (url and _is_image(data.get("filename") or None, url)):
            return False
    if q:
        hay = " ".join(str(data.get(k) or "") for k in ("src_text", "tgt_text", "pivot_english", "filename")).lower()
        if q not in hay:
            return False
    return True


@router.get("/translations", dependencies=[Depends(require_admin)])
def admin_translations(
    limit: int = Query(default=50, ge=1, le=MAX_PAGE),
    cursor: str | None = Query(default=None, description="id of the last item seen"),
    order: str = Query(default="created_at", pattern="^(created_at|id)$"),
    q: str = Query(default="", max_length=200, description="search text, translation, English step or filename"),
    model: str = Query(default="all", pattern="^(all|paite|own)$"),
    source: str = Query(default="all", pattern="^(all|text|upload|camera)$"),
    pair: str = Query(default="all", max_length=60),
    images: bool = False,
    offset: int = Query(default=0, ge=0, description="with filters: how many matches were already shown"),
    fresh: bool = False,
):
    q = q.strip().lower()
    filtering = bool(q) or model != "all" or source != "all" or (pair and pair != "all") or images
    if filtering:   # over every entry, not just a page: the result is what matches anywhere in the log
        docs = _all_translation_docs(fresh)
        hits = [d for d in docs if _matches(d.to_dict() or {}, q, model, source, pair, images)]
        page = hits[offset:offset + limit]
        return {
            "items": [_serialize(doc) for doc in page],
            "next_cursor": None,
            "next_offset": offset + len(page) if offset + len(page) < len(hits) else None,
            "has_more": offset + len(page) < len(hits),
            "total_matches": len(hits),
        }

    ref = _firestore_or_503()
    from google.cloud import firestore

    if order == "created_at":
        query = ref.order_by("created_at", direction=firestore.Query.DESCENDING)
    else:
        query = ref.order_by("__name__", direction=firestore.Query.DESCENDING)

    if cursor:
        snapshot = ref.document(cursor).get()
        if not snapshot.exists:
            raise HTTPException(status_code=400, detail="Unknown cursor.")
        query = query.start_after(snapshot)

    try:
        docs = list(query.limit(limit + 1).stream())
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Firestore read failed: {exc}") from exc

    has_more = len(docs) > limit
    docs = docs[:limit]
    items = [_serialize(doc) for doc in docs]

    return {
        "items": items,
        "next_cursor": docs[-1].id if has_more and docs else None,
        "has_more": has_more,
    }


@router.get("/translations/facets", dependencies=[Depends(require_admin)])
def admin_translation_facets(fresh: bool = False):
    """Language pairs and models across the whole log, for the filter menus."""
    pairs: dict[str, int] = {}
    models = {"paite": 0, "own": 0}
    for doc in _all_translation_docs(fresh):
        data = doc.to_dict() or {}
        key = f"{data.get('src_lang') or '?'}→{data.get('tgt_lang') or '?'}"
        pairs[key] = pairs.get(key, 0) + 1
        models["own" if _is_own(data.get("route")) else "paite"] += 1
    return {"pairs": sorted(({"value": k, "count": v} for k, v in pairs.items()), key=lambda x: -x["count"]),
            "models": models}


@router.get("/translations/{doc_id}", dependencies=[Depends(require_admin)])
def admin_translation(doc_id: str):
    ref = _firestore_or_503()
    snapshot = ref.document(doc_id).get()
    if not snapshot.exists:
        raise HTTPException(status_code=404, detail="Translation not found.")
    return _serialize(snapshot)


class TranslationDelete(BaseModel):
    password: str = Field(min_length=1, max_length=500)


@router.delete("/translations/{doc_id}", dependencies=[Depends(require_admin)])
def admin_delete_translation(doc_id: str, body: TranslationDelete):
    """Delete one translation for good, with the suggestions and thumbs filed against it and its stored
    image or file. The admin password is asked for again, so a stray click cannot do it."""
    from google.cloud.firestore_v1 import FieldFilter

    if not secrets.compare_digest(body.password.strip().encode(), admin_password().encode()):
        # 403, not 401: the page treats 401 as "signed out", and a mistyped confirmation is not that
        raise HTTPException(status_code=403, detail="Wrong password. Nothing was deleted.")

    ref = _firestore_or_503()
    try:
        snapshot = ref.document(doc_id).get()
        if not snapshot.exists:
            raise HTTPException(status_code=404, detail="Translation not found.")
        storage_url = (snapshot.to_dict() or {}).get("storage_url") or None

        suggestions = 0
        for doc in _corrections_ref().where(filter=FieldFilter("translation_id", "==", doc_id)).stream():
            doc.reference.delete()
            suggestions += 1
        ref.document(doc_id).delete()

        file_deleted = None   # None: there was no stored file, or another entry still uses it
        if storage_url:
            shared = any(
                other.id != doc_id
                for other in ref.where(filter=FieldFilter("storage_url", "==", storage_url)).limit(2).stream()
            )
            key = None if shared else key_from_url(storage_url)
            if key:
                file_deleted = delete_object(key)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Firestore delete failed: {exc}") from exc

    with _all_docs_lock:
        _all_docs["docs"] = [doc for doc in _all_docs["docs"] if doc.id != doc_id]
    return {"ok": True, "suggestions_deleted": suggestions, "file_deleted": file_deleted}


@router.get("/export.csv", dependencies=[Depends(require_admin)])
@router.get("/export", dependencies=[Depends(require_admin)])
def admin_export(
    limit: int = Query(default=MAX_EXPORT, ge=1, le=MAX_EXPORT),
    format: str = Query(default="csv", pattern="^(csv|json|jsonl)$"),
):
    ref = _firestore_or_503()
    from google.cloud import firestore

    query = ref.order_by("created_at", direction=firestore.Query.DESCENDING).limit(limit)
    columns = [
        "id",
        "created_at",
        "source",
        "src_lang",
        "tgt_lang",
        "src_text",
        "tgt_text",
        "pivot_english",
        "route",
        "alternatives",
        "filename",
        "storage_url",
    ]
    rows = (_serialize(doc) for doc in query.stream())
    if format == "csv":
        rows = ({**r, "alternatives": " | ".join(r.get("alternatives") or [])} for r in rows)
    return _export_response(rows, columns, "translations", format)


# ---------------------------------------------------------------------------
# Corrections: user-submitted fixes and ratings (browser writes, admin reviews)
# ---------------------------------------------------------------------------


def _serialize_correction(doc) -> dict:
    data = doc.to_dict() or {}
    return {
        "id": doc.id,
        "created_at": _to_iso(data.get("created_at")),
        "reviewed_at": _to_iso(data.get("reviewed_at")),
        "kind": data.get("kind") or ("correction" if data.get("corrected_text") else "rating"),
        "status": data.get("status") or "pending",
        "rating": data.get("rating"),
        "translation_id": data.get("translation_id"),
        "src_lang": data.get("src_lang"),
        "tgt_lang": data.get("tgt_lang"),
        "src_text": data.get("src_text") or "",
        "model_text": data.get("model_text") or "",
        "corrected_text": data.get("corrected_text"),
        "comment": data.get("comment"),
        "route": data.get("route"),
        "pivot_english": data.get("pivot_english"),
        "origin": data.get("origin") or "user",
        "reviewer": data.get("reviewer"),
        "confidence": data.get("confidence"),
        "version": int(data.get("version") or 1),
    }


def _corrections_ref():
    try:
        return fs.get_client().collection(CORRECTIONS_COLLECTION)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/corrections", dependencies=[Depends(require_admin)])
def admin_corrections(
    status: str = Query(default="all"),
    kind: str = Query(default="all", pattern="^(all|correction|rating)$"),
    rating: str = Query(default="all", pattern="^(all|up|down)$"),
    limit: int = Query(default=500, ge=1, le=2000),
    translation_ids: str = Query(default="", max_length=4000),
):
    """Review queue, newest first. Filters are equality-only so no composite index is needed.

    `translation_ids` (comma-separated) asks instead for every suggestion filed against those translations,
    however long the queue is: the admin page uses it for the translations it is showing."""
    ref = _corrections_ref()
    from google.cloud import firestore
    from google.cloud.firestore_v1 import FieldFilter

    wanted = list(dict.fromkeys(t.strip() for t in translation_ids.split(",") if t.strip()))[:200]
    if wanted:
        docs = []
        try:
            for i in range(0, len(wanted), 30):   # Firestore takes at most 30 values in one "in"
                docs += list(ref.where(filter=FieldFilter("translation_id", "in", wanted[i:i + 30])).stream())
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Firestore read failed: {exc}") from exc
        items = [_serialize_correction(doc) for doc in docs]
        items.sort(key=lambda item: item["created_at"] or "", reverse=True)
        return {"items": items, "count": len(items), "truncated": False}

    query = ref
    if kind != "all":
        query = query.where(filter=FieldFilter("kind", "==", kind))
    if rating != "all":   # every thumbs up or down, however many suggestions there are
        query = query.where(filter=FieldFilter("rating", "==", rating))
    if status != "all":
        if status not in CORRECTION_STATUSES:
            raise HTTPException(status_code=400, detail="Unknown status.")
        query = query.where(filter=FieldFilter("status", "==", status))

    if kind == "all" and rating == "all" and status == "all":
        # Without a filter the newest must come first: an unordered read returns the first `limit` by
        # document id, so with more suggestions than that a new one was usually missing from the page.
        query = query.order_by("created_at", direction=firestore.Query.DESCENDING)
    try:
        docs = list(query.limit(limit).stream())
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Firestore read failed: {exc}") from exc

    items = [_serialize_correction(doc) for doc in docs]
    items.sort(key=lambda item: item["created_at"] or "", reverse=True)
    return {"items": items, "count": len(items), "truncated": len(docs) >= limit}


class CorrectionCreate(BaseModel):
    translation_id: str
    corrected_text: str = Field(min_length=1, max_length=1500)
    comment: str | None = Field(default=None, max_length=500)
    status: str = Field(default="accepted", pattern="^(pending|accepted|rejected)$")


@router.post("/corrections", dependencies=[Depends(require_admin)])
def admin_add_correction(body: CorrectionCreate):
    """Admin files a correction for a translation, e.g. promoting one of the
    model's own beam candidates to a training pair."""
    translations = _firestore_or_503()
    corrections = _corrections_ref()
    from google.cloud import firestore

    snapshot = translations.document(body.translation_id).get()
    if not snapshot.exists:
        raise HTTPException(status_code=404, detail="Translation not found.")
    data = snapshot.to_dict() or {}
    corrected = body.corrected_text.strip()
    if corrected == (data.get("tgt_text") or "").strip():
        raise HTTPException(status_code=400, detail="That is already the model's output.")

    _, ref = corrections.add(
        {
            "kind": "correction",
            "status": body.status,
            "origin": "admin",
            "reviewer": None,
            "confidence": None,
            "translation_id": body.translation_id,
            "src_lang": data.get("src_lang"),
            "tgt_lang": data.get("tgt_lang"),
            "src_text": data.get("src_text") or "",
            "model_text": data.get("tgt_text") or "",
            "corrected_text": corrected,
            "comment": (body.comment or "").strip() or None,
            "version": 1,
            "route": data.get("route"),
            "pivot_english": data.get("pivot_english"),
            "rating": None,
            "created_at": firestore.SERVER_TIMESTAMP,
            "reviewed_at": firestore.SERVER_TIMESTAMP if body.status != "pending" else None,
        }
    )
    return _serialize_correction(ref.get())


class CorrectionReview(BaseModel):
    status: str = Field(pattern="^(pending|accepted|rejected)$")
    corrected_text: str | None = Field(default=None, max_length=3000)


@router.patch("/corrections/{doc_id}", dependencies=[Depends(require_admin)])
def admin_review_correction(doc_id: str, body: CorrectionReview):
    ref = _corrections_ref()
    from google.cloud import firestore

    snapshot = ref.document(doc_id).get()
    if not snapshot.exists:
        raise HTTPException(status_code=404, detail="Correction not found.")

    update: dict = {
        "status": body.status,
        "reviewed_at": firestore.SERVER_TIMESTAMP,
    }
    if body.corrected_text is not None:
        update["corrected_text"] = body.corrected_text.strip()
    ref.document(doc_id).update(update)
    return _serialize_correction(ref.document(doc_id).get())


@router.delete("/corrections/{doc_id}", dependencies=[Depends(require_admin)])
def admin_delete_correction(doc_id: str):
    ref = _corrections_ref()
    ref.document(doc_id).delete()
    return {"ok": True}


class AcceptAll(BaseModel):
    origin: str = Field(pattern="^(llm|user)$")   # llm: from AI review; user: everything a person filed
    dry_run: bool = False                           # only count, change nothing


@router.post("/corrections/accept-all", dependencies=[Depends(require_admin)])
def admin_accept_all(body: AcceptAll):
    """Mark every undecided suggestion from AI review, or every undecided one from people, as accepted
    ("Use for training"). The whole queue is read, so suggestions the page has not loaded are included."""
    from google.cloud import firestore

    ref = _corrections_ref()
    try:
        chosen = []
        for doc in ref.stream():
            item = _serialize_correction(doc)
            if item["kind"] != "correction" or item["status"] != "pending":
                continue
            if not (item["corrected_text"] or "").strip():
                continue
            if (item["origin"] == "llm") != (body.origin == "llm"):
                continue
            chosen.append(doc)
        if not body.dry_run:
            db = fs.get_client()
            for i in range(0, len(chosen), 400):   # a Firestore batch holds at most 500 writes
                batch = db.batch()
                for doc in chosen[i:i + 400]:
                    batch.update(doc.reference, {"status": "accepted", "reviewed_at": firestore.SERVER_TIMESTAMP})
                batch.commit()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Firestore update failed: {exc}") from exc
    return {"count": len(chosen), "dry_run": body.dry_run}


@router.get("/corrections/export.csv", dependencies=[Depends(require_admin)])
@router.get("/corrections/export", dependencies=[Depends(require_admin)])
def admin_export_corrections(
    status: str = Query(default="accepted", pattern="^(accepted|pending|rejected|all)$"),
    format: str = Query(default="csv", pattern="^(csv|json|jsonl)$"),
):
    """Training pairs: source sentence and the human- or AI-corrected target."""
    ref = _corrections_ref()
    from google.cloud.firestore_v1 import FieldFilter

    query = ref.where(filter=FieldFilter("kind", "==", "correction"))
    if status != "all":
        query = query.where(filter=FieldFilter("status", "==", status))

    columns = [
        "id",
        "created_at",
        "status",
        "origin",
        "reviewer",
        "version",
        "confidence",
        "src_lang",
        "tgt_lang",
        "src_text",
        "corrected_text",
        "model_text",
        "pivot_english",
        "route",
        "comment",
        "translation_id",
    ]
    rows = (_serialize_correction(doc) for doc in query.stream())
    return _export_response(rows, columns, f"corrections-{status}", format)


# ---------------------------------------------------------------------------
# AI provider settings (Claude / GPT / Gemini) and AI review of past entries
# ---------------------------------------------------------------------------

import llm_provider  # noqa: E402


class LLMSettingsIn(BaseModel):
    provider: str | None = None
    model: str | None = None
    api_keys: dict[str, str] | None = None


@router.get("/llm", dependencies=[Depends(require_admin)])
def admin_llm_settings():
    try:
        return llm_provider.public_settings()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.put("/llm", dependencies=[Depends(require_admin)])
def admin_update_llm(body: LLMSettingsIn):
    try:
        llm_provider.save_settings(
            provider=body.provider, model=body.model, api_keys=body.api_keys
        )
        return llm_provider.public_settings()
    except llm_provider.LLMError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/llm/key/{provider}", dependencies=[Depends(require_admin)])
def admin_llm_key(provider: str):
    """Reveal the saved key for a provider so the admin can copy it back out."""
    if provider not in llm_provider.PROVIDERS:
        raise HTTPException(status_code=404, detail="Unknown provider.")
    key = llm_provider.key_for(provider)
    if not key:
        raise HTTPException(status_code=404, detail="No key saved for this provider.")
    stored = (llm_provider.load_settings().get("api_keys") or {}).get(provider)
    return {"provider": provider, "api_key": key, "source": "admin" if stored else "env"}


@router.post("/llm/test", dependencies=[Depends(require_admin)])
def admin_test_llm(body: dict = Body(default={})):
    """Round-trip a tiny prompt with the given (or active) provider/key."""
    provider = (body.get("provider") or "").strip() or None
    model = (body.get("model") or "").strip() or None
    api_key = (body.get("api_key") or "").strip() or None
    try:
        if provider:
            config = llm_provider.LLMConfig(
                provider=provider,
                model=model or llm_provider.PROVIDERS[provider]["default_model"],
                api_key=api_key or llm_provider.key_for(provider),
            )
            if not config.api_key:
                raise llm_provider.LLMError("No API key for this provider yet.")
        else:
            config = llm_provider.active_config()
            if config is None:
                raise llm_provider.LLMError("No provider configured.")
        started = time.time()
        reply = llm_provider.complete(
            "Reply with the single word OK.", "Ping", max_tokens=20, config=config, timeout=30
        )
        return {
            "ok": True,
            "provider": config.provider,
            "model": config.model,
            "reply": reply[:100],
            "ms": int((time.time() - started) * 1000),
        }
    except (llm_provider.LLMError, KeyError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class ReviewRunIn(BaseModel):
    limit: int = Field(default=50, ge=1, le=50000)
    skip_reviewed: bool = True
    tgt_lang: str | None = None
    reviewers: list[str] = Field(default_factory=list, max_length=6)
    # What to do when a model has already reviewed an entry:
    # skip it, replace its old suggestion, or keep both (new one becomes v2, v3, ...).
    on_existing: str = Field(default="skip", pattern="^(skip|replace|keep)$")


@router.post("/review/precheck", dependencies=[Depends(require_admin)])
def admin_review_precheck(body: ReviewRunIn):
    from .review import job

    _firestore_or_503()
    try:
        return job.precheck(limit=body.limit, tgt_lang=body.tgt_lang, reviewers=body.reviewers)
    except llm_provider.LLMError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/review/status", dependencies=[Depends(require_admin)])
def admin_review_status():
    from .review import job

    return job.snapshot()


@router.post("/review/run", dependencies=[Depends(require_admin)])
def admin_review_run(body: ReviewRunIn):
    from .review import job

    _firestore_or_503()
    try:
        return job.start(
            limit=body.limit,
            skip_reviewed=body.skip_reviewed,
            tgt_lang=body.tgt_lang,
            reviewers=body.reviewers,
            on_existing=body.on_existing,
        )
    except llm_provider.LLMError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


class ReviewOneIn(BaseModel):
    reviewer: str | None = None
    on_existing: str = Field(default="keep", pattern="^(skip|replace|keep)$")


@router.post("/translations/{doc_id}/review", dependencies=[Depends(require_admin)])
def admin_review_one(doc_id: str, body: ReviewOneIn):
    """Review one translation immediately and return the refreshed entry."""
    from .review import review_one

    ref = _firestore_or_503()
    try:
        result = review_one(doc_id, body.reviewer, body.on_existing)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except llm_provider.LLMError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Review failed: {exc}") from exc

    return {"result": result, "item": _serialize(ref.document(doc_id).get())}


@router.post("/review/cancel", dependencies=[Depends(require_admin)])
def admin_review_cancel():
    from .review import job

    job.cancel()
    return job.snapshot()


# ---------------------------------------------------------------------------
# Glossary: find/replace rules applied to model output (see glossary.py)
# ---------------------------------------------------------------------------


class GlossaryRuleIn(BaseModel):
    tgt_lang: str = Field(min_length=3, max_length=16)
    src_lang: str | None = Field(default=None, max_length=16)
    find: str = Field(min_length=1, max_length=200)
    replace: str = Field(max_length=400)
    enabled: bool = True
    note: str | None = Field(default=None, max_length=300)


def _glossary_ref():
    try:
        return fs.get_client().collection(glossary_module.GLOSSARY_COLLECTION)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def _serialize_rule(doc) -> dict:
    data = doc.to_dict() or {}
    return {
        "id": doc.id,
        "tgt_lang": data.get("tgt_lang"),
        "src_lang": data.get("src_lang") or None,
        "find": data.get("find") or "",
        "replace": data.get("replace") or "",
        "enabled": bool(data.get("enabled", True)),
        "note": data.get("note"),
        "created_at": _to_iso(data.get("created_at")),
        "updated_at": _to_iso(data.get("updated_at")),
    }


@router.get("/glossary", dependencies=[Depends(require_admin)])
def admin_glossary():
    ref = _glossary_ref()
    try:
        docs = list(ref.limit(2000).stream())
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Firestore read failed: {exc}") from exc
    items = [_serialize_rule(doc) for doc in docs]
    items.sort(key=lambda r: ((r["tgt_lang"] or ""), (r["find"] or "").lower()))
    return {"items": items}


@router.post("/glossary", dependencies=[Depends(require_admin)])
def admin_add_rule(body: GlossaryRuleIn):
    ref = _glossary_ref()
    from google.cloud import firestore

    payload = {
        **body.model_dump(),
        "find": body.find.strip(),
        "src_lang": (body.src_lang or "").strip() or None,
        "created_at": firestore.SERVER_TIMESTAMP,
        "updated_at": firestore.SERVER_TIMESTAMP,
    }
    _, doc_ref = ref.add(payload)
    glossary_module.invalidate()
    return _serialize_rule(doc_ref.get())


@router.patch("/glossary/{doc_id}", dependencies=[Depends(require_admin)])
def admin_update_rule(doc_id: str, body: dict = Body(...)):
    ref = _glossary_ref()
    from google.cloud import firestore

    allowed = {"tgt_lang", "src_lang", "find", "replace", "enabled", "note"}
    update = {k: v for k, v in body.items() if k in allowed}
    if "find" in update:
        update["find"] = str(update["find"]).strip()
        if not update["find"]:
            raise HTTPException(status_code=400, detail="find cannot be empty.")
    if "src_lang" in update:
        update["src_lang"] = (str(update["src_lang"] or "")).strip() or None
    if not update:
        raise HTTPException(status_code=400, detail="Nothing to update.")
    update["updated_at"] = firestore.SERVER_TIMESTAMP

    doc = ref.document(doc_id)
    if not doc.get().exists:
        raise HTTPException(status_code=404, detail="Rule not found.")
    doc.update(update)
    glossary_module.invalidate()
    return _serialize_rule(doc.get())


@router.delete("/glossary/{doc_id}", dependencies=[Depends(require_admin)])
def admin_delete_rule(doc_id: str):
    ref = _glossary_ref()
    ref.document(doc_id).delete()
    glossary_module.invalidate()
    return {"ok": True}


@router.post("/glossary/preview", dependencies=[Depends(require_admin)])
def admin_glossary_preview(body: dict = Body(...)):
    """Apply the current rules to sample text without translating."""
    text = str(body.get("text") or "")
    src_lang = str(body.get("src_lang") or "eng_Latn")
    tgt_lang = str(body.get("tgt_lang") or "pai_Latn")
    glossary_module.invalidate()
    return {"text": glossary_module.apply(text, src_lang, tgt_lang)}
