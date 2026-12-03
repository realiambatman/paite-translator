"""Our own translation model for English and the Zo languages (sensix-zo/zo-translate-small).

A 137M encoder-decoder trained from scratch with its own vocabulary on the v9 set (November 2026). Two tags
go in front of the text: <2pck>, <2lus>, ... chooses the language it writes, and <src_en>, <src_pck>, ...
says which language the text is in. The model was trained with the source tag and needs it: without one it
often hands short text back unchanged. The tag is left out only when the language of the text is not known,
and for a model that has no such tags (the earlier 125M). Each line is split into sentences and translated
sentence by sentence, so a paragraph is not half translated and line breaks are kept. whole=True (a test switch on
the page, owner 2 Dec 2026) gives the model each line in one piece instead, up to 512 tokens in and out.

It runs through CTranslate2 (int8, a few times faster on CPU) from sensix-zo/zo-translate-small-ct2,
and falls back to the PyTorch model when that copy is missing or does not load (or ZO_BACKEND=pytorch).

From 30 Nov 2026 two models answered side by side ("Zo small" and "Zo small v2") so visitors could say which they
preferred. Since 3 Dec 2026 (owner: "remove zo small, keep zo small v2 only but rename it to zo small") only the
fine-tuned one is served, under the name "Zo small":
  small-ft   zo-translate-small after one more pass over lines that reviewers checked and corrected
             (sensix-zo/zo-translate-small-ft-reviewed-v1); key and log route ("own-125m-ft1") unchanged
  small      the model as trained from scratch; off, ZO_OLD_ENABLED=1 brings it back beside the other
"""

import json
import os
import re
import threading
import time
from pathlib import Path

ZO_MODEL_REPO = os.environ.get("ZO_MODEL_REPO", "sensix-zo/zo-translate-small")
ZO_MODEL_PATH_FILE = Path(os.environ.get("ZO_MODEL_PATH_FILE", "/app/.zo_model_path"))
ZO_CT2_MODEL_REPO = os.environ.get("ZO_CT2_MODEL_REPO", "sensix-zo/zo-translate-small-ct2")
ZO_CT2_PATH_FILE = Path(os.environ.get("ZO_CT2_PATH_FILE", "/app/.zo_ct2_path"))
ZO_FT_MODEL_REPO = os.environ.get("ZO_FT_MODEL_REPO", "sensix-zo/zo-translate-small-ft-reviewed-v1")
ZO_FT_MODEL_PATH_FILE = Path(os.environ.get("ZO_FT_MODEL_PATH_FILE", "/app/.zo_ft_model_path"))
ZO_FT_CT2_MODEL_REPO = os.environ.get("ZO_FT_CT2_MODEL_REPO", "sensix-zo/zo-translate-small-ft-reviewed-v1-ct2")
ZO_FT_CT2_PATH_FILE = Path(os.environ.get("ZO_FT_CT2_PATH_FILE", "/app/.zo_ft_ct2_path"))
ZO_OLD_ENABLED = os.environ.get("ZO_OLD_ENABLED", "0").strip().lower() in ("1", "true", "on", "yes")
ZO_BACKEND = os.environ.get("ZO_BACKEND", "ctranslate2").lower()   # "pytorch" skips CTranslate2
CT2_COMPUTE_TYPE = os.environ.get("ZO_CT2_COMPUTE_TYPE", "int8")
CT2_THREADS = int(os.environ.get("ZO_CT2_THREADS", "0")) or max(1, min(4, os.cpu_count() or 1))
CT2_PATIENCE = float(os.environ.get("ZO_CT2_PATIENCE", "2"))   # 2 = same beams as transformers
HF_TOKEN = os.environ.get("HF_TOKEN") or None
BATCH = int(os.environ.get("ZO_BATCH_SIZE", "16"))
BEAMS = int(os.environ.get("ZO_NUM_BEAMS", "4"))
MAX_EXTRA = int(os.environ.get("ZO_MAX_LANGUAGES", "12"))   # one request translates into at most this many
CANDIDATES = int(os.environ.get("ZO_CANDIDATES", "3"))      # translations offered per language (best + others)

NAMES = {
    "en": "English", "pck": "Paite", "lus": "Mizo", "ctd": "Tedim", "hmr": "Hmar", "tcz": "Thadou",
    "vap": "Vaiphei", "zom": "Zou", "smt": "Simte", "gnb": "Gangte", "cnh": "Hakha", "cfm": "Falam",
    "csy": "Siyin", "cnk": "Khumi", "bgr": "Bawm", "hlt": "Matu", "mrh": "Mara", "zyp": "Zyphe", "dao": "Daai",
    "lmk": "Lamkang", "cnw": "Ngawn", "czt": "Zotung", "biu": "Biate", "kmm": "Kom", "aim": "Aimol",
    "hi": "Hindi", "hi_Latn": "Hindi (Latin letters)", "my": "Burmese", "my_Latn": "Burmese (Latin letters)",
    "mni": "Meitei (Bengali script)", "mni_Mtei": "Meitei (Meitei Mayek)", "mni_Latn": "Meitei (Latin letters)",
}
# Languages with very few sentence pairs in training: output in them is a rough guess.
LITTLE_DATA = {"kmm", "aim", "biu", "lmk", "cnw", "czt", "dao", "zyp"}
ORDER = ["en", "pck", "lus", "ctd", "hmr", "tcz", "vap", "zom", "smt", "gnb", "cnh", "cfm", "csy"]
DEFAULT_TARGET = "pck"
DEFAULT_EXTRA: list[str] = []    # nothing else is ticked to begin with: the visitor chooses under "Translate into"


