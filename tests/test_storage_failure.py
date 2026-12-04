from pathlib import Path
import pytest
from docagent.core.config import settings
from docagent.core.errors import AppError
from docagent.integrations.storage import save_file


def test_failed_storage_write_cleans_partial_file(tmp_path, monkeypatch):
    monkeypatch.setattr(settings(), "docagent_storage_dir", str(tmp_path))
    original = Path.open

    class FailingWriter:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def write(self, data):
            raise OSError("No space")

    def broken_open(path, mode="r", *args, **kwargs):
        if mode == "xb":
            with original(path, "xb") as handle:
                handle.write(b"partial")
            return FailingWriter()
        return original(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", broken_open)
    with pytest.raises(AppError) as exc:
        save_file(b"content", "txt")
    assert exc.value.code == "STORAGE_UNAVAILABLE"
    assert list(tmp_path.iterdir()) == []
