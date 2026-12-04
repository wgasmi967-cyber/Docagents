"""Local E5 adapter boundaries; model loading is stubbed."""
import numpy as np
import pytest
from docagent.integrations.embedding import E5Embedder


def test_local_e5_uses_query_prefix_and_token_offsets(monkeypatch):
    class Tokenizer:
        def __call__(self, text, **kwargs):
            return {"offset_mapping": [(0, 4), (5, len(text))]}

    class Model:
        tokenizer = Tokenizer()
        def encode(self, texts, normalize_embeddings):
            assert texts == ["query: lunar landing"]
            assert normalize_embeddings is True
            return np.asarray([[1.0] + [0.0] * 383])

    monkeypatch.setattr("docagent.integrations.embedding.load_model", lambda: Model())
    assert E5Embedder().offsets("lunar landing") == [(0, 4), (5, 13)]
    assert E5Embedder().encode(["lunar landing"], query=True)[0][0] == 1.0


@pytest.mark.parametrize("legacy_layout", [True, False])
def test_model_initialization_reuses_existing_cache_once_per_process(monkeypatch, tmp_path, legacy_layout):
    import sys
    from types import SimpleNamespace
    from docagent.core.config import settings
    from docagent.integrations.embedding import load_model, MODEL_ID
    monkeypatch.setattr(settings(), "hf_home", str(tmp_path))
    model_dir = "models--" + MODEL_ID.replace("/", "--")
    (tmp_path / model_dir).mkdir()  # An incomplete legacy cache must not hide a complete hub cache.
    cache = tmp_path if legacy_layout else tmp_path / "hub"
    snapshot = cache / model_dir / "snapshots" / "revision"
    snapshot.mkdir(parents=True)
    (snapshot / "modules.json").write_text("[]", encoding="utf-8")
    (snapshot / "config.json").write_text("{}", encoding="utf-8")
    (snapshot / "model.safetensors").touch()
    if legacy_layout:
        partial = tmp_path / "hub" / model_dir / "snapshots" / "revision"
        partial.mkdir(parents=True)
        (partial / "modules.json").write_text("[]", encoding="utf-8")
    calls = []
    model = object()
    def construct(model_id, **options):
        calls.append((model_id, options))
        return model
    monkeypatch.setitem(sys.modules, "sentence_transformers", SimpleNamespace(SentenceTransformer=construct))
    load_model.cache_clear()
    try:
        assert load_model() is load_model() is model
        assert calls == [(MODEL_ID, {"cache_folder": str(cache)})]
    finally:
        load_model.cache_clear()
