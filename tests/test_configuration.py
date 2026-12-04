from pathlib import Path

import pytest
from pydantic import ValidationError

from docagent.core.config import SERVICE_ROOT, Settings


def test_relative_runtime_paths_are_anchored_to_service_root(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    cfg = Settings(_env_file=None, docagent_storage_dir="runtime", hf_home="model-cache")
    assert cfg.storage_path == SERVICE_ROOT / "runtime"
    assert cfg.faiss_path == SERVICE_ROOT / "runtime" / "faiss"
    assert cfg.sqlite_path == SERVICE_ROOT / "runtime" / "docagent.sqlite3"
    assert cfg.hf_cache_path == SERVICE_ROOT / "model-cache"


def test_explicit_sqlite_and_faiss_paths_do_not_follow_working_directory(tmp_path):
    cfg = Settings(_env_file=None, database_url="sqlite:///./custom/metadata.sqlite3",
                   docagent_faiss_dir=str(tmp_path / "vectors"))
    assert cfg.sqlite_path == SERVICE_ROOT / "custom" / "metadata.sqlite3"
    assert cfg.faiss_path == tmp_path / "vectors"


def test_env_file_belongs_to_service():
    assert Path(Settings.model_config["env_file"]) == SERVICE_ROOT / ".env"


def test_example_environment_is_valid():
    cfg = Settings(_env_file=SERVICE_ROOT / ".env.example")
    assert cfg.embedding_dimension == 384
    assert cfg.embedding_model_id == "intfloat/multilingual-e5-small"


@pytest.mark.parametrize("overrides", [dict(embedding_dimension=768),
    dict(embedding_model_id="another/model"), dict(api_port=70000), dict(worker_poll_seconds=0)])
def test_incompatible_model_and_invalid_runtime_settings_are_rejected(overrides):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **overrides)
