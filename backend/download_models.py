"""Pre-download inference models during Docker build."""

import os
import shutil
from pathlib import Path

import nltk
from huggingface_hub import hf_hub_download, snapshot_download

MODEL_PATH_FILE = Path(os.environ.get("MODEL_PATH_FILE", "/app/.model_path"))

backend = os.environ.get("INFERENCE_BACKEND", "ctranslate2").lower()
token = os.environ.get("HF_TOKEN") or None

nltk.download("punkt", quiet=True)
nltk.download("punkt_tab", quiet=True)

# The fine-tuned Paite model (NLLB) is switched off for now (app.py, NLLB_ENABLED): it is then not downloaded
# either, which keeps about 660 MB out of the image. NLLB_ENABLED=1 and a rebuild bring it back.
nllb_enabled = os.environ.get("NLLB_ENABLED", "0").strip().lower() in ("1", "true", "on", "yes")
if not nllb_enabled:
    print("NLLB is switched off (NLLB_ENABLED): its model is not downloaded.")
elif backend == "ctranslate2":
    model_path = snapshot_download(repo_id=os.environ["CT2_MODEL_REPO"], token=token)
    MODEL_PATH_FILE.write_text(model_path, encoding="utf-8")
    print(f"Model download complete ({backend}): {model_path}")
else:
    model_path = snapshot_download(repo_id=os.environ["MODEL_REPO"], token=token)
    spm_path = hf_hub_download(
        repo_id="facebook/nllb-200-distilled-600M",
        filename="sentencepiece.bpe.model",
        token=token,
    )
    shutil.copy(spm_path, os.path.join(model_path, "sentencepiece.bpe.model"))
    MODEL_PATH_FILE.write_text(model_path, encoding="utf-8")
    print(f"Model download complete ({backend}): {model_path}")

# Our own model for English and the Zo languages (zo_model.py). Since 3 Dec 2026 only the fine-tuned copy is served
# ("Zo small"); its CTranslate2 copy is baked in, the PyTorch copy downloads at startup only if that one fails.
ZO_FT_CT2_PATH_FILE = Path(os.environ.get("ZO_FT_CT2_PATH_FILE", "/app/.zo_ft_ct2_path"))
zo_ft_ct2_repo = os.environ.get("ZO_FT_CT2_MODEL_REPO", "sensix-zo/zo-translate-small-ft-reviewed-v1-ct2")
try:
    zo_ft_ct2_path = snapshot_download(repo_id=zo_ft_ct2_repo, token=token)
    ZO_FT_CT2_PATH_FILE.write_text(zo_ft_ct2_path, encoding="utf-8")
    print(f"Zo CTranslate2 model download complete: {zo_ft_ct2_path}")
except Exception as exc:  # the site still builds; the model then downloads when the app starts
    print(f"Zo model not downloaded during the build ({type(exc).__name__}); it will load at startup.")

# The first version of the model, served beside it only with ZO_OLD_ENABLED=1.
if os.environ.get("ZO_OLD_ENABLED", "0").strip().lower() in ("1", "true", "on", "yes"):
    ZO_CT2_PATH_FILE = Path(os.environ.get("ZO_CT2_PATH_FILE", "/app/.zo_ct2_path"))
    try:
        zo_ct2_path = snapshot_download(repo_id=os.environ.get("ZO_CT2_MODEL_REPO", "sensix-zo/zo-translate-small-ct2"),
                                        token=token)
        ZO_CT2_PATH_FILE.write_text(zo_ct2_path, encoding="utf-8")
    except Exception as exc:
        print(f"First Zo model not downloaded during the build ({type(exc).__name__}); it will load at startup.")

# The four small text classifiers (classifiers.py), about 13 MB together.
ZO_CLASSIFIERS_PATH_FILE = Path(os.environ.get("ZO_CLASSIFIERS_PATH_FILE", "/app/.zo_classifiers_path"))
try:
    classifiers_path = snapshot_download(repo_id=os.environ.get("ZO_CLASSIFIERS_REPO", "sensix-zo/zo-classifiers"),
                                         token=token)
    ZO_CLASSIFIERS_PATH_FILE.write_text(classifiers_path, encoding="utf-8")
    print(f"Text classifiers download complete: {classifiers_path}")
except Exception as exc:
    print(f"Text classifiers not downloaded during the build ({type(exc).__name__}); the Text checks tab "
          "will say they are not available.")