def _split_sentences(line: str) -> list[str]:
    try:
        import nltk
        return [s for s in nltk.sent_tokenize(line) if s.strip()]
    except Exception:
        return [s for s in re.split(r"(?<=[.!?])\s+", line) if s.strip()]


class ZoModel:
    def __init__(self, key: str, label: str, note: str, route: str, repo: str, path_file: Path,
                 ct2_repo: str, ct2_path_file: Path):
        self.key, self.label, self.note = key, label, note
        self.route = route       # how its translations are marked in the log and the admin panel
        self.repo, self.path_file, self.ct2_repo, self.ct2_path_file = repo, path_file, ct2_repo, ct2_path_file
        self.tok = None
        self.model = None        # PyTorch model (fallback)
        self.translator = None   # CTranslate2 translator
        self.backend: str | None = None
        self.codes: list[str] = []
        self.sources: set[str] = set()   # languages the model has a source tag for (<src_xx>); empty: none needed
        self.error: str | None = None
        self.lock = threading.Lock()

    @property
    def ready(self) -> bool:
        return self.model is not None or self.translator is not None

    @staticmethod
    def _resolve(path_file: Path, repo: str) -> str:
        if path_file.exists():   # downloaded while the image was built
            p = path_file.read_text(encoding="utf-8").strip()
            if p and Path(p).exists():
                return p
        from huggingface_hub import snapshot_download
        return snapshot_download(repo_id=repo, token=HF_TOKEN)

    def _path(self) -> str:
        return self._resolve(self.path_file, self.repo)

    def _set_codes(self, tok) -> None:
        added = json.loads(tok.backend_tokenizer.to_str())["added_tokens"]
        tags = {t["content"][2:-1] for t in added if t["content"].startswith("<2") and t["content"].endswith(">")}
        self.codes = [c for c in ORDER if c in tags] + sorted(c for c in tags if c not in ORDER)
        self.sources = {t["content"][5:-1] for t in added
                        if t["content"].startswith("<src_") and t["content"].endswith(">")}

    def _load_ct2(self) -> None:
        import ctranslate2
        from transformers import AutoTokenizer
        path = self._resolve(self.ct2_path_file, self.ct2_repo)
        tok = AutoTokenizer.from_pretrained(path)   # the CT2 folder carries tokenizer.json
        translator = ctranslate2.Translator(path, device="cpu", compute_type=CT2_COMPUTE_TYPE,
                                            inter_threads=1, intra_threads=CT2_THREADS)
        self._set_codes(tok)
        self.tok, self.translator = tok, translator
        self.backend = f"ctranslate2 {CT2_COMPUTE_TYPE}, {CT2_THREADS} threads"

    def _load_torch(self) -> None:
        import torch
        from transformers import AutoModelForSeq2SeqLM, AutoTokenizer
        path = self._path()
        tok = AutoTokenizer.from_pretrained(path)
        model = AutoModelForSeq2SeqLM.from_pretrained(path).eval()
        self._set_codes(tok)
        torch.set_grad_enabled(False)
        self.tok, self.model = tok, model
        self.backend = "pytorch"

    def load(self) -> None:
        if ZO_BACKEND != "pytorch":
            try:
                self._load_ct2()
                return
            except Exception as exc:   # missing repo, no ctranslate2, bad files: use the PyTorch model
                print(f"Zo model {self.key}: CTranslate2 copy not loaded ({type(exc).__name__}: {exc}); "
                      "using PyTorch.", flush=True)
        self._load_torch()

    def _generate(self, sources: list[str], n: int = 1, limit: int = 256) -> list[list[str]]:
        """Translates already tagged sentences ("<2pck> <src_en> ..."); one call is at most BATCH sentences.
        For each sentence: its n best translations from the beam search, best first. limit: tokens in and out
        (the model has 512 positions)."""
        n = max(1, min(n, BEAMS))
        if self.translator is not None:
            ids = self.tok(sources, truncation=True, max_length=limit)["input_ids"]   # ends with </s>, as in training
            res = self.translator.translate_batch(
                [self.tok.convert_ids_to_tokens(x) for x in ids], beam_size=BEAMS, patience=CT2_PATIENCE,
                no_repeat_ngram_size=4, max_decoding_length=limit, max_batch_size=BATCH, num_hypotheses=n)
            return [[self.tok.decode(self.tok.convert_tokens_to_ids(h), skip_special_tokens=True) for h in r.hypotheses]
                    for r in res]
        import torch
        with torch.no_grad():
            enc = self.tok(sources, return_tensors="pt", padding=True, truncation=True, max_length=limit)
            gen = self.model.generate(**enc, num_beams=BEAMS, no_repeat_ngram_size=4, max_new_tokens=limit,
                                      num_return_sequences=n)
        flat = self.tok.batch_decode(gen, skip_special_tokens=True)
        return [flat[i * n:(i + 1) * n] for i in range(len(sources))]

    def languages(self) -> list[dict]:
        return [{"code": c, "label": NAMES.get(c, c), "little_data": c in LITTLE_DATA} for c in self.codes]

    def translate(self, text: str, code: str, n: int = 1, src: str | None = None, whole: bool = False) -> list[str]:
        """The translation of text, then up to n-1 other candidates (the k-th candidate of every sentence).
        src: the language the text is in, when it is known and the model has a tag for it.
        whole: each line goes to the model in one piece, not split into sentences."""
        if code not in self.codes:
            raise ValueError(f"Unknown language: {code}")
        tag = f"<2{code}> <src_{src}> " if src and src in self.sources else f"<2{code}> "
        lines = text.split("\n")
        pieces = [(i, s) for i, l in enumerate(lines) if l.strip()
                  for s in ([l.strip()] if whole else _split_sentences(l.strip()))]
        done: dict[int, list[list[str]]] = {}
        with self.lock:
            for start in range(0, len(pieces), BATCH):
                chunk = pieces[start:start + BATCH]
                for (i, _), hyps in zip(chunk, self._generate([tag + s for _, s in chunk], n, 512 if whole else 256)):
                    done.setdefault(i, []).append([h.strip() for h in hyps])
        versions = []
        for k in range(max(1, n)):
            out = list(lines)
            for i, sents in done.items():
                lead = lines[i][:len(lines[i]) - len(lines[i].lstrip())]
                out[i] = lead + " ".join(h[min(k, len(h) - 1)] for h in sents)
            versions.append("\n".join(out))
        seen, unique = set(), []
        for v in versions:   # the same text twice is not another candidate
            if v not in seen:
                seen.add(v)
                unique.append(v)
        return unique

    def translate_many(self, text: str, target: str, extra: list[str], src: str | None = None,
                       whole: bool = False) -> dict:
        wanted = [target] + [c for c in extra if c != target]
        wanted = wanted[:MAX_EXTRA]
        t0, results = time.time(), []
        for c in wanted:   # the beam search finds several candidates anyway: offer them in every language
            versions = self.translate(text, c, CANDIDATES, src, whole)
            results.append({"code": c, "label": NAMES.get(c, c), "translation": versions[0],
                            "alternatives": versions[1:]})
        return {"results": results, "seconds": round(time.time() - t0, 2)}

    def info(self) -> dict:
        return {"id": self.key, "label": self.label, "note": self.note, "route": self.route,
                "ready": self.ready, "error": self.error}


