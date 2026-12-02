import json
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from admin.router import router as admin_router
from file_extract import extract_text, supported_filename
from lang_detect import language_check_payload
from object_storage import is_configured as storage_configured, upload_bytes
from simplify import is_available as simplify_available, simplify_english
from static_files import SpaStaticFiles
from limits import MAX_TRANSLATION_TOKENS, limits_info, max_chars_for_tokens
from source_check import is_english
from zo_model import (DEFAULT_EXTRA as ZO_DEFAULT_EXTRA, DEFAULT_TARGET as ZO_DEFAULT_TARGET, MODELS as ZO_MODELS,
                      load_in_background as zo_load, ready_models as zo_ready_models, translate_all as zo_translate_all)
from classifiers import classifiers, load_in_background as classifiers_load
import model_feedback

# The fine-tuned Paite model (NLLB) is switched off for now (30 Nov 2026) to leave the server's memory to the
# models being tested. Its code stays: NLLB_ENABLED=1 (and a rebuild, so the model is downloaded) brings it back.
# While it is off, translation.py is not even imported, because that would load PyTorch.
NLLB_ENABLED = os.environ.get("NLLB_ENABLED", "0").strip().lower() in ("1", "true", "on", "yes")
NLLB_OFF_MESSAGE = "The fine-tuned Paite model is switched off for now. Use the Zo models on this page."


class _SwitchedOffEngine:
    """Stands in for TranslationEngine while NLLB is off: never ready, and says why."""
    ready = False
    error = None
    device = "off"

    def load(self):
        pass

    def status(self) -> dict:
        from languages import languages_for_api
        return {"ready": False, "device": "off", "quantization": "none", "inference_backend": "off",
                "model_repo": "", "languages": languages_for_api(), "error": None, "limits": limits_info(),
                "google_translate_enabled": False, "google_translate_configured": False,
                "glossary_enabled": False}


if NLLB_ENABLED:
    from translation import TranslationEngine
    engine = TranslationEngine()
else:
    engine = _SwitchedOffEngine()

BUILD_ID = os.environ.get("BUILD_ID", "dev")

CORS_ORIGINS = os.environ.get("CORS_ORIGINS", "*").split(",")
STATIC_DIR = os.environ.get("STATIC_DIR")


@asynccontextmanager
async def lifespan(_: FastAPI):
    if NLLB_ENABLED:
        print("Starting model load (uvicorn will accept requests after this)...", flush=True)
        try:
            engine.load()
        except Exception as exc:
            engine.error = str(exc)
            print(f"Failed to load model: {exc}", flush=True)
        else:
            print("API ready to serve.", flush=True)
    else:
        print("The fine-tuned Paite model (NLLB) is switched off: not loaded.", flush=True)
    zo_load()            # our own Zo-languages models, loaded alongside without delaying the site
    classifiers_load()   # the four small text classifiers
    yield


