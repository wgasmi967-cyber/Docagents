"""Rebuildable FAISS artifacts; SQLite remains the source of chunk truth."""
from contextlib import contextmanager
from hashlib import blake2b, sha256
import json
import os
from pathlib import Path
from threading import RLock
from uuid import UUID, uuid4

import faiss
import numpy as np

from docagent.core.config import settings
from docagent.core.errors import AppError


def vector_id_for(chunk_id: str) -> int:
    return int.from_bytes(blake2b(UUID(chunk_id).bytes, digest_size=8).digest(), "big") & ((1 << 63) - 1)


class FaissStore:
    def __init__(self, index_key, recover=False):
        if index_key != "shared":
            index_key = UUID(index_key).hex
        self.path = settings().faiss_path / f"{index_key}.manifest.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self.index = None
        self.metadata = {}
        self._mtime = None
        self._artifact = None
        self._artifact_mtime = None
        if not recover:
            self._load()

    def _load(self):
        mtime = self.path.stat().st_mtime_ns if self.path.exists() else None
        if self.index is not None and mtime == self._mtime:
            if mtime is None:
                return
            if self._artifact is not None and self._artifact.exists() and self._artifact.stat().st_mtime_ns == self._artifact_mtime:
                return
        if mtime is None:
            self.index = faiss.IndexIDMap2(faiss.IndexFlatIP(384))
            self.metadata = {}
            self._mtime = None
            self._artifact = None
            self._artifact_mtime = None
            return
        try:
            manifest = json.loads(self.path.read_text(encoding="utf-8"))
            artifact = self.path.parent / manifest["artifact"]
            if artifact.parent != self.path.parent or not artifact.name.endswith(".index"):
                raise ValueError("Invalid artifact path")
            if sha256(artifact.read_bytes()).hexdigest() != manifest["sha256"]:
                raise ValueError("Index checksum mismatch")
            index = faiss.read_index(str(artifact))
            index.construct_rev_map()
            metadata = manifest["vectors"]
            if index.d != 384 or index.ntotal != len(metadata):
                raise ValueError("Index dimensions or vector count mismatch")
            ids = set(map(str, faiss.vector_to_array(index.id_map)))
            if ids != set(metadata):
                raise ValueError("Index IDs do not match manifest")
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            raise AppError("INDEX_CORRUPT", "FAISS index is missing or corrupt; run rebuild-indexes", 503) from exc
        self.index, self.metadata, self._mtime = index, metadata, mtime
        self._artifact, self._artifact_mtime = artifact, artifact.stat().st_mtime_ns

    def _save(self, index, metadata):
        generation = uuid4().hex
        artifact = self.path.with_name(f"{self.path.stem}.{generation}.index")
        index_tmp = artifact.with_suffix(".tmp")
        manifest_tmp = self.path.with_name(f"{self.path.name}.{generation}.tmp")
        published = False
        try:
            faiss.write_index(index, str(index_tmp))
            with index_tmp.open("r+b") as handle:
                os.fsync(handle.fileno())
            check = faiss.read_index(str(index_tmp))
            check.construct_rev_map()
            if check.d != 384 or check.ntotal != len(metadata) or set(map(str, faiss.vector_to_array(check.id_map))) != set(metadata):
                raise ValueError("Staged FAISS artifact failed validation")
            checksum = sha256(index_tmp.read_bytes()).hexdigest()
            os.replace(index_tmp, artifact)
            manifest_tmp.write_text(json.dumps({"artifact": artifact.name, "sha256": checksum,
                                                "vectors": metadata}), encoding="utf-8")
            with manifest_tmp.open("r+b") as handle:
                os.fsync(handle.fileno())
            os.replace(manifest_tmp, self.path)
            published = True
            previous = self._artifact
            self.index, self.metadata, self._mtime = index, metadata, self.path.stat().st_mtime_ns
            self._artifact, self._artifact_mtime = artifact, artifact.stat().st_mtime_ns
            for stale in self.path.parent.glob(f"{self.path.stem}.*.index"):
                if stale not in {artifact, previous}:
                    try:
                        stale.unlink()
                    except OSError:
                        pass
        except (OSError, ValueError, RuntimeError) as exc:
            raise AppError("VECTOR_STORAGE_UNAVAILABLE", "Could not publish local FAISS index", 503) from exc
        finally:
            index_tmp.unlink(missing_ok=True)
            manifest_tmp.unlink(missing_ok=True)
            if not published:
                artifact.unlink(missing_ok=True)

    @contextmanager
    def _writer_lock(self):
        lock_path = self.path.with_suffix(".lock")
        with lock_path.open("a+b") as handle:
            handle.seek(0)
            if handle.read(1) == b"":
                handle.write(b"0")
                handle.flush()
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                if os.name == "nt":
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def replace(self, remove_ids, additions, descriptions=None):
        descriptions = descriptions or {}
        with self._lock, self._writer_lock():
            self._load()
            candidate = faiss.clone_index(self.index)
            metadata = dict(self.metadata)
            if remove_ids:
                candidate.remove_ids(np.asarray(remove_ids, dtype=np.int64))
                for vector_id in remove_ids:
                    metadata.pop(str(vector_id), None)
            if additions:
                ids = np.asarray([item[0] for item in additions], dtype=np.int64)
                vectors = np.asarray([item[1] for item in additions], dtype=np.float32)
                candidate.add_with_ids(vectors, ids)
                for vector_id in ids:
                    metadata[str(vector_id)] = descriptions.get(int(vector_id), {})
            self._save(candidate, metadata)

    def search_allowed(self, vector, chunks, limit):
        """Exact cosine rank over eligible IDs, never a workspace-wide top-k."""
        with self._lock:
            self._load()
            ranked = []
            query = np.asarray(vector, dtype=np.float32)
            for chunk in chunks:
                info = self.metadata.get(str(chunk.vector_id))
                if (info is None or info.get("revision_id") != chunk.revision_id
                        or info.get("model_id") != chunk.embedding_model
                        or info.get("content_hash") != chunk.content_hash):
                    raise AppError("INDEX_OUTDATED", "FAISS index does not match SQLite; run rebuild-indexes", 503)
                try:
                    stored = self.index.reconstruct(int(chunk.vector_id))
                except RuntimeError as exc:
                    raise AppError("INDEX_CORRUPT", "FAISS vector is missing; run rebuild-indexes", 503) from exc
                ranked.append((chunk, float(np.dot(query, stored))))
            ranked.sort(key=lambda item: item[1], reverse=True)
            return ranked[:limit]


_stores = {}


def vector_store(index_key):
    key = "shared" if index_key is None else str(index_key)
    location = str(settings().faiss_path)
    cache_key = (location, key)
    if cache_key not in _stores:
        _stores[cache_key] = FaissStore(key)
    return _stores[cache_key]


def reset_store(index_key):
    """Operator recovery only, with API and worker stopped."""
    key = "shared" if index_key is None else str(index_key)
    store = FaissStore(key, recover=True)
    with store._writer_lock():
        store._save(faiss.IndexIDMap2(faiss.IndexFlatIP(384)), {})
    _stores[(str(settings().faiss_path), key)] = store
