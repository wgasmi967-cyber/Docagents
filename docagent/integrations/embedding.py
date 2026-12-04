"""Local multilingual E5 embeddings."""
import math
from functools import lru_cache
from docagent.core.config import settings
from docagent.core.errors import AppError

MODEL_ID = "intfloat/multilingual-e5-small"
DIMENSION = 384

@lru_cache(maxsize=1)
def load_model():
    try:
        from sentence_transformers import SentenceTransformer
        cache = settings().hf_cache_path
        options = {}
        if cache:
            # Reuse earlier TRANSFORMERS_CACHE layouts without duplicating weights.
            legacy = cache / ("models--" + MODEL_ID.replace("/", "--"))
            hub = cache / "hub"
            modern = hub / legacy.name
            def complete(root):
                return any((snapshot.parent / "config.json").is_file()
                           and (snapshot.parent / "model.safetensors").is_file()
                           for snapshot in root.glob("snapshots/*/modules.json"))
            has_modern = complete(modern)
            has_legacy = complete(legacy)
            options["cache_folder"] = str(cache if has_legacy and not has_modern else hub)
        return SentenceTransformer(MODEL_ID, **options)
    except Exception as exc:
        raise AppError("EMBEDDING_UNAVAILABLE",
            "Local multilingual-e5-small could not initialize; check HF_HOME, disk space, memory and model download", 503) from exc

class E5Embedder:
    model_id = MODEL_ID

    def offsets(self, text):
        return load_model().tokenizer(text, add_special_tokens=False, return_offsets_mapping=True)["offset_mapping"]

    def encode(self, texts, query=False):
        if not texts:
            return []
        prefix = "query: " if query else "passage: "
        try:
            vectors = load_model().encode([prefix + text for text in texts], normalize_embeddings=True).tolist()
        except Exception as exc:
            raise AppError("EMBEDDING_UNAVAILABLE", "Local E5 embedding failed", 503) from exc
        if any(len(v) != DIMENSION or not all(math.isfinite(x) for x in v) for v in vectors):
            raise AppError("EMBEDDING_INVALID", "Local E5 returned an invalid vector", 503)
        return vectors