app = FastAPI(title="Paite Translator API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS if CORS_ORIGINS != ["*"] else ["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(admin_router)


class TranslateRequest(BaseModel):
    text: str = Field(default="", max_length=max_chars_for_tokens(MAX_TRANSLATION_TOKENS))
    src_lang: str = "eng_Latn"
    tgt_lang: str = "pai_Latn"
    whole: bool = False           # test switch: each line in one piece, not sentence by sentence


class TranslateResponse(BaseModel):
    translation: str
    src_lang: str
    tgt_lang: str


@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/ready")
def ready():
    if not NLLB_ENABLED:   # the site is up as soon as it answers; the Zo models report on /api/zo/status
        return {"ready": True, "device": "cpu", "nllb_enabled": False}
    if not engine.ready:
        detail = engine.error or "Model is still loading."
        raise HTTPException(status_code=503, detail=detail)
    return {"ready": True, "device": engine.device}


@app.get("/api/version")
def version():
    return {"build": BUILD_ID}


@app.get("/api/status")
def status():
    payload = engine.status()
    payload["nllb_enabled"] = NLLB_ENABLED
    payload["object_storage_configured"] = storage_configured()
    payload["simplify_available"] = simplify_available()
    return payload


class AlternativesResponse(BaseModel):
    alternatives: list[str]


@app.post("/api/translate/alternatives", response_model=AlternativesResponse)
def translate_alternatives(body: TranslateRequest):
    """N-best candidates for short single-sentence English<->Paite inputs."""
    if not engine.ready:
        raise HTTPException(status_code=503, detail="Model is still loading." if NLLB_ENABLED else NLLB_OFF_MESSAGE)
    try:
        return AlternativesResponse(
            alternatives=engine.alternatives(body.text, body.src_lang, body.tgt_lang)
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


class SimplifyRequest(BaseModel):
    text: str = Field(default="", max_length=max_chars_for_tokens(MAX_TRANSLATION_TOKENS) * 2)


class SimplifyResponse(BaseModel):
    text: str


class ZoTranslateRequest(BaseModel):
    text: str = Field(default="", max_length=max_chars_for_tokens(MAX_TRANSLATION_TOKENS))
    source: str = "en"            # the language the visitor says the text is in
    target: str = ZO_DEFAULT_TARGET
    extra: list[str] = Field(default_factory=list)
    whole: bool = False           # test switch: each line in one piece, not sentence by sentence


@app.get("/api/zo/status")
def zo_status():
    """Our own models for English and the Zo languages: which are ready, and their languages. Every request
    is answered by all of them, side by side."""
    ready = zo_ready_models()
    first = ready[0] if ready else ZO_MODELS[0]
    loading = [m for m in ZO_MODELS if not m.ready and not m.error]
    return {"ready": bool(ready), "error": None if ready or loading else first.error,
            "languages": first.languages(), "models": [m.info() for m in ZO_MODELS], "loading": bool(loading),
            "default_target": ZO_DEFAULT_TARGET, "default_extra": ZO_DEFAULT_EXTRA}


@app.post("/api/zo/translate")
def zo_translate(body: ZoTranslateRequest):
    if not zo_ready_models():
        raise HTTPException(status_code=503, detail=ZO_MODELS[0].error or "The Zo models are still loading. Please try again shortly.")
    if not body.text.strip():
        return {"results": [], "models": [], "seconds": 0}
    # The language the visitor says the text is in is never an answer. From a Zo language any other language
    # may be tried. When the source says English but the text itself
    # clearly is not, the answer is English only, and the page says so.
    # The model is told the language of the text (its source tag): the one the visitor chose, except when the
    # text contradicts it (source English, text not English), where no source is given.
    english = is_english(body.text)
    only_english = body.source == "en" and not english
    if only_english:
        wanted = ["en"]
    else:
        wanted = [c for c in dict.fromkeys([body.target, *body.extra]) if c != body.source]
        if not wanted:
            raise HTTPException(status_code=400, detail="Choose a language to translate into.")
    try:
        answers = zo_translate_all(body.text, wanted[0], wanted[1:], None if only_english else body.source,
                                   body.whole)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    good = [a for a in answers if not a.get("error")]
    if not good:
        raise HTTPException(status_code=500, detail=answers[0].get("error") or "Translation failed.")
    # "results" and "seconds" are the first model's, as before, for pages loaded before this change.
    return {"results": good[0]["results"], "seconds": max(a["seconds"] for a in answers), "models": answers,
            "english_only": only_english, "source_english": english}


class PreferOutput(BaseModel):
    model: str = Field(max_length=40)
    label: str = Field(default="", max_length=80)
    text: str = Field(max_length=6000)


class PreferRequest(BaseModel):
    visitor: str = Field(min_length=8, max_length=64)     # a random id the browser keeps; nothing personal
    src_lang: str = Field(max_length=20)
    tgt_lang: str = Field(max_length=20)
    src_text: str = Field(max_length=max_chars_for_tokens(MAX_TRANSLATION_TOKENS))
    outputs: list[PreferOutput] = Field(min_length=2, max_length=4)
    preferred: str = Field(max_length=40)                  # a model id, or "same", or "neither"


class ModelRequest(BaseModel):
    visitor: str = Field(min_length=8, max_length=64)
    model: str = Field(default="nllb-paite", max_length=40)
    comment: str | None = Field(default=None, max_length=500)


def _address(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    return forwarded.split(",")[0].strip() or (request.client.host if request.client else "unknown")


def _save_feedback(request: Request, save) -> dict:
    if not model_feedback.allowed(_address(request)):
        raise HTTPException(status_code=429, detail="Too many in a short time. Please try again later.")
    try:
        return {"ok": True, "id": save()}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        print(f"Model feedback not saved: {type(exc).__name__}: {exc}", flush=True)
        raise HTTPException(status_code=502, detail="Could not save that just now. Please try again.") from exc


@app.post("/api/zo/prefer")
def zo_prefer(body: PreferRequest, request: Request):
    """Which of the translations shown side by side the visitor prefers."""
    return _save_feedback(request, lambda: model_feedback.save_vote(
        body.visitor, body.src_lang, body.tgt_lang, body.src_text,
        [o.model_dump() for o in body.outputs], body.preferred))


@app.post("/api/models/request")
def request_model(body: ModelRequest, request: Request):
    """The visitor wants a model that is switched off back (the fine-tuned Paite model)."""
    return _save_feedback(request, lambda: model_feedback.save_request(body.visitor, body.model, body.comment))


class ClassifyRequest(BaseModel):
    text: str = Field(default="", max_length=20000)


@app.get("/api/classify/status")
def classify_status():
    """The four small text classifiers: whether they are loaded, and what each one says."""
    return {"ready": classifiers.ready, "error": classifiers.error, "models": classifiers.about()}


@app.post("/api/classify")
def classify(body: ClassifyRequest):
    if not classifiers.ready:
        raise HTTPException(status_code=503, detail=classifiers.error or "The text checks are still loading. Please try again shortly.")
    return classifiers.classify(body.text)


@app.post("/api/simplify", response_model=SimplifyResponse)
def simplify(body: SimplifyRequest):
    if not simplify_available():
        raise HTTPException(status_code=503, detail="Simplify is not configured on the server.")
    try:
        return SimplifyResponse(text=simplify_english(body.text))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/translate", response_model=TranslateResponse)
def translate(body: TranslateRequest):
    if not engine.ready:
        detail = (engine.error or "Model is still loading. Please try again shortly.") if NLLB_ENABLED else NLLB_OFF_MESSAGE
        raise HTTPException(status_code=503, detail=detail)

    try:
        result = engine.translate(body.text, body.src_lang, body.tgt_lang, body.whole)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    return TranslateResponse(
        translation=result,
        src_lang=body.src_lang,
        tgt_lang=body.tgt_lang,
    )


@app.post("/api/translate/stream")
def translate_stream(body: TranslateRequest):
    if not engine.ready:
        detail = (engine.error or "Model is still loading. Please try again shortly.") if NLLB_ENABLED else NLLB_OFF_MESSAGE
        raise HTTPException(status_code=503, detail=detail)

    def event_stream():
        partial = ""
        current = 0
        total = 0
        pivot_english = None
        route = None
        google_chars_used = 0
        try:
            for chunk in engine.translate_stream(body.text, body.src_lang, body.tgt_lang, body.whole):
                partial = chunk["translation"]
                current = chunk["current"]
                total = chunk["total"]
                if chunk.get("route") is not None:
                    route = chunk["route"]
                if chunk.get("pivot_english") is not None:
                    pivot_english = chunk["pivot_english"]
                if chunk.get("google_chars_used") is not None:
                    google_chars_used = chunk["google_chars_used"]
                payload = json.dumps(
                    {
                        "translation": partial,
                        "current": current,
                        "total": total,
                        "done": False,
                    },
                    ensure_ascii=False,
                )
                yield f"data: {payload}\n\n"
            final = json.dumps(
                {
                    "translation": partial,
                    "current": current,
                    "total": total,
                    "route": route,
                    "pivot_english": pivot_english,
                    "google_chars_used": google_chars_used,
                    "done": True,
                },
                ensure_ascii=False,
            )
            yield f"data: {final}\n\n"
        except ValueError as exc:
            payload = json.dumps({"error": str(exc), "done": True}, ensure_ascii=False)
            yield f"data: {payload}\n\n"
        except Exception as exc:
            payload = json.dumps({"error": str(exc), "done": True}, ensure_ascii=False)
            yield f"data: {payload}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _storage_payload(stored) -> dict:
    if stored is None:
        return {}
    return {
        "storage_key": stored.key,
        "storage_url": stored.url,
        "storage_bucket": stored.bucket,
    }


def _file_translation_stream(
    text: str,
    extracted,
    src_lang: str,
    tgt_lang: str,
    stored,
    source: str,
):
    partial = ""
    current = 0
    total = 0
    pivot_english = None
    route = None
    google_chars_used = 0
    storage = _storage_payload(stored)

    extracted_payload = json.dumps(
        {
            "extracted_text": text,
            "extraction_method": extracted.method,
            "filename": extracted.filename,
            "source": source,
            **storage,
            "done": False,
        },
        ensure_ascii=False,
    )
    yield f"data: {extracted_payload}\n\n"

    for chunk in engine.translate_stream(text, src_lang, tgt_lang):
        partial = chunk["translation"]
        current = chunk["current"]
        total = chunk["total"]
        if chunk.get("route") is not None:
            route = chunk["route"]
        if chunk.get("pivot_english") is not None:
            pivot_english = chunk["pivot_english"]
        if chunk.get("google_chars_used") is not None:
            google_chars_used = chunk["google_chars_used"]
        payload = json.dumps(
            {
                "translation": partial,
                "current": current,
                "total": total,
                "done": False,
            },
            ensure_ascii=False,
        )
        yield f"data: {payload}\n\n"

    final = json.dumps(
        {
            "translation": partial,
            "current": current,
            "total": total,
            "route": route,
            "pivot_english": pivot_english,
            "google_chars_used": google_chars_used,
            "extracted_text": text,
            "extraction_method": extracted.method,
            "filename": extracted.filename,
            "source": source,
            **storage,
            "done": True,
        },
        ensure_ascii=False,
    )
    yield f"data: {final}\n\n"


@app.post("/api/extract")
async def extract_file(
    file: UploadFile = File(...),
    src_lang: str = Form("eng_Latn"),
    source: str = Form("upload"),
):
    filename = file.filename or "upload"
    if not supported_filename(filename):
        raise HTTPException(
            status_code=400,
            detail="Unsupported file type. Upload .txt, .pdf, .docx, or an image.",
        )

    content = await file.read()
    upload_source = "camera" if source == "camera" else "upload"

    try:
        extracted = extract_text(content, filename, src_lang)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Could not read file: {exc}",
        ) from exc

    stored = upload_bytes(
        content,
        filename,
        content_type=file.content_type,
        source=upload_source,
    )

    return {
        "text": extracted.text,
        "method": extracted.method,
        "filename": extracted.filename,
        "source": upload_source,
        "language_check": language_check_payload(extracted.text, src_lang),
        **_storage_payload(stored),
    }


@app.post("/api/translate/file")
async def translate_file(
    file: UploadFile = File(...),
    src_lang: str = Form("eng_Latn"),
    tgt_lang: str = Form("pai_Latn"),
    source: str = Form("upload"),
):
    if not engine.ready:
        detail = (engine.error or "Model is still loading. Please try again shortly.") if NLLB_ENABLED else NLLB_OFF_MESSAGE
        raise HTTPException(status_code=503, detail=detail)

    filename = file.filename or "upload"
    if not supported_filename(filename):
        raise HTTPException(
            status_code=400,
            detail="Unsupported file type. Upload .txt, .pdf, .docx, or an image.",
        )

    content = await file.read()
    upload_source = "camera" if source == "camera" else "upload"
    stored = upload_bytes(
        content,
        filename,
        content_type=file.content_type,
        source=upload_source,
    )

    try:
        extracted = extract_text(content, filename, src_lang)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Could not read file: {exc}",
        ) from exc

    text = extracted.text

    def event_stream():
        try:
            yield from _file_translation_stream(
                text,
                extracted,
                src_lang,
                tgt_lang,
                stored,
                upload_source,
            )
        except ValueError as exc:
            payload = json.dumps({"error": str(exc), "done": True}, ensure_ascii=False)
            yield f"data: {payload}\n\n"
        except Exception as exc:
            payload = json.dumps({"error": str(exc), "done": True}, ensure_ascii=False)
            yield f"data: {payload}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


if STATIC_DIR and os.path.isdir(STATIC_DIR):
    app.mount("/", SpaStaticFiles(directory=STATIC_DIR, html=True), name="static")
