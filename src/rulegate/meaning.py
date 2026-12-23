"""Sentence vectors from a small local text model, when one is installed.

The model is BAAI/bge-small-en-v1.5 (33.4M parameters, 384 numbers per vector,
MIT licence), run on the CPU by fastembed from a 67 MB ONNX file. It is optional:
`pip install -e ".[meaning]"` brings fastembed, and `rulegate init` fetches the
files once, at a pinned revision, into ~/.cache/rulegate/models. Without them,
plain-word search still runs on full-text search and the hashed word vectors in
search.py.

Only `prepare(..., fetch=True)` may download the file. Everything else uses the
file only if it is already on disk, so a check never waits on the network.
Set RULEGATE_MEANING=off to leave the model out even when it is installed.
RULEGATE_MEANING=stand-in uses a small stand-in made of hashed words instead of the model:
only for checks that must behave as on a machine with the model installed, where the
download cannot be made (the cloud dry run). It is never what a release is scored with.
"""

import logging
import math
import os
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any, Protocol

MODEL = "BAAI/bge-small-en-v1.5"
SOURCE = "Qdrant/bge-small-en-v1.5-onnx-Q"  # the ONNX export fastembed uses for this model
REVISION = "aa8f8b060edb00e03bfdd08813a2949946c8ba55"
FILES = ["config.json", "model_optimized.onnx", "special_tokens_map.json", "tokenizer.json",
         "tokenizer_config.json", "vocab.txt"]
SIZE = 384
# Relate scores a cosine match as (1 + cosine) / 2, so 0.80 is a cosine of 0.6.
# Set on the dev descriptions in tests/test_search.py, never on the blind list.
FLOOR = 0.80
# How much a hit from this search counts against one from each word search, when they are fused.
# Set with the floor, on the dev lists only.
WEIGHT = 3.0

_loaded = {}  # fetch allowed (True/False) -> model or None
_stand_in = None
problem = None  # why the installed model could not be used, for `rulegate init` to say


class Embedder(Protocol):
    """A local model: one vector for each text."""

    def embed(self, texts: list[str]) -> Iterable[Any]: ...


def cache_dir() -> Path:
    return Path(os.environ.get("RULEGATE_MODEL_DIR") or Path.home() / ".cache" / "rulegate" / "models")


def folder() -> Path:
    return cache_dir() / f"{SOURCE.replace('/', '--')}-{REVISION[:12]}"


def on_disk() -> bool:
    return all((folder() / name).is_file() for name in FILES)


def fetch_files() -> bool:
    """Download the model files once, at the pinned revision. True when they are on disk afterwards."""
    global problem
    if on_disk():
        return True
    try:
        from huggingface_hub import snapshot_download

        snapshot_download(repo_id=SOURCE, revision=REVISION, local_dir=str(folder()), allow_patterns=FILES)
    except Exception as error:  # no network, or the host is not reachable: search goes on without the model
        problem = f"the download from huggingface.co failed ({type(error).__name__})"
        return False
    if not on_disk():
        problem = f"the download finished without every file in {folder()}"
    return on_disk()


def use(model: Embedder | None) -> None:
    """Use `model` (anything with embed(list of str) -> vectors) in place of the real one; None undoes it.

    For tests, which cannot depend on a download.
    """
    global _stand_in
    _stand_in = model
    _loaded.clear()


class HashedWords:
    """A stand-in for the model with the same shape of output: each word adds to one of SIZE slots."""
    name = "stand-in (hashed words)"

    def embed(self, texts: Iterable[str]) -> Iterator[list[float]]:
        import hashlib
        import re

        for text in texts:
            vector = [0.0] * SIZE
            for word in re.findall(r"[a-z0-9]+", text.lower()):
                vector[int(hashlib.sha256(word.encode()).hexdigest(), 16) % SIZE] += 1.0
            vector[0] += 0.1  # never all zeros, as no real sentence vector is
            yield vector


def model(fetch: bool = False) -> Embedder | None:
    """The model, or None when it is not installed, not on disk (and fetch is False), or turned off."""
    global problem
    if _stand_in is not None:
        return _stand_in
    setting = os.environ.get("RULEGATE_MEANING", "on").lower()
    if setting in ("off", "0", "no", "false"):
        return None
    if setting == "stand-in":
        return HashedWords()
    if fetch in _loaded:
        return _loaded[fetch]
    found = None
    try:
        from fastembed import TextEmbedding
    except ImportError:
        _loaded[fetch] = None
        return None
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    logging.getLogger("huggingface_hub").setLevel(logging.ERROR)
    try:
        from loguru import logger  # fastembed logs through loguru; keep its messages off the screen

        logger.disable("fastembed")
    except ImportError:
        pass
    if (fetch_files() if fetch else on_disk()):
        try:
            found = TextEmbedding(MODEL, cache_dir=str(cache_dir()), specific_model_path=str(folder()))
        except Exception as error:  # a broken file: search goes on without the model
            problem = f"the model files in {folder()} could not be loaded ({type(error).__name__}); delete the folder and run init again"
            found = None
    _loaded[fetch] = found
    if found is not None:
        _loaded[False] = found
    return found


def vectors(texts: list[str], fetch: bool = False) -> list[list[float]] | None:
    """One unit vector (a list of SIZE floats) per text, or None when there is no model."""
    current = model(fetch)
    if current is None or not texts:
        return None
    out = []
    for vector in current.embed(list(texts)):
        values = [float(v) for v in vector]
        norm = math.sqrt(math.fsum(v * v for v in values))
        out.append([v / norm for v in values] if norm else values)
    return out


def floor() -> float:
    """The score a hit needs: the stand-in's own when one is in use, since the floor belongs to the model."""
    if _stand_in is not None:
        return getattr(_stand_in, "floor", FLOOR)
    return FLOOR


def weight() -> float:
    if _stand_in is not None:
        return getattr(_stand_in, "weight", WEIGHT)
    return WEIGHT


def name() -> str | None:
    """What the meaning vectors come from, for reports: the model name, or None."""
    if _stand_in is not None:
        return getattr(_stand_in, "name", "stand-in")
    current = model()
    return None if current is None else getattr(current, "name", MODEL)
