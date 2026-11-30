"""The four small text classifiers (sensix-zo/zo-classifiers), for the "Text checks" tab.

Each reads one line and gives it a label. They are tables of letter-runs (every run of 1 to 5 characters in a
line votes for a label), not neural networks: a few MB each, numpy only.

  lang     which language a line is in (12 Zo languages, English, Hindi, Burmese, Meitei, other)
  machine  natural Zo text or machine-made Zo text
  clean    a real sentence, or something to drop: noise, furniture, fragment, mixed
  type     Bible, news, chat, song or dictionary

The feature code below is copied unchanged from the project that trained them (zoscrape/classify.py, the same
as zo_classify.py in the model repository). A model file says which settings it was trained with, so this
code and the model files must stay the same.
"""

import json
import os
import re
import threading
from pathlib import Path

REPO = os.environ.get("ZO_CLASSIFIERS_REPO", "sensix-zo/zo-classifiers")
PATH_FILE = Path(os.environ.get("ZO_CLASSIFIERS_PATH_FILE", "/app/.zo_classifiers_path"))
ENABLED = os.environ.get("ZO_CLASSIFIERS_ENABLED", "1").strip().lower() not in ("0", "false", "off", "no")
HF_TOKEN = os.environ.get("HF_TOKEN") or None
MAX_LINES = int(os.environ.get("ZO_CLASSIFY_MAX_LINES", "40"))
MAX_LINE_CHARS = 400
TOP = 3

# What the page shows for each model and each label.
ABOUT = {
    "lang": {"title": "Language", "question": "Which language is this line in?"},
    "machine": {"title": "Natural or machine", "question": "Written by a person, or machine-made Zo text?"},
    "clean": {"title": "Real sentence", "question": "A real sentence, or something to drop?"},
    "type": {"title": "Kind of text", "question": "Bible, news, chat, song or dictionary?"},
}
ORDER = ["lang", "machine", "clean", "type"]
LABELS = {
    "pck": "Paite", "ctd": "Tedim", "zom": "Zou", "smt": "Simte", "vap": "Vaiphei", "gnb": "Gangte",
    "tcz": "Thadou", "hmr": "Hmar", "lus": "Mizo", "cnh": "Hakha", "cfm": "Falam", "csy": "Siyin",
    "eng": "English", "hin": "Hindi", "mya": "Burmese", "mni": "Meitei", "other": "Another language",
    "natural": "Natural", "machine": "Machine-made",
    "ok": "Real sentence", "noise": "Noise", "furniture": "Page furniture", "fragment": "Cut-off piece",
    "mixed": "Two languages mixed",
    "bible": "Bible", "news": "News", "chat": "Chat", "song": "Song", "dictionary": "Dictionary",
}

# ------------------------------------------------------------------ features (unchanged copy)
RESERVED = 256
DEFAULTS = {"ngram_min": 1, "ngram_max": 5, "buckets": 262144, "lowercase": True, "digits": True,
            "shape": False, "max_chars": 400}
_DIGIT = re.compile(r"\d")
_P = 1099511628211
_M1, _M2, _M3 = 0x9E3779B97F4A7C15, 0xBF58476D1CE4E5B9, 0x94D049BB133111EB


# ------------------------------------------------------------------ features (same as the trainer's)
def _bucket(x, edges):
    for i, e in enumerate(edges):
        if x <= e:
            return i
    return len(edges)


def _shape(t):
    n = max(1, len(t))
    last, first = t[-1:] or " ", t[:1] or " "
    return [
        _bucket(len(t.split()), (1, 2, 3, 4, 5, 8, 12, 20, 30)),
        _bucket(len(t), (5, 10, 20, 40, 80, 160, 320)),
        _bucket(sum(c.isdigit() for c in t) / n, (0, 0.1, 0.3)),
        _bucket(sum(c.isupper() for c in t) / n, (0, 0.05, 0.15, 0.5, 0.9)),
        _bucket(sum(not (c.isalnum() or c.isspace()) for c in t) / n, (0, 0.03, 0.08, 0.2)),
        0 if last in ".!?" else 1 if last in "\"'”’)]" else 2 if last in ",;:-" else 3 if last.isalpha() else
        4 if last.isdigit() else 5,
        0 if first.isupper() else 1 if first.islower() else 2 if first.isdigit() else 3 if first in "\"'“‘(" else 4,
        _bucket(sum(len(w) for w in t.split()) / max(1, len(t.split())), (2, 3, 4, 5, 7, 10)),
    ]