zo = ZoModel("small", "Zo small (first version)", "Trained from scratch on Zo text.", "own-125m",
             ZO_MODEL_REPO, ZO_MODEL_PATH_FILE, ZO_CT2_MODEL_REPO, ZO_CT2_PATH_FILE)
zo_ft = ZoModel("small-ft", "Zo small", "Trained from scratch on Zo text, then one more pass over lines that "
                "reviewers checked and corrected.", "own-125m-ft1",
                ZO_FT_MODEL_REPO, ZO_FT_MODEL_PATH_FILE, ZO_FT_CT2_MODEL_REPO, ZO_FT_CT2_PATH_FILE)
MODELS: list[ZoModel] = ([zo] if ZO_OLD_ENABLED else []) + [zo_ft]


def ready_models() -> list[ZoModel]:
    return [m for m in MODELS if m.ready]


def translate_all(text: str, target: str, extra: list[str], src: str | None = None,
                  whole: bool = False) -> list[dict]:
    """Every loaded model's answer to the same request, in the order of MODELS. They run at the same time
    (each has its own lock; CTranslate2 works outside Python's lock). A model that fails says so in "error"
    and the others still answer."""
    models = ready_models()
    out: list[dict | None] = [None] * len(models)

    def run(i: int, m: ZoModel) -> None:
        try:
            out[i] = {**m.info(), **m.translate_many(text, target, extra, src, whole)}
        except Exception as exc:
            out[i] = {**m.info(), "results": [], "seconds": 0, "error": f"{type(exc).__name__}: {exc}"}

    if target not in models[0].codes:      # the same for every model: say it before starting threads
        raise ValueError(f"Unknown language: {target}")
    threads = [threading.Thread(target=run, args=(i, m), daemon=True) for i, m in enumerate(models)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return [o for o in out if o is not None]


def load_in_background() -> None:
    """Loads after the main model, without holding up the app's start; one model after the other."""
    def run():
        for m in MODELS:
            try:
                m.load()
                print(f"Zo model {m.key} ready: {len(m.codes)} languages ({m.backend})", flush=True)
            except Exception as exc:  # the rest of the site keeps working without it
                m.error = str(exc)
                print(f"Zo model {m.key} failed to load: {exc}", flush=True)
    threading.Thread(target=run, daemon=True).start()