def featurize(texts, opt):
    import numpy as np

    nmin, nmax = int(opt["ngram_min"]), int(opt["ngram_max"])
    space = int(opt["buckets"]) - RESERVED
    parts, shapes = [], []
    for t in texts:
        t = " ".join(str(t).split())[:int(opt["max_chars"])]
        if opt.get("shape"):
            shapes.append(_shape(t))
        if opt.get("lowercase"):
            t = t.lower()
        if opt.get("digits"):
            t = _DIGIT.sub("0", t)
        parts.append("\x02" + t + "\x03")
    n_text = len(parts)
    lens = np.array([len(p) for p in parts], dtype=np.int64)
    codes = np.frombuffer("".join(parts).encode("utf-32-le"), dtype="<u4").astype(np.uint64)
    total = int(lens.sum())
    tid = np.repeat(np.arange(n_text, dtype=np.int64), lens)
    end = np.repeat(np.cumsum(lens), lens)
    pos = np.arange(total, dtype=np.int64)
    rows, owners = [], []
    with np.errstate(over="ignore"):
        h = np.zeros(total, dtype=np.uint64)
        for n in range(1, nmax + 1):
            if total - n + 1 <= 0:
                break
            h = h[:total - n + 1] * np.uint64(_P) + codes[n - 1:] + np.uint64(1)
            if n < nmin:
                continue
            ok = pos[:total - n + 1] + n <= end[:total - n + 1]
            g = (h[ok] ^ np.uint64((n * _M1) & 0xFFFFFFFFFFFFFFFF)) * np.uint64(_M2)
            g ^= g >> np.uint64(29)
            g *= np.uint64(_M3)
            g ^= g >> np.uint64(32)
            rows.append((g % np.uint64(space)).astype(np.int64))
            owners.append(tid[:total - n + 1][ok])
    rows = np.concatenate(rows) if rows else np.zeros(0, dtype=np.int64)
    owners = np.concatenate(owners) if owners else np.zeros(0, dtype=np.int64)
    counts = np.bincount(owners, minlength=n_text)
    weights = (1.0 / np.maximum(counts, 1))[owners].astype(np.float32)
    if opt.get("shape"):
        sh = np.asarray(shapes, dtype=np.int64).reshape(n_text, -1)
        k = sh.shape[1]
        rows = np.concatenate([rows, (space + np.arange(k, dtype=np.int64) * 16 + sh).ravel()])
        owners = np.concatenate([owners, np.repeat(np.arange(n_text, dtype=np.int64), k)])
        weights = np.concatenate([weights, np.full(n_text * k, 1.0 / k, dtype=np.float32)])
        counts = counts + k
    order = np.argsort(owners, kind="stable")
    offsets = np.concatenate([[0], np.cumsum(counts)]).astype(np.int64)
    return rows[order], weights[order], offsets


class Classifier:
    def __init__(self, path):
        import numpy as np

        self.path = Path(path)
        self.info = json.loads((self.path / "classifier.json").read_text(encoding="utf-8"))
        self.labels = self.info["labels"]
        self.opt = {**DEFAULTS, **self.info["options"]}
        z = np.load(self.path / "classifier.npz")
        self.table, self.bias = z["table"].astype(np.float32), z["bias"].astype(np.float32)

    def scores(self, texts):
        """One row of probabilities per text, in the order of self.labels."""
        import numpy as np

        out = np.zeros((len(texts), len(self.labels)), dtype=np.float32)
        for a in range(0, len(texts), 2000):
            rows, weights, offsets = featurize(texts[a:a + 2000], self.opt)
            vals = self.table[rows] * weights[:, None]
            has = offsets[1:] > offsets[:-1]
            logits = np.zeros((len(has), len(self.labels)), dtype=np.float32)
            if vals.shape[0]:
                logits[has] = np.add.reduceat(vals, offsets[:-1][has], axis=0)
            logits += self.bias
            logits -= logits.max(axis=1, keepdims=True)
            p = np.exp(logits)
            out[a:a + 2000] = p / p.sum(axis=1, keepdims=True)
        return out


class Classifiers:
    def __init__(self):
        self.models: dict[str, Classifier] = {}
        self.error: str | None = None
        self.lock = threading.Lock()

    @property
    def ready(self) -> bool:
        return bool(self.models)

    @staticmethod
    def _path() -> str:
        if PATH_FILE.exists():   # downloaded while the image was built
            p = PATH_FILE.read_text(encoding="utf-8").strip()
            if p and Path(p).exists():
                return p
        local = os.environ.get("ZO_CLASSIFIERS_DIR", "").strip()
        if local and Path(local).exists():
            return local
        from huggingface_hub import snapshot_download
        return snapshot_download(repo_id=REPO, token=HF_TOKEN)

    def load(self) -> None:
        root = Path(self._path())
        found = {}
        for name in ORDER:
            if (root / name / "classifier.json").exists():
                found[name] = Classifier(root / name)
        if not found:
            raise RuntimeError(f"No classifier found in {root}")
        self.models = found

    def about(self) -> list[dict]:
        out = []
        for name in ORDER:
            m = self.models.get(name)
            if m is None:
                continue
            test = m.info.get("test") or {}
            out.append({
                "id": name, **ABOUT[name],
                "labels": [{"code": c, "label": LABELS.get(c, c)} for c in m.labels],
                "accuracy": test.get("accuracy"), "test_rows": test.get("rows"),
                "trained": m.info.get("trained"),
            })
        return out

    def classify(self, text: str) -> dict:
        """Every non-empty line of the text (at most MAX_LINES), labelled by each model: its TOP labels with
        how sure it is (0 to 1), best first."""
        lines = [" ".join(l.split())[:MAX_LINE_CHARS] for l in text.split("\n")]
        lines = [l for l in lines if l]
        dropped = max(0, len(lines) - MAX_LINES)
        lines = lines[:MAX_LINES]
        if not lines:
            return {"lines": [], "dropped": 0}
        rows = [{"text": l, "words": len(l.split()), "labels": {}} for l in lines]
        with self.lock:
            for name in ORDER:
                m = self.models.get(name)
                if m is None:
                    continue
                p = m.scores(lines)
                for i, row in enumerate(rows):
                    best = p[i].argsort()[::-1][:TOP]
                    row["labels"][name] = [{"code": m.labels[int(b)], "label": LABELS.get(m.labels[int(b)], m.labels[int(b)]),
                                            "sure": round(float(p[i, b]), 3)} for b in best]
        return {"lines": rows, "dropped": dropped}


classifiers = Classifiers()


def load_in_background() -> None:
    if not ENABLED:
        classifiers.error = "The text checks are switched off on this server."
        return

    def run():
        try:
            classifiers.load()
            print(f"Text classifiers ready: {', '.join(classifiers.models)}", flush=True)
        except Exception as exc:   # the rest of the site keeps working without them
            classifiers.error = str(exc)
            print(f"Text classifiers failed to load: {exc}", flush=True)
    threading.Thread(target=run, daemon=True).start()
